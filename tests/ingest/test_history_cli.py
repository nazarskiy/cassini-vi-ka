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
