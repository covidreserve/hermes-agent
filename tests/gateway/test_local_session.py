"""Fresh sessions use the composed authority, real TurnRunner and local tools."""
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest
from tests.fixtures.child_env import hermes_child_env


@pytest.mark.parametrize('kind', ['approval', 'clarify'])
def test_fresh_local_session_owns_execution_across_viewers(tmp_path, kind):
    repo = Path(__file__).resolve().parents[2]
    home, state = tmp_path / 'home', tmp_path / 'state'
    home.mkdir()
    state.mkdir()
    env = hermes_child_env(('PATH', 'SYSTEMROOT', 'LANG', 'TZ'))
    env.update(HOME=str(home), USERPROFILE=str(home), HERMES_HOME=str(state), PYTHONPATH=str(repo))
    result = subprocess.run(
        [sys.executable, str(Path(__file__).parent / 'fixtures' / 'local_session_peer.py'), kind],
        cwd=tmp_path, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=100, check=False)
    assert result.returncode == 0, result.stdout + '\n' + result.stderr
    receipt = json.loads((state / 'receipt.json').read_text())
    assert receipt['human_response'] and receipt['same_agent'] and receipt['detached_pending']
    if kind == 'approval':
        assert receipt['terminal_effect']
    assert receipt['negative_controls'] and receipt['reconnected_identity']
    print(json.dumps(receipt))


def test_a_turn_authorizes_its_source_while_another_session_is_added():
    """A turn's worker thread reads the live sessions while the event loop adds one."""
    from gateway.config import Platform
    from gateway.session import SessionSource
    from gateway.session_local import LocalSessionAdapter

    sessions = {}

    class EarlierSession:
        @property
        def source(self):
            sessions['added'] = SimpleNamespace(source=None)

    source = SessionSource(platform=Platform.LOCAL, chat_id='turn', user_id='user', chat_type='dm')
    sessions.update(earlier=EarlierSession(), turn=SimpleNamespace(source=source))
    adapter = LocalSessionAdapter(SimpleNamespace(sessions=sessions))
    adapter.register_source(source)
    assert adapter.authorize_source(source) is True
