# claude-plugins

Claude Code plugins and small tools I use every day to work with AI coding agents. Take the ones you want; none needs another.

| Tool | What it does | Kind |
|---|---|---|
| [tldr](#tldr) | Every reply ends with a TLDR of at most 5 lines | Claude Code plugin |
| [gates](#gates) | Claude can't end its turn while the Rust or TypeScript it changed is broken | Claude Code plugin |
| [agent-guard](#agent-guard) | Stops a turn from starting a crowd of subagents | Claude Code plugin |
| [explain-back](#explain-back) | Quizzes you on the code you let Claude write | Claude Code plugin |
| [agent-chrome](#agent-chrome) | A signed-in headless Chrome that all your sessions share | Claude Code plugin and command |
| [statusline](#statusline) | Folder, branch, model, context used, cost | Claude Code status line |
| [git-hooks](#git-hooks) | Refuses a commit that adds a secret, in every repo | git |
| [disk-clean](#disk-clean) | Removes idle clones and old Rust builds, only if git can restore them | command |

I use them on macOS. The plugins need `python3`.

## Install a plugin

```bash
claude plugin marketplace add azeemshaik025/claude-plugins
```

```bash
claude plugin install tldr@azeemshaik025
```

Swap `tldr` for `gates`, `agent-guard`, `explain-back` or `agent-chrome`. Open sessions pick it up after a restart.

For the last three tools, clone this repo and run the commands from its folder.

## tldr

You read the last 5 lines and know what happened and what you have to decide.

It is an output style that turns on with the plugin, so it replaces the output style you use now. To keep yours, or to use it with another agent, paste this into your `CLAUDE.md` or `AGENTS.md` instead:

```markdown
## TLDR

- End every reply to me with a `TLDR:` of at most 5 short lines, as the last thing in the
  reply. Reading only that, I must know what happened and what to decide or do next.
- If I need to read part of the reply itself, the TLDR names that section and says why.
- Any question or approval you need from me is in the TLDR too, with what I would approve.
- This wins over any skill or style rule against recaps and closers.
```

## gates

When Claude tries to end its turn, the gates check the projects with uncommitted changes:

- Rust: `cargo check`, then clippy and unit tests on the changed crates. Only deny-level lints block.
- TypeScript: `tsc --noEmit`, then the `test` script, through npm, pnpm, yarn or bun.

If a check fails, Claude gets the errors and keeps working. A gate blocks once per turn and gives up after 110 seconds, so a slow or broken check never traps a session.

The gates run the project's own build scripts and tests, so use them in repos you trust.

## agent-guard

- `general-purpose` subagents are blocked, because they can start more agents. Claude is told to use `Explore` instead.
- Past 5 agents in one turn, Claude Code asks you before each further one. Change the number in `/config`.

## explain-back

```text
/explain-back ~/code
```

It picks your largest commit of the week, asks three questions about it, and grades your answers against the code.

## agent-chrome

Claude reads and fills in web pages in a separate Chrome with its own profile. You sign in once, and the sign-in stays for every later session. It is headless, so no window opens and nothing takes your focus.

```bash
agent-chrome signin https://example.com/login
```

```bash
agent-chrome read https://example.com --eval 'document.title'
```

Each session works in its own tab, and `agent-chrome stop` refuses to quit while another session has one open. The [skill](plugins/agent-chrome/skills/agent-chrome/SKILL.md) lists every command.

It needs macOS, Google Chrome and Node 22 or later. To use it in your own terminal, link it into a folder on your `PATH`:

```bash
ln -s "$PWD/plugins/agent-chrome/bin/agent-chrome" ~/bin/agent-chrome
```

Before you use it:

- Any program running as you can reach this Chrome through its debugging port, and with it the accounts signed in there. Sign in only to what the agent needs.
- Many sites forbid automation in their terms, and some refuse headless Chrome. It doesn't try to hide.
- If Claude Code's Bash sandbox is on, add `"agent-chrome *"` to `sandbox.excludedCommands` in `~/.claude/settings.json`. Chrome can't start inside the sandbox.

## statusline

Add this to `~/.claude/settings.json`, with the path to your clone:

```json
"statusLine": { "type": "command", "command": "python3 /path/to/claude-plugins/statusline/statusline.py" }
```

The context bar turns yellow at 50% and red at 75%, so you can see when to run `/clear`.

## git-hooks

Needs [gitleaks](https://github.com/gitleaks/gitleaks) (`brew install gitleaks`). Without it, commits go through unchecked.

```bash
git config --global core.hooksPath "$PWD/git-hooks"
```

This replaces any global hooks path you have. A repo's own `.git/hooks` still run. Repos that set their own hooks path, as husky does, skip the check.

To undo it:

```bash
git config --global --unset core.hooksPath
```

## disk-clean

```bash
python3 disk-clean/disk_clean.py ~/code
```

This prints what it would delete and changes nothing. Add `--delete` to delete, or `--install` to run it every day at 08:00.

- A clone goes only after 30 idle days, and only if `git clone` can restore everything in it. Uncommitted work, unpushed commits, stashes or an ignored file such as `.env` all keep it. The command to restore each one is saved in `~/.local/state/disk-clean/restore.log`.
- A Rust `target` folder goes after 7 days without a build, or when it passes 30 GB.
- `--docker` and `--brew` clean those too.

## Tests

```bash
for t in plugins/*/tests/test_*.py disk-clean/test_*.py git-hooks/test_*.py; do python3 "$t"; done
```

The `agent-chrome` tests open the real Chrome on a throwaway profile. The Rust gate's tests need `cargo`, and the TypeScript gate's need `npm` and `bun`.

## See also

[sluice](https://github.com/azeemshaik025/sluice) asks before Claude Code sends data out after reading something you don't trust.

## License

[MIT](LICENSE)
