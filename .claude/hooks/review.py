"""PreToolUse hook: send Claude back once per commit to review before it opens or merges a PR, and before it opens
one, to do a full mutation run if none has passed at that commit.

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
MUTANTS_REMINDER = """Before you open this pull request, do a full mutation run, `uv run python scripts/mutants.py` without --changed, with everything committed: none has passed at this commit. While working, --changed is enough, but it misses a change to one function that lets another function's mutant survive. A full run that passes is recorded, and then the hook lets the command through; it also does if you run the command again at this commit."""


def pr_step(command: str) -> str | None:
    """The step, create or merge, if the command runs `gh pr create` or `gh pr merge`, not just mentions it in text."""
    try:
        return _pr_step(_tokens(command))
    except ValueError:
        # Unbalanced quotes, as an apostrophe in a heredoc body gives: check each line on its own.
        steps = (_pr_step(_tokens(line)) for line in command.splitlines() if _parses(line))
        return next((step for step in steps if step), None)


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


def _pr_step(tokens: list[str]) -> str | None:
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
            if step := _step_of(tokens[index + 1 :]):
                return step
            at_command = False
        else:
            at_command = False
    return None


def _step_of(arguments: list[str]) -> str | None:
    """The step, create or merge, if gh's arguments start with `pr create` or `pr merge` after any global flags."""
    index = 0
    while index < len(arguments) and arguments[index].startswith("-"):
        index += 2 if arguments[index] in REPO_FLAGS else 1
    step = arguments[index : index + 2]
    return step[1] if len(step) == 2 and step[0] == "pr" and step[1] in PR_STEPS else None


def git(*args: str, cwd: str) -> str:
    return subprocess.run(("git", *args), cwd=cwd, capture_output=True, text=True, check=False).stdout.strip()


def first_reminder(name: str, head: str, cwd: str) -> bool:
    """Whether this reminder hasn't yet been given at this commit, noting that it now has been.

    Kept in the git directory, so it is never committed and each worktree has its own.
    """
    path = Path(cwd, git("rev-parse", "--git-path", name, cwd=cwd))
    if head in (path.read_text().split() if path.exists() else []):
        return False
    with path.open("a") as file:
        file.write(head + "\n")
    return True


def full_mutation_run_passed(head: str, cwd: str) -> bool:
    """Whether scripts/mutants.py recorded a full run that passed at this commit."""
    path = Path(cwd, git("rev-parse", "--git-path", "mutants-full-run", cwd=cwd))
    return path.exists() and path.read_text().strip() == head


def main() -> int:
    event = json.load(sys.stdin)
    step = pr_step(event.get("tool_input", {}).get("command", ""))
    if step is None:
        return 0

    cwd = event["cwd"]
    head = git("rev-parse", "HEAD", cwd=cwd)
    if not head:
        return 0
    reminders = []
    if first_reminder("claude-review-reminded", head, cwd):
        reminders.append(REMINDER)
    if (
        step == "create"
        and not full_mutation_run_passed(head, cwd)
        and first_reminder("claude-mutants-reminded", head, cwd)
    ):
        reminders.append(MUTANTS_REMINDER)
    if not reminders:
        return 0

    reason = "\n\n".join(reminders)
    decision = {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}
    print(json.dumps({"hookSpecificOutput": decision}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
