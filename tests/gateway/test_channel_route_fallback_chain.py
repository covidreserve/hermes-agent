"""A turn a channel's own provider (``channel_overrides``) runs can fall back mid-turn to the default route.

The channel route displaced the default route at resolution; when the channel's provider then runs out
(a Codex plan's 429 ``usage_limit_reached`` with every pool entry exhausted), the turn must move to that
default route, the same route resolution falls back to when the channel's provider does not resolve at
all. That rung comes first in the agent's fallback chain and does not depend on ``fallback_providers``.

Drives the production path (``_resolve_session_agent_runtime`` bound to the runner, then
``TurnRunner.run_sync``), as ``test_pre_agent_primary_auth_failure`` does.
"""
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from tests.gateway.test_pre_agent_primary_auth_failure import _AgentWithRoute, _ctx, _run
from tests.gateway.test_pre_agent_fallback_notice import _runner_with_real_runtime_resolution

_DEFAULT = {"provider": "anthropic", "api_key": "k", "base_url": "u"}
_CODEX = {"provider": "openai-codex", "api_key": "ck", "base_url": "https://chatgpt.com/backend-api/codex",
          "api_mode": "codex_responses"}
_CHANNEL = SimpleNamespace(model="gpt-6.1-sol", provider="openai-codex")


def _both_resolve(**kw):
    if kw.get("requested") == "openai-codex":  # the channel's own provider: it resolves (quota left at turn start)
        return dict(_CODEX)
    return dict(_DEFAULT)  # the default route, resolved from config.yaml


def _channel_turn(runner, *extra):
    runner._serving_channel_config = lambda _source: object()
    return _run(runner, _ctx(_AgentWithRoute),
                patch("hermes_cli.runtime_provider.resolve_runtime_provider", side_effect=_both_resolve),
                patch("hermes_cli.runtime_provider._get_model_config",
                      return_value={"provider": "anthropic", "default": "claude-opus-5-5"}),
                patch("gateway.run._resolve_gateway_model", return_value="claude-opus-5-5"),
                patch("gateway.run._load_gateway_config", return_value={"fallback_providers": []}),
                patch("gateway.run._get_channel_override", return_value=_CHANNEL),
                *extra)


def test_a_channel_route_falls_back_mid_turn_to_the_default_route_without_fallback_providers():
    """``fallback_providers`` is empty: the channel's turn still carries the default route as its only rung."""
    runner = _runner_with_real_runtime_resolution()
    runner._refresh_fallback_model.return_value = None  # fallback_providers: []
    agent = _channel_turn(runner)
    assert (agent.model, agent.provider) == ("gpt-6.1-sol", "openai-codex")
    assert _AgentWithRoute.built_kwargs["fallback_model"] == [{"provider": "anthropic", "model": "claude-opus-5-5"}]
    # The channel route resolved: nothing fell back yet, so no notice at turn start.
    assert not agent._pre_agent_fallback
    assert not getattr(agent, "_pending_fallback_notice", None)


def test_the_default_route_comes_before_fallback_providers_and_is_not_repeated():
    runner = _runner_with_real_runtime_resolution()
    runner._refresh_fallback_model.return_value = [
        {"provider": "openrouter", "model": "gpt-5"}, {"provider": "anthropic", "model": "claude-opus-5-5"}]
    _channel_turn(runner)
    assert _AgentWithRoute.built_kwargs["fallback_model"] == [
        {"provider": "anthropic", "model": "claude-opus-5-5"}, {"provider": "openrouter", "model": "gpt-5"}]


def test_a_cached_agent_on_the_channel_route_keeps_the_default_route_rung():
    """A reused agent's chain is re-read every turn: the default route must survive that refresh."""
    import threading

    runner = _runner_with_real_runtime_resolution()
    runner._agent_cache_lock = threading.Lock()
    runner._refresh_fallback_model.return_value = None
    first = _channel_turn(runner)
    second = _channel_turn(runner)
    assert second is first  # the cached agent served the second turn
    runner._apply_fallback_chain_to_agent.assert_called_with(
        first, [{"provider": "anthropic", "model": "claude-opus-5-5"}])


def test_a_channel_route_that_is_the_default_route_adds_no_rung():
    runner = _runner_with_real_runtime_resolution()
    runner._refresh_fallback_model.return_value = None
    _channel_turn(runner, patch("gateway.run._get_channel_override",
                                return_value=SimpleNamespace(model="claude-opus-5-5", provider="anthropic")))
    assert _AgentWithRoute.built_kwargs["fallback_model"] is None


@pytest.mark.parametrize("fallback_providers", [None, [{"provider": "openrouter", "model": "gpt-5"}]])
def test_a_turn_on_the_default_route_carries_only_fallback_providers(fallback_providers):
    runner = _runner_with_real_runtime_resolution()
    runner._refresh_fallback_model.return_value = fallback_providers
    _channel_turn(runner, patch("gateway.run._get_channel_override", return_value=None))
    assert _AgentWithRoute.built_kwargs["fallback_model"] == fallback_providers
