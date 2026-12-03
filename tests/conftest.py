"""No test starts a real background worker by accident: queuing records the job, and `kick` only notes the call.
A test that wants the real one takes the `real_kick` fixture."""
import pytest

from maind import jobs

REAL_KICK = jobs.kick


@pytest.fixture(autouse=True)
def _no_worker(monkeypatch):
    kicks = []
    monkeypatch.setattr(jobs, "kick", lambda b: kicks.append(b.m.brain.name) or "kick (test)")
    return kicks


@pytest.fixture
def real_kick(monkeypatch):
    monkeypatch.setattr(jobs, "kick", REAL_KICK)
    return REAL_KICK
