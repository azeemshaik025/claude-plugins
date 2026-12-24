"""Tests for disk_clean.py against real git repos in temp dirs.

Git config is isolated so the user's global config (commit signing, global
excludes) cannot leak in. HOME points at a temp dir, so the script's
STATE constant can never resolve to the real machine during a test.
"""
import contextlib
import io
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HOME = tempfile.mkdtemp()
os.environ.update(
    HOME=HOME, XDG_CONFIG_HOME=os.path.join(HOME, ".config"),
    GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null",
    GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
    GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")

import disk_clean as wc  # noqa: E402


def tearDownModule():
    shutil.rmtree(HOME)


def git(repo, *args):
    subprocess.run(["git", "-C", repo] + list(args), check=True, capture_output=True)


def write(path, text="x\n"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def commit(repo, name):
    write(os.path.join(repo, name))
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", name)


def age(path, days):
    t = time.time() - days * 86400
    os.utime(path, (t, t))


class GitTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.root = os.path.join(self.tmp, "root")
        self.remote = os.path.join(self.tmp, "remote.git")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", self.remote], check=True)
        seed = self.clone(os.path.join(self.tmp, "seed"))
        write(os.path.join(seed, ".gitignore"), "node_modules/\n.env\n")
        git(seed, "add", ".gitignore")
        git(seed, "commit", "-q", "-m", "seed")
        git(seed, "push", "-q", "origin", "main")

    def clone(self, path):
        subprocess.run(["git", "clone", "-q", self.remote, path], check=True, capture_output=True)
        return path

    def assertRefused(self, repo, fragment):
        reasons = wc.refusal_reasons(repo)
        self.assertTrue(any(fragment in r for r in reasons), reasons)


class RefusalReasons(GitTestCase):
    def setUp(self):
        super().setUp()
        self.repo = self.clone(os.path.join(self.root, "repo"))

    def test_clean_pushed_clone_passes(self):
        self.assertEqual(wc.refusal_reasons(self.repo), [])

    def test_clone_behind_its_remote_passes(self):
        other = self.clone(os.path.join(self.tmp, "other"))
        commit(other, "newer")
        git(other, "push", "-q", "origin", "main")
        self.assertEqual(wc.refusal_reasons(self.repo), [])

    def test_ignored_node_modules_only_passes(self):
        write(os.path.join(self.repo, "web", "node_modules", "left-pad", "index.js"))
        self.assertEqual(wc.refusal_reasons(self.repo), [])

    def test_no_remote(self):
        git(self.repo, "remote", "remove", "origin")
        self.assertRefused(self.repo, "no remote")

    def test_untracked_file(self):
        write(os.path.join(self.repo, "notes.txt"))
        self.assertRefused(self.repo, "uncommitted or untracked")

    def test_unpushed_commit(self):
        commit(self.repo, "local")
        self.assertRefused(self.repo, "not on the remote")

    def test_stash(self):
        write(os.path.join(self.repo, ".gitignore"), "changed\n")
        git(self.repo, "stash", "-q")
        self.assertRefused(self.repo, "stash")

    def test_ignored_env_file(self):
        write(os.path.join(self.repo, ".env"), "SECRET=1\n")
        self.assertRefused(self.repo, ".env")

    def test_extra_worktree(self):
        git(self.repo, "worktree", "add", "-q", os.path.join(self.tmp, "wt"), "-b", "wt")
        self.assertRefused(self.repo, "worktree")

    def test_detached_head_with_local_commit(self):
        git(self.repo, "checkout", "-q", "--detach")
        commit(self.repo, "detached")
        self.assertRefused(self.repo, "not on the remote")

    def test_branch_deleted_on_remote_after_push(self):
        git(self.repo, "checkout", "-q", "-b", "feature")
        commit(self.repo, "feature")
        git(self.repo, "push", "-q", "-u", "origin", "feature")
        git(self.repo, "checkout", "-q", "main")
        git(self.remote, "branch", "-q", "-D", "feature")
        self.assertRefused(self.repo, "not on the remote")

    def test_unreachable_remote(self):
        git(self.repo, "remote", "set-url", "origin", os.path.join(self.tmp, "gone.git"))
        self.assertRefused(self.repo, "unreachable")

    def test_does_not_touch_index(self):
        index = os.path.join(self.repo, ".git", "index")
        age(index, 40)
        os.utime(os.path.join(self.repo, ".gitignore"))  # stale stat data invites a refresh
        before = os.stat(index).st_mtime
        wc.refusal_reasons(self.repo)
        self.assertEqual(os.stat(index).st_mtime, before)


def make_idle(repo, days=40):
    for name in ("logs/HEAD", "index", "FETCH_HEAD", "HEAD"):
        path = os.path.join(repo, ".git", name)
        if os.path.exists(path):
            age(path, days)


def make_target(crate, days, tag=True, incremental_kb=0):
    target = os.path.join(crate, "target")
    write(os.path.join(crate, "Cargo.toml"), "[package]\n")
    write(os.path.join(target, "debug", "deps", "libx.rlib"))
    if incremental_kb:
        write(os.path.join(target, "debug", "incremental", "x-1a2b", "dep-graph.bin"),
              "x" * 1024 * incremental_kb)
    if tag:
        write(os.path.join(target, "CACHEDIR.TAG"), "Signature: 8a477f597d28d172789f06886806bc55\n")
    for d, dirs, files in os.walk(target):
        for n in dirs + files:
            age(os.path.join(d, n), days)
    return target


class Run(GitTestCase):
    def setUp(self):
        super().setUp()
        self.state = os.path.join(self.tmp, "state")
        self.out = io.StringIO()
        redirect = contextlib.redirect_stdout(self.out)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)

    def read(self, name):
        with open(os.path.join(self.state, name)) as f:
            return f.read()

    def test_idle_safe_clone_is_deleted_and_restorable(self):
        repo = self.clone(os.path.join(self.root, "org", "safe"))
        make_idle(repo)
        wc.run(self.root, self.state)
        self.assertFalse(os.path.exists(repo))
        line = self.read("restore.log").strip()
        self.assertIn("# main @ ", line)
        command = line.split("  ", 1)[1].split("  #")[0]
        subprocess.run(command, shell=True, check=True, capture_output=True)
        self.assertTrue(os.path.isfile(os.path.join(repo, ".gitignore")))

    def test_idle_clone_with_env_survives_and_is_reported(self):
        repo = self.clone(os.path.join(self.root, "keep"))
        write(os.path.join(repo, ".env"), "SECRET=1\n")
        make_idle(repo)
        wc.run(self.root, self.state)
        self.assertTrue(os.path.exists(repo))
        report = self.read("report.md")
        self.assertIn(repo, report)
        self.assertIn(".env", report)

    def test_safe_clone_not_idle_survives(self):
        repo = self.clone(os.path.join(self.root, "busy"))
        wc.run(self.root, self.state)
        self.assertTrue(os.path.exists(repo))

    def test_clone_nested_in_clone_is_never_deleted(self):
        outer = self.clone(os.path.join(self.root, "outer"))
        inner = self.clone(os.path.join(outer, "vendor", "inner"))
        make_idle(outer)
        make_idle(inner)
        wc.run(self.root, self.state)
        self.assertTrue(os.path.exists(inner))

    def test_clone_a_launchd_agent_runs_from_survives(self):
        repo = self.clone(os.path.join(self.root, "tool"))
        make_idle(repo)
        os.makedirs(wc.LAUNCH_AGENTS)
        self.addCleanup(shutil.rmtree, wc.LAUNCH_AGENTS)
        with open(os.path.join(wc.LAUNCH_AGENTS, "local.tool.plist"), "wb") as f:
            plistlib.dump({"Label": "local.tool", "ProgramArguments":
                           ["/usr/bin/python3", os.path.join(repo, "run.py")]}, f)
        wc.run(self.root, self.state)
        self.assertTrue(os.path.exists(repo))
        self.assertIn("launchd", self.read("report.md"))

    def test_repo_without_remote_is_reported(self):
        repo = self.clone(os.path.join(self.root, "local"))
        git(repo, "remote", "remove", "origin")
        wc.run(self.root, self.state)
        self.assertIn(repo, self.read("report.md").split("## Repos with no remote")[1])

    def test_dry_run_deletes_and_writes_nothing(self):
        repo = self.clone(os.path.join(self.root, "safe"))
        make_idle(repo)
        target = make_target(os.path.join(self.root, "crate"), 10)
        wc.run(self.root, self.state, dry_run=True)
        self.assertTrue(os.path.exists(repo))
        self.assertTrue(os.path.exists(target))
        self.assertFalse(os.path.exists(self.state))
        self.assertIn(repo + ": idle", self.out.getvalue())
        self.assertIn(target + ":", self.out.getvalue())

    def test_target_dirs(self):
        stale = make_target(os.path.join(self.root, "stale"), 10)
        fresh = make_target(os.path.join(self.root, "fresh"), 1)
        untagged = make_target(os.path.join(self.root, "untagged"), 10, tag=False)
        wc.run(self.root, self.state)
        self.assertFalse(os.path.exists(stale))
        self.assertTrue(os.path.exists(fresh))
        self.assertTrue(os.path.exists(untagged))
        self.assertIn(stale, self.read("report.md"))

    def test_target_over_the_cap_is_removed(self):
        target = make_target(os.path.join(self.root, "big"), 0.2)
        with mock.patch.object(wc, "TARGET_CAP_GB", 0):
            wc.run(self.root, self.state)
        self.assertFalse(os.path.exists(target))
        self.assertIn("over the 0 GB cap", self.read("report.md"))

    def test_target_over_the_cap_loses_only_its_incremental_state(self):
        target = make_target(os.path.join(self.root, "big"), 0.2, incremental_kb=300)
        with mock.patch.object(wc, "TARGET_CAP_GB", 0.0001):      # about 100 KB
            wc.run(self.root, self.state)
        self.assertFalse(os.path.exists(os.path.join(target, "debug", "incremental")))
        self.assertTrue(os.path.exists(os.path.join(target, "debug", "deps", "libx.rlib")))
        self.assertIn("of incremental state", self.read("report.md"))

    def test_target_over_the_cap_without_its_incremental_state_is_removed(self):
        target = make_target(os.path.join(self.root, "big"), 0.2, incremental_kb=300)
        with mock.patch.object(wc, "TARGET_CAP_GB", 0):
            wc.run(self.root, self.state)
        self.assertFalse(os.path.exists(target))

    def test_incremental_state_hard_linked_into_deps_frees_nothing(self):
        # cargo links the same file into both folders; deleting one copy frees no space
        target = make_target(os.path.join(self.root, "big"), 0.2, incremental_kb=300)
        deps = os.path.join(target, "debug", "deps")
        os.link(os.path.join(target, "debug", "incremental", "x-1a2b", "dep-graph.bin"),
                os.path.join(deps, "x.o"))
        age(deps, 0.2)
        with mock.patch.object(wc, "TARGET_CAP_GB", 0.0001):
            wc.run(self.root, self.state)
        self.assertFalse(os.path.exists(target))

    def test_dry_run_keeps_incremental_state(self):
        target = make_target(os.path.join(self.root, "big"), 0.2, incremental_kb=300)
        with mock.patch.object(wc, "TARGET_CAP_GB", 0.0001):
            wc.run(self.root, self.state, dry_run=True)
        self.assertTrue(os.path.exists(os.path.join(target, "debug", "incremental")))
        self.assertIn("of incremental state", self.out.getvalue())

    def test_target_over_the_cap_but_just_built_is_kept(self):
        target = make_target(os.path.join(self.root, "busy"), 0)
        with mock.patch.object(wc, "TARGET_CAP_GB", 0):
            wc.run(self.root, self.state)
        self.assertTrue(os.path.exists(target))
        self.assertIn(target, self.read("report.md").split("## Targets over the cap, in use")[1])


class CommandLine(GitTestCase):
    def main(self, *args):
        with mock.patch.object(sys, "argv", ["disk_clean.py", self.root] + list(args)), \
                mock.patch.object(wc, "STATE", os.path.join(self.tmp, "state")), \
                mock.patch.object(wc, "notify"), \
                mock.patch.object(wc, "run_tool") as tool, \
                contextlib.redirect_stdout(io.StringIO()):
            wc.main()
        return tool

    def test_deletes_only_when_told_to(self):
        repo = self.clone(os.path.join(self.root, "safe"))
        make_idle(repo)
        self.main()
        self.assertTrue(os.path.exists(repo))
        self.main("--delete")
        self.assertFalse(os.path.exists(repo))

    def test_leaves_docker_and_homebrew_alone_unless_asked(self):
        os.makedirs(self.root)
        self.main("--delete").assert_not_called()


class LaunchAgent(unittest.TestCase):
    def test_plist(self):
        p = wc.launch_agent(["/x/disk_clean.py", "/c", "--delete"], "/Users/u", "/Users/u/state")
        self.assertEqual(p["Label"], "local.disk-clean")
        self.assertEqual(p["ProgramArguments"],
                         ["/usr/bin/python3", "/x/disk_clean.py", "/c", "--delete"])
        self.assertEqual(p["StartCalendarInterval"], {"Hour": 8, "Minute": 0})
        self.assertIn("/Users/u/.cargo/bin", p["EnvironmentVariables"]["PATH"])
        self.assertEqual(p["StandardErrorPath"], "/Users/u/state/launchd.log")


if __name__ == "__main__":
    unittest.main()
