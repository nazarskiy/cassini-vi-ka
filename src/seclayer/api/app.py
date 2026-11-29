"""FastAPI app factory for the security event layer."""

import asyncio
import logging
from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager

from fastapi import FastAPI

import seclayer
from seclayer.api.baseline_source import BaselineSource
from seclayer.api.routes import protected, public
from seclayer.config import Settings, get_settings
from seclayer.evidence.store import EvidenceStore
from seclayer.facilities.store import FacilityStore
from seclayer.hazards import HazardStore
from seclayer.sites import SiteRegistry
from seclayer.store import EventStore
from seclayer.weather.store import WeatherStore
from seclayer.webhooks import SubscriptionStore, WebhookDispatcher

# Imported BEFORE include_router below: it adds its routes to `protected`,
# and routes are copied when the router is included.
import seclayer.api.routes_facilities  # noqa: F401
import seclayer.api.routes_hazards  # noqa: F401
import seclayer.api.routes_live  # noqa: F401
import seclayer.api.routes_sites  # noqa: F401
import seclayer.api.routes_status  # noqa: F401
import seclayer.api.routes_subscriptions  # noqa: F401
import seclayer.api.routes_weather  # noqa: F401

logger = logging.getLogger(__name__)

Extension = Callable[[FastAPI], None]
LifespanHook = Callable[[FastAPI], AbstractAsyncContextManager[None]]


@asynccontextmanager
async def _lifespan(app: FastAPI):
    async with AsyncExitStack() as stack:  # hooks enter in order, leave in reverse
        for hook in app.state.lifespan_hooks:
            await stack.enter_async_context(hook(app))
        yield
    await asyncio.to_thread(app.state.dispatcher.close, 5.0)


def create_app(
    settings: Settings | None = None,
    *,
    baselines: BaselineSource | None = None,
    extensions: Sequence[Extension] = (),
    site_registry: SiteRegistry | None = None,
    facility_store: FacilityStore | None = None,
    hazard_store: HazardStore | None = None,
    weather_store: WeatherStore | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    app = FastAPI(
        title="Security Event Layer",
        version=seclayer.__version__,
        docs_url="/docs",
        openapi_url="/openapi.json",
        redoc_url=None,
        lifespan=_lifespan,
    )
    app.state.settings = settings
    app.state.event_store = EventStore.from_settings(settings)
    app.state.site_registry = site_registry if site_registry is not None else SiteRegistry.from_settings(settings)
    app.state.facility_store = facility_store if facility_store is not None else FacilityStore.from_settings(settings)
    app.state.hazard_store = hazard_store if hazard_store is not None else HazardStore.from_settings(settings)
    app.state.weather_store = weather_store if weather_store is not None else WeatherStore.from_settings(settings)
    app.state.evidence_store = EvidenceStore.from_settings(settings)
    app.state.baselines = baselines
    app.state.lifespan_hooks = []
    app.state.subscriptions = SubscriptionStore.from_settings(settings)
    app.state.dispatcher = WebhookDispatcher(app.state.subscriptions, settings.data_dir / "deliveries")

    app.include_router(public)
    app.include_router(protected)

    for ext in extensions:  # extension hook: T12 mounts /mcp here
        ext(app)

    key = settings.api_key
    if key is None or key.get_secret_value().strip() == "":
        logger.warning(
            "SECLAYER_API_KEY is not set: every /v1 request except /v1/health will be rejected with 503"
        )
    return app
