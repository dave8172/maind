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
