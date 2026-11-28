"""Read-only inspector for the layer's data directory. Never writes."""

import asyncio
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import polars as pl
from fastapi import APIRouter, Query, Request

ROW_BUDGET_S = 2.0
MAX_FILES = 20_000
DELIVERY_SCAN_BYTES = 8 * 1024 * 1024
SUMMARY_CAP = 5 * 1024 * 1024
DOC_CAP = 64 * 1024
PARQUET_STORES = {"events", "baselines"}
STORES = ("events", "evidence", "states", "cache", "baselines", "deliveries", "backtest")
SUMMARY_KEYS = ("run_id", "schema_version", "config", "metrics", "limitations")
EVENT_KEYS = (
    "event_id", "airfield", "kind", "status", "hit", "signed_onset_offset_minutes",
    "truth_start", "truth_end", "archive_covered_hours", "baseline_eligible_hours",
)
DELIVERY_KEYS = (
    "ts", "delivery_id", "subscription_id", "event_id", "attempt", "outcome",
    "http_status", "error", "elapsed_ms", "retry_in_s",
)


def safe_child(root: Path, rel: str | Path) -> Path:
    """Resolve root/rel and require it to stay inside root (symlinks included)."""
    p = Path(rel)
    if p.is_absolute() or ".." in p.parts:
        raise ValueError(f"unsafe path {rel!r}")
    base = root.resolve()
    resolved = (base / p).resolve()
    if not resolved.is_relative_to(base):
        raise ValueError(f"path escapes the data dir: {rel!r}")
    return resolved


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def count_parquet_rows(files: list[str]) -> int:
    if not files:
        return 0
    return int(pl.scan_parquet(files).select(pl.len()).collect().item())


def _walk_files(root: Path, base: Path) -> tuple[list[Path], bool]:
    files: list[Path] = []
    truncated = False
    for dirpath, _dirs, names in os.walk(root, followlinks=False):
        for n in names:
            p = Path(dirpath) / n
            try:
                if p.is_symlink() and not p.resolve().is_relative_to(base):
                    continue
            except OSError:
                continue
            files.append(p)
            if len(files) >= MAX_FILES:
                return files, True
    return files, truncated


def _file_info(files: list[Path]) -> tuple[int, float | None]:
    total = 0
    newest: float | None = None
    for f in files:
        try:
            st = f.stat()
        except OSError:
            continue
        total += st.st_size
        if newest is None or st.st_mtime > newest:
            newest = st.st_mtime
    return total, newest


def _line_count(path: Path) -> int | None:
    try:
        with open(path, "rb") as f:
            return sum(1 for _ in f)
    except OSError:
        return None


async def _store_info(base: Path, name: str) -> dict:
    info: dict[str, Any] = {
        "name": name, "path": name, "exists": False, "files": 0, "bytes": 0,
        "newest_mtime": None, "rows": None,
    }
    try:
        root = safe_child(base, name)
    except ValueError:
        return info
    if not root.is_dir():
        return info
    info["exists"] = True
    files, truncated = await asyncio.to_thread(_walk_files, root, base)
    size, newest = await asyncio.to_thread(_file_info, files)
    info.update(files=len(files), bytes=size, newest_mtime=_iso(newest) if newest else None)
    if truncated:
        info["truncated"] = True
    if name in PARQUET_STORES:
        pq = sorted(str(f) for f in files if f.suffix == ".parquet")
        try:
            info["rows"] = await asyncio.wait_for(
                asyncio.to_thread(count_parquet_rows, pq), timeout=ROW_BUDGET_S
            )
        except TimeoutError:
            info["rows_timeout"] = True
        except Exception:  # noqa: BLE001 - unreadable/mixed-schema parquet: rows stay null
            pass
    elif name == "deliveries":
        logs = sorted(f for f in files if f.name.startswith("deliveries-") and f.suffix == ".jsonl")
        if logs:
            info["rows"] = await asyncio.to_thread(_line_count, logs[-1])
    return info


def _single_file(base: Path, name: str, rows: bool) -> dict:
    info: dict[str, Any] = {
        "name": name, "path": name, "exists": False, "files": 0, "bytes": 0,
        "newest_mtime": None, "rows": None,
    }
    try:
        p = safe_child(base, name)
        st = p.stat()
    except (ValueError, OSError):
        return info
    if not p.is_file():
        return info
    info.update(exists=True, files=1, bytes=st.st_size, newest_mtime=_iso(st.st_mtime))
    if rows:
        try:
            info["rows"] = count_parquet_rows([str(p)])
        except Exception:  # noqa: BLE001
            pass
    return info


def _read_json(path: Path, cap: int) -> Any:
    try:
        if path.stat().st_size > cap:
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _read_deliveries(base: Path, event_id: str | None, sub_id: str | None, limit: int) -> list[dict]:
    try:
        d = safe_child(base, "deliveries")
    except ValueError:
        return []
    if not d.is_dir():
        return []
    logs = sorted(
        (p for p in d.glob("deliveries-*.jsonl") if p.is_file() and p.resolve().is_relative_to(base)),
        key=lambda p: p.name, reverse=True,
    )
    remaining = DELIVERY_SCAN_BYTES
    out: list[dict] = []
    for log in logs:
        if remaining <= 0 or len(out) >= limit:
            break
        try:
            size = log.stat().st_size
            take = min(size, remaining)
            with open(log, "rb") as f:
                f.seek(size - take)
                data = f.read(take)
        except OSError:
            continue
        remaining -= take
        lines = data.split(b"\n")
        if take < size:
            lines = lines[1:]  # first line is partial
        for raw in reversed(lines):
            if not raw.strip():
                continue
            try:
                rec = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(rec, dict):
                continue
            if event_id and rec.get("event_id") != event_id:
                continue
            if sub_id and rec.get("subscription_id") != sub_id:
                continue
            out.append({k: rec.get(k) for k in DELIVERY_KEYS})
            if len(out) >= limit:
                break
    return out


def _read_backtest(base: Path) -> list[dict]:
    try:
        root = safe_child(base, "backtest")
    except ValueError:
        return []
    if not root.is_dir():
        return []
    runs = []
    for d in root.iterdir():
        try:
            run_dir = safe_child(base, f"backtest/{d.name}")
        except ValueError:
            continue
        if not run_dir.is_dir():
            continue
        files, docs = [], []
        for f in sorted(run_dir.iterdir()):
            if not f.is_file() or not f.resolve().is_relative_to(base):
                continue
            st = f.stat()
            files.append({"name": f.name, "bytes": st.st_size, "mtime": _iso(st.st_mtime)})
            if f.suffix == ".md":
                text = f.read_bytes()[:DOC_CAP].decode("utf-8", errors="replace")
                docs.append({"name": f.name, "text": text})
        runs.append({"name": d.name, "files": files, "summary": _compact_summary(run_dir), "docs": docs})
    runs.sort(key=lambda r: (r["name"] != "final", r["name"]))
    return runs


def _compact_summary(run_dir: Path) -> dict | None:
    doc = _read_json(run_dir / "summary.json", SUMMARY_CAP)
    if not isinstance(doc, dict):
        return None
    out = {k: doc.get(k) for k in SUMMARY_KEYS}
    events = doc.get("events")
    out["events"] = (
        [{k: e.get(k) for k in EVENT_KEYS} for e in events if isinstance(e, dict)]
        if isinstance(events, list) else []
    )
    return out


def make_router() -> APIRouter:
    router = APIRouter()

    def data_dir(request: Request) -> Path | None:
        d = request.app.state.settings.layer_data_dir
        return d.resolve() if d else None

    @router.get("/console/api/data/summary")
    async def summary(request: Request):
        base = data_dir(request)
        if base is None:
            return {"configured": False}
        stores = [await _store_info(base, n) for n in STORES]
        stores.append(await asyncio.to_thread(_single_file, base, "watchlist.parquet", True))
        stores.append(await asyncio.to_thread(_single_file, base, "watchlist.meta.json", False))
        meta = None
        try:
            meta = await asyncio.to_thread(_read_json, safe_child(base, "watchlist.meta.json"), 1024 * 1024)
        except ValueError:
            pass
        return {"configured": True, "data_dir": str(base), "stores": stores, "watchlist_meta": meta}

    @router.get("/console/api/data/deliveries")
    async def deliveries(
        request: Request,
        event_id: str | None = None,
        subscription_id: str | None = None,
        limit: int = Query(200, ge=1, le=1000),
    ):
        base = data_dir(request)
        if base is None:
            return {"configured": False}
        items = await asyncio.to_thread(_read_deliveries, base, event_id, subscription_id, limit)
        return {"configured": True, "items": items}

    @router.get("/console/api/data/backtest")
    async def backtest(request: Request):
        base = data_dir(request)
        if base is None:
            return {"configured": False}
        return {"configured": True, "runs": await asyncio.to_thread(_read_backtest, base)}

    return router
