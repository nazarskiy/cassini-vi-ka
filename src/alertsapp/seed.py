"""One-time demo rule initialization."""

from .models import RuleCreate, Target
from .storage import RuleStore

DEMO_RULES: tuple[RuleCreate, ...] = (
    RuleCreate(
        name="EKCH airport disruptions",
        target=Target(kind="airfield", value="EKCH"),
        event_types=["airport_disruption"],
    ),
    RuleCreate(
        name="Any watchlist flight",
        target=None,
        event_types=["watchlist_flight"],
    ),
    RuleCreate(
        name="Synthetic demo aircraft XX-SYN01",
        target=Target(kind="aircraft", value="XX-SYN01"),
        event_types=[],
    ),
)


def seed_demo_rules(rules: RuleStore) -> int:
    """Create the demo rules only when no rules file existed at startup."""
    if rules.initialized:
        return 0
    for body in DEMO_RULES:
        rules.create(body)
    return len(DEMO_RULES)
