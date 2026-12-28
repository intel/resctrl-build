#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Check the generic experimental feature lifecycle, not any feature.

Compile the real experimental/core.c against mocked kernel primitives, with the
header that sync generates for four features, and check the hook order:
init in the listed order, stop and exit in reverse, and the unwind when an
init fails in the first, a middle or the last feature. Compile it also with
the header for no features, which every default build uses.
"""

import errno
import importlib.util
import os
import pathlib
import shlex
import shutil
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[2]
# The feature that authors copy.
EXAMPLE = ROOT / "tests/fixtures/experimental/example"
# bare has no hooks.
FEATURES = ["bare", "first", "middle", "last"]


def load_helper():
    spec = importlib.util.spec_from_file_location("source_state", ROOT / "scripts/check-source-state.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def build(directory, features):
    """The harness, compiled with the header sync generates for the features."""
    stubs = directory / "stubs/linux"
    stubs.mkdir(parents=True)
    for name in ("bitmap.h", "kernel.h", "module.h", "moduleparam.h", "printk.h", "slab.h", "string.h"):
        (stubs / name).write_text("/* The harness mocks these. */\n")
    (stubs / "types.h").write_text("#include <stdbool.h>\n#include <stdint.h>\ntypedef uint32_t u32;\n")
    fake = directory / "root"
    example = features == ["example"]
    if example:
        shutil.copytree(EXAMPLE, fake / "experimental/example")
        shutil.copy2(ROOT / "experimental/core.h", fake / "experimental/core.h")
    for name in [] if example else features:
        (fake / "experimental" / name).mkdir(parents=True)
        # core.h includes the feature headers after its declarations, so they can use them.
        (fake / "experimental" / name / "feature.h").write_text(
            f"static inline bool {name}_on(void) {{ return resctrl_x_enabled({name}); }}\n")
    # The generated headers include ../../../experimental/: sync puts them in <root>/upstream/.
    generated = fake / "upstream"
    load_helper().write_experimental(generated, features)
    executable = directory / "core_lifecycle"
    command = [*shlex.split(os.environ.get("CC", "cc")), "-std=gnu11", "-Wall", "-Wextra", "-Werror",
               "-Wno-unused-parameter", f"-I{directory / 'stubs'}",
               f"-I{generated / 'include'}", f"-iquote{fake}", f"-iquote{ROOT / 'experimental'}",
               *(["-DHARNESS_EXAMPLE"] if example else ["-DHARNESS_FEATURES"] if features else []),
               str(pathlib.Path(__file__).with_name("core_lifecycle_harness.c")),
               "-o", str(executable)]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode:
        raise AssertionError(f"core harness compilation failed:\n{result.stderr}")
    return executable


def run(executable, parameter, fail="none"):
    return subprocess.run([str(executable), parameter, fail], capture_output=True, text=True)


class CoreLifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory(prefix="resctrl-build-core-test-")
        cls.addClassCleanup(temporary.cleanup)
        cls.executable = build(pathlib.Path(temporary.name), FEATURES)

    def run_case(self, parameter, fail="none"):
        result = run(self.executable, parameter, fail)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        events, ret = result.stdout.strip().rsplit("; ret=", 1)
        return events, int(ret), result.stderr

    def test_nothing_is_enabled_without_the_parameter(self):
        self.assertEqual(self.run_case("")[:2], ("| |", 0))

    def test_init_runs_in_listed_order_and_stop_and_exit_in_reverse(self):
        # The parameter's own order does not matter: the sync order does.
        for parameter in ("last,middle,first", " first , middle,last "):
            with self.subTest(parameter=parameter):
                events, ret, _ = self.run_case(parameter)
                self.assertEqual(ret, 0)
                self.assertEqual(events, "i:first i:middle i:last | s:middle s:first | e:last e:middle e:first")

    def test_only_enabled_features_run_hooks(self):
        self.assertEqual(self.run_case("middle")[:2], ("i:middle | s:middle | e:middle", 0))

    def test_a_failing_first_feature_leaves_nothing_to_undo(self):
        self.assertEqual(self.run_case("first,middle,last", "first")[:2], ("i:first |", -errno.ENOMEM))

    def test_a_failing_middle_feature_stops_and_exits_the_ones_before_it(self):
        # Only the feature that initialized is enabled, until exit.
        self.assertEqual(self.run_case("first,middle,last", "middle")[:2],
                         ("i:first i:middle s:first on:first | e:first", -errno.ENOMEM))

    def test_a_failing_last_feature_unwinds_in_reverse(self):
        self.assertEqual(self.run_case("first,middle,last", "last")[:2],
                         ("i:first i:middle i:last s:middle s:first on:first on:middle | e:middle e:first",
                          -errno.ENOMEM))

    def test_the_kernel_is_tainted_once_a_feature_is_enabled(self):
        for parameter, fail, tainted in (("", "none", False), ("bogus", "none", False),
                                         ("first", "first", False), ("middle", "none", True),
                                         ("bare", "none", True),
                                         # A later init fails: the earlier feature ran already.
                                         ("first,middle", "middle", True)):
            with self.subTest(parameter=parameter, fail=fail):
                stderr = self.run_case(parameter, fail)[2]
                self.assertEqual("add_taint: C\n" in stderr, tainted, stderr)

    def test_the_taint_and_the_warning_come_before_the_enabled_bit(self):
        # middle has index 2: bare, first, middle, last.
        stderr = self.run_case("middle")[2]
        lines = stderr.splitlines()
        order = [lines.index(line) for line in ("add_taint: C", "core_harness: experimental feature middle enabled",
                                                "set_bit: 2")]
        self.assertEqual(order, sorted(order), stderr)
        # A later init fails: the earlier feature ran, and its warning stays.
        stderr = self.run_case("first,middle", "middle")[2]
        self.assertIn("experimental feature first enabled\n", stderr)
        self.assertNotIn("experimental feature middle enabled", stderr)

    def test_the_built_features_are_logged_at_load(self):
        for parameter in ("", "middle", "bogus"):
            with self.subTest(parameter=parameter):
                self.assertIn("experimental features built: bare first middle last\n", self.run_case(parameter)[2])

    def test_unknown_or_unbuilt_features_fail_the_load_without_hooks(self):
        # all is not special: it is a name that is never built.
        built = "(built: bare first middle last)"
        for parameter, message in (("bogus", f"{built}; add bogus to EXPERIMENTAL= in patch order and rebuild"),
                                   ("first,bogus", f"{built}; add bogus to EXPERIMENTAL="),
                                   ("all", f"{built}; add all to EXPERIMENTAL=")):
            with self.subTest(parameter=parameter):
                events, ret, stderr = self.run_case(parameter)
                self.assertEqual((events, ret), ("|", -errno.EINVAL))
                self.assertIn(message, stderr)

    def test_a_feature_without_hooks_is_enabled_and_initialized(self):
        self.assertEqual(self.run_case("bare,middle")[:2], ("i:middle | s:middle | e:middle", 0))
        # It has no init, so it is enabled when the next init runs and fails.
        self.assertEqual(self.run_case("bare,middle", "middle")[:2],
                         ("i:middle on:bare |", -errno.ENOMEM))

    def test_enabling_one_feature_does_not_enable_another(self):
        self.assertEqual(self.run_case("last")[:2], ("i:last | | e:last", 0))


class ExampleFeatureTests(unittest.TestCase):
    """The example feature compiles against core.h, and its gated hook is off until enabled."""

    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory(prefix="resctrl-build-core-test-")
        cls.addClassCleanup(temporary.cleanup)
        cls.executable = build(pathlib.Path(temporary.name), ["example"])

    def test_the_gated_hook_does_something_only_when_enabled(self):
        for parameter, logged in (("", False), ("example", True)):
            with self.subTest(parameter=parameter):
                result = run(self.executable, parameter)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual("example: hook: hello\n" in result.stderr, logged, result.stderr)


class NoFeatureTests(unittest.TestCase):
    """A build without features still has experimental=, and rejects every name."""

    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory(prefix="resctrl-build-core-test-")
        cls.addClassCleanup(temporary.cleanup)
        cls.executable = build(pathlib.Path(temporary.name), [])

    def test_an_empty_parameter_loads(self):
        for parameter in ("", " , "):
            with self.subTest(parameter=parameter):
                result = run(self.executable, parameter)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, "| |; ret=0\n")
                self.assertNotIn("built", result.stderr)

    def test_a_name_fails_the_load_and_names_the_rebuild(self):
        result = run(self.executable, "a")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, f"|; ret={-errno.EINVAL}\n")
        self.assertIn("(built: none); add a to EXPERIMENTAL= in patch order and rebuild", result.stderr)

    def test_all_is_a_name_that_was_not_built(self):
        result = run(self.executable, "all")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, f"|; ret={-errno.EINVAL}\n")
        self.assertIn("(built: none); add all to EXPERIMENTAL=", result.stderr)


if __name__ == "__main__":
    unittest.main()
