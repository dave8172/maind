"""Cards: what maind puts in front of the owner (DESIGN §6, "Cards").

The first card type is the **approval card**. Every approval, whichever runner or agent made it (an email, a form, a
door call, brain writes, a standing rule, a research implication, an action), becomes the same card: what it is, who or
where it goes, why, exactly what will happen, notes, and four choices:

- Approve: do it.
- Ask me later: keep it pending, unchanged; it is told again at the next session.
- Decline: not this one. The same proposal may come again.
- Never ask again: declined, and maind drops the same proposal whenever an agent makes it again.

The owner may add a comment to any choice ("Other" in a chat app): it travels with the decision as their words.
The same card renders as text in a terminal (`maind show`) and as an in-chat form (maind's MCP server).
"""
from __future__ import annotations

import json

CHOICES = ("approve", "later", "decline", "never")
LABELS = {"approve": "Approve", "later": "Ask me later", "decline": "Decline", "never": "Never ask again"}
KINDS = {"email": "email", "form": "form", "door": "door call", "writes": "brain writes", "learn": "standing rule",
         "implication": "research implication", "reopen": "reopen a verdict", "action": "action",
         "conflict": "rule conflict"}
BODY_MAX = 6000


def _one(s, n: int = 300) -> str:
    """One line, control characters out, cut to n: card fields come from agents."""
    s = "".join(c if c.isprintable() else " " for c in str(s if s is not None else "").replace("\n", " "))
    return s if len(s) <= n else s[: n - 1] + "…"


def _block(s, n: int = BODY_MAX) -> str:
    s = "".join(c if c.isprintable() or c == "\n" else " " for c in str(s if s is not None else "")).rstrip()
    return s if len(s) <= n else s[: n - 1] + "…"


def _answers(answers: dict) -> str:
    out = []
    for label, v in (answers or {}).items():
        val = ", ".join(map(str, v)) if isinstance(v, list) else ("yes" if v is True else "no" if v is False else str(v))
        out.append(f"[{_one(label, 160)}]\n" + "\n".join("  " + x for x in (val.splitlines() or [""])))
    return "\n".join(out)


def approval(a: dict) -> dict:
    """Any approval record -> the approval card's fields."""
    kind = a.get("kind", "")
    origin = a.get("origin") or {}
    by = a.get("doer", "")
    if origin.get("from") and origin.get("from") != by:
        by = f"{by} (asked by {origin['from']})"
    c = {"type": "approval", "id": a.get("id", ""), "kind": kind, "status": a.get("status", ""), "by": by,
         "what": KINDS.get(kind, kind or "item"), "to": "", "why": a.get("why") or "", "body": "", "notes": []}
    if kind == "email":
        e = a.get("email") or {}
        c["what"] = f"{e.get('type', '')} email"
        c["to"] = f"{e.get('to', '')} (from {e.get('from', '')})"
        c["why"] = e.get("why") or c["why"]
        c["body"] = f"Subject: {e.get('subject', '')}\n\n{e.get('body', '')}"
        c["notes"].append(f"checks passed · sha {a.get('sha', '')}")
    elif kind == "form":
        fm = a.get("form") or {}
        c["to"] = f"{fm.get('company', '')}: {fm.get('role') or fm.get('title', '')} · {fm.get('url', '')}"
        c["body"] = _answers(fm.get("answers"))
        if fm.get("login"):
            c["notes"].append(f"signs in as {fm.get('login_as', '')} (saved login '{fm['login']}')")
        if fm.get("captcha"):
            c["notes"].append(f"captcha: {fm['captcha']}" + ("" if str(fm["captcha"]).startswith("invisible") else ": filled, then left for the owner to submit"))
        if fm.get("missing_required"):
            c["notes"].append("required but unanswered: " + "; ".join(map(str, fm["missing_required"])))
        pv = a.get("preview") or {}
        if pv:
            c["notes"].append(f"filled form (nothing sent): {pv.get('shot', '')}" if pv.get("state") == "previewed" else f"preview: {pv.get('state')} · {pv.get('note', '')}")
            for label, got in (pv.get("picked") or {}).items():
                c["notes"].append(f"picked from the site's list: [{label}] {got}")
    elif kind == "door":
        c["what"] = f"door {a.get('door', '')} ({a.get('door_kind', '')})"
        c["to"] = f"run {a.get('run', '')}"
        p = a.get("payload") or {}
        c["body"] = p["text"] if set(p) <= {"text", "why"} and "text" in p else json.dumps(p, indent=1, ensure_ascii=False)
        c["notes"].append(f"sha {a.get('sha', '')}")
    elif kind == "writes":
        lines = [f"{w.get('mode', '')} {w.get('section', '')}/{w.get('path', '')}\n{w.get('content', '')}" for w in a.get("writes") or []]
        lines += [f"record {r.get('op', '')} {r.get('table', '')}: {json.dumps(r.get('set') or r.get('append') or [], ensure_ascii=False)}" for r in a.get("records") or []]
        c["body"] = "\n\n".join(lines) or a.get("text", "")
    elif kind == "learn":
        c["body"] = json.dumps(a.get("rule") or {}, indent=1, ensure_ascii=False) if a.get("rule") else a.get("text", "")
        c["notes"].append("approving adds this standing rule to the manifest")
    else:
        c["body"] = a.get("text", "")
    for n in a.get("repeat") or []:
        c["notes"].append(n)
    if a.get("standing"):
        c["notes"].append(f"a card, not a standing rule: {a['standing']}")
    db = a.get("decided_by") or ""
    if db.startswith("rule:") and db != "rule:declined-before":
        c["notes"].append(f"approved by standing rule {db[5:]} (the owner's, in the manifest)")
    if a.get("later"):
        c["notes"].append(f"asked again (later on {a['later'].get('at', '')[:10]})" + (f": {a['later']['note']}" if a["later"].get("note") else ""))
    if a.get("status") not in ("pending", None):
        c["notes"].append(f"{a['status']}" + (" · never asked again" if a.get("never") else "") + (f" · {a['note']}" if a.get("note") else ""))
    d = a.get("delivery")
    if d:
        c["notes"].append(f"delivery: {d.get('state')} at {d.get('at')}" + (f" · {_one(d.get('output', ''), 300)}" if d.get("state") == "failed" else ""))
    return c


def render(a: dict) -> str:
    """The approval card as text: one shape for every kind, in a terminal or a chat."""
    c = approval(a)
    lines = [f"approval card · {c['id']} · {c['what']} · {c['status']}",
             f"by:    {_one(c['by'], 120)}"]
    if c["to"]:
        lines.append(f"to:    {_one(c['to'], 400)}")
    if c["why"]:
        lines.append(f"why:   {_one(c['why'], 300)}")
    lines += ["--- exactly what happens ---", _block(c["body"]), "--- end ---"]
    lines += [f"note:  {_one(n, 400)}" for n in c["notes"]]
    if c["status"] == "pending":
        lines.append(f"choose: maind approve | later | decline | never {c['id']} [comment]")
    return "\n".join(lines)


def form_schema() -> dict:
    """The approval card's choices as an MCP form (one pick list and an optional comment)."""
    return {"type": "object", "required": ["choice"], "properties": {
        "choice": {"type": "string", "title": "Your decision",
                   "oneOf": [{"const": k, "title": LABELS[k]} for k in CHOICES]},
        "comment": {"type": "string", "title": "Comment (optional): your words go with the decision"}}}
