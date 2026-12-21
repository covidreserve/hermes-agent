"""Slash text the runner has no command for, sent while a turn runs, passes ``pre_gateway_dispatch``.

The adapter's busy guard hands it to ``_handle_active_session_busy_message`` instead of
``_handle_message``, so a plugin that keeps outsiders out of a shared channel never saw it.
Real GatewayRunner, adapter and SessionAuthority; only the agent turn is a stand-in.
"""
import pytest

from gateway.platforms.event import MessageEvent
from tests.gateway.test_busy_followup_processing_hooks import _busy_hook_owner
from tests.gateway.test_shared_busy_receive_loop import Adapter, _statuses, _wait_for


async def _send_during_a_turn(monkeypatch, text, verdict):
    """Send *text* while turn 'one' runs: ``(hook calls for it, (texts queued, notices sent) while 'one'
    still runs, turn replies)``."""
    from hermes_cli.plugins import get_plugin_manager

    offered = []

    def hook(event, **_kwargs):
        if event.message_id != 'm2':
            return None
        offered.append(event.text)
        return verdict

    manager = get_plugin_manager()
    manager._discovered = True
    manager._hooks.setdefault('pre_gateway_dispatch', []).append(hook)
    monkeypatch.setenv('HERMES_GATEWAY_BUSY_ACK_ENABLED', 'true')
    adapter = Adapter()
    authority, source, gate = await _busy_hook_owner(monkeypatch, adapter)
    await adapter.handle_message(MessageEvent(text='one', source=source, message_id='m1'))
    await _wait_for(lambda: _statuses(authority).get('one') == 'started')
    await adapter.handle_message(MessageEvent(text=text, source=source, message_id='m2'))
    during_the_turn = [event.text for event in adapter._pending_messages.values()], list(adapter.sent)
    gate.set()
    await _wait_for(lambda: 'reply to one' in adapter.sent and not adapter._background_tasks, 15)
    return offered, during_the_turn, [reply for reply in adapter.sent if reply.startswith('reply to ')]


@pytest.mark.asyncio
async def test_skipped_slash_text_leaves_the_running_turn_alone_and_never_runs(monkeypatch):
    offered, during_the_turn, replies = await _send_during_a_turn(monkeypatch, '/x outsider', {'action': 'skip'})

    assert (offered, during_the_turn, replies) == (['/x outsider'], ([], []), ['reply to one'])


@pytest.mark.asyncio
async def test_rewritten_slash_text_is_what_runs_and_the_hook_sees_it_once(monkeypatch):
    offered, (queued, _notices), replies = await _send_during_a_turn(
        monkeypatch, '/x search', {'action': 'rewrite', 'text': 'x search'})

    assert (offered, queued, replies) == (['/x search'], ['x search'], ['reply to one', 'reply to x search'])


@pytest.mark.asyncio
@pytest.mark.parametrize('adapter_connected', [True, False])
async def test_text_the_busy_handler_returns_to_the_adapter_is_rewritten_and_checked_once(
        monkeypatch, adapter_connected):
    """The handler returns False (queue mode, or no delivery adapter) and the adapter later starts the
    event it passed in, so the rewrite must be on that event and the hook must not run on it again."""
    from tests.gateway.test_pre_gateway_dispatch import _make_event, _make_runner, _rewriting_hook
    from gateway.config import Platform

    offered = []
    _rewriting_hook(offered)
    runner, adapter = _make_runner(Platform.WHATSAPP)
    runner._draining = False
    runner._is_user_authorized_for_source = lambda _source: True
    runner._admit_bot_message_for_source = lambda _source: True
    runner._effective_busy_input_mode = lambda _source: 'queue'
    runner._effective_busy_text_mode = lambda _source: 'queue'
    runner._delivery_adapter_for = lambda _source: adapter if adapter_connected else None
    event = _make_event('/x rewrite')

    assert await runner._handle_active_session_busy_message(event, 'session') is False
    assert event.text == 'rewritten'
    admitted, _source, _internal = await runner._hm_admit_event(event)

    assert (admitted.text, offered) == ('rewritten', ['m1'])


@pytest.mark.asyncio
async def test_steered_text_the_turn_leaves_over_is_not_offered_to_the_hook_again():
    """A steer that lands after the last tool call becomes a turn of its own, on a new event."""
    from gateway.config import GatewayConfig, Platform
    from gateway.run import GatewayRunner
    from tests.gateway.test_pre_gateway_dispatch import _make_event, _rewriting_hook

    offered = []
    _rewriting_hook(offered)
    runner = GatewayRunner(GatewayConfig())
    runner._is_user_authorized_for_source = lambda _source: True
    leftover = runner._carry_over_event('session', _make_event(platform=Platform.WHATSAPP).source, 'rewrite this')

    admitted, _source, _internal = await runner._hm_admit_event(leftover)

    assert (admitted.text, offered) == ('rewrite this', [])
