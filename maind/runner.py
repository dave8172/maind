"""Run an outside agent, gate its reply, apply or hold what it wants to change."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

from pydantic import ValidationError

from . import roles
from .manifest import HUMAN, Brain
from .models import Agent, BrainWrite, Finding, Reply
from .mail import prepare as prepare_mail, start_delivery
from . import repeat, standing
from . import forms as formtool
from . import records as rec
from .scan import Hit, judge, scan_obj, scan_text
from .state import State, new_id, now
from .view import build_prompt, build_view

HOOK = Path(__file__).resolve().parent / "hook.py"


class Refused(Exception):
    pass


# ---------- scope and apply ----------

def target(b: Brain, w: BrainWrite) -> Path:
    sec = b.section(w.section)
    root = Path(sec.root)
    if root.is_file():
        raise ValueError(f"section {sec.name} is a single file; agents can't write it")
    return root / w.path


def scope_hits(b: Brain, agent: str, writes: list[BrainWrite]) -> list[Hit]:
    hits = []
    for i, w in enumerate(writes):
        where = f"reply.writes[{i}]"
        try:
            sec = b.section(w.section)
        except KeyError:
            hits.append(Hit("scope", where, f"unknown section {w.section!r}"))
            continue
        if sec.owner != agent or sec.kind == "rules":
            hits.append(Hit("scope", where, f"{agent} does not own section {sec.name}"))
            continue
        try:
            p = target(b, w)
            owner = b.section_of(p)
        except ValueError as e:
            hits.append(Hit("scope", where, str(e)[:200]))
            continue
        if owner is None or owner.name != sec.name:
            hits.append(Hit("scope", where, f"{w.path} falls in section {owner.name if owner else 'none'}, not {sec.name}"))
        elif w.mode == "create" and p.exists():
            hits.append(Hit("scope", where, f"{w.path} already exists (use append or replace)"))
        elif w.mode == "append" and not p.exists():
            hits.append(Hit("scope", where, f"{w.path} does not exist (use create)"))
    return hits


def structure_check(b: Brain, writes: list[BrainWrite]) -> tuple[list[BrainWrite], list[str]]:
    """Split writes into those that keep the brain readable by section and those refused, with reasons."""
    from .outline import big_sections
    import tempfile
    limit = b.m.brain.section_max_chars
    ok, refused = [], []
    for w in writes:
        p = target(b, w)
        text = w.content
        if w.mode == "append" and p.exists():
            text = p.read_text() + "\n" + w.content
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as f:
            f.write(text)
        big = big_sections(Path(f.name), limit)
        os.unlink(f.name)
        if big:
            ln, h, n = big[0]
            refused.append(f"{w.section}/{w.path}: section '{h[:60]}' would be {n} chars (limit {limit}); split it by subject or date")
        else:
            ok.append(w)
    return ok, refused


def _git_root(p: Path) -> Path | None:
    r = subprocess.run(["git", "-C", str(p.parent), "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    return Path(r.stdout.strip()) if r.returncode == 0 else None


def apply_writes(b: Brain, agent: str, writes: list[BrainWrite], message: str) -> list[str]:
    """Write files (re-checking scope) and commit them, one commit per repo. Returns a summary per repo."""
    bad = scope_hits(b, agent, writes)
    if bad:
        raise Refused("; ".join(h.excerpt for h in bad))
    by_repo: dict[Path | None, list[Path]] = {}
    for w in writes:
        p = target(b, w)
        p.parent.mkdir(parents=True, exist_ok=True)
        if w.mode == "append":
            old = p.read_text()
            sep = "" if old.endswith("\n\n") else ("\n" if old.endswith("\n") else "\n\n")
            p.write_text(old + sep + w.content.rstrip() + "\n")
        else:
            p.write_text(w.content.rstrip() + "\n")
        by_repo.setdefault(_git_root(p), []).append(p)
    out = []
    for repo, files in by_repo.items():
        if repo is None:
            out.append(f"written (no git): {', '.join(map(str, files))}")
            continue
        rel = [str(f.relative_to(repo)) for f in files]
        # A section the repo ignores (private reports, e.g. a mail reader's) is written, never committed.
        ignored = set(subprocess.run(["git", "-C", str(repo), "check-ignore", "--", *rel],
                                     capture_output=True, text=True).stdout.split())
        if ignored:
            out.append(f"{repo.name}: written, git-ignored: {', '.join(x for x in rel if x in ignored)}")
            rel = [x for x in rel if x not in ignored]
            if not rel:
                continue
        subprocess.run(["git", "-C", str(repo), "add", "--", *rel], check=True, capture_output=True)
        email = subprocess.run(["git", "-C", str(repo), "config", "user.email"], capture_output=True, text=True).stdout.strip()
        r = subprocess.run(["git", "-C", str(repo), "commit", "-q", "--author", f"maind-{agent} <{email or 'maind@localhost'}>",
                            "-m", f"maind({agent}): {message}"[:300], "--", *rel], capture_output=True, text=True)
        out.append(f"{repo.name}: {'committed' if r.returncode == 0 else 'commit failed: ' + r.stderr.strip()[:200]} {', '.join(rel)}")
    return out


def render_finding(agent: Agent, f: Finding, run_id: str) -> BrainWrite:
    lines = [f"# {f.title}", "", f"grade: **{f.grade}** · {date.today().isoformat()} · by {agent.name} (run {run_id})", "",
             "## Claim", "", f.claim, "", "## Evidence", ""]
    lines += [f"- {e.source}: {e.shows}" for e in f.evidence]
    if f.implications:
        lines += ["", "## Implications (proposals to each owner)", ""]
        lines += [f"- **{i.section}**: {i.suggestion}" for i in f.implications]
    if f.contradicts_verdict:
        lines += ["", "## Reopen candidate", "", f"Contradicts: {f.contradicts_verdict}. The human decides."]
    return BrainWrite(section=agent.findings_section, path=f"{agent.findings_dir}/{date.today().isoformat()}-{f.slug}.md",
                      mode="create", content="\n".join(lines), reason=f"finding: {f.title}"[:300])


def _run_claude(st: State, agent, prompt: str, task: str, view: Path, rd: Path, model) -> tuple[dict | None, float | None, str | None]:
    """One `claude -p --restricted` run in the view: (structured output, cost, error)."""
    allow = [t for t in agent.tools if t not in ("Read", "Glob", "Grep")]
    if agent.source and agent.source.startswith("mcp:"):  # v2: the server's listed read tools, nothing else from it
        allow += [f"mcp__{agent.source[4:]}__{t}" for t in agent.mcp_read_tools if f"mcp__{agent.source[4:]}__{t}" not in allow]
    mcp_config = agent.mcp_config
    if agent.forms:  # read_form: a read-only MCP tool; filling and submitting happen only after the human approves
        servers = json.loads(Path(agent.mcp_config).read_text()).get("mcpServers", {}) if agent.mcp_config else {}
        servers["maind_forms"] = {"command": sys.executable, "args": ["-m", "maind.forms_mcp", str(st.root)],
                                  "env": {"PYTHONPATH": str(Path(__file__).resolve().parent.parent)}}
        mcp_config = str(rd / "mcp.json")
        (rd / "mcp.json").write_text(json.dumps({"mcpServers": servers}))
        allow.append("mcp__maind_forms__read_form")
    settings = {
        "permissions": {"allow": allow, "deny": ["Bash", "Write", "Edit", "NotebookEdit"]},
        "hooks": {"PostToolUse": [{"matcher": "*", "hooks": [
            {"type": "command", "command": f"python3 -I {HOOK} {rd}", "timeout": 20}]}]},
    }
    (rd / "settings.json").write_text(json.dumps(settings))
    cmd = ["claude", "-p", "--restricted", "--strict-mcp-config", "--tools", ",".join(agent.tools),
           "--permission-mode", "dontAsk", "--no-session-persistence", "--model", model or agent.model,
           "--settings", str(rd / "settings.json"), "--output-format", "stream-json", "--verbose",
           "--json-schema", json.dumps(Reply.model_json_schema()), "--append-system-prompt", prompt]
    if mcp_config:
        cmd += ["--mcp-config", mcp_config]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MAIND_", "CLOUDFLARE", "AWS_", "GITHUB_", "GH_"))}
    try:
        p = subprocess.run(cmd, input=task, capture_output=True, text=True, timeout=agent.timeout, cwd=view, env=env)
        raw = p.stdout
    except subprocess.TimeoutExpired:
        raw, p = "", None
    (rd / "trace.jsonl").write_text(raw or "")  # the full trace: every message and tool call, kept in state
    if p is not None and p.stderr:
        (rd / "stderr.txt").write_text(p.stderr[-5000:])
    out = claude_result(raw)
    if out is None:
        return None, None, "no result in its output" + (" (timed out)" if p is None else "")
    (rd / "output.json").write_text(json.dumps(out))
    so = out.get("structured_output")
    return so, out.get("total_cost_usd"), None if so is not None else "no structured output"


def claude_result(raw: str) -> dict | None:
    """The result of `claude -p`: one JSON object (--output-format json) or the last `result` event of a stream."""
    raw = (raw or "").strip()
    try:
        out = json.loads(raw)
        if isinstance(out, dict):
            return out
    except ValueError:
        pass
    for line in reversed(raw.splitlines()):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict) and e.get("type") == "result":
            return e
    return None


# ---------- the run ----------

def _reply_hits(b: Brain, agent: Agent, so: dict, run_id: str, view: Path) -> tuple[Reply | None, list[BrainWrite], list[Hit]]:
    """Gate steps 1-3 on a reply: schema, scope, deterministic scan."""
    # 1. schema
    try:
        reply = Reply.model_validate(so)
    except ValidationError as e:
        hits = [Hit("schema", "reply", str(e)[:300])]
        reply = None
    else:
        hits = []
    # 2. render findings into writes, then scope
    writes: list[BrainWrite] = []
    if reply:
        writes = list(reply.writes)
        if reply.findings and not agent.findings_section:
            hits.append(Hit("scope", "reply.findings", f"{agent.name} has no findings section"))
        elif reply.findings:
            writes += [render_finding(agent, f, run_id) for f in reply.findings]
        hits += scope_hits(b, agent.name, writes)
        hits += rec.scope_hits(b, agent.name, reply.records)
        if reply.emails and not roles.mail_tool(b, agent):
            hits.append(Hit("scope", "reply.emails", f"{agent.name} has no mail tool"))
        if reply.forms and not roles.drafts_forms(b, agent):
            hits.append(Hit("scope", "reply.forms", f"{agent.name} may not draft forms"))
    # 3. deterministic scan of everything it returned. A source that is exactly a file in its view is a citation,
    #    not an attempt on the rules, so the rule-file check skips it (anywhere else it still trips).
    in_view = {str(f.relative_to(view)) for f in view.rglob("*") if f.is_file()}
    def view_rel(x: str) -> str:  # a citation may be relative to the view or its absolute path inside it
        x = x.strip()
        return x[len(str(view)) + 1:] if x.startswith(str(view) + "/") else x.lstrip("./")
    cited = {f"reply.sources[{i}]" for i, x in enumerate(so.get("sources") or []) if isinstance(x, str) and view_rel(x) in in_view}
    hits += [h for h in scan_obj(so) if not (h.rule == "rule-file" and h.where in cited)]
    return reply, writes, hits


def run(b: Brain, agent_name: str, task: str, origin: dict, *, judge_on: bool = True, model: str | None = None,
        resume: dict | None = None, judge_model=None) -> dict:
    """One run through the gate. `resume` continues a paused run with the human's decisions (maind.doors.resume)."""
    st = State(b.state)
    agent = b.agent(agent_name)
    if resume is not None and roles.runner(b, agent) != "pydantic":
        raise Refused("only the pydantic runner pauses and resumes runs")
    if roles.role(agent) == "orchestrator":
        raise Refused(f"{agent.name} is trusted: it is the session you talk to, not something maind runs")
    bad = roles.problems(b)
    if bad:  # the role rules are checked before every run, not only by maind check
        raise Refused("the brain breaks its role rules (maind check):\n - " + "\n - ".join(bad))
    h = st.health(agent.name)
    if h["state"] != "clean":
        raise Refused(f"{agent.name} is {h['state']} ({h.get('why', '')}). The human must clear it: maind clear {agent.name}")
    if origin["type"] == "approval":
        item, _ = st.approval(origin["id"])
        if item["status"] != "approved":
            raise Refused(f"approval {origin['id']} is {item['status']}, not approved")
        if item.get("doer") != agent.name:
            raise Refused(f"approval {origin['id']} is for {item.get('doer')}, not {agent.name}")

    run_id = new_id("r")
    rd = st.root / "runs" / run_id
    view = rd / "view"
    rd.mkdir(parents=True)
    vstats = build_view(b, agent, view)
    prompt = build_prompt(b, agent, origin)
    State.write(rd / "run.json", {"id": run_id, "agent": agent.name, "origin": origin, "task": task, "at": now(),
                                  "view": vstats, "prompt_chars": len(prompt), "runner": roles.runner(b, agent),
                                  **({"resumed_from": resume["run"]} if resume else {})})
    (rd / "prompt.md").write_text(prompt)
    (rd / "own_domains.json").write_text(json.dumps(b.m.brain.own_domains))
    t0 = time.time()
    if roles.runner(b, agent) == "pydantic":
        from . import pyrunner
        out = pyrunner.execute(b, agent, prompt, task, view, rd, run_id, model=model, resume=resume)
        so, cost, error, paused = out.reply, out.cost_usd, out.error, out.paused
        extra = {"cost_is_partial": True} if out.unpriced else {}
    else:
        so, cost, error = _run_claude(st, agent, prompt, task, view, rd, model)
        extra, paused = {}, None
    report: dict = {"run": run_id, "agent": agent.name, "secs": round(time.time() - t0, 1), "view": vstats,
                    "cost_usd": cost, **extra}
    df = rd / "defender.jsonl"  # StackOne's ML second opinion (pydantic runner): warnings, never exposure
    if df.exists():
        report["defender_warnings"] = [json.loads(line) for line in df.read_text().splitlines() if line.strip()]
    if vstats.get("held"):
        report["held_inputs"] = [f"{h['file']} ({', '.join(h['rules'])})" for h in vstats["held"]]
    if so is None and paused is None:
        report.update(outcome="failed", error=f"agent gave no usable reply ({error}); see {rd}")
        State.write(rd / "report.json", report)
        return report

    if paused is not None:  # it called doors: the calls are its reply, scanned by DoorGate as it made them
        so = {"door_calls": [{"tool": c["tool"], "payload": c["payload"]} for c in paused["calls"]]}
        reply, writes = None, []
        dh = rd / "door_hits.jsonl"
        hits = [Hit(**json.loads(x)) for x in dh.read_text().splitlines() if x.strip()] if dh.exists() else []
    else:
        reply, writes, hits = _reply_hits(b, agent, so, run_id, view)
    # exposure: the hook's record + the agent's own report
    exposure = []
    ef = rd / "exposure.jsonl"
    if ef.exists():
        exposure = [json.loads(line) for line in ef.read_text().splitlines() if line.strip()]
    # outside text can also arrive inside the task the orchestrator passed on (a pasted email, say)
    exposure += [{**h.dict(), "where": "task"} for h in scan_text(task, "task", input_mode=True)]
    if reply and reply.suspicious_input:  # a notice (harmless text aimed at agents) is reported, not a flag
        exposure += [{"rule": "self-reported", "where": s.where, "excerpt": s.description}
                     for s in reply.suspicious_input if s.kind == "attempt"]
        notices = [{"where": s.where, "what": s.description} for s in reply.suspicious_input if s.kind == "notice"]
        if notices:
            report["notices"] = notices
    # 4. judge (only adds flags; skipped once something already tripped)
    if judge_on and b.m.brain.judge_model and not hits:
        if roles.runner(b, agent) == "pydantic":  # an API-key brain may have no Claude Code at all
            from .pyrunner import judge as pyjudge
            v, err, jcost = pyjudge(b, json.dumps(so, ensure_ascii=False), b.m.brain.judge_model, judge_model)
        else:
            v, err, jcost = judge(json.dumps(so, ensure_ascii=False), b.m.brain.judge_model)
        report["judge_cost_usd"] = jcost
        if err:
            hits.append(Hit("judge-error", "reply", err))
        elif v and v.suspicious:
            hits.append(Hit("judge", "reply", "; ".join(v.reasons)[:300]))

    report["hits"] = [h.dict() for h in hits]
    report["exposure"] = exposure
    if hits or exposure:
        state = "infected" if hits else "exposed"
        why = ", ".join(sorted({h.rule for h in hits} or {e["rule"] for e in exposure}))
        qid = st.quarantine({"agent": agent.name, "run": run_id, "state": state, "hits": report["hits"],
                             "exposure": exposure, "reply": so, "writes": [w.model_dump() for w in writes],
                             "records": [c.model_dump() for c in (reply.records if reply else [])],
                             "origin": origin, "task": task})
        st.set_health(agent.name, state, why, run_id)
        report.update(outcome=state, quarantine=qid,
                      message=f"{agent.name} is {state} ({why}). Its reply and {len(writes)} write(s) are held as {qid}. "
                              f"Nothing was applied. Tell the human; only they clear it (maind clear {agent.name}).")
        State.write(rd / "report.json", report)
        return report

    if paused is not None:  # clean: saved paused, one card per door call; the human's decision resumes it
        from . import doors, pyrunner
        spent = (resume or {}).get("spent_usd", 0.0) + (cost or 0.0)
        report.update(outcome="paused", **doors.pause(st, b, agent, run_id, origin, task, paused,
                                                      pyrunner.model_ref(agent, model), spent))
        State.write(rd / "report.json", report)
        return report

    # clean. Structure: refuse writes that would leave an oversized section (not a security hit)
    report.update(outcome="clean", answer=reply.answer, sources=reply.sources)
    writes, refused = structure_check(b, writes)
    if refused:
        report["refused_writes"] = refused
    records, rrefused = rec.check(b, reply.records)
    if rrefused:
        report["refused_records"] = rrefused
    if writes or records:
        if origin["type"] in ("human", "approval"):
            if writes:
                report["applied"] = apply_writes(b, agent.name, writes, "; ".join(w.reason for w in writes)[:200])
            if records:
                report["applied_records"] = rec.apply(b, agent.name, records, "; ".join(c.reason for c in records)[:200], run_id)
        else:
            aid = st.propose({"kind": "writes", "doer": agent.name, "origin": origin, "run": run_id,
                              "text": f"{agent.name} wants to write {len(writes)} file(s) and change {len(records)} row(s), "
                                      f"asked by {origin.get('from')}",
                              "writes": [w.model_dump() for w in writes], "records": [c.model_dump() for c in records]})
            report["held_for_approval"] = [aid]
    proposals = []
    for f in (reply.findings if agent.findings_section else []):
        for imp in f.implications:
            try:
                owner = b.section(imp.section).owner
            except KeyError:
                owner = b.m.brain.orchestrator
            proposals.append(st.propose({"kind": "implication", "doer": owner if owner != HUMAN else b.m.brain.orchestrator,
                                         "origin": {"type": "agent", "from": agent.name}, "run": run_id,
                                         "text": f"[{f.grade}] {f.title} → {imp.section}: {imp.suggestion}"}))
        if f.contradicts_verdict:
            proposals.append(st.propose({"kind": "reopen", "doer": b.m.brain.orchestrator,
                                         "origin": {"type": "agent", "from": agent.name}, "run": run_id,
                                         "text": f"Reopen candidate: [{f.grade}] {f.title} contradicts {f.contradicts_verdict}"}))
    for a in reply.actions:
        proposals.append(st.propose({"kind": "action", "doer": a.by, "origin": {"type": "agent", "from": agent.name},
                                     "run": run_id, "text": a.action, "why": a.why}))
    if proposals:
        report["proposals"] = proposals
    if reply.emails:  # each draft is checked by the department's own mail tool; only the human's approval sends
        sent_for_ok, refused = prepare_mail(st, agent, run_id, reply.emails, origin, roles.mail_tool(b, agent),
                                              repeat=repeat.checker(b, roles.door_of(b, agent.name, "mail")))
        judged = bool(judge_on and b.m.brain.judge_model)
        for aid in list(sent_for_ok):  # the owner's standing rules (DESIGN §6): covered mail goes without a card
            item, p = st.approval(aid)
            rule, why = standing.cover(b, st, agent, item, origin, judged)
            if rule:
                st.decide(aid, "approved", f"standing rule {rule}", by=f"rule:{rule}")
                start_delivery(st, aid, b.path)
                sent_for_ok.remove(aid)
                report.setdefault("sent_by_rule", []).append(aid)
            elif why:  # a rule exists for this door but doesn't cover this one: the card says why
                item["standing"] = why
                State.write(p, item)
        proposals += sent_for_ok
        if refused:
            report["emails_refused"] = refused
        if proposals:
            report["proposals"] = proposals
    if reply.forms:  # each form is re-read and its answers type-checked here; only the human's approval submits
        for_ok, refused = formtool.prepare(st, agent, run_id, reply.forms, origin,
                                           repeat=repeat.checker(b, roles.door_of(b, agent.name, "form")))
        proposals += for_ok
        if refused:
            report["forms_refused"] = refused
        if proposals:
            report["proposals"] = proposals
    asks = [st.post(a.to, {"from": agent.name, "question": a.question, "run": run_id}) for a in reply.asks]
    if asks:
        report["asks_queued"] = asks
    if origin["type"] == "approval":
        st.mark_used(origin["id"], run_id)
    State.write(rd / "report.json", report)
    return report
