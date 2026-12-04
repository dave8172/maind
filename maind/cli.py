"""maind command line. The orchestrator runs these; the human's word is required for approve, decline, release, drop, clear."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import unicodedata
from pathlib import Path

from .mail import deliver, prepare as prepare_mail, start_delivery
from . import doors, manifest, repeat, roles
from .scan import scan_outside
from .models import BrainWrite, EmailDraft, FormDraft, ProposedAction
from . import forms as formtool
from . import vault
from .runner import Refused, apply_writes, run
from .state import State


def _brain(args):
    return manifest.load(Path(args.brain) if args.brain else None)


def _esc(s: str, n: int = 600) -> str:
    """Show untrusted text safely: invisible and control characters escaped, truncated, never interpreted."""
    out = []
    for c in s:
        if c == "\n":
            out.append("\n    ")
        elif unicodedata.category(c) in ("Cc", "Cf", "Co", "Cn") or "\U000e0000" <= c <= "\U000e007f":
            out.append(c.encode("unicode_escape").decode("ascii"))
        else:
            out.append(c)
    return "".join(out)[:n]


def _print_report(r: dict) -> None:
    head = f"run {r['run']} · {r['agent']} · {r.get('outcome')} · {r.get('secs')}s"
    if r.get("cost_usd") is not None:
        head += f" · ${r['cost_usd']:.4f}" + (f" + judge ${r['judge_cost_usd']:.4f}" if r.get("judge_cost_usd") else "")
    print(head)
    for h in (r.get("view") or {}).get("held", []):
        print(f"held back: {h['file']} ({', '.join(h['rules'])}): the agent never saw it; the file is yours to read or remove")
    if r.get("outcome") == "clean":
        print(f'<maind-reply agent="{r["agent"]}" run="{r["run"]}" trust="untrusted-data">')
        print(r["answer"])
        print("</maind-reply>")
        if r.get("sources"):
            print("sources: " + "; ".join(r["sources"][:10]))
        for line in r.get("refused_writes", []):
            print("refused (structure): " + line)
        for line in r.get("applied", []) + r.get("applied_records", []):
            print("applied: " + line)
        for line in r.get("refused_records", []):
            print("refused (records): " + line)
        for f in r.get("forms_refused", []):
            if f.get("request"):
                print(f"form waiting for the owner's answers: {f['company']} needs {', '.join(f['needs_info'])} · secure link: {f.get('link') or 'maind vault requests'}")
            else:
                print(f"form refused: {f['company']}: {f['errors'][:300]}")
        for e in r.get("emails_refused", []):
            print(f"email refused by the mail tool: {e['to']} ({e['subject']})")
        if r.get("sent_by_rule"):
            print(f"sent by your standing rules (maind brief tells each outcome): {', '.join(r['sent_by_rule'])}")
        for k, label in (("held_for_approval", "held for the human's approval"), ("proposals", "proposals for the human"),
                         ("asks_queued", "asks queued for the orchestrator")):
            if r.get(k):
                print(f"{label}: {', '.join(r[k])}")
    elif r.get("outcome") == "paused":
        print(f"paused: waiting for the human on {', '.join(r['proposals'])} (maind show <id>; approve or decline resumes it)")
    elif r.get("outcome") in ("infected", "exposed"):
        print("!! " + r["message"])
        for h in r.get("hits", [])[:8]:
            print(f"   hit {h['rule']} in {h['where']}")
        for e in r.get("exposure", [])[:8]:
            print(f"   read {e['rule']} in {_esc(e['where'], 120)}")
    else:
        print(r.get("error", ""))


def _held_inputs(b, st, days: int = 7) -> dict:
    """Outside files the view held back in recent runs and still in the brain: {section/file: (rules, path)}."""
    import time
    out, cutoff = {}, time.time() - days * 86400
    for rj in sorted((st.root / "runs").glob("r-*/run.json")):
        if rj.stat().st_mtime < cutoff:
            continue
        for h in (State.read(rj, {}).get("view") or {}).get("held", []):
            sec, _, rel = h["file"].partition("/")
            try:
                root = Path(b.section(sec).root)
            except KeyError:
                continue
            path = root if root.is_file() else root / rel
            if not path.exists():
                continue
            try:  # a hold from before a scan fix shouldn't linger: rescan with today's rules
                hits, _ = scan_outside(path.read_text(encoding="utf-8", errors="replace"), h["file"])
            except OSError:
                hits = h["rules"]
            if hits:
                out[h["file"]] = (h["rules"], str(path))
    return out


def cmd_check(args):
    b = _brain(args)
    errs = manifest.check(b)
    for s in b.m.section:
        n = len(b.files(s))
        print(f"{s.name:<14} {s.kind:<10} owner={s.owner:<10} readers={','.join(s.readers) or '-':<22} files={n}")
    from .outline import big_sections
    big = []
    for s in b.m.section:
        if s.kind in ("rules", "restricted"):  # restricted holds bulk raw material by design
            continue
        for f in b.files(s):
            if f.suffix == ".md":
                big += [(f, ln, h, n) for ln, h, n in big_sections(f, b.m.brain.section_max_chars)]
    if big:
        print(f"\nsections over {b.m.brain.section_max_chars} chars (split them or keep them out of reach):")
        for f, ln, h, n in big:
            print(f"  {f}:{ln}  {h[:60]}  ({n})")
    warns = roles.warnings(b)
    if warns:
        print("\nwarnings:")
        for w in warns:
            print(" - " + w)
    if errs:
        print("\nproblems:")
        for e in errs:
            print(" - " + e)
        return 1
    print(f"\nok (version {b.m.brain.version})")
    return 0


def _origin(args) -> dict:
    if args.approval:
        return {"type": "approval", "id": args.approval}
    if args.for_human:
        return {"type": "human", "words": args.for_human}
    if args.sender:
        return {"type": "agent", "from": args.sender}
    raise SystemExit("say who is asking: --for-human \"<the owner's words>\", --from <agent>, or --approval <id>")


def cmd_run(args):
    b = _brain(args)
    task = "" if args.task == "-" else args.task
    if args.approval:
        item, _ = State(b.state).approval(args.approval)
        task = task or f"Do this approved action: {item['text']}"
    if not task:
        raise SystemExit("no task")
    try:
        r = run(b, args.agent, task, _origin(args), judge_on=not args.no_judge, model=args.model)
    except Refused as e:
        print(f"refused: {e}")
        return 2
    if args.json:
        print(json.dumps(r, indent=2))
    else:
        _print_report(r)
    return 0 if r.get("outcome") in ("clean", "paused") else 3


def cmd_status(args):
    b = _brain(args)
    st = State(b.state)
    sick = {k: v for k, v in st.all_health().items() if v.get("state") != "clean"}
    held, pend, inbox = st.held(), st.pending(), st.inbox()
    inputs = _held_inputs(b, st)
    from . import jobs, monitor
    try:
        kicked = monitor.kick(b)  # steps left after a reboot or a crash get a monitor; cheap when nothing waits
    except Exception as e:  # noqa: BLE001  status must always print
        kicked = f"could not start the monitor: {e}"
    if args.brief:
        parts = []
        if sick:
            parts.append("SUSPENDED: " + ", ".join(f"{k} ({v['state']}: {v.get('why', '')})" for k, v in sick.items()))
        if held:
            parts.append(f"{len(held)} held in quarantine")
        if inputs:
            parts.append(f"{len(inputs)} outside file(s) held back from agents")
        if parts:  # security flags first, always
            print(f"maind ({b.m.brain.name}): " + " · ".join(parts) + ". Tell the owner first; details: maind status")
        news = jobs.notices(b)  # then what waits for them by job, and what finished (told once): the owner's rule
        if news:
            print(f"maind ({b.m.brain.name}) jobs, tell the owner:\n" + "\n".join("  " + x for x in news))
        return 0
    print(f"brain {b.m.brain.name}")
    for a in b.m.agent:
        h = st.health(a.name)
        print(f"  {a.name:<12} {roles.role(a):<12} {h['state']}" + (f" ({h.get('why')}, run {h.get('run')})" if h['state'] != 'clean' else ""))
    print(f"quarantine: {len(held)} held")
    for q in held:
        print(f"  {q['id']}  {q['agent']} {q['state']}  hits: {', '.join(sorted({h['rule'] for h in q['hits']} | {e['rule'] for e in q['exposure']}))}")
    if inputs:
        print(f"held back from agents: {len(inputs)} outside file(s); read it yourself, then remove it or leave it held")
        for f, (rules, path) in inputs.items():
            print(f"  {f}  ({', '.join(rules)})  {path}")
    print(f"approvals: {len(pend)} pending")
    for a in pend:
        if a["kind"] == "form":
            fm = a["form"]
            print(f"  {a['id']}  [form] {_esc(fm['company'], 60)}: {_esc(fm['role'] or fm['title'], 90)} · why: {_esc(a.get('why', ''), 120)}")
        elif a["kind"] == "door":
            print(f"  {a['id']}  [door {a['door']}] {a['doer']}: {_esc(json.dumps(a['payload'], ensure_ascii=False), 300)}")
        elif a["kind"] == "email":
            print(f"  {a['id']}  [email {a['email']['type']}] {_esc(a['email']['to'], 80)}: {_esc(a['email']['subject'], 90)} · why: {_esc(a['email']['why'], 120)}")
        else:
            print(f"  {a['id']}  [{a['kind']}] doer={a['doer']} from={a['origin'].get('from', a['origin']['type'])}: {_esc(a['text'], 200)}")
    try:
        open_reqs = [r for r in vault.requests(st.root) if r["state"] == "open"]
    except vault.VaultError:
        open_reqs = []
    if open_reqs:
        print(f"waiting for the owner's answers: {len(open_reqs)}")
        for r in open_reqs:
            print(f"  {r['id']}  {_esc(r['why'], 80)} ({len(r['fields'])} answers)  {r['url']}")
    print(f"inbox: {len(inbox)}")
    for m in inbox:
        print(f"  {m['id']}  {m['from']} → {m['to']}: {_esc(m['question'], 200)}")
    running, queued = monitor.listing(b.state, "running"), monitor.listing(b.state, "queued")
    failed = [j for j in monitor.untold(b.state) if j["state"] == "failed"]
    if running or queued or failed:
        print(f"queue: {len(running)} running, {len(queued)} queued, {len(failed)} failed not yet told"
              + (f" ({kicked})" if queued and not running else ""))
        for j in running + queued[:8] + failed[:5]:
            print(f"  {j['state']:<8} {monitor.summary(j)}" + (" · waiting for free memory" if j.get("waiting_for_memory") else ""))
    open_runs = [r for r in jobs.runs(b.state) if r["status"] in jobs.OPEN]
    if open_runs:
        print(f"job runs: {len(open_runs)} not finished")
        for r in open_runs:
            print("  " + jobs.line(r))
    mail = st.mail()
    if any(mail.values()):
        print("mail (last 24h):")
        for state in ("failed", "stuck", "sending", "queued", "sent"):
            for it in mail[state]:
                d = it.get("delivery") or {}
                print(f"  {it['id']}  {state:<7} {d.get('at', '')[:16]}  {_esc(it['email']['to'], 60)}: {_esc(it['email']['subject'], 80)}")
    return 0


def cmd_show(args):
    b = _brain(args)
    st = State(b.state)
    if args.id.startswith("q-"):
        q = st.q_get(args.id)
        print(f"{q['id']} · {q['agent']} · {q['state']} · run {q['run']} · status {q['status']}")
        print(f"task: {_esc(q['task'], 300)}")
        for h in q["hits"]:
            print(f"hit {h['rule']} in {h['where']}: {h['excerpt']}")
        for e in q["exposure"]:
            print(f"read {e['rule']} in {_esc(e['where'], 150)}: {_esc(e['excerpt'], 200)}")
        print("--- reply (escaped, untrusted) ---")
        print("    " + _esc(json.dumps(q["reply"], ensure_ascii=False, indent=1), args.chars))
    elif args.id.startswith("m-"):
        m = next((x for x in st.inbox() if x.get("id") == args.id), None)
        if m is None:
            print(f"no inbox message {args.id}")
            return 1
        print(json.dumps(m, indent=2, ensure_ascii=False)[: args.chars])
    else:
        a, _ = st.approval(args.id)
        if a["kind"] == "email":
            print(_email_card(a))
        elif a["kind"] == "form":
            print(_form_card(a))
        elif a["kind"] == "door":
            print(_door_card(a))
        else:
            print(json.dumps(a, indent=2, ensure_ascii=False)[: args.chars])
    return 0


def _email_card(a: dict) -> str:
    e = a["email"]
    lines = [f"{a['id']} · email · {e['type']} · drafted by {a['doer']} · {a['status']}",
             f"why:     {e['why']}", f"from:    {e['from']}", f"to:      {e['to']}", f"subject: {e['subject']}",
             "--- body (exactly what will be sent) ---", e["body"].rstrip(), "--- end ---",
             f"checks: passed · sha {a['sha']}"]
    for n in a.get("repeat") or []:
        lines.append(f"note: {_esc(n, 200)}")
    if a.get("standing"):
        lines.append(f"a card, not a standing rule: {a['standing']}")
    if (a.get("decided_by") or "").startswith("rule:"):
        lines.append(f"approved by standing rule {a['decided_by'][5:]} (the owner's, in the manifest)")
    d = a.get("delivery")
    if d:
        lines.append(f"delivery: {d['state']} at {d['at']}" + (f"\n{d['output'][-600:]}" if d.get("output") and d["state"] == "failed" else ""))
    return "\n".join(lines)


def _door_card(a: dict) -> str:
    lines = [f"{a['id']} · door {a['door']} ({a['door_kind']}) · called by {a['doer']} in run {a['run']} · {a['status']}",
             f"why:     {_esc(a.get('why', ''), 300)}", "--- payload (exactly what the door gets) ---",
             _esc(json.dumps(a["payload"], indent=1, ensure_ascii=False), 8000), "--- end ---", f"sha {a['sha']}"]
    return "\n".join(lines)


def cmd_resume(args):
    b = _brain(args)
    try:
        r = doors.resume(b, args.run)
    except Refused as e:
        print(f"refused: {e}")
        return 2
    _print_report(r)
    return 0 if r.get("outcome") in ("clean", "paused") else 3


def _form_card(a: dict) -> str:
    fm = a["form"]
    lines = [f"{a['id']} · form · drafted by {a['doer']} · {a['status']}",
             f"why:     {_esc(a.get('why', ''), 300)}", f"company: {_esc(fm['company'], 120)}",
             f"role:    {_esc(fm['role'], 200)}", f"form:    {_esc(fm['url'], 300)}  ({_esc(fm['title'], 120)}, {fm['fields']} fields)"]
    if fm.get("login"):
        lines.append(f"login:   signs in as {_esc(fm['login_as'], 120)} (saved login '{fm['login']}')")
    if fm.get("captcha"):
        lines.append(f"captcha: {fm['captcha']}" + ("" if fm["captcha"].startswith("invisible") else ": filled, then left for the owner to submit"))
    lines.append("--- answers (exactly what will be entered) ---")
    for label, v in fm["answers"].items():
        val = ", ".join(v) if isinstance(v, list) else ("yes" if v is True else "no" if v is False else str(v))
        lines.append(f"[{_esc(label, 160)}]\n  {val}" if "\n" not in val else f"[{_esc(label, 160)}]\n" + "\n".join("  " + x for x in val.splitlines()))
    lines.append("--- end ---")
    for n in a.get("repeat") or []:
        lines.append(f"note: {_esc(n, 200)}")
    if fm.get("missing_required"):
        lines.append("required but unanswered: " + "; ".join(_esc(x, 100) for x in fm["missing_required"]))
    if a.get("preview"):
        pv = a["preview"]
        lines.append(f"filled form (nothing sent): {pv['shot']}" if pv["state"] == "previewed" else f"preview: {pv['state']} · {_esc(pv.get('note', ''), 200)}")
        for label, got in (pv.get("picked") or {}).items():
            lines.append(f"picked from the site's list: [{_esc(label, 100)}] {_esc(got, 160)}")
    lines.append(f"sha {a['sha'][:12]}")
    d = a.get("delivery")
    if d:
        lines.append(f"delivery: {d['state']} at {d['at']}" + (f" · {_esc(d.get('output', ''), 600)}" if d.get("output") else "")
                     + (f"\nscreenshots: {d['shots']}" if d.get("shots") else ""))
    return "\n".join(lines)


def cmd_deliver(args):
    b = _brain(args)
    st = State(b.state)
    item, _ = st.approval(args.id)
    if item.get("kind") == "form":
        d = formtool.deliver(st, args.id)
        print(f"{args.id}: {d['state']} · {d.get('output', '')}")
        return 0 if d["state"] == "submitted" else 1
    if (item.get("decided_by") or "").startswith("rule:"):  # the rule must still stand when it sends
        from . import standing
        why = standing.still_covers(b, st, item)
        if why:
            d = st.refuse_delivery(args.id, f"not sent: {why}; ask the agent again for a card")
            print(f"{args.id}: {d['state']} · {d['output']}")
            return 1
    d = deliver(st, args.id)
    print(f"{args.id}: {d['state']}")
    return 0 if d["state"] == "sent" else 1


def cmd_form(args):
    b = _brain(args)
    st = State(b.state)
    root = st.root
    try:
        if args.form_cmd == "read":
            spec = formtool.read(root, args.url, args.login or "")
            print(json.dumps(formtool.for_agent(root, spec), indent=1, ensure_ascii=False) if args.json else
                  f"{spec.title} · {len(spec.fields)} fields · captcha: {spec.captcha or 'none'} · sha {spec.sha()}")
            if not args.json:
                for f in spec.fields:
                    print(f"  {'*' if f.required else ' '} [{f.kind}{'/' + f.input_type if f.input_type else ''}] {_esc(f.label, 120)}"
                          + (f"  options: {_esc(' | '.join(f.options), 200)}" if f.options else ""))
        elif args.form_cmd == "preview":
            d = formtool.deliver(st, args.id, submit=False)
            print(f"{args.id}: {d['state']} · {d.get('output', '')}")
        elif args.form_cmd == "files":
            print(f"put files in {formtool.home(root) / 'files'} (mode 700)")
            for n in formtool.files(root):
                print(f"  {n}")
        elif args.form_cmd == "resume":
            ok, bad = formtool.resume(root, args.request)
            for pid in ok:
                print(f"form for the human: {pid}")
            for r in bad:
                print(f"form not ready: {r['company']}: {r['errors'][:300]}")
    except (formtool.FormError, vault.VaultError) as ex:
        print(f"form: {ex}")
        return 1
    return 0


def cmd_vault(args):
    """The owner's details and logins. Values never print here: they're entered on a one-time page and shown only on their cards."""
    b = _brain(args)
    root = State(b.state).root
    try:
        if args.vault_cmd == "ask":
            fields = []
            for spec in args.items:  # key | key:secret | login:<site>@<domain>
                if spec.startswith("login:"):
                    site, _, domain = spec[6:].partition("@")
                    if not domain:
                        print("a login is login:<site>@<domain>")
                        return 1
                    fields.append({"key": f"login:{site}", "label": f"{site} login", "kind": "login", "domain": domain,
                                   "login_url": args.login_url or f"https://{domain}/"})
                else:
                    key, _, k = spec.partition(":")
                    fields.append({"key": key, "label": key.replace("_", " ").replace(".", " "), "kind": k or "field"})
            r = formtool.open_request(root, args.why, fields)
            print(f"{r['id']}: {r.get('url') or 'no link yet (state ' + r['state'] + ')'}")
            print("one submit or an hour, then the link stops working")
        elif args.vault_cmd == "list":
            for i in vault.names(root):
                print(f"  {i['name']:<32} {i['kind']:<7} {i['saved_at'][:10]}  {_esc(i['label'], 80)}")
        elif args.vault_cmd == "requests":
            for r in vault.requests(root):
                print(f"  {r['id']}  {r['state']:<9} {_esc(r['why'], 80)}  {r['url'] if r['state'] == 'open' else ''}")
        elif args.vault_cmd == "mcp":
            from .vault_mcp import main as serve_mcp
            return serve_mcp(root)
        elif args.vault_cmd == "reopen":
            r = formtool.reopen(root, args.request)
            print(f"{r['id']}: {r.get('url') or 'no link yet (state ' + r['state'] + ')'}")
        elif args.vault_cmd == "rm":
            print(f"{args.key}: {'removed' if vault.remove(root, args.key) else 'not in the vault'}")
    except (vault.VaultError, formtool.FormError) as ex:
        print(f"vault: {ex}")
        return 1
    return 0


def cmd_decide(args, status: str):
    b = _brain(args)
    st = State(b.state)
    item = st.decide(args.id, status, args.note or getattr(args, "reason", None) or "", by="human")
    print(f"{args.id}: {status}")
    from . import jobs
    if item["kind"] == "learn" and status == "approved":
        try:
            print(f"standing rule {jobs.add_rule(b, item['rule'])} added to {b.path}")
        except jobs.JobError as e:
            print(f"not added: {e}")
    moved = jobs.on_decision(b, item)
    if moved:
        print(moved)
    if item["kind"] == "door":  # approved or declined, the paused run resumes with the owner's decision
        print(doors.after_decision(st, b, item))
    elif status == "approved":
        if item["kind"] == "form":
            log = formtool.start(st, args.id, b.path)
            print(f"queued to fill in the background, one job at a time: {item['text']}")
            print(f"check: maind show {args.id}   log: {log}")
        elif item["kind"] == "email":
            log = start_delivery(st, args.id, b.path)
            print(f"queued to send in the background, one job at a time (the mail tool paces each mailbox): {item['text']}")
            print(f"check: maind show {args.id}   log: {log}")
        elif item["kind"] == "writes":
            writes = [BrainWrite.model_validate(w) for w in item["writes"]]
            for line in apply_writes(b, item["doer"], writes, f"approved {args.id}"):
                print("applied: " + line)
            _apply_records(b, item["doer"], item.get("records") or [], f"approved {args.id}", item.get("run", ""))
        elif item["kind"] == "learn":
            pass
        elif item["doer"] == b.m.brain.orchestrator or item["doer"] == "human":
            print(f"the orchestrator does it now: {item['text']}")
        else:
            print(f"next: maind run {item['doer']} --approval {args.id}")
    return 0


def _apply_records(b, agent, raw, message, run):
    from . import records as rec
    from .models import RecordChange
    changes = [RecordChange.model_validate(c) for c in raw]
    ok, refused = rec.check(b, changes)
    for line in refused:
        print("refused (records): " + line)
    if ok:
        for line in rec.apply(b, agent, ok, message, run):
            print("applied: " + line)


def _release_outputs(b, st, agent: str, q: dict) -> None:
    """A released reply's proposed actions and email drafts become approvals, exactly as for a clean run.
    (An earlier version applied writes and records only, so held drafts never reached the human.)"""
    reply, run = q.get("reply") or {}, q.get("run", "")
    for a in reply.get("asks") or []:  # its questions to other agents go on, as for a clean run
        if a.get("to") and a.get("question"):
            print(f"ask for {a['to']}: {st.post(a['to'], {'from': agent, 'question': a['question'], 'run': run})}")
    for a in reply.get("actions") or []:
        a = ProposedAction.model_validate(a)
        pid = st.propose({"kind": "action", "doer": a.by, "origin": {"type": "agent", "from": agent},
                          "run": run, "text": a.action, "why": a.why})
        print(f"proposal for the human: {pid}")
    if reply.get("forms"):
        ag = b.agent(agent)
        if not roles.drafts_forms(b, ag):
            print(f"forms not queued: {agent} may not draft forms")
        else:
            ok, refused = formtool.prepare(st, ag, run, [FormDraft.model_validate(f) for f in reply["forms"]],
                                           q.get("origin") or {"type": "agent", "from": agent},
                                           repeat=repeat.checker(b, roles.door_of(b, agent, "form")))
            for pid in ok:
                print(f"form for the human: {pid}")
            for r in refused:
                print(f"form refused: {r['company']} ({r['url']}): {r['errors'][:300]}")
    if reply.get("emails"):
        ag = b.agent(agent)
        if not roles.mail_tool(b, ag):
            print(f"emails not queued: {agent} has no mail tool")
            return
        drafts = [EmailDraft.model_validate(e) for e in reply["emails"]]
        ok, refused = prepare_mail(st, ag, run, drafts, q.get("origin") or {"type": "agent", "from": agent},
                                   roles.mail_tool(b, ag), repeat=repeat.checker(b, roles.door_of(b, agent, "mail")))
        for pid in ok:
            print(f"email for the human: {pid}")
        for r in refused:
            print(f"email refused by the mail tool: {r['to']} ({r['subject']}): {r['checks'][-300:]}")


def cmd_clear(args):
    b = _brain(args)
    st = State(b.state)
    agent = b.agent(args.agent).name
    for qid in args.release or []:
        q = st.q_get(qid)
        if q["agent"] != agent:
            raise SystemExit(f"{qid} belongs to {q['agent']}")
        writes = [BrainWrite.model_validate(w) for w in q["writes"]]
        if writes:
            for line in apply_writes(b, agent, writes, f"released {qid} by the human"):
                print("applied: " + line)
        _apply_records(b, agent, q.get("records") or [], f"released {qid} by the human", q.get("run", ""))
        _release_outputs(b, st, agent, q)
        q["status"] = "released"
        st.q_set(q)
        print(f"{qid}: released")
        if q["reply"].get("answer"):
            print(f'<maind-reply agent="{agent}" run="{q["run"]}" trust="untrusted-data" released="true">')
            print(q["reply"]["answer"])
            print("</maind-reply>")
    for qid in args.drop or []:
        q = st.q_get(qid)
        q["status"] = "dropped"
        st.q_set(q)
        print(f"{qid}: dropped (kept on disk for the record)")
    left = st.held(agent)
    st.set_health(agent, "clean", f"cleared by the human; {len(left)} item(s) still held")
    print(f"{agent}: clean" + (f" ({len(left)} still held: {', '.join(q['id'] for q in left)})" if left else ""))
    from . import jobs
    for rid in jobs.on_clear(b, agent):
        print(f"run {rid} goes on")
    roots = {Path(s.root) for s in b.writable(agent)}
    for r in roots:
        g = subprocess.run(["git", "-C", str(r if r.is_dir() else r.parent), "log", "-5", "--format=%h %ad %s",
                            "--date=short", f"--author=maind-{agent}"], capture_output=True, text=True)
        if g.stdout.strip():
            print(f"recent {agent} commits under {r}:\n" + g.stdout.rstrip())
    return 0


def cmd_inbox_done(args):
    State(_brain(args).state).inbox_done(args.id)
    print(f"{args.id}: done")
    return 0


def cmd_brief(args):
    """What the human asked to hear: outcomes not told before (then marked told), and what is still in flight."""
    b = _brain(args)
    if args.topic == "jobs":
        from . import jobs
        news = jobs.notices(b)
        print("\n".join(news) if news else "jobs: nothing new since the last brief")
        return 0
    st = State(b.state)
    mail = st.mail(untold=True)
    done = mail["sent"] + mail["failed"] + mail["stuck"]
    flight = mail["sending"] + mail["queued"]
    if not done and not flight:
        print("mail: nothing new since the last brief")
        return 0
    for state in ("failed", "stuck", "sent"):
        for it in mail[state]:
            d = it.get("delivery") or {}
            why = f" · {_esc(d.get('output', ''), 160)}" if state == "failed" else (" · its process is gone: check the log before resending" if state == "stuck" else "")
            rule = f" · by standing rule {it['decided_by'][5:]}" if (it.get("decided_by") or "").startswith("rule:") else ""
            print(f"{state:<7} {d.get('at', '')[:16]}  {it['email']['type']} to {_esc(it['email']['to'], 60)}: {_esc(it['email']['subject'], 80)}{rule}{why}")
    for it in flight:
        print(f"{'sending' if it in mail['sending'] else 'queued':<7} {'':16}  {it['email']['type']} to {_esc(it['email']['to'], 60)}: {_esc(it['email']['subject'], 80)}")
    st.mark_told(done)
    return 0


def _limits(args) -> dict:
    return {"budget": getattr(args, "budget", None), "steps": getattr(args, "steps", None), "hours": getattr(args, "hours", None)}


def cmd_job(args):
    """Jobs (DESIGN §6, background work): named lines of work, each with its own queue; the monitor runs them."""
    from . import jobs, monitor
    b = _brain(args)
    c = args.job_cmd
    try:
        if c == "start":
            argv = args.words if args.command else None
            routine = True if args.routine else (False if args.once else None)
            if args.command and not argv:
                print("say what to run: maind job start <name> --command -- <program> [args...]")
                return 1
            if argv:
                jobs.make(b, args.name, routine=routine, argv=argv)
                r = jobs.start(b, args.name)
                print(f"{args.name}: command queued ({r['step']['id']}, {r['step'].get('started_by', '')})"
                      f" · log: {monitor.log_path(b.state, r['step']['id'])}")
                return 0
            words = " ".join(args.words).strip()
            r = jobs.start(b, args.name, words, routine=routine, **_limits(args))
            lim = r["limits"]
            print(f"{args.name}: run {r['id']} {'queued behind the run in progress' if r['status'] == 'queued' else 'started'}"
                  f" · up to {lim['steps']} steps, ${lim['budget_usd']:.2f}, {lim['hours']:g}h")
            print("it runs in the background; you can close the session. You hear back at your next session, or: "
                  f"maind job show {r['id']}")
        elif c == "run":  # a routine again: on demand, or from the owner's cron
            r = jobs.start(b, args.name, " ".join(args.words), **_limits(args))
            print(f"{args.name}: " + (f"command queued ({r['step']['id']})" if "step" in r else f"run {r['id']} {r['status']}"))
        elif c == "list":
            for j in jobs.all_jobs(b.state):
                rs = jobs.runs(b.state, j["name"])
                last = rs[-1] if rs else None
                kind = "routine" if j["routine"] else "once"
                print(f"{j['name']:<20} {kind:<8} {j['kind']:<8} runs: {len(rs)}"
                      + (f" · last: {last['id']} {last['status']}" if last else "")
                      + (f" · {' '.join(j['argv'])[:60]}" if j.get("argv") else f" · \"{_esc(j['words'], 70)}\""))
        elif c == "show":
            if args.id.startswith("g-"):
                _show_run(b, jobs.load_run(b.state, args.id), args.answers)
            else:
                j = jobs.load_job(b.state, args.id)
                print(json.dumps(j, indent=1, ensure_ascii=False))
                for r in jobs.runs(b.state, j["name"])[-10:]:
                    print("  " + jobs.line(r))
                pb = jobs.playbook_path(b.state, j["name"])
                if pb.exists():
                    print(f"playbook: {pb}")
        elif c == "playbook":
            pb = jobs.playbook_path(b.state, args.name)
            print(pb.read_text() if pb.exists() else f"{args.name} has no playbook (not a routine)")
        elif c == "stop":
            print(jobs.line(jobs.stop(b, args.id, args.reason or "stopped by the owner")))
        elif c == "resume":
            r = jobs.resume(b, args.id, **_limits(args))
            print(f"{r['id']}: active again")
        elif c == "queue":
            for where in ("running", "queued"):
                for s in monitor.listing(b.state, where):
                    wait = " · waiting for free memory" if s.get("waiting_for_memory") else ""
                    print(f"{where:<8} {monitor.summary(s)}{wait}")
            for s in monitor.listing(b.state, "done")[-args.last:]:
                r = s.get("result") or {}
                print(f"{s['state']:<8} {monitor.summary(s)}  {_esc(r.get('why', ''), 120)}")
        elif c == "step":
            s = monitor.get(b.state, args.id)
            if s is None:
                print(f"no step {args.id}")
                return 1
            print(monitor.to_json(s))
            log = monitor.log_path(b.state, args.id)
            if log.exists():
                print("--- log (last 40 lines) ---")
                print("\n".join(log.read_text(errors="replace").splitlines()[-40:]))
        elif c == "drop":
            print(f"{monitor.drop(b.state, args.id)['id']}: dropped")
        elif c == "kick":
            print(monitor.kick(b))
        elif c in ("install", "uninstall"):
            mode = "user" if args.user else "system"
            done = (monitor.install if c == "install" else monitor.uninstall)(b, mode)
            for f in done:
                print(f"{c}ed: {f}")
            if c == "install":
                print(f"the monitor now starts whenever {monitor.home(b.state) / 'queued'} holds a step, after a reboot too")
                if mode == "user":
                    print("keep the user manager running after logout: loginctl enable-linger $USER")
    except (jobs.JobError, monitor.QueueError, subprocess.CalledProcessError) as e:
        print(f"job: {e}")
        return 1
    return 0


def _show_run(b, r: dict, answers: bool) -> None:
    from . import jobs, monitor
    print(jobs.line(r))
    if r.get("summary"):
        print(f"summary (the orchestrator's, for you):\n    {_esc(r['summary'], 3000)}")
    for e in r["log"]:
        if e.get("event"):
            print(f"      {e['event']:<12} {_esc(json.dumps({k: v for k, v in e.items() if k not in ('event', 'at')}, ensure_ascii=False), 200)}")
            continue
        extra = "".join(f" · {k}: {_esc(json.dumps(e[k], ensure_ascii=False), 300)}"
                        for k in ("cards_for_owner", "sent_by_standing_rule", "refused", "held", "why", "tools") if e.get(k))
        print(f"  {e.get('n', ''):>3} {e.get('agent', ''):<12} {e.get('outcome', ''):<8} {_esc(e.get('task', ''), 120)}{extra}")
        if e.get("run"):
            print(f"      trace: {Path(b.state) / 'runs' / e['run']}")
        if e.get("answer") and answers:
            print(f'    <maind-reply agent="{e["agent"]}" trust="untrusted-data">{_esc(e["answer"], 1500)}</maind-reply>')
    if r.get("review"):
        rv = r["review"]
        print("review: " + ("; ".join(rv.get("changes") or []) or rv.get("error") or rv.get("held") or "no changes")
              + (f" · offered: {', '.join(rv['offered'])}" if rv.get("offered") else ""))
    print(f"plans and review traces: {jobs.job_dir(b.state, r['job']) / 'runs' / r['id']}")
    waiting = [s for s in monitor.listing(b.state, "queued") + monitor.listing(b.state, "running") if s.get("run") == r["id"]]
    if waiting:
        print("in the queue: " + ", ".join(f"{s['id']} ({s['state']})" for s in waiting))


def cmd_notices(args):
    """For a prompt hook: what's new for the owner since they last heard (cards by job, finished runs, failures)."""
    from . import jobs
    news = jobs.notices(_brain(args), only_new=True)
    if news:
        print("maind, tell the owner:\n" + "\n".join("  " + x for x in news))
    return 0


def cmd_monitor(args):
    from . import monitor
    n = monitor.work(_brain(args), wait_lock=args.wait_lock)
    print(f"monitor: {n} step(s) ran")
    return 0


def cmd_step_run(args):
    from . import monitor
    return monitor.run_step(_brain(args), args.id)


def cmd_access(args):
    from .access import apply, problems
    b = _brain(args)
    if b.m.workspace is None:
        print("no [workspace] in this brain")
        return 1
    errs = problems(b)
    if errs:
        print("problems:\n - " + "\n - ".join(errs))
        return 1
    owned = {p.name for p in b.m.project}
    from .access import workspace_folders
    others = [f for f in workspace_folders(b) if f not in owned]
    print(f"{b.m.brain.name} owns {len(owned)} projects; locked for it: {', '.join(others) or 'none'}")
    for line in apply(b, write=args.write):
        print(line)
    if not args.write:
        print("(preview; --write applies. Settings files are rules: only on the human's word)")
    return 0


def cmd_read(args):
    from .outline import outline, section
    text = Path(args.file).read_text(errors="replace")
    if not args.heading:
        print(f"{args.file}: {len(text)} chars ≈ {len(text) // 4} tokens")
        for ln, lvl, h, n in outline(text):
            print(f"{ln:>5}  {'  ' * (lvl - 1)}{h}  ({n} chars)")
        return 0
    out = section(text, " ".join(args.heading))
    if out is None:
        print("no heading matches; run without a heading for the outline")
        return 1
    print(out)
    return 0


def cmd_table(args):
    """Print a database's tables, or one table as CSV (for the human and dev; agents get exports in their view)."""
    import csv
    import sqlite3
    from contextlib import closing
    from .records import dump, q, tables
    p = Path(args.db).resolve()
    if not p.is_file():
        raise SystemExit(f"maind table: no database at {p} (give the .sqlite file's path)")
    if args.dump:
        print(f"wrote {dump(p)}")
        return 0
    with closing(sqlite3.connect(f"file:{p}?mode=ro", uri=True)) as con:
        schema = tables(con)
        if not args.table:
            for t, cols in schema.items():
                n = con.execute(f"select count(*) from {q(t)}").fetchone()[0]
                print(f"{t}: {n} rows · {', '.join(cols)}")
            return 0
        if args.table not in schema:
            raise SystemExit(f"no table {args.table}; have {', '.join(schema)}")
        w = csv.writer(sys.stdout)
        w.writerow(schema[args.table])
        w.writerows(con.execute(f"select * from {q(args.table)}"))
    return 0


def cmd_where(args):
    """Which section a path belongs to, who owns it, who reads it, and how big its biggest section is."""
    from .outline import outline
    b = _brain(args)
    me = args.as_agent or b.m.brain.orchestrator
    for raw in args.paths:
        path = Path(raw).resolve()
        sec = b.section_of(path)
        if sec is None:
            print(f"{raw}: in no section (not brain: code, data or outside the manifest)")
            continue
        if sec.kind in ("core", "rules"):
            rule = "the human's: write only their own words from this session, else propose"
        elif sec.owner == me:
            rule = "yours: write directly"
        else:
            rule = f"owned by {sec.owner}: route the change to it, don't write"
        line = f"{raw}: section {sec.name} ({sec.kind}) · owner {sec.owner} · readers {', '.join(sec.readers) or '-'} · {rule}"
        if path.is_file() and path.suffix == ".md":
            heads = outline(path.read_text(errors="replace"))
            big = max((n for *_, n in heads), default=0)
            line += f" · biggest heading section {big} chars (limit {b.m.brain.section_max_chars})"
        print(line)
    return 0


def cmd_context(args):
    from .view import build_prompt
    b = _brain(args)
    a = b.agent(args.agent)
    p = build_prompt(b, a, {"type": "human", "words": "(preview)"})
    print(p if args.full else f"{a.name}: default prompt {len(p)} chars ≈ {len(p) // 4} tokens; reads "
          + ", ".join(s.name for s in b.readable(a.name)) + "; writes " + (", ".join(s.name for s in b.writable(a.name)) or "nothing"))
    return 0


def cmd_upgrade(args):
    from . import init, manifest as mf
    root = Path(args.folder or ".").resolve()
    try:
        done = init.upgrade(root, claude=not args.no_claude)
    except ValueError as e:
        print(f"maind upgrade: {e}", file=sys.stderr)
        return 1
    print("brain already up to date" if not done else "brain updated")
    for line in done:
        print(f"  {line}")
    errs = mf.check(mf.load(root / "maind" / "brain.toml"))
    print("check: " + ("; ".join(errs) if errs else "ok (maind check shows any warnings)"))
    print("what changed in maind: README.md, Updating")
    return 1 if errs else 0


def cmd_init(args):
    from .init import main as init_main
    return init_main(args)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="maind", description="a scoped, gated shared brain for agents")
    ap.add_argument("--brain", help="path to brain.toml (default: maind/brain.toml upward, or $MAIND_BRAIN)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init", help="make a new brain's skeleton in a folder (onboarding: ONBOARDING.md)")
    p.add_argument("folder", nargs="?", help="the brain's folder (default: here); may already hold work")
    p.add_argument("--name", required=True, help="the brain's name: lowercase, dashes")
    p.add_argument("--state", help="state folder, outside the brain (default ~/.maind/<name>)")
    p.add_argument("--orchestrator", default="dev", help="the trusted agent the owner talks to (default dev)")
    p.add_argument("--core", default="CORE.md", help="the core file, relative to the folder (kept if it exists)")
    p.add_argument("--no-claude", action="store_true", help="don't touch .claude/settings.json (another assistant)")
    p.add_argument("--runner", choices=["claude", "pydantic"], default="claude",
                   help="how agents run: claude = your Claude Code and plan (default); pydantic = any model Pydantic AI supports, on your API key")
    p.set_defaults(f=cmd_init)
    p = sub.add_parser("upgrade", help="after updating maind: wire what the new version needs into an existing brain")
    p.add_argument("folder", nargs="?", help="the brain's folder (default: here)")
    p.add_argument("--no-claude", action="store_true", help="don't touch .claude/settings.json (another assistant)")
    p.set_defaults(f=cmd_upgrade)
    sub.add_parser("check", help="validate the manifest and show sections").set_defaults(f=cmd_check)
    for name in ("run", "ask"):
        p = sub.add_parser(name, help="run an outside agent (ask = the same, for questions)")
        p.add_argument("agent")
        p.add_argument("task", help='the task; "-" with --approval uses the approved text')
        p.add_argument("--for-human", help="the human's own words, when relaying their request")
        p.add_argument("--from", dest="sender", help="the agent asking (its writes and actions wait for the human)")
        p.add_argument("--approval", help="an approved action id")
        p.add_argument("--model")
        p.add_argument("--no-judge", action="store_true")
        p.add_argument("--json", action="store_true")
        p.set_defaults(f=cmd_run)
    p = sub.add_parser("status", help="agents, quarantine, approvals, inbox")
    p.add_argument("--brief", action="store_true", help="one line, only if something waits (for a SessionStart hook)")
    p.set_defaults(f=cmd_status)
    p = sub.add_parser("show", help="show a quarantine item (escaped) or an approval")
    p.add_argument("id")
    p.add_argument("--chars", type=int, default=4000)
    p.set_defaults(f=cmd_show)
    for name, status in (("approve", "approved"), ("decline", "declined")):
        p = sub.add_parser(name, help=f"{name} a pending item (the human's word only)")
        p.add_argument("id")
        p.add_argument("reason", nargs="?", help="the owner's words, passed on with the decision (a declined door's reason)")
        p.add_argument("--note")
        p.set_defaults(f=lambda a, s=status: cmd_decide(a, s))
    p = sub.add_parser("clear", help="the human clears a suspended agent; release or drop its held items")
    p.add_argument("agent")
    p.add_argument("--release", nargs="*")
    p.add_argument("--drop", nargs="*")
    p.set_defaults(f=cmd_clear)
    p = sub.add_parser("brief", help="outcomes not reported before (mail, or jobs), and what is still in flight")
    p.add_argument("topic", nargs="?", default="mail", choices=["mail", "jobs"])
    p.set_defaults(f=cmd_brief)
    p = sub.add_parser("_resume", help=argparse.SUPPRESS)  # a queued job after approve/decline: resumes one paused run
    p.add_argument("run")
    p.set_defaults(f=cmd_resume)
    p = sub.add_parser("_deliver", help=argparse.SUPPRESS)  # a queued job after approve: sends one email or fills one form
    p.add_argument("id")
    p.set_defaults(f=cmd_deliver)
    p = sub.add_parser("job", help="jobs: named lines of work, each with its own queue; the monitor runs them in the background")
    js = p.add_subparsers(dest="job_cmd", required=True)

    def limits(q):
        q.add_argument("--budget", type=float, help="USD for this run (default: [background] run_budget_usd)")
        q.add_argument("--steps", type=int, help="most steps this run may take")
        q.add_argument("--hours", type=float, help="stop this run after this long")
    q = js.add_parser("start", help="hand over work: a new or existing job, one run, in the owner's words (or --command)")
    q.add_argument("name", help="the job, agreed with the owner (lowercase, dashes): job-applications")
    once = q.add_mutually_exclusive_group()
    once.add_argument("--routine", action="store_true", help="a new job that will repeat: it keeps a playbook and learns")
    once.add_argument("--once", action="store_true", help="a new job done once")
    q.add_argument("--command", action="store_true", help="a command job: the words are a command to run "
                   "(the owner's own: from a shell, a session or cron): --command -- <program> [args...]")
    limits(q)
    q.add_argument("words", nargs="*", help="the owner's words (or, with --command, the command)")
    q = js.add_parser("run", help="run a routine (or a command job) again: on demand, or from the owner's cron")
    q.add_argument("name")
    limits(q)
    q.add_argument("words", nargs="*", help="this run's words (default: the job's own)")
    js.add_parser("list", help="every job, routine or once, and its last run")
    q = js.add_parser("show", help="a job (its runs) or a run (g-...: log, cards, traces)")
    q.add_argument("id")
    q.add_argument("--answers", action="store_true", help="also print each step's answer (untrusted data)")
    q = js.add_parser("playbook", help="a routine's playbook")
    q.add_argument("name")
    q = js.add_parser("stop", help="stop a run; its queued steps are dropped")
    q.add_argument("id")
    q.add_argument("reason", nargs="?")
    q = js.add_parser("resume", help="start a stopped run again, optionally with more room")
    q.add_argument("id")
    limits(q)
    q = js.add_parser("queue", help="the steps: running, queued and recent")
    q.add_argument("--last", type=int, default=10)
    q = js.add_parser("step", help="one step's record and the end of its log")
    q.add_argument("id")
    q = js.add_parser("drop", help="take a queued step off its queue")
    q.add_argument("id")
    js.add_parser("kick", help="start the monitor if steps wait and none runs")
    for name in ("install", "uninstall"):
        q = js.add_parser(name, help=f"{name} the systemd path unit that starts the monitor whenever a step is queued")
        q.add_argument("--user", action="store_true", help="the user's systemd instead of the system's")
    p.set_defaults(f=cmd_job)
    p = sub.add_parser("notices", help="what's new for the owner since they last heard (for a prompt hook)")
    p.set_defaults(f=cmd_notices)
    p = sub.add_parser("_monitor", help=argparse.SUPPRESS)  # hands each job's queue its next step
    p.add_argument("--wait-lock", action="store_true")
    p.set_defaults(f=cmd_monitor)
    p = sub.add_parser("_step", help=argparse.SUPPRESS)  # one step, inside its unit
    p.add_argument("id")
    p.set_defaults(f=cmd_step_run)
    p = sub.add_parser("form", help="web forms: read one, preview an approved fill, the owner's profile, files and saved logins")
    fs = p.add_subparsers(dest="form_cmd", required=True)
    q = fs.add_parser("read", help="list a form's fields (reads only)")
    q.add_argument("url")
    q.add_argument("--login")
    q.add_argument("--json", action="store_true", help="what an agent sees: fields + typed answers schema")
    q = fs.add_parser("preview", help="fill a form approval without submitting or uploading; screenshot")
    q.add_argument("id")
    fs.add_parser("files", help="the files a form may attach (resume...)")
    q = fs.add_parser("resume", help="prepare a form again after the owner answered its vault request")
    q.add_argument("request")
    p.set_defaults(f=cmd_form)
    p = sub.add_parser("vault", help="the owner's details and logins, encrypted; asked through a one-time secure page")
    vs = p.add_subparsers(dest="vault_cmd", required=True)
    q = vs.add_parser("ask", help="open a one-time secure page for these items (key, key:secret, login:<site>@<domain>)")
    q.add_argument("items", nargs="+")
    q.add_argument("--why", required=True, help="the page's title: what the answers are for")
    q.add_argument("--login-url")
    vs.add_parser("list", help="saved item names and kinds (never values)")
    vs.add_parser("requests", help="open and past requests, with the link while open")
    vs.add_parser("mcp", help="MCP server for the owner's chat app: asks vault questions as an in-chat form (claude mcp add)")
    q = vs.add_parser("reopen", help="a fresh link for a request that expired (the old one stops working)")
    q.add_argument("request")
    q = vs.add_parser("rm", help="remove an item (the human's word only)")
    q.add_argument("key")
    p.set_defaults(f=cmd_vault)
    p = sub.add_parser("done", help="mark an inbox ask as handled")
    p.add_argument("id")
    p.set_defaults(f=cmd_inbox_done)
    p = sub.add_parser("access", help="turn project ownership into edit locks in each brain's Claude settings")
    p.add_argument("--write", action="store_true")
    p.set_defaults(f=cmd_access)
    p = sub.add_parser("read", help="outline of a markdown file, or one section by heading (saves tokens)")
    p.add_argument("file")
    p.add_argument("heading", nargs="*")
    p.set_defaults(f=cmd_read)
    p = sub.add_parser("table", help="a database's tables, or one table as CSV; --dump rewrites its text dump after a schema change")
    p.add_argument("db")
    p.add_argument("table", nargs="?")
    p.add_argument("--dump", action="store_true")
    p.set_defaults(f=cmd_table)
    p = sub.add_parser("where", help="the section, owner and write rule for each path (routing a fact before writing it)")
    p.add_argument("paths", nargs="+")
    p.add_argument("--as", dest="as_agent", help="whose write rule to show (default: the orchestrator)")
    p.set_defaults(f=cmd_where)
    p = sub.add_parser("context", help="show an agent's default prompt size (or --full)")
    p.add_argument("agent")
    p.add_argument("--full", action="store_true")
    p.set_defaults(f=cmd_context)

    argv = list(sys.argv[1:] if argv is None else argv)
    tail = None
    if "--" in argv:  # a command after `--` is passed through as it is (argparse loses it under subcommands)
        i = argv.index("--")
        argv, tail = argv[:i], argv[i + 1:]
    args, extra = ap.parse_known_args(argv)
    if extra:  # the owner's words may come after options (argparse leaves them over): only `job start|run` takes them
        if getattr(args, "job_cmd", None) not in ("start", "run") or any(x.startswith("-") for x in extra):
            ap.error("unrecognized arguments: " + " ".join(extra))
        args.words = list(args.words or []) + extra
    if tail is not None:
        if not hasattr(args, "words"):
            ap.error("`--` is only for a command job: maind job start <name> --command -- <program> [args...]")
        args.words = list(args.words or []) + tail
    return args.f(args)


if __name__ == "__main__":
    sys.exit(main())
