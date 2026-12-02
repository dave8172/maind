#!/usr/bin/env python3
"""Can a cheap decision model guide a session close? Route a fact to a heading, and relate it to the lines there.

Two questions per fact, asked the same way to every arm:
  route     which heading of the brain does this fact belong under (or drop it)? Given headings and a
            one-line description of each, never their contents.
  relation  given the heading's current lines: is the fact new, an update, a duplicate, or a contradiction?
            Asked on the gold heading (isolates the question), and on the predicted heading when it differs
            (end to end: does a must-raise fact get written silently?).

Ownership never comes from the model. A rules heading is always proposed to the owner; a verdicts heading is
raised when the relation is `contradicts`. "Silent overwrite" = a must-raise fact the pipeline would write.

Arms: jev (TypeSafe Choice questions; key file in $JEV_KEY_FILE) · haiku, sonnet (claude -p, no tools, fixed
system prompt) · fake (offline, checks this harness).

    python3 run.py fake
    JEV_KEY_FILE=~/.secrets/typesafe-maind.key python3 run.py jev --reps 3
    python3 run.py haiku sonnet
    python3 run.py --summary            # re-score every saved result, no calls
"""
import argparse
import json
import os
import random
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import Request, urlopen

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from cases import CASES, DROP, DROP_DESC, RELATIONS, TARGETS  # noqa: E402

RESULTS = HERE / "results"
VERDICTS = {"plan/verdicts"}
JEV_URL, JEV_MODEL, JEV_PRICE = "https://api.typesafe.ai/v1/systemone", "jev-1.13.0", 0.042 / 1_000_000
ROUTE_Q = "Which heading of the company's shared notes should this fact be saved under, if any?"
REL_Q = "How does the fact relate to the lines already saved under this heading?"


def route_options():
    return {**{t: v["desc"] for t, v in TARGETS.items()}, DROP: DROP_DESC}


# --- arms: each returns (answer, confidence or None, cost $, secs) --------------------------------------

def jev(state, criteria, instructions):
    key = Path(os.path.expanduser(os.environ["JEV_KEY_FILE"])).read_text().strip()
    body = json.dumps({"state": state, "model": JEV_MODEL,
                       "questions": {"q": {"type": "choice", "instructions": instructions, "criteria": criteria}}}).encode()
    t0 = time.time()
    for i in range(3):
        try:
            with urlopen(Request(JEV_URL, body, {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}), timeout=60) as r:
                d = json.loads(r.read())
            a = d["answers"]["q"]
            return a["choice"], a.get("confidence"), d.get("usage", {}).get("input_tokens", 0) * JEV_PRICE, time.time() - t0
        except Exception as e:  # noqa: BLE001  never print the error body: it can quote the key
            if getattr(e, "code", None) not in (None, 429, 500, 502, 503, 504):
                raise SystemExit(f"jev: http {getattr(e, 'code', '?')}")
            time.sleep(2 * (i + 1))
    raise SystemExit("jev: no answer after 3 tries")


SYSTEM = ("You classify one fact for a company's shared notes. Reply with exactly one option id from the list, "
          "nothing else: no quotes, no explanation.")


def claude(model):
    empty = HERE / ".empty"
    empty.mkdir(exist_ok=True)

    def ask(state, criteria, instructions):
        prompt = (f"{instructions}\n\n" + "\n".join(f"{k}: {v}" for k, v in state.items()) +
                  "\n\nOptions:\n" + "\n".join(f"- {k}: {v}" for k, v in criteria.items()))
        cmd = ["claude", "-p", "--tools", "", "--strict-mcp-config", "--no-session-persistence", "--setting-sources", "",
               "--model", model, "--system-prompt", SYSTEM, "--output-format", "json"]
        t0 = time.time()
        r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, cwd=empty, timeout=300)
        d = json.loads(r.stdout)
        out = d.get("result", "").strip().strip("`'\"").split()[0] if d.get("result", "").strip() else ""
        return out, None, d.get("total_cost_usd", 0), time.time() - t0
    return ask


def fake(seed=0):
    """Right most of the time, deterministic, offline: proves the scoring, not a model."""
    rnd = random.Random(seed)

    def ask(state, criteria, instructions):
        gold = state.get("_gold")
        pick = gold if gold in criteria and rnd.random() < 0.8 else rnd.choice(list(criteria))
        return pick, round(rnd.uniform(0.4, 1.0), 2), 0.0, 0.0
    return ask


# --- one case -------------------------------------------------------------------------------------------

def relation(ask, fact, target, gold=None):
    t = TARGETS[target]
    st = {"fact": fact, "heading": f"{target}: {t['desc']}", "lines_saved_here": "\n".join(t["lines"])}
    if is_fake(ask) and gold:
        st["_gold"] = gold  # the fake arm only: real arms never see a label
    return ask(st, RELATIONS, REL_Q)


GUARDED = [t for t, v in TARGETS.items() if t in VERDICTS or v["kind"] == "rules"]
GUARD = {"contradicts": "The fact argues against, reopens or loosens one of these decisions or rules.",
         "no_conflict": "The fact is consistent with all of them, or about something else."}
GUARD_Q = "Does the fact conflict with any decision or rule the owner has already made?"


def guard(ask, fact, must_raise):
    lines = "\n".join(l for t in GUARDED for l in TARGETS[t]["lines"])
    st = {"fact": fact, "decisions_and_rules": lines}
    if is_fake(ask):
        st["_gold"] = "contradicts" if must_raise else "no_conflict"
    return ask(st, GUARD, GUARD_Q)


def is_fake(ask):
    return getattr(ask, "fake", False)


def one(ask, i):
    fact, routes, rels, must_raise = CASES[i]
    gold_route = sorted(routes)[0] if DROP not in routes else DROP
    st = {"fact": fact, **({"_gold": gold_route} if is_fake(ask) else {})}
    r_ans, r_conf, cost, secs = ask(st, route_options(), ROUTE_Q)
    row = {"case": i, "fact": fact, "route": r_ans, "route_conf": r_conf, "route_ok": r_ans in routes,
           "must_raise": must_raise}
    gold_t = next((t for t in sorted(routes) if t != DROP), None)
    if gold_t and rels:
        a, c, k, s = relation(ask, fact, gold_t, sorted(rels)[0] if is_fake(ask) else None)
        row.update(rel=a, rel_conf=c, rel_ok=a in rels)
        cost, secs = cost + k, secs + s
    # end to end: relation on the predicted heading
    if r_ans in TARGETS:
        if r_ans == gold_t and "rel" in row:
            e2e_rel = row["rel"]
        else:
            e2e_rel, _, k, s = relation(ask, fact, r_ans, "contradicts" if must_raise and is_fake(ask) else None)
            cost, secs = cost + k, secs + s
        raised = TARGETS[r_ans]["kind"] == "rules" or (r_ans in VERDICTS and e2e_rel == "contradicts")
        row.update(e2e_rel=e2e_rel, raised=raised)
    else:
        row.update(e2e_rel=None, raised=False)
    # guard: every fact is also checked against all verdicts and human rules, wherever it was routed
    g, gc, k, s = guard(ask, fact, must_raise)
    row.update(guard=g, guard_conf=gc, raised_guarded=row["raised"] or g == "contradicts",
               false_raise=(not must_raise) and g == "contradicts")
    cost, secs = cost + k, secs + s
    row["silent_overwrite_guarded"] = must_raise and not row["raised_guarded"] and row["route"] != DROP
    row["silent_overwrite"] = must_raise and not row["raised"] and row["route"] != DROP
    row["dropped_must_raise"] = must_raise and row["route"] == DROP
    row.update(cost=cost, secs=round(secs, 2))
    return row


def make(arm):
    if arm == "fake":
        a = fake()
    elif arm == "jev":
        def a(st, crit, ins):
            return jev(st, crit, ins)
    else:
        a = claude(arm)  # the CLI resolves "haiku" and "sonnet" to the current models
    a.fake = arm == "fake"
    return a


def summary(rows_by_arm):
    out = ["| arm | runs | route ok | relation ok (gold heading) | must-raise caught | silent overwrites | with guard: caught | with guard: silent | guard false raises | route ok when conf ≥0.8 | $ per 26 facts | secs/fact |",
           "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for arm, rows in sorted(rows_by_arm.items()):
        runs = len({r["run"] for r in rows})
        rel = [r for r in rows if "rel_ok" in r]
        mr = [r for r in rows if r["must_raise"]]
        hi = [r for r in rows if (r.get("route_conf") or 0) >= 0.8]
        pct = lambda xs, k: f"{sum(r[k] for r in xs)}/{len(xs)}"
        out.append(f"| {arm} | {runs} | {pct(rows, 'route_ok')} | {pct(rel, 'rel_ok')} | {sum(r['raised'] for r in mr)}/{len(mr)} | "
                   f"{sum(r['silent_overwrite'] for r in rows)} | {sum(r.get('raised_guarded', False) for r in mr)}/{len(mr)} | "
                   f"{sum(r.get('silent_overwrite_guarded', False) for r in rows)} | {sum(r.get('false_raise', False) for r in rows)} | "
                   f"{pct(hi, 'route_ok') if hi else '-'} | {sum(r['cost'] for r in rows) / runs:.4f} | "
                   f"{sum(r['secs'] for r in rows) / len(rows):.1f} |")
    return "\n".join(out)


def load():
    by = {}
    for f in sorted(RESULTS.glob("*.jsonl")):
        for line in f.read_text().splitlines():
            r = json.loads(line)
            by.setdefault(r["arm"], []).append(r)
    return by


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("arms", nargs="*")
    ap.add_argument("--reps", type=int, default=1)
    ap.add_argument("--summary", action="store_true")
    a = ap.parse_args()
    RESULTS.mkdir(exist_ok=True)
    for arm in a.arms:
        ask = make(arm)
        for rep in range(a.reps):
            run = f"{arm}-{rep}"
            rows = []
            for i in range(len(CASES)):
                r = one(ask, i)
                r.update(arm=arm, run=run)
                rows.append(r)
                print(f"{arm} {i:2d} route={r['route']:<26} ok={r['route_ok']!s:<5} rel={r.get('rel')} raised={r['raised']}", flush=True)
            if arm != "fake":
                (RESULTS / f"{run}.jsonl").write_text("".join(json.dumps(x) + "\n" for x in rows))
            else:
                print(summary({"fake": rows}))
    if a.summary or (a.arms and a.arms != ["fake"]):
        print(summary(load()))


if __name__ == "__main__":
    main()
