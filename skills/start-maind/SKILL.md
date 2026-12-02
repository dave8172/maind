---
name: start-maind
description: Start using maind in the current folder. Onboards the owner by asking their long-horizon goal first (grow a business, find a job, launch a product, ...), their northstar and how they track progress, the lists they keep, and their hard rules; then designs a shared brain from maind's architecture (sections owned by function, agents scoped to their slice, tables for lists), shows the design, builds it with `maind init`, and offers git. Use when the user says "start using maind", "start using a brain", "use maind for this", "set up maind", "make this a brain", or runs /start-maind.
---

# start-maind

This skill lives in the maind clone (`<clone>/skills/start-maind/`), so the procedure is two folders up.

1. `git -C <clone> pull --ff-only --quiet` (the clone is the source of truth).
2. Follow `<clone>/ONBOARDING.md` exactly, top to bottom. Its design rules are in `<clone>/DESIGN.md` (§14 for onboarding, §1–§3 and §6 before designing).
3. If the folder (or a parent) already has `maind/brain.toml`, don't onboard: run `maind check`, say so, and offer `update-maind` (close) or `dream-maind` (prune).

A gap or a wrong step found while onboarding is fixed in the clone's `ONBOARDING.md` (then committed and pushed there), never patched in this copy or in the owner's brain.
