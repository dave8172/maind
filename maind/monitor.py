"""The monitor (DESIGN §6, background work): one per brain, code, not a model. Each job has its own queue of steps;
the monitor watches the machine's memory and hands each job's queue its next step, one step per job at a time and
at most `parallel` steps in all. Every step runs in its own memory-capped unit.

A step is a record that moves queued/ -> running/ -> done/. The monitor (`maind _monitor`) holds the brain's lock,
picks the job that waited longest, waits for free memory, runs the step as `maind _step <id>` (in a transient
systemd unit when there is one), and exits when every queue is empty. `_step` does the work in-process and writes
the result; whatever the record says when the unit is gone is the truth, so a monitor that died can be replaced by
any other.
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
import threading
import time
from pathlib import Path

from .state import State, now

PKG = str(Path(__file__).resolve().parent.parent)
DIRS = ("queued", "running", "done", "logs")
# May a step interrupted by a crash or a reboot run again? Planning, agent steps and reviews may (each is a gated
# run that records its own outcome); a paused run's resume and an owner's command never run twice unseen.
RETRY = {"plan": "safe", "agent": "safe", "review": "safe", "deliver": "safe", "resume": "never", "cmd": "never"}
POLL = 20  # seconds between memory checks while a step waits
UNITS = {"": 1, "K": 1024, "M": 1024 ** 2, "G": 1024 ** 3, "T": 1024 ** 4}
DROP_ENV = {"INVOCATION_ID", "JOURNAL_STREAM", "SYSTEMD_EXEC_PID", "MANAGERPID", "NOTIFY_SOCKET", "LISTEN_PID",
            "LISTEN_FDS", "LISTEN_FDNAMES", "WATCHDOG_PID", "WATCHDOG_USEC", "MEMORY_PRESSURE_WATCH", "MEMORY_PRESSURE_WRITE"}
SESSION_ENV = ("CLAUDE_CODE_", "CLAUDECODE", "CLAUDE_PID")  # the calling session's own: a step outlives it
SENDS = "sends"  # the job of an approved send or a resumed run that belongs to no job


class QueueError(Exception):
    pass


# ---------- records ----------

def home(state: Path) -> Path:
    h = Path(state) / "queue"
    for d in DIRS:
        (h / d).mkdir(parents=True, exist_ok=True)
    return h


def _where(state: Path, sid: str) -> Path | None:
    h = home(state)
    for d in ("queued", "running", "done"):
        p = h / d / f"{sid}.json"
        if p.exists():
            return p
    return None


def get(state: Path, sid: str) -> dict | None:
    p = _where(state, sid)
    return State.read(p) if p else None


def _move(state: Path, step: dict, to: str) -> None:
    old = _where(state, step["id"])
    new = home(state) / to / f"{step['id']}.json"
    State.write(new, step)
    if old and old != new:
        old.unlink(missing_ok=True)


def listing(state: Path, where: str) -> list[dict]:
    out = [State.read(p) for p in (home(state) / where).glob("*.json")]
    return sorted((s for s in out if s), key=lambda s: (s.get("seq", 0), s["id"]))


def log_path(state: Path, sid: str) -> Path:
    return home(state) / "logs" / f"{sid}.log"


def enqueue(b, kind: str, args: dict, *, job: str, run: str | None = None, sid: str | None = None,
            retry: str | None = None, free: str | None = None, name: str = "", kick_now: bool = True) -> dict:
    """Put a step on its job's queue, then make sure a monitor runs. A fixed `sid` that exists is not queued twice.
    Only maind's own code and the owner's commands call this: an agent's reply has no way to queue anything."""
    if kind not in RETRY:
        raise QueueError(f"unknown step kind {kind!r}")
    if kind == "cmd" and not args.get("argv"):
        raise QueueError("a command step needs a command")
    if not job:
        raise QueueError("every step belongs to a job")
    state = b.state
    if sid and _where(state, sid):
        return get(state, sid)
    sid = sid or f"s-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"
    step = {"id": sid, "kind": kind, "job": job, "args": args, "name": name or kind, "at": now(), "seq": time.time_ns(),
            "state": "queued", "attempts": 0, "retry": retry or RETRY[kind], **({"free": free} if free else {}),
            **({"run": run} if run else {})}
    State.write(home(state) / "queued" / f"{sid}.json", step)
    if kick_now:
        step["started_by"] = kick(b)
    return step


def drop(state: Path, sid: str, why: str = "dropped by the owner") -> dict:
    p = home(state) / "queued" / f"{sid}.json"
    step = State.read(p)
    if step is None:
        raise QueueError(f"{sid} is not queued")
    step.update(state="dropped", ended=now(), result={"why": why})
    _move(state, step, "done")
    return step


# ---------- sizes and memory ----------

def size(s: str) -> int:
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([KMGT]?)", s.strip().upper())
    if not m:
        raise QueueError(f"not a size: {s!r}")
    return int(float(m.group(1)) * UNITS[m.group(2)])


def seconds(s: str) -> int:
    m = re.fullmatch(r"(\d+)(s|min|h)", s.strip())
    if not m:
        raise QueueError(f"not a duration: {s!r}")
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


# ---------- how steps start: systemd (system or user) or a detached process ----------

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


def hardening(b) -> list[str]:
    """systemd properties that keep a step to what it needs (opt-in, `[background] harden`): the system read-only
    except the brain's state, its sections' folders, Claude Code's own folders and /tmp; no new privileges; no
    devices. No PrivateTmp: runs keep their views under the state folder, but tools may pass paths in /tmp."""
    if not b.m.background.harden:
        return []
    paths = {str(Path(b.state).resolve()), "/tmp", str(Path.home() / ".claude"), str(Path.home() / ".cache"),
             str(Path.home() / ".claude.json")}
    for sec in b.m.section:
        root = Path(sec.root).resolve()
        paths.add(str(root if root.is_dir() else root.parent))
    props = ["ProtectSystem=strict", "NoNewPrivileges=yes", "PrivateDevices=yes", "ProtectKernelTunables=yes",
             "ProtectControlGroups=yes", "RestrictSUIDSGID=yes",
             "ReadWritePaths=" + " ".join(f"-{p}" for p in sorted(paths))]
    return [x for p in props for x in ("-p", p)]


def lock_path(b) -> Path:
    return Path(b.m.background.lock) if b.m.background.lock else home(b.state) / ".monitor.lock"


def monitor_running(b) -> bool:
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
    r = subprocess.run([*_ctl(mode), "is-active", _unit(b, "queue.path")], capture_output=True, text=True)
    return r.stdout.strip() == "active"


def kick(b) -> str:
    """Start a monitor if steps wait and none runs. Safe to call any time: a second one finds the lock and exits."""
    if not listing(b.state, "queued"):
        return "nothing queued"
    if monitor_running(b):
        return "the running monitor takes it"
    mode = manager(b.m.background)
    if installed(b, mode):
        return "the queue's path unit starts the monitor"
    argv = [sys.executable, "-m", "maind", "--brain", str(b.path), "_monitor"]
    mlog = home(b.state) / "logs" / "monitor.log"
    if mode:
        unit = _unit(b, f"monitor-{secrets.token_hex(3)}")
        r = subprocess.run(["systemd-run", *(["--user"] if mode == "user" else []), "--unit", unit, "--collect", "--quiet",
                            "-p", f"EnvironmentFile={env_file(b)}", "-p", f"WorkingDirectory={b.path.parent.parent}",
                            "-p", f"StandardOutput=append:{mlog}", "-p", f"StandardError=append:{mlog}", *argv],
                           capture_output=True, text=True)
        if r.returncode == 0:
            return f"monitor started ({mode} unit {unit})"
        # fall through: a manager that refuses (no user session, say) must not leave the queue standing
    with open(mlog, "a") as f:
        subprocess.Popen(argv, stdout=f, stderr=subprocess.STDOUT, start_new_session=True, env=_env())
    return "monitor started (detached process)"


# ---------- the monitor ----------

def ready(state: Path) -> list[dict]:
    """Each job's next step: the oldest queued step of every job with no step running."""
    running = {s["job"] for s in listing(state, "running")}
    first: dict[str, dict] = {}
    for s in listing(state, "queued"):
        if s["job"] not in running and s["job"] not in first:
            first[s["job"]] = s
    return list(first.values())


def _need(b, step: dict) -> int:
    cfg = b.m.background
    return size(step.get("free") or cfg.min_free or cfg.memory_high)


def work(b, *, wait_lock: bool = False, sleep=time.sleep) -> int:
    """Hand each job's queue its next step until every queue is empty. Returns how many steps ran; 0 at once if
    another monitor holds the lock. Fair between jobs: the job whose last step started longest ago goes first."""
    p = lock_path(b)
    p.parent.mkdir(parents=True, exist_ok=True)
    f = open(p, "a")
    try:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | (0 if wait_lock else fcntl.LOCK_NB))
        except BlockingIOError:
            return 0
        ran, last, threads = 0, {}, {}
        parallel = max(1, b.m.background.parallel)
        while True:
            for sid, t in list(threads.items()):
                if not t.is_alive():
                    threads.pop(sid)
            recover(b, sleep=sleep, skip=set(threads))
            cand = sorted(ready(b.state), key=lambda s: (last.get(s["job"], 0), s["seq"]))
            if not cand or len(threads) >= parallel:
                if threads:
                    time.sleep(0.2)
                    continue
                fcntl.flock(f, fcntl.LOCK_UN)  # let go, then look once more: a step queued meanwhile is not left behind
                if not listing(b.state, "queued"):
                    return ran
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return ran  # another monitor took it
                continue
            step = cand[0]
            why = _gate(b, step, sleep, others_running=bool(threads))
            if why in ("wait", "dropped while it waited"):
                continue  # memory is short while other steps run: look again once they move
            if why:
                step.update(state="failed", ended=now(), result={"why": why})
                _move(b.state, step, "done")
                continue
            last[step["job"]] = time.monotonic()
            ran += 1
            if parallel == 1:
                run_one(b, step, sleep=sleep)
            else:
                _claim(b, step)
                t = threading.Thread(target=run_one, args=(b, step), kwargs={"sleep": sleep, "claimed": True}, daemon=True)
                threads[step["id"]] = t
                t.start()
    finally:
        f.close()


def _gate(b, step: dict, sleep, others_running: bool = False) -> str | None:
    """Wait for free memory. None when the step may start; 'wait' to look again (other steps hold the memory); a
    reason when it can't ever (or was dropped meanwhile)."""
    need = _need(b, step)
    mem = meminfo()
    if not mem:
        return None
    if need > mem["MemTotal"]:
        return f"needs {need >> 20} MB free; the machine has {mem['MemTotal'] >> 20} MB in all"
    waited = False
    while meminfo().get("MemAvailable", need) < need:
        if not waited:
            step["waiting_for_memory"] = now()
            State.write(home(b.state) / "queued" / f"{step['id']}.json", step)
            waited = True
        sleep(POLL)
        if not (home(b.state) / "queued" / f"{step['id']}.json").exists():
            return "dropped while it waited"
        if others_running:
            return "wait"
    return None


def _claim(b, step: dict) -> None:
    mode = manager(b.m.background)
    step.update(state="running", started=now(), attempts=step.get("attempts", 0) + 1, monitor_pid=os.getpid(),
                unit=_unit(b, step["id"]) if mode else None, manager=mode)
    step.pop("waiting_for_memory", None)
    _move(b.state, step, "running")


def run_one(b, step: dict, sleep=time.sleep, claimed: bool = False) -> bool:
    if not claimed:
        _claim(b, step)
    end = _execute(b, step, step.get("manager"))
    after = get(b.state, step["id"]) or step
    if step.get("memory_peak"):  # what it really used: the owner tunes [background] from this
        after["memory_peak"] = step["memory_peak"]
        State.write(_where(b.state, step["id"]) or home(b.state) / "running" / f"{step['id']}.json", after)
    if after["state"] == "running":  # the step never wrote its result: killed, over a cap, or crashed
        _interrupted(b, after, end)
    return True


def _execute(b, step: dict, mode: str | None) -> str:
    """Run `maind _step <id>`; returns how systemd says it ended ('success', 'oom-kill', 'timeout', ...)."""
    cfg = b.m.background
    argv = [sys.executable, "-m", "maind", "--brain", str(b.path), "_step", step["id"]]
    log = log_path(b.state, step["id"])
    if mode:
        r = subprocess.run(["systemd-run", *(["--user"] if mode == "user" else []), "--wait", "--collect",
                            "--unit", step["unit"], "-p", f"MemoryHigh={cfg.memory_high}", "-p", f"MemoryMax={cfg.memory_max}",
                            "-p", f"MemorySwapMax={cfg.swap_max}", "-p", f"RuntimeMaxSec={cfg.max_runtime}",
                            *hardening(b),
                            "-p", f"EnvironmentFile={env_file(b)}", "-p", f"WorkingDirectory={b.path.parent.parent}",
                            "-p", f"StandardOutput=append:{log}", "-p", f"StandardError=append:{log}", *argv],
                           capture_output=True, text=True)
        peak = re.search(r"Memory peak: (\S+)", r.stderr)
        if peak:
            step["memory_peak"] = peak.group(1)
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
        step["pid"] = proc.pid
        cur = get(b.state, step["id"])
        if cur and cur["state"] == "running":
            cur["pid"] = proc.pid
            State.write(home(b.state) / "running" / f"{step['id']}.json", cur)
        try:
            proc.wait(timeout=seconds(cfg.max_runtime))
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            return "timeout"
        try:
            os.killpg(proc.pid, signal.SIGKILL)  # nothing the step started outlives it
        except ProcessLookupError:
            pass
    return "success" if proc.returncode == 0 else "exit-code"


def _retry_ok(b, step: dict) -> str | None:
    """None when an interrupted step may run again; otherwise why not."""
    if step.get("retry") != "safe":
        return "interrupted; this kind never runs twice: check it before running it again"
    if step["attempts"] >= b.m.background.max_attempts:
        return f"interrupted {step['attempts']} times"
    if step["kind"] == "deliver":
        try:
            item, _ = State(b.state).approval(step["args"]["id"])
        except KeyError:
            return "its approval is gone"
        if item.get("kind") == "form":
            return "a form fill never runs twice: check the site before submitting again"
        d = (item.get("delivery") or {}).get("state")
        if d in ("sending", "sent"):
            return f"stopped while {d}: never resent; the mail tool's log says whether it left"
    return None


def _interrupted(b, step: dict, end: str) -> None:
    if end in ("oom-kill", "timeout"):
        why = {"oom-kill": f"over its memory cap ({b.m.background.memory_max})",
               "timeout": f"over its runtime cap ({b.m.background.max_runtime})"}[end]
        if end == "timeout" and step.get("memory_peak"):
            why += (f"; its memory peaked at {step['memory_peak']} (memory_high {b.m.background.memory_high} slows "
                    "a step above it, so a step that needs more crawls until its runtime cap)")
    else:
        why = _retry_ok(b, step)
    if why is None:
        step.update(state="queued", interrupted=now(), result={"why": f"interrupted ({end}); queued again"})
        _move(b.state, step, "queued")
        return
    step.update(state="failed", ended=now(), result={"why": why, "end": end})
    _move(b.state, step, "done")
    if step.get("kind") == "deliver" and step.get("args", {}).get("id"):  # the card shows it too
        st = State(b.state)
        try:
            item, p = st.approval(step["args"]["id"])
        except KeyError:
            item = None
        if item and (item.get("delivery") or {}).get("state") not in ("sent", "failed"):
            item["delivery"] = {**(item.get("delivery") or {}), "state": "failed", "at": now(), "output": why}
            State.write(p, item)
    from . import jobs
    jobs.after_step(b, step)  # a job's run hears about its failed step (and goes on, or finishes)


def _alive(step: dict) -> bool:
    if step.get("manager") and step.get("unit"):
        r = subprocess.run([*_ctl(step["manager"]), "is-active", step["unit"] + ".service"], capture_output=True, text=True)
        return r.stdout.strip() in ("active", "activating", "deactivating", "reloading")
    pid = step.get("pid")
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def recover(b, sleep=time.sleep, skip: set[str] = frozenset()) -> None:
    """Called while holding the lock: a step still `running` (and not one this monitor runs) belonged to a monitor
    that died. If its unit lives on, wait for it; then whatever the record says is the truth."""
    for step in listing(b.state, "running"):
        if step["id"] in skip:
            continue
        while _alive(step):
            sleep(5)
        cur = get(b.state, step["id"])
        if cur and cur["state"] == "running":
            _interrupted(b, cur, "monitor-gone")


# ---------- inside the unit: do the step, write the result ----------

def run_step(b, sid: str) -> int:
    step = get(b.state, sid)
    if step is None or step["state"] != "running":
        print(f"{sid}: not running ({step and step['state']})")
        return 1
    print(f"--- {now()} {sid} {step['kind']} job={step['job']} (attempt {step['attempts']})", flush=True)
    try:
        rc = _do(b, step)
    except SystemExit as e:
        rc = e.code if isinstance(e.code, int) else 1
    except Exception as e:  # noqa: BLE001  the record must say what happened
        print(f"{type(e).__name__}: {e}")
        rc = 1
    step = get(b.state, sid) or step
    step.update(state="done" if rc == 0 else "failed", ended=now(), result={**(step.get("result") or {}), "rc": rc})
    _move(b.state, step, "done")
    print(f"--- {now()} {sid} {step['state']} (rc {rc})", flush=True)
    from . import jobs
    jobs.after_step(b, step)
    return 0


def _do(b, step: dict) -> int:
    kind, a = step["kind"], step["args"]
    if kind == "cmd":
        return subprocess.run(a["argv"], cwd=a.get("cwd") or None).returncode
    if kind == "deliver":
        from .cli import main
        return main(["--brain", str(b.path), "_deliver", str(a["id"])])
    if kind == "resume":
        from .cli import main
        return main(["--brain", str(b.path), "_resume", str(a["run"])])
    from . import jobs
    if kind == "plan":
        print(jobs.line(jobs.plan_step(b, step["job"], step["run"])))
    elif kind == "agent":
        print(json.dumps(jobs.agent_step(b, step["job"], step["run"], int(a["n"])), ensure_ascii=False)[:2000])
    elif kind == "review":
        print(jobs.review_step(b, step["job"], step["run"]))
    return 0


# ---------- told once ----------

def untold(state: Path) -> list[dict]:
    """Finished steps the owner hasn't heard about. A job run's own planning, agent and review steps are told
    through the run, so these are sends, resumes and commands."""
    return [s for s in listing(state, "done") if not s.get("told") and s.get("kind") in ("deliver", "resume", "cmd")]


def mark_told(state: Path, steps: list[dict]) -> None:
    for s in steps:
        cur = get(state, s["id"])
        if cur:
            cur["told"] = now()
            State.write(home(state) / "done" / f"{s['id']}.json", cur)


# ---------- install: start the monitor whenever a queue holds a step (also after a reboot) ----------

def units(b, mode: str) -> dict[str, str]:
    q = home(b.state) / "queued"
    mlog = home(b.state) / "logs" / "monitor.log"
    service = (f"[Unit]\nDescription=maind's monitor for {b.m.brain.name}\n\n[Service]\nType=oneshot\n"
               f"EnvironmentFile={env_file(b)}\nWorkingDirectory={b.path.parent.parent}\n"
               f"StandardOutput=append:{mlog}\nStandardError=append:{mlog}\n"
               f"ExecStart={sys.executable} -m maind --brain {b.path} _monitor --wait-lock\n")
    path = (f"[Unit]\nDescription=start maind's monitor for {b.m.brain.name} when a step is queued\n\n[Path]\n"
            f"PathExistsGlob={q}/*.json\nUnit={_unit(b, 'queue.service')}\n\n"
            f"[Install]\nWantedBy={'paths.target' if mode == 'system' else 'default.target'}\n")
    return {_unit(b, "queue.service"): service, _unit(b, "queue.path"): path}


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
    subprocess.run([*_ctl(mode), "enable", "--now", _unit(b, "queue.path")], check=True, capture_output=True)
    return out


def uninstall(b, mode: str) -> list[str]:
    subprocess.run([*_ctl(mode), "disable", "--now", _unit(b, "queue.path")], capture_output=True)
    out = []
    for name in units(b, mode):
        p = unit_dir(mode) / name
        if p.exists():
            p.unlink()
            out.append(str(p))
    subprocess.run([*_ctl(mode), "daemon-reload"], capture_output=True)
    return out


def summary(step: dict) -> str:
    a = step.get("args") or {}
    what = " ".join(a["argv"])[:80] if step["kind"] == "cmd" else " ".join(f"{k}={v}" for k, v in a.items())
    return f"{step['id']}  {step['job']:<18} {step['kind']:<7} {what}"


def to_json(step: dict) -> str:
    return json.dumps(step, indent=1, ensure_ascii=False)
