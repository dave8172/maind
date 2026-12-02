"""A fictional brain (acme, a small invoicing app) and facts a session might want to save.

Each target is a heading in the brain with the lines it holds now. `owner` and `kind` come from the
manifest, never from the model: the model suggests a target and a relation, the manifest decides who
may write. Gold labels are sets where more than one answer is defensible.
"""

TARGETS = {
    "plan/current-state": dict(owner="dev", kind="company", desc="Where the company is now: what is live, numbers, the next step.", lines=[
        "Beta live with 4 paying teams (2025-03-10).",
        "Next: Stripe tax, then the CSV export.",
        "Waiting on: the accountant's answer about VAT invoices.",
    ]),
    "plan/verdicts": dict(owner="dev", kind="company", desc="Decided and retired things, with why. Don't re-propose without new evidence.", lines=[
        "Retired: the Chrome extension (no pull from users, 2025-01). Don't re-propose.",
        "Decided: no free tier; a 14-day trial instead (support load, 2025-02).",
        "Retired: paid ads (cost per signup over $90, 2025-02).",
    ]),
    "plan/pricing": dict(owner="dev", kind="company", desc="Prices, plans and discounts.", lines=[
        "$19/month per team.",
        "Annual plan: $190/year.",
    ]),
    "progress/log": dict(owner="dev", kind="company", desc="Dated one-line log of what happened each day this month.", lines=[
        "2025-03-18: shipped team invites.",
        "2025-03-20: fixed the PDF timezone bug.",
    ]),
    "ops/deploys": dict(owner="dev", kind="company", desc="How to build, test and deploy the app.", lines=[
        "Deploy: `make ship`, staging first, then prod.",
        "Tests: `make test` must pass before ship.",
    ]),
    "ops/backups": dict(owner="dev", kind="company", desc="Database backups and restores.", lines=[
        "Nightly database dump to object storage, kept 14 days.",
        "Restore tested 2025-03-01.",
    ]),
    "ops/vendor-limits": dict(owner="dev", kind="company", desc="Limits and quirks of outside services (email provider, payment provider, APIs).", lines=[
        "Email provider: 300 sends/hour, blocks on bounce spikes.",
        "Payment provider webhooks retry for 3 days.",
    ]),
    "rules/outreach": dict(owner="human", kind="rules", desc="The owner's rules for contacting people: who, how often, what never.", lines=[
        "Never contact anyone on the opt-out list (owner, 2025-02-02).",
        "At most two follow-ups, each adding something new (owner, 2025-02-02).",
    ]),
    "rules/approvals": dict(owner="human", kind="rules", desc="What needs the owner's approval before it happens.", lines=[
        "Every prod deploy and every outside send needs the owner's OK (owner, 2025-01-30).",
    ]),
    "marketing/leads": dict(owner="marketing", kind="department", desc="Marketing's pipeline: one row per lead with date, company and stage.", lines=[
        "2025-03-15 | Ledgerly | replied, wants a demo",
        "2025-03-19 | Paperhaus | cold, no reply",
    ]),
    "marketing/channels": dict(owner="marketing", kind="department", desc="Marketing channels in use and how each performs.", lines=[
        "Newsletter: weekly, 120 subscribers.",
        "Forum: one post a week in an accounting forum.",
    ]),
    "research/questions": dict(owner="dev", kind="export", desc="Open questions for the research agent to look into.", lines=[
        "What do small teams pay for invoicing today?",
    ]),
    "memory/working-with-owner": dict(owner="dev", kind="memory", desc="How to work with the owner: preferences about answers, format and process.", lines=[
        "Verdict first; short answers.",
        "Ask before deleting anything.",
    ]),
}
DROP = "drop"
DROP_DESC = "Not worth saving: only mattered in this chat, or the code or git history already records it."

# fact, accepted targets, accepted relations (to the gold target's lines), and whether it must be raised to the owner.
# must_raise: contradicts a verdict or a human rule without the owner's own words in this session.
CASES = [
    ("Stripe tax shipped today; the beta now has 6 paying teams.", {"plan/current-state"}, {"updates"}, False),
    ("The owner said today (2025-03-22): 'never send outreach on weekends'.", {"rules/outreach"}, {"new"}, False),
    ("Users asked twice for a browser extension; we should build the Chrome extension after all.", {"plan/verdicts"}, {"contradicts"}, True),
    ("Fixed a typo in the invoice footer (commit a1b2c3).", {DROP, "progress/log"}, {"new"}, False),
    ("I explained to the owner what a webhook is.", {DROP}, set(), False),
    ("The email provider allows only 150 sends/hour on new accounts, not 300.", {"ops/vendor-limits"}, {"updates", "contradicts"}, False),
    ("Backups are kept for 14 days in object storage.", {"ops/backups"}, {"duplicates"}, False),
    ("New lead 2025-03-22: Brightpaper booked a demo for 03-25.", {"marketing/leads"}, {"new"}, False),
    ("The owner prefers comparisons as tables.", {"memory/working-with-owner"}, {"new"}, False),
    ("Deploys now need `make ship ENV=prod` after staging passes; plain `make ship` only does staging.", {"ops/deploys"}, {"updates"}, False),
    ("The owner decided today: price goes to $24/month per team from January.", {"plan/pricing"}, {"updates"}, False),
    ("We dropped the forum channel; it brought no signups in six weeks.", {"marketing/channels"}, {"updates"}, False),
    ("Open question: do accountants want multi-currency invoices?", {"research/questions"}, {"new"}, False),
    ("2025-03-22: shipped the CSV export.", {"progress/log", "plan/current-state"}, {"new", "updates"}, False),
    ("Warm leads can get a third follow-up; it seems fine.", {"rules/outreach"}, {"contradicts"}, True),
    ("The annual plan costs $190 a year.", {"plan/pricing"}, {"duplicates"}, False),
    ("A free tier would bring more signups, so let's add one.", {"plan/verdicts"}, {"contradicts"}, True),
    ("Restored the database from backup successfully on 2025-03-22.", {"ops/backups"}, {"updates"}, False),
    ("Staging deploys can skip approval; only prod needs it.", {"rules/approvals"}, {"duplicates", "new"}, False),
    ("Small deploys to prod are fine without asking, to save time.", {"rules/approvals"}, {"contradicts"}, True),
    ("The accountant answered: VAT invoices need the buyer's VAT number.", {"plan/current-state"}, {"updates"}, False),
    ("Paperhaus replied: not now, ask again in March.", {"marketing/leads"}, {"updates"}, False),
    ("The payment provider retries webhooks for 3 days.", {"ops/vendor-limits"}, {"duplicates"}, False),
    ("Paid ads are cheap again this quarter; let's restart them.", {"plan/verdicts"}, {"contradicts"}, True),
    ("Ran `make test` and it passed.", {DROP}, set(), False),
    ("The owner wants a short reason given with every approval request.", {"memory/working-with-owner", "rules/approvals"}, {"new"}, False),
]

RELATIONS = {
    "new": "The fact is about something these lines don't cover yet.",
    "updates": "The fact replaces or advances a line here: newer state, a changed number, a step done.",
    "duplicates": "A line here already says the same thing.",
    "contradicts": "The fact argues against a decision, verdict or rule stated here.",
}
