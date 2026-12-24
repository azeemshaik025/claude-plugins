"""Runs edited.py against transcripts written in the shape Claude Code writes them."""
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import edited  # noqa: E402


def call(tool, **tool_input):
    return json.dumps({"type": "assistant", "message": {"content": [
        {"type": "text", "text": "editing"},
        {"type": "tool_use", "name": tool, "input": tool_input}]}})


class EditedFiles(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="edited-test-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.transcript = os.path.join(self.dir, "session.jsonl")

    def write(self, path, lines):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write("\n".join(lines) + "\n")

    def test_edit_write_and_notebook_calls_count(self):
        self.write(self.transcript, [call("Edit", file_path="/r/a.rs", old_string="x", new_string="y"),
                                     call("Write", file_path="/r/b.ts", content="x"),
                                     call("NotebookEdit", notebook_path="/r/c.ipynb")])
        self.assertEqual(edited.edited_files(self.transcript), {"/r/a.rs", "/r/b.ts", "/r/c.ipynb"})

    def test_reads_and_shell_commands_do_not_count(self):
        self.write(self.transcript, [call("Read", file_path="/r/a.rs"),
                                     call("Bash", command="cat /r/b.rs")])
        self.assertEqual(edited.edited_files(self.transcript), set())

    def test_lines_of_another_shape_are_skipped(self):
        self.write(self.transcript, ['{"type":"shape","shape":"tool_use"}', "not json tool_use",
                                     '{"type":"user","message":{"content":"tool_use"}}',
                                     call("Edit", file_path="/r/a.rs")])
        self.assertEqual(edited.edited_files(self.transcript), {"/r/a.rs"})

    def test_subagent_edits_count(self):
        self.write(self.transcript, [call("Edit", file_path="/r/a.rs")])
        self.write(os.path.join(self.dir, "session", "subagents", "agent-1.jsonl"),
                   [call("Write", file_path="/r/b.rs", content="x")])
        self.assertEqual(edited.edited_files(self.transcript), {"/r/a.rs", "/r/b.rs"})

    def test_no_transcript_is_no_files(self):
        self.assertEqual(edited.edited_files(None), set())
        self.assertEqual(edited.edited_files(os.path.join(self.dir, "missing.jsonl")), set())


if __name__ == "__main__":
    unittest.main()
