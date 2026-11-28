"""Mount the A2A interface on the layer app: public Agent Card plus API-key-protected /a2a."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from contextlib import asynccontextmanager

import httpx
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryPushNotificationConfigStore, InMemoryTaskStore
from fastapi import FastAPI
from starlette.applications import Starlette
from starlette.routing import Route

from seclayer.a2a_agent.card import build_agent_card
from seclayer.a2a_agent.executor import SeclayerExecutor
from seclayer.a2a_agent.push import RetryingPushSender
from seclayer.a2a_agent.watches import WatchRegistry
from seclayer.api.asgi_auth import AuthenticatedASGI
from seclayer.webhooks.dispatcher import RETRY_DELAYS_S


def mount_a2a(app: FastAPI, *, push_http_client: httpx.AsyncClient | None = None,
              push_delays_s: Sequence[float] | None = None) -> None:
    """Extension: card, /a2a, watch registry, retrying push sender, dispatcher listener, lifespan hook."""
    settings = app.state.settings
    registry = WatchRegistry(settings.a2a_max_watches)
    app.state.a2a_watches = registry
    owns_client = push_http_client is None
    client = push_http_client or httpx.AsyncClient(timeout=httpx.Timeout(5.0, connect=3.0))
    push_store = InMemoryPushNotificationConfigStore()
    sender = RetryingPushSender(client, push_store, delays_s=push_delays_s if push_delays_s is not None else RETRY_DELAYS_S)
    card = build_agent_card(settings, watch_enabled=True)
    executor = SeclayerExecutor(app, registry=registry, watch_ttl_s=settings.a2a_watch_ttl_s)
    handler = DefaultRequestHandler(agent_executor=executor, task_store=InMemoryTaskStore(),
                                    agent_card=card, push_config_store=push_store, push_sender=sender)
    app.state.a2a_handler = handler
    app.state.dispatcher.add_listener(registry.publish)

    @asynccontextmanager
    async def lifespan_hook(_app):
        registry.bind_loop(asyncio.get_running_loop())
        try:
            yield
        finally:
            registry.bind_loop(None)
            await sender.aclose()
            if owns_client:
                await client.aclose()

    app.state.lifespan_hooks.append(lifespan_hook)
    inner = Starlette(routes=create_jsonrpc_routes(handler, "/a2a", shutdown_grace_period=2.0))
    app.router.routes.extend(create_agent_card_routes(card))
    app.router.routes.append(Route("/a2a", endpoint=AuthenticatedASGI(app, inner), methods=None))
