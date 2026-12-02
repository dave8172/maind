"""In-chat questions for the human: a vault request asked as a form inside their Claude app (MCP elicitation).

For the trusted session the owner talks to (the orchestrator), not for outside agents. Tools:
- pending_questions(): open vault requests (id, what for, which questions). Never values.
- ask_human(request_id): asks that request's questions as a form in the owner's app (MCP form-mode elicitation): the form's
  own labels, choices as a pick list, saved answers prefilled, "Save for next time" ticked. Passwords and other
  secrets go through MCP's URL mode instead (a "open link" card in the chat), as the MCP spec requires: a chat app
  may keep form answers, a password must not pass through it. What the owner enters goes from their app to this server and
  into the vault; the tool's result to the model says only how many answers were saved.
- If the owner's app can't show a form (no elicitation support, or they dismiss it), the result carries the one-time link.

Usage: maind vault mcp  (registered with `claude mcp add`)
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from . import vault

TOOLS = [
    {"name": "pending_questions", "description": "Open vault requests waiting for the human's answers: id, what for, the questions. No values.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "ask_human", "description": ("Ask the human one vault request's questions inside their chat app, as a form. "
                                          "Their answers go straight into the vault; you get back only how many were saved."),
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["request_id"],
                     "properties": {"request_id": {"type": "string", "description": "a v-… id from pending_questions or a run report"}}}},
]


class Server:
    def __init__(self, root: Path, rx=None, tx=None):
        self.root, self.rx, self.tx = Path(root), rx or sys.stdin, tx or sys.stdout
        self.caps: dict = {}
        self.n = 0

    def send(self, msg: dict) -> None:
        self.tx.write(json.dumps(msg) + "\n")
        self.tx.flush()

    def call_client(self, method: str, params: dict) -> dict:
        """A request to the client (elicitation); wait for its answer, answering pings meanwhile."""
        self.n += 1
        mid = f"maind-{self.n}"
        self.send({"jsonrpc": "2.0", "id": mid, "method": method, "params": params})
        for line in self.rx:
            try:
                m = json.loads(line)
            except ValueError:
                continue
            if m.get("id") == mid and ("result" in m or "error" in m):
                return m.get("result") or {"action": "error", "error": m.get("error")}
            if m.get("method") == "ping" and "id" in m:
                self.send({"jsonrpc": "2.0", "id": m["id"], "result": {}})
        return {"action": "cancel"}

    # ---------- tools ----------

    def pending(self) -> str:
        waiting = home_waiting(self.root)
        reqs = [r for r in vault.requests(self.root) if r["state"] == "open" or (r["state"] == "expired" and r["id"] in waiting)]
        if not reqs:
            return "No questions waiting."
        return "\n".join(f"{r['id']}: {r['why']} ({'link expired, still askable; ' if r['state'] == 'expired' else ''}{len(r['fields'])} questions: {'; '.join(r['fields'])[:300]})" for r in reqs)

    def ask(self, rid: str) -> str:
        req = vault.get_request(self.root, rid)
        if req["state"] == "expired" and rid in home_waiting(self.root):
            from .forms import reopen  # a form still waits on these answers: same questions, fresh request
            req = reopen(self.root, rid, serve=any(f["kind"] != "field" for f in req["fields"]))
            rid = req["id"]
        if req["state"] != "open":
            return f"{rid} is {req['state']}: nothing to ask (maind vault reopen {rid} for a fresh one)."
        el = self.caps.get("elicitation")
        can_form = el is not None and (not el or "form" in el)
        can_url = el is not None and "url" in el
        link = req.get("url") or f"(no link up: maind vault reopen {rid})"
        if any(f["kind"] != "field" for f in req["fields"]):
            # a password or secret is in it: MCP's URL mode, a one-tap card in the owner's chat; never a form field
            if not can_url or not req.get("url"):
                return f"This one has a password or secret, so it goes on the secure page: {link}"
            res = self.call_client("elicitation/create", {"mode": "url", "elicitationId": rid, "url": req["url"],
                                                          "message": f"{req['why']}: passwords and secrets go on this one-time page."})
            return "The owner opened the secure page." if res.get("action") == "accept" else f"The owner didn't open it. The link: {link}"
        if not can_form:
            return f"The owner's app can't show a form here. The secure link: {link}"
        res = self.call_client("elicitation/create", {"mode": "form", "message": req["why"], "requestedSchema": schema(req["fields"])})
        if res.get("action") != "accept":
            word = {"decline": "declined", "cancel": "closed"}.get(res.get("action"), "didn't answer")
            return f"The owner {word} the form; nothing saved. The secure link still works until it expires: {link}"
        c = res.get("content") or {}
        form = {f["key"]: str(c.get(_prop(f["key"]), "")) for f in req["fields"]}
        if c.get("save", True):
            form.update({f"save:{f['key']}": "on" for f in req["fields"]})
        try:
            vault.answer(self.root, rid, req["token"], form)
        except vault.VaultError as ex:
            return f"Not saved: {ex}. Ask again with ask_human({rid})."
        _done(self.root, rid)
        return f"Saved {len(req['fields'])} answers for “{req['why']}”. The waiting form is being prepared again."


def home_waiting(root: Path) -> set[str]:
    d = Path(root) / "forms" / "waiting"
    return {p.stem for p in d.glob("v-*.json")} if d.exists() else set()


def _prop(key: str) -> str:
    return key.replace(".", "_").replace(":", "_").replace("-", "_")


def schema(fields: list[dict]) -> dict:
    """A flat MCP form: one property per question (the form's own label as its title), plus "Save for next time"."""
    props, req = {}, []
    for f in fields:
        p: dict = {"type": "string", "title": f["label"][:200]}
        if f.get("input") == "choice" and f.get("options"):
            p["enum"] = list(f["options"])
        elif f.get("input") == "email":
            p["format"] = "email"
        if f.get("hint"):
            p["description"] = f["hint"][:300]
        if f.get("default") not in (None, ""):
            p["default"] = str(f["default"])
        props[_prop(f["key"])] = p
        req.append(_prop(f["key"]))
    props["save"] = {"type": "boolean", "title": "Save for next time", "default": True}
    return {"type": "object", "properties": props, "required": req}


def _done(root: Path, rid: str) -> None:
    r = vault.get_request(root, rid)
    if r.get("on_done"):
        with open(Path(root) / "vault" / "requests" / f"{rid}.log", "a") as log:
            subprocess.Popen(r["on_done"], start_new_session=True, stdout=log, stderr=subprocess.STDOUT,
                             env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parent.parent)})


def handle(srv: Server, msg: dict) -> dict | None:
    mid, method = msg.get("id"), msg.get("method", "")
    if mid is None:
        return None
    if method == "initialize":
        p = msg.get("params") or {}
        srv.caps = p.get("capabilities") or {}
        res = {"protocolVersion": p.get("protocolVersion", "2025-11-25"), "capabilities": {"tools": {}},
               "serverInfo": {"name": "maind-vault", "version": "0.1.0"}}
    elif method == "tools/list":
        res = {"tools": TOOLS}
    elif method == "tools/call":
        p = msg.get("params") or {}
        a = p.get("arguments") or {}
        try:
            if p.get("name") == "pending_questions":
                text = srv.pending()
            elif p.get("name") == "ask_human":
                text = srv.ask(str(a.get("request_id", "")))
            else:
                return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "unknown tool"}}
            res = {"content": [{"type": "text", "text": text}], "isError": False}
        except vault.VaultError as ex:
            res = {"content": [{"type": "text", "text": str(ex)}], "isError": True}
    elif method == "ping":
        res = {}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"no method {method}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": res}


def main(root: Path) -> int:
    srv = Server(root)
    for line in srv.rx:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        out = handle(srv, msg)
        if out is not None:
            srv.send(out)
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
