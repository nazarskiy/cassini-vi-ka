"""Sequential slot fetcher: download one heatmap member by Range, decode it, store the Parquet."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Literal

import httpx

from seclayer.airfields import MONITORED, Airfield
from seclayer.models import utcnow

from .config import HistorySettings
from .github import AssetNotFound, DownloadError, GitHubClient, RangeNotSupported, RangeReader, ReleaseAsset
from .heatmap import HeatmapFormatError, decode_heatmap
from .plan import Plan, SlotKey, repo_for
from .store import SlotMeta, is_slot_done, write_slot
from .tar import HeatmapIndex, TarFormatError, walk_heatmap_index

log = logging.getLogger(__name__)

SlotStatus = Literal["fetched", "skipped_done", "missing_in_archive", "out_of_coverage", "failed"]


@dataclass(frozen=True)
class SlotResult:
    key: SlotKey
    status: SlotStatus
    bytes_downloaded: int
    rows: Mapping[str, int]  # per airfield, empty unless fetched
    error: str | None
    elapsed_s: float


@dataclass(frozen=True)
class FetchSummary:
    results: tuple[SlotResult, ...]
    bytes_downloaded: int
    elapsed_s: float

    @property
    def ok(self) -> bool:
        return not any(r.status == "failed" for r in self.results)


@dataclass(frozen=True)
class DayContext:
    asset: ReleaseAsset
    reader: RangeReader
    index: Mapping[int, tuple[int, int]]  # slot -> (data_offset, size)


class HistoryFetcher:
    def __init__(
        self,
        settings: HistorySettings,
        *,
        client: httpx.Client | None = None,
        airfields: Mapping[str, Airfield] | None = None,
        clock: Callable[[], datetime] = utcnow,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.settings = settings
        self._owns_client = client is None
        self._client = client or httpx.Client(
            headers={"User-Agent": settings.user_agent}, timeout=httpx.Timeout(settings.timeout_s, connect=10.0)
        )
        self._airfields = dict(airfields if airfields is not None else MONITORED)
        self._clock = clock
        self._sleep = sleep
        self._gh = GitHubClient(settings, self._client, clock=clock, sleep=sleep)
        self._days: dict[date, DayContext] = {}
        self._day_errors: dict[date, str] = {}

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    # --- per-day context ----------------------------------------------------
    def _index_cache(self, asset: ReleaseAsset) -> Path:
        return self.settings.cache_dir / "tarindex" / f"{asset.tag}.json"

    def _load_index(self, asset: ReleaseAsset) -> dict[int, tuple[int, int]] | None:
        try:
            d = json.loads(self._index_cache(asset).read_text(encoding="utf-8"))
            sz = d["first_part_size"]
            if sz is not None and asset.first_part_size is not None and sz != asset.first_part_size:
                return None
            return {int(k): (int(v[0]), int(v[1])) for k, v in d["slots"].items()}
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            return None

    def day_context(self, day: date) -> DayContext:
        if day in self._days:
            return self._days[day]
        if day in self._day_errors:
            raise AssetNotFound(self._day_errors[day])
        try:
            asset = self._gh.resolve_release(day)
        except AssetNotFound as e:
            self._day_errors[day] = str(e)
            raise
        reader = RangeReader(self._gh, asset, self.settings, sleep=self._sleep)
        slots = self._load_index(asset)
        if slots is None:
            idx: HeatmapIndex = walk_heatmap_index(reader.read)
            slots = dict(idx.slots)
            path = self._index_cache(asset)
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name("." + path.name + ".tmp")
            tmp.write_text(
                json.dumps({
                    "asset_name": asset.asset_name,
                    "first_part_size": asset.first_part_size,
                    "slots": {f"{s:02d}": list(v) for s, v in sorted(slots.items())},
                }),
                encoding="utf-8",
            )
            os.replace(tmp, path)
        ctx = DayContext(asset, reader, slots)
        self._days[day] = ctx
        return ctx

    def exact_sizes(self, plan: Plan) -> dict[SlotKey, int]:
        sizes: dict[SlotKey, int] = {}
        for day in sorted({i.key.day for i in plan.items if i.status == "todo"}):
            try:
                ctx = self.day_context(day)
            except AssetNotFound as e:
                log.warning("%s", e)
                continue
            for i in plan.items:
                if i.key.day == day and i.status == "todo" and i.key.slot in ctx.index:
                    sizes[i.key] = ctx.index[i.key.slot][1]
        return sizes

    # --- one slot -----------------------------------------------------------
    def _raw_path(self, key: SlotKey) -> Path:
        return self.settings.cache_dir / "raw" / f"dt={key.day:%Y-%m-%d}" / f"{key.slot:02d}.bin.ttf"

    def fetch_slot(self, key: SlotKey) -> SlotResult:
        t0 = time.monotonic()

        def result(status: SlotStatus, nbytes: int = 0, rows: Mapping[str, int] | None = None, error: str | None = None):
            return SlotResult(key, status, nbytes, rows or {}, error, time.monotonic() - t0)

        s = self.settings
        if is_slot_done(s.data_dir, key, self._airfields, s.radius_km):
            return result("skipped_done")  # no network access before this check
        if repo_for(key.day) is None:
            return result("out_of_coverage")
        try:
            ctx = self.day_context(key.day)
            if key.slot not in ctx.index:
                log.warning("%s slot %d is not in the archive", key.day, key.slot)
                return result("missing_in_archive")
            offset, size = ctx.index[key.slot]
            raw_path = self._raw_path(key)
            downloaded = 0
            frames = stats = data = None
            for attempt in (1, 2):
                if not (raw_path.exists() and raw_path.stat().st_size == size):
                    downloaded += ctx.reader.download_to(offset, size, raw_path)
                data = raw_path.read_bytes()
                try:
                    frames, stats = decode_heatmap(
                        data, day=key.day, slot=key.slot, airfields=self._airfields, radius_km=s.radius_km
                    )
                    break
                except HeatmapFormatError as e:
                    raw_path.unlink(missing_ok=True)
                    raw_path.with_name(raw_path.name + ".part").unlink(missing_ok=True)
                    if attempt == 2:
                        return result("failed", downloaded, error=f"corrupt heatmap after re-download: {e}")
                    log.warning("%s slot %d: %s; downloading again", key.day, key.slot, e)
            meta = SlotMeta(
                day=key.day, slot=key.slot, covered_start=key.start, covered_end=key.end,
                repo=ctx.asset.repo, release_tag=ctx.asset.tag, asset_name=ctx.asset.asset_name,
                radius_km=s.radius_km, airfields=dict(stats.rows_per_airfield), raw_bytes=len(data),
                raw_sha256=hashlib.sha256(data).hexdigest(), records_total=stats.records_total,
                positions_total=stats.positions_total, decoded_at=self._clock(),
            )
            write_slot(s.data_dir, key, frames, meta)
            if not s.keep_raw:
                raw_path.unlink(missing_ok=True)
            return result("fetched", downloaded, stats.rows_per_airfield)
        except (AssetNotFound, DownloadError, RangeNotSupported, TarFormatError) as e:
            return result("failed", error=f"{type(e).__name__}: {e}")

    def fetch_plan(
        self, plan: Plan, *, progress: Callable[[SlotResult, int, int], None] | None = None
    ) -> FetchSummary:
        """Every plan item in plan order; finished slots come back as skipped_done without network access."""
        t0 = time.monotonic()
        results: list[SlotResult] = []
        total = len(plan.items)
        for n, item in enumerate(plan.items, start=1):
            r = self.fetch_slot(item.key)
            results.append(r)
            if progress:
                progress(r, n, total)
        return FetchSummary(tuple(results), sum(r.bytes_downloaded for r in results), time.monotonic() - t0)
