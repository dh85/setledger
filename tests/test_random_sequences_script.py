"""What scripts/random_sequences.py runs, from running it in a small made-up project with this one's settings."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "random_sequences.py"

# mutmut runs the tests from a copy of the project without its scripts.
pytestmark = pytest.mark.skipif(not SCRIPT.exists(), reason="there's no script in mutmut's copy of the project")

# Each process that runs the marked test adds the cases it tries to a file of its own.
TRIES_CASES = """\
import os
from pathlib import Path

import pytest
from hypothesis import given, settings, strategies as st


@pytest.mark.generates_sequences
@settings(max_examples=10)
@given(st.integers(0, 2**64))
def test_marked(number):
    with Path(f"cases-{os.getpid()}.txt").open("a", encoding="utf-8") as cases:
        cases.write(f"{number}\\n")


def test_not_marked():
    Path("not-marked.txt").touch()
"""

# Each worker's first round passes, and its second fails.
FAILS_IN_THE_SECOND_ROUND = """\
import os
from pathlib import Path

import pytest
from hypothesis import given, strategies as st

EARLIER_ROUND = Path(f"{os.environ['PYTEST_XDIST_WORKER']}.txt")


@pytest.fixture(scope="module")
def second_round():
    yield EARLIER_ROUND.exists()
    EARLIER_ROUND.touch()


@pytest.mark.generates_sequences
@given(number=st.integers())
def test_marked(second_round, number):
    assert not second_round or number < 1000
"""


def run(folder: Path, tests: str, *options: str) -> subprocess.CompletedProcess[str]:
    """Run the script in a project with these tests, as CI does."""
    for name in ("scripts", "tests"):
        (folder / name).mkdir(exist_ok=True)
    shutil.copy(SCRIPT, folder / "scripts")
    shutil.copy(ROOT / "pyproject.toml", folder)
    for name in ("conftest.py", "support.py", "spotify_json.py", "apple_music_json.py", "mutation_runs.py"):
        shutil.copy(ROOT / "tests" / name, folder / "tests")
    (folder / "tests" / "test_made_up.py").write_text(tests, encoding="utf-8")
    # Without what the test run around this one set for its own processes.
    environment = {name: value for name, value in os.environ.items() if not name.startswith(("PYTEST", "COV"))}
    return subprocess.run(
        [sys.executable, "scripts/random_sequences.py", *options],
        cwd=folder,
        # With CI set, Hypothesis tries the same cases every time unless told otherwise.
        env=environment | {"CI": "true", "PYTEST_XDIST_AUTO_NUM_WORKERS": "2"},
        capture_output=True,
        encoding="utf-8",
        check=False,
    )


def test_every_run_tries_new_cases_of_the_marked_tests_only(tmp_path: Path) -> None:
    for _ in range(2):
        finished = run(tmp_path, TRIES_CASES, "--minutes", "0")
        assert finished.returncode == 0, finished.stdout + finished.stderr

    # Two runs of two processes each, and no two tried the same cases.
    tried = [path.read_text(encoding="utf-8") for path in tmp_path.glob("cases-*.txt")]
    assert len(tried) == 4
    assert len(set(tried)) == 4
    assert not (tmp_path / "not-marked.txt").exists()


def test_rounds_go_on_until_one_fails_and_show_how_to_run_the_shortened_case_again(tmp_path: Path) -> None:
    finished = run(tmp_path, FAILS_IN_THE_SECOND_ROUND, "--minutes", "10")

    assert finished.returncode != 0
    assert "number=1000" in finished.stdout
    assert "@reproduce_failure(" in finished.stdout
