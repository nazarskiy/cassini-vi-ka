"""Idempotent demo rule seeding, tracked per seed key."""

import json
import logging
from pathlib import Path

from .models import RuleCreate, Target
from .storage import RuleLimitError, RuleStore, atomic_write_json

logger = logging.getLogger(__name__)

SEED_RULES: tuple[tuple[str, RuleCreate], ...] = (
    ("ekch-airport", RuleCreate(
        name="EKCH airport disruptions",
        target=Target(kind="airfield", value="EKCH"),
        event_types=["airport_disruption"],
    )),
    ("any-watchlist-flight", RuleCreate(
        name="Any watchlist flight",
        target=None,
        event_types=["watchlist_flight"],
    )),
    ("demo-aircraft", RuleCreate(
        name="Synthetic demo aircraft XX-SYN01",
        target=Target(kind="aircraft", value="XX-SYN01"),
        event_types=[],
    )),
    ("any-watchlist-vessel", RuleCreate(
        name="Watchlist vessel at any monitored port",
        target=None,
        event_types=["watchlist_vessel"],
    )),
    ("helsinki-port", RuleCreate(
        name="Helsinki port activity",
        target=Target(kind="port", value="FIHEL"),
        event_types=[],
    )),
)
LEGACY_SEEDED = ("ekch-airport", "any-watchlist-flight", "demo-aircraft")
DEMO_RULES: tuple[RuleCreate, ...] = tuple(body for _, body in SEED_RULES)


def _load_seeded(path: Path, was_initialized: bool) -> tuple[set[str], bool]:
    """Return the recorded seed keys and whether the record file existed and was valid."""
    fallback = set(LEGACY_SEEDED) if was_initialized else set()
    if not path.exists():
        return fallback, False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        seeded = data["seeded"]
        if not isinstance(seeded, list) or not all(isinstance(key, str) for key in seeded):
            raise ValueError("seeded must be a list of strings")
        return set(seeded), True
    except (OSError, ValueError, KeyError, TypeError):
        logger.warning("Unreadable %s; falling back to legacy seed keys", path.name)
        return fallback, False


def seed_demo_rules(rules: RuleStore, seeded_path: Path) -> int:
    """Create every seed rule whose key is not recorded in ``seeded_rules.json``."""
    was_initialized = rules.initialized
    seeded, valid_file = _load_seeded(Path(seeded_path), was_initialized)
    changed = not valid_file
    created = 0
    for key, body in SEED_RULES:
        if key in seeded:
            continue
        try:
            rules.create(body)
        except RuleLimitError:
            logger.warning("Rule limit reached; seed rule %s will be retried at next start", key)
            break
        seeded.add(key)
        created += 1
        changed = True
    if changed:
        order = [key for key, _ in SEED_RULES]
        ordered = [key for key in order if key in seeded] + sorted(seeded - set(order))
        atomic_write_json(Path(seeded_path), {"version": 1, "seeded": ordered})
    return created
