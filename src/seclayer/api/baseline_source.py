"""Lazy bridge to the T05 baseline module, so T11 does not import it at import time."""

import importlib
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

import polars as pl


class BaselineReader(Protocol):
    def __call__(self, airfield: str, metric: str, since: datetime, until: datetime) -> pl.DataFrame: ...


@dataclass(frozen=True)
class BaselineSource:
    read: BaselineReader
    window_days: int


def default_baseline_source() -> BaselineSource | None:
    """BaselineSource from seclayer.detectors.baselines, or None if it is not available."""
    try:
        mod = importlib.import_module("seclayer.detectors.baselines")
        return BaselineSource(mod.read_baseline_series, int(mod.BASELINE_WINDOW_DAYS))
    except (ImportError, AttributeError):
        return None
