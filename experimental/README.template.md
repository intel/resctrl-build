# <name>

<One paragraph: the summary of feature.json, then what problem it solves.>

## Status

- Stage: prototype | ready for evaluation
- Owner:
- Tracking issue:
- Plan to leave experimental: promote | upstream | drop, and when to decide

## Requirements

- CPUs and platforms:
- Kernels:
- Other features: which to list before this one in `EXPERIMENTAL=`, and which
  must also be enabled at load.

## Build

```sh
make EXPERIMENTAL=<earlier...>,<name>
```

## Enable

`experimental=<name>`, with these parameters:

| Parameter | Type | Default | Meaning |
|---|---|---|---|
| `experimental_<name>_...` | | | |

## What changes

New or changed files under `/sys/fs/resctrl` and debugfs, log lines, and the
user-space tools in `tools/`.

## Check that it works

Commands and the expected output.

## Turn it off

How to unload, and what stays after unload.

## Limits and known issues

## Security impact

What the feature exposes or sends, and which privileges it needs. The security
review of the feature starts here ([Security guide](../../docs/security.md#experimental-features)).

## Tests

The unit tests in `tests/unit/test_<name>_*.py`, and how the feature was
tested on hardware.
