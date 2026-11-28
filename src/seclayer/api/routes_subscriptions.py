"""Webhook subscription routes (reuses the `protected` router, so the API key is required)."""

import logging

from fastapi import Request, Response

from seclayer.api.params import err
from seclayer.api.routes import json_response, protected
from seclayer.api.schemas import SubscriptionCreate, SubscriptionCreated, SubscriptionOut
from seclayer.webhooks.subscriptions import (
    SUBSCRIPTION_ID_RE,
    SubscriptionLimitError,
    SubscriptionStoreError,
)

logger = logging.getLogger(__name__)


def _storage_error() -> Exception:
    return err(500, "storage_error", "could not persist subscription")


@protected.post(
    "/subscriptions",
    status_code=201,
    response_model=SubscriptionCreated,
    responses={409: {"description": "subscription_limit_reached"}, 500: {"description": "storage_error"}},
)
def create_subscription(body: SubscriptionCreate, request: Request):
    try:
        sub = request.app.state.subscriptions.create(body.url, body.filter, body.secret)
    except SubscriptionLimitError:
        raise err(409, "subscription_limit_reached", "subscription limit reached") from None
    except (OSError, SubscriptionStoreError):
        logger.exception("could not persist subscription")
        raise _storage_error() from None
    return json_response(SubscriptionCreated(id=sub.id, created_at=sub.created_at), status_code=201)


@protected.get("/subscriptions", response_model=list[SubscriptionOut])
def list_subscriptions(request: Request):
    return json_response(
        [
            SubscriptionOut(id=s.id, url=s.url, filter=s.filter, created_at=s.created_at)
            for s in request.app.state.subscriptions.list()
        ]
    )


@protected.delete(
    "/subscriptions/{subscription_id}",
    status_code=204,
    responses={404: {"description": "subscription_not_found"}, 500: {"description": "storage_error"}},
)
def delete_subscription(subscription_id: str, request: Request):
    try:
        found = bool(SUBSCRIPTION_ID_RE.fullmatch(subscription_id)) and request.app.state.subscriptions.delete(
            subscription_id
        )
    except (OSError, SubscriptionStoreError):
        logger.exception("could not persist subscription deletion")
        raise _storage_error() from None
    if not found:
        raise err(404, "subscription_not_found", "subscription not found")
    return Response(status_code=204)
