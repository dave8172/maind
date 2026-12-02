"""Doors and paused runs (DESIGN §3 "Doors and paused runs".

A door is code that acts outward. On the pydantic runner each door its agent owns is a tool. `DoorGate` scans the
call's arguments with the gate's rules and raises Pydantic AI's `ApprovalRequired`, so the run ends with
`DeferredToolRequests` and is saved paused (`<state>/paused/<run>.json`), one approval card per door call. The
human's decision resumes it: `ToolApproved(override_args=<the payload the card showed>)` or `ToolDenied`. The door
re-checks authority itself before its command runs (approval exists, given by the human, same payload sha, not
expired, key not used before): Pydantic AI's approval "isn't an authorization boundary".
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shlex
import subprocess
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pydantic import Field

from . import __version__
from .models import Door, EmailDraft, FormDraft, Strict
from .scan import scan_obj
from .state import State, now

APPROVAL_TTL = timedelta(days=7)  # a decision older than this no longer opens a door
DOOR_TIMEOUT = 600  # seconds a door's command may take


class DoorRefused(Exception):
    pass


class PostPayload(Strict):
    text: str = Field(max_length=6000, description="post: the exact text; mcp: the call's arguments as a JSON object")
    why: str = Field(max_length=300, description="one line for the human: why this, now")


PAYLOADS = {"mail": EmailDraft, "form": FormDraft, "post": PostPayload, "mcp": PostPayload}
# Mail and form doors are reached from the reply on both runners: the mail tool's checks run and the form is re-read
# before the card, so the owner approves a checked payload. Post and MCP doors are reached from inside a pydantic run.
IN_RUN = {"post", "mcp"}


def payload_sha(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def tool_name(door: Door) -> str:
    return "door_" + door.name.replace("-", "_")


def charter_sha(b, agent) -> str:
    return hashlib.sha256(b.charter_path(agent).read_bytes()).hexdigest()


@contextmanager
def _locked(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def _log(folder: Path, row: dict) -> None:
    with open(folder / "log.jsonl", "a") as f:
        f.write(json.dumps({"at": now(), **row}, ensure_ascii=False) + "\n")


# ---------- the door: checks authority itself, runs once ----------

def _authority(st: State, door: Door, aid, sha: str) -> str | None:
    """Why this call may not run, or None. Reads the approval itself: never trusts its caller."""
    try:
        item, _ = st.approval(aid)
    except KeyError:
        return f"no approval {aid}"
    if item.get("kind") != "door" or item.get("door") != door.name:
        return f"{aid} is not an approval for door {door.name}"
    if item.get("status") != "approved":
        return f"{aid} is {item.get('status')}, not approved"
    if item.get("decided_by") != "human":
        return f"{aid} was not approved by the human"
    if item.get("sha") != sha:
        return f"the payload differs from what {aid} approved"
    decided = datetime.fromisoformat(item["decided_at"].replace("Z", "+00:00"))
    if datetime.now(timezone.utc) - decided > APPROVAL_TTL:
        return f"{aid} was approved more than {APPROVAL_TTL.days} days ago; it has expired"
    return None


def run_door(state: Path, door: Door, aid, payload: dict) -> str:
    """Run one door call: authority checked, idempotency key claimed, command run with the payload on stdin, logged.

    One call at a time per door (a lock). The key is claimed before the command runs, so a call runs at most once.
    """
    st = State(Path(state))
    folder = st.root / "doors" / door.name
    sha = payload_sha(payload)
    key = f"{aid}:{sha}"
    with _locked(folder / ".lock"):
        used = folder / "used" / f"{aid}.{sha}"
        why = _authority(st, door, aid, sha) or (f"key {key} has already run" if used.exists() else None)
        if why:
            _log(folder, {"approval": aid, "sha": sha, "outcome": "refused", "why": why})
            raise DoorRefused(why)
        used.parent.mkdir(parents=True, exist_ok=True)
        used.write_text(now())
        stdin = json.dumps({"door": door.name, "approval": aid, "key": key, "sha": sha, "payload": payload}, ensure_ascii=False)
        try:
            p = subprocess.run(shlex.split(door.command), input=stdin, capture_output=True, text=True, timeout=DOOR_TIMEOUT)
            out, rc = (p.stdout + p.stderr)[-2000:], p.returncode
        except (OSError, subprocess.TimeoutExpired) as e:
            out, rc = f"door command did not finish: {type(e).__name__}", -1
        outcome = "done" if rc == 0 else "failed"
        _log(folder, {"approval": aid, "sha": sha, "key": key, "outcome": outcome, "rc": rc, "output": out[-500:]})
    return f"door {door.name}: {outcome} (exit {rc})\n{out[-1000:]}".rstrip()


# ---------- inside a pydantic run: one tool per door, and the gate ----------

def toolset(doors: list[Door]):
    from pydantic_ai import FunctionToolset, RunContext
    ts = FunctionToolset()

    def tool(door: Door):
        def call(ctx, payload):  # runs only on resume, with the approved payload: DoorGate defers every first call
            meta = ctx.tool_call_metadata or {}
            try:
                return run_door(ctx.deps.state, door, meta.get("approval"), payload.model_dump(mode="json", by_alias=True))
            except DoorRefused as e:
                return f"door {door.name} refused: {e}"
        call.__annotations__ = {"ctx": RunContext, "payload": PAYLOADS[door.kind], "return": str}
        return call
    for d in doors:
        ts.add_function(tool(d), takes_ctx=True, name=tool_name(d),
                        description=f"Door {d.name} ({d.kind}): asks the human to approve this exact payload. Nothing "
                                    "happens until they do; the run pauses and you get the outcome when it resumes.")
    return ts


def gate(names: set[str]):
    """DoorGate: every door call is scanned with the reply gate's rules, then waits for the human."""
    from pydantic_ai import ApprovalRequired
    from pydantic_ai.capabilities import AbstractCapability

    @dataclass
    class DoorGate(AbstractCapability):
        async def wrap_tool_execute(self, ctx, *, call, tool_def, args, handler):
            if tool_def.name not in names or ctx.tool_call_approved:
                return await handler(args)  # an approved call carries the payload the human saw (override_args)
            from pydantic_core import to_jsonable_python
            hits = scan_obj(to_jsonable_python(args, by_alias=True), f"door {tool_def.name}")
            if hits:
                with open(ctx.deps.run_dir / "door_hits.jsonl", "a") as f:
                    f.writelines(json.dumps(h.dict(), ensure_ascii=False) + "\n" for h in hits)
            raise ApprovalRequired({"hits": [h.rule for h in hits]})
    return DoorGate()


# ---------- pausing and resuming ----------

def _paused_file(st: State, run_id: str) -> Path:
    return st.root / "paused" / f"{run_id}.json"


def pause(st: State, b, agent, run_id: str, origin: dict, task: str, paused: dict, model_ref: str, spent: float) -> dict:
    """Save a clean paused run and make one approval card per door call. Returns what the run report adds."""
    doors = {tool_name(d): d for d in b.m.door if d.owner == agent.name}
    approvals = {}
    for c in paused["calls"]:
        d = doors[c["tool"]]
        aid = st.propose({"kind": "door", "doer": agent.name, "door": d.name, "door_kind": d.kind, "origin": origin,
                          "run": run_id, "tool_call_id": c["tool_call_id"], "payload": c["payload"],
                          "sha": payload_sha(c["payload"]), "text": f"door {d.name} ({d.kind}) for {agent.name}",
                          "why": str(c["payload"].get("why", ""))[:300]})
        approvals[aid] = c["tool_call_id"]
    State.write(_paused_file(st, run_id), {
        "run": run_id, "agent": agent.name, "status": "paused", "at": now(), "origin": origin, "task": task,
        "conversation": paused["conversation"], "approvals": approvals, "spent_usd": spent,
        "charter_sha": charter_sha(b, agent), "model": model_ref, "agent_model": agent.model, "maind_version": __version__})
    return {"paused": run_id, "proposals": list(approvals)}


def waiting(st: State, run_id: str) -> list[str]:
    """The paused run's approvals still pending."""
    p = State.read(_paused_file(st, run_id), {})
    return [aid for aid in p.get("approvals", {}) if st.approval(aid)[0]["status"] == "pending"]


def resume(b, run_id: str, *, model=None, judge_on: bool = True) -> dict:
    """Resume a paused run once every card it waits on is decided. Refused if the charter or the model changed."""
    from pydantic_ai import DeferredToolResults, ToolApproved, ToolDenied

    from . import pyrunner
    from .runner import Refused, run
    st = State(b.state)
    pf = _paused_file(st, run_id)
    with _locked(st.root / "paused" / ".lock"):  # claimed once: a second resume finds it no longer paused
        p = State.read(pf)
        if p is None:
            raise Refused(f"no paused run {run_id}")
        if p["status"] != "paused":
            raise Refused(f"run {run_id} is {p['status']}, not paused")
        agent = b.agent(p["agent"])
        if charter_sha(b, agent) != p["charter_sha"]:
            raise Refused(f"{agent.name}'s charter changed since run {run_id} paused; run the task again")
        if agent.model != p["agent_model"] or (model is not None and pyrunner.model_ref(agent, model) != p["model"]):
            raise Refused(f"{agent.name}'s model changed since run {run_id} paused; run the task again")
        if waiting(st, run_id):
            raise Refused(f"run {run_id} still waits on {', '.join(waiting(st, run_id))}")
        p["status"] = "resuming"
        State.write(pf, p)
    results = DeferredToolResults()
    for aid, tcid in p["approvals"].items():
        item, _ = st.approval(aid)
        if item["status"] == "approved":
            results.approvals[tcid] = ToolApproved(override_args={"payload": item["payload"]})
            results.metadata[tcid] = {"approval": aid}
        else:
            results.approvals[tcid] = ToolDenied(f"The human declined this{': ' + item['note'] if item.get('note') else '.'}")
    resume_with = {"run": run_id, "conversation": p["conversation"], "results": results, "spent_usd": p["spent_usd"]}
    try:
        report = run(b, agent.name, p["task"], p["origin"], judge_on=judge_on,
                     model=model if model is not None else p["model"], resume=resume_with)
    except Refused:
        p["status"] = "paused"  # nothing ran: it can be resumed once the reason is fixed
        State.write(pf, p)
        raise
    p.update(status="resumed", resumed_as=report["run"], outcome=report.get("outcome"), resumed_at=now())
    State.write(pf, p)
    return report


def after_decision(st: State, b, item: dict) -> str:
    """After the human decides a door card: resume in the background once nothing else in that run waits."""
    left = waiting(st, item["run"])
    if left:
        return f"run {item['run']} resumes once these are decided too: {', '.join(left)}"
    log = st.root / "paused" / f"{item['run']}.log"
    with open(log, "a") as f:
        subprocess.Popen([sys.executable, "-m", "maind", "--brain", str(b.path), "_resume", item["run"]],
                         stdout=f, stderr=subprocess.STDOUT, start_new_session=True,
                         env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parent.parent)})
    return f"resuming run {item['run']} in the background · log: {log}"
