"""Recent-contact checks for mail and form doors (DESIGN §6, "Repeats").

Before an outreach email or a form becomes a card, the company is looked up in the brain's own records. A recent
row holds the draft (no card) with the reason; a rule with hold = false, or a form hit for another role, only adds
a note to the card. Replies and follow-ups are never checked: they belong to a thread already open.
"""
from __future__ import annotations

import re
import sqlite3
from datetime import date, timedelta
from pathlib import Path

NOISE = {"inc", "ltd", "llc", "gmbh", "co", "corp", "the", "ai", "labs", "hq", "limited", "plc", "bv", "ab", "pty"}


def norm(name: str) -> str:
    """Company name for matching: before any '(', lower case, no punctuation or legal suffixes."""
    words = re.sub(r"[^a-z0-9]+", " ", (name or "").split("(")[0].lower()).split()
    return " ".join(w for w in words if w not in NOISE) or " ".join(words)


def _db(b, r) -> Path:
    root = Path(b.section(r.section).root)
    p = (root / r.db).resolve()
    if root.resolve() not in p.parents:
        raise ValueError(f"repeat db {r.db} is outside section {r.section}")
    return p


def problems(b) -> list[str]:
    errs = []
    for d in b.m.door:
        if d.repeat and d.kind not in ("mail", "form"):
            errs.append(f"door {d.name}: repeat checks apply to mail and form doors only")
        for r in d.repeat:
            try:
                _db(b, r)
            except KeyError:
                errs.append(f"door {d.name}: repeat names no section {r.section!r}")
            except ValueError as e:
                errs.append(f"door {d.name}: {e}")
    return errs


def hits(b, door, company: str, today: date | None = None) -> list[dict]:
    """Recent rows for this company, across the door's rules."""
    key = norm(company)
    if not door or not door.repeat or not key:
        return []
    today = today or date.today()
    out = []
    for r in door.repeat:
        p = _db(b, r)
        if not p.exists():
            continue
        cols = [f'"{r.company}"', f'"{r.date}"', f'"{r.status}"' if r.status else "''", f'"{r.role}"' if r.role else "''"]
        con = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
        try:
            rows = con.execute(f'SELECT {", ".join(cols)} FROM "{r.table}"').fetchall()
        finally:
            con.close()
        since = today - timedelta(days=r.days)
        for comp, when, status, role in rows:
            if norm(str(comp or "")) != key:
                continue
            when = str(when or "").strip()[:10]
            try:
                recent = date.fromisoformat(when) >= since
            except ValueError:  # no date (or not ISO): counts only by status
                recent = not when and str(status or "") in r.statuses
            if recent:
                out.append({"table": r.table, "company": comp, "date": when or "no date", "status": status or "",
                            "role": role or "", "days": r.days, "hold": r.hold, "has_role": bool(r.role)})
    return out


def verdict(found: list[dict], role: str = "") -> tuple[str | None, list[str]]:
    """(why the draft is held, or None; notes for the card)."""
    held, notes = None, []
    for h in found:
        what = f"{h['table']}: {h['company']}, {h['status'] or 'row'} on {h['date']}" + (f" ({h['role']})" if h["role"] else "")
        known = norm(h["role"]) not in ("", "unknown", "n a", "none")  # an unrecorded role could be this one
        other_role = h["has_role"] and role and known and norm(h["role"]) != norm(role)
        if h["hold"] and not other_role and held is None:
            held = f"reached recently ({what}; window {h['days']} days)"
        else:
            notes.append(f"seen before: {what}")
    return held, notes


def checker(b, door):
    """The callable prepare() takes, or None when the door has no rules."""
    if not door or not door.repeat:
        return None
    return lambda company, role="": verdict(hits(b, door, company), role)
