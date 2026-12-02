"""Ownership between brains on one machine: turn project ownership into Claude Code edit locks.

Each brain lists the workspace projects it owns and what other brains may do with them.
- This brain may not edit workspace folders it doesn't own, or other brains' roots.
- A peer may not edit our projects or our root unless a project grants it "edit"; without "read" it may not read them.
"deploy" is recorded for people and agents to follow; Claude Code can't enforce it.
These locks cover Claude's file tools (Read, Edit, Write). A shell command can still get around them:
they stop mistakes between our own sessions, not a hostile one.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .manifest import Brain

MANAGED = re.compile(r"^(Edit|Read)\(//(.+)/\*\*\)$")


def _rule(tool: str, path: str) -> str:
    return f"{tool}(/{path.rstrip('/')}/**)"


def workspace_folders(b: Brain) -> list[str]:
    ws = b.m.workspace
    root = Path(ws.root)
    return sorted(p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))


def problems(b: Brain) -> list[str]:
    ws = b.m.workspace
    if ws is None:
        return []
    errs = []
    folders = set(workspace_folders(b))
    peers = {p.name for p in b.m.peer}
    for pr in b.m.project:
        if pr.name not in folders:
            errs.append(f"project {pr.name}: no folder {ws.root}/{pr.name}")
        for peer in (pr.grant or {}):
            if peer not in peers:
                errs.append(f"project {pr.name}: grant names unknown peer {peer!r}")
    owned = {pr.name for pr in b.m.project}
    for s in b.m.section:
        for f in b.files(s):
            fs = str(f)
            if fs.startswith(ws.root.rstrip("/") + "/"):
                rel = fs[len(ws.root.rstrip("/")) + 1:]
                top = rel.split("/", 1)[0]
                if "/" in rel and top not in owned:  # files at the workspace root (its index) are shared
                    errs.append(f"section {s.name}: holds {fs}, but project {top} isn't this brain's")
                    break
    return errs


def plan(b: Brain) -> dict[str, list[str]]:
    """settings.json path -> the deny rules maind manages there."""
    ws = b.m.workspace
    if ws is None:
        return {}
    root = ws.root.rstrip("/")
    owned = {pr.name: pr for pr in b.m.project}
    ours = [_rule("Edit", p.root) for p in b.m.peer]
    ours += [_rule("Edit", f"{root}/{f}") for f in workspace_folders(b) if f not in owned]
    out = {ws.settings: sorted(set(ours))}
    brain_root = str(b.path.parent.parent)  # <root>/maind/brain.toml
    for peer in b.m.peer:
        rules = [_rule("Edit", brain_root)]
        for name, pr in owned.items():
            g = (pr.grant or {}).get(peer.name, ws.default_grant)
            if "edit" not in g:
                rules.append(_rule("Edit", f"{root}/{name}"))
            if "read" not in g:
                rules.append(_rule("Read", f"{root}/{name}"))
        out[peer.settings] = sorted(set(rules))
    return out


def managed_paths(b: Brain) -> set[str]:
    ws = b.m.workspace
    root = ws.root.rstrip("/")
    paths = {f"/{root}/{f}" for f in workspace_folders(b)}
    paths |= {"/" + p.root.rstrip("/") for p in b.m.peer}
    paths.add("/" + str(b.path.parent.parent))
    return paths


def apply(b: Brain, write: bool) -> list[str]:
    """Replace maind-managed deny rules in each settings file. Other rules are left alone."""
    report = []
    mp = managed_paths(b)
    for settings, rules in plan(b).items():
        p = Path(settings)
        data = json.loads(p.read_text()) if p.exists() else {}
        deny = data.setdefault("permissions", {}).setdefault("deny", [])
        keep = []
        for r in deny:
            m = MANAGED.match(r)
            if m and ("/" + m.group(2)) in mp:
                continue
            keep.append(r)
        new = keep + rules
        added = sorted(set(new) - set(deny))
        removed = sorted(set(deny) - set(new))
        report.append(f"{settings}: {len(rules)} managed locks" + (f"; +{added}" if added else "") + (f"; -{removed}" if removed else "") + ("" if added or removed else "; no change"))
        if write and (added or removed):
            data["permissions"]["deny"] = new
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    return report
