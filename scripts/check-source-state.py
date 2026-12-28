#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Local source integrity gate, not a release attestation.

Sync owns an exclusive flock from invalidation through publication. Normal make
uses ``build`` to keep a shared flock through the child build (also inherited by
the child). ``check`` takes a nonblocking shared lock for direct Kbuild readers;
it cannot keep that lock after Kbuild's parse-time subprocess exits. Direct
Kbuild therefore still has a check/use race with a *subsequent* sync; use normal
make, or wrap the entire direct invocation in flock -s .source-sync.lock.

Git revisions and directory-source hashes describe the imported snapshot. Builds
verify local inputs/outputs only, and need neither source repositories nor the
original directory. Directory sources are rehashed before publication to catch
changes during copying. This is not protection against malicious local writers
or power loss during the multi-path publication; interrupted state fails closed.
"""
import argparse
import fcntl
import fnmatch
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import shutil
import signal
import subprocess
import sys


STATE = ".source-state.json"
LOCK = ".source-sync.lock"
INPUTS = ("scripts/manifest.txt", "scripts/sync-upstream.sh", "scripts/rename.py",
          "scripts/check-kernfs-compat.py", "scripts/check-source-state.py",
          "scripts/select-source.py", "Makefile", "Kbuild")
FEATURE_NAME = re.compile(r"[a-z][a-z0-9_]*")
# Linux's "make clean" patterns for files written beside objects, minus the
# generated .c/.h names that could be mistaken for copied sources.
KBUILD_OUTPUTS = ("*.[aios]", "*.cmd", "*.d", "*.su", ".*.tmp", ".tmp_*", "*.dwo",
                  "*.lst", "*.ll", "*.gcno", "*.symtypes", "*.c.[012]*.*",
                  "*.o.thinlto.bc", "*.long-type-*.txt", "*.rsi")
# Written by every sync, with or without experimental features.
EXPERIMENTAL_OUTPUTS = ("upstream/experimental.mk",
                        "upstream/include/resctrl_compat/experimental_features.h",
                        "upstream/include/resctrl_compat/experimental_headers.h")


def digest(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"missing or non-regular source file: {path}")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def secure_mkdir(path):
    """Create a directory with 0700 permissions."""
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)


def no_symlink_parents(root, name):
    path = root
    for part in PurePosixPath(name).parts:
        path = path / part
        if path.is_symlink():
            raise ValueError(f"symlink in generated path: {path}")


def identity(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def feature_directories(root):
    base = root / "experimental"
    return sorted(p for p in base.iterdir() if p.is_dir()) if base.is_dir() else []


def read_feature(root, name):
    """The validated feature.json of experimental/<name>, as a dict."""
    if name == "all":
        raise ValueError("EXPERIMENTAL=all is not supported; list the features in the order to apply "
                         "them (see make help)")
    if not FEATURE_NAME.fullmatch(name):
        raise ValueError(f"experimental feature name '{name}' must match [a-z][a-z0-9_]*")
    path = root / "experimental" / name / "feature.json"
    if not path.is_file():
        raise ValueError(f"unknown experimental feature '{name}': there is no experimental/{name}/"
                         "feature.json (see make help)")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as error:
        raise ValueError(f"experimental/{name}/feature.json is not valid JSON: {error}") from None
    if not isinstance(data, dict) or not isinstance(data.get("summary"), str):
        raise ValueError(f"experimental/{name}/feature.json needs a string \"summary\"")
    value = data.setdefault("conflicts", [])
    if not isinstance(value, list) or not all(isinstance(n, str) for n in value):
        raise ValueError(f"experimental/{name}/feature.json: \"conflicts\" must be a list of feature names")
    return data


def check_required_files(sources, name):
    """feature.h is included by the build, and README.md is the user documentation."""
    for required in ("feature.h", "README.md"):
        if not (sources / "experimental" / name / required).is_file():
            raise ValueError(f"experimental feature '{name}' has no experimental/{name}/{required}: "
                             "it is required (see experimental/README.md)")


def validate_experimental(root, names, sources=None):
    """Check an ordered feature list. The list is validated, never reordered.

    feature.h and README.md are not sync inputs, so a staged root looks for
    them in the source tree, sources.
    """
    names = list(names)
    metadata = {}
    for name in names:
        if name in metadata:
            raise ValueError(f"experimental feature '{name}' is listed twice; list it once")
        metadata[name] = read_feature(root, name)
    for name in names:
        for other in metadata[name]["conflicts"]:
            if other in metadata:
                raise ValueError(f"experimental features {name} and {other} cannot be built together: "
                                 "drop one of them")
    for name in names:
        check_required_files(sources or root, name)
    return names


def describe_features(root):
    """(name, summary, conflicts) of every feature directory, for make help."""
    result = []
    for directory in feature_directories(root):
        try:
            data = read_feature(root, directory.name)
            result.append((directory.name, data["summary"], data["conflicts"]))
        except ValueError as error:
            result.append((directory.name, f"invalid: {error}", []))
    return result


def inputs(root):
    names = set(INPUTS)
    for queue in ("patches", "patches/pending"):
        names.update(str(p.relative_to(root)) for p in (root / queue).glob("*.patch"))
    # Every feature, selected or not: editing one requires a sync, like the other inactive queues.
    for directory in feature_directories(root):
        for pattern in ("feature.json", "*.patch"):
            names.update(str(p.relative_to(root)) for p in directory.glob(pattern))
    # Changing the queue inventory requires sync.
    return {name: digest(root / name) for name in sorted(names)}


def queues(root, baseline, experimental=()):
    permanent = sorted((root / "patches").glob("*.patch"))
    return {"permanent": [str(p.relative_to(root)) for p in permanent],
            "pending": [str(p.relative_to(root))
                        for p in sorted((root / "patches/pending").glob("*.patch"))],
            "experimental": [str(p.relative_to(root)) for name in experimental
                             for p in sorted((root / "experimental" / name).glob("*.patch"))]}


def write_experimental(out, names):
    """The Kbuild list and the header of the selected features, in order."""
    out = Path(out)
    include = out / "include/resctrl_compat"
    include.mkdir(parents=True, exist_ok=True)
    files = {
        out / "experimental.mk": "RESCTRL_X_FEATURES := " + " ".join(names) + "\n",
        include / "experimental_features.h":
            "/* Generated by sync: the selected experimental features, in order. */\n"
            "#ifndef _RESCTRL_X_FEATURES_H\n#define _RESCTRL_X_FEATURES_H\n"
            "#define RESCTRL_X_FOR_EACH(X)" + "".join(f" X({name})" for name in names) + "\n"
            "#endif\n",
        # core.h includes this one after its declarations.
        include / "experimental_headers.h":
            "/* Generated by sync: the feature.h of each selected experimental feature. */\n"
            "#ifndef _RESCTRL_X_HEADERS_H\n#define _RESCTRL_X_HEADERS_H\n"
            + "".join(f'#include "../../../experimental/{name}/feature.h"\n' for name in names)
            + "#endif\n",
    }
    for path, text in files.items():
        path.write_text(text, encoding="utf-8")



def compat_files(root):
    result, seen = [], set()
    for line in (root / "scripts/manifest.txt").read_text().splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        src, dst = line.split()
        if PurePosixPath(src).is_absolute() or ".." in PurePosixPath(src).parts:
            raise ValueError(f"unsafe manifest source: {src}")
        name = posixpath.normpath("upstream/" + dst)
        if PurePosixPath(dst).is_absolute() or not name.startswith(("upstream/", "compat/include/")):
            raise ValueError(f"unsafe manifest destination: {dst}")
        if name in seen:
            raise ValueError(f"duplicate manifest destination: {dst}")
        seen.add(name)
        if name.startswith("compat/"):
            result.append(name)
    return result


def directory_identity(directory):
    root = Path(directory)
    paths = [root / "include/linux/kernfs.h"]
    paths.extend(p for p in (root / "fs/kernfs").rglob("*") if not p.is_dir())
    # The package record becomes kernfs-source: a new record alone needs a sync.
    source = root / "SOURCE"
    if source.exists() or source.is_symlink():
        paths.append(source)
    return {str(p.relative_to(root)): digest(p) for p in sorted(paths)}


def generated(root):
    paths = list(compat_files(root))
    if not (root / "upstream").is_dir() or (root / "upstream").is_symlink():
        raise ValueError("missing generated upstream tree")
    for p in (root / "upstream").rglob("*"):
        if p.is_symlink():
            raise ValueError(f"symlink in generated tree: {p}")
        # Kbuild writes these alongside sources; they are not sync outputs.
        if p.is_file() and not any(fnmatch.fnmatchcase(p.name, pattern)
                                   for pattern in KBUILD_OUTPUTS):
            paths.append(str(p.relative_to(root)))
    for required in ("upstream/UPSTREAM_TAG", "upstream/PENDING_PATCHES", *EXPERIMENTAL_OUTPUTS):
        if required not in paths:
            raise ValueError(f"missing generated metadata: {required}")
    for name in paths:
        no_symlink_parents(root, name)
    return {name: digest(root / name) for name in sorted(paths)}


def write_json(path, value):
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")
    os.replace(temporary, path)


def prepare(root, stage, baseline, source, revision, linux, kernfs, experimental=()):
    snapshot = inputs(root)
    compat_files(root)  # Reject escaping destinations before copying anything.
    for name in snapshot:
        target = stage / name
        secure_mkdir(target.parent)
        shutil.copy2(root / name, target)
    if inputs(stage) != snapshot:
        raise ValueError("sync inputs changed while staging")
    experimental = validate_experimental(stage, experimental, root)
    target = ({"directory": str(Path(kernfs).resolve()),
               "files": directory_identity(kernfs)} if Path(kernfs).is_dir() else
              {"repository": str(Path(linux).resolve()), "revision": kernfs})
    state = {"version": 1, "status": "ready", "inputs": snapshot,
             "selection": {"baseline": baseline,
                           "repository": str(Path(source).resolve()), "revision": revision,
                           "kernfs": target, "experimental": experimental},
             "queues": queues(stage, baseline, experimental)}
    write_json(stage / STATE, state)


def publish(root, stage):
    state = json.loads((stage / STATE).read_text())
    if inputs(root) != state["inputs"] or inputs(stage) != state["inputs"]:
        raise ValueError("sync inputs changed before publication")
    target = state["selection"]["kernfs"]
    if "directory" in target and directory_identity(target["directory"]) != target["files"]:
        raise ValueError("kernfs directory changed before publication")
    state["generated"] = generated(stage)
    state["identity"] = identity(state)
    # All fallible source work is complete. Keep backups until state is ready;
    # rollback ordinary publication errors, leaving the separate state invalid.
    backup = stage / ".previous"
    installed, saved = [], []
    destinations = ["upstream", *compat_files(stage)]
    # Do not follow a local compat-directory link into an external source tree.
    for name in destinations:
        no_symlink_parents(root, name)
    try:
        for name in destinations:
            live, new, old = root / name, stage / name, backup / name
            live.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if new.is_dir():
                os.chmod(new, 0o700)
            if live.exists():
                secure_mkdir(old.parent)
                os.replace(live, old)
                saved.append(name)
            os.replace(new, live)
            installed.append(name)
        write_json(root / STATE, state)  # The ready marker is always last.
    except BaseException:
        for name in reversed(installed):
            live = root / name
            if live.is_dir():
                shutil.rmtree(live)
            else:
                live.unlink()
        for name in reversed(saved):
            os.replace(backup / name, root / name)
        raise


def check(root):
    state = json.loads((root / STATE).read_text())
    if not isinstance(state, dict) or state.get("version") != 1 or state.get("status") != "ready":
        raise ValueError("source state is failed, in-progress, or unsupported")
    recorded = state.pop("identity")
    if recorded != identity(state):
        raise ValueError("source state identity is corrupt")
    baseline = state["selection"]["baseline"]
    if baseline != "linux":
        raise ValueError("unknown synchronized baseline")
    # State written before experimental features existed selected none.
    experimental = state["selection"].get("experimental", [])
    if inputs(root) != state["inputs"] or queues(root, baseline, experimental) != state["queues"]:
        raise ValueError("stale sync inputs/patch queues; synchronize again")
    if generated(root) != state["generated"]:
        raise ValueError("stale or missing generated source; synchronize again")


def interrupted(signum, frame):
    raise InterruptedError(f"interrupted by signal {signum}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "publish", "check", "build", "experimental"))
    parser.add_argument("root", type=Path)
    parser.add_argument("args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    root = args.root.resolve()
    try:
        if args.action in ("check", "build"):
            # Do not create a missing lock: a valid sync always creates it.
            with (root / LOCK).open("rb") as lock:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
                check(root)
                if args.action == "build":
                    command = args.args[1:] if args.args[:1] == ["--"] else args.args
                    if not command:
                        raise ValueError("missing build command")
                    os.set_inheritable(lock.fileno(), True)
                    # Preserve make's inherited jobserver descriptors as well.
                    return subprocess.call(command, close_fds=False)
        else:
            # These private sync operations require the shell's inherited lock.
            # Re-locking its open description is safe; a separate one would block.
            fd = 9
            held, expected = os.fstat(fd), os.stat(root / LOCK)
            if (held.st_dev, held.st_ino) != (expected.st_dev, expected.st_ino):
                raise ValueError("sync lock does not match this source tree")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if args.action == "prepare":
                stage, baseline, source, revision, linux, kernfs, *experimental = args.args
                # Strict: an empty element ("a,,b") fails the name check.
                names = experimental[0].split(",") if experimental and experimental[0] else []
                prepare(root, Path(stage), baseline, source, revision, linux, kernfs, names)
            elif args.action == "experimental":
                out, names = args.args
                write_experimental(out, names.split(",") if names else [])
            else:
                signal.signal(signal.SIGTERM, interrupted)
                signal.signal(signal.SIGHUP, interrupted)
                publish(root, Path(args.args[0]))
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"Source state rejected: {error}. Run make, or make sync, to synchronize the source "
              "(see make help).", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
