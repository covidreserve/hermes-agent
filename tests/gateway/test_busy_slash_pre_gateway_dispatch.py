"""Slash text the runner has no command for, sent while a turn runs, passes ``pre_gateway_dispatch``.

The adapter's busy guard hands it to ``_handle_active_session_busy_message`` instead of
``_handle_message``, so a plugin that keeps outsiders out of a shared channel never saw it.
Real GatewayRunner, adapter and SessionAuthority; only the agent turn is a stand-in.
"""
import asyncio

import pytest

from gateway.config import GatewayConfig, Platform
from gateway.platforms.event import MessageEvent
from gateway.run import GatewayRunner
from tests.gateway.test_busy_followup_processing_hooks import _busy_hook_owner
from tests.gateway.test_pre_gateway_dispatch import _make_event, _make_runner, _rewriting_hook
from tests.gateway.test_shared_busy_receive_loop import Adapter, _statuses, _wait_for


async def _turn_running(monkeypatch, hook):
    """Turn 'one' runs until the returned gate is set; *hook* sees every other message."""
    from hermes_cli.plugins import get_plugin_manager

    async def hook_followups(event, **_kwargs):
        return None if event.message_id == 'm1' else await hook(event)

    manager = get_plugin_manager()
    manager._discovered = True
    manager._hooks.setdefault('pre_gateway_dispatch', []).append(hook_followups)
    adapter = Adapter()
    authority, source, gate = await _busy_hook_owner(monkeypatch, adapter)
    await adapter.handle_message(MessageEvent(text='one', source=source, message_id='m1'))
    await _wait_for(lambda: _statuses(authority).get('one') == 'started')
    return adapter, source, gate


async def _turn_replies(adapter):
    """The replies of every turn that ran, once nothing is running or queued."""
    await _wait_for(lambda: not (adapter._background_tasks or adapter._pending_messages), 15)
    return [reply for reply in adapter.sent if reply.startswith('reply to ')]


async def _send_during_a_turn(monkeypatch, text, verdict, **event_fields):
    """Send *text* while turn 'one' runs: ``(hook calls for it, (texts queued, notices sent) while 'one'
    still runs, turn replies)``."""
    offered = []

    async def hook(event):
        offered.append(event.text)
        return verdict

    monkeypatch.setenv('HERMES_GATEWAY_BUSY_ACK_ENABLED', 'true')
    adapter, source, gate = await _turn_running(monkeypatch, hook)
    await adapter.handle_message(MessageEvent(text=text, source=source, message_id='m2', **event_fields))
    during_the_turn = [event.text for event in adapter._pending_messages.values()], list(adapter.sent)
    gate.set()
    return offered, during_the_turn, await _turn_replies(adapter)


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
async def test_an_internal_event_for_a_running_turn_is_not_offered_to_the_hook(monkeypatch):
    offered, (queued, _notices), _replies = await _send_during_a_turn(
        monkeypatch, '/x done', {'action': 'skip'}, internal=True)

    assert (offered, queued) == ([], ['/x done'])


@pytest.mark.asyncio
async def test_slash_text_sent_before_a_stop_does_not_run_after_it(monkeypatch):
    """The hook is still deciding about ``/x`` when the /stop arrives."""
    entered, decide = asyncio.Event(), asyncio.Event()

    async def hook(event):
        if event.message_id == 'm2':
            entered.set()
            await decide.wait()
            return {'action': 'rewrite', 'text': 'x go'}

    adapter, source, gate = await _turn_running(monkeypatch, hook)
    earlier = asyncio.create_task(adapter.handle_message(MessageEvent(text='/x go', source=source, message_id='m2')))
    await asyncio.wait_for(entered.wait(), 5)
    await adapter.handle_message(MessageEvent(text='/stop', source=source, message_id='m3'))
    decide.set()
    await asyncio.wait_for(earlier, 10)
    gate.set()

    assert 'reply to x go' not in await _turn_replies(adapter)


@pytest.mark.asyncio
async def test_a_message_cancelled_inside_the_hook_is_checked_when_it_is_delivered_again(monkeypatch):
    """Telegram holds a message whose dispatch a disconnect cancelled and dispatches the same event later."""
    calls, entered = [], asyncio.Event()

    async def hook(event):
        calls.append(event.text)
        if len(calls) == 1:
            entered.set()
            await asyncio.Event().wait()
        return {'action': 'skip'}

    adapter, source, gate = await _turn_running(monkeypatch, hook)
    event = MessageEvent(text='/x outsider', source=source, message_id='m2')
    cancelled = asyncio.create_task(adapter.handle_message(event))
    await asyncio.wait_for(entered.wait(), 5)
    cancelled.cancel()
    await asyncio.wait([cancelled])
    gate.set()
    await _turn_replies(adapter)
    await adapter.handle_message(event)

    assert (await _turn_replies(adapter), len(calls)) == (['reply to one'], 2)


def _busy_runner(*, authorized=True, adapter_connected=True):
    runner, adapter = _make_runner(Platform.WHATSAPP)
    runner._draining = False
    runner._is_user_authorized_for_source = lambda _source: authorized
    runner._admit_bot_message_for_source = lambda _source: True
    runner._effective_busy_input_mode = runner._effective_busy_text_mode = lambda _source: 'queue'
    runner._delivery_adapter_for = lambda _source: adapter if adapter_connected else None
    return runner


@pytest.mark.asyncio
@pytest.mark.parametrize('adapter_connected', [True, False])
async def test_text_the_busy_handler_returns_to_the_adapter_is_rewritten_and_checked_once(adapter_connected):
    """The handler returns False (queue mode, or no delivery adapter) and the adapter later starts the
    event it passed in, or hands it over again, so the rewrite must be on that event."""
    offered = []
    _rewriting_hook(offered)
    runner = _busy_runner(adapter_connected=adapter_connected)
    event = _make_event('/x rewrite')

    for _delivery in range(2):
        assert await runner._handle_active_session_busy_message(event, 'session') is False
        assert event.text == 'rewritten'
    admitted, _source, _internal = await runner._hm_admit_event(event)

    assert (admitted.text, offered) == ('rewritten', ['m1'])


@pytest.mark.asyncio
async def test_an_unauthorized_sender_is_dropped_before_the_hook():
    offered = []
    _rewriting_hook(offered)

    assert await _busy_runner(authorized=False)._handle_active_session_busy_message(_make_event('/x'), 'session')
    assert offered == []


@pytest.mark.asyncio
async def test_steered_text_the_turn_leaves_over_is_not_offered_to_the_hook_again():
    """A steer that lands after the last tool call becomes a turn of its own, on a new event."""
    offered = []
    _rewriting_hook(offered)
    runner = GatewayRunner(GatewayConfig())
    runner._is_user_authorized_for_source = lambda _source: True
    leftover = runner._carry_over_event('session', _make_event().source, 'rewrite this')

    admitted, _source, _internal = await runner._hm_admit_event(leftover)

    assert (admitted.text, offered) == ('rewrite this', [])
