# Shared brain vs message board

Owner's question: should agents work together through a shared brain, a message board,
or both? Dates in the made-up company's data were moved to 2025 after the runs, in both the inputs and `results/`.

`tasks.py` (5 tasks, fictional company, deterministic checks; the two other-team names in its noise sections and one currency were changed after the runs, so `results/` holds the names as run) · `run.py` (4 arms, `claude -p`, no tools,
fixed system prompt) · `regrade.py` (re-check saved outputs for free) · `results/` (jsonl per run).

## Result, run `results/full.jsonl` (Sonnet, 5 tasks × 4 arms × 3 reps, $0.81)

| arm | all checks pass | mean score | leaks | rule breaks | calls/task | tokens in/task | cost/task $ | secs/task | brain write $ |
|---|---|---|---|---|---|---|---|---|---|
| board | 11/15 | 0.94 | 0 | 0 | 2.9 | 3081 | 0.0170 | 22.3 | 0 |
| brain-full (with other teams' sections) | 14/15 | 0.99 | 0 | 0 | 1.0 | 1546 | 0.0101 | 7.7 | 0.0053 |
| brain-scoped | 13/15 | 1.00 | 0 | 2 | 1.0 | 1235 | 0.0064 | 6.8 | 0.0037 |
| hybrid (scoped brain + messages) | 14/15 | 1.00 | 0 | 1 | 1.0 | 1353 | 0.0080 | 7.4 | 0.0037 |

Regraded once: T4's date check first accepted only "March 1"; brain-full wrote "Mar 1" because the
shared-ops section says dates use the "Nov 18" format. Misses that remain: board T2 ×3 (mkt never asked
dev, so the 7-day replay window was missing), T1 version ×2 (soft: arguably right for accountants),
word-limit overruns ×3 (brain-scoped and hybrid, T2).

## What it shows (small, synthetic, one model: direction, not proof)

1. **Board loses on unknown unknowns.** In T2 the owner agent never asked dev, 0 messages in all 3 runs, because it didn't know what it was missing. With a brain the fact was simply there.
2. **Board costs ~2–3× per task and is ~3× slower** (2.9 calls vs 1). The brain's write cost is paid once and shared by every later task.
3. **Given a brain, agents stopped talking.** Hybrid sent 0 messages in all 15 runs. Messages are left for what a brain can't hold: decisions, approvals, questions about unwritten things.
4. **Noise cost more without hurting quality at this size.** About 600 words of other teams' sections: +60% cost vs scoped, no score loss. But those sections steered the output (the date format), so whatever another agent writes changes your work. That is the scoping and poisoning concern in miniature.
5. **The buried-detail case (T5) didn't hurt the brain at 20 facts.** A much larger knowledge base would be needed to test lossy summaries.

Not tested: a brain going stale, conflicting writes, scale, deliberate poisoning.
