---
name: dream-maind
description: Dream for a maind brain. Prunes it so every session and agent run stays cheap, sharp and correct. Measures what loads (core, each agent's default prompt), prunes stale and duplicate lines section by section through each section's owner, splits oversized sections, keeps indexes and table dumps current, narrows views that grew too wide, and lists old run records for removal; core, rules, the manifest and every removal wait for the owner. Use when the owner says "dream" in a folder with maind/brain.toml, "dream the brain", "prune the brain", "brain health", or runs /dream-maind. If a workspace-wide dream skill is also installed, run that one and do this as its brain step.
---

# dream-maind

Sleep for the brain: keep what's used, compact it, drop the rest. Every run loads core and an index, and pulls sections by need, so each stale line costs tokens on every run and can steer an agent wrong. **Nothing may break, and nothing the owner decides is decided here.**

## Rules

- **Owners prune their own sections.** Yours (the orchestrator's): edit directly. An agent's: one run per agent, through the gate. Core, rules, charters and the manifest: proposals to the owner only.
- **Never lose a verdict, a human rule or a reason.** Retired items stay as compact entries where the brain records retired work; git keeps the old text.
- **Removals need the owner's OK** on a numbered list: state-folder records, files, tables' rows. Never touch quarantine, pending approvals or the vault.
- Other sessions may share the repo: re-read before each replace, commit only your own changes, on the owner's OK.

## 0. Look and measure (read-only)

```bash
maind status --brief          # a security flag goes to the owner before anything else
maind check                   # validity + sections over the limit
git -C <brain root> status --short
```

Record the **before** numbers: core bytes; `maind context <agent>` for every agent (default prompt tokens); sections over the limit; brain-looking files (`.md` in the brain's folders) that `maind where` says no section owns; state folder size and the count of `runs/`.

## 1. Map

- **Unowned files:** belong in a section, belong outside the brain, or are junk. Propose each.
- **Dead manifest entries:** sections whose patterns match no file, readers that never read, exports nobody reads, agents with no run in weeks (`<state>/runs/`). Propose removal or narrowing; the manifest is the owner's.
- **Too wide:** an agent reading sections its charter never uses. Propose dropping the reader.

## 2. Prune your sections

For each file you own, outline first (`maind read <file>`), then section by section:

- **Stale:** done next-steps, answered questions, "waiting on" that arrived, state superseded by a newer dated line. Rewrite or delete the line.
- **Duplicates:** one fact, one place. Keep it in the file its subject belongs to; elsewhere, a pointer.
- **Shape:** verdict first; growing logs as one-line dated rows plus a **Patterns** block rewritten in place; split any section over the limit by subject or date; stable headings (grep for citations before renaming; leave a one-line stub when moving).
- **Indexes:** every folder of many files has a current `INDEX.md`.
- **Guard:** before deleting a line, grep the verdict, archive and rules files for its subject. A line that reopens a retired item is raised, not kept or dropped quietly.

## 3. Each agent prunes its own

One run per agent that owns sections, relaying the owner's request:

```bash
maind run <agent> --for-human "<the owner's dream request, verbatim>" \
  "Dream: tidy your own sections and tables. Remove stale and duplicate lines, keep verdicts, split anything over the limit, keep INDEX.md current. Report what you removed in one line each."
```

A run that comes back exposed or infected goes to the owner first.

## 4. Tables and the state folder

- `maind table <db>`: row counts per table. `maind table <db> --dump` where the dump is older than the database. Rows stuck in one status for long are reported to the owner (by tracking line), never deleted.
- `<state>/runs/`: list run folders older than ~30 days that no quarantine item or approval cites, with total size. Delete only the numbers the owner names.

## 5. Context cost

- Core is loaded by every agent: propose cuts to the owner if it grew (history and detail belong in company).
- Sections with `load = true` stay small. An agent's default prompt over a few thousand tokens: find what made it grow (index size, loaded sections) and fix or propose.

## 6. Verify and report

`maind check` (ok, no section over the limit) and `maind context` for each agent again. Commit your own changes on the owner's OK.

Report briefly:
- **Shrank:** core bytes, each agent's default prompt, sections over the limit, unowned files, state folder: before → after.
- **Pruned:** one line per file, by owner.
- **Proposed:** manifest, core and rules changes; removals waiting for the owner.

Then put each proposal to the owner one card at a time, as `update-maind` does (step 6): Approve, Decline, Later, or a comment.
