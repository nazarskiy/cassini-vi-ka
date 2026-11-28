"""Content-addressed file store for event evidence."""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import polars as pl

from ..config import Settings, get_settings
from ..models import Event, Evidence, EvidenceKind
from .canonical import canonical_json_bytes
from .track import MAX_POINTS_PER_TRACK, MAX_TRACKS, build_track_geojson

URI_PREFIX = "evidence:sha256/"
EXT_MEDIA_TYPES: dict[str, str] = {
    "geojson": "application/geo+json",
    "json": "application/json",
    "png": "image/png",
}
ALLOWED_EXT_BY_KIND: dict[EvidenceKind, frozenset[str]] = {
    EvidenceKind.track: frozenset({"geojson"}),
    EvidenceKind.image_chip: frozenset({"png", "json"}),
    EvidenceKind.watchlist_hit: frozenset({"json", "geojson"}),
    EvidenceKind.gnss_quality: frozenset({"json", "geojson"}),
    EvidenceKind.coverage: frozenset({"json", "geojson"}),
}
MAX_EVIDENCE_BYTES: int = 20 * 1024 * 1024

_URI_RE = re.compile(r"evidence:sha256/([0-9a-f]{64})\.(geojson|json|png)")
_SHA_RE = re.compile(r"[0-9a-f]{64}")
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


class EvidenceError(Exception): ...


class InvalidEvidenceUri(EvidenceError, ValueError):
    """Not our scheme, malformed, or bad extension."""


class EvidenceNotFound(EvidenceError, LookupError):
    """Valid uri, no file on disk."""


class EvidenceIntegrityError(EvidenceError):
    """File hash != sha256 recorded in Evidence, or uri hash != sha256."""


def make_uri(sha256: str, ext: str) -> str:
    if not _SHA_RE.fullmatch(sha256) or ext not in EXT_MEDIA_TYPES:
        raise InvalidEvidenceUri(f"bad sha256/ext: {sha256!r}, {ext!r}")
    return f"{URI_PREFIX}{sha256}.{ext}"


def parse_uri(uri: str) -> tuple[str, str]:
    m = _URI_RE.fullmatch(uri) if isinstance(uri, str) else None
    if m is None:
        raise InvalidEvidenceUri(f"not an evidence uri: {uri!r}")
    return m.group(1), m.group(2)


def media_type_for_uri(uri: str) -> str:
    return EXT_MEDIA_TYPES[parse_uri(uri)[1]]


class EvidenceStore:
    def __init__(self, root: Path) -> None:
        self.root: Path = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> EvidenceStore:
        return cls((settings or get_settings()).evidence_dir)

    def resolve(self, uri: str) -> Path:
        sha, ext = parse_uri(uri)
        return self.root / sha[:2] / f"{sha}.{ext}"

    def put_bytes(
        self,
        data: bytes,
        *,
        kind: EvidenceKind,
        ext: str,
        source: str,
        captured_at: datetime,
        evidence_id: str = "ev1",
    ) -> Evidence:
        kind = EvidenceKind(kind)
        if ext not in ALLOWED_EXT_BY_KIND[kind]:
            raise ValueError(f"extension {ext!r} not allowed for kind {kind.value!r}")
        if not 0 < len(data) <= MAX_EVIDENCE_BYTES:
            raise ValueError(f"evidence size must be 1..{MAX_EVIDENCE_BYTES} bytes, got {len(data)}")
        if ext == "png":
            if not data.startswith(_PNG_MAGIC):
                raise ValueError("data is not a PNG (bad signature)")
        else:
            try:
                json.loads(data.decode("utf-8"))
            except ValueError as e:  # includes UnicodeDecodeError and JSONDecodeError
                raise ValueError(f"data is not valid UTF-8 JSON: {e}") from e

        sha = hashlib.sha256(data).hexdigest()
        uri = make_uri(sha, ext)
        path = self.resolve(uri)
        # build (and validate) before any write, so a rejected call leaves no file
        ev = Evidence(
            id=evidence_id, kind=kind, uri=uri, sha256=sha, source=source, captured_at=captured_at
        )

        try:
            if path.read_bytes() == data:
                return ev
        except OSError:
            pass

        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.parent / f".{sha}.{uuid.uuid4().hex[:8]}.tmp"
        try:
            with open(tmp, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
        return ev

    def put_json(
        self,
        obj: Any,
        *,
        kind: EvidenceKind,
        source: str,
        captured_at: datetime,
        evidence_id: str = "ev1",
        ext: str = "json",
    ) -> Evidence:
        return self.put_bytes(
            canonical_json_bytes(obj),
            kind=kind,
            ext=ext,
            source=source,
            captured_at=captured_at,
            evidence_id=evidence_id,
        )

    def put_track_geojson(
        self,
        states: pl.DataFrame,
        *,
        source: str,
        captured_at: datetime,
        evidence_id: str = "ev1",
        max_points: int = MAX_POINTS_PER_TRACK,
        max_tracks: int = MAX_TRACKS,
    ) -> Evidence:
        geo = build_track_geojson(states, max_points=max_points, max_tracks=max_tracks)
        return self.put_bytes(
            canonical_json_bytes(geo),
            kind=EvidenceKind.track,
            ext="geojson",
            source=source,
            captured_at=captured_at,
            evidence_id=evidence_id,
        )

    def put_png(
        self, data: bytes, *, source: str, captured_at: datetime, evidence_id: str = "ev1"
    ) -> Evidence:
        return self.put_bytes(
            data,
            kind=EvidenceKind.image_chip,
            ext="png",
            source=source,
            captured_at=captured_at,
            evidence_id=evidence_id,
        )

    def open(self, evidence: Evidence) -> tuple[bytes, str]:
        sha, ext = parse_uri(evidence.uri)
        if sha != evidence.sha256:
            raise EvidenceIntegrityError("uri hash does not match evidence.sha256")
        path = self.resolve(evidence.uri)
        try:
            data = path.read_bytes()
        except FileNotFoundError as e:
            raise EvidenceNotFound(evidence.uri) from e
        if hashlib.sha256(data).hexdigest() != evidence.sha256:
            raise EvidenceIntegrityError(f"stored file does not match sha256 for {evidence.uri}")
        return data, EXT_MEDIA_TYPES[ext]

    def verify(self, evidence: Evidence) -> bool:
        try:
            self.open(evidence)
        except (InvalidEvidenceUri, EvidenceNotFound, EvidenceIntegrityError, OSError):
            return False
        return True


def number_evidence(items: Sequence[Evidence], start: int = 1) -> list[Evidence]:
    return [
        Evidence.model_validate({**e.model_dump(), "id": f"ev{i}"})
        for i, e in enumerate(items, start=start)
    ]


def find_evidence(event: Event, evidence_id: str) -> Evidence | None:
    return next((e for e in event.evidence if e.id == evidence_id), None)
