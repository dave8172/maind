"""Approval cards: one shape for every kind, four choices, the same card in the terminal and as an in-chat form."""
import io
import json

from maind import cards
from tests.test_maind import brain  # noqa: F401  the shared brain fixture
from maind.cli import decide, main
from maind.state import State
from maind.vault_mcp import Server, handle

KINDS = [
    {"kind": "email", "doer": "mkt", "status": "pending", "sha": "abc123",
     "email": {"type": "outreach", "from": "me@acme.dev", "to": "ceo@example.com", "subject": "Hello", "body": "Hi\nSam", "why": "launch"}},
    {"kind": "form", "doer": "mkt", "status": "pending",
     "form": {"company": "Acme", "role": "Agent Engineer", "url": "https://example.com/apply", "title": "Apply", "answers": {"Name": "Sam"}, "fields": 1}},
    {"kind": "door", "doer": "mkt", "status": "pending", "door": "post", "door_kind": "post", "run": "r-1", "sha": "s",
     "payload": {"text": "A post", "why": "w"}, "why": "w"},
    {"kind": "implication", "doer": "mkt", "status": "pending", "origin": {"type": "agent", "from": "research"}, "text": "Drop Austria"},
    {"kind": "action", "doer": "human", "status": "pending", "text": "Sam updates the bio", "why": "asked"},
]


def test_every_kind_has_the_same_shape():
    for a in KINDS:
        text = cards.render({"id": "a-1", **a})
        lines = text.splitlines()
        assert lines[0].startswith("approval card · a-1 · ") and lines[1].startswith("by:")
        assert "--- exactly what happens ---" in lines and "--- end ---" in lines
        assert lines[-1] == "choose: maind approve | later | decline | never a-1 [comment]"
        assert not text.lstrip().startswith("{")  # never raw JSON


def test_card_text_is_cleaned():
    a = {"id": "a-2", "kind": "action", "doer": "x\x1b[31m", "status": "pending", "text": "ok\x07", "why": "line\nbreak"}
    text = cards.render(a)
    assert "\x1b" not in text and "\x07" not in text and "why:   line break" in text


def _action(st, text="Sam updates the bio"):
    return st.propose({"kind": "action", "doer": "human", "origin": {"type": "agent", "from": "mkt"}, "text": text})


def test_decline_is_this_one_never_is_for_good(brain):
    st = State(brain.state)
    decide(brain, _action(st), "decline", "not now")
    assert len(st.pending()) == 0
    again = _action(st)
    assert [p["id"] for p in st.pending()] == [again]  # a plain decline may come again
    decide(brain, again, "never", "no bio changes")
    third = _action(st)
    assert st.pending() == [] and State(brain.state).approval(third)[0]["decided_by"] == "rule:declined-before"


def test_a_decline_that_doesnt_say_never_is_plain_and_never_can_be_undone(brain, capsys):
    st = State(brain.state)
    old = _action(st)
    st.decide(old, "declined", "add a pitch", by="human")  # a card from before 0.3.1: no `never` field
    assert "never" not in st.approval(old)[0]
    again = _action(st)
    assert [p["id"] for p in st.pending()] == [again]  # the fix the note asked for reaches the owner
    decide(brain, again, "never", "no bio changes")
    assert st.pending() == [] and st.approval(_action(st))[0]["decided_by"] == "rule:declined-before"
    assert main(["--brain", str(brain.path), "ask-again", old]) == 1  # not a "never": nothing to undo
    assert main(["--brain", str(brain.path), "ask-again", again]) == 0
    item = st.approval(again)[0]
    assert item["status"] == "declined" and item["never"] is False and item["asked_again"]
    back = _action(st)
    assert [p["id"] for p in st.pending()] == [back]


def _email(st, body, subject="Re: your question", to="sam@example.com"):
    return st.propose({"kind": "email", "doer": "mkt", "origin": {"type": "agent", "from": "mkt"},
                       "text": f"reply to {to}: {subject}", "email": {"to": to, "subject": subject, "body": body}})


def test_never_on_one_email_doesnt_block_the_thread(brain):
    st = State(brain.state)
    decide(brain, _email(st, "Thanks, here is the link."), "never", "wrong tone")
    assert st.approval(_email(st, "thanks,  here is the link."))[0]["decided_by"] == "rule:declined-before"
    later = _email(st, "Following up on the trial you asked about.")  # same recipient and subject, another email
    assert [p["id"] for p in st.pending()] == [later]


def test_later_keeps_it_pending_and_tells_again(brain):
    st = State(brain.state)
    aid = _action(st)
    item, p = st.approval(aid)
    item["noticed"] = "2026-12-04T00:00:00Z"
    State.write(p, item)
    assert decide(brain, aid, "later", "after the call") == [f"{aid}: asked again at the next session"]
    item, _ = st.approval(aid)
    assert item["status"] == "pending" and "noticed" not in item and item["later"]["note"] == "after the call"
    assert "asked again" in cards.render(item)


def test_terminal_commands(brain, capsys):
    st = State(brain.state)
    aid = _action(st)
    main(["--brain", str(brain.path), "show", aid])
    assert capsys.readouterr().out.startswith(f"approval card · {aid} · action · pending")
    main(["--brain", str(brain.path), "never", aid, "no"])
    item, _ = st.approval(aid)
    assert item["status"] == "declined" and item["never"] is True and item["via"] == "terminal" and item["decided_by"] == "human"


def _server(brain, replies, caps):
    rx = io.StringIO("".join(json.dumps(r) + "\n" for r in replies))
    tx = io.StringIO()
    srv = Server(State(brain.state).root, rx, tx, brain=brain.path)
    handle(srv, {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"capabilities": caps}})
    return srv, tx


def _call(srv, name, args):
    return handle(srv, {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": name, "arguments": args}})["result"]["content"][0]["text"]


def test_chat_form_records_the_owners_click(brain):
    st = State(brain.state)
    aid = _action(st)
    srv, tx = _server(brain, [{"jsonrpc": "2.0", "id": "maind-1", "result": {"action": "accept",
                                                                             "content": {"choice": "decline", "comment": "too early"}}}],
                      {"elicitation": {"form": {}}})
    assert aid in _call(srv, "approval_cards", {})
    out = _call(srv, "ask_approval", {"card_id": aid})
    sent = json.loads(tx.getvalue().splitlines()[-1])
    assert sent["method"] == "elicitation/create" and sent["params"]["message"].startswith("approval card · ")
    assert [o["title"] for o in sent["params"]["requestedSchema"]["properties"]["choice"]["oneOf"]] == \
        ["Approve", "Ask me later", "Decline", "Never ask again"]
    assert "Decline" in out and "too early" in out
    item, _ = st.approval(aid)
    assert item["status"] == "declined" and item["never"] is False and item["via"] == "chat form" and item["note"] == "too early"


def test_closed_form_or_no_forms_leaves_it_pending(brain):
    st = State(brain.state)
    aid = _action(st)
    srv, _ = _server(brain, [{"jsonrpc": "2.0", "id": "maind-1", "result": {"action": "cancel"}}], {"elicitation": {"form": {}}})
    assert "stays pending" in _call(srv, "ask_approval", {"card_id": aid})
    srv, _ = _server(brain, [], {})
    out = _call(srv, "ask_approval", {"card_id": aid})
    assert "Approve, Ask me later, Decline, Never ask again" in out and "approval card · " in out
    assert st.approval(aid)[0]["status"] == "pending"


def test_a_form_the_app_never_shows_times_out_and_the_card_goes_to_the_chat(brain):
    import os
    st = State(brain.state)
    aid, other = _action(st), _action(st, "Sam posts the demo")
    r, w = os.pipe()  # a client that says it shows forms, then never answers
    tx = io.StringIO()
    srv = Server(st.root, os.fdopen(r), tx, brain=brain.path)
    srv.wait = 0.3
    handle(srv, {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"capabilities": {"elicitation": {"form": {}}}}})
    out = _call(srv, "ask_approval", {"card_id": aid})
    assert "didn't show" in out and "stays pending" in out and "approval card · " in out
    assert "Approve, Ask me later, Decline, Never ask again" in out
    sent = [json.loads(x) for x in tx.getvalue().splitlines()]
    assert sent[-1]["method"] == "notifications/cancelled" and sent[-1]["params"]["requestId"] == sent[-2]["id"]
    n = len(sent)
    assert "can't show a form here" in _call(srv, "ask_approval", {"card_id": other})  # no second wait
    assert len(tx.getvalue().splitlines()) == n  # nothing more sent to the client
    assert [p["status"] for p in st.pending()] == ["pending", "pending"]
    assert handle(srv, {"jsonrpc": "2.0", "id": sent[-2]["id"], "result": {"action": "accept"}}) is None  # a late answer
    os.close(w)
