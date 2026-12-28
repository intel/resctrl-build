# Adding an experimental feature

An experimental feature is a prototype that changes resctrl behavior, kept
out of the default module. It is one directory, `experimental/<name>/`.
Adding one needs no edits to the `Makefile`, `Kbuild`, `scripts/` or
`core.c`. How users build and load features is in
[docs/experimental.md](../docs/experimental.md).

```
experimental/
  core.c, core.h        The framework: experimental= parsing and the lifecycle
  <name>/
    feature.json        Required: summary, conflicts
    README.md           Required: written from ../README.template.md
    feature.h           Required, may be empty: declarations its patches call
    *.c                 Required, at least one: the descriptor and the feature code
    NNNN-*.patch        Optional: hooks into upstream/, applied in filename order
    Kbuild              Optional: more objects and per-object flags
    tools/              Optional: user-space tools, not built into the module
```

To start, copy the
[example feature](../tests/fixtures/experimental/example/): a descriptor, one
parameter, one gated function for hook patches, and a README. It has no hook
patch; step 5 shows how to make one. `make test` synchronizes and compiles
it, so it stays current.

Only the `.c` files at the top level of `experimental/<name>/` are compiled,
and only into the kernel module. Put user-space code, also BPF programs, in
`tools/`. Put unit tests in `tests/unit/test_<name>_*.py`: `make test` finds
them there.

## How the hooks are called

Nothing registers at run time. Each feature defines one static descriptor,
`RESCTRL_X_DEFINE_FEATURE(<name>, ...)`. Sync generates the list of the
selected features (`RESCTRL_X_FOR_EACH`), and `core.c` builds its table of
descriptors from that list at compile time. `compat/module.c` calls
`core.c`, which calls the hooks of the enabled features:

| Hook | When it runs | Running then | It may | It must not assume |
|---|---|---|---|---|
| `init` | At load, before upstream resctrl init, in list order | kernfs, cacheinfo, the context-switch hook; `rdt=` is applied; a feature listed before this one is enabled if `experimental=` also named it | Sleep, allocate, fail the load | That the filesystem is registered, or that `resctrl_x_enabled()` of its own name is true |
| `stop` | At unload, before upstream resctrl exit, in reverse order; also after a failed load | The context-switch hook; upstream resctrl at unload | Sleep, cancel deferred work | That upstream init ran: a later `init` or upstream init can have failed |
| `exit` | At unload, after upstream resctrl exit and after the context-switch hook is gone, in reverse order; also after a failed load | cacheinfo, kernfs | Sleep, free what the hooks used | That upstream resctrl exists |

There are two teardown hooks because of the context switch. `stop` ends
deferred work while upstream resctrl is still intact. The context-switch hook
can still run then, so `stop` must not free what that hook reaches. `exit`
runs when the hook can no longer reach the feature, so it frees the memory.

If an `init` fails, that feature gets no `stop` and no `exit`: it undoes its
own work before it returns. The full order of load and unload is in
[Design](../docs/design.md#load-and-unload).

## Steps

1. **Name.** `[a-z][a-z0-9_]*`. The name is the directory, the `experimental=`
   token and the `experimental_<name>_*` parameter prefix. `all` is reserved.
2. **Metadata.** `feature.json`, UTF-8 JSON (SLES 15's Python 3.6 has no TOML):

   ```json
   {"summary": "One line.", "conflicts": []}
   ```

   The list in `EXPERIMENTAL=` is the patch order. If your patches or code build
   on another feature, say in your README to list that one first; nothing
   checks it but the patches and the compiler. The order does not enable it at
   load: a feature that needs another one enabled checks
   `resctrl_x_enabled(other)` in its `init` and fails. `conflicts` names
   features that cannot be built together; declaring it on one side is
   enough.
3. **Code.** One of your `.c` files defines the descriptor. Without it, the
   module build fails in modpost: `symbol 'resctrl_x_feature_<name>'
   undefined`. Gate every hook at run time, so that loading
   without `experimental=<name>` behaves like the base module:

   ```c
   // SPDX-License-Identifier: GPL-2.0
   #undef pr_fmt
   #define pr_fmt(fmt) KBUILD_MODNAME ": " fmt

   #include "../core.h"

   RESCTRL_X_DEFINE_FEATURE(name,
           .init = name_init,   /* before upstream init, may fail the load */
           .stop = name_stop,   /* before upstream exit: stop deferred work */
           .exit = name_exit);  /* after the scheduler hooks are gone */
   ```

   Every member is optional; the order and the rules are in
   [How the hooks are called](#how-the-hooks-are-called).
   `resctrl_x_enabled(name)` tells a hook whether the feature is enabled:
   `experimental=` named it, and its `init` returned 0. It is false inside the
   feature's own `init`, also in code that `init` calls. So the code that the
   context-switch hook reaches never sees a feature before its `init` is done.
   Name user-visible things (debugfs, log prefix) after `KBUILD_MODNAME`, like
   the rest of the module. Module parameters are `experimental_<name>_*`, and
   they must take effect only with `experimental=<name>`. The framework taints
   the kernel (`C`) when it enables your feature; do not add your own taint
   for that.
4. **Declarations.** Put what the hook patches call in `feature.h`. Sync
   includes it, only for selected features, through the generated
   `resctrl_compat/experimental_headers.h`, after the framework's
   declarations, so inline helpers in `feature.h` can call
   `resctrl_x_enabled()`. Upstream code can also call
   `resctrl_x_enabled(name)`, through `compat/prelude.h`.
5. **Hooks.** Hook patches change only files under `upstream/`; sync rejects
   other paths. Write the hooks without `#ifdef` guards for the build
   selection: unselected features are never applied.
   - `make sync EXPERIMENTAL=<earlier...>` synchronizes the baseline and
     your prerequisites.
   - Sync applies the patches with `patch -p1` from the top of the tree, so
     each file header names the path under `upstream/`, as in `patches/`:

     ```
     --- a/upstream/fs/resctrl/monitor.c
     +++ b/upstream/fs/resctrl/monitor.c
     ```

     After each patch file, sync fails if anything outside `upstream/`
     changed or if `upstream/` has a symlink.
   - To make such a patch, copy `upstream/` twice after `make sync`, before
     a build adds objects to it. Edit the second copy, and run `diff -Nrup`
     in the directory that holds both:

     ```sh
     x=$(mktemp -d) && mkdir "$x/a" "$x/b"
     cp -a upstream "$x/a/" && cp -a upstream "$x/b/"
     # edit "$x"/b/upstream/...
     (cd "$x" && diff -Nrup a/upstream b/upstream) > experimental/<name>/0001-<hook>.patch
     ```

     Start each patch with a description, like `patches/`.
   - Patches must apply with `--fuzz=0`.
   - A feature that needs a hook in `compat/` adds a generic hook there that
     is off by default, as a separate change to the base code with its own
     review. The feature then turns the hook on in its `init`.
6. **Kbuild.** The optional `Kbuild` file is included into the module's
   Kbuild only when the feature is selected. It may:
   - add objects, also files that its patches create in `upstream/`:
     `$(RESCTRL_MODNAME)-y += upstream/fs/resctrl/<file>.o`;
   - set per-object flags, with the full path of the object:
     `CFLAGS_experimental/<name>/<file>.o += -I$(RESCTRL_BUILD_ROOT)/upstream/fs/resctrl`.
     `CFLAGS_<file>.o` is ignored. Two different headers are named
     `internal.h` (`fs/resctrl/` and `arch/x86/resctrl/`), so add such an
     include path per object.

   It must not change `ccflags-y` or `subdir-ccflags-y`: that would change
   the base module's objects too.
7. **Validate.** `make EXPERIMENTAL=<name>` and `make test`; load with and
   without `experimental=<name>`; build together with each compatible feature,
   in both orders. CI builds no feature, so run these yourself.
8. **Lifecycle.** A feature lives until it is promoted to `patches/` and
   `compat/`, upstreamed, or removed.
