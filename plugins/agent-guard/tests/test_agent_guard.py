"""Runs agent-guard.py the way Claude Code does, with the hook event on stdin."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor

HOOK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts", "agent-guard.py")


class Guard(unittest.TestCase):
    def setUp(self):
        self.data = tempfile.mkdtemp(prefix="agent-guard-test-")
        self.addCleanup(shutil.rmtree, self.data, True)

    def call(self, subtype="Explore", turn="t1", tool="Agent", raw=None, cap="3"):
        tool_input = {"prompt": "x"} if subtype is None else {"prompt": "x", "subagent_type": subtype}
        event = raw if raw is not None else json.dumps(
            {"tool_name": tool, "prompt_id": turn, "tool_input": tool_input})
        r = subprocess.run([sys.executable, HOOK], input=event, capture_output=True, text=True,
                           env=dict(os.environ, CLAUDE_PLUGIN_DATA=self.data,
                                    CLAUDE_PLUGIN_OPTION_MAX_PER_TURN=cap))
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"] if r.stdout else None

    def test_general_purpose_is_blocked_named_or_not(self):
        self.assertEqual(self.call("general-purpose"), "deny")
        self.assertEqual(self.call(None), "deny")

    def test_asks_only_past_the_cap(self):
        self.assertEqual([self.call() for _ in range(5)], [None, None, None, "ask", "ask"])

    def test_each_turn_counts_from_zero(self):
        for _ in range(4):
            self.call(turn="t1")
        self.assertIsNone(self.call(turn="t2"))

    def test_agents_started_together_are_all_counted(self):
        with ThreadPoolExecutor(8) as pool:
            answers = list(pool.map(lambda _: self.call(), range(8)))
        self.assertGreaterEqual(answers.count("ask"), 5)
        self.assertEqual(self.call(), "ask")

    def test_bad_input_and_other_tools_pass(self):
        self.assertIsNone(self.call(raw="not json"))
        self.assertIsNone(self.call(tool="Bash"))

    def test_a_cap_that_is_not_a_number_uses_the_default(self):
        self.assertEqual([self.call(cap="") for _ in range(6)], [None] * 5 + ["ask"])


if __name__ == "__main__":
    unittest.main()
