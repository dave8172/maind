"""Roles (DESIGN §3): outside reads, inside decides, doors act.

`problems(b)` lists what a brain may not do; `warnings(b)` what it should know. Both are cheap (no file walks),
so `maind run` can refuse on them before every run. A v1 brain (zones) keeps v1 behaviour: the role rules
only warn there, so the owner sees what would fail before turning version 2 on.
"""
from __future__ import annotations

import json
from pathlib import Path

from .models import Agent, Section

READ_TOOLS = {"Read", "Glob", "Grep"}
URL_TOOLS = {"WebSearch", "WebFetch"}  # a search query or a fetched URL can carry data out
NEVER_OWNED_BY_READERS = {"core", "company", "rules", "restricted"}
NEVER_OPEN = {"company", "restricted"}
HUMAN = "human"


def role(a: Agent) -> str:
    """The agent's role; v1 zones map to `orchestrator` (trusted) and `outside`."""
    if a.role:
        return a.role
    return "orchestrator" if a.zone == "trusted" else "outside"


def runner(b, a: Agent) -> str:
    return a.runner or b.m.brain.runner


def _readers(b) -> set[str]:
    return {a.name for a in b.m.agent if role(a) == "reader"}


def raw_outside(b, s: Section) -> bool:
    """Outside text a trusted tool saved (mail, pages): only readers may read it. A reader's own report section isn't raw."""
    return s.outside and s.owner not in _readers(b)


def is_private(s: Section, agent: str) -> bool:
    """Private unless open. Core is written to be open; rules a reader gets are the ones naming it (kept free of business data)."""
    if s.kind in ("core", "rules"):
        return False
    return not s.open


def untrusted_input(b, a: Agent) -> list[str]:
    why = [t for t in a.tools if t not in READ_TOOLS]
    if a.forms:
        why.append("read_form")
    if a.mcp_config:
        why.append("an MCP server")
    if a.source:
        why.append(f"source {a.source}")
    if role(a) != "orchestrator":  # the orchestrator is the human's session, not a view maind builds; it may own the raw sections its trusted tools fill
        why += [f"raw outside section {s.name}" for s in b.readable(a.name) if raw_outside(b, s)]
    return why


def way_out(a: Agent) -> list[str]:
    why = [t for t in a.tools if t in URL_TOOLS or t.startswith("mcp__")]
    if a.forms:
        why.append("read_form (URLs it chooses)")
    if a.mcp_config:
        why.append("an MCP server")
    return why


def private_data(b, a: Agent) -> list[str]:
    return [s.name for s in b.readable(a.name) if is_private(s, a.name)]


def three_together(b, a: Agent) -> str | None:
    u, p, w = untrusted_input(b, a), private_data(b, a), way_out(a)
    if u and p and w:
        return (f"agent {a.name} holds untrusted input ({', '.join(sorted(set(u)))}), private data "
                f"({', '.join(p)}) and a way out ({', '.join(sorted(set(w)))}) together")
    return None


def _source_tool_ok(a: Agent, t: str) -> bool:
    if t in READ_TOOLS:
        return True
    if a.source == "web":
        return t in URL_TOOLS
    if a.source and a.source.startswith("mcp:"):
        server = a.source[4:]
        return t.startswith(f"mcp__{server}__") and t[len(f"mcp__{server}__"):] in a.mcp_read_tools
    return False


def _v2(b) -> list[str]:
    errs: list[str] = []
    agents = {a.name: a for a in b.m.agent}
    readers = _readers(b)
    orchs = [a.name for a in b.m.agent if a.role == "orchestrator"]
    if orchs != [b.m.brain.orchestrator]:
        errs.append(f"version 2: exactly one agent has role orchestrator, and it is {b.m.brain.orchestrator} (found {orchs or 'none'})")
    for a in b.m.agent:
        if a.zone is not None:
            errs.append(f"agent {a.name}: version 2 uses role, not zone")
        if a.role is None:
            errs.append(f"agent {a.name}: version 2 needs a role (orchestrator, department or reader)")
            continue
        if a.role != "reader" and (a.source or a.mcp_read_tools):
            errs.append(f"agent {a.name}: only readers have a source")
        if a.role in ("orchestrator", "department"):
            outside = untrusted_input(b, a)
            if outside:
                errs.append(f"agent {a.name}: inside agents hold no outside tools or raw outside text ({', '.join(outside)}); a reader does that")
        if a.role == "reader":
            if not a.source:
                errs.append(f"agent {a.name}: a reader reads exactly one source (web, mail, forms or mcp:<server>)")
            bad = [t for t in a.tools if not _source_tool_ok(a, t)]
            if bad:
                errs.append(f"agent {a.name}: a {a.source or 'reader'} reader may not hold {bad} (one source, read tools only)")
            if a.forms and a.source != "forms":
                errs.append(f"agent {a.name}: read_form belongs to a forms reader")
            if a.mcp_config and not (a.source or "").startswith("mcp:"):
                errs.append(f"agent {a.name}: an MCP server belongs to an mcp reader")
            if (a.source or "").startswith("mcp:") and not a.mcp_read_tools:
                errs.append(f"agent {a.name}: list the server's read tools in mcp_read_tools; its write tools are doors")
            if (a.source or "").startswith("mcp:"):
                errs += _mcp_config(a)
            if a.mail_tool:
                errs.append(f"agent {a.name}: a reader sends nothing; sending mail is a door")
            for s in b.readable(a.name):
                if a.source == "mail" and raw_outside(b, s):
                    continue  # its source: private, but a mail reader holds read tools only, so the three can't meet
                if s.owner != a.name and is_private(s, a.name):
                    errs.append(f"agent {a.name}: a reader sees only open sections, not {s.name} (mark it open = true if nothing in it may not leak)")
            for s in b.m.section:
                # A mail reader's report holds correspondence, so it may stay private: like the raw mail, nothing in its view leaves.
                if s.owner == a.name and (s.kind in NEVER_OWNED_BY_READERS or not (s.outside and (s.open or a.source == "mail"))):
                    errs.append(f"section {s.name}: a reader owns only its report section (outside = true, open = true; not core, company, rules or restricted)")
        if (m := three_together(b, a)):
            errs.append(m)
    for s in b.m.section:
        if not s.outside or s.owner in readers or s.owner == HUMAN:
            continue
        o = agents.get(s.owner)
        if o is not None and role(o) != "orchestrator":
            errs.append(f"section {s.name}: raw outside text is saved by a trusted tool (orchestrator or human), not a department")
    return errs


def _doors(b) -> list[str]:
    errs: list[str] = []
    agents = {a.name: a for a in b.m.agent}
    names = set(agents)
    for d in b.m.door:
        if d.charter or d.model:
            errs.append(f"door {d.name}: a door is code, not a model (no charter, no model)")
        if d.name in names:
            errs.append(f"door {d.name}: the name is taken by an agent")
        names.add(d.name)
        o = agents.get(d.owner)
        if o is None or role(o) not in ("department", "orchestrator"):
            errs.append(f"door {d.name}: its owner must be a department or the orchestrator, not {d.owner!r}")
        if d.command.strip() == "builtin":
            if d.kind != "form":
                errs.append(f"door {d.name}: only a form door is builtin (maind's own form fill)")
            continue
        cmd = d.command.split()[0] if d.command.strip() else ""
        if not cmd or (cmd.startswith("/") and not Path(cmd).exists()):
            errs.append(f"door {d.name}: command {d.command!r} not found")
    return errs


def _mcp_config(a: Agent) -> list[str]:
    """An mcp reader's config must exist and name its server exactly as `source` does: tools are prefixed with
    the config's server key, so a different key would filter every tool out without a word."""
    server = a.source[4:]
    if not a.mcp_config:
        return [f"agent {a.name}: an mcp reader needs mcp_config (the server's mcpServers JSON)"]
    try:
        servers = json.loads(Path(a.mcp_config).read_text()).get("mcpServers", {})
    except (OSError, ValueError) as e:
        return [f"agent {a.name}: mcp_config {a.mcp_config} unreadable ({type(e).__name__})"]
    if server not in servers:
        return [f"agent {a.name}: mcp_config names {sorted(servers)}, not {server!r}: the key under mcpServers must match source mcp:{server}"]
    return []


def door_of(b, agent: str, kind: str):
    """The door of this kind the agent owns, or None."""
    return next((d for d in b.m.door if d.owner == agent and d.kind == kind), None)


def mail_tool(b, a: Agent) -> str | None:
    """The tool its emails are checked and sent with: a mail door's command (v2), or the agent's mail_tool (v1)."""
    d = door_of(b, a.name, "mail")
    return d.command.strip() if d else a.mail_tool


def drafts_forms(b, a: Agent) -> bool:
    """May it put forms in its reply? v2: only an owner of a form door (a forms reader reads, it doesn't draft)."""
    return door_of(b, a.name, "form") is not None if b.m.brain.version == 2 else a.forms


def problems(b) -> list[str]:
    errs: list[str] = []
    for s in b.m.section:
        if s.open and s.kind in NEVER_OPEN:
            errs.append(f"section {s.name}: a {s.kind} section is never open")
    if b.m.brain.version == 2:
        errs += _v2(b)
    else:
        for a in b.m.agent:
            if a.zone is None or a.role or a.source:
                errs.append(f"agent {a.name}: a version 1 brain uses zone (trusted or outside); role and source need version = 2")
    errs += _doors(b)
    errs += _models(b)
    from . import standing
    errs += standing.problems(b)
    from . import repeat
    errs += repeat.problems(b)
    return errs


def _claude_model(ref: str | None) -> bool:
    return not ref or ":" not in ref or ref.startswith("anthropic:")


def _models(b) -> list[str]:
    """The claude runner runs Claude models only; any other provider needs runner = "pydantic"."""
    errs = []
    for a in b.m.agent:
        if role(a) == "orchestrator" or runner(b, a) != "claude":
            continue
        if not _claude_model(a.model):
            errs.append(f"agent {a.name}: {a.model} isn't a Claude model; the claude runner runs Claude only (set runner = \"pydantic\")")
        if not _claude_model(b.m.brain.judge_model):
            errs.append(f"agent {a.name}: the judge {b.m.brain.judge_model} runs on this agent's claude runner, which runs Claude only")
    return errs


def warnings(b) -> list[str]:
    out: list[str] = []
    if b.m.brain.version == 1:
        for a in b.m.agent:
            if a.zone == "outside" and (m := three_together(b, a)):
                out.append(m + ": split it into readers and a department before version = 2")
        return out
    for a in b.m.agent:
        if role(a) == "reader" and way_out(a) and runner(b, a) == "claude":
            out.append(f"agent {a.name}: on the claude runner the account email is in every run's context, and this reader has a way out; "
                       "runner = \"pydantic\" removes it")
    return out
