"""PreToolUse hook: send Claude back once per commit to review before it opens or merges a PR."""

import json
import re
import subprocess
import sys
from pathlib import Path

# Only where gh is the command run, at the start or after a separator, not text inside an argument.
PR_STEP = re.compile(r"(?:^|[;&|(]|\$\()\s*gh\s+pr\s+(?:create|merge)\b", re.MULTILINE)
REMINDER = """\
Review this branch before you open or merge its pull request (AGENTS.md, change workflow):

Spawn a fresh sub-agent (not a fork) and give it only the issue number and the branch. Have it run:
1. the `mattpocock-skills:code-review` skill with `main` as the fixed point;
2. the built-in `code-review` skill on the branch.

Fix every hard violation, spec gap and confirmed bug it reports. For a judgement call you leave, say why in the PR body.
Then run the same command again: it goes through at this commit."""


def git(*args: str, cwd: str) -> str:
    return subprocess.run(("git", *args), cwd=cwd, capture_output=True, text=True, check=False).stdout.strip()


def main() -> int:
    event = json.load(sys.stdin)
    if not PR_STEP.search(event.get("tool_input", {}).get("command", "")):
        return 0

    cwd = event["cwd"]
    head = git("rev-parse", "HEAD", cwd=cwd)
    if not head:
        return 0
    # Kept in the git directory, so it is never committed and each clone has its own.
    reminded = Path(cwd, git("rev-parse", "--git-path", "claude-review-reminded", cwd=cwd))
    seen = reminded.read_text().split() if reminded.exists() else []
    if head in seen:
        return 0

    with reminded.open("a") as file:
        file.write(head + "\n")
    print(REMINDER, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
