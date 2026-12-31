"""Run the mutation tests, and fail on any mutant that isn't caught or known to be harmless.

mutmut keeps a mutant's result until its own function changes, but a change to one function can let a mutant of
another survive, so this deletes the results first, as main's nightly run on CI does. Two options keep them, and
retest only the mutants of what changed since:

--pull-request is what a pull request's CI runs, and what to run after each commit to one that's open. A change to
a file mutmut can't track, such as uv.lock or pyproject.toml, retests every mutant (see pyproject.toml). A changed or
removed test retests the mutants it caught, and a new one those that weren't caught. A mutant with no test recorded as
catching it, such as one that took too long, is retested whenever a changed test covers it. Any other change in a test
file, such as to a helper, a fixture or an import, retests every mutant its tests cover.

--changed is for quick feedback while working. It retests only the mutants of functions whose own code changed and
those not caught last time, unless they're known to be harmless. It leaves a change to a test, a test helper, uv.lock or
pyproject.toml for the next --pull-request run, so it doesn't notice that a test no longer catches a mutant it used to.

Both miss a mutant that another function's change let survive. So run it with neither before opening a pull request.

A mutant that takes too long counts as caught, but on a busy machine one that no test catches can take too long as well.
So those are tested again, few at a time. That's slow, as most are stuck in a loop, so --changed only says how many there
are, and leaves them for the next --pull-request run.

tests/harmless_mutants.toml lists the harmless ones, each excused only in its own function. Every run checks that list
before it tests anything, and stops if an entry is incomplete, or fits no place or more than one.

Only one run goes at a time, as they share the mutants folder: with another going, this exits with status 75 at once.

Every run keeps .mutant-killers.tsv: which tests killed each function's mutants, so the next run tries those first
(see tests/mutation_runs.py). That changes only the order tests run in, never a mutant's result.
"""

import argparse
import ast
import contextlib
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tomllib
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from difflib import unified_diff
from pathlib import Path
from typing import Any, NoReturn

from mutmut.mutation.file_mutation import mutate_file_contents
from mutmut.utils.format_utils import orig_function_and_class_names_from_key

ROOT = Path(__file__).resolve().parent.parent
HARMLESS = ROOT / "tests" / "harmless_mutants.toml"
KILLERS = ROOT / ".mutant-killers.tsv"
KILLS = ROOT / "mutants" / "kills.tsv"
LOCK = ROOT / ".mutants.lock"
# The exit status when another run is going: EX_TEMPFAIL, to try again later.
BUSY = 75
# mutmut's exit codes for a mutant stopped for taking too long, for one a test failed for, for one that was caught, for
# one whose function no test is known to run, and for one that ran its tests without being caught. Any other is a run that
# went wrong.
TIMEOUT_CODES = {-24, 24, 36, 152, 255}
FAILED_TEST_CODE = 1
CAUGHT_CODES = {FAILED_TEST_CODE, 3, *TIMEOUT_CODES}
NO_TESTS_CODES = {5, 33}
SURVIVED_CODE = 0
# Few enough not to slow each other down.
SUSPECTS_AT_ONCE = 2


@dataclass(frozen=True, order=True)
class Change:
    """What a mutant does: the lines it removes and those it puts in their place, and the function it does that in."""

    file: str
    # With its class, if it has one. A change inside a nested function is in the outer one.
    function: str
    before: str
    after: str

    def __str__(self) -> str:
        """As an entry in HARMLESS gives it. JSON's strings are TOML's too."""
        fields = (f"{name} = {json.dumps(value, ensure_ascii=False)}" for name, value in vars(self).items())
        return "\n".join(["[[harmless.changes]]", *fields])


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
    # The first two lines of a diff name the file.
    file, *body = mutmut("show", mutant).split("\n+++ ", 1)[1].splitlines()
    return Change(Path(file).as_posix(), function_named_in(mutant), *lines_changed(body))


def function_named_in(mutant: str) -> str:
    """The function a mutant is of, as the source has it, with its class if it has one."""
    name, class_name = orig_function_and_class_names_from_key(mutant)
    return f"{class_name}.{name}" if class_name else name


def lines_changed(diff: list[str]) -> tuple[str, str]:
    """The lines a diff removes and those it adds, without the two that name the files."""
    before, after = ("\n".join(line[1:].strip() for line in diff if line.startswith(sign)) for sign in "-+")
    return before, after


def harmless_changes() -> set[Change]:
    """The changes listed in HARMLESS. Exits with every problem there is, if any, before the minutes a run takes."""
    try:
        contents = tomllib.loads(HARMLESS.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        refuse_harmless([f"It isn't valid TOML: {error}"])
    changes, problems = read_harmless(contents)
    source = {path.relative_to(ROOT).as_posix(): path for path in (ROOT / "src").rglob("*.py")}
    listed: dict[Change, str] = {}
    for where, change in changes:
        if change in listed:
            problems.append(f"{where} is listed already, in {listed[change].split(',')[0].lower()}")
            continue
        listed[change] = where
    in_source: defaultdict[str, list[Change]] = defaultdict(list)
    for change, where in listed.items():
        if change.file not in source:
            problems.append(f"{where} names a file that isn't in src: {change.file}")
        elif change.function not in functions_in(ast.parse(source[change.file].read_bytes(), filename=change.file)):
            problems.append(f"{where} names a function that isn't in {change.file}: {change.function}")
        else:
            in_source[change.file].append(change)
    for file, wanted in in_source.items():
        for change, places in places_of(wanted, file).items():
            if places == 0:
                problems.append(
                    f"{listed[change]} gives a change mutmut can't make there. Remove it, or correct it:\n{change}"
                )
            elif places > 1:
                problems.append(
                    f"{listed[change]} fits {places} places in its function, and may be harmless in only one. Make the code "
                    f"differ, or have a test catch it:\n{change}"
                )
    if problems:
        refuse_harmless(problems)
    return set(listed)


def refuse_harmless(problems: list[str]) -> NoReturn:
    name = HARMLESS.relative_to(ROOT).as_posix()
    raise SystemExit("\n".join([f"No mutant was tested, as {name} needs correcting:", *(f"- {p}" for p in problems)]))


def read_harmless(contents: dict[str, Any]) -> tuple[list[tuple[str, Change]], list[str]]:
    """Each whole change, with where it is in the file, and what's wrong with the form of the rest."""
    changes: list[tuple[str, Change]] = []
    problems = unknown_fields("The file", contents, {"harmless"})
    entries = contents.get("harmless", [])
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        return changes, [*problems, "harmless isn't a list of [[harmless]] tables"]
    for number, entry in enumerate(entries, 1):
        where = f"Entry {number}"
        problems += unknown_fields(where, entry, {"reason", "changes"})
        if not is_text(entry.get("reason")):
            problems.append(f"{where} has no reason")
        if not isinstance(entry.get("changes"), list) or not entry["changes"]:
            problems.append(f"{where} has no list of [[harmless.changes]] tables")
            continue
        for position, change in enumerate(entry["changes"], 1):
            place = f"{where}, change {position}"
            if not isinstance(change, dict):
                problems.append(f"{place} isn't a table with file, function, before and after")
                continue
            wrong = [
                f"{place} has no {name}" for name in ("file", "function", "before") if not is_text(change.get(name))
            ]
            # Blank when the mutant only removes lines.
            if not isinstance(change.get("after"), str):
                wrong.append(f"{place} has no after")
            wrong += unknown_fields(place, change, {"file", "function", "before", "after"})
            problems += wrong
            if not wrong:
                changes.append((place, Change(**change)))
    return changes, problems


def is_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def unknown_fields(where: str, table: dict[str, Any], known: set[str]) -> list[str]:
    return [f"{where} has an unknown field, {name}" for name in table if name not in known]


def functions_in(tree: ast.Module | ast.ClassDef) -> set[str]:
    """The functions mutmut can name a mutant by: those of a module, and of its classes with the class's name."""
    found = set()
    for statement in tree.body:
        if isinstance(statement, ast.FunctionDef | ast.AsyncFunctionDef):
            found.add(statement.name)
        elif isinstance(statement, ast.ClassDef):
            found |= {f"{statement.name}.{name}" for name in functions_in(statement)}
    return found


def places_of(changes: list[Change], file: str) -> dict[Change, int]:
    """How many places in its function each of a file's changes can be made at, whether or not a test catches it there.

    That's from the mutants mutmut makes of the file as it is now. That takes a second or so for a long file, or several
    on a busy machine, and every run waits for it.
    """
    # mutmut reads its settings from the folder it's in.
    with contextlib.chdir(ROOT):
        mutated = mutate_file_contents(file, (ROOT / file).read_text(encoding="utf-8"))
    lines = mutated.code.split("\n")

    def code_of(generated: str) -> str:
        span = mutated.line_span_by_function_name[generated]
        name, _ = orig_function_and_class_names_from_key(generated)
        return "\n".join(lines[span.start - 1 : span.end]).replace(generated, name)

    # The whole function after each change: two mutants that leave the same code are one place.
    results: dict[Change, set[str]] = {change: set() for change in changes}
    functions = {change.function for change in changes}
    for mutant in mutated.mutant_names:
        function = function_named_in(mutant)
        if function in functions:
            original, code = code_of(f"{function_of(mutant)}__mutmut_orig"), code_of(mutant)
            diff = list(unified_diff(original.split("\n"), code.split("\n"), lineterm=""))[2:]
            change = Change(file, function, *lines_changed(diff))
            if change in results:
                results[change].add(code)
    return {change: len(codes) for change, codes in results.items()}


SOURCES = ROOT / "mutants" / "sources.json"


# What --changed runs have left for the next --pull-request run: the hashes of the files mutmut watches from when every
# mutant was last tested, and the mutants to test again because of tests that have changed since.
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

# What each test file held at the last run, even one that was stopped: a digest of each test, and one of everything else
# in the file.
TESTS = ROOT / "mutants" / "tests.json"
# Where the digest of everything else goes, which no test can be called.
SHARED = ""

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
            value = json.loads(path.read_text(encoding="utf-8"))
            if path == UNTESTED:
                # Missing from the note an older version of this script left.
                value["mutants"]
        except ValueError, KeyError:
            if path.suffix != ".meta":
                print(
                    f"{path.relative_to(ROOT)} was damaged by a run that was stopped, or is from an older version of this "
                    "script: testing every mutant"
                )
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
        TESTS,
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


def test_digests() -> dict[str, dict[str, str]]:
    """A digest of each test in each test file, and of everything else in the file, by path from the project's folder."""
    paths = {path.relative_to(ROOT).as_posix(): path for path in sorted((ROOT / "tests").rglob("test_*.py"))}
    return {name: digests_in(ast.parse(path.read_bytes(), filename=name)) for name, path in paths.items()}


def digests_in(tree: ast.Module) -> dict[str, str]:
    """A digest of each test function with its decorators, by name, and of everything else.

    They're of the syntax tree, so comments and layout don't count. A test the file uses elsewhere counts as shared.
    """
    used = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    parts: defaultdict[str, list[str]] = defaultdict(list)
    for statement in tree.body:
        is_test = (
            isinstance(statement, ast.FunctionDef | ast.AsyncFunctionDef)
            and statement.name.startswith("test")
            and statement.name not in used
            and not any(map(makes_a_fixture, statement.decorator_list))
        )
        parts[statement.name if is_test else SHARED].append(ast.dump(statement))
    return {name: hashlib.sha256("\n".join(part).encode()).hexdigest() for name, part in parts.items()}


def file_of(test: str) -> str:
    return test.split("::", 1)[0]


def makes_a_fixture(decorator: ast.expr) -> bool:
    """Whether it's pytest.fixture, called or not, and imported with its module or alone."""
    return ast.unparse(decorator).split("(", 1)[0].rsplit(".", 1)[-1] == "fixture"


@dataclass(frozen=True)
class ChangedTests:
    """The tests that aren't as they were at the last run: new, changed or removed."""

    # The files whose every test may have changed, because something they share did.
    files: set[str]
    # The files that are gone, and all their tests with them.
    gone: set[str]
    # The others, as mutmut names them, but without any parameters.
    tests: set[str]

    def in_changed_file(self, test: str) -> bool:
        return file_of(test) in self.files

    def __contains__(self, test: str) -> bool:
        return file_of(test) in self.files | self.gone or test.split("[", 1)[0] in self.tests


def changed_tests(hashes: dict[str, str]) -> ChangedTests:
    """What changed since the last run, given mutmut's hashes of the test files from then."""
    before: dict[str, dict[str, str]] = json.loads(TESTS.read_text(encoding="utf-8")) if TESTS.exists() else {}
    now = test_digests()
    files, gone, tests = set(), set(), set()
    for name in {*hashes, *before}:
        if is_conftest(name):
            continue
        if not (ROOT / name).is_file():
            gone.add(name)
        elif name not in before:
            # From a run that didn't record what the file held, so all that's known is whether it changed.
            if hash_of(ROOT / name) != hashes[name]:
                files.add(name)
        elif before[name].get(SHARED) != now[name].get(SHARED):
            files.add(name)
        else:
            both = {*before[name], *now[name]}
            tests |= {f"{name}::{test}" for test in both if before[name].get(test) != now[name].get(test)}
    return ChangedTests(files, gone, tests)


def kills() -> list[tuple[str, str]]:
    """Each mutant's runs since the last full run, in order: one with no test as it starts, then one with each test that
    failed (see tests/mutation_runs.py).
    """
    lines = KILLS.read_text(encoding="utf-8").splitlines() if KILLS.exists() else []
    return [(mutant, test) for mutant, _, test in (line.partition("\t") for line in lines)]


def mutant_runs() -> list[str]:
    """The mutant tested in each run since the last full run, in order."""
    return [mutant for mutant, test in kills() if not test]


def caught_by() -> dict[str, str]:
    """The test that failed in each mutant's last run, where one is recorded."""
    return {mutant: test for mutant, test in dict(kills()).items() if test}


def results_in_doubt(changed: ChangedTests, tests_by_function: dict[str, list[str]]) -> set[str]:
    """The mutants whose results may not hold now that those tests have changed.

    A mutant caught by a test that hasn't changed is still caught by it, however the others that cover it change.
    """
    covered = {function for function, tests in tests_by_function.items() if any(test in changed for test in tests)}
    covered_by_file = {
        function for function in covered if any(map(changed.in_changed_file, tests_by_function[function]))
    }
    catching = caught_by()

    def in_doubt(mutant: str, code: int | None) -> bool:
        function = function_of(mutant)
        if code == FAILED_TEST_CODE and mutant in catching:
            return function in covered_by_file or catching[mutant] in changed
        return function in covered

    return {mutant for mutant, code in exit_codes().items() if in_doubt(mutant, code)}


def take_in_test_changes(stats: Path, *, leave: bool) -> None:
    """Have mutmut take each changed test as new, and test again the mutants whose results that puts in doubt.

    mutmut goes by file, and would test again every mutant that any test in a changed file covers. A test it takes as
    new, it finds the functions of, and tries on their mutants that weren't caught.

    To leave what's in doubt for the next --pull-request run, note it instead, and have mutmut keep the results it would
    test again because of a changed test helper, dependency or setting too. mutmut notices by itself when its own
    settings in pyproject.toml change, and still retests what they affect.
    """
    recorded = json.loads(stats.read_text(encoding="utf-8"))
    watched, hashes = recorded.get("watched_file_hashes", {}), recorded.get("test_file_hashes", {})
    changed = changed_tests(hashes)
    tests_by_function = recorded["tests_by_mangled_function_name"]
    # Before the changed tests are forgotten, as a test that's gone can't say afterwards what it covered.
    in_doubt = results_in_doubt(changed, tests_by_function)
    conftests = {name: known for name, known in hashes.items() if is_conftest(name)}
    if leave:
        # Added to the note there is, if any: it holds the hashes from when every mutant was last tested.
        if UNTESTED.exists():
            note = json.loads(UNTESTED.read_text(encoding="utf-8"))
        else:
            note = {"watched": watched, "conftests": conftests, "mutants": []}
        note["mutants"] = sorted({*note["mutants"], *in_doubt})
        save(UNTESTED, note)
        # With no hashes recorded, mutmut has nothing to compare with, so it retests nothing for them.
        if watched:
            recorded["watched_file_hashes"] = {name: hash_of(ROOT / name) for name in watched_files(watched)}
    else:
        if UNTESTED.exists():
            note = json.loads(UNTESTED.read_text(encoding="utf-8"))
            in_doubt |= set(note["mutants"])
            recorded["watched_file_hashes"], conftests = note["watched"], note["conftests"]
        # First, so that a run stopped here forgets them again.
        forget_results(lambda mutant, _: mutant in in_doubt)

    recorded["tests_by_mangled_function_name"] = {
        function: [test for test in tests if test not in changed] for function, tests in tests_by_function.items()
    }
    recorded["duration_by_test"] = {
        test: duration for test, duration in recorded["duration_by_test"].items() if test not in changed
    }
    recorded["test_file_hashes"] = {name: hash_of(ROOT / name) for name in hashes if (ROOT / name).is_file()}
    if not leave:
        recorded["test_file_hashes"] |= conftests
    save(stats, recorded)


def anything_left() -> bool:
    """Whether --changed runs have left something for the next --pull-request run."""
    if not UNTESTED.exists():
        return False
    note = json.loads(UNTESTED.read_text(encoding="utf-8"))
    before = note["watched"] | note["conftests"]
    now = {name: hash_of(ROOT / name) for name in watched_files(before)}
    return bool(note["mutants"]) or before != now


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


def may_be_caught_after_all(coverage_known: set[str], harmless: set[Change], *, only_new_functions: bool) -> bool:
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
    return not harmless.issuperset(changes_made_by(uncaught).values())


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
    harmless = harmless_changes()
    stats = ROOT / "mutants" / "mutmut-stats.json"
    if not (options.changed or options.pull_request):
        shutil.rmtree(ROOT / "mutants", ignore_errors=True)
    else:
        discard_damaged(ROOT / "mutants")
    # Taken before the changes are looked for, so a file edited from then on counts as changed next time.
    tests = test_digests()
    if (ROOT / "mutants").exists():
        keep_only_results(ROOT / "mutants")
        if stats.exists():
            take_in_test_changes(stats, leave=options.changed)
        forget_uncaught()
        # Before the run too. mutmut keeps each result as it goes, so if the run is stopped, some are from these tests, and
        # putting a test back as it was must count as a change. What these changes put in doubt is forgotten or noted by now.
        save(TESTS, tests)
    # With no results kept, mutmut finds which functions every test covers.
    finds_coverage = not stats.exists()
    if COVERAGE_KNOWN.exists():
        coverage_known = set(json.loads(COVERAGE_KNOWN.read_text(encoding="utf-8")))
    else:
        coverage_known = {function_of(mutant) for mutant in exit_codes()}
    # Taken before the run, so a file edited while it runs counts as changed next time.
    sources = source_digests()
    runs_before = len(mutant_runs())
    # Say why every mutant was retested, when a file mutmut can't track changed, since that run takes minutes.
    retested_all = [line.strip() for line in mutmut("run").splitlines() if "rerunning all mutants" in line]
    for line in retested_all:
        print(line)
    finds_coverage = finds_coverage or bool(retested_all)
    # --changed looks only at new functions, as finding coverage takes a while and a mutant is often not caught yet.
    if not finds_coverage and may_be_caught_after_all(coverage_known, harmless, only_new_functions=options.changed):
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
    save(TESTS, tests)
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
    print(f"Tested {len(set(mutant_runs()[runs_before:]))} of {len(codes)} mutants.")
    missed = [mutant for mutant in results if codes[mutant] not in CAUGHT_CODES]
    changes = changes_made_by(missed)
    # By name, though names are numbered afresh when a function changes: mutmut tests all of that one's mutants again.
    save(HARMLESS_LAST_TIME, [name for name in missed if changes[name] in harmless])

    failed = False
    for mutant, change in changes.items():
        if results[mutant] != "survived" or change not in harmless:
            failed = True
            print(f"\nNot caught ({results[mutant]}): {mutant}\n{change}")
    unneeded = harmless - set(changes.values())
    # A harmless mutant that took too long may still survive when --pull-request tests it again.
    if options.changed and unneeded:
        unneeded -= set(changes_made_by(suspects).values())
    for change in sorted(unneeded):
        failed = True
        print(f"\nNo longer needed in {HARMLESS.relative_to(ROOT)}:\n{change}")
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
