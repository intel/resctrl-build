#!/bin/bash
# SPDX-License-Identifier: GPL-2.0
# Usage: sync-upstream.sh [--experimental <a,b>] <linux-checkout> [<rev> [<kernfs-rev>]]
# kernfs may come from a different revision, e.g. the target kernel's own, or
# from a directory holding fs/kernfs and include/linux/kernfs.h of a
# distribution's kernel source. --experimental applies the named features'
# patches last, in that order; without it no feature is applied.
set -euo pipefail
# Keep shell queue ordering identical to the checksum helper's sorted paths.
export LC_ALL=C
# make passes its PYTHON; direct callers get python3.
python=${RESCTRL_BUILD_PYTHON:-python3}

usage() {
	echo "Usage: $0 [--experimental <a,b>] <linux-checkout> [<rev> [<kernfs-rev>]]" >&2
	exit 2
}

baseline=linux
experimental=
experimental_set=
while [[ ${1:-} == --* ]]; do
	case $1 in
	--experimental)
		[[ $# -ge 2 && -z $experimental_set ]] || usage
		experimental=$2
		experimental_set=1
		shift 2
		;;
	*)
		usage
		;;
	esac
done
[[ $# -ge 1 && $# -le 3 && $1 != --* ]] || usage
[[ -z $experimental || $experimental =~ ^[a-z][a-z0-9_]*(,[a-z][a-z0-9_]*)*$ ]] || usage
linux=$1
rev=${2:-HEAD}
kernfs_rev=${3:-$rev}
source_linux=$linux
source_rev=$rev
here=$(cd "$(dirname "$0")/.." && pwd)

# Syntax-only usage errors above do not invalidate a previous sync. Every real
# attempt does, including unresolvable revisions. Never fall back to an old stamp.
# Lock contention refuses to start an attempt; it cannot invalidate a live build.
exec 9>"$here/.source-sync.lock"
flock --exclusive --nonblock 9 || { echo "Source sync/build already in progress" >&2; exit 1; }
printf '{"status":"in-progress"}\n' > "$here/.source-state.json"
stage=
finish() {
	rc=$?
	trap - EXIT
	if [[ $rc != 0 ]]; then
		printf '{"status":"failed"}\n' > "$here/.source-state.json"
	fi
	[[ -z $stage ]] || rm -rf -- "$stage"
	exit "$rc"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP

source_rev=$(git -C "$source_linux" rev-parse --verify "$source_rev^{commit}")
if [[ -d $kernfs_rev ]]; then
	kernfs_rev=$(cd "$kernfs_rev" && pwd)
else
	kernfs_rev=$(git -C "$linux" rev-parse --verify "$kernfs_rev^{commit}")
fi

stage=$(mktemp -d "$here/.source-stage.XXXXXX")
"$python" "$here/scripts/check-source-state.py" prepare "$here" "$stage" \
	"$baseline" "$source_linux" "$source_rev" "$linux" "$kernfs_rev" "$experimental"
out=$stage/upstream
files=()
kernfs_code=()
kernfs_header=
while read -r src dst; do
	[[ -z $src || $src == \#* ]] && continue
	repo=$source_linux
	r=$source_rev
	if [[ $src == */kernfs* ]]; then
		repo=$linux
		r=$kernfs_rev
		[[ $src != fs/kernfs/*.c ]] || kernfs_code+=("$src")
	fi
	mkdir -p "$(dirname "$out/$dst")"
	if [[ -d $r ]]; then
		cp "$r/$src" "$out/$dst"
	else
		git -C "$repo" show "$r:$src" > "$out/$dst"
	fi
	[[ $src != include/linux/kernfs.h ]] || kernfs_header=$out/$dst
	files+=("$out/$dst")
done < "$stage/scripts/manifest.txt"
[[ -n $kernfs_header ]] || { echo "The manifest copies no include/linux/kernfs.h" >&2; exit 1; }

# 633488947ef6 (v6.15) made kernfs_node::parent RCU-protected and renamed it.
# Probe the copied header, not history: the source cache is shallow.
if grep -q '\b__parent;' "$kernfs_header"; then
	export RESCTRL_BUILD_KERNFS_PRE_RCU_PARENT=0
else
	export RESCTRL_BUILD_KERNFS_PRE_RCU_PARENT=1
fi
"$python" "$stage/scripts/rename.py" "${files[@]}"

for p in "$stage"/patches/*.patch; do
	[[ -e $p ]] || continue
	patch -d "$stage" -p1 --fuzz=0 --batch --forward --no-backup-if-mismatch < "$p"
done

# Pending Linux changes are not permanent module-integration patches. Check
# the entire patch before modifying anything: mixed/partial application must
# fail, not leave a half-applied change or silently suppress a conflict.
: > "$out/PENDING_PATCHES"
for p in "$stage"/patches/pending/*.patch; do
	[[ -e $p ]] || continue
	if patch -d "$stage" -p1 --fuzz=0 --batch --forward --dry-run < "$p" >/dev/null 2>&1; then
		patch -d "$stage" -p1 --fuzz=0 --batch --forward --no-backup-if-mismatch < "$p"
		state=applied
	elif patch -d "$stage" -p1 --fuzz=0 --batch --forward --reverse --dry-run < "$p" >/dev/null 2>&1; then
		state=in-baseline
	else
		echo "Pending patch does not apply cleanly and is not fully present: ${p#"$stage/"}" >&2
		echo "Review the source change and update or remove the pending patch." >&2
		exit 1
	fi
	echo "$state: ${p#"$stage/"}"
	printf '%s %s %s\n' "$state" "${p#"$stage/"}" "$(sha256sum "$p" | cut -d ' ' -f1)" >> "$out/PENDING_PATCHES"
done

# The selected experimental features are the most local layer: they apply to
# the complete baseline, in the order the user listed them. prepare validated
# the list, so each name is a staged experimental/<name>/ directory.
# Everything in the stage outside upstream/: type, mode, path and content.
outside() {
	(
		cd "$stage" || exit 1
		find . -path ./upstream -prune -o ! -type d -printf '%y %m %p\n' | sort
		find . -path ./upstream -prune -o -type f -exec sha256sum -- {} + | sort
	)
}
before=$(outside)
IFS=, read -r -a features <<<"$experimental"
for feature in ${features[@]+"${features[@]}"}; do
	for p in "$stage/experimental/$feature"/*.patch; do
		[[ -e $p ]] || continue
		if ! patch -d "$stage" -p1 --fuzz=0 --batch --forward --no-backup-if-mismatch < "$p"; then
			echo "Experimental feature $feature: ${p#"$stage/"} does not apply to the synchronized source." >&2
			exit 1
		fi
		echo "experimental: ${p#"$stage/"}"
		# prepare checked the patch headers; this checks what patch did after
		# each file, so the next patch is still the one prepare checked, and
		# before any staged script runs again.
		if [[ $(outside) != "$before" ]]; then
			echo "Experimental feature $feature changed files outside upstream/; its patches may change only upstream/." >&2
			exit 1
		fi
		# Sync writes into upstream/ after this loop: a symlink would redirect that write.
		if [[ -n $(find "$out" -type l -print -quit) ]]; then
			echo "Experimental feature $feature created a symlink in upstream/; its patches may not create symlinks." >&2
			exit 1
		fi
	done
done
# The records and Kbuild inputs exist even when no feature is selected.
"$python" "$stage/scripts/check-source-state.py" experimental "$here" "$out" "$experimental"

# Validate the stub's source assumptions after every transformation and patch.
# This checks imported code without rewriting it; failure leaves no build stamp.
"$python" "$stage/scripts/check-kernfs-compat.py" "$out"

# What a kernfs directory came from, as "<package> <version>": the SOURCE file
# that scripts/fetch-kernfs.sh or make's linux-source extraction writes, else
# the one package that owns its fs/kernfs/*.c files (SUSE kernel-source; its
# kernel-devel may own headers there), else unknown (a self-built kernel's
# tree, or a directory set up by hand).
kernfs_source() {
	local dir=$1 line owners paths=() f
	local valid='^[[:alnum:]][[:alnum:]._+~:^-]* [[:alnum:]][[:alnum:]._+~:^-]*$'
	if [[ -e $dir/SOURCE ]]; then
		IFS= read -r line < "$dir/SOURCE" || true
		[[ $line =~ $valid ]] || { echo "$dir/SOURCE does not hold '<package> <version>'" >&2; return 1; }
		echo "$line"
		return
	fi
	for f in "${kernfs_code[@]}"; do
		paths+=("$dir/$f")
	done
	if (( ${#paths[@]} )) && command -v rpm >/dev/null &&
		owners=$(rpm -qf --qf '%{NAME} %{VERSION}-%{RELEASE}\n' "${paths[@]}" 2>/dev/null); then
		owners=$(sort -u <<<"$owners")
		if [[ $owners =~ $valid ]]; then
			echo "$owners"
			return
		fi
	fi
	if (( ${#paths[@]} )) && command -v dpkg-query >/dev/null &&
		owners=$(dpkg-query -S "${paths[@]}" 2>/dev/null); then
		owners=$(cut -d: -f1 <<<"$owners" | sort -u)
		# One package: not "a, b: path" or a diversion line.
		if [[ $owners =~ ^[[:alnum:]][[:alnum:].+:-]*$ ]] &&
			line=$(dpkg-query -W -f '${Package} ${Version}' "$owners" 2>/dev/null) && [[ $line =~ $valid ]]; then
			echo "$line"
			return
		fi
	fi
	echo unknown
}

git -C "$source_linux" describe --tags --always "$source_rev" > "$out/UPSTREAM_TAG"
echo "$source_rev" >> "$out/UPSTREAM_TAG"
if [[ -d $kernfs_rev ]]; then
	kernfs_from=$(kernfs_source "$kernfs_rev")
	echo "kernfs: $(basename "$kernfs_rev")" >> "$out/UPSTREAM_TAG"
else
	kernfs_from="git $kernfs_rev"
	echo "kernfs: $(git -C "$linux" describe --tags --always "$kernfs_rev")" >> "$out/UPSTREAM_TAG"
fi
echo "kernfs-source: $kernfs_from" >> "$out/UPSTREAM_TAG"
echo "baseline: $baseline" >> "$out/UPSTREAM_TAG"
[[ -z $experimental ]] || echo "experimental: $experimental" >> "$out/UPSTREAM_TAG"
# select-source.py passes the target kernel that the kernfs selection was made for.
[[ -z ${RESCTRL_BUILD_TARGET_RELEASE:-} ]] || echo "target: $RESCTRL_BUILD_TARGET_RELEASE" >> "$out/UPSTREAM_TAG"
"$python" "$stage/scripts/check-source-state.py" publish "$here" "$stage"
echo "synced ${#files[@]} files from $(head -1 "$here/upstream/UPSTREAM_TAG")"
