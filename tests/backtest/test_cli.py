from datetime import UTC, datetime

import pytest

from seclayer.backtest.cli import _time
from seclayer.backtest.runner import BacktestConfig


def test_control_time_requires_explicit_utc() -> None:
    with pytest.raises(Exception, match="include a UTC offset"):
        _time("2025-09-22T12:00:00")
    assert _time("2025-09-22T12:00:00Z").tzinfo == UTC


def test_config_rejects_reversed_control_period() -> None:
    with pytest.raises(ValueError, match="after"):
        BacktestConfig(control_start=datetime(2025, 9, 2, tzinfo=UTC),
                       control_end=datetime(2025, 9, 1, tzinfo=UTC))
