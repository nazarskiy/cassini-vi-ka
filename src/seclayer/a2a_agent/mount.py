"""Mount the A2A interface on the layer app: public Agent Card plus API-key-protected /a2a."""

from __future__ import annotations

from collections.abc import Sequence

import httpx
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryPushNotificationConfigStore, InMemoryTaskStore
from fastapi import FastAPI
from starlette.applications import Starlette
from starlette.routing import Route

from seclayer.a2a_agent.card import build_agent_card
from seclayer.a2a_agent.executor import SeclayerExecutor
from seclayer.api.asgi_auth import AuthenticatedASGI


def mount_a2a(app: FastAPI, *, push_http_client: httpx.AsyncClient | None = None,
              push_delays_s: Sequence[float] | None = None) -> None:
    """Extension. push_http_client and push_delays_s are accepted for T16b and ignored here."""
    card = build_agent_card(app.state.settings, watch_enabled=False)
    handler = DefaultRequestHandler(agent_executor=SeclayerExecutor(app), task_store=InMemoryTaskStore(),
                                    agent_card=card, push_config_store=InMemoryPushNotificationConfigStore(),
                                    push_sender=None)
    app.state.a2a_handler = handler
    inner = Starlette(routes=create_jsonrpc_routes(handler, "/a2a", shutdown_grace_period=2.0))
    app.router.routes.extend(create_agent_card_routes(card))
    app.router.routes.append(Route("/a2a", endpoint=AuthenticatedASGI(app, inner), methods=None))
