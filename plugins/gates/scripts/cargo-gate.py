#!/usr/bin/env python3
"""Stop hook: refuse to end a turn on a Rust repo that fails its quick checks.

In order, sharing one CARGO_TIMEOUT budget:
  1. `cargo check` on the whole workspace
  2. `cargo clippy` on the crates holding a dirty .rs file; only deny-level
     lints block, and a missing clippy skips the step
  3. their unit tests (`cargo test --lib`)

Inert unless all of these hold:
  - the turn already blocked once (stop_hook_active) -> let it end, never loop
  - cwd sits inside a cargo project, or the session edited a .rs file in one
  - at least one .rs file is dirty in git

Fails open everywhere else: a broken or slow gate must never wedge a session.
"""
import json
import os
import re
import subprocess
import sys
import time

import edited

CARGO_TIMEOUT = 110


def out(msg):
    sys.stderr.write(msg + "\n")


def cargo_root(start):
    d = os.path.abspath(start)
    while True:
        if os.path.isfile(os.path.join(d, "Cargo.toml")):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def top_cargo_root(path):
    # The highest Cargo.toml in the file's repo: the workspace, not the member crate.
    d = os.path.dirname(os.path.realpath(path))
    top = subprocess.run(["git", "-C", d, "rev-parse", "--show-toplevel"],
                         capture_output=True, text=True, timeout=10)
    if top.returncode != 0:
        return None
    top, root = os.path.realpath(top.stdout.strip()), None
    while os.path.commonpath([d, top]) == top:
        if os.path.isfile(os.path.join(d, "Cargo.toml")):
            root = d
        if d == top:
            break
        d = os.path.dirname(d)
    return root


def session_roots(transcript):
    roots = {top_cargo_root(p) for p in edited.edited_files(transcript) if p.endswith(".rs")}
    return sorted(roots - {None})


def dirty_rust(root):
    try:
        top = subprocess.run(["git", "-C", root, "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True, timeout=10)
        r = subprocess.run(["git", "-C", root, "status", "--porcelain"],
                           capture_output=True, text=True, timeout=10)
    except Exception:
        return None          # not a git repo, or git is slow: check anyway
    if top.returncode != 0 or r.returncode != 0:
        return None
    # porcelain paths are relative to the repo top; a rename reads "old -> new"
    paths = [line[3:].split(" -> ")[-1].strip('"') for line in r.stdout.splitlines()]
    return [os.path.join(top.stdout.strip(), p) for p in paths if p.endswith(".rs")]


def crate_name(manifest):
    if not os.path.isfile(manifest):
        return None
    in_package = False
    with open(manifest) as f:
        for line in f:
            line = line.strip()
            if line.startswith("["):
                in_package = line == "[package]"
            elif in_package:
                m = re.match(r"""name\s*=\s*["']([^"']+)""", line)
                if m:
                    return m.group(1)
    return None


def changed_crates(root, paths):
    # Stay under root: a dirty file elsewhere in the repo may belong to another
    # cargo project, and `-p` with a foreign crate would fail and block falsely.
    root = os.path.realpath(root)
    crates = set()
    for p in paths:
        d = os.path.dirname(os.path.realpath(p))
        while os.path.commonpath([d, root]) == root:
            name = crate_name(os.path.join(d, "Cargo.toml"))
            if name:
                crates.add(name)
                break
            d = os.path.dirname(d)
    return sorted(crates)


def cargo(root, args, deadline):
    return subprocess.run(["cargo"] + args, cwd=root, capture_output=True, text=True,
                          timeout=deadline - time.monotonic())


def block(what, root, lines):
    out("BLOCKED by cargo-gate: `" + what + "` fails in " + os.path.basename(root) +
        ". Fix it before ending the turn.\n" + "\n".join(lines[:25]))
    return 2


def error_lines(text):
    return [l for l in text.splitlines() if ": error" in l or l.startswith("error")]


def gate(root, dirty, deadline):
    r = cargo(root, ["check", "--workspace", "--all-targets",
                     "--message-format", "short"], deadline)
    if r.returncode != 0:
        return block("cargo check", root, error_lines(r.stderr))

    crates = changed_crates(root, dirty or [])
    if not crates:
        return 0
    packages = [arg for c in crates for arg in ("-p", c)]

    # clippy exits non-zero only when a deny-level lint fires; warnings pass
    r = cargo(root, ["clippy"] + packages + ["--all-targets", "--message-format", "short"],
              deadline)
    clippy_missing = "no such command" in r.stderr or "is not installed" in r.stderr
    if r.returncode != 0 and not clippy_missing:
        return block("cargo clippy", root, error_lines(r.stderr))

    # --lib only: integration tests often need a database or Docker
    r = cargo(root, ["test"] + packages + ["--lib"], deadline)
    if r.returncode == 0 or "no library targets found" in r.stderr:
        return 0
    failed = [l for l in r.stdout.splitlines() if l.endswith(" ... FAILED")]
    return block("cargo test", root, failed or error_lines(r.stderr))


def main():
    try:
        data = json.load(sys.stdin)
        if data.get("stop_hook_active"):
            return 0
        root = cargo_root(data.get("cwd") or os.getcwd())
        # A session that stands in a folder of repos has no project of its own:
        # check the ones it edited.
        roots = [root] if root else session_roots(data.get("transcript_path"))
        deadline = time.monotonic() + CARGO_TIMEOUT
        for root in roots:
            dirty = dirty_rust(root)
            if dirty == []:
                continue
            code = gate(root, dirty, deadline)
            if code:
                return code
        return 0
    except Exception:
        return 0             # cargo missing, budget spent, or anything unforeseen


if __name__ == "__main__":
    sys.exit(main())
