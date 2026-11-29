"""Static checks for the LifeGuard landing IRIS² link chip (T38) and pitch section 13. Browser behaviour is checked headless."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HTML = (ROOT / "landing" / "aircraft.html").read_text(encoding="utf-8")
PITCH = (ROOT / "docs" / "pitch" / "PITCH.md").read_text(encoding="utf-8")


def _tag(html_id):
    m = re.search(r'<[a-z]+[^>]*id="%s"[^>]*>' % html_id, HTML)
    assert m, html_id
    return m.group(0)


def test_iris_chip_default_off():
    m = re.search(r'<button[^>]*data-src="iris"[^>]*>(.*?)</button>', HTML, re.S)
    assert m, "iris chip missing"
    assert 'aria-pressed="false"' in m.group(0)
    assert "IRIS² link" in m.group(0)
    assert "iris:false" in HTML


def test_group_label_updated():
    assert 'aria-label="Data sources and links"' in HTML
    assert 'aria-label="Data sources"' not in HTML


def test_iris_elements_present_and_hidden():
    assert 'id="irisList"' in HTML
    for i in ("irisCard", "irisSrc", "irisLeg"):
        assert re.search(r"\shidden[\s>]", _tag(i)), i


def test_iris_labelled_simulated():
    for needle in (
        "Delivery · IRIS² secure link (simulated)",
        "IRIS² · simulated",
        "Does not depend on ground networks.",
        "delivered · end-to-end encrypted",
        "No receiving hospital selected yet",
        "expected around 2030",
        "This link is simulated",
        "Switch IRIS² link on",
        "the delivery link in the demo is simulated",
    ):
        assert needle in HTML, needle


def test_secure_delivery_box():
    assert "<b>Secure delivery</b>" in HTML
    assert "EU IRIS² satellite link (planned; simulated in this demo)" in HTML
    assert "Five data sources, one ranked answer" in HTML


def test_ranking_does_not_read_iris():
    ev = HTML[HTML.index("function evaluate(){"):HTML.index("const esc=")]
    ro = HTML[HTML.index("function renderOpts(){"):HTML.index("const svg=")]
    # renderOpts slice runs to `const svg=`, so it includes renderIris; cut that function out.
    ro = ro[:ro.index("function renderIris(")] if "function renderIris(" in ro else ro
    assert "iris" not in ev.lower()
    assert "iris" not in ro.lower()
    ri = HTML[HTML.index("function renderIris("):HTML.index("const svg=")]
    dr = HTML[HTML.index("function draw(){"):HTML.index("const ro=new ResizeObserver")]
    assert "st.iris" in ri
    assert "st.iris" in dr


def test_hazard_hooks_kept():
    assert "window.LG={st,evaluate,HAZ}" in HTML
    assert "haz:false" in HTML
    assert "HAZ_RULES={buffer:12,site:5,approach:10,airport:20,hospital:15,ground:10}" in HTML


def test_no_network_calls():
    assert "fetch(" not in HTML
    assert "XMLHttpRequest" not in HTML
    hosts = set(re.findall(r"https?://([^/\s\"'<>)]+)", HTML))
    assert hosts <= {"fonts.googleapis.com", "fonts.gstatic.com", "unpkg.com", "tile.openstreetmap.org", "www.openstreetmap.org"}, hosts


def test_pitch_section_13():
    assert "## 13. IRIS² secure delivery (roadmap; simulated in LifeGuard)" in PITCH
    for h in ("### 13.1", "### 13.2", "### 13.3", "### 13.4"):
        assert h in PITCH, h
    assert "Infrastructure for Resilience, Interconnectivity and Security by Satellite" in PITCH
    sec = PITCH[PITCH.index("## 13. IRIS²"):]
    assert "around 2030" in sec
    assert "simulated" in sec
    assert "## 12. Live sites and the maritime domain" in PITCH
