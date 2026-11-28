"""Shared valid event fixtures for alerts-domain tests."""

from datetime import UTC, datetime
from typing import Any

import pytest
from alerts_fixtures import make_event


@pytest.fixture
def event() -> dict[str, Any]:
    return make_event()


@pytest.fixture
def later_time() -> datetime:
    return datetime(2026, 11, 28, 14, 30, tzinfo=UTC)
