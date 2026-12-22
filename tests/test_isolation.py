import pytest

from fl_mcp import paths
from fl_mcp.bridge import Bridge, FLError

USERS_OWN = paths.data_dir()  # read before any fixture runs


def test_a_test_reaches_neither_the_users_files_nor_an_open_fl():
    assert paths.data_dir() != USERS_OWN
    with pytest.raises(FLError, match="MIDI port"):
        Bridge().call({"o": "ping"})
