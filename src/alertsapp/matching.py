"""Pure normalization and rule-to-event matching helpers."""

import logging
import re
from typing import Iterable, NamedTuple

import h3

from .models import LayerEvent, Rule

H3_MAX_RESOLUTION = 7
logger = logging.getLogger(__name__)


class H3Area(NamedTuple):
    cell: str


class BBoxArea(NamedTuple):
    min_lon: float
    min_lat: float
    max_lon: float
    max_lat: float


def normalize_icao24(value: str) -> str:
    """Normalize an ICAO24 address for comparison."""
    return value.strip().lower()


def normalize_registration(value: str) -> str:
    """Upper-case a registration and remove punctuation and whitespace."""
    return re.sub(r"[^A-Z0-9]", "", value.upper())


def normalize_operator(value: str) -> str:
    """Case-fold an operator name and collapse whitespace."""
    return " ".join(value.casefold().split())


def normalize_locode(value: str) -> str:
    """Normalize a UN/LOCODE for comparison."""
    return value.strip().upper()


def normalize_vessel_id(value: str) -> str | None:
    """Return ``mmsi:<9 digits>`` or ``imo:<7 digits>``, or None when not a valid id."""
    text = value.strip().casefold()
    prefix = None
    for name in ("mmsi", "imo"):
        if text.startswith(name):
            prefix = name
            text = text[len(name):].lstrip(" :-")
            break
    digits = text.replace(" ", "")
    if not (digits.isascii() and digits.isdigit()):
        return None
    if len(digits) == 9 and prefix in (None, "mmsi"):
        return f"mmsi:{digits}"
    if len(digits) == 7 and prefix in (None, "imo"):
        return f"imo:{digits}"
    return None


def _imo_digits(value: str) -> str:
    text = value.strip().casefold()
    if text.startswith("imo"):
        text = text[3:]
    return text.strip(" :-").replace(" ", "")


def parse_area(value: str) -> H3Area | BBoxArea:
    """Parse an H3 cell (resolution up to seven) or a geographic bounding box."""
    candidate = value.strip()
    if candidate.lower().startswith("bbox:"):
        candidate = candidate[5:]
    parts = [part.strip() for part in candidate.split(",")]
    if len(parts) == 4:
        try:
            coordinates = tuple(float(part) for part in parts)
        except ValueError:
            raise ValueError("invalid bounding box") from None
        min_lon, min_lat, max_lon, max_lat = coordinates
        if not (-180 <= min_lon <= 180 and -180 <= max_lon <= 180):
            raise ValueError("invalid bounding box")
        if not (-90 <= min_lat <= 90 and -90 <= max_lat <= 90):
            raise ValueError("invalid bounding box")
        if min_lon > max_lon or min_lat > max_lat:
            raise ValueError("invalid bounding box")
        return BBoxArea(*coordinates)

    cell = candidate.lower()
    try:
        valid = h3.is_valid_cell(cell)
        resolution = h3.get_resolution(cell) if valid else H3_MAX_RESOLUTION + 1
    except (ValueError, TypeError, AttributeError):
        valid = False
        resolution = H3_MAX_RESOLUTION + 1
    if not valid or resolution > H3_MAX_RESOLUTION:
        raise ValueError("area must be an H3 cell or min_lon,min_lat,max_lon,max_lat")
    return H3Area(cell)


def rule_matches(rule: Rule, event: LayerEvent) -> bool:
    """Return whether an enabled rule matches an event across all its conditions."""
    if not rule.enabled:
        return False
    if rule.event_types and event.type.lower() not in rule.event_types:
        return False
    if event.score < rule.min_score or event.confidence < rule.min_confidence:
        return False

    target = rule.target
    if target is None:
        return True
    subject = event.subject
    if target.kind == "airfield":
        return subject.airfield is not None and subject.airfield.upper() == target.value
    if target.kind == "aircraft":
        registration_matches = (
            subject.registration is not None
            and normalize_registration(subject.registration) == normalize_registration(target.value)
        )
        icao24_matches = (
            subject.icao24 is not None
            and normalize_icao24(subject.icao24) == normalize_icao24(target.value)
        )
        return registration_matches or icao24_matches
    if target.kind == "operator":
        return (
            subject.operator is not None
            and normalize_operator(target.value) in normalize_operator(subject.operator)
        )
    if target.kind == "port":
        return subject.port is not None and normalize_locode(subject.port) == target.value
    if target.kind == "vessel":
        scheme, _, digits = target.value.partition(":")
        if scheme == "mmsi":
            return subject.mmsi is not None and subject.mmsi.strip() == digits
        if scheme == "imo":
            return subject.imo is not None and _imo_digits(subject.imo) == digits
        return False

    area = parse_area(target.value)
    if isinstance(area, H3Area):
        try:
            resolution = h3.get_resolution(area.cell)
            return h3.cell_to_parent(event.location.h3, resolution) == area.cell
        except (ValueError, TypeError, AttributeError):
            return False

    longitude, latitude = event.location.point
    return (
        area.min_lon <= longitude <= area.max_lon
        and area.min_lat <= latitude <= area.max_lat
    )


def matching_rules(rules: Iterable[Rule], event: LayerEvent) -> list[Rule]:
    """Return matching rules in input order, isolating malformed rule failures."""
    matches: list[Rule] = []
    for rule in rules:
        try:
            if rule_matches(rule, event):
                matches.append(rule)
        except Exception:
            logger.exception("Could not match rule %s", rule.id)
    return matches
