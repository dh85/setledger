"""Run the mutation tests, and fail on any mutant that isn't caught or known to be harmless.

mutmut keeps a mutant's result until its own function changes, but a change to one function can let a mutant of
another survive, so this deletes the results first. With --changed it keeps them, and mutmut retests only the mutants
of functions that changed since, or every mutant when a file it can't track changed (see pyproject.toml). That's
quick feedback while working, and what CI runs on a pull request, but it misses a mutant that another function's
change let survive. Only a full run finds that: the one before opening a pull request, and main's nightly one.

Either way it keeps .mutant-killers.tsv: which tests killed each function's mutants, so the next run tries those first
(see tests/mutation_runs.py). That changes only the order tests run in, never a mutant's result.
"""

import argparse
import os
import shutil
import subprocess
import sys
import tomllib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HARMLESS = ROOT / "tests" / "harmless_mutants.toml"
KILLERS = ROOT / ".mutant-killers.tsv"
KILLS = ROOT / "mutants" / "kills.tsv"
CAUGHT = {"killed", "timeout"}

# The lines a mutant removes and the lines it puts in their place.
type Change = tuple[str, str]


def mutmut(*arguments: str) -> str:
    command = [sys.executable, "-m", "mutmut", *arguments]
    # The variables are inherited by mutmut's test processes, where tests/mutation_runs.py reads them.
    environment = os.environ | {"SETLEDGER_MUTANT_KILLS": str(KILLS)}
    if KILLERS.exists():
        environment["SETLEDGER_MUTANT_KILLERS"] = str(KILLERS)
    result = subprocess.run(command, cwd=ROOT, env=environment, capture_output=True, text=True, check=False)
    if result.returncode:
        raise SystemExit(f"mutmut {arguments[0]} failed:\n{(result.stdout + result.stderr)[-4000:]}")
    return result.stdout


def change_made_by(mutant: str) -> Change:
    # The first two lines of a diff name the files.
    body = mutmut("show", mutant).split("\n+++ ", 1)[1].splitlines()[1:]
    before, after = ("\n".join(line[1:].strip() for line in body if line.startswith(sign)) for sign in "-+")
    return before, after


def harmless_changes() -> set[Change]:
    groups = tomllib.loads(HARMLESS.read_text(encoding="utf-8")).get("harmless", [])
    return {(before, after) for group in groups for before, after in group["changes"]}


def git(*arguments: str) -> str:
    """git's output, or "" if git isn't there or fails, as outside a checkout."""
    try:
        result = subprocess.run(("git", *arguments), cwd=ROOT, capture_output=True, text=True, check=False)
    except OSError:
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def committed_head() -> str:
    """The commit checked out, if nothing differs from it, so a run's result is that commit's. Otherwise ""."""
    head = git("rev-parse", "HEAD")
    return head if head and not git("status", "--porcelain") else ""


def record_full_run(head: str) -> None:
    """Note that a full run passed at this commit, for the hook that reminds Claude before it opens a pull request.

    Kept in the git directory, so it's never committed and each worktree has its own.
    """
    path = git("rev-parse", "--git-path", "mutants-full-run")
    if path:
        (ROOT / path).write_text(head + "\n", encoding="utf-8")


def keep_only_results(mutants: Path) -> None:
    """Leave only the last run's results and kills in the mutants folder, so mutmut copies everything else afresh.

    mutmut never replaces a copy it has already made, and skips mutating a source file whose copy is newer than it.
    Results restored from somewhere else, such as CI's cache, are newer than the files checked out, so without this a
    changed source file, migration or test would go on running from its old copy. mutmut then keeps a mutant's result
    only if its function's code is unchanged.
    """
    keep = {mutants / "mutmut-stats.json", KILLS, *mutants.rglob("*.meta")}
    for path in sorted(mutants.rglob("*"), reverse=True):
        if path in keep:
            continue
        if path.is_dir() and not path.is_symlink():
            if not any(path.iterdir()):
                path.rmdir()
        else:
            path.unlink()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--changed",
        action="store_true",
        help="keep the last run's results and retest only what changed since: quicker, but misses what only a full run finds",
    )
    changed = parser.parse_args().changed
    head = "" if changed else committed_head()
    if not changed:
        shutil.rmtree(ROOT / "mutants", ignore_errors=True)
    elif (ROOT / "mutants").exists():
        keep_only_results(ROOT / "mutants")
    mutmut("run")
    # A mutant's run stopped for taking too long leaves its temporary folder behind (see tests/mutation_runs.py).
    shutil.rmtree(ROOT / "mutants" / "tmp", ignore_errors=True)
    # Under --changed, kills.tsv keeps the earlier runs' kills too, so it grows until the next full run. That only
    # weights the order tests run in towards tests that have killed more.
    if KILLS.exists():
        shutil.copyfile(KILLS, KILLERS)

    lines = [line.strip() for line in mutmut("results", "--all", "true").splitlines() if ": " in line]
    results = dict(line.rsplit(": ", 1) for line in lines)
    print(", ".join(f"{count} {status}" for status, count in Counter(results.values()).most_common()))
    if "killed" not in results.values():
        print("No mutant was caught, so the run itself must have gone wrong.")
        return 1

    missed = [mutant for mutant, status in results.items() if status not in CAUGHT]
    with ThreadPoolExecutor(4) as pool:
        changes = dict(zip(missed, pool.map(change_made_by, missed), strict=True))
    harmless = harmless_changes()

    failed = False
    for mutant, (before, after) in changes.items():
        if results[mutant] != "survived" or (before, after) not in harmless:
            failed = True
            print(f"\nNot caught ({results[mutant]}): {mutant}\n- {before}\n+ {after}")
    for before, after in sorted(harmless - set(changes.values())):
        failed = True
        print(f"\nNo longer needed in {HARMLESS.relative_to(ROOT)}:\n- {before}\n+ {after}")
    if not failed:
        print(f"Every mutant was caught, apart from {len(missed)} known to be harmless.")
        # Only if nothing changed while it ran either.
        if head and committed_head() == head:
            record_full_run(head)
    if changed:
        print(
            "Only what changed was retested. A full run finds the rest: before opening a pull request, and main's nightly."
        )
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
