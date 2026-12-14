"""Recent-contact checks for mail and form doors (DESIGN §6, "Repeats").

Before an outreach email or a form becomes a card, the company is looked up in the brain's own records. A recent
row holds the draft (no card) with the reason; a rule with hold = false, or a form hit for another role, only adds
a note to the card. Replies and follow-ups are never checked: they belong to a thread already open.
"""
from __future__ import annotations

import json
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
            if r.mark and d.kind != "mail":
                errs.append(f"door {d.name}: mark applies to mail doors only")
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


def mark(b, door, company: str, today: date | None = None) -> list[str]:
    """After an outreach email is sent: the company's row gets today's date (and the rule's mark_status), so counts
    read right and the next repeat check sees it at once. Code, not the agent; logged and committed like any record
    change. Exactly one matching row, or nothing changes and the note says why."""
    from contextlib import closing

    from . import records
    key, out = norm(company), []
    for r in (door.repeat if door and key else []):
        if not r.mark:
            continue
        p = _db(b, r)
        if not p.exists():
            out.append(f"{r.table}: no database, not marked")
            continue
        with closing(sqlite3.connect(p)) as con:
            rows = [i for i, c in con.execute(f'SELECT rowid, "{r.company}" FROM "{r.table}"') if norm(str(c or "")) == key]
            if len(rows) != 1:
                out.append(f"{r.table}: {len(rows)} rows for {company}, not marked")
                continue
            before = records._row(con, r.table, rows[0])
            assign = [(r.date, (today or date.today()).isoformat())] + ([(r.status, r.mark_status)] if r.status else [])
            con.execute(f'UPDATE "{r.table}" SET ' + ", ".join(f'"{k}" = ?' for k, _ in assign) + " WHERE rowid = ?",
                        [v for _, v in assign] + [rows[0]])
            records._ensure_log(con)
            con.execute(f"insert into {records.LOG} values (?,?,?,?,?,?,?,?,?)",
                        (records.now(), f"door:{door.name}", "", r.table, rows[0], "update",
                         json.dumps(before, ensure_ascii=False), json.dumps(records._row(con, r.table, rows[0]), ensure_ascii=False),
                         "outreach email sent"))
            con.commit()
        out.append(f"{r.table}: {company} marked " + ", ".join(f"{k}={v}" for k, v in assign) + "; "
                   + records._commit(records.dump(p), f"door-{door.name}", f"{company}: outreach sent"))
    return out
