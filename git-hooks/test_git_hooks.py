"""Commits in throwaway repos that use this folder as core.hooksPath. Needs gitleaks."""
import os
import random
import shutil
import string
import subprocess
import tempfile
import unittest

HOOKS = os.path.dirname(os.path.abspath(__file__))
ENV = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
           GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
           GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")


class Hooks(unittest.TestCase):
    def setUp(self):
        self.repo = tempfile.mkdtemp(prefix="git-hooks-test-")
        self.addCleanup(shutil.rmtree, self.repo, True)
        self.git("init", "-q")
        self.git("config", "core.hooksPath", HOOKS)

    def git(self, *args):
        return subprocess.run(["git", "-C", self.repo] + list(args), env=ENV, capture_output=True, text=True)

    def commit(self, text):
        with open(os.path.join(self.repo, "a.txt"), "w") as f:
            f.write(text)
        self.git("add", "a.txt")
        return self.git("commit", "-qm", "x")

    def own_hook(self, name, body):
        path = os.path.join(self.repo, ".git", "hooks", name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write("#!/bin/sh\n" + body)
        os.chmod(path, 0o755)

    def test_a_clean_commit_passes(self):
        r = self.commit("hello\n")
        self.assertEqual(r.returncode, 0, r.stderr)

    @unittest.skipUnless(shutil.which("gitleaks"), "gitleaks is not installed")
    def test_a_secret_is_refused(self):
        token = "ghp_" + "".join(random.choices(string.ascii_letters + string.digits, k=36))
        r = self.commit("token = '%s'\n" % token)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("looks like a secret", r.stderr)
        self.assertNotIn(token, r.stdout + r.stderr)

    def test_the_repos_own_hooks_still_run(self):
        self.own_hook("commit-msg", "echo own commit-msg ran >&2; exit 1\n")
        self.assertIn("own commit-msg ran", self.commit("hello\n").stderr)
        self.own_hook("pre-commit", "echo own pre-commit ran >&2; exit 1\n")
        self.assertIn("own pre-commit ran", self.commit("hello\n").stderr)


if __name__ == "__main__":
    unittest.main()
