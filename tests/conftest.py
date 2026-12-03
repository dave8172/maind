"""No test starts a real monitor by accident: queuing records the step, and `kick` only notes the call.
A test that wants the real one takes the `real_kick` fixture."""
import pytest

from maind import monitor

REAL_KICK = monitor.kick


@pytest.fixture(autouse=True)
def _no_worker(monkeypatch):
    kicks = []
    monkeypatch.setattr(monitor, "kick", lambda b: kicks.append(b.m.brain.name) or "kick (test)")
    return kicks


@pytest.fixture
def real_kick(monkeypatch):
    monkeypatch.setattr(monitor, "kick", REAL_KICK)
    return REAL_KICK
