---
name: explain-back
description: Quiz me on code I delegated this week, then grade my answers against the code
argument-hint: "[folder that holds your repos]"
disable-model-invocation: true
---

Find my commits from the last 7 days. The folder to search is: $ARGUMENTS
If that is empty, use the current folder. In each git repo there, up to 4 levels deep, run
`git log --since="7 days ago" --author="$(git config user.email)" --numstat`.
If there are none, say so and stop.

Pick the one change I most need to understand: the largest diff to hand-written source in a
single commit. Skip lock files, generated code, vendored code and pure renames.
Name the repo and the commit subject. Do not show the diff or summarize it.

Ask three questions, one at a time, and wait for each answer:
1. What problem does this change solve, and why this approach over the obvious alternative?
2. Walk through what the central function does for one concrete input. Choose an edge case.
3. What breaks if one specific line or condition is removed? Choose the line.

After each answer, grade it against the code as correct, partly correct or wrong, then show
the lines that decide it. Do not soften a wrong answer.
If I answer "skip" or "I don't know", show the answer and count it as wrong.

End with the score out of 3 and the one file I should re-read.
