"""Holds, go-arounds and diversions. T04a ships a stub; T04b implements it."""

from __future__ import annotations

from collections.abc import Sequence

import polars as pl

from seclayer.airfields import Airfield
from seclayer.detectors.config import TrackConfig
from seclayer.detectors.schemas import empty_manoeuvres


def detect_manoeuvres(
    points: pl.DataFrame,
    segments: pl.DataFrame,
    airfield: Airfield,
    cfg: TrackConfig,
    other_airfields: Sequence[Airfield] = (),
) -> pl.DataFrame:
    """Return a MANOEUVRE_SCHEMA frame. Stub (T04a): no manoeuvres are detected yet."""
    return empty_manoeuvres()
