"""Stop hook: send Claude back once if uncommitted changes to Python files or the import rules fail the checks.

Once the others pass, it retests the mutants of what changed (scripts/mutants.py --changed), for quick feedback while
working. That needs an earlier mutation run to start from; with none it's left out, since --changed would then run
every mutant at each stop.
"""

import json
import os
import signal
import subprocess
import sys
from pathlib import Path

# Under the hook's own timeout in .claude/settings.json, leaving time for the other checks. Retesting every mutant,
# when mutmut's settings or a new conftest.py have it do so, can take minutes.
MUTANTS_TIMEOUT = 480

# scripts/mutants.py's exit status when another run is going. That run tests the changes, or the next stop does.
MUTANTS_BUSY = 75

CHECKS = (
    ("ruff", "check"),
    ("ruff", "format", "--check"),
    ("ty", "check"),
    ("deptry", "src"),
    ("deptry", "tests", "--exclude", "^$", "--ignore", "DEP002,DEP004"),
    ("lint-imports",),
    ("pytest", "--cov"),
)


def run(*command: str, cwd: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, cwd=cwd, capture_output=True, text=True, check=False)


def changed_mutants(cwd: str) -> tuple[int | None, str]:
    """scripts/mutants.py --changed's exit status and output, or None for the status if it ran out of time.

    mutmut runs mutants in processes of its own, so it starts in a new session, and on a timeout the whole session
    is stopped. Left running, they'd go on using the mutants folder the next run starts by clearing.
    """
    command = ("uv", "run", "python", "scripts/mutants.py", "--changed")
    process = subprocess.Popen(
        command, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True
    )
    try:
        output, _ = process.communicate(timeout=MUTANTS_TIMEOUT)
    except subprocess.TimeoutExpired:
        if hasattr(os, "killpg"):
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
        output, _ = process.communicate()
        return None, output
    return process.returncode, output


def main() -> int:
    event = json.load(sys.stdin)
    # Already sent back once: let Claude stop, for example at a deliberately red test.
    if event.get("stop_hook_active"):
        return 0

    root = run("git", "rev-parse", "--show-toplevel", cwd=event["cwd"]).stdout.strip()
    if not root:
        return 0
    watched = ("*.py", "pyproject.toml", "uv.lock", ".importlinter")
    changed = run("git", "status", "--porcelain", "-uall", "--", *watched, cwd=root)
    if not changed.stdout.strip():
        return 0

    failures: list[str] = []
    for check in CHECKS:
        result = run("uv", "run", *check, cwd=root)
        if result.returncode:
            failures.append(f"$ uv run {' '.join(check)}\n{(result.stdout + result.stderr)[-4000:]}")
    if not failures and Path(root, "mutants").is_dir():
        status, output = changed_mutants(root)
        if status is None:
            failures.append(
                f"$ uv run python scripts/mutants.py --changed\nStopped after {MUTANTS_TIMEOUT} s. Changes to many "
                "functions at once, or to mutmut's settings, can take longer: run it yourself.\n"
                f"{output[-4000:]}"
            )
        elif status == MUTANTS_BUSY:
            print(output.strip())
        elif status:
            failures.append(f"$ uv run python scripts/mutants.py --changed\n{output[-4000:]}")
        else:
            # Shown in the transcript: why a stop took minutes, when every mutant was retested, and what it left.
            for line in output.splitlines():
                if any(note in line for note in ("rerunning all mutants", "was damaged", "took too long", "are left")):
                    print(line)
    if not failures:
        return 0
    print("Checks failed. Fix them, or say why they should fail for now.\n", *failures, sep="\n", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
