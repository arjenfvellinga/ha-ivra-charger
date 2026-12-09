"""Shared fixtures. The Home Assistant tests need pytest-homeassistant-custom-component."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _auto_enable_custom_integrations(request: pytest.FixtureRequest) -> None:
    """Load custom_components/ in the Home Assistant tests."""
    if "hass" in request.fixturenames:
        request.getfixturevalue("enable_custom_integrations")
        request.getfixturevalue("mock_bluetooth")
