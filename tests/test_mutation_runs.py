"""The order tests run in under mutmut (tests/mutation_runs.py). It never changes a mutant's result, only its speed."""

from collections import Counter

import pytest
from mutation_runs import function_of, killers_first, kills_before, read_killers


def test_a_mutant_is_known_by_its_function_whatever_its_number() -> None:
    assert (
        function_of("setledger.storage.xǁArchiveǁgroup_songs__mutmut_43") == "setledger.storage.xǁArchiveǁgroup_songs"
    )


def test_the_tests_that_killed_most_of_a_functions_mutants_run_first_and_the_rest_keep_their_order() -> None:
    killers = read_killers(
        "setledger.x_main__mutmut_1\t\n"
        "setledger.x_main__mutmut_1\ttests/test_cli.py::test_b\n"
        "setledger.x_main__mutmut_2\ttests/test_cli.py::test_c\n"
        "setledger.x_main__mutmut_3\ttests/test_cli.py::test_c\n"
        "setledger.x__summary__mutmut_1\ttests/test_cli.py::test_a\n"
    )

    order = killers_first([f"tests/test_cli.py::test_{name}" for name in "abcd"], killers["setledger.x_main"])

    assert order == [f"tests/test_cli.py::test_{name}" for name in "cbad"]


def test_a_test_that_moved_to_another_file_still_runs_first() -> None:
    killers = read_killers("setledger.x_main__mutmut_1\ttests/test_import.py::test_b\n")

    order = killers_first(
        ["tests/importing/test_items.py::test_a", "tests/importing/test_items.py::test_b"], killers["setledger.x_main"]
    )

    assert order == ["tests/importing/test_items.py::test_b", "tests/importing/test_items.py::test_a"]


def test_a_test_that_moved_keeps_its_place_among_those_that_did_not() -> None:
    killers = read_killers(
        "setledger.x_main__mutmut_1\ttests/test_cli.py::test_b\n"
        "setledger.x_main__mutmut_2\ttests/test_import.py::test_c\n"
        "setledger.x_main__mutmut_3\ttests/test_import.py::test_c\n"
    )

    order = killers_first(
        ["tests/test_cli.py::test_a", "tests/test_cli.py::test_b", "tests/importing/test_items.py::test_c"],
        killers["setledger.x_main"],
    )

    assert order == ["tests/importing/test_items.py::test_c", "tests/test_cli.py::test_b", "tests/test_cli.py::test_a"]


def test_a_moved_tests_kills_count_only_for_the_same_parameters() -> None:
    killers = read_killers("setledger.x_main__mutmut_1\ttests/test_import.py::test_a[a::b]\n")

    order = killers_first(
        ["tests/importing/test_items.py::test_a[c::b]", "tests/importing/test_items.py::test_a[a::b]"],
        killers["setledger.x_main"],
    )

    assert order == ["tests/importing/test_items.py::test_a[a::b]", "tests/importing/test_items.py::test_a[c::b]"]


def test_a_function_with_no_kills_recorded_keeps_the_order_given() -> None:
    tests = ["tests/test_cli.py::test_b", "tests/test_cli.py::test_a"]

    assert killers_first(tests, Counter()) == tests
    assert read_killers("") == {}


def test_a_function_that_moved_module_goes_by_the_kills_recorded_before_it_moved() -> None:
    killers = {"setledger.storage.x_songs": Counter({"test_a": 2})}

    assert kills_before("setledger.storage.catalogue.x_songs", killers) == Counter({"test_a": 2})


def test_a_function_and_a_test_that_both_moved_are_still_matched() -> None:
    killers = read_killers("setledger.storage.x_songs__mutmut_1\ttests/test_storage.py::test_b\n")

    order = killers_first(
        ["tests/storage/test_opening.py::test_a", "tests/storage/test_opening.py::test_b"],
        kills_before("setledger.storage.catalogue.x_songs", killers),
    )

    assert order == ["tests/storage/test_opening.py::test_b", "tests/storage/test_opening.py::test_a"]


def test_a_function_with_kills_of_its_own_goes_by_those_alone() -> None:
    killers = {
        "setledger.operations.x_songs": Counter({"test_a": 2}),
        "setledger.storage.catalogue.x_songs": Counter({"test_b": 1}),
    }

    assert kills_before("setledger.storage.catalogue.x_songs", killers) == Counter({"test_b": 1})


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("setledger.storage.x__recording", "setledger.storage.catalogue.x_recording"),
        ("setledger.storage.xǁArchiveǁgroup_songs", "setledger.storage.catalogue.x_group_songs"),
        ("setledger.operations.x_answer", "setledger.operations.xǁ_NearMissQueueǁ_answer"),
    ],
    ids=["made public", "a method made a function", "a function made a private method"],
)
def test_a_function_that_moved_is_known_whatever_its_class_and_leading_underscores(before: str, after: str) -> None:
    assert kills_before(after, {before: Counter({"test_a": 2})}) == Counter({"test_a": 2})


def test_the_kills_of_every_function_of_the_same_name_are_added_together() -> None:
    killers = {
        "setledger.operations.x_ungroup": Counter({"test_a": 1, "test_b": 2}),
        "setledger.storage.xǁArchiveǁungroup": Counter({"test_b": 3}),
        "setledger.operations.x_sets": Counter({"test_c": 5}),
    }

    assert kills_before("setledger.storage.catalogue.x_ungroup", killers) == Counter({"test_a": 1, "test_b": 5})


def test_a_function_named_like_no_other_has_no_kills_to_go_by() -> None:
    killers = {"setledger.operations.x_sets": Counter({"test_a": 1})}

    assert kills_before("setledger.operations.x_songs", killers) == Counter()


def test_a_special_method_goes_by_the_kills_of_the_same_special_method_only() -> None:
    killers = {
        "setledger.operations.xǁArtistNotFoundǁ__init__": Counter({"test_a": 1}),
        "setledger.operations.x_init": Counter({"test_b": 1}),
    }

    assert kills_before("setledger.storage.archive.xǁArchiveǁ__init__", killers) == Counter({"test_a": 1})
