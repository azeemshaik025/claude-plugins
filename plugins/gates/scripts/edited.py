"""The files a session's Edit and Write calls touched, read from its transcript.

A gate asks for them when the session's folder is not inside a project, as when
it started in a folder that only holds repos. Claude Code writes the transcript
with a delay, so the last calls of a turn can be missing from it.
"""
import glob
import json
import os

TOOLS = ("Edit", "Write", "NotebookEdit")


def calls(path):
    with open(path, errors="replace") as f:
        for line in f:
            if '"tool_use"' not in line:
                continue
            try:
                content = json.loads(line)["message"]["content"]
            except (ValueError, KeyError, TypeError):
                continue     # a record of another shape
            for block in content if isinstance(content, list) else []:
                if isinstance(block, dict) and block.get("type") == "tool_use" \
                        and block.get("name") in TOOLS:
                    yield block.get("input") or {}


def edited_files(transcript):
    if not transcript:
        return set()
    # subagents write their own transcripts in a folder named after the session's
    paths = [transcript] + glob.glob(os.path.splitext(transcript)[0] + "/subagents/*.jsonl")
    files = set()
    for path in paths:
        try:
            for tool_input in calls(path):
                files.add(tool_input.get("file_path") or tool_input.get("notebook_path"))
        except OSError:
            pass
    return files - {None}
