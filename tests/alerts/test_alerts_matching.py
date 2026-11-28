"""Tests for target normalization and pure event matching."""

import h3
import pytest
from pydantic import ValidationError
from ulid import ULID

from alertsapp.matching import (
    BBoxArea,
    H3Area,
    matching_rules,
    normalize_icao24,
    normalize_operator,
    normalize_registration,
    parse_area,
    rule_matches,
)
from alertsapp.models import LayerEvent, Rule, RuleCreate, Target


def build_rule(body: RuleCreate) -> Rule:
    """Attach a valid rule ULID to a normalized rule body."""
    return Rule(
        **body.model_dump(),
        id=f"rul_{ULID()}",
        created_at="2026-11-28T14:00:00Z",
        updated_at="2026-11-28T14:00:00Z",
    )


def test_airfield_and_operator_targets(event):
    parsed_event = LayerEvent.model_validate(event)
    airport_rule = build_rule(
        RuleCreate(name="Airport", target=Target(kind="airfield", value=" ekch "))
    )
    assert airport_rule.target.value == "EKCH"
    assert rule_matches(airport_rule, parsed_event)

    other_airfield = {**event, "subject": {**event["subject"], "airfield": "EKBI"}}
    assert not rule_matches(airport_rule, LayerEvent.model_validate(other_airfield))
    no_airfield = {**event, "subject": {**event["subject"], "airfield": None}}
    assert not rule_matches(airport_rule, LayerEvent.model_validate(no_airfield))

    operator_rule = build_rule(
        RuleCreate(name="Operator", target=Target(kind="operator", value="  rossiya "))
    )
    assert operator_rule.target.value == "rossiya"
    rossiya = {**event, "subject": {**event["subject"], "operator": "Rossiya Airlines"}}
    assert rule_matches(operator_rule, LayerEvent.model_validate(rossiya))
    rossiya = {**rossiya, "subject": {**rossiya["subject"], "operator": "ROSSIYA  AIRLINES"}}
    assert rule_matches(operator_rule, LayerEvent.model_validate(rossiya))
    aeroflot = {**event, "subject": {**event["subject"], "operator": "Aeroflot"}}
    assert not rule_matches(operator_rule, LayerEvent.model_validate(aeroflot))


def test_aircraft_target_matches_icao24_or_registration(event):
    aircraft_rule = build_rule(
        RuleCreate(name="Aircraft", target=Target(kind="aircraft", value=" XX-SYN01 "))
    )
    registration_event = {
        **event,
        "subject": {"kind": "aircraft", "registration": "xx syn01"},
    }
    assert aircraft_rule.target.value == "XX-SYN01"
    assert rule_matches(aircraft_rule, LayerEvent.model_validate(registration_event))

    icao_rule = build_rule(
        RuleCreate(name="ICAO", target=Target(kind="aircraft", value="00FFEE"))
    )
    icao_event = {**event, "subject": {"kind": "aircraft", "icao24": "00ffee"}}
    assert rule_matches(icao_rule, LayerEvent.model_validate(icao_event))
    wrong_icao = {**icao_event, "subject": {"kind": "aircraft", "icao24": "00ffef"}}
    assert not rule_matches(icao_rule, LayerEvent.model_validate(wrong_icao))
    no_identifiers = {**event, "subject": {"kind": "aircraft"}}
    assert not rule_matches(icao_rule, LayerEvent.model_validate(no_identifiers))


def test_area_target_h3_parent_and_inclusive_bbox(event):
    parsed_event = LayerEvent.model_validate(event)
    parent = h3.cell_to_parent(parsed_event.location.h3, 5)
    h3_rule = build_rule(
        RuleCreate(name="H3", target=Target(kind="area", value=parent.upper()))
    )
    assert h3_rule.target.value == parent
    assert rule_matches(h3_rule, parsed_event)

    other_cell = h3.latlng_to_cell(48.0, 2.0, 5)
    other_rule = build_rule(
        RuleCreate(name="Other H3", target=Target(kind="area", value=other_cell))
    )
    assert not rule_matches(other_rule, parsed_event)
    exact_rule = build_rule(
        RuleCreate(
            name="Exact H3",
            target=Target(kind="area", value=parsed_event.location.h3),
        )
    )
    assert rule_matches(exact_rule, parsed_event)

    edge_box = "12.65,55.62,12.65,55.62"
    bbox_rule = build_rule(
        RuleCreate(name="BBox", target=Target(kind="area", value=edge_box))
    )
    assert isinstance(parse_area(edge_box), BBoxArea)
    assert rule_matches(bbox_rule, parsed_event)
    beside_rule = build_rule(
        RuleCreate(name="Beside", target=Target(kind="area", value="13,55,14,56"))
    )
    assert not rule_matches(beside_rule, parsed_event)


def test_threshold_types_disabled_and_order(event):
    parsed_event = LayerEvent.model_validate(event)
    matching = build_rule(
        RuleCreate(
            name="Matches",
            event_types=["AIRPORT_DISRUPTION"],
            min_score=0.87,
            min_confidence=0.6,
        )
    )
    disabled = build_rule(RuleCreate(name="Disabled", enabled=False))
    wrong_type = build_rule(RuleCreate(name="Wrong type", event_types=["watchlist_flight"]))
    any_type = build_rule(RuleCreate(name="Any type"))
    assert rule_matches(matching, parsed_event)
    assert not rule_matches(disabled, parsed_event)
    assert not rule_matches(wrong_type, parsed_event)
    assert rule_matches(any_type, LayerEvent.model_validate({**event, "type": "gnss_interference"}))
    assert matching_rules([disabled, matching, any_type], parsed_event) == [matching, any_type]

    low_score = LayerEvent.model_validate({**event, "score": 0.869})
    assert not rule_matches(matching, low_score)
    low_confidence = LayerEvent.model_validate({**event, "confidence": 0.599})
    assert not rule_matches(matching, low_confidence)


def test_target_and_rule_validation_errors(event):
    invalid_targets = [
        {"kind": "airfield", "value": "EK"},
        {"kind": "airfield", "value": "EKCHX"},
        {"kind": "operator", "value": "ab"},
        {"kind": "area", "value": h3.latlng_to_cell(50, 10, 8)},
        {"kind": "area", "value": "13,55,12,56"},
        {"kind": "area", "value": "1,2,3"},
        {"kind": "area", "value": "200,0,201,1"},
    ]
    for target in invalid_targets:
        with pytest.raises(ValidationError):
            Target.model_validate(target)
    with pytest.raises(ValidationError):
        RuleCreate(name=" ")
    with pytest.raises(ValidationError):
        RuleCreate(name="Bad channel", channels=["sms"])
    with pytest.raises(ValidationError):
        RuleCreate(name="Extra", unexpected=True)
    with pytest.raises(ValidationError):
        RuleCreate(name="Bad score", min_score=1.5)

    accepted = RuleCreate(name="Valid", channels=["slack", "slack"], event_types=["A", "a"])
    assert accepted.channels == ["feed", "slack"]
    assert accepted.event_types == ["a"]


def test_unknown_upstream_fields_and_event_ids_are_checked(event):
    extra_event = {
        **event,
        "future_top_level": True,
        "location": {**event["location"], "future_location": True},
        "subject": {**event["subject"], "future_subject": True},
        "type": "gnss_interference",
    }
    parsed = LayerEvent.model_validate(extra_event)
    assert parsed.type == "gnss_interference"
    with pytest.raises(ValidationError):
        LayerEvent.model_validate({**event, "score": 1.2})
    with pytest.raises(ValidationError):
        LayerEvent.model_validate({**event, "id": "evt_not-a-ulid"})


def test_normalizers_and_area_parsing():
    assert normalize_icao24(" 00FFEE ") == "00ffee"
    assert normalize_registration("XX-SYN01") == "XXSYN01"
    assert normalize_operator("  AIR   France ") == "air france"
    assert isinstance(parse_area("871f05818ffffff"), H3Area)
    assert isinstance(parse_area("12,50,13,56"), BBoxArea)
    with pytest.raises(ValueError):
        parse_area("not-an-area")


def test_maritime_event_validates_and_matches_by_area_only(event):
    from alerts_fixtures import make_event as make_raw

    raw = make_raw(
        type="watchlist_vessel", domain="maritime",
        subject={"kind": "vessel", "mmsi": "273272850", "imo": "9302139", "name": "GEFEST",
                 "flag": "RU", "port": "FIHMN"},
        location={"h3": "871122135ffffff", "point": [27.183, 60.564]},
    )
    ev = LayerEvent.model_validate(raw)
    assert ev.subject.mmsi == "273272850" and ev.subject.port == "FIHMN" and ev.domain == "maritime"
    assert not rule_matches(build_rule(RuleCreate(name="AF", target=Target(kind="airfield", value="EKCH"))), ev)
    assert not rule_matches(build_rule(RuleCreate(name="AC", target=Target(kind="aircraft", value="00ffee"))), ev)
    parent = h3.cell_to_parent(ev.location.h3, 5)
    assert rule_matches(build_rule(RuleCreate(name="Area", target=Target(kind="area", value=parent))), ev)
    assert rule_matches(build_rule(RuleCreate(name="Any")), ev)
    assert LayerEvent.model_validate(event).domain == "air"
