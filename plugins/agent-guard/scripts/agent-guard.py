#!/usr/bin/env python3
"""PreToolUse guard on the Agent tool.

  1. general-purpose subagents are blocked: they hold the Agent tool, so they can start more agents
  2. past max_per_turn agents in one turn, Claude Code asks you before each further one

Fails open: any internal error exits 0, so a broken guard never wedges a session.
"""
import json
import os
import sys
import tempfile
import time

DEFAULT_MAX = 5
STATE_DIR = os.path.join(os.environ.get("CLAUDE_PLUGIN_DATA") or
                         os.path.join(tempfile.gettempdir(), "agent-guard-%d" % os.getuid()), "turns")
STATE_TTL = 6 * 3600


def decide(decision, reason):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                             "permissionDecision": decision,
                                             "permissionDecisionReason": reason}}))


def turn_count(turn_id):
    """Count this agent and return how many the turn has started, this one included."""
    os.makedirs(STATE_DIR, exist_ok=True)
    now = time.time()
    for name in os.listdir(STATE_DIR):
        path = os.path.join(STATE_DIR, name)
        try:
            if now - os.path.getmtime(path) > STATE_TTL:
                os.remove(path)
        except OSError:
            pass
    safe = "".join(c for c in turn_id if c.isalnum() or c in "-_")[:80] or "unknown"
    path = os.path.join(STATE_DIR, safe)
    # One byte per agent: agents started together run this hook at the same time, and appends don't
    # overwrite each other the way a read and a write back would.
    with open(path, "a") as f:
        f.write(".")
    return os.path.getsize(path)


def max_per_turn():
    try:
        return int(float(os.environ["CLAUDE_PLUGIN_OPTION_MAX_PER_TURN"]))
    except (KeyError, ValueError):
        return DEFAULT_MAX


def main():
    data = json.load(sys.stdin)
    if data.get("tool_name") != "Agent":
        return
    # A call that names no type gets general-purpose.
    subtype = (data.get("tool_input") or {}).get("subagent_type") or "general-purpose"
    if subtype.lower() == "general-purpose":
        decide("deny", "agent-guard: general-purpose agents can start more agents. For research or "
                       "search use Explore, which is read-only and cannot. If the task needs to write, "
                       "do it yourself or use an agent type with a narrower tool list.")
        return
    n, cap = turn_count(str(data.get("prompt_id") or data.get("session_id") or "unknown")), max_per_turn()
    if n > cap:
        decide("ask", "agent-guard: this is agent %d in one turn, and the limit is %d." % (n, cap))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit(0)
