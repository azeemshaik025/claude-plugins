#!/usr/bin/env python3
"""Disk cleanup for developers: idle git clones and stale Rust target dirs.

A clone under ROOT is deleted only when it has been idle CLONE_IDLE_DAYS and
`git clone` can recreate everything in it (see refusal_reasons). Every
deletion leaves a runnable line in STATE/restore.log first.

Fails closed on clones: a git command that fails or times out, or a remote
that does not answer, keeps the clone. Each step fails on its own: an error is
recorded in STATE/report.md and the remaining steps still run.

  disk_clean.py ~/code            print what would be deleted; change nothing
  disk_clean.py ~/code --delete   delete it
  disk_clean.py ~/code --install  load a launchd agent that runs --delete every day at 08:00

  --docker  also remove unused Docker images and build cache older than 7 days
  --brew    also run `brew cleanup --prune=7`
"""
import argparse
import datetime
import glob
import os
import plistlib
import shlex
import shutil
import subprocess
import time

HOME = os.path.expanduser("~")
STATE = os.path.expanduser("~/.local/state/disk-clean")
LAUNCH_AGENTS = os.path.expanduser("~/Library/LaunchAgents")
CLONE_IDLE_DAYS = 30
ARTIFACT_DAYS = 7
TARGET_CAP_GB = 30
TARGET_BUSY_MINUTES = 60
REGENERABLE = {"target", "node_modules", "dist", "build", "out", ".next", ".turbo",
               ".venv", "venv", "__pycache__", ".pytest_cache", ".mypy_cache",
               ".ruff_cache", "coverage", ".DS_Store", ".cache", ".gradle"}

GIT_TIMEOUT = 60
LS_REMOTE_TIMEOUT = 30
TOOL_TIMEOUT = 900
LABEL = "local.disk-clean"
IDLE_MARKERS = ("logs/HEAD", "index", "FETCH_HEAD", "HEAD")
DOCKER_PRUNE = [["docker", "image", "prune", "-a", "--filter", "until=168h", "-f"],
                ["docker", "builder", "prune", "-a", "--filter", "until=168h", "-f"]]


def git(repo, *args, timeout=GIT_TIMEOUT):
    """Return stdout, or None if git failed or timed out."""
    # GIT_OPTIONAL_LOCKS=0 stops `git status` refreshing .git/index, which
    # would otherwise make every clone we inspect look freshly used. No
    # credential or ssh prompt may block: under launchd nobody answers it.
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0",
               GIT_SSH_COMMAND="ssh -o BatchMode=yes")
    try:
        r = subprocess.run(["git", "-C", repo] + list(args), env=env, capture_output=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 else None


def remotes(repo):
    out = git(repo, "remote")
    return None if out is None else out.split()


def status_entries(out):
    """Yield (code, path) from `git status --porcelain -z`."""
    fields = iter(out.split("\0"))
    for f in fields:
        if not f:
            continue
        yield f[:2], f[3:]
        if f[0] in "RC":
            next(fields, None)   # the rename source path


def refusal_reasons(repo):
    reasons = []
    names = remotes(repo)
    if names is None:
        reasons.append("git remote failed")
    elif not names:
        reasons.append("no remote configured")

    # Plain --ignored collapses a directory holding only ignored files to that
    # directory (web/node_modules/ shows as web/); matching names the path the
    # ignore pattern actually hit.
    out = git(repo, "status", "--porcelain", "-z", "--ignored=matching")
    if out is None:
        reasons.append("git status failed")
    else:
        entries = list(status_entries(out))
        if any(code != "!!" for code, _ in entries):
            reasons.append("uncommitted or untracked changes")
        kept = [p for code, p in entries
                if code == "!!" and p.rstrip("/").rsplit("/", 1)[-1] not in REGENERABLE]
        if kept:
            more = " and %d more" % (len(kept) - 3) if len(kept) > 3 else ""
            reasons.append("ignored files a clone will not restore: " +
                           ", ".join(kept[:3]) + more)

    out = git(repo, "stash", "list")
    if out is None:
        reasons.append("git stash list failed")
    elif out.strip():
        reasons.append("stashes")

    out = git(repo, "worktree", "list", "--porcelain")
    if out is None:
        reasons.append("git worktree list failed")
    elif sum(l.startswith("worktree ") for l in out.splitlines()) > 1:
        reasons.append("extra worktrees")

    if os.path.isdir(os.path.join(repo, ".git", "modules")):
        reasons.append("submodules")

    if names:
        reasons += unpushed_reasons(repo, names)
    return reasons


def unpushed_reasons(repo, names):
    # Only tracking refs for branches the remote still has count as pushed, so
    # a branch deleted on the remote after its push is not mistaken for safe.
    pushed, answered = [], False
    for name in names:
        heads = git(repo, "ls-remote", "--heads", name, timeout=LS_REMOTE_TIMEOUT)
        if heads is None:
            continue
        local = git(repo, "for-each-ref", "--format=%(refname)", "refs/remotes/%s/" % name)
        if local is None:
            return ["git for-each-ref failed"]
        answered = True
        live = {"refs/remotes/%s/%s" % (name, l.split("\t", 1)[1][len("refs/heads/"):])
                for l in heads.splitlines()}
        pushed += sorted(live & set(local.split()))
    if not answered:
        return ["remote unreachable"]
    out = git(repo, "rev-list", "--count", "HEAD", "--branches", "--not", *pushed)
    if out is None:
        return ["git rev-list failed"]
    if int(out) > 0:
        return ["%d commits not on the remote" % int(out)]
    return []


def find_repos(root, depth=4):
    """Return clones up to depth levels below root, never looking inside one."""
    found = []
    try:
        entries = list(os.scandir(root))
    except OSError:
        return found
    for e in entries:
        if not e.is_dir(follow_symlinks=False):
            continue
        if os.path.isdir(os.path.join(e.path, ".git")):
            found.append(e.path)
        elif depth > 1:
            found += find_repos(e.path, depth - 1)
    return sorted(found)


def idle_days(repo, now):
    paths = [os.path.join(repo, ".git", n) for n in IDLE_MARKERS]
    return (now - max(os.stat(p).st_mtime for p in paths if os.path.exists(p))) / 86400


def rmtree_inside(path, root):
    real, top = os.path.realpath(path), os.path.realpath(root)
    if os.path.islink(path) or real == top or os.path.commonpath([real, top]) != top:
        raise RuntimeError("refusing to delete %s: not strictly inside %s" % (path, root))
    shutil.rmtree(path)


def restore_line(repo):
    names = remotes(repo)
    remote = "origin" if "origin" in names else names[0]
    url = git(repo, "remote", "get-url", remote)
    if url is None:
        raise RuntimeError("cannot read the url of " + remote)
    branch = (git(repo, "rev-parse", "--abbrev-ref", "HEAD") or "?").strip()
    sha = (git(repo, "rev-parse", "--short", "HEAD") or "?").strip()
    return "%s  git clone %s %s  # %s @ %s\n" % (
        datetime.date.today().isoformat(), shlex.quote(url.strip()), shlex.quote(repo),
        branch, sha)


def launchd_paths(agents):
    """Return the absolute paths the user's launchd agents run or run from."""
    paths = []
    try:
        names = os.listdir(agents)
    except OSError:
        return paths
    for n in names:
        try:
            with open(os.path.join(agents, n), "rb") as f:
                p = plistlib.load(f)
        except Exception:
            continue             # launchd cannot load a plist it cannot parse either
        for v in [p.get("WorkingDirectory"), p.get("Program")] + list(p.get("ProgramArguments", [])):
            if isinstance(v, str) and v.startswith("/"):
                paths.append(os.path.realpath(v))
    return paths


def clean_clones(root, state, dry_run, r):
    now = time.time()
    # Git activity cannot see a clone that is only executed, so a clone a
    # launchd agent runs from (this script's own included) never counts as idle.
    scheduled = launchd_paths(LAUNCH_AGENTS)
    for repo in find_repos(root):
        try:
            if remotes(repo) == []:
                r["no_remote"].append(repo)
            idle = idle_days(repo, now)
            if idle < CLONE_IDLE_DAYS:
                continue
            reasons = refusal_reasons(repo)
            inside = os.path.realpath(repo) + os.sep
            if any((p + os.sep).startswith(inside) for p in scheduled):
                reasons.append("a launchd agent runs from it")
            if reasons:
                r["kept"].append("%s: idle %d days; %s" % (repo, idle, "; ".join(reasons)))
                continue
            line = restore_line(repo)
            if not dry_run:
                with open(os.path.join(state, "restore.log"), "a") as f:
                    f.write(line)
                rmtree_inside(repo, root)
            r["deleted"].append(repo)
            r["clones"].append("%s: idle %d days" % (repo, idle))
        except Exception as e:
            r["failures"].append("clone %s: %s" % (repo, e))


def find_targets(root):
    found = []
    for d, dirs, files in os.walk(root):
        t = os.path.join(d, "target")
        if ("target" in dirs and "Cargo.toml" in files and not os.path.islink(t)
                and os.path.isfile(os.path.join(t, "CACHEDIR.TAG"))):
            found.append(t)
        dirs[:] = [n for n in dirs if n not in (".git", "node_modules", "target")]
    return found


def last_build(target):
    newest = 0
    for e in os.scandir(target):
        newest = max(newest, e.stat(follow_symlinks=False).st_mtime)
        if e.is_dir(follow_symlinks=False):
            for e2 in os.scandir(e.path):
                newest = max(newest, e2.stat(follow_symlinks=False).st_mtime)
    return newest


def du_gb(path, skip=None):
    out = subprocess.run(["du", "-sk"] + (["-I", skip] if skip else []) + [path],
                         capture_output=True, text=True,
                         timeout=TOOL_TIMEOUT, check=True).stdout
    return int(out.split()[0]) * 1024 / 1e9


def incremental_dirs(target):
    # <profile>/incremental, or <triple>/<profile>/incremental for a cross build
    found = (glob.glob(os.path.join(target, "*", "incremental")) +
             glob.glob(os.path.join(target, "*", "*", "incremental")))
    return [d for d in found if os.path.isdir(d) and not os.path.islink(d)]


def clean_targets(root, state, dry_run, r):
    # In a dry run the clones are still on disk; skip what deleting them covers.
    doomed = tuple(p + os.sep for p in r["deleted"])
    now = time.time()
    for t in find_targets(root):
        if t.startswith(doomed):
            continue
        try:
            days, gb = (now - last_build(t)) / 86400, du_gb(t)
            if days > ARTIFACT_DAYS:
                why = "last build %d days ago" % days
            elif gb > TARGET_CAP_GB:
                # Only a project in active use passes the cap, so do not pull the
                # folder out from under a build that may still be running.
                if days * 1440 < TARGET_BUSY_MINUTES:
                    r["busy"].append("%s: %.1f GB, built %d minutes ago" % (t, gb, days * 1440))
                    continue
                # Incremental state is most of an active target, and losing it costs
                # nothing until the next edit. Losing the rest costs a full build.
                # The rest is measured, not subtracted: cargo hard-links files between
                # the two, so their sizes overlap.
                rest_gb = du_gb(t, skip="incremental")
                if rest_gb < gb and rest_gb <= TARGET_CAP_GB:
                    if not dry_run:
                        for d in incremental_dirs(t):
                            rmtree_inside(d, root)
                    r["targets"].append("%s: %.1f GB of incremental state, to get under the "
                                        "%d GB cap" % (t, gb - rest_gb, TARGET_CAP_GB))
                    continue
                why = "over the %d GB cap" % TARGET_CAP_GB
            else:
                continue
            if not dry_run:
                rmtree_inside(t, root)
            r["targets"].append("%s: %.1f GB, %s" % (t, gb, why))
        except Exception as e:
            r["failures"].append("target %s: %s" % (t, e))


def run_tool(cmd, dry_run, r):
    if not dry_run:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=TOOL_TIMEOUT)
        if p.returncode:
            raise RuntimeError("%s exited %d: %s" % (" ".join(cmd), p.returncode,
                                                     p.stderr.strip()[-300:]))
    r["commands"].append(" ".join(cmd))


def docker_prune(root, state, dry_run, r):
    if not shutil.which("docker"):
        return
    try:
        up = subprocess.run(["docker", "info"], capture_output=True, timeout=10).returncode == 0
    except subprocess.TimeoutExpired:
        up = False
    if not up:
        r["commands"].append("docker is not running: skipped")
        return
    for cmd in DOCKER_PRUNE:
        run_tool(cmd, dry_run, r)


def brew_cleanup(root, state, dry_run, r):
    if shutil.which("brew"):
        run_tool(["brew", "cleanup", "--prune=7"], dry_run, r)


def free_gb(path):
    return shutil.disk_usage(path).free / 1e9


def render(r, dry_run, freed, free):
    head = ("Dry run: nothing deleted. %.1f GB free now." % free if dry_run
            else "Freed %.1f GB, %.1f GB free now." % (freed, free))
    verb = "to delete" if dry_run else "deleted"
    sections = [("Clones " + verb, r["clones"]),
                ("Target dirs " + ("to remove" if dry_run else "removed"), r["targets"]),
                ("Targets over the cap, in use", r["busy"]),
                ("Commands " + ("to run" if dry_run else "run"), r["commands"]),
                ("Idle clones kept", r["kept"]),
                ("Repos with no remote", r["no_remote"]),
                ("Failures", r["failures"])]
    lines = ["# Disk clean, %s" % datetime.date.today().isoformat(), "", head]
    for title, items in sections:
        lines += ["", "## " + title] + ["- " + i for i in items or ["none"]]
    return "\n".join(lines) + "\n"


def run(root, state, dry_run=False, steps=()):
    """Clean root; print the report and, unless dry_run, save it. Return GB (freed, free)."""
    before = free_gb(root)
    if not dry_run:
        os.makedirs(state, exist_ok=True)
    r = {k: [] for k in ("deleted", "clones", "targets", "busy", "commands", "kept",
                         "no_remote", "failures")}
    for name, step in [("clones", clean_clones), ("targets", clean_targets)] + list(steps):
        try:
            step(root, state, dry_run, r)
        except Exception as e:
            r["failures"].append("%s: %s" % (name, e))
    free = free_gb(root)
    freed = max(free - before, 0.0)
    report = render(r, dry_run, freed, free)
    print(report, end="")
    if not dry_run:
        with open(os.path.join(state, "report.md"), "w") as f:
            f.write(report)
        with open(os.path.join(state, "run.log"), "a") as f:
            f.write("%s  freed %.1f GB  free %.1f GB\n" % (
                datetime.datetime.now().isoformat(timespec="seconds"), freed, free))
    return freed, free


def notify(freed, free):
    script = 'display notification "Freed %.1f GB, %.1f GB free" with title "Disk clean"'
    subprocess.run(["osascript", "-e", script % (freed, free)], capture_output=True, timeout=10)


def launch_agent(args, home, state):
    log = os.path.join(state, "launchd.log")
    return {
        "Label": LABEL,
        "ProgramArguments": ["/usr/bin/python3"] + args,
        "StartCalendarInterval": {"Hour": 8, "Minute": 0},
        # launchd's default PATH has neither Homebrew nor Docker in it.
        "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/local/bin:%s/.cargo/bin:"
                                         "/usr/bin:/bin:/usr/sbin:/sbin" % home},
        "StandardOutPath": log,
        "StandardErrorPath": log,
    }


def install(args):
    path = os.path.join(LAUNCH_AGENTS, LABEL + ".plist")
    os.makedirs(STATE, exist_ok=True)
    with open(path, "wb") as f:
        plistlib.dump(launch_agent([os.path.abspath(__file__)] + args, HOME, STATE), f)
    domain = "gui/%d" % os.getuid()
    subprocess.run(["launchctl", "bootout", domain + "/" + LABEL], capture_output=True, timeout=30)
    subprocess.run(["launchctl", "bootstrap", domain, path], check=True, timeout=30)
    print("installed " + path)


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("root", help="the folder that holds your clones")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--delete", action="store_true", help="delete, instead of only printing")
    mode.add_argument("--install", action="store_true", help="run --delete every day at 08:00")
    p.add_argument("--docker", action="store_true", help="also prune Docker")
    p.add_argument("--brew", action="store_true", help="also run brew cleanup")
    args = p.parse_args()
    root = os.path.realpath(os.path.expanduser(args.root))
    if not os.path.isdir(root):
        p.error("%s is not a folder" % root)
    if args.install:
        install([root, "--delete"] + ["--docker"] * args.docker + ["--brew"] * args.brew)
        return
    steps = [("docker", docker_prune)] * args.docker + [("brew", brew_cleanup)] * args.brew
    freed, free = run(root, STATE, not args.delete, steps=steps)
    if args.delete:
        notify(freed, free)


if __name__ == "__main__":
    main()
