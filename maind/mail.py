"""Mail a department owns: drafts from a clean reply become approvals; only the human's approval sends.

The draft file is written once, by this code, from the agent's gate-passed reply. Nothing edits it
afterwards: the send step passes the sha the checks printed, and the mail tool refuses a changed text.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from .models import Agent, EmailDraft
from .state import State, now

KIND = {"reply": "reply", "outreach": "new", "followup": "followup"}
SHA = re.compile(r"^sha: ([0-9a-f]{6,64})\s*$", re.M)


def _draft(e: EmailDraft) -> dict:
    return {"box": e.box, "kind": KIND[e.type], "from": e.sender, "to": e.to, "company": e.company,
            "subject": e.subject, "body": e.body, "thread": e.thread, "answers": e.answers}


def prepare(st: State, agent: Agent, run_id: str, emails: list[EmailDraft], origin: dict,
            tool: str | None = None) -> tuple[list[str], list[dict]]:
    """Write each draft, run the tool's checks. Passing drafts become approvals; failing ones are returned.
    `tool`: the mail door's command (v2); the agent's mail_tool otherwise."""
    tool = tool or agent.mail_tool
    folder = st.root / "mail"
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    proposals, refused = [], []
    for i, e in enumerate(emails):
        path = folder / f"{run_id}-{i}.json"
        path.write_text(json.dumps(_draft(e), indent=1, ensure_ascii=False))
        os.chmod(path, 0o600)
        try:
            p = subprocess.run([tool, "check", str(path)], capture_output=True, text=True, timeout=180)
            out, rc = (p.stdout + p.stderr)[-3000:], p.returncode
        except (OSError, subprocess.TimeoutExpired) as ex:
            out, rc = f"mail tool did not run: {type(ex).__name__}", 1
        m = SHA.search(out)
        if rc != 0 or not m:
            refused.append({"to": e.to, "type": e.type, "subject": e.subject, "checks": out.strip()[-1200:]})
            continue
        proposals.append(st.propose({
            "kind": "email", "doer": agent.name, "origin": origin, "run": run_id,
            "text": f"{e.type} to {e.to}: {e.subject}", "why": e.why,
            "email": e.model_dump(by_alias=True), "draft": str(path), "sha": m.group(1),
            "checks": out.strip()[-1200:], "tool": tool}))
    return proposals, refused


def start_delivery(st: State, aid: str, brain_path: Path) -> Path:
    """After the human approves: send in the background, one at a time. Returns the log path."""
    log = st.root / "mail" / f"{aid}.log"
    with open(log, "a") as f:
        subprocess.Popen([sys.executable, "-m", "maind", "--brain", str(brain_path), "_deliver", aid],
                         stdout=f, stderr=subprocess.STDOUT, start_new_session=True,
                         env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parent.parent)})
    return log


def deliver(st: State, aid: str) -> dict:
    """Send one approved email with the approved sha. Serialised by a lock so sends never overlap."""
    item, p = st.approval(aid)
    if item.get("kind") != "email" or item.get("status") != "approved":
        raise ValueError(f"{aid} is not an approved email")
    if (item.get("delivery") or {}).get("state") in ("sending", "sent"):
        return item["delivery"]
    with open(st.root / "mail" / ".send.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # waits for an earlier send (the tool paces 5-8 min per mailbox)
        item["delivery"] = {"state": "sending", "at": now()}
        State.write(p, item)
        try:
            r = subprocess.run([item["tool"], "send", f"{item['draft']}={item['sha']}"],
                               capture_output=True, text=True, timeout=1800)
            out, rc = (r.stdout + r.stderr)[-3000:], r.returncode
        except (OSError, subprocess.TimeoutExpired) as ex:
            out, rc = f"mail tool did not finish: {type(ex).__name__}", 1
        sent = rc == 0 and re.search(r"done: [1-9]\d* sent", out) is not None
        item["delivery"] = {"state": "sent" if sent else "failed", "at": now(), "output": out.strip()[-1500:]}
        State.write(p, item)
    return item["delivery"]
