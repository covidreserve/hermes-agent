"""Messaging-adapter contract, Slack leg with ``event_delivery: http``: the stand-in posts every payload to
the child gateway's API server (``POST /api/platforms/slack/events``) instead of a Socket Mode connection.
Same scenarios and known failures as ``test_slack_contract.py``."""

from __future__ import annotations

import sys
import urllib.error
import urllib.request
from typing import Any

import pytest

from tests.e2e.core.dashboard._helpers import free_port
from tests.e2e.core.platforms._drv_slack import SlackDriver
from tests.e2e.core.platforms._suite import rig_fixtures, run_scenario, scenario_params
from tests.e2e.core.platforms.test_slack_contract import KNOWN, SKIP
from tests.fakes.platforms.slack_standin import SlackHttpEventsStandin

pytestmark = [
    pytest.mark.spawns_gateway_lookalike,
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX process-group gateway harness"),
]


class SlackHttpDriver(SlackDriver):
    def __init__(self) -> None:
        self.standin: SlackHttpEventsStandin = SlackHttpEventsStandin()
        self.port = free_port()
        self.standin.events_url = f"http://127.0.0.1:{self.port}/api/platforms/slack/events"

    def gateway_config(self) -> dict[str, Any]:
        config = super().gateway_config()
        config["platforms"]["slack"]["extra"]["event_delivery"] = "http"
        return config

    def gateway_env(self) -> dict[str, str]:
        env = super().gateway_env()
        del env["SLACK_APP_TOKEN"]
        return {**env, "SLACK_HTTP_EVENTS_KEY": self.standin.events_key, "API_SERVER_ENABLED": "true",
                "API_SERVER_KEY": "contract-api-server-key-0123456789", "API_SERVER_PORT": str(self.port)}

    def connected(self) -> bool:
        request = urllib.request.Request(
            self.standin.events_url, data=b'{"type": "url_verification", "challenge": "ready"}',
            headers={"Authorization": f"Bearer {self.standin.events_key}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status == 200
        except urllib.error.HTTPError as error:
            assert error.code == 503, error.read()  # the API server is up before Slack is connected
            return False
        except OSError:
            return False


rig, rig_stream = rig_fixtures(SlackHttpDriver)


@pytest.mark.parametrize("scenario", scenario_params(SKIP))
def test_contract(scenario: str, request: pytest.FixtureRequest, tmp_path) -> None:
    run_scenario(scenario, request, tmp_path, KNOWN)
