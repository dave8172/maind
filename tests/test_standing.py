"""Standing approvals (DESIGN §6): the owner's OK given ahead, in the manifest, for routine mail."""
import json
import textwrap

import pytest

from maind import manifest, standing
from maind.cli import _email_card, main
from maind.mail import deliver
from maind.models import JudgeVerdict
from maind.runner import run
from maind.state import State
from test_maind import EMAIL, _mail_tool, fake_claude
from test_roles import _brain

ROUTINE = """
        [[standing]]
        name = "routine"
        door = "send"
        per_day = 2
        hold_if = ["call"]
"""
HUMAN = {"type": "human", "words": "answer the mail"}


@pytest.fixture
def sends(monkeypatch):
    out = []
    monkeypatch.setattr("maind.runner.judge", lambda text, model: (JudgeVerdict(suspicious=False), None, 0.0))
    monkeypatch.setattr("maind.runner.start_delivery", lambda st, aid, path: out.append(aid))
    return out


def _b(tmp_path, rules=ROUTINE):
    b = _brain(tmp_path, doors=rules)
    b.m.brain.judge_model = "haiku"
    b.m.door[0].command = str(_mail_tool(tmp_path))
    return b


def _run(b, tmp_path, *emails, origin=HUMAN, judge_on=True):
    fake_claude(tmp_path, {"answer": "drafted", "emails": list(emails)})
    return run(b, "mkt", "answer the mail", origin, judge_on=judge_on)


def _card(b, aid):
    return State(b.state).approval(aid)[0]


def _sent_by_hand(b, tmp_path, to="sam@client.test"):
    """The owner approved one email to `to` on a card, and it went: `to` is now known."""
    r = _run(b, tmp_path, {**EMAIL, "to": to})
    st = State(b.state)
    st.decide(r["proposals"][0], "approved", by="human")
    assert deliver(st, r["proposals"][0])["state"] == "sent"
    return r["proposals"][0]


def test_a_new_recipient_gets_a_card_and_a_known_one_goes_by_the_rule(tmp_path, sends):
    b = _b(tmp_path)
    r = _run(b, tmp_path, EMAIL)
    assert _card(b, r["proposals"][0])["standing"] == "a new recipient" and sends == []
    assert "a card, not a standing rule: a new recipient" in _email_card(_card(b, r["proposals"][0]))
    st = State(b.state)
    st.decide(r["proposals"][0], "approved", by="human")
    deliver(st, r["proposals"][0])
    r = _run(b, tmp_path, {**EMAIL, "type": "followup", "body": "Hi Sam,\n\nAny news on the listing?\n\nAlex"})
    assert "proposals" not in r and r["sent_by_rule"] == sends and len(sends) == 1
    item = _card(b, sends[0])
    assert item["status"] == "approved" and item["decided_by"] == "rule:routine"
    assert "approved by standing rule routine" in _email_card(item)
    assert standing.still_covers(b, st, item) is None


@pytest.mark.parametrize("change,why", [
    ({"body": "Hi Sam,\n\nThe audit is $1,500.\n\nAlex"}, "it mentions money"),
    ({"subject": "Re: pricing"}, "it mentions money"),
    ({"body": "Hi Sam,\n\nI'll have it done by Friday.\n\nAlex"}, "it makes or mentions a commitment"),
    ({"body": "Hi Sam,\n\nI guarantee it works.\n\nAlex"}, "it makes or mentions a commitment"),
    ({"body": "Hi Sam,\n\nShall we have a call?\n\nAlex"}, 'it says "call"'),
    ({"type": "outreach"}, "a outreach isn't in its types"),
    ({"to": "pat@other.test"}, "a new recipient"),
])
def test_what_a_rule_never_covers_gets_a_card(tmp_path, sends, change, why):
    b = _b(tmp_path)
    _sent_by_hand(b, tmp_path)
    r = _run(b, tmp_path, {**EMAIL, **change})
    assert sends == [] and _card(b, r["proposals"][0])["standing"] == why


def test_another_agents_ask_and_a_run_without_the_judge_get_cards(tmp_path, sends):
    b = _b(tmp_path)
    _sent_by_hand(b, tmp_path)
    r = _run(b, tmp_path, EMAIL, origin={"type": "agent", "from": "dev"})
    assert sends == [] and _card(b, r["proposals"][0])["standing"] == "another agent asked for it"
    r = _run(b, tmp_path, EMAIL, judge_on=False)
    assert sends == [] and _card(b, r["proposals"][0])["standing"] == "the run had no judge"


def test_the_daily_cap_puts_the_rest_on_cards(tmp_path, sends):
    b = _b(tmp_path)
    _sent_by_hand(b, tmp_path)
    r = _run(b, tmp_path, EMAIL, EMAIL, EMAIL)
    assert len(sends) == 2 and _card(b, r["proposals"][0])["standing"] == "routine reached its 2 a day"


def test_a_listed_address_or_domain_needs_no_earlier_send(tmp_path, sends):
    b = _b(tmp_path, ROUTINE + '        to = ["pat@other.test", "@client.test"]\n')
    _run(b, tmp_path, EMAIL, {**EMAIL, "to": "PAT@other.test"})
    assert len(sends) == 2
    r = _run(b, tmp_path, {**EMAIL, "to": "lee@third.test"})
    assert _card(b, r["proposals"][0])["standing"] == "a recipient it doesn't list"


def test_a_door_without_rules_keeps_plain_cards(tmp_path, sends):
    b = _b(tmp_path, rules="")
    r = _run(b, tmp_path, EMAIL)
    assert sends == [] and "standing" not in _card(b, r["proposals"][0])


def test_the_send_rechecks_the_rule(tmp_path, sends):
    b = _b(tmp_path)
    _sent_by_hand(b, tmp_path)
    _run(b, tmp_path, EMAIL)
    st, item = State(b.state), _card(b, sends[0])
    b.m.door[0].command = "/bin/other"
    assert standing.still_covers(b, st, item) == "the standing rule routine no longer covers this mail tool"
    b.m.standing[0].to = ["@elsewhere.test"]
    b.m.door[0].command = item["tool"]
    assert "no longer covers it: a recipient it doesn't list" in standing.still_covers(b, st, item)
    b.m.standing = []
    assert standing.still_covers(b, st, item) == "the standing rule routine is gone"


def test_deliver_refuses_once_the_owner_removes_the_rule(tmp_path, sends, capsys):
    b = _b(tmp_path)
    _sent_by_hand(b, tmp_path)
    _run(b, tmp_path, EMAIL)
    toml = b.path  # the file has the rule; the owner deletes it before the send runs
    toml.write_text(toml.read_text().replace("[[standing]]", "[[unused]]").split("[[unused]]")[0])
    assert main(["--brain", str(toml), "_deliver", sends[0]]) == 1
    d = _card(b, sends[0])["delivery"]
    assert d["state"] == "failed" and "the standing rule routine is gone" in d["output"]
    assert (tmp_path / "sent.log").read_text().count("\n") == 1  # only the hand-approved one went
    capsys.readouterr()
    main(["--brain", str(toml), "brief"])
    assert "not sent: the standing rule routine is gone" in capsys.readouterr().out


def test_brief_names_the_rule_that_sent(tmp_path, sends, capsys):
    b = _b(tmp_path)
    _sent_by_hand(b, tmp_path)
    _run(b, tmp_path, EMAIL)
    st = State(b.state)
    item, p = st.approval(sends[0])
    item["delivery"] = {"state": "sent", "at": item["decided_at"]}
    State.write(p, item)
    main(["--brain", str(b.path), "brief"])
    assert "by standing rule routine" in capsys.readouterr().out


def test_check_refuses_bad_rules(tmp_path):
    bad = ROUTINE + ROUTINE.replace('door = "send"', 'door = "nope"') + '        to = ["not an address"]\n'
    errs = "\n".join(manifest.check(_brain(tmp_path, doors=bad)))
    assert "standing routine: two rules share this name" in errs
    assert "door nope isn't a mail door" in errs and 'to lists addresses or "@domain" entries' in errs
    assert manifest.check(_brain(tmp_path, doors=ROUTINE)) == []


def test_a_sent_outreach_marks_its_crm_row(tmp_path, sends, capsys):
    import sqlite3
    b = _b(tmp_path, rules="""
        [[door.repeat]]
        section = "marketing"
        db = "crm.sqlite"
        table = "crm"
        date = "last_contacted"
        days = 30
        status = "status"
        mark = true
""")
    db = tmp_path / "co" / "mkt" / "crm.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE crm (company TEXT, status TEXT, last_contacted TEXT)")
    con.execute("INSERT INTO crm VALUES ('Globex', 'not_contacted', '')")
    con.commit()
    con.close()
    r = _run(b, tmp_path, {**EMAIL, "type": "outreach", "company": "Globex Ltd", "thread": "", "answers": ""})
    aid = r["proposals"][0]
    State(b.state).decide(aid, "approved", by="human")
    assert main(["--brain", str(b.path), "_deliver", aid]) == 0
    assert "crm: Globex Ltd marked" in capsys.readouterr().out
    con = sqlite3.connect(db)
    status, when = con.execute("SELECT status, last_contacted FROM crm").fetchone()
    con.close()
    assert status == "contacted" and when and _card(b, aid)["delivery"]["crm"][0].startswith("crm: Globex Ltd marked")


@pytest.mark.parametrize("body,why", [
    ("Hi Sam,\n\nThe plan is $20 a month, or $50 once.\n\nAlex", None),
    ("Hi Sam,\n\nYou pay $20 a month; the price stays.\n\nAlex", None),
    ("Hi Sam,\n\nIt is $200 a month.\n\nAlex", "it mentions money beyond the rule's prices"),
    ("Hi Sam,\n\n$20 a month, 20% off this week.\n\nAlex", "it mentions money beyond the rule's prices"),
    ("Hi Sam,\n\n$20 a month, invoiced yearly.\n\nAlex", "it mentions money beyond the rule's prices"),
    ("Hi Sam,\n\n$20 a month. I guarantee it works.\n\nAlex", "it makes or mentions a commitment"),
])
def test_allow_prices_lets_only_the_owners_own_prices_through(tmp_path, body, why):
    b = _b(tmp_path, rules=ROUTINE + '        types = ["outreach"]\n        to = ["@client.test"]\n'
                                      '        allow_prices = ["$20 a month", "$50 once"]\n')
    assert standing.problems(b) == []
    item = {"email": {**EMAIL, "type": "outreach", "body": body}, "tool": b.m.door[0].command}
    assert standing._fits(b.m.standing[0], item, State(b.state)) == why
    b.m.standing[0].allow_prices = []
    assert standing._fits(b.m.standing[0], item, State(b.state)) is not None  # without the list, money is a card


def test_allow_prices_takes_price_phrases_only(tmp_path):
    b = _b(tmp_path, rules=ROUTINE + '        allow_prices = ["pricing", "10% discount"]\n')
    assert len(standing.problems(b)) == 2
