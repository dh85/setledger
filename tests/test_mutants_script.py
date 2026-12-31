"""Which mutants scripts/mutants.py tests again, from running it in a small made-up project.

The project uses this one's settings, and its tests run as SetLedger's do under mutmut (tests/mutation_runs.py).

These are slow, so the normal test run leaves them out. To run them: uv run pytest -m starts_mutation_runs
"""

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "mutants.py"

pytestmark = [
    pytest.mark.starts_mutation_runs,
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


def written(function: str, before: str, after: str) -> list[str]:
    """A change to the project's source, as an entry gives it and the script prints it."""
    place = ['file = "src/made_up/__init__.py"', f"function = {json.dumps(function)}"]
    return [*place, f"before = {json.dumps(before)}", f"after = {json.dumps(after)}"]


class Project:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.source = folder / "src" / "made_up" / "__init__.py"
        self.tests = folder / "tests" / "test_numbers.py"
        self.harmless = folder / "tests" / "harmless_mutants.toml"

    @classmethod
    def create(cls, folder: Path) -> Project:
        project = cls(folder)
        for path in (project.source, project.tests, folder / "scripts" / "mutants.py"):
            path.parent.mkdir(parents=True)
        project.source.write_text(SOURCE, encoding="utf-8")
        project.tests.write_text(TESTS, encoding="utf-8")
        shutil.copy(SCRIPT, folder / "scripts")
        shutil.copy(ROOT / "pyproject.toml", folder)
        shutil.copy(ROOT / "tests" / "mutation_runs.py", folder / "tests")
        (folder / "uv.lock").touch()
        (folder / "tests" / "harmless_mutants.toml").touch()
        (folder / "tests" / "conftest.py").write_text('pytest_plugins = ["mutation_runs"]\n', encoding="utf-8")
        return project

    def edit(self, before: str, after: str) -> None:
        """Change the project's tests."""
        text = self.tests.read_text(encoding="utf-8")
        assert text.count(before) == 1
        self.tests.write_text(text.replace(before, after), encoding="utf-8")

    def excuse(self, *changes: tuple[str, str, str], reason: str = "No user could notice.") -> None:
        """List only these changes to the project's source as harmless: each a function, and the code before and after."""
        lines = ["[[harmless]]", f"reason = {json.dumps(reason)}"]
        for function, before, after in changes:
            lines += ["[[harmless.changes]]", *written(function, before, after)]
        self.harmless.write_text("\n".join(lines), encoding="utf-8")

    def start(self, *options: str) -> subprocess.Popen[str]:
        # Without what the test run around this one set for its own processes.
        ours = ("PYTEST", "COV", "MUTANT", "SETLEDGER", "PY_IGNORE")
        environment = {name: value for name, value in os.environ.items() if not name.startswith(ours)}
        command = [sys.executable, "scripts/mutants.py", *options]
        # In a session of its own, so that it can be stopped along with the processes it starts.
        return subprocess.Popen(
            command,
            cwd=self.folder,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            start_new_session=True,
        )

    def run(self, *options: str) -> Run:
        with self.start(*options) as script:
            output, _ = script.communicate()
        return Run(script.returncode, output)

    def results(self) -> dict[str, int | None]:
        """Each mutant's exit code so far, as mutmut keeps them."""
        meta = self.folder / "mutants" / "src" / "made_up" / "__init__.py.meta"
        try:
            return json.loads(meta.read_text(encoding="utf-8"))["exit_code_by_key"]
        except ValueError:
            # Caught while mutmut was writing it.
            return {}


class Run:
    def __init__(self, status: int, output: str) -> None:
        self.passed = status == 0
        self.output = output

    @property
    def tested(self) -> int:
        found = re.search(r"^Tested (\d+) of \d+ mutants", self.output, re.MULTILINE)
        assert found, self.output
        return int(found[1])


@pytest.fixture(scope="session")
def tested_project(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A made-up project whose mutants have all been tested, and caught. Tests change a copy of it, as a run is slow."""
    folder = tmp_path_factory.mktemp("made_up") / "project"
    first = Project.create(folder).run()
    assert first.passed, first.output
    assert first.tested == 4
    return folder


@pytest.fixture
def project(tested_project: Path, tmp_path: Path) -> Project:
    return Project(shutil.copytree(tested_project, tmp_path / "project"))


def test_a_new_test_retests_no_mutant_that_was_caught(project: Project) -> None:
    project.edit("def test_both", "def test_double_nothing():\n    check(double(0), 0)\n\n\ndef test_both")

    run = project.run("--pull-request")

    assert run.passed, run.output
    assert run.tested == 0


def test_a_test_weakened_so_that_it_misses_a_mutant_is_noticed(project: Project) -> None:
    project.edit("check(add_one(double(0)), 1)", "add_one(double(0))")

    run = project.run("--pull-request")

    assert not run.passed
    assert 'before = "return number + 1"\nafter = "return number + 2"' in run.output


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
    assert 'after = "return number + 2"' in run.output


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


def test_a_removed_file_retests_the_mutants_its_tests_caught(project: Project) -> None:
    project.edit("def test_both():\n    check(add_one(double(0)), 1)\n", "")
    other = project.tests.with_name("test_more_numbers.py")
    other.write_text(
        "from made_up import add_one, double\n\n\ndef test_both():\n    assert add_one(double(0)) == 1\n",
        encoding="utf-8",
    )
    assert project.run().passed
    other.unlink()

    run = project.run("--pull-request")

    assert not run.passed
    assert "Not caught (no tests): made_up.x_add_one__mutmut_1" in run.output


def test_a_changed_test_with_no_record_of_its_file_retests_every_mutant_the_file_covers(project: Project) -> None:
    # As when a run finds no record of what a test file held.
    (project.folder / "mutants" / "tests.json").unlink()
    project.edit("check(add_one(double(0)), 1)", "check(double(0) + add_one(0), 1)")

    run = project.run("--pull-request")

    assert run.passed, run.output
    assert run.tested == 4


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


@pytest.mark.parametrize("options", [[], ["--pull-request"]], ids=["full", "pull request"])
def test_a_test_marked_as_generating_sequences_catches_no_mutant(project: Project, options: list[str]) -> None:
    project.edit("from made_up", "import pytest\nfrom made_up")
    project.edit("def test_both", "@pytest.mark.generates_sequences\ndef test_both")

    run = project.run(*options)

    assert not run.passed
    assert "Not caught (no tests): made_up.x_add_one__mutmut_1" in run.output
    # Nor does the next run while working, which tries again what wasn't caught.
    again = project.run("--changed")
    assert not again.passed
    assert "Not caught (no tests): made_up.x_add_one__mutmut_1" in again.output


def test_a_test_put_back_after_a_stopped_run_is_noticed(project: Project) -> None:
    project.edit("check(add_one(double(0)), 1)", "add_one(double(0))")
    assert not project.run("--pull-request").passed
    weak = project.tests.read_text(encoding="utf-8")
    project.edit("add_one(double(0))", "check(add_one(double(0)), 1)")
    # Keeps the run going on double's mutants, once add_one's are caught.
    project.edit("from made_up", "import os\nimport time\n\nfrom made_up")
    project.edit(
        "check(double(5), 10)",
        'time.sleep(60 * ("double" in os.environ["MUTANT_UNDER_TEST"]))\n    check(double(5), 10)',
    )
    with project.start("--pull-request") as script:
        while [code for mutant, code in project.results().items() if "add_one" in mutant] != [1, 1]:
            assert script.poll() is None, "the run ended before it could be stopped"
            time.sleep(0.02)
        os.killpg(script.pid, signal.SIGKILL)
    project.tests.write_text(weak, encoding="utf-8")

    run = project.run("--pull-request")

    assert not run.passed
    assert 'after = "return number + 2"' in run.output


def test_a_note_from_an_older_script_has_every_mutant_tested(project: Project) -> None:
    note = project.folder / "mutants" / "untested-changes.json"
    note.write_text('{"watched": {}, "conftests": {}, "functions": []}', encoding="utf-8")

    run = project.run("--pull-request")

    assert run.passed, run.output
    assert run.tested == 4


def test_a_fixture_named_like_a_test_counts_as_a_helper(project: Project) -> None:
    project.edit("from made_up", "import pytest\nfrom made_up")
    project.edit(
        "def test_both():\n    check(add_one(double(0)), 1)",
        "@pytest.fixture\ndef tested_adding():\n    check(add_one(double(0)), 1)\n\n\n"
        '@pytest.mark.usefixtures("tested_adding")\ndef test_both():\n    pass',
    )
    assert project.run("--pull-request").passed
    project.edit("check(add_one(double(0)), 1)", "add_one(double(0))")

    run = project.run("--pull-request")

    assert not run.passed
    assert 'after = "return number + 2"' in run.output


def test_a_test_file_that_cannot_be_read_is_named(project: Project) -> None:
    project.edit("def test_both():", "def test_both(:")

    run = project.run("--pull-request")

    assert not run.passed
    assert 'File "tests/test_numbers.py", line 12' in run.output


def test_a_test_that_uses_a_fixture_by_name_is_still_a_test(project: Project) -> None:
    project.edit("from made_up", "import pytest\nfrom made_up")
    project.edit("def test_both", '@pytest.mark.usefixtures("tmp_path")\ndef test_both')
    assert project.run("--pull-request").passed
    project.edit("check(add_one(double(0)), 1)", "check(double(0) + add_one(0), 1)")

    run = project.run("--pull-request")

    assert run.passed, run.output
    assert run.tested == 2


ADD_ONE = [("add_one", "return number + 1", "return number - 1"), ("add_one", "return number + 1", "return number + 2")]


def test_a_harmless_change_is_excused_only_in_its_own_function(project: Project) -> None:
    project.edit("check(add_one(double(0)), 1)", "add_one(double(0))")
    project.excuse(*ADD_ONE)
    excused = project.run("--pull-request")
    assert excused.passed, excused.output
    with project.source.open("a", encoding="utf-8") as source:
        source.write("\n\ndef next_after(number):\n    return number + 1\n")
    project.edit("def test_both():", "def test_both():\n    next_after(1)")
    project.edit("import add_one, double", "import add_one, double, next_after")

    run = project.run("--pull-request")

    assert not run.passed
    assert "\n".join(written("next_after", "return number + 1", "return number + 2")) in run.output
    assert 'function = "add_one"' not in run.output


# Every kind of run, as each checks the harmless changes before it tests anything.
EVERY_RUN = pytest.mark.parametrize("options", [[], ["--pull-request"], ["--changed"]], ids=["full", "PR", "changed"])


@EVERY_RUN
def test_a_harmless_change_that_fits_two_places_in_its_function_is_refused(
    project: Project, options: list[str]
) -> None:
    # A test catches it at the first place, but not at the second.
    with project.source.open("a", encoding="utf-8") as source:
        source.write("\n\ndef next_after(number):\n    if number:\n        return number + 1\n    return number + 1\n")
    project.edit("def test_both():", "def test_both():\n    next_after(0)\n    check(next_after(1), 2)")
    project.edit("import add_one, double", "import add_one, double, next_after")
    project.excuse(("next_after", "return number + 1", "return number + 2"))

    run = project.run(*options)

    assert not run.passed
    assert "fits 2 places" in run.output
    assert "\n".join(written("next_after", "return number + 1", "return number + 2")) in run.output
    assert "Tested" not in run.output


def test_every_problem_with_the_harmless_changes_is_listed_before_any_mutant_is_tested(project: Project) -> None:
    whole = 'file = "src/made_up/__init__.py"\nfunction = "add_one"\nbefore = "a"\nafter = "b"\n'
    project.harmless.write_text(
        f"""
[[harmless]]
[[harmless.changes]]
{whole}
[[harmless]]
reason = " "
[[harmless.changes]]
{whole}
[[harmless]]
reason = "No changes."
[[harmless]]
reason = "The old form."
changes = [["return number + 1", "return number + 2"]]
[[harmless]]
reason = "Fields missing, not text, blank and unknown."
line = 7
[[harmless.changes]]
file = "src/made_up/__init__.py"
before = 3
after = ""
count = 2
[[harmless]]
reason = "Places that don't exist."
[[harmless.changes]]
{whole.replace("made_up/", "made_up/../made_up/")}
[[harmless.changes]]
{whole.replace("add_one", "add_two")}
""",
        encoding="utf-8",
    )

    run = project.run()

    assert not run.passed
    assert "Tested" not in run.output
    assert re.findall(r"^- (.*)", run.output, re.MULTILINE) == [
        "Entry 1 has no reason",
        "Entry 2 has no reason",
        "Entry 3 has no list of [[harmless.changes]] tables",
        "Entry 4, change 1 isn't a table with file, function, before and after",
        "Entry 5 has an unknown field, line",
        "Entry 5, change 1 has no function",
        "Entry 5, change 1 has no before",
        "Entry 5, change 1 has an unknown field, count",
        "Entry 2, change 1 is listed already, in entry 1",
        "Entry 6, change 1 names a file that isn't in src: src/made_up/../made_up/__init__.py",
        "Entry 6, change 2 names a function that isn't in src/made_up/__init__.py: add_two",
        "Entry 1, change 1 gives a change mutmut can't make there. Remove it, or correct it:",
    ]


@pytest.mark.parametrize(
    ("written_wrongly", "problem"),
    [
        ('[[harmles]]\nreason = "Misspelt."', "The file has an unknown field, harmles"),
        ('[harmless]\nreason = "One bracket."', "harmless isn't a list of [[harmless]] tables"),
        ('harmless = ["text"]', "harmless isn't a list of [[harmless]] tables"),
        ('[[harmless]]\nreason = "A number."\nchanges = 3', "Entry 1 has no list of [[harmless.changes]] tables"),
        (
            '[[harmless]]\nreason = "One bracket."\n[harmless.changes]\nfile = "a"',
            "Entry 1 has no list of [[harmless.changes]] tables",
        ),
        ("[[harmless]", "It isn't valid TOML: "),
    ],
    ids=["misspelt", "one table", "not tables", "changes a number", "one change table", "not TOML"],
)
def test_wrongly_written_harmless_changes_are_refused(project: Project, written_wrongly: str, problem: str) -> None:
    project.harmless.write_text(written_wrongly, encoding="utf-8")

    run = project.run("--pull-request")

    assert not run.passed
    assert f"- {problem}" in run.output
    assert "Traceback" not in run.output


def test_a_harmless_change_in_a_method_names_its_class(project: Project) -> None:
    with project.source.open("a", encoding="utf-8") as source:
        source.write("\n\nclass Counter:\n    def next_after(self, number):\n        return number + 1\n")
    project.edit("def test_both():", "def test_both():\n    Counter().next_after(1)")
    project.edit("import add_one, double", "import Counter, add_one, double")
    project.excuse(
        ("Counter.next_after", "return number + 1", "return number - 1"),
        ("Counter.next_after", "return number + 1", "return number + 2"),
    )

    run = project.run("--pull-request")

    assert run.passed, run.output


def test_a_harmless_change_that_a_test_catches_is_no_longer_needed(project: Project) -> None:
    project.excuse(ADD_ONE[1])

    run = project.run("--pull-request")

    assert not run.passed
    assert "No longer needed" in run.output
    assert "\n".join(written(*ADD_ONE[1])) in run.output
