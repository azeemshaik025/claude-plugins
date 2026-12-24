---
name: agent-chrome
description: Drive a dedicated, signed-in headless Chrome from the shell, without screenshots. Use for a website the user is signed in to or must sign in to (dashboards, admin panels, web apps), for pages that need JavaScript to render, and for filling in forms.
---

`agent-chrome` drives a separate Chrome whose profile (`~/.agent-chrome`) keeps its sign-ins across
restarts and across sessions. It is headless, so nothing shows on screen or takes the user's focus.
Only `signin` opens a window. Every call starts Chrome if it is not running.

It acts with the user's accounts. Ask before anything that sends, posts, buys or deletes, and stay
within what the site allows: many sites forbid automation in their terms.

## Read a page

Prefer `read`: it opens a throwaway tab, prints JSON and closes the tab.

```bash
agent-chrome read <url> --eval '(expr)'                          # {"url": "<final>", "result": <value>}
agent-chrome read <url> --wait-fn '<js truthy>' --eval '(expr)'  # wait for client-side rendering first
agent-chrome read <url> --wait-ms 2000 --eval '(expr)'           # a flat pause
agent-chrome read <url> --scroll 6 --eval '(expr)'               # scroll up to 6 times, for lazy lists
agent-chrome read <url> --timeout 60000 --eval '(expr)'          # raise the 45 s limit
```

## Work in a page

Use a session to click, type or keep a tab across steps. Give each task its own `--session` name, so
parallel sessions never share a tab.

```bash
agent-chrome --session shop open https://example.com/login
agent-chrome --session shop snapshot                      # list the visible controls
agent-chrome --session shop fill '#email' 'me@example.com'
agent-chrome --session shop click 'button[type=submit]'   # a real mouse event (isTrusted)
agent-chrome --session shop upload 'input[type=file]' /absolute/path.pdf
agent-chrome --session shop type 'text for the focused field'
agent-chrome --session shop key Enter                     # Enter Tab Escape Backspace ArrowUp ArrowDown
agent-chrome --session shop wait '#results'
agent-chrome --session shop eval 'document.title'
agent-chrome --session shop close
```

Elements are CSS selectors. Find one with `snapshot` when you can't name it.

## Fast by default

1. Return every item on the page from one `eval`, as an object or array. Don't make one call per item.
2. For JavaScript with quotes or newlines, pass it on stdin: `eval --stdin <<'JS' … JS`, or
   `read <url> --eval --stdin`.
3. When the page loads its data from a JSON endpoint, `fetch()` that endpoint inside an `eval`.

## Signed out

A login page, or a "Sign in" button where the account menu should be, means the sign-in expired.

1. Run `agent-chrome signin <url>`. It restarts Chrome with a visible window and no debugging port. It
   refuses while another session has a tab open; wait, or ask the user before you add `--force`.
2. Tell the user: "Sign in to <site> in the window that just opened, then tell me." Stop until they do.
3. Run `agent-chrome stop`, then repeat the step that failed.

Never type a password or a one-time code, solve a CAPTCHA, hide that the browser is automated, or ask
for cookies or tokens. If a site answers "Access Denied" or "Just a moment...", it refuses headless
Chrome: tell the user, and don't try to get around it.

## Stop

Leave Chrome running; it is shared. `agent-chrome stop` quits it for every session, so it refuses
while a session has a tab open and names that session. Use `--force` only when the user asks.

Chrome can't start inside Claude Code's Bash sandbox. If the sandbox is on, the user adds
`"agent-chrome *"` to `sandbox.excludedCommands` in `~/.claude/settings.json`.
