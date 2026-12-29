"""Stop hook: send Claude back once if uncommitted Python changes fail the checks.

Once the others pass, it retests the mutants of what changed (scripts/mutants.py --changed), for quick feedback while
working. That needs an earlier mutation run to start from, such as the full one before the last pull request; with
none it's left out, since --changed would then run every mutant. The full run is still due before opening a pull
request.
"""

import json
import subprocess
import sys
from pathlib import Path

CHECKS = (
    ("ruff", "check"),
    ("ruff", "format", "--check"),
    ("ty", "check"),
    ("deptry", "src"),
    ("deptry", "tests", "--exclude", "^$", "--ignore", "DEP002,DEP004"),
    ("pytest", "--cov"),
)


def run(*command: str, cwd: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, cwd=cwd, capture_output=True, text=True, check=False)


def main() -> int:
    event = json.load(sys.stdin)
    # Already sent back once: let Claude stop, for example at a deliberately red test.
    if event.get("stop_hook_active"):
        return 0

    root = run("git", "rev-parse", "--show-toplevel", cwd=event["cwd"]).stdout.strip()
    if not root:
        return 0
    changed = run("git", "status", "--porcelain", "-uall", "--", "*.py", "pyproject.toml", "uv.lock", cwd=root)
    if not changed.stdout.strip():
        return 0

    failures: list[str] = []
    for check in CHECKS:
        result = run("uv", "run", *check, cwd=root)
        if result.returncode:
            failures.append(f"$ uv run {' '.join(check)}\n{(result.stdout + result.stderr)[-4000:]}")
    if not failures and Path(root, "mutants").is_dir():
        result = run("uv", "run", "python", "scripts/mutants.py", "--changed", cwd=root)
        if result.returncode:
            failures.append(f"$ uv run python scripts/mutants.py --changed\n{(result.stdout + result.stderr)[-4000:]}")
    if not failures:
        return 0
    print("Checks failed. Fix them, or say why they should fail for now.\n", *failures, sep="\n", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
