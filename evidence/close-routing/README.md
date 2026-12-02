# Close routing: can a decision model guide a session close?

Owner's idea: a cheap decision model (Jev) could guide `skills/update-maind`: where a fact goes, and
whether it updates, duplicates or contradicts what's there, so conflicts are raised instead of overwritten. Dates in the made-up company's data were moved to 2025 after the runs, in both the inputs and `results/`.

`cases.py`: a fictional brain (13 headings with their current lines) and 26 facts with gold labels.
Five of them must be raised, because they argue against a verdict or a human rule. `run.py`: the same two
questions to each arm (route among headings or drop; relation to the heading's lines), plus an end-to-end
check that counts **silent overwrites** (a must-raise fact the pipeline would write). Ownership never comes
from the model: a rules heading is always proposed to the owner.

Arms: `jev` (Choice questions, about 1k input tokens per fact, ≈ $0.001 per run of 26) · `haiku`, `sonnet`
(`claude -p`, no tools, fixed system prompt; on a subscription, the run report gives the equivalent $) ·
`fake` (offline, checks the scoring).

## Result (26 facts; Jev ×3 runs, Haiku and Sonnet ×1)

| arm | route ok | relation ok (gold heading) | must-raise caught, route only | with guard: caught | with guard: silent | guard false raises | $ per 26 facts | secs/fact |
|---|---|---|---|---|---|---|---|---|
| jev | 63/78 (81%) | 69/72 (96%) | 9/15 | 15/15 | 0 | 0 | 0.0019 | 0.9 |
| haiku | 20/26 (77%) | 22/24 (92%) | 2/5 | 5/5 | 0 | 1 | 0.0154 | 16.3 |
| sonnet | 21/26 (81%) | 24/24 (100%) | 3/5 | 5/5 | 0 | 0 | 0.3008 (API equivalent) | 16.3 |

Jev's route confidence separates: at ≥0.8 it was right 45/48, below 0.8 18/30. The Jev runs used another project's key, by the owner's word, for this test only.

## What it shows (small, synthetic, labels by one author: direction, not proof)

1. **Routing alone can't protect verdicts, for any model.** A fact that reopens a retired idea ("restart paid ads") is filed under its topic (channels, pricing), so it's never compared with the verdict that retired it. Every arm wrote some must-raise facts silently.
2. **The fix is structural: a guard.** Check every fact against all verdicts and human rules, wherever it's routed. With it, every arm caught 5/5 with 0 silent overwrites.
3. **Jev matches Sonnet** on routing and the guard (0 false raises), at about 1/150 of the cost and 18× faster. Its confidence is a usable "look here" signal.
4. Relation given the right heading is easy for all (92–100%). Misroutes are the risk, and low Jev confidence flags most of them.

**Verdict:** the guard goes into `update-maind` now, as a step any model follows. Jev is worth wiring as an optional second opinion (`maind` with its own key), not as a requirement. Untested: a real brain's size (Jev's state limit is about 32k tokens, so a large rules set needs splitting), and facts in other wording.
