#!/usr/bin/env python3
"""Regrade a results file with the current checks (free: no model calls). Usage: regrade.py results/X.jsonl"""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tasks import TASKS, grade  # noqa: E402
from run import summary  # noqa: E402
by_id = {t["id"]: t for t in TASKS}
rows = [json.loads(l) for l in open(sys.argv[1])]
for r in rows:
    if "error" not in r:
        r.update(grade(by_id[r["task"]], r["final"] or ""))
print(summary(rows))
for r in rows:
    if "error" not in r and not r["ok"]:
        print(r["task"], r["arm"], "missed", r["missed"], "over" if r["over_length"] else "", r["words"])
