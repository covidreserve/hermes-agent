"""A workspace whose bot token Slack rejects as revoked (its admin removed the app) is skipped at
connect, so the other installed workspaces stay up; Slack fails to start only when no token is
accepted."""

import json
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import plugins.platforms.slack.adapter as slack_adapter
from gateway.config import PlatformConfig
from hermes_constants import get_hermes_home
from plugins.platforms.slack.adapter import SlackAdapter


class _SlackApiError(Exception):
    """slack_sdk's SlackApiError shape (``exc.response["error"]``); CI stubs the SDK module."""

    def __init__(self, error: str):
        super().__init__(error)
        self.response = {"ok": False, "error": error}


def _web_client(token, **_kwargs):
    client = AsyncMock()
    client.token = token
    if token.startswith("xoxb-revoked"):
        client.auth_test = AsyncMock(side_effect=_SlackApiError("token_revoked"))
    elif token == "xoxb-ratelimited":
        client.auth_test = AsyncMock(side_effect=_SlackApiError("ratelimited"))
    else:
        client.auth_test = AsyncMock(return_value={
            "team_id": "T_LIVE", "user_id": "U_LIVE", "user": "bot", "team": "Live"})
    return client


async def _connect(bot_token: str, saved_tokens: dict):
    """Connect with ``bot_token`` as SLACK_BOT_TOKEN and ``saved_tokens`` as slack_tokens.json."""
    (get_hermes_home() / "slack_tokens.json").write_text(json.dumps(saved_tokens))
    adapter = SlackAdapter(PlatformConfig(enabled=True, token=bot_token))
    app = MagicMock()
    app.event = app.command = app.action = lambda _name: (lambda fn: fn)
    handler = MagicMock(start_async=AsyncMock(), close_async=AsyncMock())
    with (
        patch.object(slack_adapter, "SLACK_AVAILABLE", True),
        patch.object(slack_adapter, "AsyncApp", return_value=app) as app_cls,
        patch.object(slack_adapter, "AsyncWebClient", side_effect=_web_client),
        patch.object(slack_adapter, "AsyncSocketModeHandler", return_value=handler) as handler_cls,
        patch.dict(os.environ, {"SLACK_APP_TOKEN": "xapp-fake"}),
        patch("gateway.status.acquire_scoped_lock", return_value=(True, None)),
        patch("gateway.status_scoped_locks.release_scoped_lock"),
    ):
        connected = await adapter.connect()
        workspaces = set(adapter._team_clients)
        if connected:
            await adapter.disconnect()
    return connected, workspaces, app_cls, handler_cls


@pytest.mark.asyncio
async def test_revoked_primary_token_keeps_live_workspace_connected():
    connected, workspaces, app_cls, _ = await _connect(
        "xoxb-revoked", {"T_LIVE": {"token": "xoxb-live", "team_name": "Live"}})

    assert connected is True
    assert workspaces == {"T_LIVE"}
    assert app_cls.call_args.kwargs["token"] == "xoxb-live"


@pytest.mark.asyncio
async def test_every_token_revoked_fails_connect():
    connected, workspaces, _, handler_cls = await _connect(
        "xoxb-revoked-a", {"T_GONE": {"token": "xoxb-revoked-b", "team_name": "Gone"}})

    assert connected is False
    assert workspaces == set()
    handler_cls.assert_not_called()


@pytest.mark.asyncio
async def test_transient_auth_error_still_fails_connect():
    """Only a dead token is skipped: a retryable error must not silently drop a workspace."""
    connected, _, _, handler_cls = await _connect(
        "xoxb-ratelimited", {"T_LIVE": {"token": "xoxb-live", "team_name": "Live"}})

    assert connected is False
    handler_cls.assert_not_called()
