"""Shared pytest fixtures."""

import pytest

from app.state import STATE, initial_state


@pytest.fixture(autouse=True)
def _fresh_workspace_state():
    """Tests share the module-level STATE; reset it so test order cannot leak data."""
    STATE.clear()
    STATE.update(initial_state())
    yield
