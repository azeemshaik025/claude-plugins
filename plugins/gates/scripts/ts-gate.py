#!/usr/bin/env python3
"""Stop hook: refuse to end a turn on a TypeScript project that fails its quick checks.

For each project holding a dirty TypeScript file (the nearest folder with a
tsconfig.json), in order, sharing one TS_TIMEOUT budget:
  1. `tsc --noEmit` with the project's own tsc; only an error in a file blocks
  2. the `test` script from its package.json, with CI=1, through the package
     manager its lockfile names

Inert unless all of these hold:
  - the turn already blocked once (stop_hook_active) -> let it end, never loop
  - cwd sits inside a git repo, or the session edited a TypeScript file in one
  - at least one TypeScript file is dirty in git

A step that cannot run is skipped: no tsc, or dependencies not installed.
Fails open everywhere else: a broken or slow gate must never wedge a session.
"""
import json
import os
import re
import subprocess
import sys
import time

import edited

TS_TIMEOUT = 110
RUNNERS = {"bun.lock": ["bun", "run", "test"], "bun.lockb": ["bun", "run", "test"],
           "pnpm-lock.yaml": ["pnpm", "test"], "yarn.lock": ["yarn", "test"],
           "package-lock.json": ["npm", "test"]}
SUFFIXES = (".ts", ".tsx", ".mts", ".cts")


def out(msg):
    sys.stderr.write(msg + "\n")


def repo_top(folder):
    r = subprocess.run(["git", "-C", folder, "rev-parse", "--show-toplevel"],
                       capture_output=True, text=True, timeout=10)
    return r.stdout.strip() if r.returncode == 0 else None


def session_tops(transcript):
    tops = {repo_top(os.path.dirname(p)) for p in edited.edited_files(transcript)
            if p.endswith(SUFFIXES)}
    return sorted(tops - {None})


def dirty_ts(top):
    # all: a new file in a new folder would otherwise be listed as the folder alone
    r = subprocess.run(["git", "-C", top, "status", "--porcelain", "--untracked-files=all"],
                       capture_output=True, text=True, timeout=10)
    if r.returncode != 0:
        return []
    # porcelain paths are relative to the repo top; a rename reads "old -> new"
    paths = [line[3:].split(" -> ")[-1].strip('"') for line in r.stdout.splitlines()]
    return [os.path.join(top, p) for p in paths if p.endswith(SUFFIXES)]


def project_dir(path, top):
    d = os.path.dirname(path)
    while os.path.commonpath([d, top]) == top:
        if os.path.isfile(os.path.join(d, "tsconfig.json")):
            return d
        if d == top:
            break
        d = os.path.dirname(d)
    return None


def find_up(project, top, rel):
    # A workspace hoists node_modules and the lockfile to a folder above the package.
    d = project
    while True:
        path = os.path.join(d, rel)
        if os.path.exists(path):
            return path
        if d == top:
            return None
        d = os.path.dirname(d)


def test_command(project, top):
    try:
        with open(os.path.join(project, "package.json")) as f:
            scripts = json.load(f).get("scripts") or {}
    except (OSError, ValueError):
        return None
    if not scripts.get("test") or not find_up(project, top, "node_modules"):
        return None
    return next((cmd for lock, cmd in RUNNERS.items() if find_up(project, top, lock)), None)


def run(cmd, cwd, deadline, env=None):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, env=env,
                          timeout=deadline - time.monotonic())


def block(what, project, lines):
    out("BLOCKED by ts-gate: `" + what + "` fails in " + os.path.basename(project) +
        ". Fix it before ending the turn.\n" + "\n".join(lines[:25]))
    return 2


def type_errors(text):
    return [l for l in text.splitlines() if re.search(r"\(\d+,\d+\): error TS\d+", l)]


def gate(top, dirty, deadline):
    for project in sorted({p for p in (project_dir(f, top) for f in dirty) if p}):
        tsc = find_up(project, top, "node_modules/.bin/tsc")
        if tsc:
            r = run([tsc, "--noEmit", "--pretty", "false", "-p", project], project, deadline)
            # No file in the error means a tsconfig this command does not suit, not a bad edit.
            errors = type_errors(r.stdout)
            if r.returncode != 0 and errors:
                return block("tsc --noEmit", project, errors)

        cmd = test_command(project, top)
        if cmd:
            # CI=1 keeps vitest and jest out of watch mode
            r = run(cmd, project, deadline, dict(os.environ, CI="1"))
            if r.returncode != 0:
                return block(" ".join(cmd), project, (r.stdout + r.stderr).splitlines()[-25:])
    return 0


def main():
    try:
        data = json.load(sys.stdin)
        if data.get("stop_hook_active"):
            return 0
        top = repo_top(data.get("cwd") or os.getcwd())
        # A session that stands in a folder of repos has no repo of its own:
        # check the ones it edited.
        tops = [top] if top else session_tops(data.get("transcript_path"))
        deadline = time.monotonic() + TS_TIMEOUT
        for top in tops:
            dirty = dirty_ts(top)
            if dirty:
                code = gate(top, dirty, deadline)
                if code:
                    return code
        return 0
    except Exception:
        return 0             # git or a runner missing, budget spent, or anything unforeseen


if __name__ == "__main__":
    sys.exit(main())
