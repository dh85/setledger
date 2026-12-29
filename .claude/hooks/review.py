"""PreToolUse hook: send Claude back once per commit to review before it opens or merges a PR.

It denies through JSON on stdout and exits 0, and settings.json ignores its exit status. So if it fails, or this
checkout has no copy of it, Bash still runs: exit 2 would block every command.
"""

import json
import shlex
import subprocess
import sys
from pathlib import Path

SEPARATORS = {";", ";;", "&", "&&", "|", "|&", "||", "(", "\n"}
# Words that can come before the command itself.
PREFIXES = {
    "env",
    "command",
    "exec",
    "sudo",
    "nohup",
    "time",
    "xargs",
    "if",
    "elif",
    "while",
    "until",
    "then",
    "do",
    "else",
    "{",
    "!",
}
# Those that take one argument first.
PREFIXES_WITH_ARGUMENT = {"timeout"}
REPO_FLAGS = {"-R", "--repo"}
PR_STEPS = {"create", "merge"}
REMINDER = """\
Before you open or merge this pull request, do the review step of the change workflow in AGENTS.md: \
run the code-review skill, which has a fresh sub-agent review the branch, then act on what it reports.
Once that's done, run the command again: at this commit the hook lets it through."""


def runs_pr_step(command: str) -> bool:
    """Whether the command runs `gh pr create` or `gh pr merge`, not just mentions it in quoted text."""
    try:
        return _runs_pr_step(_tokens(command))
    except ValueError:
        # Unbalanced quotes, as an apostrophe in a heredoc body gives: check each line on its own.
        return any(_runs_pr_step(_tokens(line)) for line in command.splitlines() if _parses(line))


def _tokens(command: str) -> list[str]:
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace = " \t\r"  # Keep newlines: they separate commands.
    return list(lexer)


def _parses(line: str) -> bool:
    try:
        _tokens(line)
    except ValueError:
        return False
    return True


def _runs_pr_step(tokens: list[str]) -> bool:
    at_command = True
    skip = 0
    for index, token in enumerate(tokens):
        if skip:
            skip -= 1
        elif token in SEPARATORS:
            at_command = True
        elif at_command and token in PREFIXES_WITH_ARGUMENT:
            skip = 1
        elif at_command and ("=" in token or token in PREFIXES):
            continue  # FOO=bar gh ..., env gh ..., then gh ...
        elif at_command and Path(token).name == "gh":
            if _is_pr_step(tokens[index + 1 :]):
                return True
            at_command = False
        else:
            at_command = False
    return False


def _is_pr_step(arguments: list[str]) -> bool:
    """Whether gh's arguments, after any global flags such as --repo, start with `pr create` or `pr merge`."""
    index = 0
    while index < len(arguments) and arguments[index].startswith("-"):
        index += 2 if arguments[index] in REPO_FLAGS else 1
    step = arguments[index : index + 2]
    return len(step) == 2 and step[0] == "pr" and step[1] in PR_STEPS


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
    decision = {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": REMINDER}
    print(json.dumps({"hookSpecificOutput": decision}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
