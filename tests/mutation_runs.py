"""How the tests run under mutmut, which runs them once for each mutant, in parallel processes.

Two changes, each made only in a mutant's run, so ordinary test runs are as before:

- Each run gets its own temporary folder. Otherwise every run shares pytest's, and at its end each tidies up
  symlinks there that another run may already have removed. The FileNotFoundError that raises made mutmut report a
  caught mutant as suspicious (#103).
- The tests that killed a function's mutants last time run first. mutmut runs a mutant's tests fastest first and
  stops at the first failure, but the tests that catch a mutant tend to be the slow, specific ones, so most of a
  mutation run went on tests that pass before one fails. Only the order changes, never which tests run, so a
  mutant's result is the same either way.

scripts/mutants.py turns these on by setting SETLEDGER_MUTANT_KILLS to the file this run's kills are added to, and
SETLEDGER_MUTANT_KILLERS to the file of the last run's, if there is one. Without them this does nothing.
"""

import os
import shutil
from collections import Counter, defaultdict
from pathlib import Path

import pytest

KILLERS = "SETLEDGER_MUTANT_KILLERS"
KILLS = "SETLEDGER_MUTANT_KILLS"
_MUTANT = "__mutmut_"


def function_of(mutant: str) -> str:
    """The mutated function, which keeps its name when its mutants are numbered differently."""
    return mutant.rsplit(_MUTANT, 1)[0]


def read_killers(text: str) -> dict[str, Counter[str]]:
    """How many of each function's mutants each test killed, from lines of a function and a test, tab-separated."""
    killers: defaultdict[str, Counter[str]] = defaultdict(Counter)
    for line in text.splitlines():
        function, _, test = line.partition("\t")
        if test:
            killers[function][test] += 1
    return dict(killers)


def killers_first(tests: list[str], killed_before: Counter[str]) -> list[str]:
    """The tests, those that killed most of the function's mutants first, otherwise in the order given."""
    return sorted(tests, key=lambda test: -killed_before[test])


# Read once, when mutmut first loads the tests, so each mutant's run doesn't read it again.
_killers = read_killers(Path(os.environ[KILLERS]).read_text(encoding="utf-8")) if os.environ.get(KILLERS) else {}


def _mutant_under_test() -> str | None:
    mutant = os.environ.get("MUTANT_UNDER_TEST", "")
    return mutant if _MUTANT in mutant and os.environ.get(KILLS) else None


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    # Before pytest's own pytest_configure reads it.
    if _mutant_under_test() is not None:
        # pytest makes the folder itself, but not the folder it's in.
        folders = Path(os.environ[KILLS]).parent / "tmp"
        folders.mkdir(parents=True, exist_ok=True)
        config.option.basetemp = str(folders / str(os.getpid()))


def pytest_unconfigure(config: pytest.Config) -> None:
    if _mutant_under_test() is not None:
        shutil.rmtree(config.option.basetemp, ignore_errors=True)


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    mutant = _mutant_under_test()
    if mutant is None:
        return
    order = killers_first([item.nodeid for item in items], _killers.get(function_of(mutant), Counter()))
    position = {test: at for at, test in enumerate(order)}
    items.sort(key=lambda item: position[item.nodeid])


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    mutant = _mutant_under_test()
    if mutant is None or not report.failed:
        return
    # Each mutant runs in its own process, so every kill is one short line added at the end. On macOS and Linux,
    # where mutation runs happen, no other process's line can interleave with it. Elsewhere one might, which would
    # only muddle the order tests run in.
    with Path(os.environ[KILLS]).open("a", encoding="utf-8") as kills:
        kills.write(f"{function_of(mutant)}\t{report.nodeid}\n")
