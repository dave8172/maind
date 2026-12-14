"""State that lives outside the brain: agent health, runs, quarantine, approvals, inbox."""
from __future__ import annotations

import fcntl
import json
import os
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_id(prefix: str) -> str:
    return f"{prefix}-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"


class State:
    def __init__(self, root: Path):
        self.root = root
        for d in ("runs", "quarantine", "approvals/pending", "approvals/done", "inbox"):
            (root / d).mkdir(parents=True, exist_ok=True)
        os.chmod(root, 0o700)

    # ---- json helpers ----
    @staticmethod
    def read(p: Path, default=None):
        try:
            return json.loads(p.read_text())
        except FileNotFoundError:
            return default

    @staticmethod
    def write(p: Path, data) -> None:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False))
        tmp.replace(p)

    # ---- agent health ----
    @property
    def agents_file(self) -> Path:
        return self.root / "agents.json"

    def health(self, agent: str) -> dict:
        return self.read(self.agents_file, {}).get(agent, {"state": "clean"})

    def set_health(self, agent: str, state: str, why: str = "", run: str | None = None) -> None:
        all_ = self.read(self.agents_file, {})
        all_[agent] = {"state": state, "why": why, "run": run, "at": now()}
        self.write(self.agents_file, all_)

    def all_health(self) -> dict:
        return self.read(self.agents_file, {})

    # ---- quarantine ----
    def quarantine(self, item: dict) -> str:
        qid = new_id("q")
        item = {"id": qid, "at": now(), "status": "held", **item}
        self.write(self.root / "quarantine" / f"{qid}.json", item)
        return qid

    def held(self, agent: str | None = None) -> list[dict]:
        out = []
        for p in sorted((self.root / "quarantine").glob("q-*.json")):
            it = self.read(p)
            if it and it.get("status") == "held" and (agent is None or it.get("agent") == agent):
                out.append(it)
        return out

    def q_get(self, qid: str) -> dict:
        it = self.read(self.root / "quarantine" / f"{qid}.json")
        if it is None:
            raise KeyError(f"no quarantine item {qid}")
        return it

    def q_set(self, item: dict) -> None:
        self.write(self.root / "quarantine" / f"{item['id']}.json", item)

    # ---- approvals ----
    def propose(self, item: dict) -> str:
        """A card for the human. "Never ask again": the same proposal the human declined that way before is
        recorded as declined at once, citing the earlier decision, and never shown. A plain decline doesn't block it,
        and nor does a decline that doesn't say (`never` missing: a card from before 0.3.1, or a note asking for a fix)."""
        aid = new_id("a")
        item = {"id": aid, "at": now(), "status": "pending", **item}
        before = self._declined_match(item)
        if before:
            item.update(status="declined", decided_at=now(), decided_by="rule:declined-before",
                        note=f"the same proposal was declined as {before['id']}" + (f": {before['note']}" if before.get("note") else ""))
            self.write(self.root / "approvals" / "done" / f"{aid}.json", item)
            return aid
        self.write(self.root / "approvals" / "pending" / f"{aid}.json", item)
        return aid

    @staticmethod
    def _same(text) -> str:
        return " ".join(str(text or "").lower().split())

    @classmethod
    def _key(cls, item: dict) -> tuple:
        """What makes two proposals "the same". An email's card line is only its recipient and subject, which every
        redraft and every later reply in a thread share, so an email is the same only with the same body too."""
        key = (item.get("kind"), cls._same(item.get("text")))
        if item.get("kind") == "email":
            key += (cls._same((item.get("email") or {}).get("body")),)
        return key

    def _declined_match(self, item: dict) -> dict | None:
        if item.get("kind") == "door" or not self._same(item.get("text")):
            return None  # a door call is one run's request; its decline goes back to that run
        key = self._key(item)
        for d in self.declined():
            if self._key(d) == key:
                return d
        return None

    def declined(self, agent: str | None = None) -> list[dict]:
        """The human's "never ask again" declines (not repeats maind dropped), oldest first; with agent, those it
        drafted or would do."""
        out = []
        for p in sorted((self.root / "approvals" / "done").glob("a-*.json")):
            it = self.read(p)
            if not it or it.get("status") != "declined" or it.get("kind") == "door" or it.get("decided_by") != "human":
                continue
            if not it.get("never", False):  # only "Never ask again" blocks; "Decline" (or a decline that doesn't say) is this one only
                continue
            if agent and agent not in (it.get("doer"), (it.get("origin") or {}).get("from")):
                continue
            out.append(it)
        return out

    def pending(self) -> list[dict]:
        return [self.read(p) for p in sorted((self.root / "approvals" / "pending").glob("a-*.json"))]

    def mail(self, hours: int = 24, untold: bool = False) -> dict:
        """Approved emails by delivery state. untold: only outcomes not yet reported to the human."""
        cutoff = time.time() - hours * 3600
        out = {"queued": [], "sending": [], "sent": [], "failed": [], "stuck": []}
        for p in sorted((self.root / "approvals" / "done").glob("a-*.json")):
            it = self.read(p)
            if not it or it.get("kind") != "email" or it.get("status") != "approved":
                continue
            d = it.get("delivery") or {}
            state = d.get("state", "queued")
            at = datetime.fromisoformat((d.get("at") or it.get("decided_at") or it["at"]).replace("Z", "+00:00")).timestamp()
            if state in ("queued", "sending") and time.time() - at > 3 * 3600:
                state = "stuck"  # its sender process is gone (a restart?): check the mail tool's log before resending
            if untold and state in ("sent", "failed", "stuck") and d.get("told"):
                continue
            if not untold and state == "sent" and at < cutoff:
                continue
            out[state].append(it)
        return out

    def mark_told(self, items: list[dict]) -> None:
        """Remember that these outcomes were reported, so a later brief doesn't repeat them."""
        for it in items:
            cur, p = self.approval(it["id"])
            cur.setdefault("delivery", {})["told"] = now()
            self.write(p, cur)

    def refuse_delivery(self, aid: str, why: str) -> dict:
        """Record that an approved email won't go (its standing rule no longer covers it); `maind brief` tells it."""
        item, p = self.approval(aid)
        item["delivery"] = {"state": "failed", "at": now(), "output": why}
        self.write(p, item)
        return item["delivery"]

    def approval(self, aid: str) -> tuple[dict, Path]:
        for sub in ("pending", "done"):
            p = self.root / "approvals" / sub / f"{aid}.json"
            if p.exists():
                return self.read(p), p
        raise KeyError(f"no approval {aid}")

    def ask_again(self, aid: str) -> dict:
        """Undo a "Never ask again": the decline stands, but the same proposal makes a card again when it comes back."""
        with open(self.root / "approvals" / ".lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            item, p = self.approval(aid)
            if item.get("status") != "declined" or item.get("decided_by") != "human" or not item.get("never", False):
                raise ValueError(f"{aid} is not a 'never ask again' decline")
            item.update(never=False, asked_again=now())
            self.write(p, item)
        return item

    def later(self, aid: str, note: str = "") -> dict:
        """"Ask me later": stays pending, unchanged, and is told again at the next session."""
        with open(self.root / "approvals" / ".lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            item, p = self.approval(aid)
            if item["status"] != "pending":
                raise ValueError(f"{aid} is already {item['status']}")
            item["later"] = {"at": now(), "note": note}
            item.pop("noticed", None)
            self.write(p, item)
        return item

    def decide(self, aid: str, status: str, note: str = "", by: str | None = None, **extra) -> dict:
        """Record a decision once: claimed under a lock, and only while the item is still pending.

        `by` is who decided ("human" from maind approve/decline); a door runs only on the human's decision."""
        with open(self.root / "approvals" / ".lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            item, p = self.approval(aid)
            if item["status"] != "pending":
                raise ValueError(f"{aid} is already {item['status']}")
            item.update(status=status, decided_at=now(), note=note, **({"decided_by": by} if by else {}), **extra)
            self.write(self.root / "approvals" / "done" / f"{aid}.json", item)
            if p.parent.name == "pending":
                p.unlink()
        return item

    def mark_used(self, aid: str, run: str) -> None:
        item, p = self.approval(aid)
        item.setdefault("used_by_runs", []).append(run)
        self.write(p, item)

    # ---- inbox (asks between agents, for the orchestrator to route) ----
    def post(self, to: str, item: dict) -> str:
        iid = new_id("m")
        self.write(self.root / "inbox" / to / f"{iid}.json", {"id": iid, "at": now(), **item})
        return iid

    def inbox(self, to: str | None = None) -> list[dict]:
        base = self.root / "inbox"
        dirs = [base / to] if to else [d for d in base.iterdir() if d.is_dir()]
        out = []
        for d in dirs:
            for p in sorted(d.glob("m-*.json")):
                it = self.read(p)
                if it and not it.get("done"):
                    out.append({**it, "to": d.name})
        return out

    def inbox_done(self, iid: str) -> None:
        for p in (self.root / "inbox").glob(f"*/{iid}.json"):
            it = self.read(p)
            it["done"] = now()
            self.write(p, it)
            return
        raise KeyError(f"no inbox item {iid}")
