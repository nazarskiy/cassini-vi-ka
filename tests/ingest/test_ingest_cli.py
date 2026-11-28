import json
import os
import threading
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from seclayer.airfields import MONITORED
from seclayer.config import get_settings
from seclayer.ingest import live
from seclayer.ingest.poller import LivePoller
from seclayer.ingest.providers import PROVIDER_PRESETS, Point, make_client
from seclayer.ingest.settings import IngestSettings
from seclayer.ingest.status import read_status
from seclayer.ingest.writer import scan_states

FIXTURE = json.loads((Path(__file__).parents[1] / "fixtures" / "live" / "adsbfi_v3_point_lkpr.json").read_text())


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for k in list(os.environ):
        if k.startswith(("SECLAYER_", "CDSE_")):
            monkeypatch.delenv(k)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SECLAYER_DATA_DIR", str(tmp_path / "data"))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_args_resolve_points_and_unknown_exit_2(capsys):
    a = MONITORED["LKPR"]
    assert live.build_points(["LKPR"], [], 40) == [Point("LKPR", a.lat, a.lon, 40)]
    assert live.build_points([], ["TEST:50.1:14.2"], 40) == [Point("TEST", 50.1, 14.2, 40)]
    assert live.build_points(["lkpr", "LKPR"], [], 40) == [Point("LKPR", a.lat, a.lon, 40)]
    assert live.main(["--airfield", "XXXX", "--once"]) == 2
    assert live.main(["--airfield", "LKPR", "--radius-nm", "300", "--once"]) == 2
    assert live.main(["--point", "bad", "--once"]) == 2
    assert live.main([]) == 2
    assert live.main(["--bogus"]) == 2


def test_once_exits_0_with_final_flush(monkeypatch, tmp_path):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=FIXTURE)

    monkeypatch.setattr(live, "make_client", lambda s: make_client(s, transport=httpx.MockTransport(handler)))
    assert live.main(["--airfield", "LKPR", "--once"]) == 0
    data = tmp_path / "data"
    assert len(seen) == 1 and seen[0].url.host == "opendata.adsb.fi"
    assert list((data / "states").rglob("*.parquet"))
    st = read_status(data)
    assert st is not None and st.polls_ok == 1
    df = scan_states(data, datetime(2026, 11, 27, tzinfo=UTC), datetime(2026, 11, 28, tzinfo=UTC)).collect()
    assert df.height == 3


def test_preset_stop_event_stops_run_cleanly(tmp_path):
    s = IngestSettings()
    client = make_client(s, transport=httpx.MockTransport(lambda r: pytest.fail("no request expected")))
    p = LivePoller([Point("LKPR", 50.1, 14.26, 40)], [PROVIDER_PRESETS["adsb.fi"]], s, tmp_path, client=client)
    stop = threading.Event()
    stop.set()
    p.run(stop=stop)
    st = read_status(tmp_path)
    assert st is not None and st.polls_ok == 0
