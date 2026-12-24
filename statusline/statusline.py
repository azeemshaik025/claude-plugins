#!/usr/bin/env python3
"""Status line: where you are, what it is costing, how full the context is.

The context bar is the point. It turns "should I /clear?" from a guess into a
number you can see, which is the whole discipline.
"""
import json
import os
import subprocess
import sys

R = "\033[0m"
DIM = "\033[2m"
BOLD = "\033[1m"
GREEN, YELLOW, RED, BLUE, MAGENTA = (
    "\033[32m", "\033[33m", "\033[31m", "\033[34m", "\033[35m",
)


def git_branch(cwd):
    try:
        out = subprocess.run(
            ["git", "-C", cwd, "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True, text=True, timeout=1,
        )
        if out.returncode == 0:
            b = out.stdout.strip()
            dirty = subprocess.run(
                ["git", "-C", cwd, "status", "--porcelain"],
                capture_output=True, text=True, timeout=1,
            ).stdout.strip()
            return b + ("*" if dirty else "")
    except Exception:
        pass
    return None


def bar(pct, width=10):
    filled = int(round(pct / 100 * width))
    colour = GREEN if pct < 50 else (YELLOW if pct < 75 else RED)
    return f"{colour}{'▓' * filled}{DIM}{'░' * (width - filled)}{R}{colour} {pct}%{R}"


try:
    d = json.load(sys.stdin)
except Exception:
    sys.exit(0)

parts = []

cwd = (d.get("workspace") or {}).get("current_dir") or os.getcwd()
parts.append(f"{BOLD}{BLUE}{os.path.basename(cwd)}{R}")

br = git_branch(cwd)
if br:
    parts.append(f"{MAGENTA}⎇ {br}{R}")

model = (d.get("model") or {}).get("display_name")
if model:
    parts.append(f"{DIM}{model}{R}")

cw = d.get("context_window") or {}
pct = cw.get("used_percentage")
if pct is not None:
    parts.append(bar(int(pct)))

cost = (d.get("cost") or {}).get("total_cost_usd")
if cost:
    parts.append(f"{DIM}${cost:.2f}{R}")

sys.stdout.write(f" {DIM}│{R} ".join(parts))
