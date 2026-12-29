"""The order tests run in under mutmut (tests/mutation_runs.py). It never changes a mutant's result, only its speed."""

from collections import Counter

from mutation_runs import function_of, killers_first, read_killers


def test_a_mutant_is_known_by_its_function_whatever_its_number() -> None:
    assert (
        function_of("setledger.storage.xǁArchiveǁgroup_songs__mutmut_43") == "setledger.storage.xǁArchiveǁgroup_songs"
    )


def test_the_tests_that_killed_most_of_a_functions_mutants_run_first_and_the_rest_keep_their_order() -> None:
    killers = read_killers(
        "setledger.x_main\ttests/test_cli.py::test_b\n"
        "setledger.x_main\ttests/test_cli.py::test_c\n"
        "setledger.x_main\ttests/test_cli.py::test_c\n"
        "setledger.x__summary\ttests/test_cli.py::test_a\n"
    )

    order = killers_first([f"tests/test_cli.py::test_{name}" for name in "abcd"], killers["setledger.x_main"])

    assert order == [f"tests/test_cli.py::test_{name}" for name in "cbad"]


def test_a_function_with_no_kills_recorded_keeps_the_order_given() -> None:
    tests = ["tests/test_cli.py::test_b", "tests/test_cli.py::test_a"]

    assert killers_first(tests, Counter()) == tests
    assert read_killers("") == {}
