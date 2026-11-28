from pathlib import Path

from seclayer.ingest.history.cli import main

SEED = str(Path(__file__).parent.parent / "fixtures" / "history" / "ground_truth_seed.csv")


def test_plan_smoke(tmp_path, capsys):
    rc = main(["plan", "--ground-truth", SEED, "--events", "ekch-2025-09-22", "--data-dir", str(tmp_path)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "TOTAL ekch-2025-09-22: 36 slots on 3 dates" in out
    assert "TOTAL core: 123 slots on 12 dates" in out
    assert "TOTAL all: 363 slots on 33 dates" in out

    assert main(["plan", "--ground-truth", SEED, "--events", "nonsense", "--data-dir", str(tmp_path)]) == 2
    capsys.readouterr()
    assert main(["fetch", "--ground-truth", SEED, "--data-dir", str(tmp_path)]) == 2
    assert "pass --events core|all" in capsys.readouterr().err


def test_fetch_dry_run_makes_no_request(tmp_path, capsys, monkeypatch):
    import httpx

    def boom(self, *a, **kw):
        raise AssertionError("network access")

    monkeypatch.setattr(httpx.Client, "send", boom)
    base = ["--ground-truth", SEED, "--data-dir", str(tmp_path)]
    assert main(["fetch", "--events", "core", "--dry-run", *base]) == 0
    assert "TOTAL core: 123 slots" in capsys.readouterr().out

    # with every core slot processed, fetch finishes without a request and reports skipped_done
    from seclayer.ingest.history import SlotMeta, build_plan, load_ground_truth, select_events, write_slot
    from seclayer.airfields import MONITORED
    from datetime import UTC, datetime

    plan = build_plan(select_events(load_ground_truth(Path(SEED)), "core"), data_dir=tmp_path)
    for it in plan.items:
        k = it.key
        meta = SlotMeta(
            day=k.day, slot=k.slot, covered_start=k.start, covered_end=k.end, repo="r", release_tag="t",
            asset_name="a", radius_km=100.0, airfields={a: 0 for a in MONITORED}, raw_bytes=1, raw_sha256="x",
            records_total=1, positions_total=1, decoded_at=datetime(2026, 11, 28, tzinfo=UTC),
        )
        write_slot(tmp_path, k, {}, meta)
    assert main(["fetch", "--events", "core", *base]) == 0
    cap = capsys.readouterr()
    assert cap.err.count("skipped_done") == 123 and "skipped_done 123" in cap.out
