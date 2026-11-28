"""Idempotent seeding with per-key tracking."""

import json
import logging

from alertsapp.app import create_app
from alertsapp.models import RuleCreate
from alertsapp.seed import LEGACY_SEEDED, SEED_RULES, seed_demo_rules
from alertsapp.settings import AlertsSettings
from alertsapp.storage import MAX_RULES, RuleStore

ALL_KEYS = [key for key, _ in SEED_RULES]


def _legacy(tmp_path, skip=()):
    rules = RuleStore(tmp_path / "rules.json")
    for key, body in SEED_RULES:
        if key in LEGACY_SEEDED and body.name not in skip:
            rules.create(body)
    return RuleStore(tmp_path / "rules.json")


def test_fresh_install_creates_five_and_records_keys(tmp_path):
    rules = RuleStore(tmp_path / "rules.json")
    path = tmp_path / "seeded_rules.json"
    assert seed_demo_rules(rules, path) == 5
    assert [r.name for r in rules.list()] == [body.name for _, body in SEED_RULES]
    assert json.loads(path.read_text()) == {"version": 1, "seeded": ALL_KEYS}


def test_second_start_is_noop(tmp_path):
    path = tmp_path / "seeded_rules.json"
    seed_demo_rules(RuleStore(tmp_path / "rules.json"), path)
    before = path.read_text()
    rules = RuleStore(tmp_path / "rules.json")
    assert seed_demo_rules(rules, path) == 0
    assert len(rules.list()) == 5
    assert path.read_text() == before


def test_legacy_install_gets_only_new_rules(tmp_path):
    rules = _legacy(tmp_path)
    path = tmp_path / "seeded_rules.json"
    assert seed_demo_rules(rules, path) == 2
    assert len(rules.list()) == 5
    assert json.loads(path.read_text())["seeded"] == ALL_KEYS


def test_legacy_install_with_deleted_legacy_rule_is_not_readded(tmp_path):
    rules = _legacy(tmp_path, skip=("Any watchlist flight",))
    assert seed_demo_rules(rules, tmp_path / "seeded_rules.json") == 2
    assert "Any watchlist flight" not in [r.name for r in rules.list()]


def test_user_deleted_seed_rule_stays_deleted(tmp_path):
    rules = RuleStore(tmp_path / "rules.json")
    path = tmp_path / "seeded_rules.json"
    seed_demo_rules(rules, path)
    port_rule = next(r for r in rules.list() if r.name == "Helsinki port activity")
    rules.delete(port_rule.id)
    assert seed_demo_rules(rules, path) == 0
    assert "Helsinki port activity" not in [r.name for r in rules.list()]


def test_corrupt_seeded_file_does_not_crash(tmp_path, caplog):
    for index, content in enumerate(("not json", '{"seeded": 5}')):
        base = tmp_path / f"legacy{index}"
        base.mkdir()
        rules = _legacy(base)
        path = base / "seeded_rules.json"
        path.write_text(content)
        with caplog.at_level(logging.WARNING):
            assert seed_demo_rules(rules, path) == 2
        names = [r.name for r in rules.list()]
        assert len(names) == len(set(names)) == 5
        assert "Unreadable" in caplog.text
        fresh = tmp_path / f"fresh{index}"
        fresh.mkdir()
        (fresh / "seeded_rules.json").write_text(content)
        fresh_rules = RuleStore(fresh / "rules.json")
        assert seed_demo_rules(fresh_rules, fresh / "seeded_rules.json") == 5
        assert len(fresh_rules.list()) == 5


def test_rule_limit_stops_and_retries(tmp_path):
    rules = RuleStore(tmp_path / "rules.json")
    for i in range(MAX_RULES - 1):
        rules.create(RuleCreate(name=f"user {i}"))
    path = tmp_path / "seeded_rules.json"
    rules_before = len(rules.list())
    assert seed_demo_rules(rules, path) == 1
    assert len(rules.list()) == rules_before + 1
    seeded = json.loads(path.read_text())["seeded"]
    assert "any-watchlist-vessel" in seeded and "helsinki-port" not in seeded
    rules.delete(rules.list()[0].id)
    assert seed_demo_rules(rules, path) == 1
    assert "helsinki-port" in json.loads(path.read_text())["seeded"]


def test_create_app_respects_seed_flag(tmp_path):
    app = create_app(AlertsSettings(data_dir=tmp_path, seed_demo_rules=False), start_sync=False)
    assert app.state.rules.list() == []
    assert not (tmp_path / "seeded_rules.json").exists()
