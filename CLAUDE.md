@AGENTS.md

# Claude Code

## Skills

Both plugins are enabled for this project in `.claude/settings.json`. On a new machine, install them as the README's Development section says.

Only the maintainer can start `/grill-with-docs`, `/to-spec`, `/to-tickets`, `/implement`, `/implement-spec` and `/improve-codebase-architecture`: they're user-invoked, so no agent or skill can call them. Agents call the other skills in the workflow themselves.

Here `code-review` is the repo's own `.claude/skills/code-review`, which runs the review step. It replaces the built-in `/code-review`, and it's what the closing review of `/implement` and `/implement-spec` and `tdd`'s review stage reach. Use it for every review. Under `/implement-spec`, AGENTS.md's steps 3 to 7 still decide which findings to fix and how the PR is opened.

`.claude/settings.json` denies the skills that overlap the workflow. Use the replacement instead:

| Denied                                                                                | Use                                       |
| ------------------------------------------------------------------------------------- | ----------------------------------------- |
| `superpowers:brainstorming`                                                           | `grilling` and `domain-modeling`          |
| `superpowers:writing-plans`, `executing-plans`, `subagent-driven-development`         | `/to-spec`, `/to-tickets`, `/implement`   |
| `superpowers:test-driven-development`                                                 | `mattpocock-skills:tdd`                   |
| `superpowers:finishing-a-development-branch`                                          | Steps 5 to 7 of the change workflow       |
| `mattpocock-skills:code-review`                                                       | `code-review`                             |
| `mattpocock-skills:diagnosing-bugs`                                                   | `superpowers:systematic-debugging`        |

Superpowers' session-start message says to brainstorm first. In this repo the table above takes its place, as that message's own rule allows: user instructions come first.

## Hooks

- **Stop** (`.claude/hooks/check.py`): when Python files, `pyproject.toml`, `uv.lock` or `.importlinter` have uncommitted changes, it runs the first five lines of the checks, then `scripts/mutants.py --changed` if an earlier mutation run left `mutants/`, none is going now and a file that isn't exempt from mutation runs (see AGENTS.md) changed, and sends Claude back once if any fail.
- **PreToolUse** (`.claude/hooks/review.py`): sends Claude back once per commit, at `gh pr create` or `gh pr merge`, to do the review step. It checks the commit checked out, which is why you merge from the branch. It's a reminder, not proof that a review ran, and a command it doesn't recognise as `gh` gets past it (#54).
