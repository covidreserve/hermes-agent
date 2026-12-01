"""Slack adapter routing onto the slack-sdk Agent Sessions API (agents.sessions.*)."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from gateway.config import PlatformConfig
from tests.gateway.test_slack import SlackAdapter, _slack_mod, _StreamExpiredError


@pytest.fixture(autouse=True)
def _pin_legacy_assistant_threads_api():
    """Pin the SDK capability probe to the legacy assistant.threads API and
    restore it afterwards, so tests that flip the cached flag on don't leak."""
    prev = _slack_mod._AGENT_SESSIONS_SUPPORTED
    _slack_mod._AGENT_SESSIONS_SUPPORTED = False
    yield
    _slack_mod._AGENT_SESSIONS_SUPPORTED = prev


class TestAgentSessionsApiRouting:
    """slack-sdk 3.44.0 Agent Sessions API (assistant_view deprecation Feb 2027).

    When the installed slack-sdk ships agents.sessions.* typed methods, status
    and title calls route through them; older SDKs keep using the legacy
    assistant.threads.* methods (compat bridge on Slack's side).
    """

    def _adapter(self):
        config = PlatformConfig(enabled=True, token="xoxb-fake-token")
        a = SlackAdapter(config)
        a._app = MagicMock()
        a._app.client = AsyncMock()
        return a

    @staticmethod
    def _slack_error(code):
        return _StreamExpiredError(code, {"ok": False, "error": code})

    @pytest.mark.asyncio
    async def test_status_maps_to_processing_then_active(self):
        _slack_mod._AGENT_SESSIONS_SUPPORTED = True
        a = self._adapter()
        set_status = a._app.client.agents_sessions_setStatus = AsyncMock()
        a.set_status_text("C123", "is reading docs/api.md…")
        await a.send_typing("C123", metadata={"thread_id": "parent_ts"})
        set_status.assert_called_once_with(
            channel_id="C123", thread_ts="parent_ts", status="processing")
        set_status.reset_mock()
        await a.stop_typing("C123", metadata={"thread_id": "parent_ts"})
        set_status.assert_called_once_with(
            channel_id="C123", thread_ts="parent_ts", status="active")
        a._app.client.assistant_threads_setStatus.assert_not_called()

    @pytest.mark.asyncio
    async def test_processing_resent_only_after_window_or_clear(self, monkeypatch):
        import time as _time
        _slack_mod._AGENT_SESSIONS_SUPPORTED = True
        a = self._adapter()
        set_status = a._app.client.agents_sessions_setStatus = AsyncMock()
        clock = [1000.0]
        monkeypatch.setattr(_time, "monotonic", lambda: clock[0])
        md = {"thread_id": "parent_ts"}
        await a.send_typing("C123", metadata=md)
        clock[0] += 2
        await a.send_typing("C123", metadata=md)  # typing refresh inside the window
        assert set_status.call_count == 1
        clock[0] += a._AGENT_SESSION_PROCESSING_RESEND_S
        await a.send_typing("C123", metadata=md)
        assert set_status.call_count == 2
        await a.stop_typing("C123", metadata=md)
        await a.send_typing("C123", metadata=md)  # a new turn right after the clear
        assert [c.kwargs["status"] for c in set_status.call_args_list] == [
            "processing", "processing", "active", "processing"]

    @pytest.mark.asyncio
    async def test_not_authorized_keeps_channel_on_legacy_api(self):
        """App manifest without agent_view: Slack refuses the session, the status text still shows."""
        _slack_mod._AGENT_SESSIONS_SUPPORTED = True
        a = self._adapter()
        refused = a._app.client.agents_sessions_setStatus = AsyncMock(
            side_effect=self._slack_error("not_authorized"))
        legacy = a._app.client.assistant_threads_setStatus = AsyncMock()
        md = {"thread_id": "parent_ts"}
        await a.send_typing("C123", metadata=md)
        await a.send_typing("C123", metadata=md)  # legacy text is refreshed every tick
        await a.stop_typing("C123", metadata=md)
        assert refused.call_count == 1
        assert [c.kwargs["status"] for c in legacy.call_args_list] == [
            "is thinking...", "is thinking...", ""]
        # Another channel is probed on its own.
        await a.send_typing("C999", metadata=md)
        assert refused.call_count == 2

    @pytest.mark.asyncio
    async def test_other_session_errors_do_not_fall_back(self):
        _slack_mod._AGENT_SESSIONS_SUPPORTED = True
        a = self._adapter()
        failing = a._app.client.agents_sessions_setStatus = AsyncMock(
            side_effect=self._slack_error("ratelimited"))
        md = {"thread_id": "parent_ts"}
        await a.send_typing("C123", metadata=md)
        await a.send_typing("C123", metadata=md)
        assert failing.call_count == 2
        a._app.client.assistant_threads_setStatus.assert_not_called()

    @pytest.mark.asyncio
    async def test_thread_title_uses_agents_sessions_rename(self):
        _slack_mod._AGENT_SESSIONS_SUPPORTED = True
        a = self._adapter()
        a.config.extra["assistant_thread_titles"] = True
        a._app.client.agents_sessions_rename = AsyncMock()
        a._app.client.assistant_threads_setTitle = AsyncMock()
        await a._set_assistant_thread_title("D123", "171234.0001", "Summarize the incident")
        a._app.client.agents_sessions_rename.assert_called_once_with(
            channel_id="D123",
            thread_ts="171234.0001",
            title="Summarize the incident",
        )
        a._app.client.assistant_threads_setTitle.assert_not_called()

    @pytest.mark.asyncio
    async def test_thread_title_creates_session_when_none_exists(self):
        _slack_mod._AGENT_SESSIONS_SUPPORTED = True
        a = self._adapter()
        a.config.extra["assistant_thread_titles"] = True
        a._app.client.agents_sessions_rename = AsyncMock(
            side_effect=self._slack_error("session_not_found"))
        a._app.client.agents_sessions_setStatus = AsyncMock()
        await a._set_assistant_thread_title("D123", "171234.0001", "Summarize the incident")
        a._app.client.agents_sessions_setStatus.assert_called_once_with(
            status="active", channel_id="D123", thread_ts="171234.0001",
            title="Summarize the incident")
        a._app.client.assistant_threads_setTitle.assert_not_called()
        assert ("", "D123", "171234.0001") in a._titled_assistant_threads

    @pytest.mark.asyncio
    async def test_thread_title_falls_back_to_legacy_when_not_authorized(self):
        _slack_mod._AGENT_SESSIONS_SUPPORTED = True
        a = self._adapter()
        a.config.extra["assistant_thread_titles"] = True
        a._app.client.agents_sessions_rename = AsyncMock(
            side_effect=self._slack_error("not_authorized"))
        a._app.client.assistant_threads_setTitle = AsyncMock()
        await a._set_assistant_thread_title("D123", "171234.0001", "Summarize the incident")
        a._app.client.assistant_threads_setTitle.assert_called_once_with(
            channel_id="D123", thread_ts="171234.0001", title="Summarize the incident")

    @pytest.mark.asyncio
    async def test_stop_button_runs_stop_for_that_user_and_thread(self):
        a = self._adapter()
        a.handle_message = AsyncMock()
        await a._handle_agent_session_stopped(
            {"type": "agent_session_stopped", "channel": "D123", "user": "U123",
             "thread_ts": "171234.0001", "streaming_message_ts": [], "event_ts": "171299.0001"},
            {"team_id": "T123"})
        event = a.handle_message.await_args.args[0]
        assert event.get_command() == "stop"
        source = event.source
        assert (source.chat_id, source.chat_type, source.user_id, source.thread_id, source.scope_id) == (
            "D123", "dm", "U123", "171234.0001", "T123")
