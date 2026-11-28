"""FastAPI app factory for the security event layer."""

import logging
from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager

from fastapi import FastAPI

import seclayer
from seclayer.api.baseline_source import BaselineSource
from seclayer.api.routes import protected, public
from seclayer.config import Settings, get_settings
from seclayer.evidence.store import EvidenceStore
from seclayer.store import EventStore

# T11b: import seclayer.api.routes_subscriptions here, BEFORE include_router below
# (it adds its routes to `protected`, and routes are copied when the router is included).

logger = logging.getLogger(__name__)

Extension = Callable[[FastAPI], None]
LifespanHook = Callable[[FastAPI], AbstractAsyncContextManager[None]]


@asynccontextmanager
async def _lifespan(app: FastAPI):
    async with AsyncExitStack() as stack:  # hooks enter in order, leave in reverse
        for hook in app.state.lifespan_hooks:
            await stack.enter_async_context(hook(app))
        yield
    # T11b: await asyncio.to_thread(app.state.dispatcher.close, 5.0)


def create_app(
    settings: Settings | None = None,
    *,
    baselines: BaselineSource | None = None,
    extensions: Sequence[Extension] = (),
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
    app.state.evidence_store = EvidenceStore.from_settings(settings)
    app.state.baselines = baselines
    app.state.lifespan_hooks = []
    # T11b: app.state.subscriptions = SubscriptionStore.from_settings(settings)
    # T11b: app.state.dispatcher = WebhookDispatcher(app.state.subscriptions, settings.data_dir / "deliveries")

    app.include_router(public)
    app.include_router(protected)
    # T11b: nothing more to include if routes_subscriptions reuses `protected`

    for ext in extensions:  # extension hook: T12 mounts /mcp here
        ext(app)

    key = settings.api_key
    if key is None or key.get_secret_value().strip() == "":
        logger.warning(
            "SECLAYER_API_KEY is not set: every /v1 request except /v1/health will be rejected with 503"
        )
    return app
