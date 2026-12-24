"""Runs ts-gate.py in throwaway git repos.

`tsc` is a stand-in script in each project's node_modules/.bin, so no test needs
TypeScript or the network. Test scripts run through the real npm and bun.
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

HOOK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts", "ts-gate.py")
sys.path.insert(0, os.path.dirname(HOOK))   # the gate imports edited.py from its own folder

GIT_ENV = dict(os.environ,
               GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")

GOOD = "export const one: number = 1;\n"
EDITED = "export const one: number = 2;\n"
TYPE_ERROR = "src/a.ts(1,7): error TS2322: Type 'string' is not assignable to type 'number'."
TSC_FAILS = "#!/bin/sh\necho \"%s\"\nexit 2\n" % TYPE_ERROR
TSC_PASSES = "#!/bin/sh\nexit 0\n"
TSC_BAD_CONFIG = "#!/bin/sh\necho \"error TS5023: Unknown compiler option 'nope'.\"\nexit 1\n"
TSC = "node_modules/.bin/tsc"


def package(test=None):
    return json.dumps({"name": "app", "scripts": {"test": test} if test else {}})


class Gate(unittest.TestCase):
    def project(self, committed, dirty=None):
        d = tempfile.mkdtemp(prefix="ts-gate-test-")
        self.addCleanup(shutil.rmtree, d, True)
        self.write(d, dict(committed, **{".gitignore": "node_modules/\n"}))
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
            if rel.endswith(TSC):
                os.chmod(path, 0o755)

    def run_hook(self, cwd, stop_hook_active=False, transcript=None):
        payload = json.dumps({"cwd": cwd, "stop_hook_active": stop_hook_active,
                              "transcript_path": transcript})
        return subprocess.run([sys.executable, HOOK], input=payload, env=GIT_ENV,
                              capture_output=True, text=True, timeout=300)

    def transcript(self, *edited):
        d = tempfile.mkdtemp(prefix="ts-gate-test-")
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "session.jsonl")
        with open(path, "w") as f:
            for p in edited:
                f.write(json.dumps({"message": {"content": [
                    {"type": "tool_use", "name": "Edit", "input": {"file_path": p}}]}}) + "\n")
        return path

    def test_parent_folder_checks_the_repo_the_session_edited(self):
        d = self.project({"tsconfig.json": "{}", "src/a.ts": GOOD},
                         {"src/a.ts": EDITED, TSC: TSC_FAILS})
        r = self.run_hook(os.path.dirname(d),
                          transcript=self.transcript(os.path.join(d, "src/a.ts")))
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("`tsc --noEmit` fails in " + os.path.basename(d), r.stderr)

    def test_parent_folder_ignores_a_repo_the_session_did_not_edit(self):
        d = self.project({"tsconfig.json": "{}", "src/a.ts": GOOD},
                         {"src/a.ts": EDITED, TSC: TSC_FAILS})
        r = self.run_hook(os.path.dirname(d),
                          transcript=self.transcript(os.path.join(d, "README.md")))
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_not_a_typescript_project(self):
        d = self.project({"README.md": "hi\n"}, {"a.ts": GOOD, TSC: TSC_FAILS})
        self.assertEqual(self.run_hook(d).returncode, 0)

    def test_stop_hook_active(self):
        d = self.project({"tsconfig.json": "{}", "src/a.ts": GOOD},
                         {"src/a.ts": EDITED, TSC: TSC_FAILS})
        self.assertEqual(self.run_hook(d, stop_hook_active=True).returncode, 0)

    def test_broken_but_nothing_dirty(self):
        d = self.project({"tsconfig.json": "{}", "src/a.ts": GOOD},
                         {"notes.txt": "dirty, but not typescript\n", TSC: TSC_FAILS})
        self.assertEqual(self.run_hook(d).returncode, 0)

    def test_type_error_blocks(self):
        d = self.project({"tsconfig.json": "{}", "src/a.ts": GOOD},
                         {"src/a.ts": EDITED, TSC: TSC_FAILS})
        r = self.run_hook(d)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("`tsc --noEmit` fails in", r.stderr)
        self.assertIn(TYPE_ERROR, r.stderr)

    def test_new_file_in_a_new_folder_blocks(self):
        d = self.project({"tsconfig.json": "{}", "src/a.ts": GOOD},
                         {"src/widgets/b.tsx": GOOD, TSC: TSC_FAILS})
        self.assertEqual(self.run_hook(d).returncode, 2)

    def test_config_error_passes(self):
        d = self.project({"tsconfig.json": "{}", "src/a.ts": GOOD},
                         {"src/a.ts": EDITED, TSC: TSC_BAD_CONFIG})
        r = self.run_hook(d)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_dependencies_not_installed_passes(self):
        d = self.project({"tsconfig.json": "{}", "package.json": package("exit 1"),
                          "package-lock.json": "{}", "src/a.ts": GOOD},
                         {"src/a.ts": EDITED})
        r = self.run_hook(d)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_error_in_unchanged_project_passes(self):
        d = self.project({"a/tsconfig.json": "{}", "a/src/a.ts": GOOD,
                          "b/tsconfig.json": "{}", "b/src/a.ts": GOOD},
                         {"a/src/a.ts": EDITED, "a/" + TSC: TSC_PASSES, "b/" + TSC: TSC_FAILS})
        r = self.run_hook(d)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_tsc_hoisted_to_the_repo_root_is_found(self):
        d = self.project({"web/tsconfig.json": "{}", "web/src/a.ts": GOOD},
                         {"web/src/a.ts": EDITED, TSC: TSC_FAILS})
        self.assertEqual(self.run_hook(d).returncode, 2)

    def test_failing_test_script_blocks(self):
        d = self.project({"tsconfig.json": "{}", "package.json": package("echo boom; exit 1"),
                          "package-lock.json": "{}", "src/a.ts": GOOD},
                         {"src/a.ts": EDITED, TSC: TSC_PASSES})
        r = self.run_hook(d)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("`npm test` fails in", r.stderr)
        self.assertIn("boom", r.stderr)

    def test_test_script_runs_with_ci_set(self):
        # CI=1 is what stops vitest and jest from starting in watch mode.
        d = self.project({"tsconfig.json": "{}", "package.json": package('test "$CI" = 1'),
                          "package-lock.json": "{}", "src/a.ts": GOOD},
                         {"src/a.ts": EDITED, TSC: TSC_PASSES})
        r = self.run_hook(d)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_bun_project_runs_bun(self):
        d = self.project({"tsconfig.json": "{}", "package.json": package("echo boom; exit 1"),
                          "bun.lock": "{}", "src/a.ts": GOOD},
                         {"src/a.ts": EDITED, TSC: TSC_PASSES})
        r = self.run_hook(d)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("`bun run test` fails in", r.stderr)

    def load(self):
        spec = importlib.util.spec_from_file_location("ts_gate", HOOK)
        gate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gate)
        return gate

    def test_the_lockfile_names_the_package_manager(self):
        for lock, cmd in (("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn")):
            d = self.project({"package.json": package("vitest"), lock: ""}, {TSC: TSC_PASSES})
            self.assertEqual(self.load().test_command(d, d), [cmd, "test"])

    def test_spent_budget_fails_open(self):
        d = self.project({"tsconfig.json": "{}", "src/a.ts": GOOD},
                         {"src/a.ts": EDITED, TSC: TSC_FAILS})
        gate = self.load()
        gate.TS_TIMEOUT = 0
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps({"cwd": d}))), \
                mock.patch.dict(os.environ, GIT_ENV):
            self.assertEqual(gate.main(), 0)


if __name__ == "__main__":
    unittest.main()
