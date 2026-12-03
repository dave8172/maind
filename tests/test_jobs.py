"""The background queue (DESIGN §6, background work), offline: real workers with systemd off, a scripted systemd-run."""
import fcntl
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from maind import cli, jobs, manifest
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


def cmd(b, text: str, **kw) -> dict:
    return jobs.enqueue(b, "cmd", {"argv": ["sh", "-c", text]}, **kw)


def test_jobs_are_records_and_one_worker_runs_them_in_order(b, tmp_path, _no_worker):
    out = tmp_path / "out"
    ids = [cmd(b, f"echo {i} >> {out}")["id"] for i in range(3)]
    assert [j["id"] for j in jobs.listing(b.state, "queued")] == ids and len(_no_worker) == 3  # queued, then kicked
    assert jobs.work(b) == 3
    assert out.read_text().split() == ["0", "1", "2"]
    assert [jobs.get(b.state, i)["state"] for i in ids] == ["done"] * 3
    assert "--- " in jobs.log_path(b.state, ids[0]).read_text()
    assert jobs.listing(b.state, "queued") == [] and jobs.listing(b.state, "running") == []


def test_a_failing_job_is_failed_and_the_queue_goes_on(b, tmp_path):
    bad, good = cmd(b, "exit 3"), cmd(b, f"touch {tmp_path / 'ok'}")
    assert jobs.work(b) == 2
    assert jobs.get(b.state, bad["id"])["state"] == "failed" and jobs.get(b.state, bad["id"])["result"]["rc"] == 3
    assert jobs.get(b.state, good["id"])["state"] == "done" and (tmp_path / "ok").exists()


def test_a_second_worker_finds_the_lock_and_leaves(b):
    cmd(b, "true")
    with open(jobs.lock_path(b), "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        assert jobs.work(b) == 0 and jobs.worker_running(b)
    assert not jobs.worker_running(b) and jobs.work(b) == 1


def test_a_shared_lock_is_one_queue_order_across_brains(brain, tmp_path):  # noqa: F811
    b = _bg(brain, f'lock = "{tmp_path / "shared.lock"}"')
    assert jobs.lock_path(b) == tmp_path / "shared.lock"


def test_a_job_queued_as_the_worker_finishes_is_not_left_behind(b, tmp_path, monkeypatch):
    first = cmd(b, "true")
    real = jobs.listing
    calls = {"n": 0}

    def listing(state, where):  # the second empty look comes after the lock is let go: a job lands just then
        out = real(state, where)
        if where == "queued" and not out:
            calls["n"] += 1
            if calls["n"] == 1:
                cmd(b, f"touch {tmp_path / 'late'}")
                return []
        return real(state, where) if where == "queued" else out
    monkeypatch.setattr(jobs, "listing", listing)
    assert jobs.work(b) == 2 and (tmp_path / "late").exists() and jobs.get(b.state, first["id"])["state"] == "done"


def test_fixed_ids_are_never_queued_twice(b):
    a = jobs.enqueue(b, "tick", {"task": "t-1"}, jid="j-t-1-t1")
    again = jobs.enqueue(b, "tick", {"task": "t-1"}, jid="j-t-1-t1")
    assert a["id"] == again["id"] and len(jobs.listing(b.state, "queued")) == 1
    with pytest.raises(jobs.JobError):
        jobs.enqueue(b, "nope", {})
    with pytest.raises(jobs.JobError):
        jobs.enqueue(b, "cmd", {"argv": []})


def test_drop_takes_a_queued_job_off(b):
    j = cmd(b, "true")
    assert jobs.drop(b.state, j["id"])["state"] == "dropped" and jobs.work(b) == 0
    with pytest.raises(jobs.JobError):
        jobs.drop(b.state, j["id"])


# ---------- memory: the gate waits, the cap kills ----------

def test_the_gate_waits_for_free_memory(b, monkeypatch, tmp_path):
    mem = iter([{"MemTotal": 8 << 30, "MemAvailable": 1 << 20}, {"MemTotal": 8 << 30, "MemAvailable": 1 << 20},
                {"MemTotal": 8 << 30, "MemAvailable": 1 << 20}])
    monkeypatch.setattr(jobs, "meminfo", lambda: next(mem, {"MemTotal": 8 << 30, "MemAvailable": 4 << 30}))
    slept = []
    j = cmd(b, f"touch {tmp_path / 'ran'}", free="1G")
    assert jobs.work(b, sleep=slept.append) == 1
    assert slept and (tmp_path / "ran").exists() and "waiting_for_memory" not in jobs.get(b.state, j["id"])


def test_a_job_that_needs_more_than_the_machine_has_fails_at_once(b, monkeypatch):
    monkeypatch.setattr(jobs, "meminfo", lambda: {"MemTotal": 1 << 30, "MemAvailable": 1 << 29})
    j = cmd(b, "true", free="4G")
    jobs.work(b, sleep=lambda s: pytest.fail("must not wait"))
    got = jobs.get(b.state, j["id"])
    assert got["state"] == "failed" and "the machine has 1024 MB" in got["result"]["why"]


def test_a_job_dropped_while_it_waits_does_not_run(b, monkeypatch):
    monkeypatch.setattr(jobs, "meminfo", lambda: {"MemTotal": 8 << 30, "MemAvailable": 1 << 20})
    j = cmd(b, "true", free="1G")
    assert jobs.work(b, sleep=lambda s: jobs.drop(b.state, j["id"])) == 0
    assert jobs.get(b.state, j["id"])["state"] == "dropped"


def test_no_meminfo_means_no_gate(b, monkeypatch):
    monkeypatch.setattr(jobs, "meminfo", lambda: {})
    cmd(b, "true", free="900G")
    assert jobs.work(b) == 1


def test_sizes_and_durations():
    assert jobs.size("700M") == 700 << 20 and jobs.size("1G") == 1 << 30 and jobs.size("512") == 512
    assert jobs.seconds("3h") == 10800 and jobs.seconds("90s") == 90 and jobs.seconds("5min") == 300
    with pytest.raises(jobs.JobError):
        jobs.size("lots")
    with pytest.raises(jobs.JobError):
        jobs.seconds("soon")
    assert set(jobs.meminfo()) <= {"MemTotal", "MemAvailable"}


def test_the_runtime_cap_without_systemd(brain):  # noqa: F811
    b = _bg(brain)
    b.m.background.max_runtime = "1s"
    j = cmd(b, "sleep 30")
    b2 = b
    jobs.run_one(b2, jobs.listing(b.state, "queued")[0])
    got = jobs.get(b.state, j["id"])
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
                jobs.run_job(manifest.load(Path(argv[argv.index("--brain") + 1])), jid)
            err = "" if self.result == "refused" else f"Finished with result: {self.result}\nMemory peak: 700.1M\n"
            return subprocess.CompletedProcess(argv, self.rc, "", err or "Failed to start transient service unit: Access denied")
        if argv[:2] == ["systemctl", "is-active"] or argv[1:3] == ["--user", "is-active"]:
            return subprocess.CompletedProcess(argv, 3, "inactive\n", "")
        return subprocess.CompletedProcess(argv, 0, "", "")


def test_under_systemd_each_job_is_a_capped_unit_and_secrets_stay_off_the_command_line(b, monkeypatch):
    b.m.background.systemd = "system"
    monkeypatch.setenv("MAIND_TEST_SECRET", "s3cr3t-value")
    monkeypatch.setattr(jobs.shutil, "which", lambda n: "/usr/bin/" + n)
    fake = FakeRun()
    monkeypatch.setattr(jobs.subprocess, "run", fake)
    j = cmd(b, "true")
    assert jobs.work(b) == 1 and jobs.get(b.state, j["id"])["state"] == "done"
    assert jobs.get(b.state, j["id"])["memory_peak"] == "700.1M"
    argv = next(c for c in fake.calls if c[0] == "systemd-run")
    props = [argv[i + 1] for i, x in enumerate(argv) if x == "-p"]
    assert {"MemoryHigh=700M", "MemoryMax=1G", "MemorySwapMax=512M", "RuntimeMaxSec=60s"} <= set(props)
    assert argv[argv.index("--unit") + 1] == f"maind-co-{j['id']}" and "--wait" in argv and "--collect" in argv
    assert "s3cr3t-value" not in " ".join(argv)
    envf = jobs.home(b.state) / "env"
    assert oct(envf.stat().st_mode & 0o777) == "0o600" and 'MAIND_TEST_SECRET="s3cr3t-value"' in envf.read_text()


@pytest.mark.parametrize("result,why", [("oom-kill", "over its memory cap (1G)"), ("timeout", "over its runtime cap")])
def test_over_a_cap_only_that_job_dies_and_it_is_not_retried(b, monkeypatch, result, why):
    b.m.background.systemd = "system"
    monkeypatch.setattr(jobs.shutil, "which", lambda n: "/usr/bin/" + n)
    monkeypatch.setattr(jobs.subprocess, "run", FakeRun(result, 1))
    j = cmd(b, "true", retry="safe")
    jobs.work(b)
    got = jobs.get(b.state, j["id"])
    assert got["state"] == "failed" and why in got["result"]["why"] and got["attempts"] == 1
    assert got["memory_peak"] == "700.1M" and (result != "timeout" or "peaked at 700.1M" in got["result"]["why"])


def test_a_unit_systemd_refused_is_retried_then_failed(b, monkeypatch):
    b.m.background.systemd = "user"
    monkeypatch.setattr(jobs.shutil, "which", lambda n: "/usr/bin/" + n)
    monkeypatch.setattr(jobs.subprocess, "run", FakeRun("refused", 1))
    j = cmd(b, "true", retry="safe")
    jobs.work(b)
    got = jobs.get(b.state, j["id"])
    assert got["state"] == "failed" and got["attempts"] == 2 and "interrupted 2 times" in got["result"]["why"]
    assert "systemd-run refused" in jobs.log_path(b.state, j["id"]).read_text()


def test_manager_choice(b, monkeypatch):
    cfg = b.m.background
    assert jobs.manager(cfg) is None  # off
    cfg.systemd = "auto"
    monkeypatch.setattr(jobs.shutil, "which", lambda n: None)
    assert jobs.manager(cfg) is None
    monkeypatch.setattr(jobs.shutil, "which", lambda n: "/usr/bin/" + n)
    monkeypatch.setattr(jobs.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(jobs.subprocess, "run", lambda a, **k: subprocess.CompletedProcess(a, 0, "running\n", ""))
    assert jobs.manager(cfg) == "user"
    monkeypatch.setattr(jobs.subprocess, "run", lambda a, **k: subprocess.CompletedProcess(a, 1, "offline\n", ""))
    assert jobs.manager(cfg) is None
    monkeypatch.setattr(jobs.os, "geteuid", lambda: 0)
    assert jobs.manager(cfg) == ("system" if Path("/run/systemd/system").is_dir() else None)


# ---------- starting a worker ----------

def test_kick_starts_one_worker_only_when_jobs_wait(b, real_kick, monkeypatch):
    started = []
    monkeypatch.setattr(jobs.subprocess, "Popen", lambda argv, **kw: started.append(argv))
    assert real_kick(b) == "nothing queued"
    jobs.enqueue(b, "cmd", {"argv": ["true"]}, kick_now=False)
    assert real_kick(b) == "worker started (detached process)" and started[0][-1] == "_worker"
    with open(jobs.lock_path(b), "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        assert real_kick(b) == "the running worker takes it" and len(started) == 1


def test_kick_under_systemd_and_its_fallback(b, real_kick, monkeypatch):
    b.m.background.systemd = "system"
    monkeypatch.setattr(jobs.shutil, "which", lambda n: "/usr/bin/" + n)
    runs, started = [], []
    rc = {"v": 0}
    monkeypatch.setattr(jobs.subprocess, "run", lambda a, **k: runs.append(a) or subprocess.CompletedProcess(a, rc["v"], "inactive\n", ""))
    monkeypatch.setattr(jobs.subprocess, "Popen", lambda argv, **kw: started.append(argv))
    jobs.enqueue(b, "cmd", {"argv": ["true"]}, kick_now=False)
    assert real_kick(b).startswith("worker started (system unit maind-co-worker-")
    rc["v"] = 1  # the manager refuses: the queue still gets a worker
    assert real_kick(b) == "worker started (detached process)" and started


def test_kick_leaves_it_to_an_installed_path_unit(b, real_kick, monkeypatch):
    b.m.background.systemd = "system"
    monkeypatch.setattr(jobs.shutil, "which", lambda n: "/usr/bin/" + n)
    monkeypatch.setattr(jobs.subprocess, "run", lambda a, **k: subprocess.CompletedProcess(a, 0, "active\n", ""))
    jobs.enqueue(b, "cmd", {"argv": ["true"]}, kick_now=False)
    assert real_kick(b) == "the queue's path unit starts the worker"


def test_install_writes_a_path_unit_that_watches_the_queue(b, monkeypatch, tmp_path):
    monkeypatch.setattr(jobs, "unit_dir", lambda mode: tmp_path / mode)
    ran = []
    monkeypatch.setattr(jobs.subprocess, "run", lambda a, **k: ran.append(a) or subprocess.CompletedProcess(a, 0, "", ""))
    files = jobs.install(b, "user")
    path = (tmp_path / "user" / "maind-co-jobs.path").read_text()
    service = (tmp_path / "user" / "maind-co-jobs.service").read_text()
    assert f"PathExistsGlob={jobs.home(b.state) / 'queued'}/*.json" in path and "WantedBy=default.target" in path
    assert "_worker --wait-lock" in service and "EnvironmentFile=" in service and len(files) == 2
    assert ["systemctl", "--user", "enable", "--now", "maind-co-jobs.path"] in ran
    assert "WantedBy=paths.target" in jobs.units(b, "system")["maind-co-jobs.path"]
    assert len(jobs.uninstall(b, "user")) == 2 and not (tmp_path / "user" / "maind-co-jobs.path").exists()


def test_env_file_quotes_and_drops_systemd_variables(b, monkeypatch):
    monkeypatch.setenv("WEIRD", 'a "b" \\ $c')
    monkeypatch.setenv("INVOCATION_ID", "x")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s-1")
    monkeypatch.setenv("CLAUDECODE", "1")
    text = jobs.env_file(b).read_text()
    assert 'WEIRD="a \\"b\\" \\\\ $c"' in text and "INVOCATION_ID" not in text and "PYTHONPATH=" in text
    assert "CLAUDE_CODE_SESSION_ID" not in text and "CLAUDECODE" not in text  # a job outlives the session


# ---------- crash recovery ----------

def _running(b, **kw) -> dict:
    j = cmd(b, "true", **kw)
    j.update(state="running", attempts=1, started="x")
    jobs._move(b.state, j, "running")
    return j


def test_an_interrupted_safe_job_runs_again(b, tmp_path):
    j = _running(b, retry="safe")
    jobs.recover(b)
    got = jobs.get(b.state, j["id"])
    assert got["state"] == "queued" and "interrupted" in got
    assert jobs.work(b) == 1 and jobs.get(b.state, j["id"])["state"] == "done"


def test_an_interrupted_job_that_must_not_repeat_is_shown(b):
    j = _running(b)
    jobs.recover(b)
    got = jobs.get(b.state, j["id"])
    assert got["state"] == "failed" and "never runs twice" in got["result"]["why"]


def test_recovery_waits_for_a_job_whose_process_lives_on(b):
    j = _running(b, retry="safe")
    p = subprocess.Popen(["sleep", "0.3"])
    j["pid"] = p.pid
    State.write(jobs.home(b.state) / "running" / f"{j['id']}.json", j)
    slept = []
    jobs.recover(b, sleep=lambda s: slept.append(s) or p.wait())
    assert slept and jobs.get(b.state, j["id"])["state"] == "queued"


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
    j = jobs.enqueue(b, "deliver", {"id": aid})
    j.update(state="running", attempts=1)
    jobs._move(b.state, j, "running")
    jobs.recover(b)
    got = jobs.get(b.state, j["id"])
    assert got["state"] == ("queued" if again else "failed")
    if not again:
        item, _ = State(b.state).approval(aid)
        assert item["delivery"]["state"] == "failed" and item["delivery"]["output"] == got["result"]["why"]


def test_an_interrupted_delivery_whose_approval_is_gone(b):
    j = jobs.enqueue(b, "deliver", {"id": "a-gone"})
    j.update(state="running", attempts=1)
    jobs._move(b.state, j, "running")
    jobs.recover(b)
    assert jobs.get(b.state, j["id"])["result"]["why"] == "its approval is gone"


def test_run_job_refuses_a_job_that_is_not_running(b, capsys):
    j = cmd(b, "true")
    assert jobs.run_job(b, j["id"]) == 1 and "not running" in capsys.readouterr().out


def test_run_job_records_a_crash_inside_maind(b, monkeypatch):
    j = jobs.enqueue(b, "tick", {"task": "t-missing"})
    j.update(state="running", attempts=1)
    jobs._move(b.state, j, "running")
    monkeypatch.setattr(cli, "main", lambda argv: (_ for _ in ()).throw(RuntimeError("boom")))
    assert jobs.run_job(b, j["id"]) == 0 and jobs.get(b.state, j["id"])["state"] == "failed"


# ---------- approvals queue their work; nobody else queues ----------

def test_approving_an_email_queues_one_job_instead_of_a_process(b, monkeypatch, capsys):
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("no process per approval"))
    st = State(b.state)
    ids = [st.propose({"kind": "email", "doer": "mkt", "origin": {"type": "human"}, "text": f"reply {i}",
                       "email": {"type": "reply", "to": "x@acme.example", "subject": "s", "why": "w"}}) for i in range(7)]
    for aid in ids:
        assert cli.main(["--brain", str(b.path), "approve", aid]) == 0
    queued = jobs.listing(b.state, "queued")
    assert [j["args"]["id"] for j in queued] == ids and {j["kind"] for j in queued} == {"deliver"}
    assert "queued to send in the background" in capsys.readouterr().out


def test_an_agent_reply_has_no_way_to_queue_work():
    with pytest.raises(Exception):
        Reply.model_validate({"answer": "a", "jobs": [{"argv": ["rm", "-rf", "/"]}]})
    with pytest.raises(Exception):
        Reply.model_validate({"answer": "a", "tasks": ["apply everywhere"]})


# ---------- the CLI ----------

def test_cli_job_add_list_show_drop_and_brief(b, capsys, tmp_path):
    br = ["--brain", str(b.path)]
    assert cli.main([*br, "job", "add"]) == 1 and "say what to run" in capsys.readouterr().out
    assert cli.main([*br, "job", "add", "--name", "nightly", "--retry", "safe", "--", "sh", "-c", f"echo hi > {tmp_path / 'n'}"]) == 0
    jid = capsys.readouterr().out.split(":")[0]
    assert jobs.get(b.state, jid)["retry"] == "safe" and jobs.get(b.state, jid)["args"]["argv"][0] == "sh"
    cli.main([*br, "job", "add", "--", "false"])
    fid = capsys.readouterr().out.split(":")[0]
    cli.main([*br, "job", "list"])
    assert "queued" in capsys.readouterr().out
    assert cli.main([*br, "status"]) == 0
    assert "jobs: 0 running, 2 queued" in capsys.readouterr().out
    assert cli.main([*br, "_worker"]) == 0 and "2 job(s) ran" in capsys.readouterr().out
    cli.main([*br, "job", "show", jid])
    out = capsys.readouterr().out
    assert '"state": "done"' in out and "--- log" in out
    assert cli.main([*br, "job", "show", "j-nope"]) == 1
    cli.main([*br, "brief", "jobs"])
    out = capsys.readouterr().out
    assert fid in out and "failed" in out and jid in out
    cli.main([*br, "brief", "jobs"])
    assert "nothing new since the last brief" in capsys.readouterr().out
    cli.main([*br, "job", "add", "--", "true"])
    did = capsys.readouterr().out.split(":")[0]
    assert cli.main([*br, "job", "drop", did]) == 0 and cli.main([*br, "job", "drop", did]) == 1
    assert cli.main([*br, "job", "kick"]) == 0


def test_cli_job_install(b, capsys, monkeypatch):
    monkeypatch.setattr(jobs, "install", lambda b, mode: [f"/x/{mode}.path"])
    assert cli.main(["--brain", str(b.path), "job", "install", "--user"]) == 0
    out = capsys.readouterr().out
    assert "/x/user.path" in out and "enable-linger" in out
    monkeypatch.setattr(jobs, "uninstall", lambda b, mode: [f"/x/{mode}.path"])
    assert cli.main(["--brain", str(b.path), "job", "uninstall"]) == 0 and "/x/system.path" in capsys.readouterr().out


def test_status_starts_a_worker_for_jobs_left_after_a_reboot(b, _no_worker, capsys):
    cmd(b, "true", kick_now=False)
    assert cli.main(["--brain", str(b.path), "status", "--brief"]) == 0
    assert _no_worker == ["co"]


def test_the_real_cli_worker_runs_end_to_end(b, tmp_path):
    out = tmp_path / "e2e"
    cmd(b, f"echo ok > {out}")
    env = {**os.environ, "PYTHONPATH": jobs.PKG}
    r = subprocess.run([sys.executable, "-m", "maind", "--brain", str(b.path), "_worker"], env=env,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and out.read_text().strip() == "ok", r.stderr
    assert json.loads(json.dumps(jobs.listing(b.state, "done")))[0]["state"] == "done"
