# Experimental features

Experimental features are prototypes that change resctrl behavior. They are
for people who want to try an idea on a real system before it is proposed
upstream. They are outside the [support tiers](support.md) and the guarantees
of the [Security guide](security.md#experimental-features), and they can
change or disappear with any upstream update.

Each feature lives in its own directory, `experimental/<name>/`. It is built
only when you name it, and enabled only when you name it again at load.
Packages and Dockerfile builds never contain one:
`packaging/build-package.sh` refuses a tree synchronized with features.

No feature is published yet. `make help` is the index: it lists the features
in your tree, their rules and the path of each README.

## Quick start

Replace `<name>` with a feature from `make help`.

1. Read `experimental/<name>/README.md`: what it needs, its parameters and its
   limits.
2. Build the module with the feature. If its README says that another feature
   goes first, list that one before it.

   ```sh
   make EXPERIMENTAL=<name>
   ```

3. Copy the module to a root-owned directory, as for any source build (see
   [Load, mount and unload](usage.md#load-mount-and-unload)).

   ```sh
   MODULE=/usr/local/lib/resctrl_compat/$(uname -r)/resctrl_compat.ko
   sudo install -D -m 0644 resctrl_compat.ko "$MODULE"
   ```

4. Load that copy and enable the feature. Unmount the kernel's resctrl first,
   if it is mounted.

   ```sh
   sudo umount /sys/fs/resctrl
   sudo insmod "$MODULE" experimental=<name>
   sudo mount -t resctrl resctrl /sys/fs/resctrl
   ```

5. Check that the feature is enabled ([below](#check-what-you-have)).
6. To turn it off, unload the module and load it without the parameter.

   ```sh
   sudo umount /sys/fs/resctrl
   sudo rmmod resctrl_compat
   sudo insmod "$MODULE"
   ```

## Check what you have

The kernel log names the built features, and has one warning for each enabled
feature. Look for these lines in a bug report: the warning line is the marker
that a feature is on.

```console
$ sudo dmesg | grep 'experimental feature'
resctrl_compat: experimental features built: <name>
resctrl_compat: experimental feature <name> enabled
```

An enabled feature also taints the kernel with `TAINT_CRAP`, flag `C` (bit 10,
value 1024). Kernel oops reports show the flag, and it stays until a reboot,
also after you unload the module. The same flag marks staging drivers, so the
log line above tells which feature set it.

```console
$ echo $(( $(cat /proc/sys/kernel/tainted) >> 10 & 1 ))
1
```

The parameter of the loaded module:

```console
$ cat /sys/module/resctrl_compat/parameters/experimental
<name>
```

It reads `(null)` when the module was loaded without it.

In the build tree, the record of the last sync has the built list:

```console
$ grep experimental upstream/UPSTREAM_TAG
experimental: <name>
```

`make help` shows the list that make would select now:

```console
$ make help | grep '^  features '
  features <name>
```

A list of several features reads `a b` in the first log line, `a,b` in the
parameter and in `UPSTREAM_TAG`, and `a, b` in `make help`.

## Built but off is not the default build

A feature's patches change the copied upstream code, and its code is part of
the module, also when `experimental=` does not name it. A feature is written
to behave like the base module then, but it is not the same module. To run
the supported code, build without features.

## Go back to the supported module

```sh
make EXPERIMENTAL=
```

Then stage and load the module again, or remove your copy and install the
[package](packages.md).

If you added `experimental=` to an `options` line in `/etc/modprobe.d/`,
remove it: a module built without the feature, such as a packaged one,
refuses to load while the line names it.

## Report a problem

Open an issue in the resctrl-build repository. Give the feature name, the
`make` command, the parameters and the log lines above. The feature's README
names its owner and tracking issue. Reproduce the problem with a build without
features to see whether it belongs to the base module. Report vulnerabilities
as [SECURITY.md](../SECURITY.md) describes.

## Build and load rules

- List the features in the order to apply their patches:
  `make EXPERIMENTAL=a,b`, then `experimental=a,b` at load.
- Every module has the `experimental=` parameter, also one built without
  features. A feature that is built stays off until `experimental=` names it.
  Naming a feature that was not built fails the load. The message names the
  built features: add the missing one to that list, in patch order, and
  rebuild. An empty value enables nothing. There is no `all`:
  with ordering and conflicts it has no single meaning, and no feature can
  have that name.
- The order of the names in `experimental=` does not matter: the features
  start in the order of the build.
- Feature parameters are `experimental_<name>_*`, described in each feature's
  README. They take effect only with `experimental=<name>`.
- `EXPERIMENTAL` is not a source variable. Only the make command line sets
  it; make warns when the environment sets a different list. Otherwise make
  keeps the last synchronized list, and `make EXPERIMENTAL=` returns to a
  build without features. Changing it synchronizes again with the recorded
  source selection, so a custom `LINUX` or `LINUX_REV` survives, and
  nothing is fetched. Changing source variables keeps the list.
- `make AUTO_SYNC=0` rejects an `EXPERIMENTAL` that differs from the
  synchronized list.

## What sync does with the list

Sync applies `patches/` and `patches/pending/`,
then each listed feature's `*.patch` files in filename order, with
`--fuzz=0`. Features that are not listed leave the copied sources untouched.
The list is validated before anything is fetched, and never reordered:

- each name is a directory with a valid `feature.json`, a `feature.h` and a
  `README.md`, with no duplicates and no empty names;
- no two listed features `conflict`.

After each patch file, sync fails if anything outside `upstream/` changed or
if `upstream/` has a symlink.

Sync records the list in `upstream/experimental.mk`, which Kbuild builds, and
in `upstream/UPSTREAM_TAG` and the source state. A direct Kbuild run, or
`make AUTO_SYNC=0` on a `make dist` tree, therefore builds exactly the
synchronized features.

To add a feature, see [experimental/README.md](../experimental/README.md).
