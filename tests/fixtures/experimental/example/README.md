# example

An example for feature authors, written from
[the template](../../../../experimental/README.template.md): one parameter and
one gated hook. It changes nothing in resctrl.

## Status

- Stage: example only; it is not a feature of the module.
- Owner: the owners of `/experimental/`.

## Requirements

Any CPU and kernel the module supports. It needs no other feature.

## Build

To try it, copy this directory to `experimental/example/`, then:

```sh
make EXPERIMENTAL=example
```

## Enable

`experimental=example`, with this parameter:

| Parameter | Type | Default | Meaning |
|---|---|---|---|
| `experimental_example_message` | string | `hello` | Text the hook logs |

## What changes

The module logs `example: init` at load and `example: exit` at unload. No hook
patch calls `resctrl_x_example_hook()`; a real feature adds one (see
[Adding an experimental feature](../../../../experimental/README.md#steps)).

## Check that it works

```console
$ sudo dmesg | grep example
resctrl_compat: example: init
resctrl_compat: experimental feature example enabled
```

## Turn it off

Unload the module, and load it without `experimental=example`. Nothing stays.

## Limits and known issues

None.

## Security impact

None: it logs a line that root chose.

## Tests

`tests/unit/test_core_lifecycle.py` compiles it against `core.h`, and
`tests/unit/test_source_sync.py` synchronizes it.
