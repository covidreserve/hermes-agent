"""How Slack events reach the gateway (``platforms.slack.extra.event_delivery``): over the adapter's own
Socket Mode connection, or posted to the API server's ``POST /api/platforms/slack/events`` by a receiver
that already checked Slack's signature. Bolt dispatches the same payload either way."""

import json
from enum import Enum
from typing import Any, Optional

from gateway.parked_route_refusal import UnacknowledgedDeliveryRefused
from gateway.platforms._shared import bearer_token, secrets_match


class EventDelivery(Enum):
    SOCKET_MODE = "socket_mode"
    HTTP = "http"

    @property
    def credential_env(self) -> str:
        """The secret this delivery needs besides the bot token."""
        return "SLACK_APP_TOKEN" if self is EventDelivery.SOCKET_MODE else "SLACK_HTTP_EVENTS_KEY"


def configured_event_delivery(extra: dict[str, Any]) -> EventDelivery:
    """ValueError, worded for the operator, when the setting names no delivery."""
    value = extra.get("event_delivery", EventDelivery.SOCKET_MODE.value)
    try:
        return EventDelivery(value)
    except ValueError:
        raise ValueError(
            f"platforms.slack.extra.event_delivery must be socket_mode or http, not {value!r}") from None


def required_env(extra: dict[str, Any]) -> tuple[str, str]:
    """``PlatformEntry.required_env_fn``. An invalid setting lists the default's names: ``connect()``
    reports the setting itself."""
    try:
        delivery = configured_event_delivery(extra)
    except ValueError:
        delivery = EventDelivery.SOCKET_MODE
    return "SLACK_BOT_TOKEN", delivery.credential_env


class SlackHttpEventsMixin:
    """The two methods the API server's platform event route calls."""

    _app: Any  # the adapter's Bolt app
    _running: bool
    # Set by connect() under ``event_delivery: http`` only. It outlives a disconnect, so that a sender
    # with the right key is told 503 (send it again), not 401.
    _http_events_key: Optional[str] = None

    def verify_http_event_request(self, auth_header: str) -> tuple[bool, str]:
        if not self._http_events_key:
            return False, "slack_http_events_not_configured"
        if not secrets_match(bearer_token(auth_header), self._http_events_key):
            return False, "invalid_slack_events_key"
        return True, ""

    async def dispatch_http_event(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Returns once Bolt has acknowledged the payload, while its listener keeps running: the caller
        has about three seconds to answer Slack. The result is the acknowledgement's body (a modal's
        validation errors, for example), empty for most payloads. An unacknowledged payload raises, so
        the caller gets an error and Slack sends it again."""
        if not self._running:  # draining or disconnected: Bolt would acknowledge an event nobody handles
            raise UnacknowledgedDeliveryRefused("Slack is not connected here right now")
        from slack_bolt.request.async_request import AsyncBoltRequest
        # Bolt's "socket_mode" means an already parsed and authenticated body, not a transport.
        response = await self._app.async_dispatch(AsyncBoltRequest(mode="socket_mode", body=payload))
        if response.status != 200:
            raise RuntimeError(f"Bolt did not acknowledge the Slack payload (status {response.status})")
        if not response.body:
            return {}
        if response.first_headers().get("content-type", "").startswith("application/json"):
            return json.loads(response.body)
        return {"text": response.body}
