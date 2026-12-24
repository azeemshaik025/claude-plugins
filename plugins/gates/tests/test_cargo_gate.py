"""Runs cargo-gate.py against real cargo in throwaway git repos.

Crates have no dependencies, so cargo never touches the network.
"""
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HOOK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts", "cargo-gate.py")
sys.path.insert(0, os.path.dirname(HOOK))   # the gate imports edited.py from its own folder

GIT_ENV = dict(os.environ,
               GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")

GOOD_LIB = "pub fn one() -> i32 { 1 }\n"
BROKEN = "pub fn one() -> i32 { \"not an int\" }\n"
FAILING_UNIT_TEST = "#[cfg(test)]\nmod tests {\n    #[test]\n    fn one_is_two() { assert_eq!(super::one(), 2); }\n}\n"
PASSING_UNIT_TEST = "#[cfg(test)]\nmod tests {\n    #[test]\n    fn one_is_one() { assert_eq!(super::one(), 1); }\n}\n"


def manifest(name):
    return '[package]\nname = "%s"\nversion = "0.1.0"\nedition = "2021"\n' % name


def workspace(*members):
    return "[workspace]\nmembers = [%s]\nresolver = \"2\"\n" % ", ".join('"%s"' % m for m in members)


class Gate(unittest.TestCase):
    def project(self, committed, dirty=None):
        d = tempfile.mkdtemp(prefix="cargo-gate-test-")
        self.addCleanup(shutil.rmtree, d, True)
        self.write(d, committed)
        for cmd in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "init"]):
            subprocess.run(["git", "-C", d] + cmd, env=GIT_ENV, check=True)
        self.write(d, dirty or {})
        return d

    def write(self, root, files):
        for rel, text in files.items():
            path = os.path.join(root, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write(text)

    def run_hook(self, cwd, stop_hook_active=False, transcript=None):
        payload = json.dumps({"cwd": cwd, "stop_hook_active": stop_hook_active,
                              "transcript_path": transcript})
        return subprocess.run([sys.executable, HOOK], input=payload, env=GIT_ENV,
                              capture_output=True, text=True, timeout=300)

    def transcript(self, *edited):
        d = tempfile.mkdtemp(prefix="cargo-gate-test-")
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "session.jsonl")
        with open(path, "w") as f:
            for p in edited:
                f.write(json.dumps({"message": {"content": [
                    {"type": "tool_use", "name": "Edit", "input": {"file_path": p}}]}}) + "\n")
        return path

    def test_parent_folder_checks_the_repo_the_session_edited(self):
        d = self.project({"Cargo.toml": workspace("a"), "a/Cargo.toml": manifest("a"),
                          "a/src/lib.rs": GOOD_LIB},
                         {"a/src/lib.rs": BROKEN})
        r = self.run_hook(os.path.dirname(d),
                          transcript=self.transcript(os.path.join(d, "a/src/lib.rs")))
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("`cargo check` fails in " + os.path.basename(d), r.stderr)

    def test_parent_folder_ignores_a_repo_the_session_did_not_edit(self):
        d = self.project({"Cargo.toml": manifest("app"), "src/lib.rs": GOOD_LIB},
                         {"src/lib.rs": BROKEN})
        r = self.run_hook(os.path.dirname(d),
                          transcript=self.transcript(os.path.join(d, "README.md")))
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_not_a_cargo_project(self):
        d = self.project({"README.md": "hi\n"}, {"main.rs": BROKEN})
        self.assertEqual(self.run_hook(d).returncode, 0)

    def test_stop_hook_active(self):
        d = self.project({"Cargo.toml": manifest("app"), "src/lib.rs": GOOD_LIB},
                         {"src/lib.rs": BROKEN})
        self.assertEqual(self.run_hook(d, stop_hook_active=True).returncode, 0)

    def test_broken_but_nothing_dirty(self):
        d = self.project({"Cargo.toml": manifest("app"), "src/lib.rs": BROKEN},
                         {"notes.txt": "dirty, but not rust\n"})
        self.assertEqual(self.run_hook(d).returncode, 0)

    def test_compile_error_blocks(self):
        d = self.project({"Cargo.toml": manifest("app"), "src/lib.rs": GOOD_LIB},
                         {"src/lib.rs": BROKEN})
        r = self.run_hook(d)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("`cargo check` fails in", r.stderr)
        self.assertIn("src/lib.rs", r.stderr)

    def test_deny_lint_blocks(self):
        d = self.project({"Cargo.toml": manifest("app"), "src/lib.rs": GOOD_LIB},
                         {"src/lib.rs": "pub fn same(x: i32) -> bool { x == x }\n"})
        r = self.run_hook(d)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("`cargo clippy` fails in", r.stderr)
        self.assertIn("src/lib.rs:1:31: error: equal expressions", r.stderr)

    def test_clippy_warning_passes(self):
        d = self.project({"Cargo.toml": manifest("app"), "src/lib.rs": GOOD_LIB},
                         {"src/lib.rs": "pub fn one() -> i32 { return 1; }\n"})
        r = self.run_hook(d)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_failing_unit_test_blocks(self):
        d = self.project({"Cargo.toml": manifest("app"), "src/lib.rs": GOOD_LIB},
                         {"src/lib.rs": GOOD_LIB + FAILING_UNIT_TEST})
        r = self.run_hook(d)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("`cargo test` fails in", r.stderr)
        self.assertIn("one_is_two", r.stderr)

    def test_failing_unit_test_in_unchanged_crate_passes(self):
        d = self.project({"Cargo.toml": workspace("a", "b"),
                          "a/Cargo.toml": manifest("a"), "a/src/lib.rs": GOOD_LIB,
                          "b/Cargo.toml": manifest("b"),
                          "b/src/lib.rs": GOOD_LIB + FAILING_UNIT_TEST},
                         {"a/src/lib.rs": "pub fn two() -> i32 { 2 }\n"})
        r = self.run_hook(d)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_failing_integration_test_passes(self):
        d = self.project({"Cargo.toml": manifest("app"), "src/lib.rs": GOOD_LIB},
                         {"src/lib.rs": GOOD_LIB + PASSING_UNIT_TEST,
                          "tests/it.rs": "#[test]\nfn needs_docker() { assert_eq!(app::one(), 2); }\n"})
        r = self.run_hook(d)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_binary_only_crate_passes(self):
        d = self.project({"Cargo.toml": manifest("app"), "src/main.rs": "fn main() {}\n"},
                         {"src/main.rs": "fn main() { println!(\"hi\"); }\n"})
        r = self.run_hook(d)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_spent_budget_fails_open(self):
        d = self.project({"Cargo.toml": manifest("app"), "src/lib.rs": GOOD_LIB},
                         {"src/lib.rs": BROKEN})
        spec = importlib.util.spec_from_file_location("cargo_gate", HOOK)
        gate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gate)
        gate.CARGO_TIMEOUT = 0
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps({"cwd": d}))), \
                mock.patch.dict(os.environ, GIT_ENV):
            self.assertEqual(gate.main(), 0)


if __name__ == "__main__":
    unittest.main()
