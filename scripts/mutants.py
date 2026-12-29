"""Run the mutation tests, and fail on any mutant that isn't caught or known to be harmless.

mutmut keeps a mutant's result until its own function changes, but a change to one function can let a mutant of
another survive, so this deletes the results first, as main's nightly run on CI does. Two options keep them, and
retest only the mutants of what changed since:

--pull-request is what a pull request's CI runs, and what to run before opening one. A change to a file mutmut can't
track, such as uv.lock or pyproject.toml, retests every mutant (see pyproject.toml).

--changed is for quick feedback while working. It leaves a change to uv.lock or pyproject.toml for the next
--pull-request run to test.

Both miss a mutant that another function's change let survive. The nightly run finds that.

Every run keeps .mutant-killers.tsv: which tests killed each function's mutants, so the next run tries those first
(see tests/mutation_runs.py). That changes only the order tests run in, never a mutant's result.
"""

import argparse
import hashlib
import json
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


SOURCES = ROOT / "mutants" / "sources.json"


# The hashes of uv.lock and pyproject.toml that the mutants were last tested with, while --changed runs leave changes
# to them for later.
UNTESTED = ROOT / "mutants" / "untested-settings.json"

# What decides how mutmut mutates a file, besides the file: its settings and its version.
MUTATION_SETTINGS = ("pyproject.toml", "uv.lock")


def source_digests() -> dict[str, str]:
    """The content hash of each source file and of mutmut's settings, by path from the project's folder."""
    paths = [*sorted((ROOT / "src").rglob("*.py")), *(ROOT / name for name in MUTATION_SETTINGS)]
    return {path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}


def keep_only_results(mutants: Path) -> None:
    """Leave the last run's results and kills in the mutants folder, and the mutated copies of source files that
    haven't changed since, so mutmut copies and mutates everything else afresh.

    mutmut never replaces a copy it has already made, and skips mutating a source file whose copy is newer than it.
    Results restored from somewhere else, such as CI's cache, are newer than the files checked out, so a changed
    source file, migration or test would go on running from its old copy. Which copies are still right is decided
    by content, recorded in sources.json after each run, since times can't be trusted. mutmut then keeps a mutant's
    result only if its function's code is unchanged.
    """
    recorded = json.loads(SOURCES.read_text(encoding="utf-8")) if SOURCES.exists() else {}
    current = source_digests()
    settings_unchanged = all(recorded.get(name) == current[name] for name in MUTATION_SETTINGS)
    unchanged = [
        mutants / source
        for source, digest in current.items()
        if settings_unchanged and source not in MUTATION_SETTINGS and recorded.get(source) == digest
    ]
    keep = {
        mutants / "mutmut-stats.json",
        KILLS,
        SOURCES,
        UNTESTED,
        *mutants.rglob("*.meta"),
        # A mutated copy, and the line spans mutmut keeps beside it, are worth keeping only alongside its results.
        *(copy for copy in unchanged if copy.with_name(copy.name + ".meta").exists()),
        *(copy.with_name(copy.name + ".spans") for copy in unchanged if copy.with_name(copy.name + ".meta").exists()),
    }
    for path in sorted(mutants.rglob("*"), reverse=True):
        if path in keep:
            continue
        if path.is_dir() and not path.is_symlink():
            if not any(path.iterdir()):
                path.rmdir()
        else:
            path.unlink()


def tested_with(stats: Path) -> dict[str, str]:
    """mutmut's hash of each file it watches, as it was when every mutant was last tested."""
    return json.loads(stats.read_text(encoding="utf-8")).get("watched_file_hashes", {})


def take_as_tested(stats: Path, hashes: dict[str, str]) -> None:
    """Have mutmut take these as the hashes of files it watches when every mutant was last tested."""
    recorded = json.loads(stats.read_text(encoding="utf-8"))
    recorded["watched_file_hashes"] = recorded.get("watched_file_hashes", {}) | hashes
    stats.write_text(json.dumps(recorded), encoding="utf-8")


def leave_settings_for_later(stats: Path) -> None:
    """Keep changes to uv.lock and pyproject.toml from retesting every mutant now, noting what the mutants were last
    tested with, so that the next --pull-request run still sees the changes.

    mutmut notices by itself when its own settings in pyproject.toml change, and still retests what they affect.
    """
    # Only when there's no note yet: with one, the hashes mutmut holds are those it was told to take.
    if not UNTESTED.exists():
        before = tested_with(stats)
        UNTESTED.write_text(json.dumps({name: before.get(name, "") for name in MUTATION_SETTINGS}), encoding="utf-8")
    # The start of the SHA-256, as mutmut hashes the files it watches.
    take_as_tested(
        stats, {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()[:12] for name in MUTATION_SETTINGS}
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    keeping = parser.add_mutually_exclusive_group()
    keeping.add_argument(
        "--changed",
        action="store_true",
        help="while working: retest only what changed, leaving uv.lock and pyproject.toml for --pull-request",
    )
    keeping.add_argument(
        "--pull-request",
        action="store_true",
        help="before opening a pull request, and on its CI: retest what changed, or everything if a dependency did",
    )
    options = parser.parse_args()
    stats = ROOT / "mutants" / "mutmut-stats.json"
    if not (options.changed or options.pull_request):
        shutil.rmtree(ROOT / "mutants", ignore_errors=True)
    elif (ROOT / "mutants").exists():
        keep_only_results(ROOT / "mutants")
        if options.changed and stats.exists():
            leave_settings_for_later(stats)
        elif UNTESTED.exists() and stats.exists():
            take_as_tested(stats, json.loads(UNTESTED.read_text(encoding="utf-8")))
    # Taken before the run, so a file edited while it runs counts as changed next time.
    sources = source_digests()
    # Say why every mutant was retested, when a file mutmut can't track changed, since that run takes minutes.
    retested_all = [line.strip() for line in mutmut("run").splitlines() if "rerunning all mutants" in line]
    for line in retested_all:
        print(line)
    # Only now: a run stopped part way must test the changes again. A --changed run that retested every mutant, because
    # another file mutmut can't track changed, has tested these changes too.
    if options.pull_request or retested_all:
        UNTESTED.unlink(missing_ok=True)
    # A mutant's run stopped for taking too long leaves its temporary folder behind (see tests/mutation_runs.py).
    shutil.rmtree(ROOT / "mutants" / "tmp", ignore_errors=True)
    SOURCES.write_text(json.dumps(sources, indent=1), encoding="utf-8")
    # When results are kept, kills.tsv keeps the earlier runs' kills too, so it grows until the next full run. That only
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
    if options.changed or options.pull_request:
        print("Only what changed was retested. main's nightly full run finds the rest.")
    if options.changed and UNTESTED.exists():
        before, now = json.loads(UNTESTED.read_text(encoding="utf-8")), tested_with(stats)
        if any(before[name] != now[name] for name in MUTATION_SETTINGS):
            print("uv.lock or pyproject.toml changed: run it with --pull-request before opening a pull request.")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
