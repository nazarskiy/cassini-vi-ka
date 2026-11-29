"""Static checks for the LifeGuard landing hazard chip (T37a). Browser behaviour is checked headless."""
import re
from pathlib import Path

HTML = (Path(__file__).resolve().parent.parent / "landing" / "aircraft.html").read_text(encoding="utf-8")


def test_hazard_chip_default_off():
    m = re.search(r'<button[^>]*data-src="haz"[^>]*>', HTML)
    assert m, "hazard chip missing"
    assert 'aria-pressed="false"' in m.group(0)
    assert "haz:false" in HTML


def test_scenario_hazard_labelled_and_attributed():
    for needle in ("Scenario hazard", "EFFIS / Copernicus EMS", "GDACS", "scenario-wf-monchique", "37.40,-8.62", "real:false", 'id="hazSrc"'):
        assert needle in HTML, needle


def test_hazard_rules_and_hook():
    assert "HAZ_RULES={buffer:12,site:5,approach:10,airport:20,hospital:15,ground:10}" in HTML
    assert "window.LG={st,evaluate,HAZ}" in HTML
    assert "Five data sources" in HTML


def test_no_network_calls():
    assert "fetch(" not in HTML
    assert "XMLHttpRequest" not in HTML
