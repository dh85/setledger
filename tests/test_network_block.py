"""No test can use the network: pytest-socket's option in pyproject.toml blocks it (#185)."""

import pytest
import requests
from pytest_socket import SocketBlockedError


# The plugin warns before it raises, and as an error that warning would be raised instead.
@pytest.mark.filterwarnings("ignore:A test tried to use socket")
def test_a_test_that_tries_to_use_the_network_is_stopped_before_it_looks_up_a_name() -> None:
    # A name that never exists (RFC 2606), so nothing real is reached even if the block is gone.
    with pytest.raises(SocketBlockedError):
        requests.get("https://spotify.invalid/", timeout=5)
