"""PreToolUse hook: send Claude back once per commit to review before it opens or merges a PR."""

import json
import shlex
import subprocess
import sys
from pathlib import Path

SEPARATORS = {";", "&", "&&", "|", "||", "(", "\n"}
PREFIXES = {"env", "command", "exec"}
PR_STEPS = {"create", "merge"}
REMINDER = """\
Before you open or merge this pull request, do step 4 of the change workflow in AGENTS.md: \
have a fresh sub-agent review the branch, then act on what it reports.
Once that's done, run the command again: at this commit the hook lets it through."""


def runs_pr_step(command: str) -> bool:
    """Whether the command runs `gh pr create` or `gh pr merge`, not just mentions it in quoted text."""
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace = " \t\r"  # Keep newlines: they separate commands.
    try:
        tokens = list(lexer)
    except ValueError:  # Unbalanced quotes: let the shell report it.
        return False
    start = True
    for index, token in enumerate(tokens):
        if token in SEPARATORS:
            start = True
        elif start and ("=" in token or token in PREFIXES):
            continue  # FOO=bar gh ..., env gh ..., command gh ...
        elif start and Path(token).name == "gh":
            rest = tokens[index + 1 : index + 3]
            if len(rest) == 2 and rest[0] == "pr" and rest[1] in PR_STEPS:
                return True
            start = False
        else:
            start = False
    return False


def git(*args: str, cwd: str) -> str:
    return subprocess.run(("git", *args), cwd=cwd, capture_output=True, text=True, check=False).stdout.strip()


def main() -> int:
    event = json.load(sys.stdin)
    if not runs_pr_step(event.get("tool_input", {}).get("command", "")):
        return 0

    cwd = event["cwd"]
    head = git("rev-parse", "HEAD", cwd=cwd)
    if not head:
        return 0
    # Kept in the git directory, so it is never committed and each worktree has its own.
    reminders_path = Path(cwd, git("rev-parse", "--git-path", "claude-review-reminded", cwd=cwd))
    reminded = reminders_path.read_text().split() if reminders_path.exists() else []
    if head in reminded:
        return 0

    with reminders_path.open("a") as file:
        file.write(head + "\n")
    print(REMINDER, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
