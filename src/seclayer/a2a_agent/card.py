"""Agent Card for the security event layer's A2A interface."""

from __future__ import annotations

from a2a.types import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentSkill,
    APIKeySecurityScheme,
    SecurityRequirement,
    SecurityScheme,
    StringList,
)

import seclayer
from seclayer.a2a_agent.parser import EXAMPLES
from seclayer.config import Settings

_MODES_IN = ["text/plain", "application/json"]
_MODES_OUT = ["application/json", "text/plain"]


def public_base_url(settings: Settings) -> str:
    if settings.a2a_public_url:
        return settings.a2a_public_url
    host = "127.0.0.1" if settings.host in {"0.0.0.0", "::", ""} else settings.host
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"http://{host}:{settings.port}"


def _skill(id: str, name: str, description: str, examples: list[str], tags: list[str] | None = None) -> AgentSkill:
    return AgentSkill(id=id, name=name, description=description, tags=tags or ["events", "air"], examples=examples,
                      input_modes=_MODES_IN, output_modes=_MODES_OUT)


def build_agent_card(settings: Settings, *, watch_enabled: bool = False) -> AgentCard:
    skills = [
        _skill("query_events", "Query events",
               "List security events (airport disruptions, watchlist flights), newest first, filtered by type, airfield, "
               "icao24, time, score or area. Send a data part or short text.", list(EXAMPLES[:2])),
        _skill("explain_event", "Explain an event",
               "Explain one event: what fired, the baseline comparison, each evidence item and the limits. Returns the full Event as data.",
               [EXAMPLES[2]]),
    ]
    if watch_enabled:
        skills.append(_skill("watch", "Watch",
                             "Keep a task open and receive every new matching event as an artifact, by streaming or push notification.",
                             ["watch icao24 4b1814", '{"skill":"watch","filter":{"icao24":["00ffee"]}}']))
    skills.append(_skill("find_facilities", "Find nearby responders",
                         "Hospitals, police stations and fire stations near an airfield, port, point or event (OpenStreetMap). "
                         "Without a kind it returns the nearest 3 of each kind.",
                         ["hospitals near LKPR", "police near FIHEL", "responders for evt_01M8GTAMB0KNQHJ4Q3W2Z5X7YC",
                          '{"skill":"find_facilities","airfield":"LKPR","kind":"hospital","limit":5}'],
                         tags=["facilities", "responders", "air", "maritime"]))
    skills.append(_skill("find_hazards", "Find nearby hazards",
                         "Fire and flood hazard zones (EFFIS, GDACS; satellite-derived) near an airfield, port, point or event. "
                         "Not an official warning.",
                         ["hazards near LPFR", "fires near FIHEL", "floods near EKCH",
                          '{"skill":"find_hazards","airfield":"LPFR","kind":"wildfire","limit":5}'],
                         tags=["hazards", "fire", "flood", "air", "maritime"]))
    skills.append(_skill("get_weather", "Weather at a site or event",
                         "Weather (METAR, Open-Meteo, ERA5 reanalysis) at a monitored airfield or port, or at an event's time, "
                         "with a benign, marginal or severe assessment. Not an aviation weather briefing.",
                         ["weather at EKCH", "weather at port FIHEL", "weather for evt_01M8GTAMB0KNQHJ4Q3W2Z5X7YC",
                          '{"skill":"get_weather","airfield":"EKCH","at":"2026-11-29T10:00:00Z"}'],
                         tags=["weather", "air", "maritime"]))
    skills.append(_skill("status", "Live status",
                         "Live snapshot of monitored airfields and ports: feed health, current counts, baseline ratio, "
                         "watchlisted vessels, events in the last 24 h.",
                         ["status", '{"skill":"status"}'], tags=["status", "air", "maritime"]))
    return AgentCard(
        name="Security Event Layer",
        description="Air-domain security events from ADS-B, checked against Copernicus imagery, served with evidence; deterministic, no LLM.",
        version=seclayer.__version__,
        supported_interfaces=[AgentInterface(url=f"{public_base_url(settings)}/a2a", protocol_binding="JSONRPC", protocol_version="1.0")],
        capabilities=AgentCapabilities(streaming=watch_enabled, push_notifications=watch_enabled),
        default_input_modes=_MODES_IN,
        default_output_modes=_MODES_OUT,
        security_schemes={"apiKey": SecurityScheme(api_key_security_scheme=APIKeySecurityScheme(
            description="Send the layer API key in the X-API-Key header", location="header", name="X-API-Key"))},
        security_requirements=[SecurityRequirement(schemes={"apiKey": StringList()})],
        skills=skills,
    )
