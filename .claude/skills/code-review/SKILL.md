---
name: code-review
description: Review this branch's change through Superpowers' requesting-code-review, with this repo's brief. Use whenever a skill or step says to review the work (for example the end of /implement, or the review stage tdd mentions), before opening or merging a PR, or when the user asks for a code review.
---

This repo replaces the built-in and Matt Pocock `code-review` skills with this one.

1. Commit the work to the issue's branch, never `main`. Uncommitted changes aren't reviewed.
2. Call the Skill tool with "superpowers:requesting-code-review" and follow it, filling its template like this:
   - `BASE_SHA`: `git fetch origin main && git merge-base origin/main HEAD`. Not `HEAD~1`.
   - `HEAD_SHA`: `git rev-parse HEAD`.
   - `DESCRIPTION`: one line naming the issue: "Change for #<n>".
   - `PLAN_OR_REQUIREMENTS`: "Issue #<n> (and its parent spec #<m>, if a ticket). Read them with `gh issue view <n> --comments`, then follow `docs/agents/code-review.md`, which lists what to read, what to check and how to report." Add nothing of your own about the change: the reviewer works from the sources.
3. Call the Skill tool with "superpowers:receiving-code-review" to weigh what comes back. Fix every confirmed defect and every Critical or Important issue you agree with. Push back on the rest with reasons, and record each one you leave for the PR body.
4. Review again after fixing anything in `src/`, `tests/`, hooks, CI or dependencies.
