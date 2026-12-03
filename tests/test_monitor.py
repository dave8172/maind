"""The monitor and the steps on each job's queue (DESIGN §6, background work), offline: real monitors with systemd
off, a scripted systemd-run."""
import fcntl
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from maind import cli, jobs, manifest, monitor
from maind.models import Reply
from maind.state import State

from test_maind import brain  # noqa: F401  (the fixture)


def _bg(b, extra: str = "") -> object:
    with open(b.path, "a") as f:
        f.write(f'\n[background]\nsystemd = "off"\nmin_free = "1M"\nmax_runtime = "60s"\n{extra}\n')
    return manifest.load(b.path)


@pytest.fixture
def b(brain):  # noqa: F811
    return _bg(brain)


def cmd(b, text: str, job: str = "nightly", **kw) -> dict:
    return monitor.enqueue(b, "cmd", {"argv": ["sh", "-c", text]}, job=job, **kw)


def test_steps_are_records_and_one_monitor_runs_a_jobs_queue_in_order(b, tmp_path, _no_worker):
    out = tmp_path / "out"
    ids = [cmd(b, f"echo {i} >> {out}")["id"] for i in range(3)]
    assert [j["id"] for j in monitor.listing(b.state, "queued")] == ids and len(_no_worker) == 3  # queued, then kicked
    assert monitor.work(b) == 3
    assert out.read_text().split() == ["0", "1", "2"]
    assert [monitor.get(b.state, i)["state"] for i in ids] == ["done"] * 3
    assert "--- " in monitor.log_path(b.state, ids[0]).read_text()
    assert monitor.listing(b.state, "queued") == [] and monitor.listing(b.state, "running") == []


def test_each_job_has_its_own_queue_and_the_monitor_takes_turns(b, tmp_path):
    out = tmp_path / "order"
    for i in range(3):
        cmd(b, f"echo a{i} >> {out}", job="applications")
    cmd(b, f"echo b0 >> {out}", job="outreach")
    assert monitor.work(b) == 4
    assert out.read_text().split() == ["a0", "b0", "a1", "a2"]  # outreach doesn't wait behind applications


def test_parallel_runs_different_jobs_at_once_but_never_two_steps_of_one_job(brain, tmp_path):  # noqa: F811
    b = _bg(brain, "parallel = 2")
    log = tmp_path / "log"
    for job in ("one", "one", "two"):
        cmd(b, f"echo start-{job} >> {log}; sleep 0.6; echo end-{job} >> {log}", job=job)
    assert monitor.work(b) == 3
    lines = log.read_text().split()
    assert set(lines[:2]) == {"start-one", "start-two"}  # two jobs side by side
    starts = [i for i, x in enumerate(lines) if x == "start-one"]
    assert starts[1] > lines.index("end-one")  # job one's second step waited for its first


def test_a_failing_step_is_failed_and_the_queue_goes_on(b, tmp_path):
    bad, good = cmd(b, "exit 3"), cmd(b, f"touch {tmp_path / 'ok'}")
    assert monitor.work(b) == 2
    assert monitor.get(b.state, bad["id"])["state"] == "failed" and monitor.get(b.state, bad["id"])["result"]["rc"] == 3
    assert monitor.get(b.state, good["id"])["state"] == "done" and (tmp_path / "ok").exists()


def test_a_second_monitor_finds_the_lock_and_leaves(b):
    cmd(b, "true")
    with open(monitor.lock_path(b), "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        assert monitor.work(b) == 0 and monitor.monitor_running(b)
    assert not monitor.monitor_running(b) and monitor.work(b) == 1


def test_a_shared_lock_is_one_queue_order_across_brains(brain, tmp_path):  # noqa: F811
    b = _bg(brain, f'lock = "{tmp_path / "shared.lock"}"')
    assert monitor.lock_path(b) == tmp_path / "shared.lock"


def test_a_step_queued_as_the_monitor_finishes_is_not_left_behind(b, tmp_path, monkeypatch):
    first = cmd(b, "true")
    real = monitor.listing
    calls = {"n": 0}

    def listing(state, where):  # the second empty look comes after the lock is let go: a job lands just then
        out = real(state, where)
        if where == "queued" and not out:
            calls["n"] += 1
            if calls["n"] == 1:
                cmd(b, f"touch {tmp_path / 'late'}")
                return []
        return real(state, where) if where == "queued" else out
    monkeypatch.setattr(monitor, "listing", listing)
    assert monitor.work(b) == 2 and (tmp_path / "late").exists() and monitor.get(b.state, first["id"])["state"] == "done"


def test_fixed_ids_are_never_queued_twice(b):
    a = monitor.enqueue(b, "plan", {}, job="j", run="g-1", sid="s-g-1-p1")
    again = monitor.enqueue(b, "plan", {}, job="j", run="g-1", sid="s-g-1-p1")
    assert a["id"] == again["id"] and len(monitor.listing(b.state, "queued")) == 1
    with pytest.raises(monitor.QueueError):
        monitor.enqueue(b, "nope", {}, job="j")
    with pytest.raises(monitor.QueueError):
        monitor.enqueue(b, "cmd", {"argv": []}, job="j")
    with pytest.raises(monitor.QueueError):
        monitor.enqueue(b, "cmd", {"argv": ["true"]}, job="")


def test_drop_takes_a_queued_step_off(b):
    j = cmd(b, "true")
    assert monitor.drop(b.state, j["id"])["state"] == "dropped" and monitor.work(b) == 0
    with pytest.raises(monitor.QueueError):
        monitor.drop(b.state, j["id"])


# ---------- memory: the gate waits, the cap kills ----------

def test_the_gate_waits_for_free_memory(b, monkeypatch, tmp_path):
    mem = iter([{"MemTotal": 8 << 30, "MemAvailable": 1 << 20}, {"MemTotal": 8 << 30, "MemAvailable": 1 << 20},
                {"MemTotal": 8 << 30, "MemAvailable": 1 << 20}])
    monkeypatch.setattr(monitor, "meminfo", lambda: next(mem, {"MemTotal": 8 << 30, "MemAvailable": 4 << 30}))
    slept = []
    j = cmd(b, f"touch {tmp_path / 'ran'}", free="1G")
    assert monitor.work(b, sleep=slept.append) == 1
    assert slept and (tmp_path / "ran").exists() and "waiting_for_memory" not in monitor.get(b.state, j["id"])


def test_a_job_that_needs_more_than_the_machine_has_fails_at_once(b, monkeypatch):
    monkeypatch.setattr(monitor, "meminfo", lambda: {"MemTotal": 1 << 30, "MemAvailable": 1 << 29})
    j = cmd(b, "true", free="4G")
    monitor.work(b, sleep=lambda s: pytest.fail("must not wait"))
    got = monitor.get(b.state, j["id"])
    assert got["state"] == "failed" and "the machine has 1024 MB" in got["result"]["why"]


def test_a_job_dropped_while_it_waits_does_not_run(b, monkeypatch):
    monkeypatch.setattr(monitor, "meminfo", lambda: {"MemTotal": 8 << 30, "MemAvailable": 1 << 20})
    j = cmd(b, "true", free="1G")
    assert monitor.work(b, sleep=lambda s: monitor.drop(b.state, j["id"])) == 0
    assert monitor.get(b.state, j["id"])["state"] == "dropped"


def test_no_meminfo_means_no_gate(b, monkeypatch):
    monkeypatch.setattr(monitor, "meminfo", lambda: {})
    cmd(b, "true", free="900G")
    assert monitor.work(b) == 1


def test_sizes_and_durations():
    assert monitor.size("700M") == 700 << 20 and monitor.size("1G") == 1 << 30 and monitor.size("512") == 512
    assert monitor.seconds("3h") == 10800 and monitor.seconds("90s") == 90 and monitor.seconds("5min") == 300
    with pytest.raises(monitor.QueueError):
        monitor.size("lots")
    with pytest.raises(monitor.QueueError):
        monitor.seconds("soon")
    assert set(monitor.meminfo()) <= {"MemTotal", "MemAvailable"}


def test_the_runtime_cap_without_systemd(brain):  # noqa: F811
    b = _bg(brain)
    b.m.background.max_runtime = "1s"
    j = cmd(b, "sleep 30")
    b2 = b
    monitor.run_one(b2, monitor.listing(b.state, "queued")[0])
    got = monitor.get(b.state, j["id"])
    assert got["state"] == "failed" and "runtime cap" in got["result"]["why"]


# ---------- systemd: each job its own unit with the caps ----------

class FakeRun:
    def __init__(self, result="success", rc=0):
        self.calls, self.result, self.rc = [], result, rc

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        if argv[0] == "systemd-run" and "--wait" in argv:
            if self.result == "success":  # the unit ran the job: do it in-process
                jid = argv[-1]
                monitor.run_step(manifest.load(Path(argv[argv.index("--brain") + 1])), jid)
            err = "" if self.result == "refused" else f"Finished with result: {self.result}\nMemory peak: 700.1M\n"
            return subprocess.CompletedProcess(argv, self.rc, "", err or "Failed to start transient service unit: Access denied")
        if argv[:2] == ["systemctl", "is-active"] or argv[1:3] == ["--user", "is-active"]:
            return subprocess.CompletedProcess(argv, 3, "inactive\n", "")
        return subprocess.CompletedProcess(argv, 0, "", "")


def test_under_systemd_each_job_is_a_capped_unit_and_secrets_stay_off_the_command_line(b, monkeypatch):
    b.m.background.systemd = "system"
    monkeypatch.setenv("MAIND_TEST_SECRET", "s3cr3t-value")
    monkeypatch.setattr(monitor.shutil, "which", lambda n: "/usr/bin/" + n)
    fake = FakeRun()
    monkeypatch.setattr(monitor.subprocess, "run", fake)
    j = cmd(b, "true")
    assert monitor.work(b) == 1 and monitor.get(b.state, j["id"])["state"] == "done"
    assert monitor.get(b.state, j["id"])["memory_peak"] == "700.1M"
    argv = next(c for c in fake.calls if c[0] == "systemd-run")
    props = [argv[i + 1] for i, x in enumerate(argv) if x == "-p"]
    assert {"MemoryHigh=700M", "MemoryMax=1G", "MemorySwapMax=512M", "RuntimeMaxSec=60s"} <= set(props)
    assert argv[argv.index("--unit") + 1] == f"maind-co-{j['id']}" and "--wait" in argv and "--collect" in argv
    assert "s3cr3t-value" not in " ".join(argv)
    envf = monitor.home(b.state) / "env"
    assert oct(envf.stat().st_mode & 0o777) == "0o600" and 'MAIND_TEST_SECRET="s3cr3t-value"' in envf.read_text()


@pytest.mark.parametrize("result,why", [("oom-kill", "over its memory cap (1G)"), ("timeout", "over its runtime cap")])
def test_over_a_cap_only_that_job_dies_and_it_is_not_retried(b, monkeypatch, result, why):
    b.m.background.systemd = "system"
    monkeypatch.setattr(monitor.shutil, "which", lambda n: "/usr/bin/" + n)
    monkeypatch.setattr(monitor.subprocess, "run", FakeRun(result, 1))
    j = cmd(b, "true", retry="safe")
    monitor.work(b)
    got = monitor.get(b.state, j["id"])
    assert got["state"] == "failed" and why in got["result"]["why"] and got["attempts"] == 1
    assert got["memory_peak"] == "700.1M" and (result != "timeout" or "peaked at 700.1M" in got["result"]["why"])


def test_a_unit_systemd_refused_is_retried_then_failed(b, monkeypatch):
    b.m.background.systemd = "user"
    monkeypatch.setattr(monitor.shutil, "which", lambda n: "/usr/bin/" + n)
    monkeypatch.setattr(monitor.subprocess, "run", FakeRun("refused", 1))
    j = cmd(b, "true", retry="safe")
    monitor.work(b)
    got = monitor.get(b.state, j["id"])
    assert got["state"] == "failed" and got["attempts"] == 2 and "interrupted 2 times" in got["result"]["why"]
    assert "systemd-run refused" in monitor.log_path(b.state, j["id"]).read_text()


def test_manager_choice(b, monkeypatch):
    cfg = b.m.background
    assert monitor.manager(cfg) is None  # off
    cfg.systemd = "auto"
    monkeypatch.setattr(monitor.shutil, "which", lambda n: None)
    assert monitor.manager(cfg) is None
    monkeypatch.setattr(monitor.shutil, "which", lambda n: "/usr/bin/" + n)
    monkeypatch.setattr(monitor.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(monitor.subprocess, "run", lambda a, **k: subprocess.CompletedProcess(a, 0, "running\n", ""))
    assert monitor.manager(cfg) == "user"
    monkeypatch.setattr(monitor.subprocess, "run", lambda a, **k: subprocess.CompletedProcess(a, 1, "offline\n", ""))
    assert monitor.manager(cfg) is None
    monkeypatch.setattr(monitor.os, "geteuid", lambda: 0)
    assert monitor.manager(cfg) == ("system" if Path("/run/systemd/system").is_dir() else None)


# ---------- starting a worker ----------

def test_kick_starts_one_worker_only_when_jobs_wait(b, real_kick, monkeypatch):
    started = []
    monkeypatch.setattr(monitor.subprocess, "Popen", lambda argv, **kw: started.append(argv))
    assert real_kick(b) == "nothing queued"
    monitor.enqueue(b, "cmd", {"argv": ["true"]}, job="j", kick_now=False)
    assert real_kick(b) == "monitor started (detached process)" and started[0][-1] == "_monitor"
    with open(monitor.lock_path(b), "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        assert real_kick(b) == "the running monitor takes it" and len(started) == 1


def test_kick_under_systemd_and_its_fallback(b, real_kick, monkeypatch):
    b.m.background.systemd = "system"
    monkeypatch.setattr(monitor.shutil, "which", lambda n: "/usr/bin/" + n)
    runs, started = [], []
    rc = {"v": 0}
    monkeypatch.setattr(monitor.subprocess, "run", lambda a, **k: runs.append(a) or subprocess.CompletedProcess(a, rc["v"], "inactive\n", ""))
    monkeypatch.setattr(monitor.subprocess, "Popen", lambda argv, **kw: started.append(argv))
    monitor.enqueue(b, "cmd", {"argv": ["true"]}, job="j", kick_now=False)
    assert real_kick(b).startswith("monitor started (system unit maind-co-monitor-")
    rc["v"] = 1  # the manager refuses: the queue still gets a worker
    assert real_kick(b) == "monitor started (detached process)" and started


def test_kick_leaves_it_to_an_installed_path_unit(b, real_kick, monkeypatch):
    b.m.background.systemd = "system"
    monkeypatch.setattr(monitor.shutil, "which", lambda n: "/usr/bin/" + n)
    monkeypatch.setattr(monitor.subprocess, "run", lambda a, **k: subprocess.CompletedProcess(a, 0, "active\n", ""))
    monitor.enqueue(b, "cmd", {"argv": ["true"]}, job="j", kick_now=False)
    assert real_kick(b) == "the queue's path unit starts the monitor"


def test_install_writes_a_path_unit_that_watches_the_queue(b, monkeypatch, tmp_path):
    monkeypatch.setattr(monitor, "unit_dir", lambda mode: tmp_path / mode)
    ran = []
    monkeypatch.setattr(monitor.subprocess, "run", lambda a, **k: ran.append(a) or subprocess.CompletedProcess(a, 0, "", ""))
    files = monitor.install(b, "user")
    path = (tmp_path / "user" / "maind-co-queue.path").read_text()
    service = (tmp_path / "user" / "maind-co-queue.service").read_text()
    assert f"PathExistsGlob={monitor.home(b.state) / 'queued'}/*.json" in path and "WantedBy=default.target" in path
    assert "_monitor --wait-lock" in service and "EnvironmentFile=" in service and len(files) == 2
    assert ["systemctl", "--user", "enable", "--now", "maind-co-queue.path"] in ran
    assert "WantedBy=paths.target" in monitor.units(b, "system")["maind-co-queue.path"]
    assert len(monitor.uninstall(b, "user")) == 2 and not (tmp_path / "user" / "maind-co-queue.path").exists()


def test_env_file_quotes_and_drops_systemd_variables(b, monkeypatch):
    monkeypatch.setenv("WEIRD", 'a "b" \\ $c')
    monkeypatch.setenv("INVOCATION_ID", "x")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s-1")
    monkeypatch.setenv("CLAUDECODE", "1")
    text = monitor.env_file(b).read_text()
    assert 'WEIRD="a \\"b\\" \\\\ $c"' in text and "INVOCATION_ID" not in text and "PYTHONPATH=" in text
    assert "CLAUDE_CODE_SESSION_ID" not in text and "CLAUDECODE" not in text  # a job outlives the session


# ---------- crash recovery ----------

def _running(b, **kw) -> dict:
    j = cmd(b, "true", **kw)
    j.update(state="running", attempts=1, started="x")
    monitor._move(b.state, j, "running")
    return j


def test_an_interrupted_safe_job_runs_again(b, tmp_path):
    j = _running(b, retry="safe")
    monitor.recover(b)
    got = monitor.get(b.state, j["id"])
    assert got["state"] == "queued" and "interrupted" in got
    assert monitor.work(b) == 1 and monitor.get(b.state, j["id"])["state"] == "done"


def test_an_interrupted_job_that_must_not_repeat_is_shown(b):
    j = _running(b)
    monitor.recover(b)
    got = monitor.get(b.state, j["id"])
    assert got["state"] == "failed" and "never runs twice" in got["result"]["why"]


def test_recovery_waits_for_a_job_whose_process_lives_on(b):
    j = _running(b, retry="safe")
    p = subprocess.Popen(["sleep", "0.3"])
    j["pid"] = p.pid
    State.write(monitor.home(b.state) / "running" / f"{j['id']}.json", j)
    slept = []
    monitor.recover(b, sleep=lambda s: slept.append(s) or p.wait())
    assert slept and monitor.get(b.state, j["id"])["state"] == "queued"


def _email(b, delivery=None, kind="email"):
    st = State(b.state)
    aid = st.propose({"kind": kind, "doer": "mkt", "origin": {"type": "human"}, "text": "x",
                      **({"delivery": delivery} if delivery else {})})
    st.decide(aid, "approved", by="human")
    return aid


@pytest.mark.parametrize("delivery,kind,again", [
    (None, "email", True),                                  # its send hadn't started: it goes again
    ({"state": "sending", "at": "x"}, "email", False),      # stopped mid-send: shown, never resent
    (None, "form", False),                                  # a form fill never runs twice
])
def test_an_interrupted_delivery(b, delivery, kind, again):
    aid = _email(b, delivery, kind)
    j = monitor.enqueue(b, "deliver", {"id": aid}, job="sends")
    j.update(state="running", attempts=1)
    monitor._move(b.state, j, "running")
    monitor.recover(b)
    got = monitor.get(b.state, j["id"])
    assert got["state"] == ("queued" if again else "failed")
    if not again:
        item, _ = State(b.state).approval(aid)
        assert item["delivery"]["state"] == "failed" and item["delivery"]["output"] == got["result"]["why"]


def test_an_interrupted_delivery_whose_approval_is_gone(b):
    j = monitor.enqueue(b, "deliver", {"id": "a-gone"}, job="sends")
    j.update(state="running", attempts=1)
    monitor._move(b.state, j, "running")
    monitor.recover(b)
    assert monitor.get(b.state, j["id"])["result"]["why"] == "its approval is gone"


def test_run_step_refuses_a_step_that_is_not_running(b, capsys):
    j = cmd(b, "true")
    assert monitor.run_step(b, j["id"]) == 1 and "not running" in capsys.readouterr().out


def test_run_step_records_a_crash_inside_maind(b, monkeypatch):
    j = monitor.enqueue(b, "deliver", {"id": "a-missing"}, job="sends")
    j.update(state="running", attempts=1)
    monitor._move(b.state, j, "running")
    monkeypatch.setattr(cli, "main", lambda argv: (_ for _ in ()).throw(RuntimeError("boom")))
    assert monitor.run_step(b, j["id"]) == 0 and monitor.get(b.state, j["id"])["state"] == "failed"


# ---------- approvals queue their work; nobody else queues ----------

def test_approving_an_email_queues_one_step_on_the_sends_job(b, monkeypatch, capsys):
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("no process per approval"))
    st = State(b.state)
    ids = [st.propose({"kind": "email", "doer": "mkt", "origin": {"type": "human"}, "text": f"reply {i}",
                       "email": {"type": "reply", "to": "x@acme.example", "subject": "s", "why": "w"}}) for i in range(7)]
    for aid in ids:
        assert cli.main(["--brain", str(b.path), "approve", aid]) == 0
    queued = monitor.listing(b.state, "queued")
    assert [j["args"]["id"] for j in queued] == ids and {j["kind"] for j in queued} == {"deliver"}
    assert {j["job"] for j in queued} == {"sends"}  # a card from no job's run goes on maind's own job
    assert "queued to send in the background" in capsys.readouterr().out


def test_an_agent_reply_has_no_way_to_queue_work():
    with pytest.raises(Exception):
        Reply.model_validate({"answer": "a", "steps": [{"argv": ["rm", "-rf", "/"]}]})
    with pytest.raises(Exception):
        Reply.model_validate({"answer": "a", "jobs": ["apply everywhere"]})


# ---------- the CLI ----------

def test_cli_command_jobs_queue_step_drop_and_brief(b, capsys, tmp_path):
    br = ["--brain", str(b.path)]
    assert cli.main([*br, "job", "start", "nightly", "--command", "--", "sh", "-c", "true"]) == 1  # new: once or routine?
    assert "--once or --routine" in capsys.readouterr().out
    assert cli.main([*br, "job", "start", "nightly", "--routine", "--command"]) == 1
    assert cli.main([*br, "job", "start", "nightly", "--routine", "--command", "--", "sh", "-c", f"echo hi > {tmp_path / 'n'}"]) == 0
    sid = capsys.readouterr().out.split("(")[1].split(",")[0]
    assert monitor.get(b.state, sid)["job"] == "nightly" and monitor.get(b.state, sid)["args"]["argv"][0] == "sh"
    cli.main([*br, "job", "start", "broken", "--once", "--command", "--", "false"])
    fid = capsys.readouterr().out.split("(")[1].split(",")[0]
    cli.main([*br, "job", "queue"])
    assert "queued" in capsys.readouterr().out
    assert cli.main([*br, "status"]) == 0
    assert "queue: 0 running, 2 queued" in capsys.readouterr().out
    assert cli.main([*br, "_monitor"]) == 0 and "2 step(s) ran" in capsys.readouterr().out
    assert (tmp_path / "n").read_text() == "hi\n"
    cli.main([*br, "job", "step", sid])
    out = capsys.readouterr().out
    assert '"state": "done"' in out and "--- log" in out
    assert cli.main([*br, "job", "step", "s-nope"]) == 1
    assert cli.main([*br, "job", "start", "nightly", "--command", "--", "sh", "-c", "other"]) == 1
    assert "start a new job for another command" in capsys.readouterr().out
    cli.main([*br, "job", "run", "nightly"])  # a routine again, as cron would
    assert "command queued" in capsys.readouterr().out
    cli.main([*br, "job", "list"])
    out = capsys.readouterr().out
    assert "nightly" in out and "routine" in out and "broken" in out and "once" in out
    cli.main([*br, "brief", "jobs"])
    out = capsys.readouterr().out
    assert fid in out and "failed" in out
    cli.main([*br, "brief", "jobs"])
    assert "nothing new since the last brief" in capsys.readouterr().out
    did = [s["id"] for s in monitor.listing(b.state, "queued")][0]
    assert cli.main([*br, "job", "drop", did]) == 0 and cli.main([*br, "job", "drop", did]) == 1
    assert cli.main([*br, "job", "kick"]) == 0


def test_cli_job_install(b, capsys, monkeypatch):
    monkeypatch.setattr(monitor, "install", lambda b, mode: [f"/x/{mode}.path"])
    assert cli.main(["--brain", str(b.path), "job", "install", "--user"]) == 0
    out = capsys.readouterr().out
    assert "/x/user.path" in out and "enable-linger" in out
    monkeypatch.setattr(monitor, "uninstall", lambda b, mode: [f"/x/{mode}.path"])
    assert cli.main(["--brain", str(b.path), "job", "uninstall"]) == 0 and "/x/system.path" in capsys.readouterr().out


def test_status_starts_a_monitor_for_steps_left_after_a_reboot(b, _no_worker, capsys):
    cmd(b, "true", kick_now=False)
    assert cli.main(["--brain", str(b.path), "status", "--brief"]) == 0
    assert _no_worker == ["co"]


def test_the_real_cli_monitor_runs_end_to_end(b, tmp_path):
    out = tmp_path / "e2e"
    cmd(b, f"echo ok > {out}")
    env = {**os.environ, "PYTHONPATH": monitor.PKG}
    r = subprocess.run([sys.executable, "-m", "maind", "--brain", str(b.path), "_monitor"], env=env,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and out.read_text().strip() == "ok", r.stderr
    assert json.loads(json.dumps(monitor.listing(b.state, "done")))[0]["state"] == "done"


def test_hardening_is_opt_in_and_keeps_writes_to_the_brains_own_folders(b, monkeypatch):
    assert monitor.hardening(b) == []
    b.m.background.harden = True
    b.m.background.systemd = "system"
    props = [x for x in monitor.hardening(b) if x != "-p"]
    assert {"ProtectSystem=strict", "NoNewPrivileges=yes", "PrivateDevices=yes"} <= set(props)
    rw = next(p for p in props if p.startswith("ReadWritePaths="))
    assert f"-{Path(b.state).resolve()}" in rw and "-/tmp" in rw and "PrivateTmp" not in " ".join(props)
    monkeypatch.setattr(monitor.shutil, "which", lambda n: "/usr/bin/" + n)
    fake = FakeRun()
    monkeypatch.setattr(monitor.subprocess, "run", fake)
    cmd(b, "true")
    monitor.work(b)
    argv = next(c for c in fake.calls if c[0] == "systemd-run")
    assert "ProtectSystem=strict" in argv
