"""``platforms.slack.extra.event_delivery``: events posted to the API server reach the same handlers as
events from a Socket Mode connection. The real adapter and the real Bolt app talk to a local Slack."""

import asyncio
import functools
import json
from contextlib import asynccontextmanager
from unittest.mock import patch

import pytest

pytest.importorskip("slack_bolt")

from aiohttp import web
from aiohttp.test_utils import TestServer
from slack_sdk.web.async_client import AsyncWebClient

import plugins.platforms.slack.adapter as slack_adapter
from gateway.config import PlatformConfig
from gateway.platforms.api_server import APIServerAdapter
from hermes_constants import get_hermes_home
from plugins.platforms.slack.adapter import SlackAdapter
from tests.fakes.platforms.slack_standin import BOT_USER_ID, SlackHttpEventsStandin, SlackStandin
from tests.waiting import async_wait_until

EVENTS_PATH = "/api/platforms/slack/events"
USER = "U0000111"
CHANNEL = "C0000123"


class _Turns:
    """The gateway's side of the adapter: records every turn; one that names ``hold`` never ends by itself."""

    def __init__(self):
        self.texts: list[str] = []
        self.release = asyncio.Event()

    async def __call__(self, event):
        self.texts.append(event.text)
        if "hold" in event.text:
            await self.release.wait()


class _Gateway:
    def __init__(self, slack, adapter, turns, approvals, server):
        self.slack, self.adapter, self.turns, self.approvals, self.server = slack, adapter, turns, approvals, server

    async def post(self, payload, **headers):
        from aiohttp import ClientSession
        async with ClientSession() as session, session.post(
                self.server.make_url(EVENTS_PATH), json=payload, headers=headers) as response:
            return response.status, await response.json()

    async def slack_sends(self, deliver, *args, **kwargs):
        """``deliver`` blocks until the gateway has the payload, so it runs off this loop."""
        return await asyncio.to_thread(functools.partial(deliver, *args, **kwargs))


@asynccontextmanager
async def _gateway(delivery: str, monkeypatch):
    """A connected Slack adapter behind the API server's event route."""
    slack = SlackHttpEventsStandin() if delivery == "http" else SlackStandin()
    with slack:
        monkeypatch.setattr(slack_adapter, "AsyncWebClient",
                            functools.partial(AsyncWebClient, base_url=slack.api_base))
        if delivery == "http":
            monkeypatch.setenv("SLACK_HTTP_EVENTS_KEY", slack.events_key)
        else:
            monkeypatch.setenv("SLACK_APP_TOKEN", slack.app_token)
        adapter = SlackAdapter(PlatformConfig(enabled=True, token=slack.bot_token,
                                              extra={"event_delivery": delivery}))
        turns, approvals = _Turns(), []
        adapter.set_message_handler(turns)

        async def record_approval(ack, body, action):
            await ack()
            approvals.append((body["user"]["id"], action["action_id"]))

        monkeypatch.setattr(adapter, "_handle_approval_action", record_approval)
        api = APIServerAdapter(PlatformConfig(enabled=True))
        app = web.Application()
        app["platform_event_adapters"] = {"slack": adapter}
        app.router.add_post("/api/platforms/{platform}/events", api._handle_platform_event_callback)
        async with TestServer(app) as server:
            assert await adapter.connect() is True
            if delivery == "http":
                slack.events_url = str(server.make_url(EVENTS_PATH))
            else:
                await async_wait_until(slack.socket_count, what="Socket Mode connected")
            try:
                yield _Gateway(slack, adapter, turns, approvals, server)
            finally:
                turns.release.set()
                await adapter.disconnect()


@pytest.mark.asyncio
@pytest.mark.parametrize("delivery", ["socket_mode", "http"])
async def test_every_payload_kind_reaches_its_handler(delivery, monkeypatch):
    async with _gateway(delivery, monkeypatch) as gateway:
        slack, turns = gateway.slack, gateway.turns

        await gateway.slack_sends(slack.dm, USER, "a direct message")
        await async_wait_until(lambda: len(turns.texts) == 1, what="the direct message")
        # Slack sends a mention twice: as app_mention and as message.
        await gateway.slack_sends(slack.channel_post, CHANNEL, USER, "a mention", mention=True)
        await async_wait_until(lambda: len(turns.texts) == 2, what="the mention")
        await gateway.slack_sends(slack.block_action, USER, CHANNEL, "1.2", {"action_id": "hermes_approve_once"})
        await async_wait_until(lambda: gateway.approvals, what="the button")
        await gateway.slack_sends(slack.deliver, {
            "type": "agent_session_stopped", "user": USER, "channel": slack.dm_channel(USER), "thread_ts": "1.2"})
        await async_wait_until(lambda: len(turns.texts) == 3, what="the Stop event")

    assert turns.texts == ["a direct message", "a mention", "/stop"]
    assert gateway.approvals == [(USER, "hermes_approve_once")]


@pytest.mark.asyncio
async def test_http_answers_while_the_turn_runs(monkeypatch):
    async with _gateway("http", monkeypatch) as gateway:
        await gateway.slack_sends(gateway.slack.dm, USER, "hold this turn")
        await async_wait_until(lambda: gateway.turns.texts, what="the turn")

        assert not gateway.turns.release.is_set()
        assert gateway.slack.deliveries == [(200, {})]


@pytest.mark.asyncio
async def test_a_message_slack_sends_twice_gives_one_turn(monkeypatch):
    async with _gateway("http", monkeypatch) as gateway:
        envelope = await gateway.slack_sends(gateway.slack.dm, USER, "once")
        await async_wait_until(lambda: gateway.turns.texts, what="the turn")
        await gateway.slack_sends(gateway.slack.redeliver, envelope)
        await gateway.slack_sends(gateway.slack.dm, USER, "after")
        await async_wait_until(lambda: "after" in gateway.turns.texts, what="the next turn")

    assert gateway.turns.texts == ["once", "after"]


@pytest.mark.asyncio
async def test_http_returns_the_acknowledgement_body(monkeypatch):
    errors = {"response_action": "errors", "errors": {"code": "Too short"}}

    async def reject(ack):
        await ack(errors)

    async with _gateway("http", monkeypatch) as gateway:
        gateway.adapter._app.view("a_modal")(reject)
        await gateway.slack_sends(gateway.slack.push, "interactive", {
            "type": "view_submission", "team": {"id": "T0STANDIN"}, "user": {"id": USER},
            "view": {"id": "V1", "type": "modal", "callback_id": "a_modal", "state": {"values": {}}}})

    assert gateway.slack.deliveries == [(200, errors)]


@pytest.mark.asyncio
async def test_a_payload_bolt_does_not_acknowledge_is_an_error_for_the_sender(monkeypatch):
    async with _gateway("http", monkeypatch) as gateway:
        await gateway.slack_sends(gateway.slack.block_action, USER, CHANNEL, "1.2", {"action_id": "unknown"})

    assert [status for status, _body in gateway.slack.deliveries] == [500]


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}, {"Authorization": "events-key-standin"}])
async def test_http_refuses_a_wrong_or_missing_key(headers, monkeypatch):
    async with _gateway("http", monkeypatch) as gateway:
        status, body = await gateway.post({"type": "event_callback"}, **headers)

    assert (status, body["error"]["code"]) == (401, "invalid_slack_events_key")


@pytest.mark.asyncio
async def test_socket_mode_refuses_events_over_http(monkeypatch):
    monkeypatch.setenv("SLACK_HTTP_EVENTS_KEY", "a-key")
    async with _gateway("socket_mode", monkeypatch) as gateway:
        status, body = await gateway.post({"type": "event_callback"}, Authorization="Bearer a-key")

    assert (status, body["error"]["code"]) == (401, "slack_http_events_not_configured")


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["stop_inbound", "disconnect"])
async def test_http_answers_503_when_slack_is_not_connected(stop, monkeypatch):
    async with _gateway("http", monkeypatch) as gateway:
        await getattr(gateway.adapter, stop)()
        await gateway.slack_sends(gateway.slack.dm, USER, "too late")

    status, body = gateway.slack.deliveries[0]
    assert (status, body["error"]["code"]) == (503, "platform_unavailable")
    assert gateway.turns.texts == []


@pytest.mark.asyncio
async def test_a_drain_that_starts_while_the_event_arrives_refuses_it(monkeypatch):
    async with _gateway("http", monkeypatch) as gateway:
        body_requested = asyncio.Event()

        async def body():
            body_requested.set()
            while gateway.adapter.is_connected:
                await asyncio.sleep(0)
            yield b'{"type": "event_callback"}'

        async def drain():
            await body_requested.wait()
            await gateway.adapter.stop_inbound()

        from aiohttp import ClientSession
        draining = asyncio.create_task(drain())
        async with ClientSession() as session, session.post(
                gateway.server.make_url(EVENTS_PATH), data=body(),
                headers={"Authorization": f"Bearer {gateway.slack.events_key}"}) as response:
            status = response.status
        await draining

    assert status == 503


@pytest.mark.asyncio
async def test_http_connects_without_an_app_token_or_a_socket(monkeypatch):
    with patch("gateway.status.acquire_scoped_lock", return_value=(True, None)) as acquire_lock:
        async with _gateway("http", monkeypatch) as gateway:
            assert gateway.adapter._socket_watchdog_task is None
            assert gateway.slack.calls_of("apps.connections.open") == []

    assert acquire_lock.call_args.args == ("slack-bot-token", gateway.slack.bot_token)


@pytest.mark.asyncio
@pytest.mark.parametrize("extra, error_code", [
    ({"event_delivery": "webhook"}, "invalid_event_delivery"),
    ({"event_delivery": None}, "invalid_event_delivery"),
    ({"event_delivery": "http"}, "missing_slack_http_events_key"),
    ({}, "missing_slack_app_token"),
])
async def test_an_incomplete_setup_is_a_permanent_error(extra, error_code):
    adapter = SlackAdapter(PlatformConfig(enabled=True, token="xoxb-fake", extra=extra))

    assert await adapter.connect() is False
    assert (adapter.fatal_error_code, adapter.fatal_error_retryable) == (error_code, False)


@pytest.mark.parametrize("extra, secret", [
    ({}, "SLACK_APP_TOKEN"), ({"event_delivery": "http"}, "SLACK_HTTP_EVENTS_KEY"),
    ({"event_delivery": "webhook"}, "SLACK_APP_TOKEN")])
@pytest.mark.parametrize("under_gateway", [False, True])
def test_the_dashboard_asks_for_the_secret_of_the_configured_delivery(extra, secret, under_gateway):
    from hermes_cli.web_routers.messaging import _platform_enablement, _require_platform
    config = {"platforms": {"slack": {"enabled": True, "extra": extra}}}
    if under_gateway:
        config = {"gateway": config}
    (get_hermes_home() / "config.yaml").write_text(json.dumps(config))  # JSON is YAML

    card = _require_platform("slack")
    saved_env = {"SLACK_BOT_TOKEN": "xoxb-fake", secret: "set"}

    assert card["required_env"] == ("SLACK_BOT_TOKEN", secret)
    assert _platform_enablement("slack", card, saved_env, scoped=True)[:2] == (True, True)


def test_child_processes_never_get_the_events_key():
    from terminal_backends.local_env_policy import _is_always_strip

    assert _is_always_strip("SLACK_HTTP_EVENTS_KEY")
