"""An agent turn runs in its own memory-capped systemd scope, not in the gateway's cgroup.

A card worker's runaway test process was charged to ``hermes-gateway.service``: the kernel's OOM kill
there stopped the whole gateway and every running turn with it.
"""
import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

from gateway import session_managed_worker as managed
from gateway import systemd_scope
from gateway.session_worker_reservation import verify_worker_identity

# systemd transient scopes only exist on Linux (the code is gated on that host fact).
pytestmark = pytest.mark.platforms("linux")

WORKER = [sys.executable, "-m", "agent.managed_worker"]
CARD = SimpleNamespace(kanban_json=json.dumps({"task_id": "t_card"}), config=dict)


def _spawn(monkeypatch, policy=CARD, env=None):
    """The real spawn path of a managed turn; returns the registered ``ManagedWorker``."""
    monkeypatch.setattr(managed, "_worker_env", lambda authority: env)
    authority = SimpleNamespace(profile_id="profile")
    worker, _process, detachable = asyncio.run(managed._spawn_registered_worker(
        authority, SimpleNamespace(session_id="s"), {"admission_id": "a", "generation": 1}, policy))
    assert not detachable  # it ends with the gateway: only gateway.detached_workers hands a worker over
    return worker


@pytest.fixture
def supervised(monkeypatch):
    monkeypatch.setenv("INVOCATION_ID", "turn-scope-test")
    monkeypatch.setattr(systemd_scope, "_is_supervised_gateway_process", lambda: True)


@pytest.fixture
def popen_calls(monkeypatch):
    """Record each spawn instead of running it, on a host whose user manager is reachable."""
    calls = []
    real_which = shutil.which
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: "/usr/bin/systemd-run" if name == "systemd-run"
                        else real_which(name, *a, **k))
    monkeypatch.setattr(systemd_scope, "_systemd_run_user_scope_available", lambda: True)
    monkeypatch.setattr(systemd_scope, "_SYSTEMD_SCOPE_AVAILABLE", True)  # a lost bus rewrites the cached verdict
    monkeypatch.setattr(systemd_scope, "_OOM_PREFERENCE_PREFIX", ["/usr/bin/choom", "-n", "1000", "--"])
    monkeypatch.setattr(systemd_scope, "_scope_oom_policy_supported", lambda: True)
    monkeypatch.setattr(systemd_scope, "_worker_memory_max_bytes", lambda: 536_870_912)
    monkeypatch.setattr(systemd_scope, "systemd_user_bus_env", lambda env: {
        **env, "XDG_RUNTIME_DIR": "/run/user/1", "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1/bus"})
    monkeypatch.setattr(managed.subprocess, "Popen", lambda argv, **kw: calls.append((list(argv), kw["env"])))
    return calls


def test_card_worker_of_a_supervised_gateway_starts_in_its_own_capped_scope(monkeypatch, supervised, popen_calls):
    _spawn(monkeypatch, env={"PATH": "/usr/bin"})
    [(argv, env)] = popen_calls
    options, command = argv[:argv.index("--")], argv[argv.index("--") + 1:]
    assert options[:3] == ["/usr/bin/systemd-run", "--user", "--scope"]
    # The gateway's PID leads the suffix (the exit sweep reads it) and the card is named for the journal.
    assert options[options.index("--unit") + 1].startswith(f"hermes-turn-{os.getpid()}-kanban-t_card-")
    assert {"MemoryMax=536870912", "OOMPolicy=continue"} <= set(options)
    assert env["DBUS_SESSION_BUS_ADDRESS"] == "unix:path=/run/user/1/bus"
    # First victim when the whole host runs out. Only systemd-run needed the user bus: the worker keeps
    # the environment it was given.
    assert command == ["/usr/bin/choom", "-n", "1000", "--", "env", "-u", "DBUS_SESSION_BUS_ADDRESS", "-u", "XDG_RUNTIME_DIR", *WORKER]


@pytest.mark.parametrize("case", ["not_supervised", "no_user_manager", "bus_gone"])
def test_worker_without_a_scope_to_enter_starts_unwrapped(monkeypatch, supervised, popen_calls, case):
    if case == "not_supervised":
        monkeypatch.setattr(systemd_scope, "_is_supervised_gateway_process", lambda: False)
    elif case == "no_user_manager":
        monkeypatch.setattr(systemd_scope, "_systemd_run_user_scope_available", lambda: False)
    else:
        monkeypatch.setattr(systemd_scope, "systemd_user_bus_env", dict)
    given = {"PATH": "/usr/bin", "DBUS_SESSION_BUS_ADDRESS": "unix:path=/stale"}
    _spawn(monkeypatch, env=given)
    assert popen_calls == [(WORKER, given)]


@pytest.fixture
def real_scopes(supervised, monkeypatch):
    monkeypatch.setattr(systemd_scope, "_SYSTEMD_SCOPE_AVAILABLE", None)
    if not systemd_scope._systemd_run_user_scope_available():
        pytest.skip("no reachable user systemd scope manager on this host")


def _cgroup(pid):
    return Path(f"/proc/{pid}/cgroup").read_text(encoding="utf-8").strip()


def test_real_scoped_worker_keeps_the_identity_pipes_and_close_the_owner_relies_on(monkeypatch, real_scopes):
    worker = _spawn(monkeypatch)
    try:
        hello = managed.read_frame(worker.process.stdout)
        # The reservation compares the Popen's PID and start time with what the worker reports.
        assert verify_worker_identity(worker.process, hello) == (worker.process.pid, hello["birth"])
        assert f"/hermes-turn-{os.getpid()}-kanban-t_card-" in _cgroup(worker.process.pid)
        assert os.getpgid(worker.process.pid) == worker.process.pid
    finally:
        worker.close()
    assert worker.process.poll() is not None


def test_kernel_of_a_turn_inside_the_gateway_runs_in_its_own_scope(real_scopes):
    from tools.code_kernel import SessionKernel, _spawn as spawn_kernel
    kernel = SessionKernel(("turn-scope",))
    try:
        spawn_kernel(kernel, child_python=sys.executable, child_cwd="", sandbox_tools=frozenset(), max_tool_calls=1)
        code = ("import os; print(open('/proc/self/cgroup').read().strip(), 'DBUS_SESSION_BUS_ADDRESS' in os.environ,"
                " 'NICE=%d' % os.nice(0))")
        kernel.proc.stdin.write((json.dumps({"id": "x", "code": code}) + "\n").encode())
        kernel.proc.stdin.flush()
        reply = json.dumps(kernel.response_q.get(timeout=30))
        assert f"/hermes-turn-{os.getpid()}-kernel-" in reply
        assert "False" in reply, "the scrubbed kernel environment gained the user bus"
        assert f"NICE={min(os.nice(0) + 10, 19)}" in reply, "the scope dropped the agent job priority"
    finally:
        kernel.teardown()
    assert kernel.proc.poll() is not None
