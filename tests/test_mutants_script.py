"""Which mutants scripts/mutants.py tests again, from running it in a small made-up project.

The project uses this one's settings, and its tests run as SetLedger's do under mutmut (tests/mutation_runs.py).
"""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "mutants.py"

pytestmark = [
    pytest.mark.skipif(sys.platform == "win32", reason="mutation runs aren't supported on Windows"),
    # mutmut runs the tests from a copy of the project without its scripts.
    pytest.mark.skipif(not SCRIPT.exists(), reason="there's no script in mutmut's copy of the project"),
]

# mutmut makes two mutants of each function. test_both runs both functions, but can only catch the mutants of add_one, as
# half of nothing and three times nothing are nothing.
SOURCE = """\
def double(number):
    return number * 2


def add_one(number):
    return number + 1
"""

TESTS = """\
from made_up import add_one, double


def check(result, expected):
    assert result == expected


def test_double():
    check(double(5), 10)


def test_both():
    check(add_one(double(0)), 1)
"""


class Project:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.source = folder / "src" / "made_up" / "__init__.py"
        self.tests = folder / "tests" / "test_numbers.py"
        for path in (self.source, self.tests, folder / "scripts" / "mutants.py"):
            path.parent.mkdir(parents=True)
        self.source.write_text(SOURCE, encoding="utf-8")
        self.tests.write_text(TESTS, encoding="utf-8")
        shutil.copy(SCRIPT, folder / "scripts")
        shutil.copy(ROOT / "pyproject.toml", folder)
        shutil.copy(ROOT / "tests" / "mutation_runs.py", folder / "tests")
        (folder / "uv.lock").touch()
        (folder / "tests" / "harmless_mutants.toml").touch()
        (folder / "tests" / "conftest.py").write_text('pytest_plugins = ["mutation_runs"]\n', encoding="utf-8")

    def edit(self, before: str, after: str) -> None:
        """Change the project's tests."""
        text = self.tests.read_text(encoding="utf-8")
        assert text.count(before) == 1
        self.tests.write_text(text.replace(before, after), encoding="utf-8")

    def run(self, *options: str) -> Run:
        # Without what the test run around this one set for its own processes.
        ours = ("PYTEST", "COV", "MUTANT", "SETLEDGER", "PY_IGNORE")
        environment = {name: value for name, value in os.environ.items() if not name.startswith(ours)}
        command = [sys.executable, "scripts/mutants.py", *options]
        result = subprocess.run(
            command, cwd=self.folder, env=environment, capture_output=True, encoding="utf-8", check=False
        )
        return Run(result.returncode, result.stdout + result.stderr)


class Run:
    def __init__(self, status: int, output: str) -> None:
        self.passed = status == 0
        self.output = output

    @property
    def tested(self) -> int:
        found = re.search(r"^Tested (\d+) of \d+ mutants", self.output, re.MULTILINE)
        assert found, self.output
        return int(found[1])


@pytest.fixture
def project(tmp_path: Path) -> Project:
    """A made-up project whose mutants have all been tested, and caught."""
    made_up = Project(tmp_path / "project")
    first = made_up.run()
    assert first.passed, first.output
    assert first.tested == 4
    return made_up


def test_a_new_test_retests_no_mutant_that_was_caught(project: Project) -> None:
    project.edit("def test_both", "def test_double_nothing():\n    check(double(0), 0)\n\n\ndef test_both")

    run = project.run("--pull-request")

    assert run.passed, run.output
    assert run.tested == 0


def test_a_test_weakened_so_that_it_misses_a_mutant_is_noticed(project: Project) -> None:
    project.edit("check(add_one(double(0)), 1)", "add_one(double(0))")

    run = project.run("--pull-request")

    assert not run.passed
    assert "- return number + 1\n+ return number + 2" in run.output


def test_a_changed_test_retests_only_the_mutants_it_caught(project: Project) -> None:
    project.edit("check(add_one(double(0)), 1)", "check(double(0) + add_one(0), 1)")

    run = project.run("--pull-request")

    assert run.passed, run.output
    assert run.tested == 2


def test_a_removed_test_retests_the_mutants_it_caught(project: Project) -> None:
    project.edit("def test_both():\n    check(add_one(double(0)), 1)\n", "")

    run = project.run("--pull-request")

    assert not run.passed
    assert "Not caught (no tests): made_up.x_add_one__mutmut_1" in run.output


def test_a_tests_changed_parameters_count_as_a_change_to_it(project: Project) -> None:
    parameters = (
        '@pytest.mark.parametrize("number", [{}])\ndef test_both(number):\n    check(add_one(number) > 0, True)'
    )
    project.edit("from made_up", "import pytest\nfrom made_up")
    project.edit("def test_both():\n    check(add_one(double(0)), 1)", parameters.format("0, 1"))
    assert not project.run("--pull-request").passed
    project.edit("check(add_one(number) > 0, True)", "check(add_one(number) in (1, 2, 5), True)")
    project.edit("[0, 1]", "[0, 1, 4]")
    assert project.run("--pull-request").passed

    # From 1 alone, 2 more is 3, but from 0 alone, it's 2, which the test allows.
    project.edit("[0, 1, 4]", "[0]")

    run = project.run("--pull-request")

    assert not run.passed
    assert "+ return number + 2" in run.output


def test_a_changed_helper_retests_every_mutant_its_file_covers(project: Project) -> None:
    project.edit("    assert result == expected", "    assert result == expected, result")

    run = project.run("--pull-request")

    assert run.passed, run.output
    assert run.tested == 4


def test_a_helper_that_no_longer_checks_anything_is_noticed(project: Project) -> None:
    project.edit("    assert result == expected", "    assert True")

    assert not project.run("--pull-request").passed


def test_a_test_that_another_one_calls_counts_as_a_helper(project: Project) -> None:
    project.edit("check(add_one(double(0)), 1)", "check(add_one(double(0)), 1)\n    test_double()")
    assert project.run("--pull-request").passed
    project.edit("check(double(5), 10)", "check(double(6), 12)")

    run = project.run("--pull-request")

    assert run.passed, run.output
    assert run.tested == 4


def test_a_comment_or_a_new_layout_retests_nothing(project: Project) -> None:
    project.edit("def test_both():", "# Both at once.\ndef test_both():")
    project.edit("check(double(5), 10)", "check(\n        double(5), 10\n    )")

    run = project.run("--pull-request")

    assert run.passed, run.output
    assert run.tested == 0


def test_a_moved_file_retests_only_what_its_tests_caught(project: Project) -> None:
    other = project.tests.with_name("test_more_numbers.py")
    other.write_text(
        "from made_up import add_one, double\n\n\ndef test_any():\n    add_one(double(2))\n", encoding="utf-8"
    )
    assert project.run().passed
    other.rename(other.with_name("test_moved.py"))

    run = project.run("--pull-request")

    assert run.passed, run.output
    assert run.tested == 0


def test_a_mutant_with_no_test_recorded_as_catching_it_is_retested(project: Project) -> None:
    # As when it took too long.
    kills = project.folder / "mutants" / "kills.tsv"
    with kills.open("a", encoding="utf-8") as lines:
        lines.write("made_up.x_double__mutmut_1\t\n")
    project.edit("check(add_one(double(0)), 1)", "check(double(0) + add_one(0), 1)")

    run = project.run("--pull-request")

    assert run.passed, run.output
    assert run.tested == 3


def test_a_run_while_working_leaves_a_changed_test_for_the_pull_requests_run(project: Project) -> None:
    project.edit("check(add_one(double(0)), 1)", "add_one(double(0))")

    working = project.run("--changed")

    assert working.passed, working.output
    assert working.tested == 0
    assert "are left" in working.output

    pull_request = project.run("--pull-request")

    assert not pull_request.passed
    assert pull_request.tested == 2


def test_a_full_run_tests_every_mutant(project: Project) -> None:
    assert project.run().tested == 4
