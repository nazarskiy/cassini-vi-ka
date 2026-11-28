"""Overpass elements -> Facility: tag rules, speciality inference, description, dedupe, helipad join.

Data is OpenStreetMap (ODbL). All keyword tables match on accent-stripped word tokens: a keyword
matches when a token equals it or starts with it; keywords listed as exact match whole tokens only
(never raw substrings, so "ocni" does not hit "nemocnice"). The curated name overrides below are
hand-written knowledge about well-known Czech centres, not derived from OSM.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import h3

from seclayer.facilities.model import Address, Facility, FacilitySource, Kind

H3_RES = 7
_NAME_CAP = 200
_DEFAULT_NAME = {"hospital": "Hospital", "police": "Police station", "fire_station": "Fire station"}

# ---------------------------------------------------------------------------- text helpers

_EXTRA_FOLD = str.maketrans({"ł": "l", "ø": "o", "đ": "d", "ß": "ss", "æ": "ae", "œ": "oe", "ı": "i"})
_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def norm_text(*parts: str | None) -> str:
    """Accent-stripped, lower-case, non-alphanumerics collapsed to single spaces."""
    s = " ".join(p for p in parts if p)
    s = unicodedata.normalize("NFKD", s.casefold())
    s = "".join(c for c in s if not unicodedata.combining(c)).translate(_EXTRA_FOLD)
    return _NON_ALNUM.sub(" ", s).strip()


def _kw_regex(keywords: Iterable[str], exact: Iterable[str] = ()) -> re.Pattern[str]:
    alts = [r"\b" + re.escape(norm_text(k)) for k in keywords]
    alts += [r"\b" + re.escape(norm_text(k)) + r"\b" for k in exact]
    return re.compile("(?:" + "|".join(alts) + ")")


def _clean(v: Any, cap: int | None = None) -> str | None:
    if v is None:
        return None
    s = re.sub(r"\s+", " ", str(v)).strip()
    if not s:
        return None
    return s[:cap] if cap else s


# ---------------------------------------------------------------------------- vocab + tables

SPECIALITIES = (
    "emergency", "trauma", "surgery", "internal_medicine", "cardiology", "oncology", "paediatrics",
    "neonatology", "obstetrics_gynaecology", "orthopaedics", "neurology", "neurosurgery", "psychiatry",
    "ophthalmology", "ent", "dermatology", "urology", "nephrology_dialysis", "infectious_diseases",
    "pulmonology", "gastroenterology", "endocrinology", "rheumatology", "geriatrics", "rehabilitation",
    "radiology", "burns", "plastic_surgery", "palliative_care", "long_term_care", "intensive_care",
    "dentistry", "other",
)

_TAG_ALIASES: dict[str, tuple[str, ...]] = {}


def _alias(spec: str, *targets: str) -> None:
    for k in spec.split("|"):
        _TAG_ALIASES[k] = targets


_alias("emergency", "emergency")
_alias("internal|internal_medicine|general_internal", "internal_medicine")
_alias("surgery|general_surgery", "surgery")
_alias("trauma|traumatology|trauma_surgery", "trauma")
_alias("cardiology|cardiac_surgery|cardiovascular", "cardiology")
_alias("oncology|clinical_oncology|radiotherapy", "oncology")
_alias("paediatrics|pediatrics", "paediatrics")
_alias("child_psychiatry", "psychiatry", "paediatrics")
_alias("neonatology", "neonatology")
_alias("gynaecology|gynecology|obstetrics|maternity|midwifery", "obstetrics_gynaecology")
_alias("orthopaedics|orthopedics", "orthopaedics")
_alias("neurology", "neurology")
_alias("neurosurgery", "neurosurgery")
_alias("psychiatry|psychology|psychotherapy", "psychiatry")
_alias("ophthalmology", "ophthalmology")
_alias("otolaryngology|ent|otorhinolaryngology", "ent")
_alias("dermatology|dermatovenereology|venereology", "dermatology")
_alias("urology", "urology")
_alias("nephrology|dialysis|renal", "nephrology_dialysis")
_alias("infectious_diseases|infectious", "infectious_diseases")
_alias("pulmonology|pneumology|respiratory", "pulmonology")
_alias("gastroenterology", "gastroenterology")
_alias("endocrinology|diabetology", "endocrinology")
_alias("rheumatology", "rheumatology")
_alias("geriatrics", "geriatrics")
_alias("rehabilitation|physiotherapy|physical_medicine", "rehabilitation")
_alias("radiology|diagnostic_radiology|nuclear_medicine", "radiology")
_alias("burns", "burns")
_alias("plastic_surgery|aesthetic|cosmetic", "plastic_surgery")
_alias("palliative|lenitive|hospice", "palliative_care")
_alias("long_term_care", "long_term_care")
_alias("intensive|intensive_care|icu|anaesthesiology", "intensive_care")
_alias("dentistry|oral_surgery|stomatology", "dentistry")
_DROPPED_TAGS = {"general", "general_practice"}

# (speciality, prefix keywords, exact-token keywords)
_INFER_TABLE: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    ("oncology", ("onkolog", "oncolog", "cancer", "rakovin"), ()),
    ("cardiology", ("kardio", "cardio", "srdec"), ("ikem",)),
    ("orthopaedics", ("ortoped", "orthoped"), ()),
    ("trauma", ("traumatolog", "trauma", "urazov"), ()),
    ("paediatrics", ("detsk", "detem", "pediatr", "paediatr", "children", "kinder"), ("dets",)),
    ("neonatology", ("neonatolog", "novorozen"), ()),
    ("obstetrics_gynaecology", ("porodnic", "gyneko", "gynaeco", "gynecolog", "maternity", "materska"), ("women",)),
    ("neurology", ("neurolog", "neurol"), ()),
    ("neurosurgery", ("neurochirurg",), ()),
    ("psychiatry", ("psychiatr", "neuropsychiatr", "duseven", "psychoterap"), ()),
    ("ophthalmology", ("ocni", "ophthalm", "oftalm"), ("oci",)),
    ("ent", ("usni", "otorhino", "otolaryng"), ("ent", "orl")),
    ("dermatology", ("kozni", "dermat", "kozne"), ()),
    ("urology", ("urolog",), ()),
    ("nephrology_dialysis", ("dialyz", "nefrolog", "ledvin"), ()),
    ("infectious_diseases", ("infekc", "infectious"), ()),
    ("pulmonology", ("plicni", "pneumolog", "tuberkul", "respirac"), ("plic",)),
    ("rehabilitation", ("rehabilit", "lazne"), ()),
    ("burns", ("popalen",), ("burn",)),
    ("plastic_surgery", ("plasticke", "plastic", "estetick"), ()),
    ("palliative_care", ("hospic", "paliativ"), ()),
    ("geriatrics", ("geriatr",), ()),
    ("long_term_care", ("dlouhodob", "lecebna dlouhodobe nemocnych"), ("ldn",)),
    ("dentistry", ("stomatolog", "dental"), ()),
    ("radiology", ("radiolog", "nuklearn", "nuclear"), ()),
    ("emergency", ("urgent", "pohotovost", "emergency department"), ()),
    ("rheumatology", ("revmatolog",), ()),
    ("endocrinology", ("endokrinolog", "diabetolog"), ()),
    ("gastroenterology", ("gastroenterolog",), ()),
)
_INFER_RX = [(sp, _kw_regex(p, e)) for sp, p, e in _INFER_TABLE]
# Keywords that make a hospital "specialised": every inference keyword except the generic ones.
_SPECIALISED_RX = _kw_regex(
    [k for sp, p, _ in _INFER_TABLE if sp not in ("emergency", "long_term_care", "geriatrics") for k in p]
    + ["transfuz"],
    [k for sp, _, e in _INFER_TABLE if sp not in ("emergency", "long_term_care", "geriatrics") for k in e],
)

_PSYCH_RX = _kw_regex(["psychiatr", "neuropsychiatr", "psychoterap", "duseven", "mental health"])
_CHILD_RX = _kw_regex(["detsk", "pediatr", "paediatr", "children", "kinder", "detem", "dorost"])
_LDN_RX = _kw_regex([], ["ldn"])
_REHAB_RX = _kw_regex(["rehabilit", "lecebn", "lazne", "sanator", "rekonvalescen"], ["spa"])
_UNIV_RX = _kw_regex(["fakultni", "univerzit", "university", "universitats", "teaching hospital"], ["fn"])
_SPECIAL_EXTRA_RX = _kw_regex(["porodnic", "gyneko", "traumatolog", "popalen", "stomatolog", "dialyz", "hospic"])
_USTAV_RX = _kw_regex(["urolog", "radiolog", "transfuz"])
_USTAV_WORD_RX = _kw_regex(["ustav"])
_GENERAL_RX = _kw_regex(["nemocnice", "hospital", "krankenhaus", "szpital", "sjukhus", "sairaala", "haigla"])
_POLIKLINIKA_RX = _kw_regex(["poliklinik"])

# Hand-curated Czech overrides, keyed by norm_text(full name). Applied only without a
# healthcare:speciality tag; they win over keyword rules (including exact keywords like "ikem").
HOSPITAL_OVERRIDES: dict[str, tuple[str, tuple[str, ...] | None]] = {
    "nemocnice na homolce": ("specialised", ("cardiology", "neurosurgery")),
    "ikem": ("specialised", ("cardiology",)),
    "institut klinicke a experimentalni mediciny": ("specialised", ("cardiology",)),
    "fn u sv anny v brne": ("university", None),
    "ustav pro peci o matku a dite": ("specialised", ("neonatology", "obstetrics_gynaecology")),
}

_OPERATOR_TYPES = {"public", "private", "government", "private_non_profit", "religious", "community", "ngo", "military"}

# ---------------------------------------------------------------------------- geography

_CZ_POLYGON: tuple[tuple[float, float], ...] = (  # (lon, lat), coarse, clockwise from the Aš tip
    (12.09, 50.32), (12.52, 50.40), (12.95, 50.42), (13.40, 50.58), (13.80, 50.80), (14.30, 50.90),
    (14.33, 50.98), (14.45, 51.05), (14.82, 50.86), (15.05, 51.02), (15.43, 50.82), (16.20, 50.62),
    (16.65, 50.30), (17.20, 50.40), (17.75, 50.32), (18.05, 50.10), (18.55, 50.05), (18.90, 49.70),
    (18.77, 49.45), (18.40, 49.40), (18.00, 49.10), (17.75, 48.95), (17.13, 48.80), (16.95, 48.62),
    (16.45, 48.77), (15.90, 48.77), (15.25, 48.97), (14.95, 48.76), (14.70, 48.58), (14.00, 48.63),
    (13.84, 48.77), (13.50, 48.97), (13.20, 49.15), (12.85, 49.35), (12.55, 49.65), (12.40, 49.85),
    (12.12, 50.12),
)


def _in_czechia(lon: float, lat: float) -> bool:
    inside = False
    n = len(_CZ_POLYGON)
    for i in range(n):
        x1, y1 = _CZ_POLYGON[i]
        x2, y2 = _CZ_POLYGON[(i + 1) % n]
        if (y1 > lat) != (y2 > lat) and lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def haversine_m(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi, dlmb = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2
    return 2 * 6371008.8 * math.asin(math.sqrt(a))


def element_point(el: dict) -> tuple[float, float] | None:
    """(lon, lat) of an Overpass element, or None when missing or implausible."""
    lat = el.get("lat")
    lon = el.get("lon")
    if lat is None or lon is None:
        c = el.get("center") or {}
        lat, lon = c.get("lat"), c.get("lon")
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return None
    if lat == 0 and lon == 0:
        return None
    if not (30 <= lat <= 72 and -25 <= lon <= 45):
        return None
    return lon, lat


class HelipadIndex:
    """Helipads bucketed by h3 res-7 cell; ``near`` checks grid_disk(1) then haversine."""

    def __init__(self, points: Iterable[tuple[float, float]]) -> None:
        self._cells: dict[str, list[tuple[float, float]]] = {}
        for lon, lat in points:
            self._cells.setdefault(h3.latlng_to_cell(lat, lon, H3_RES), []).append((lon, lat))

    @classmethod
    def from_elements(cls, elements: Iterable[dict]) -> HelipadIndex:
        pts = []
        for el in elements:
            p = element_point(el)
            if p:
                pts.append(p)
        return cls(pts)

    def __len__(self) -> int:
        return sum(len(v) for v in self._cells.values())

    def near(self, lon: float, lat: float, max_m: float = 300.0) -> bool:
        cell = h3.latlng_to_cell(lat, lon, H3_RES)
        for c in h3.grid_disk(cell, 1):
            for plon, plat in self._cells.get(c, ()):
                if haversine_m(lon, lat, plon, plat) <= max_m:
                    return True
        return False


# ---------------------------------------------------------------------------- tag helpers

def _tag(tags: dict, *keys: str) -> str | None:
    for k in keys:
        v = _clean(tags.get(k))
        if v:
            return v
    return None


def _country(tags: dict, lon: float, lat: float) -> str | None:
    for key in ("addr:country", "is_in:country_code"):
        v = _clean(tags.get(key))
        if v and re.fullmatch(r"[A-Za-z]{2}", v):
            return v.upper()
    return "CZ" if _in_czechia(lon, lat) else None


def _operator_type(tags: dict) -> str | None:
    v = _tag(tags, "operator:type")
    if not v and _clean(tags.get("government")):
        v = "government"
    if not v:
        return None
    v = v.lower()
    if v.startswith("government"):
        return "government"
    if v == "state_primary_health_care":
        return "public"
    if v in _OPERATOR_TYPES:
        return v
    return v[:40]


def _phone(tags: dict) -> str | None:
    v = _tag(tags, "phone", "contact:phone")
    return _clean(v.split(";")[0]) if v else None


def _beds(raw: Any) -> int | None:
    s = _clean(raw)
    if not s:
        return None
    m = re.fullmatch(r"(\d[\d  ]*);?", s)
    if not m:
        return None
    n = int(re.sub(r"\D", "", m.group(1)))
    return n if 1 <= n <= 20000 else None


def _name_en(tags: dict) -> str | None:
    v = _tag(tags, "name:en")
    if v:
        return v[:_NAME_CAP]
    v = _tag(tags, "int_name")
    return v[:_NAME_CAP] if v and v.isascii() else None


def _address(tags: dict) -> Address:
    return Address(
        street=_tag(tags, "addr:street", "addr:place"),
        housenumber=_tag(tags, "addr:housenumber"),
        postcode=_tag(tags, "addr:postcode"),
        city=_tag(tags, "addr:city", "addr:suburb", "addr:municipality", "addr:town", "addr:village"),
    )


# ---------------------------------------------------------------------------- hospital rules

def map_osm_specialities(raw: str | None) -> list[str]:
    """healthcare:speciality -> vocabulary (sorted, deduped); unknown values are dropped."""
    out: set[str] = set()
    for part in (raw or "").split(";"):
        key = part.strip().lower()
        if not key or key in _DROPPED_TAGS:
            continue
        out.update(_TAG_ALIASES.get(key, ()))
    return sorted(out)


def infer_specialities(text: str) -> list[str]:
    return sorted({sp for sp, rx in _INFER_RX if rx.search(text)})


def _hospital_subtype(tags: dict, text: str) -> str:
    raw = {p.strip().lower() for p in (tags.get("healthcare:speciality") or "").split(";") if p.strip()}
    if raw and raw <= {"psychiatry", "child_psychiatry"}:
        return "psychiatric"
    if raw == {"paediatrics"}:
        return "children"
    if raw == {"rehabilitation"}:
        return "rehabilitation"
    if _PSYCH_RX.search(text):
        return "psychiatric"
    if _CHILD_RX.search(text):
        return "children"
    if _LDN_RX.search(text):
        return "other"
    univ = _UNIV_RX.search(text)
    if not univ and _REHAB_RX.search(text):
        return "rehabilitation"
    if univ:
        return "university"
    if (
        _SPECIALISED_RX.search(text)
        or _SPECIAL_EXTRA_RX.search(text)
        or (_USTAV_WORD_RX.search(text) and _USTAV_RX.search(text))
    ):
        return "specialised"
    if _GENERAL_RX.search(text) or tags.get("emergency") == "yes":
        return "general"
    if _POLIKLINIKA_RX.search(text) and tags.get("healthcare") == "hospital":
        return "general"
    return "other"


def _hospital_fields(tags: dict, name: str, lon: float, lat: float, helipads: HelipadIndex | None) -> dict[str, Any]:
    text = norm_text(tags.get("name"), tags.get("official_name"), tags.get("name:en"))
    tag_spec = map_osm_specialities(tags.get("healthcare:speciality"))
    override = HOSPITAL_OVERRIDES.get(norm_text(name)) if not tag_spec and not tags.get("healthcare:speciality") else None
    if override:
        subtype, o_spec = override
        specs: list[str] | None = sorted(o_spec) if o_spec else None
        source = "inferred_from_name" if specs else None
    else:
        subtype = _hospital_subtype(tags, text)
        if tag_spec:
            specs, source = tag_spec, "osm"
        else:
            inferred = infer_specialities(text)
            specs, source = (inferred, "inferred_from_name") if inferred else (None, None)
    em = {"yes": True, "no": False}.get(str(tags.get("emergency", "")).strip().lower())
    if em is None and "emergency" in (tag_spec or []) and "emergency" not in tags:
        em = True
    own_pad = str(tags.get("helipad", "")).lower() == "yes" or str(tags.get("emergency:helipad", "")).lower() == "yes"
    if own_pad:
        pad: bool | None = True
    elif helipads is None:
        pad = None
    else:
        pad = helipads.near(lon, lat)
    return {
        "subtype": subtype,
        "specialities": specs,
        "speciality_source": source,
        "emergency": em,
        "beds": _beds(tags.get("beds")),
        "helipad": pad,
    }


# ---------------------------------------------------------------------------- police / fire rules

_BORDER_RX = _kw_regex(["cizinec", "hranicni", "border", "grenz"])
_MUNICIPAL_RX = _kw_regex(
    ["mestska policie", "mestske policie", "obecni policie", "municipal police", "stadtpolizei", "gemeindepolizei"], ["mp"]
)
_STATE_RX = _kw_regex([
    "policie ceske republiky", "policie cr", "policie czech", "krajske reditelstvi policie",
    "obvodni oddeleni", "mistni oddeleni", "obvodni sluzebna", "policejni stanice", "dopravni inspektorat",
    "dalnicni oddeleni", "dalnicni policie", "obvodni reditelstvi", "statni policie",
], ["pcr"])
_STATE_GENERIC_RX = _kw_regex(
    ["police nationale", "gendarmerie", "polizei", "poliisi", "policja", "policia", "polizia", "carabinieri"],
    ["politi", "polis"],
)
_POLICE_EXCLUDED = {"barracks", "training", "car_pound", "checkpoint"}


def _police_subtype(tags: dict, text: str, op_text: str) -> str:
    p = str(tags.get("police", "")).lower()
    if p in ("border_control", "border") or _BORDER_RX.search(text):
        return "border"
    if _MUNICIPAL_RX.search(text):
        return "municipal"
    otype = str(tags.get("operator:type", "")).lower()
    if (
        _STATE_RX.search(text)
        or ("policie" in text.split() and otype in ("government", "state"))
        or text.startswith("policie")
        or (not otype and _STATE_GENERIC_RX.search(op_text))
    ):
        return "state"
    return "other"


_FIRE_COMPANY_RX = _kw_regex(
    ["hzs podniku", "hasicsky zachranny sbor podniku", "podnikovy hasicsky", "company fire", "werkfeuerwehr", "industrial"]
)
_FIRE_WORD_RX = _kw_regex(["hasic", "fire", "feuerwehr", "zachranny", "pozarni", "paloasema"])
_FIRE_VOLUNTEER_RX = _kw_regex(
    ["sbor dobrovolnych hasicu", "hasicska zbrojnice", "dobrovoln", "volunteer", "freiwillige feuerwehr", "ochotnicza", "ochotnicka"],
    ["sdh"],
)
_FIRE_PRO_RX = _kw_regex(["hasicsky zachranny sbor", "berufsfeuerwehr", "fire and rescue"], ["hzs"])
_FIRE_PALO_RX = _kw_regex(["paloasema"])


def _fire_subtype(tags: dict, text: str, op_text: str) -> str:
    otype = str(tags.get("operator:type", "")).lower()
    if _FIRE_COMPANY_RX.search(text) or (otype in ("private", "company") and _FIRE_WORD_RX.search(text)):
        return "company"
    gov = otype in ("government", "public")
    if _FIRE_PRO_RX.search(op_text) or (gov and _FIRE_PALO_RX.search(op_text)):
        return "professional"
    if _FIRE_VOLUNTEER_RX.search(text):
        return "volunteer"
    if (
        _FIRE_PRO_RX.search(text)
        or (gov and _FIRE_PALO_RX.search(text))
        or str(tags.get("fire_station:type", "")).lower() in ("professional", "career")
    ):
        return "professional"
    return "other"


_CZ_OPERATOR_TYPE = {"state": "government", "municipal": "government", "border": "government",
                     "professional": "government", "volunteer": "community"}

# ---------------------------------------------------------------------------- description

_HOSPITAL_LABEL = {
    "general": "General hospital", "university": "University hospital", "psychiatric": "Psychiatric hospital",
    "children": "Children's hospital", "rehabilitation": "Rehabilitation hospital",
    "specialised": "Specialised hospital", "other": "Hospital",
}
_POLICE_LABEL = {"state": "State police station", "municipal": "Municipal police station",
                 "border": "Border police station", "other": "Police station"}
_FIRE_LABEL = {"professional": "Professional fire station", "volunteer": "Volunteer fire station",
               "company": "Company fire station", "other": "Fire station"}


def _spec_label(s: str) -> str:
    return "ENT" if s == "ent" else s.replace("_", " ")


def _lower_first(s: str) -> str:
    return s[:1].lower() + s[1:]


def describe(f: Facility) -> str:
    place = f.address.city or f"{f.point[1]:.3f}, {f.point[0]:.3f}"
    shown = f.name_en or f.name
    if f.kind == "hospital":
        label = _HOSPITAL_LABEL.get(f.subtype, "Hospital")
    elif f.kind == "police":
        label = _POLICE_LABEL.get(f.subtype, "Police station")
    else:
        label = _FIRE_LABEL.get(f.subtype, "Fire station")
    first = f"{label} in {place} ({shown})."
    if f.kind == "hospital":
        parts: list[str] = []
        if f.emergency is True:
            parts.append("Emergency department")
        elif f.emergency is False:
            parts.append("No emergency department")
        if f.helipad is True:
            parts.append("helipad on site")
        if f.beds:
            parts.append(f"{f.beds} beds")
        if f.specialities:
            labels = [_spec_label(s) for s in f.specialities[:4]]
            extra = len(f.specialities) - 4
            body = ", ".join(labels) + (f", +{extra} more" if extra > 0 else "")
            if f.speciality_source == "inferred_from_name":
                parts.append(f"Specialities (inferred from name): {body}")
            else:
                parts.append(f"Specialities: {body}")
        second = ""
        if parts:
            parts = [parts[0][:1].upper() + parts[0][1:]] + [
                p if p.startswith("Specialities") else _lower_first(p) for p in parts[1:]
            ]
            second = "; ".join(parts) + "."
    else:
        bits = []
        if f.operator:
            bits.append(f"Operated by {f.operator}.")
        if f.opening_hours and len(f.opening_hours) < 60:
            bits.append(f"Open: {f.opening_hours}.")
        second = " ".join(bits)
    text = f"{first} {second}".strip()
    return text if len(text) <= 255 else text[:254].rstrip() + "…"


# ---------------------------------------------------------------------------- normalise

def normalise_element(
    el: dict,
    kind: Kind,
    *,
    retrieved_at: datetime,
    helipads: HelipadIndex | None = None,
) -> Facility | None:
    tags = el.get("tags")
    if not isinstance(tags, dict) or not tags:
        return None
    etype, eid = el.get("type"), el.get("id")
    if etype not in ("node", "way", "relation") or eid is None:
        return None
    pt = element_point(el)
    if pt is None:
        return None
    lon, lat = pt
    if str(tags.get("abandoned", "")).lower() == "yes" or str(tags.get("disused", "")).lower() == "yes":
        return None
    if kind == "police":
        if str(tags.get("access", "")).lower() == "private":
            return None
        if str(tags.get("police", "")).lower() in _POLICE_EXCLUDED:
            return None

    name = (
        _tag(tags, "name", "official_name", "name:en", "operator")
        or f"{_DEFAULT_NAME[kind]} (unnamed)"
    )[:_NAME_CAP]
    country = _country(tags, lon, lat)
    name_text = norm_text(tags.get("name"), tags.get("official_name"), tags.get("name:en"))
    op_text = norm_text(tags.get("operator"))
    operator_type = _operator_type(tags)

    extra: dict[str, Any] = {k: None for k in ("specialities", "speciality_source", "emergency", "beds", "helipad")}
    if kind == "hospital":
        extra.update(_hospital_fields(tags, name, lon, lat, helipads))
        subtype = extra.pop("subtype")
    elif kind == "police":
        subtype = _police_subtype(tags, norm_text(name_text, op_text), op_text)
    else:
        subtype = _fire_subtype(tags, norm_text(name_text, op_text), op_text)
    if kind != "hospital" and not operator_type and country == "CZ":
        operator_type = _CZ_OPERATOR_TYPE.get(subtype)

    wikidata = _clean(tags.get("wikidata"))
    fac = Facility(
        id=f"osm-{etype}-{eid}",
        kind=kind,
        name=name,
        name_en=_name_en(tags),
        point=(round(lon, 6), round(lat, 6)),
        h3=h3.latlng_to_cell(lat, lon, H3_RES),
        country=country,
        address=_address(tags),
        operator=_tag(tags, "operator"),
        operator_type=operator_type,
        phone=_phone(tags),
        website=_tag(tags, "website", "contact:website", "url"),
        email=_tag(tags, "email", "contact:email"),
        opening_hours=_clean(tags.get("opening_hours"), 200),
        wikidata=wikidata if wikidata and re.fullmatch(r"Q\d+", wikidata) else None,
        subtype=subtype,
        description="-",
        source=FacilitySource(osm_id=f"{etype}/{eid}", retrieved_at=retrieved_at),
        **extra,
    )
    return fac.model_copy(update={"description": describe(fac)})


# ---------------------------------------------------------------------------- dedupe

_TYPE_RANK = {"relation": 0, "way": 1, "node": 2}
_NONNULL_FIELDS = (
    "name_en", "country", "operator", "operator_type", "phone", "website", "email", "opening_hours",
    "wikidata", "specialities", "emergency", "beds",
)


def _osm_type(f: Facility) -> str:
    return f.source.osm_id.split("/", 1)[0]


def _nonnull(f: Facility) -> int:
    n = sum(getattr(f, k) is not None for k in _NONNULL_FIELDS)
    n += sum(v is not None for v in f.address.model_dump().values())
    return n


def _best_key(f: Facility) -> tuple:
    return (-_nonnull(f), _TYPE_RANK.get(_osm_type(f), 3), f.id)


def _is_unnamed(f: Facility) -> bool:
    return f.name.endswith("(unnamed)")


def dedupe_groups(facilities: Sequence[Facility]) -> list[tuple[Facility, list[Facility]]]:
    """Dedupe, returning (survivor, [all members merged into it incl. the survivor])."""
    by_id: dict[str, list[Facility]] = {}
    for f in facilities:
        by_id.setdefault(f.id, []).append(f)
    unique: list[tuple[Facility, list[Facility]]] = []
    for members in by_id.values():
        newest = max(members, key=lambda m: m.source.retrieved_at)
        unique.append((newest, members))

    # union-find over same-kind, same-name facilities within 150 m
    n = len(unique)
    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    buckets: dict[tuple[str, str], list[int]] = {}
    keys: list[str] = []
    for i, (f, _) in enumerate(unique):
        keys.append(norm_text(f.name))
        buckets.setdefault((f.kind, f.h3), []).append(i)
    for i, (f, _) in enumerate(unique):
        if _is_unnamed(f):
            continue
        for cell in h3.grid_disk(f.h3, 1):
            for j in buckets.get((f.kind, cell), ()):
                if j <= i or _is_unnamed(unique[j][0]) or keys[j] != keys[i]:
                    continue
                g = unique[j][0]
                if haversine_m(f.point[0], f.point[1], g.point[0], g.point[1]) <= 150.0:
                    parent[find(j)] = find(i)
    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    out: list[tuple[Facility, list[Facility]]] = []
    for idxs in groups.values():
        best = min((unique[i][0] for i in idxs), key=_best_key)
        members = [m for i in idxs for m in unique[i][1]]
        out.append((best, members))
    out.sort(key=lambda t: t[0].id)
    return out


def dedupe(facilities: list[Facility]) -> list[Facility]:
    return [f for f, _ in dedupe_groups(facilities)]
