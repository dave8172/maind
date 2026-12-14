"""Standing approvals: the owner's OK given ahead, in the manifest, for routine mail (DESIGN §6).

The manifest is a rules file only the owner changes, so a rule there is the owner's word, not an agent's.
A rule covers an email only when every check below passes; anything else becomes a card, as without rules.
Code decides, never a model. A covered email is approved as `decided_by: rule:<name>` and sent like any other;
the send re-checks that the rule still stands, so deleting a rule stops what it hadn't sent yet.
"""
from __future__ import annotations

import re
import time
from datetime import datetime

from . import roles

# Money and commitments always go on a card. Broad on purpose: a false match only costs a card.
AMOUNT = r"[$€£₹¥]\s?\d|\b\d[\d,.]*\s?(k|usd|eur|gbp|inr|dollars?|euros?|pounds|rupees?)\b"
DEAL = r"\b(invoice\w*|quote[sd]?|discount\w*|coupon\w*|promo\w*|payment\w*|paid)\b|\d\s?%"  # held even under allow_prices
MONEY = re.compile(rf"{AMOUNT}|{DEAL}|\b(price|pricing|priced|pay|fee|fees|rate|rates|budget|cost|costs)\b", re.I)
PRICED = re.compile(rf"{AMOUNT}|{DEAL}", re.I)  # with the rule's own prices taken out first


def _without(text: str, phrases: list[str]) -> str:
    """The text with the owner's listed price phrases taken out ("$20 a month" never matches inside "$200 a month")."""
    for x in phrases:
        text = re.sub(rf"(?<![\w.,]){re.escape(x)}(?![\w]|[.,]\d)", " ", text, flags=re.I)
    return text
COMMIT = re.compile(r"\b(guarantee\w*|contract\w*|agreement|agree|sign|signed|commit\w*|promise\w*|deadline\w*|"
                    r"refund\w*|deliver(ed|y)? by|by (monday|tuesday|wednesday|thursday|friday|saturday|sunday|tomorrow|end of))\b", re.I)


def problems(b) -> list[str]:
    errs, seen = [], set()
    for r in b.m.standing:
        if r.name in seen:
            errs.append(f"standing {r.name}: two rules share this name")
        seen.add(r.name)
        d = next((d for d in b.m.door if d.name == r.door), None)
        if d is None or d.kind != "mail":
            errs.append(f"standing {r.name}: door {r.door} isn't a mail door in this brain; standing rules cover mail only")
        if isinstance(r.to, list) and not all(re.fullmatch(r"[^@\s]+@[^@\s]+|@[^@\s]+", x) for x in r.to):
            errs.append(f"standing {r.name}: to lists addresses or \"@domain\" entries, or is \"known\"")
        for x in r.allow_prices:
            if not re.search(AMOUNT, x, re.I) or re.search(DEAL, x, re.I) or len(x) > 60:
                errs.append(f"standing {r.name}: allow_prices takes exact price phrases with an amount (\"$20 a month\"), not {x!r}")
    return errs


def _when(item: dict) -> float:
    return datetime.fromisoformat(item["decided_at"].replace("Z", "+00:00")).timestamp()


def _done(st) -> list[dict]:
    return [st.read(p) for p in (st.root / "approvals" / "done").glob("a-*.json")]


def known(st, tool: str) -> set[str]:
    """Addresses this mail tool sent to on the owner's own card."""
    return {i["email"]["to"].strip().lower() for i in _done(st)
            if i.get("kind") == "email" and i.get("decided_by") == "human" and i.get("tool") == tool
            and (i.get("delivery") or {}).get("state") == "sent"}


def _fits(r, item: dict, st) -> str | None:
    """Why this rule doesn't cover the email, or None when it does (the daily cap aside)."""
    e = item["email"]
    if e["type"] not in r.types:
        return f"a {e['type']} isn't in its types"
    to = e["to"].strip().lower()
    if r.to == "known":
        if to not in known(st, item.get("tool")):
            return "a new recipient"
    elif not any(to == x.lower() or (x.startswith("@") and to.endswith(x.lower())) for x in r.to):
        return "a recipient it doesn't list"
    text = f"{e['subject']}\n{e['body']}"
    if (PRICED.search(_without(text, r.allow_prices)) if r.allow_prices else MONEY.search(text)):
        return "it mentions money" + (" beyond the rule's prices" if r.allow_prices else "")
    if COMMIT.search(text):
        return "it makes or mentions a commitment"
    for w in r.hold_if:
        if re.search(rf"\b{re.escape(w)}\b", text, re.I):
            return f"it says \"{w}\""
    return None


def cover(b, st, agent, item: dict, origin: dict, judged: bool) -> tuple[str | None, str | None]:
    """(rule name, None) when a standing rule covers this email card; (None, why it's a card) otherwise.
    Only the owner's own request (or a run they approved) counts, and only with the judge on."""
    door = roles.door_of(b, agent.name, "mail")
    rules = [r for r in b.m.standing if door and r.door == door.name]
    if not rules:
        return None, None
    if origin.get("type") not in ("human", "approval"):
        return None, "another agent asked for it"
    if not judged:
        return None, "the run had no judge"
    why = None
    for r in rules:
        why = _fits(r, item, st)
        if why:
            continue
        cutoff = time.time() - 86400
        if sum(1 for i in _done(st) if i.get("decided_by") == f"rule:{r.name}" and _when(i) > cutoff) >= r.per_day:
            why = f"{r.name} reached its {r.per_day} a day"
            continue
        return r.name, None
    return None, why


def still_covers(b, st, item: dict) -> str | None:
    """At send time: why a rule-approved email may no longer go, or None. A rule the owner removed or changed
    stops what it hadn't sent."""
    name = (item.get("decided_by") or "").removeprefix("rule:")
    r = next((r for r in b.m.standing if r.name == name), None)
    if r is None:
        return f"the standing rule {name} is gone"
    door = next((d for d in b.m.door if d.name == r.door), None)
    if door is None or door.command.strip() != item.get("tool"):
        return f"the standing rule {name} no longer covers this mail tool"
    why = _fits(r, item, st)
    return f"the standing rule {name} no longer covers it: {why}" if why else None
