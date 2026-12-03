"""Background work as data (DESIGN §6, background work): one queue per brain, one worker, each job in its own
memory-capped unit. Memory is the limit, not time.

A job is a record that moves queued/ -> running/ -> done/. The worker (`maind _worker`) holds the brain's lock, waits
for free memory, runs one job as `maind _job <id>` (in a transient systemd unit when there is one), and exits when the
queue is empty. `_job` does the work in-process and writes the result; whatever the record says when the unit is gone
is the truth, so a worker that died can be replaced by any other.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from .state import State, now

PKG = str(Path(__file__).resolve().parent.parent)
DIRS = ("queued", "running", "done", "logs")
RETRY = {"deliver": "safe", "resume": "never", "tick": "safe", "step": "safe", "cmd": "never"}
CLI = {"deliver": ("_deliver", "id"), "resume": ("_resume", "run"), "tick": ("_tick", "task"), "step": ("_step", "task", "n")}
POLL = 20  # seconds between memory checks while a job waits
UNITS = {"": 1, "K": 1024, "M": 1024 ** 2, "G": 1024 ** 3, "T": 1024 ** 4}
DROP_ENV = {"INVOCATION_ID", "JOURNAL_STREAM", "SYSTEMD_EXEC_PID", "MANAGERPID", "NOTIFY_SOCKET", "LISTEN_PID",
            "LISTEN_FDS", "LISTEN_FDNAMES", "WATCHDOG_PID", "WATCHDOG_USEC", "MEMORY_PRESSURE_WATCH", "MEMORY_PRESSURE_WRITE"}

SESSION_ENV = ("CLAUDE_CODE_", "CLAUDECODE", "CLAUDE_PID")  # the calling session's own: a job outlives it


class JobError(Exception):
    pass


# ---------- records ----------

def home(state: Path) -> Path:
    h = Path(state) / "jobs"
    for d in DIRS:
        (h / d).mkdir(parents=True, exist_ok=True)
    return h


def _where(state: Path, jid: str) -> Path | None:
    h = home(state)
    for d in ("queued", "running", "done"):
        p = h / d / f"{jid}.json"
        if p.exists():
            return p
    return None


def get(state: Path, jid: str) -> dict | None:
    p = _where(state, jid)
    return State.read(p) if p else None


def _move(state: Path, job: dict, to: str) -> None:
    old = _where(state, job["id"])
    new = home(state) / to / f"{job['id']}.json"
    State.write(new, job)
    if old and old != new:
        old.unlink(missing_ok=True)


def listing(state: Path, where: str) -> list[dict]:
    out = [State.read(p) for p in (home(state) / where).glob("*.json")]
    return sorted((j for j in out if j), key=lambda j: (j.get("seq", 0), j["id"]))


def log_path(state: Path, jid: str) -> Path:
    return home(state) / "logs" / f"{jid}.log"


def enqueue(b, kind: str, args: dict, *, jid: str | None = None, retry: str | None = None, free: str | None = None,
            name: str = "", task: str | None = None, kick_now: bool = True) -> dict:
    """Write a job record, then make sure a worker runs. A fixed `jid` that exists already is not queued twice."""
    if kind not in RETRY:
        raise JobError(f"unknown job kind {kind!r}")
    if kind == "cmd" and not args.get("argv"):
        raise JobError("a command job needs a command")
    state = b.state
    if jid and _where(state, jid):
        return get(state, jid)
    jid = jid or f"j-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"
    job = {"id": jid, "kind": kind, "args": args, "name": name or kind, "at": now(), "seq": time.time_ns(),
           "state": "queued", "attempts": 0, "retry": retry or RETRY[kind], **({"free": free} if free else {}),
           **({"task": task} if task else {})}
    State.write(home(state) / "queued" / f"{jid}.json", job)
    if kick_now:
        job["started_by"] = kick(b)
    return job


def drop(state: Path, jid: str, why: str = "dropped by the owner") -> dict:
    p = home(state) / "queued" / f"{jid}.json"
    job = State.read(p)
    if job is None:
        raise JobError(f"{jid} is not queued")
    job.update(state="dropped", ended=now(), result={"why": why})
    _move(state, job, "done")
    return job


# ---------- sizes and memory ----------

def size(s: str) -> int:
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([KMGT]?)", s.strip().upper())
    if not m:
        raise JobError(f"not a size: {s!r}")
    return int(float(m.group(1)) * UNITS[m.group(2)])


def seconds(s: str) -> int:
    m = re.fullmatch(r"(\d+)(s|min|h)", s.strip())
    if not m:
        raise JobError(f"not a duration: {s!r}")
    return int(m.group(1)) * {"s": 1, "min": 60, "h": 3600}[m.group(2)]


def meminfo() -> dict[str, int]:
    """MemTotal and MemAvailable in bytes; empty where /proc/meminfo doesn't exist (the gate is then skipped)."""
    try:
        text = Path("/proc/meminfo").read_text()
    except OSError:
        return {}
    out = {}
    for line in text.splitlines():
        k, _, v = line.partition(":")
        if k in ("MemTotal", "MemAvailable"):
            out[k] = int(v.split()[0]) * 1024
    return out


# ---------- how jobs start: systemd (system or user) or a detached process ----------

def manager(cfg) -> str | None:
    """'system', 'user' or None (no systemd: detached processes)."""
    if cfg.systemd == "off" or not shutil.which("systemd-run"):
        return None
    if cfg.systemd in ("system", "user"):
        return cfg.systemd
    if os.geteuid() == 0:
        return "system" if Path("/run/systemd/system").is_dir() else None
    r = subprocess.run(["systemctl", "--user", "is-system-running"], capture_output=True, text=True)
    return "user" if r.stdout.strip() in ("running", "degraded", "starting") else None


def _unit(b, what: str) -> str:
    return "maind-" + re.sub(r"[^A-Za-z0-9_-]", "-", b.m.brain.name)[:40] + "-" + what


def _ctl(mode: str) -> list[str]:
    return ["systemctl"] + (["--user"] if mode == "user" else [])


def env_file(b) -> Path:
    """The caller's environment for units, in a 0600 file: values never go on a command line others can see."""
    p = home(b.state) / "env"
    lines = []
    for k, v in sorted({**os.environ, "PYTHONPATH": PKG}.items()):
        if k in DROP_ENV or k.startswith(SESSION_ENV) or "\n" in v or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k):
            continue
        lines.append(f'{k}="' + v.replace("\\", "\\\\").replace('"', '\\"') + '"')
    tmp = p.with_suffix(".tmp")
    tmp.touch(mode=0o600)
    os.chmod(tmp, 0o600)
    tmp.write_text("\n".join(lines) + "\n")
    tmp.replace(p)
    return p


def _env() -> dict:
    return {**os.environ, "PYTHONPATH": PKG}


def lock_path(b) -> Path:
    return Path(b.m.background.lock) if b.m.background.lock else home(b.state) / ".worker.lock"


def worker_running(b) -> bool:
    p = lock_path(b)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(f, fcntl.LOCK_UN)
    return False


def installed(b, mode: str | None) -> bool:
    if mode is None:
        return False
    r = subprocess.run([*_ctl(mode), "is-active", _unit(b, "jobs.path")], capture_output=True, text=True)
    return r.stdout.strip() == "active"


def kick(b) -> str:
    """Start a worker if jobs wait and none runs. Safe to call any time: a second worker finds the lock and exits."""
    if not listing(b.state, "queued"):
        return "nothing queued"
    if worker_running(b):
        return "the running worker takes it"
    mode = manager(b.m.background)
    if installed(b, mode):
        return "the queue's path unit starts the worker"
    argv = [sys.executable, "-m", "maind", "--brain", str(b.path), "_worker"]
    wlog = home(b.state) / "logs" / "worker.log"
    if mode:
        unit = _unit(b, f"worker-{secrets.token_hex(3)}")
        r = subprocess.run(["systemd-run", *(["--user"] if mode == "user" else []), "--unit", unit, "--collect", "--quiet",
                            "-p", f"EnvironmentFile={env_file(b)}", "-p", f"WorkingDirectory={b.path.parent.parent}",
                            "-p", f"StandardOutput=append:{wlog}", "-p", f"StandardError=append:{wlog}", *argv],
                           capture_output=True, text=True)
        if r.returncode == 0:
            return f"worker started ({mode} unit {unit})"
        # fall through: a manager that refuses (no user session, say) must not leave the queue standing
    with open(wlog, "a") as f:
        subprocess.Popen(argv, stdout=f, stderr=subprocess.STDOUT, start_new_session=True, env=_env())
    return "worker started (detached process)"


# ---------- the worker ----------

def work(b, *, wait_lock: bool = False, sleep=time.sleep) -> int:
    """Drain the queue one job at a time. Returns how many jobs ran; 0 at once if another worker holds the lock."""
    p = lock_path(b)
    p.parent.mkdir(parents=True, exist_ok=True)
    f = open(p, "a")
    try:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | (0 if wait_lock else fcntl.LOCK_NB))
        except BlockingIOError:
            return 0
        ran = 0
        while True:
            recover(b, sleep=sleep)
            queued = listing(b.state, "queued")
            if not queued:
                fcntl.flock(f, fcntl.LOCK_UN)  # let go, then look once more: a job queued meanwhile is not left behind
                if not listing(b.state, "queued"):
                    return ran
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return ran  # another worker took it
                continue
            if run_one(b, queued[0], sleep=sleep):
                ran += 1
    finally:
        f.close()


def _gate(b, job: dict, sleep) -> str | None:
    """Wait for free memory. None when the job may start; a reason when it can't ever (or was dropped meanwhile)."""
    cfg = b.m.background
    need = size(job.get("free") or cfg.min_free or cfg.memory_high)
    mem = meminfo()
    if not mem:
        return None
    if need > mem["MemTotal"]:
        return f"needs {need >> 20} MB free; the machine has {mem['MemTotal'] >> 20} MB in all"
    waited = False
    while meminfo().get("MemAvailable", need) < need:
        if not waited:
            job["waiting_for_memory"] = now()
            State.write(home(b.state) / "queued" / f"{job['id']}.json", job)
            waited = True
        sleep(POLL)
        if not (home(b.state) / "queued" / f"{job['id']}.json").exists():
            return "dropped while it waited"
    return None


def run_one(b, job: dict, sleep=time.sleep) -> bool:
    why = _gate(b, job, sleep)
    if why == "dropped while it waited":
        return False
    if why:
        job.update(state="failed", ended=now(), result={"why": why})
        _move(b.state, job, "done")
        return False
    mode = manager(b.m.background)
    job.update(state="running", started=now(), attempts=job.get("attempts", 0) + 1, worker_pid=os.getpid(),
               unit=_unit(b, job["id"]) if mode else None, manager=mode)
    job.pop("waiting_for_memory", None)
    _move(b.state, job, "running")
    end = _execute(b, job, mode)
    after = get(b.state, job["id"]) or job
    if job.get("memory_peak"):  # what it really used: the owner tunes [background] from this
        after["memory_peak"] = job["memory_peak"]
        State.write(_where(b.state, job["id"]) or home(b.state) / "running" / f"{job['id']}.json", after)
    if after["state"] == "running":  # the job never wrote its result: killed, over a cap, or crashed
        _interrupted(b, after, end)
    return True


def _execute(b, job: dict, mode: str | None) -> str:
    """Run `maind _job <id>`; returns how systemd says it ended ('success', 'oom-kill', 'timeout', ...)."""
    cfg = b.m.background
    argv = [sys.executable, "-m", "maind", "--brain", str(b.path), "_job", job["id"]]
    log = log_path(b.state, job["id"])
    if mode:
        r = subprocess.run(["systemd-run", *(["--user"] if mode == "user" else []), "--wait", "--collect",
                            "--unit", job["unit"], "-p", f"MemoryHigh={cfg.memory_high}", "-p", f"MemoryMax={cfg.memory_max}",
                            "-p", f"MemorySwapMax={cfg.swap_max}", "-p", f"RuntimeMaxSec={cfg.max_runtime}",
                            "-p", f"EnvironmentFile={env_file(b)}", "-p", f"WorkingDirectory={b.path.parent.parent}",
                            "-p", f"StandardOutput=append:{log}", "-p", f"StandardError=append:{log}", *argv],
                           capture_output=True, text=True)
        peak = re.search(r"Memory peak: (\S+)", r.stderr)
        if peak:
            job["memory_peak"] = peak.group(1)
        m = re.search(r"Finished with result: (\S+)", r.stderr)
        if m:
            return m.group(1)
        if r.returncode != 0 and "Finished" not in r.stderr:  # the unit never started
            with open(log, "a") as f:
                f.write(f"systemd-run refused: {r.stderr.strip()[-500:]}\n")
            return "not-started"
        return "success" if r.returncode == 0 else "exit-code"
    with open(log, "a") as f:
        proc = subprocess.Popen(argv, stdout=f, stderr=subprocess.STDOUT, start_new_session=True, env=_env())
        job["pid"] = proc.pid
        State.write(home(b.state) / "running" / f"{job['id']}.json", job)
        try:
            proc.wait(timeout=seconds(cfg.max_runtime))
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            return "timeout"
        try:
            os.killpg(proc.pid, signal.SIGKILL)  # nothing the job started outlives it
        except ProcessLookupError:
            pass
    return "success" if proc.returncode == 0 else "exit-code"


def _retry_ok(b, job: dict) -> str | None:
    """None when an interrupted job may run again; otherwise why not."""
    if job.get("retry") != "safe":
        return "interrupted; this kind never runs twice: check it before running it again"
    if job["attempts"] >= b.m.background.max_attempts:
        return f"interrupted {job['attempts']} times"
    if job["kind"] == "deliver":
        try:
            item, _ = State(b.state).approval(job["args"]["id"])
        except KeyError:
            return "its approval is gone"
        if item.get("kind") == "form":
            return "a form fill never runs twice: check the site before submitting again"
        d = (item.get("delivery") or {}).get("state")
        if d in ("sending", "sent"):
            return f"stopped while {d}: never resent; the mail tool's log says whether it left"
    return None


def _interrupted(b, job: dict, end: str) -> None:
    if end in ("oom-kill", "timeout"):
        why = {"oom-kill": f"over its memory cap ({b.m.background.memory_max})",
               "timeout": f"over its runtime cap ({b.m.background.max_runtime})"}[end]
        if end == "timeout" and job.get("memory_peak"):
            why += (f"; its memory peaked at {job['memory_peak']} (memory_high {b.m.background.memory_high} slows "
                    "a job above it, so a job that needs more crawls until its runtime cap)")
    else:
        why = _retry_ok(b, job)
    if why is None:
        job.update(state="queued", interrupted=now(), result={"why": f"interrupted ({end}); queued again"})
        _move(b.state, job, "queued")
        return
    job.update(state="failed", ended=now(), result={"why": why, "end": end})
    _move(b.state, job, "done")
    if job.get("kind") == "deliver" and job.get("args", {}).get("id"):  # the card shows it too
        st = State(b.state)
        try:
            item, p = st.approval(job["args"]["id"])
        except KeyError:
            return
        if (item.get("delivery") or {}).get("state") not in ("sent", "failed"):
            item["delivery"] = {**(item.get("delivery") or {}), "state": "failed", "at": now(), "output": why}
            State.write(p, item)


def _alive(job: dict) -> bool:
    if job.get("manager") and job.get("unit"):
        r = subprocess.run([*_ctl(job["manager"]), "is-active", job["unit"] + ".service"], capture_output=True, text=True)
        return r.stdout.strip() in ("active", "activating", "deactivating", "reloading")
    pid = job.get("pid")
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def recover(b, sleep=time.sleep) -> None:
    """Called while holding the lock: a job still `running` belonged to a worker that died. If its unit lives on,
    wait for it; then whatever the record says is the truth."""
    for job in listing(b.state, "running"):
        while _alive(job):
            sleep(5)
        cur = get(b.state, job["id"])
        if cur and cur["state"] == "running":
            _interrupted(b, cur, "worker-gone")


# ---------- inside the unit: do the job, write the result ----------

def run_job(b, jid: str) -> int:
    job = get(b.state, jid)
    if job is None or job["state"] != "running":
        print(f"{jid}: not running ({job and job['state']})")
        return 1
    print(f"--- {now()} {jid} {job['kind']} {job['name']} (attempt {job['attempts']})", flush=True)
    if job["kind"] == "cmd":
        proc = subprocess.run(job["args"]["argv"], cwd=job["args"].get("cwd") or None)
        rc = proc.returncode
    else:
        from .cli import main
        cmd, *keys = CLI[job["kind"]]
        try:
            rc = main(["--brain", str(b.path), cmd, *[str(job["args"][k]) for k in keys]])
        except SystemExit as e:
            rc = e.code if isinstance(e.code, int) else 1
        except Exception as e:  # noqa: BLE001  the record must say what happened
            print(f"{type(e).__name__}: {e}")
            rc = 1
    job = get(b.state, jid) or job
    job.update(state="done" if rc == 0 else "failed", ended=now(), result={"rc": rc})
    _move(b.state, job, "done")
    print(f"--- {now()} {jid} {job['state']} (rc {rc})", flush=True)
    return 0


# ---------- told once ----------

def untold(state: Path) -> list[dict]:
    return [j for j in listing(state, "done") if not j.get("told") and j.get("kind") != "tick"]


def mark_told(state: Path, jobs: list[dict]) -> None:
    for j in jobs:
        cur = get(state, j["id"])
        if cur:
            cur["told"] = now()
            State.write(home(state) / "done" / f"{j['id']}.json", cur)


# ---------- install: start the worker whenever the queue holds a file (also after a reboot) ----------

def units(b, mode: str) -> dict[str, str]:
    q = home(b.state) / "queued"
    wlog = home(b.state) / "logs" / "worker.log"
    service = (f"[Unit]\nDescription=maind background queue for {b.m.brain.name}\n\n[Service]\nType=oneshot\n"
               f"EnvironmentFile={env_file(b)}\nWorkingDirectory={b.path.parent.parent}\n"
               f"StandardOutput=append:{wlog}\nStandardError=append:{wlog}\n"
               f"ExecStart={sys.executable} -m maind --brain {b.path} _worker --wait-lock\n")
    path = (f"[Unit]\nDescription=start maind's worker for {b.m.brain.name} when a job is queued\n\n[Path]\n"
            f"PathExistsGlob={q}/*.json\nUnit={_unit(b, 'jobs.service')}\n\n"
            f"[Install]\nWantedBy={'paths.target' if mode == 'system' else 'default.target'}\n")
    return {_unit(b, "jobs.service"): service, _unit(b, "jobs.path"): path}


def unit_dir(mode: str) -> Path:
    return Path("/etc/systemd/system") if mode == "system" else Path.home() / ".config" / "systemd" / "user"


def install(b, mode: str) -> list[str]:
    d = unit_dir(mode)
    d.mkdir(parents=True, exist_ok=True)
    out = []
    for name, text in units(b, mode).items():
        (d / name).write_text(text)
        out.append(str(d / name))
    subprocess.run([*_ctl(mode), "daemon-reload"], check=True)
    subprocess.run([*_ctl(mode), "enable", "--now", _unit(b, "jobs.path")], check=True, capture_output=True)
    return out


def uninstall(b, mode: str) -> list[str]:
    subprocess.run([*_ctl(mode), "disable", "--now", _unit(b, "jobs.path")], capture_output=True)
    out = []
    for name in units(b, mode):
        p = unit_dir(mode) / name
        if p.exists():
            p.unlink()
            out.append(str(p))
    subprocess.run([*_ctl(mode), "daemon-reload"], capture_output=True)
    return out


def summary(job: dict) -> str:
    a = job.get("args") or {}
    what = " ".join(a["argv"])[:80] if job["kind"] == "cmd" else " ".join(f"{k}={v}" for k, v in a.items())
    return f"{job['id']}  {job['kind']:<7} {job.get('name', ''):<10} {what}"


def to_json(job: dict) -> str:
    return json.dumps(job, indent=1, ensure_ascii=False)
