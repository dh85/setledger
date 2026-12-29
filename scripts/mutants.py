"""Run the mutation tests, and fail on any mutant that isn't caught or known to be harmless.

mutmut keeps a mutant's result until its own function changes, but a change to one function can let a mutant of
another survive, so this deletes the results first, as main's nightly run on CI does. Two options keep them, and
retest only the mutants of what changed since:

--pull-request is what a pull request's CI runs, and what to run after each commit to one that's open. A change to
a file mutmut can't track, such as uv.lock or pyproject.toml, retests every mutant (see pyproject.toml).

--changed is for quick feedback while working. It retests only the mutants of functions whose own code changed and
those not caught last time, unless they're known to be harmless. It leaves a change to a test, a test helper, uv.lock or
pyproject.toml for the next --pull-request run, so it doesn't notice that a test no longer catches a mutant it used to.

Both miss a mutant that another function's change let survive. So run it with neither before opening a pull request.

A mutant that takes too long counts as caught, but on a busy machine one that no test catches can take too long as well.
So those are tested again, few at a time. That's slow, as most are stuck in a loop, so --changed only says how many there
are, and leaves them for the next --pull-request run.

Only one run goes at a time, as they share the mutants folder: with another going, this exits with status 75 at once.

Every run keeps .mutant-killers.tsv: which tests killed each function's mutants, so the next run tries those first
(see tests/mutation_runs.py). That changes only the order tests run in, never a mutant's result.
"""

import argparse
import contextlib
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tomllib
from collections import Counter
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HARMLESS = ROOT / "tests" / "harmless_mutants.toml"
KILLERS = ROOT / ".mutant-killers.tsv"
KILLS = ROOT / "mutants" / "kills.tsv"
LOCK = ROOT / ".mutants.lock"
# The exit status when another run is going: EX_TEMPFAIL, to try again later.
BUSY = 75
# mutmut's exit codes for a mutant stopped for taking too long, for one that was caught, for one whose function no test is
# known to run, and for one that ran its tests without being caught. Any other is a run that went wrong.
TIMEOUT_CODES = {-24, 24, 36, 152, 255}
CAUGHT_CODES = {1, 3, *TIMEOUT_CODES}
NO_TESTS_CODES = {5, 33}
SURVIVED_CODE = 0
# Few enough not to slow each other down.
SUSPECTS_AT_ONCE = 2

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


# What --changed runs have left for the next --pull-request run: the hashes of the files mutmut watches from when every
# mutant was last tested, and the functions covered by tests that have changed since.
UNTESTED = ROOT / "mutants" / "untested-changes.json"

# The mutants that survived the last run and are known to be harmless, so that --changed needn't test them again: no test
# catches them, so each runs every test it has.
HARMLESS_LAST_TIME = ROOT / "mutants" / "harmless-last-time.json"

# The mutants that took too long even when tested few at a time, with how long each took, which tells one run of a mutant
# from another. Those not here are still to be tested again.
CONFIRMED_TIMEOUTS = ROOT / "mutants" / "confirmed-timeouts.json"

# The functions there were when mutmut last found which functions every test covers. Of a newer one it may know only
# some of the tests.
COVERAGE_KNOWN = ROOT / "mutants" / "coverage-known.json"

# What decides how mutmut mutates a file, besides the file: its settings and its version.
MUTATION_SETTINGS = ("pyproject.toml", "uv.lock")


def source_digests() -> dict[str, str]:
    """The content hash of each source file and of what decides how they're mutated, by path from the project's folder."""
    paths = [*sorted((ROOT / "src").rglob("*.py")), ROOT / "uv.lock"]
    digests = {path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}
    # Only mutmut's own table, so that a change to another tool's settings doesn't have every file mutated afresh.
    settings = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["mutmut"]
    digests["pyproject.toml"] = hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()
    return digests


def save(path: Path, value: object) -> None:
    """Write a file whole or not at all, so that a run stopped part way leaves the one there was."""
    new = path.with_name(path.name + ".new")
    new.write_text(json.dumps(value, indent=1), encoding="utf-8")
    new.replace(path)


def discard_damaged(mutants: Path) -> None:
    """Delete what a run stopped part way left cut short, as mutmut doesn't write its files whole.

    Without its results, a source file is mutated and tested afresh. Without any other of these files, what's to be
    tested can't be told, so everything goes, and every mutant is tested.
    """
    for path in [*mutants.glob("*.json"), *mutants.rglob("*.meta")]:
        try:
            json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            if path.suffix != ".meta":
                print(f"{path.relative_to(ROOT)} was damaged, probably by a run that was stopped: testing every mutant")
                shutil.rmtree(mutants)
                return
            path.unlink()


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
        HARMLESS_LAST_TIME,
        CONFIRMED_TIMEOUTS,
        COVERAGE_KNOWN,
        # Those of a source file that's gone would name mutants that are gone too.
        *(meta for meta in mutants.rglob("*.meta") if (ROOT / meta.relative_to(mutants)).with_suffix("").is_file()),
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


def hash_of(path: Path) -> str:
    """The start of the SHA-256, as mutmut hashes the files it watches."""
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


def watched_files(known: Iterable[str]) -> set[str]:
    """The files mutmut retests every mutant for, those it knew and any new ones, from the project's folder."""
    settings = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    patterns = settings["tool"]["mutmut"]["cache_invalidation_files"]
    found = {path.relative_to(ROOT).as_posix() for pattern in patterns for path in ROOT.glob(pattern)}
    return {name for name in {*known, *found} if (ROOT / name).is_file()}


def is_conftest(name: str) -> bool:
    return Path(name).name == "conftest.py"


def function_of(mutant: str) -> str:
    return mutant.rsplit("__mutmut_", 1)[0]


def leave_for_later(stats: Path) -> None:
    """Have mutmut keep the results it would test again because of a changed test, test helper, dependency or setting,
    and note them, so that the next --pull-request run tests them again.

    A test in a file that changed is forgotten, so mutmut takes it as new: it finds which functions the test covers now,
    and tries it on their mutants that weren't caught. A mutant that was caught stays so. mutmut notices by itself when
    its own settings in pyproject.toml change, and still retests what they affect.
    """
    recorded = json.loads(stats.read_text(encoding="utf-8"))
    watched, tests = recorded.get("watched_file_hashes", {}), recorded.get("test_file_hashes", {})
    # Added to the note there is, if any: it holds the hashes from when every mutant was last tested.
    if UNTESTED.exists():
        note = json.loads(UNTESTED.read_text(encoding="utf-8"))
    else:
        conftests = {name: known for name, known in tests.items() if is_conftest(name)}
        note = {"watched": watched, "conftests": conftests, "functions": []}
    now = {name: hash_of(ROOT / name) for name in tests if (ROOT / name).is_file()}
    changed = {name for name, known in tests.items() if now.get(name) != known and not is_conftest(name)}

    def forgotten(test: str) -> bool:
        return test.split("::", 1)[0] in changed

    tests_by_function = recorded["tests_by_mangled_function_name"]
    # Noted now, as a test that's gone by the next --pull-request run can't say then which functions it covered.
    covered = {function for function, covering in tests_by_function.items() if any(map(forgotten, covering))}
    note["functions"] = sorted({*note["functions"], *covered})
    save(UNTESTED, note)

    recorded["tests_by_mangled_function_name"] = {
        function: [test for test in covering if not forgotten(test)] for function, covering in tests_by_function.items()
    }
    recorded["duration_by_test"] = {
        test: duration for test, duration in recorded["duration_by_test"].items() if not forgotten(test)
    }
    recorded["test_file_hashes"] = now
    # With no hashes recorded, mutmut has nothing to compare with, so it retests nothing for them.
    if watched:
        recorded["watched_file_hashes"] = {name: hash_of(ROOT / name) for name in watched_files(watched)}
    save(stats, recorded)


def take_up_what_was_left(stats: Path) -> None:
    """Have mutmut test again what --changed runs left for later."""
    note = json.loads(UNTESTED.read_text(encoding="utf-8"))
    recorded = json.loads(stats.read_text(encoding="utf-8"))
    recorded["watched_file_hashes"] = note["watched"]
    recorded["test_file_hashes"] = recorded.get("test_file_hashes", {}) | note["conftests"]
    save(stats, recorded)
    functions = set(note["functions"])
    forget_results(lambda mutant, _: function_of(mutant) in functions)


def anything_left() -> bool:
    """Whether --changed runs have left something for the next --pull-request run."""
    if not UNTESTED.exists():
        return False
    note = json.loads(UNTESTED.read_text(encoding="utf-8"))
    before = note["watched"] | note["conftests"]
    now = {name: hash_of(ROOT / name) for name in watched_files(before)}
    return bool(note["functions"]) or before != now


def forget_results(should_forget: Callable[[str, int], bool]) -> None:
    """Have mutmut test again each mutant that should be, by its name and exit code."""
    for path in (ROOT / "mutants").rglob("*.meta"):
        meta = json.loads(path.read_text(encoding="utf-8"))
        codes = meta["exit_code_by_key"]
        meta["exit_code_by_key"] = {
            mutant: None if code is not None and should_forget(mutant, code) else code for mutant, code in codes.items()
        }
        save(path, meta)


def forget_uncaught() -> None:
    """Have mutmut test again each mutant that wasn't caught, unless it survived and is known to be harmless."""
    known = set(json.loads(HARMLESS_LAST_TIME.read_text(encoding="utf-8"))) if HARMLESS_LAST_TIME.exists() else set()
    forget_results(lambda mutant, code: code not in CAUGHT_CODES and not (code == SURVIVED_CODE and mutant in known))


def exit_codes() -> dict[str, int | None]:
    """Each mutant's exit code, or None for one that's still to be tested."""
    metas = [json.loads(path.read_text(encoding="utf-8")) for path in (ROOT / "mutants").rglob("*.meta")]
    return {mutant: code for meta in metas for mutant, code in meta["exit_code_by_key"].items()}


def changes_made_by(mutants: list[str]) -> dict[str, Change]:
    with ThreadPoolExecutor(4) as pool:
        return dict(zip(mutants, pool.map(change_made_by, mutants), strict=True))


def may_be_caught_after_all(coverage_known: set[str], *, only_new_functions: bool) -> bool:
    """Whether a mutant not caught, and not known to be harmless, may be caught by a test mutmut doesn't know covers it.

    mutmut finds which functions a test covers only when the test is new or changed. So it doesn't know which of the
    other tests cover a new function, such as one split from another, or one that a change to its callers has them run.
    """
    codes = exit_codes()
    if any(code in NO_TESTS_CODES for code in codes.values()):
        return True
    uncaught = [
        mutant
        for mutant, code in codes.items()
        if code == SURVIVED_CODE and not (only_new_functions and function_of(mutant) in coverage_known)
    ]
    return not harmless_changes().issuperset(changes_made_by(uncaught).values())


def forget_what_tests_cover(stats: Path) -> None:
    """Have mutmut find again which functions every test covers. It takes every test as new, so it keeps the results of
    the mutants that were caught, and tests again those that weren't.
    """
    recorded = json.loads(stats.read_text(encoding="utf-8"))
    recorded["tests_by_mangled_function_name"] = {}
    recorded["duration_by_test"] = {}
    save(stats, recorded)


def timed_out() -> dict[str, float | None]:
    """Each mutant that took too long, with how long it took."""
    metas = [json.loads(path.read_text(encoding="utf-8")) for path in (ROOT / "mutants").rglob("*.meta")]
    return {
        mutant: meta["durations_by_key"].get(mutant)
        for meta in metas
        for mutant, code in meta["exit_code_by_key"].items()
        if code in TIMEOUT_CODES
    }


def unconfirmed_timeouts() -> list[str]:
    confirmed = json.loads(CONFIRMED_TIMEOUTS.read_text(encoding="utf-8")) if CONFIRMED_TIMEOUTS.exists() else {}
    return [mutant for mutant, took in timed_out().items() if confirmed.get(mutant, ...) != took]


def main() -> int:
    # SQLite's lock works alike on every platform, and goes with this process however it ends. If this process alone is
    # killed, mutmut's go on without the lock, so wait for them. Ctrl-C and the Stop hook stop them all.
    with contextlib.closing(sqlite3.connect(LOCK, timeout=0)) as lock:
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as error:
            if error.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                raise
            print("Another mutation run is going: they share the mutants folder, so run this once it's done.")
            return BUSY
        return run()


def run() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    keeping = parser.add_mutually_exclusive_group()
    keeping.add_argument(
        "--changed",
        action="store_true",
        help="while working: retest only functions that changed, leaving tests and dependencies for --pull-request",
    )
    keeping.add_argument(
        "--pull-request",
        action="store_true",
        help="after each commit to an open pull request, and on its CI: retest what changed, or everything if a "
        "dependency did",
    )
    options = parser.parse_args()
    stats = ROOT / "mutants" / "mutmut-stats.json"
    if not (options.changed or options.pull_request):
        shutil.rmtree(ROOT / "mutants", ignore_errors=True)
    else:
        discard_damaged(ROOT / "mutants")
    if (ROOT / "mutants").exists():
        keep_only_results(ROOT / "mutants")
        if options.changed and stats.exists():
            leave_for_later(stats)
        elif UNTESTED.exists() and stats.exists():
            take_up_what_was_left(stats)
        forget_uncaught()
    # With no results kept, mutmut finds which functions every test covers.
    finds_coverage = not stats.exists()
    if COVERAGE_KNOWN.exists():
        coverage_known = set(json.loads(COVERAGE_KNOWN.read_text(encoding="utf-8")))
    else:
        coverage_known = {function_of(mutant) for mutant in exit_codes()}
    # Taken before the run, so a file edited while it runs counts as changed next time.
    sources = source_digests()
    # Say why every mutant was retested, when a file mutmut can't track changed, since that run takes minutes.
    retested_all = [line.strip() for line in mutmut("run").splitlines() if "rerunning all mutants" in line]
    for line in retested_all:
        print(line)
    finds_coverage = finds_coverage or bool(retested_all)
    # --changed looks only at new functions, as finding coverage takes a while and a mutant is often not caught yet.
    if not finds_coverage and may_be_caught_after_all(coverage_known, only_new_functions=options.changed):
        print("Some mutants not caught may have tests mutmut doesn't know of: finding again what each test covers")
        forget_what_tests_cover(stats)
        mutmut("run")
        finds_coverage = True
    if finds_coverage:
        coverage_known = {function_of(mutant) for mutant in exit_codes()}
    save(COVERAGE_KNOWN, sorted(coverage_known))
    suspects = unconfirmed_timeouts()
    if not options.changed:
        if suspects:
            print(f"{len(suspects)} took too long: testing them again, {SUSPECTS_AT_ONCE} at a time")
            mutmut("run", "--max-children", str(SUSPECTS_AT_ONCE), *suspects)
        save(CONFIRMED_TIMEOUTS, timed_out())
    # Only now: a run stopped part way must test the changes again. A --changed run that retested every mutant, because
    # another file mutmut can't track changed, has tested these changes too.
    if options.pull_request or retested_all:
        UNTESTED.unlink(missing_ok=True)
    # A mutant's run stopped for taking too long leaves its temporary folder behind (see tests/mutation_runs.py).
    shutil.rmtree(ROOT / "mutants" / "tmp", ignore_errors=True)
    save(SOURCES, sources)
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

    codes = exit_codes()
    missed = [mutant for mutant in results if codes[mutant] not in CAUGHT_CODES]
    changes = changes_made_by(missed)
    harmless = harmless_changes()
    # By name, though names are numbered afresh when a function changes: mutmut tests all of that one's mutants again.
    save(HARMLESS_LAST_TIME, [name for name in missed if changes[name] in harmless])

    failed = False
    for mutant, (before, after) in changes.items():
        if results[mutant] != "survived" or (before, after) not in harmless:
            failed = True
            print(f"\nNot caught ({results[mutant]}): {mutant}\n- {before}\n+ {after}")
    unneeded = harmless - set(changes.values())
    # A harmless mutant that took too long may still survive when --pull-request tests it again.
    if options.changed and unneeded:
        unneeded -= set(changes_made_by(suspects).values())
    for before, after in sorted(unneeded):
        failed = True
        print(f"\nNo longer needed in {HARMLESS.relative_to(ROOT)}:\n- {before}\n+ {after}")
    if not failed:
        print(f"Every mutant was caught, apart from {len(missed)} known to be harmless.")
    if options.changed or options.pull_request:
        print("Only what changed was retested. A run with no option finds the rest.")
    if options.changed and suspects:
        print(f"{len(suspects)} took too long, so they may not be caught: --pull-request tests them again.")
    if options.changed and anything_left():
        print("Changes to tests or dependencies are left: a run with --pull-request, or with no option, tests them.")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
