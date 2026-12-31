"""Try new random sequences of operations for about 10 minutes, to find the rare ones that break the archive's rules.

It runs the tests marked generates_sequences in rounds, on every core, until the time is up or one fails. Each round tries
new cases, unlike CI's normal test run, which always tries the same ones. A failure shows the shortened case and a
@reproduce_failure line that runs it again: .claude/rules/testing.md says how to use it, and what to do next.

CI runs this every night (.github/workflows/random_sequences.yml).
"""

import argparse
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

COMMAND = [
    *(sys.executable, "-m", "pytest"),
    *("-m", "generates_sequences"),
    # Every worker runs every one of the tests, each with cases of its own, so no core is idle.
    *("-n", "auto", "--dist", "each"),
    # From tests/conftest.py.
    "--hypothesis-profile=new-cases",
]


def main() -> int:
    parser = argparse.ArgumentParser(description="Try new random sequences of operations until the time is up.")
    parser.add_argument(
        "--minutes",
        type=float,
        default=10,
        help="start no new round after this long (default: %(default)g). There's always at least one.",
    )
    minutes: float = parser.parse_args().minutes

    ends = time.monotonic() + minutes * 60
    number = 0
    while True:
        number += 1
        print(f"Round {number}", flush=True)
        status = subprocess.run(COMMAND, cwd=ROOT, check=False).returncode
        if status != 0 or time.monotonic() >= ends:
            return status


if __name__ == "__main__":
    sys.exit(main())
