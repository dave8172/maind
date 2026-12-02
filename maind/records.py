"""Tables a department owns: SQLite databases in a section. Agents read CSV exports and change rows through
typed `records` in their reply; maind checks, applies in one transaction, logs every change, and commits a text dump.

DESIGN §6 "Records a department owns". Identifiers never come from the agent unchecked: tables and columns are
validated against the database's own schema and quoted; values are always bound parameters.
"""
from __future__ import annotations

import csv
import json
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

from .manifest import Brain
from .models import RecordChange
from .scan import Hit
from .state import now

LOG = "_maind_log"
FORMULA = ("=", "+", "@")


def db_path(b: Brain, c: RecordChange) -> Path:
    return Path(b.section(c.section).root) / c.db


def tables(con: sqlite3.Connection) -> dict[str, list[str]]:
    names = [r[0] for r in con.execute("select name from sqlite_master where type='table' and name not like 'sqlite_%' "
                                       "and name not like '\\_maind%' escape '\\' order by name")]
    return {t: [r[1] for r in con.execute(f'pragma table_info("{t}")')] for t in names}


def q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def scope_hits(b: Brain, agent: str, changes: list[RecordChange]) -> list[Hit]:
    """Ownership only: a change to a database outside the agent's own sections is a security hit, like a write."""
    hits = []
    for i, c in enumerate(changes):
        where = f"reply.records[{i}]"
        try:
            sec = b.section(c.section)
        except KeyError:
            hits.append(Hit("scope", where, f"unknown section {c.section!r}"))
            continue
        if sec.owner != agent or sec.kind == "rules":
            hits.append(Hit("scope", where, f"{agent} does not own section {sec.name}"))
            continue
        if Path(sec.root).is_file():
            hits.append(Hit("scope", where, f"section {sec.name} is a single file"))
            continue
        p = db_path(b, c)
        owner = b.section_of(p)
        if owner is None or owner.name != sec.name:
            hits.append(Hit("scope", where, f"{c.db} falls in section {owner.name if owner else 'none'}, not {sec.name}"))
    return hits


def _problem(con: sqlite3.Connection, c: RecordChange) -> str | None:
    """Why this change doesn't fit the database as it is now, or None."""
    schema = tables(con)
    if c.table not in schema:
        return f"no table {c.table!r} (have: {', '.join(schema)})"
    cols = set(schema[c.table])
    named = [x.column for x in c.match + c.set + c.append]
    missing = [n for n in named if n not in cols]
    if missing:
        return f"{c.table} has no column {', '.join(map(repr, missing))}"
    for x in c.set + c.append:
        v = x.value
        if "\n" in v or "\r" in v:
            return f"{x.column}: one line only"
        if v.lstrip().startswith(FORMULA):
            return f"{x.column}: a value may not start with = + or @"
    if c.op == "update":
        if not c.match:
            return "update needs match"
        n = con.execute(f"select count(*) from {q(c.table)} where " + " and ".join(f"{q(x.column)} = ?" for x in c.match),
                        [x.value for x in c.match]).fetchone()[0]
        if n != 1:
            return f"match picks {n} rows in {c.table}, not exactly one"
        if not (c.set or c.append):
            return "update changes nothing"
    elif c.match or c.append:
        return "add takes set only"
    return None


def check(b: Brain, changes: list[RecordChange]) -> tuple[list[RecordChange], list[str]]:
    """Split changes that fit from those refused (with reasons). Not a security check: see scope_hits."""
    ok, refused = [], []
    for c in changes:
        p = db_path(b, c)
        if not p.is_file():
            refused.append(f"{c.section}/{c.db}: no such database (new tables are dev's)")
            continue
        with closing(sqlite3.connect(f"file:{p}?mode=ro", uri=True)) as con:
            why = _problem(con, c)
        (refused.append(f"{c.section}/{c.db} {c.table}: {why}") if why else ok.append(c))
    return ok, refused


def _ensure_log(con):
    con.execute(f"create table if not exists {LOG} (at text, agent text, run text, tbl text, row_id integer, "
                "op text, before text, after text, reason text)")


def _row(con, table, rowid):
    cur = con.execute(f"select * from {q(table)} where rowid = ?", (rowid,))
    r = cur.fetchone()
    return dict(zip([d[0] for d in cur.description], r)) if r else None


def dump(p: Path) -> Path:
    """Text dump next to the database: what git keeps (readable, diffable)."""
    out = p.with_suffix(".sql")
    with closing(sqlite3.connect(p)) as con:
        out.write_text("\n".join(con.iterdump()) + "\n")
    return out


def apply(b: Brain, agent: str, changes: list[RecordChange], message: str, run: str = "") -> list[str]:
    """Apply in one transaction per database, re-checking each change; log, dump, commit. Returns a summary."""
    bad = scope_hits(b, agent, changes)
    if bad:
        raise ValueError("; ".join(h.excerpt for h in bad))
    by_db: dict[Path, list[RecordChange]] = {}
    for c in changes:
        by_db.setdefault(db_path(b, c), []).append(c)
    out = []
    for p, cs in by_db.items():
        con = sqlite3.connect(p)
        try:
            _ensure_log(con)
            for c in cs:
                why = _problem(con, c)
                if why:
                    raise ValueError(f"{c.table}: {why}")
                if c.op == "add":
                    cols = [x.column for x in c.set]
                    cur = con.execute(f"insert into {q(c.table)} ({', '.join(map(q, cols))}) values ({', '.join('?' * len(cols))})",
                                      [x.value for x in c.set])
                    rowid, before = cur.lastrowid, None
                else:
                    rowid = con.execute(f"select rowid from {q(c.table)} where " + " and ".join(f"{q(x.column)} = ?" for x in c.match),
                                        [x.value for x in c.match]).fetchone()[0]
                    before = _row(con, c.table, rowid)
                    assign = [(x.column, x.value) for x in c.set]
                    for x in c.append:
                        old = str(before.get(x.column) or "")
                        assign.append((x.column, f"{old} | {x.value}" if old else x.value))
                    con.execute(f"update {q(c.table)} set " + ", ".join(f"{q(k)} = ?" for k, _ in assign) + " where rowid = ?",
                                [v for _, v in assign] + [rowid])
                con.execute(f"insert into {LOG} values (?,?,?,?,?,?,?,?,?)",
                            (now(), agent, run, c.table, rowid, c.op, json.dumps(before, ensure_ascii=False) if before else None,
                             json.dumps(_row(con, c.table, rowid), ensure_ascii=False), c.reason))
            con.commit()
        except (sqlite3.Error, ValueError) as e:
            con.rollback()
            out.append(f"{p.name}: nothing applied ({type(e).__name__}: {str(e)[:200]})")
            continue
        finally:
            con.close()
        d = dump(p)
        out.append(f"{p.name}: {len(cs)} change(s) applied; " + _commit(d, agent, message))
    return out


def _commit(path: Path, agent: str, message: str) -> str:
    r = subprocess.run(["git", "-C", str(path.parent), "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    if r.returncode != 0:
        return "no git"
    repo = Path(r.stdout.strip())
    rel = str(path.relative_to(repo))
    subprocess.run(["git", "-C", str(repo), "add", "--", rel], capture_output=True)
    email = subprocess.run(["git", "-C", str(repo), "config", "user.email"], capture_output=True, text=True).stdout.strip()
    c = subprocess.run(["git", "-C", str(repo), "commit", "-q", "--author", f"maind-{agent} <{email or 'maind@localhost'}>",
                        "-m", f"maind({agent}): {message}"[:300], "--", rel], capture_output=True, text=True)
    return f"committed {rel}" if c.returncode == 0 else f"commit failed: {c.stderr.strip()[:150]}"


def export(p: Path, dest: Path) -> list[tuple[str, list[str], int]]:
    """One CSV per table into dest/ (for an agent's view). Returns (table, columns, rows)."""
    dest.mkdir(parents=True, exist_ok=True)
    out = []
    with closing(sqlite3.connect(f"file:{p}?mode=ro", uri=True)) as con:
        for t, cols in tables(con).items():
            rows = con.execute(f"select * from {q(t)}").fetchall()
            with open(dest / f"{t}.csv", "w", newline="") as f:
                w = csv.writer(f)
                w.writerow(cols)
                w.writerows(rows)
            out.append((t, cols, len(rows)))
    return out
