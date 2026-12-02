"""The vault and the in-chat form (MCP elicitation), with a scripted client. $0, no browser."""
import io
import json
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("cryptography")
from maind import vault  # noqa: E402
from maind.vault_mcp import Server, handle  # noqa: E402

FIELDS = [{"key": "phone", "label": "Phone", "input": "tel"},
          {"key": "visa", "label": "Do you need visa sponsorship?", "input": "choice", "options": ["Yes", "No"]}]


def _server(root, replies, caps):
    rx = io.StringIO("".join(json.dumps(r) + "\n" for r in replies))
    tx = io.StringIO()
    srv = Server(root, rx, tx)
    handle(srv, {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"capabilities": caps}})
    return srv, tx


def _ask(srv, rid):
    out = handle(srv, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "ask_human", "arguments": {"request_id": rid}}})
    return out["result"]["content"][0]["text"]


def test_values_are_encrypted_and_names_never_show_values(tmp_path):
    vault.put(tmp_path, "phone", "+351 90000 00000")
    assert b"90000" not in (tmp_path / "vault" / "items.enc").read_bytes()
    assert "90000" not in json.dumps(vault.names(tmp_path)) and vault.get(tmp_path, "phone") == "+351 90000 00000"


def test_in_chat_form_saves_straight_to_the_vault(tmp_path):
    vault.put(tmp_path, "phone", "+351 1")
    flag = tmp_path / "resumed"
    req = vault.request(tmp_path, "Acme: Agent Engineer", [dict(f) for f in FIELDS],
                        on_done=[sys.executable, "-c", f"open({str(flag)!r}, 'w').write('ok')"])
    srv, tx = _server(tmp_path, [{"jsonrpc": "2.0", "id": "maind-1", "result": {"action": "accept",
                                  "content": {"phone": "+351 2", "visa": "No", "save": True}}}], {"elicitation": {"form": {}, "url": {}}})
    text = _ask(srv, req["id"])
    sent = json.loads(tx.getvalue().splitlines()[0])
    assert sent["method"] == "elicitation/create" and sent["params"]["mode"] == "form"
    props = sent["params"]["requestedSchema"]["properties"]
    assert props["phone"]["title"] == "Phone" and props["phone"]["default"] == "+351 1"      # the saved value, prefilled
    assert props["visa"]["enum"] == ["Yes", "No"] and props["save"]["default"] is True
    assert vault.get(tmp_path, "phone") == "+351 2" and vault.get(tmp_path, "visa") == "No"
    assert "+351" not in text and "Saved 2 answers" in text                                     # the model sees no values
    t0 = time.time()
    while not flag.exists() and time.time() - t0 < 10:
        time.sleep(0.2)
    assert flag.exists()                                                                       # the waiting form resumes


def test_unticked_save_keeps_answers_for_this_form_only(tmp_path):
    req = vault.request(tmp_path, "x", [dict(f) for f in FIELDS])
    srv, _ = _server(tmp_path, [{"jsonrpc": "2.0", "id": "maind-1", "result": {"action": "accept",
                                 "content": {"phone": "+351 3", "visa": "Yes", "save": False}}}], {"elicitation": {}})
    _ask(srv, req["id"])
    assert vault.get(tmp_path, "phone") is None and vault.value(tmp_path, "phone", req["id"]) == "+351 3"


def test_a_password_never_goes_in_a_form_field(tmp_path):
    req = vault.request(tmp_path, "Workday login", [{"key": "login:acme", "label": "Acme login", "kind": "login",
                                                     "domain": "acme.example", "login_url": "https://acme.example/login"}])
    req["url"] = "https://x.trycloudflare.com/" + req["id"] + "/" + req["token"]
    vault._save_req(tmp_path, req)
    srv, tx = _server(tmp_path, [{"jsonrpc": "2.0", "id": "maind-1", "result": {"action": "accept"}}], {"elicitation": {"form": {}, "url": {}}})
    _ask(srv, req["id"])
    sent = json.loads(tx.getvalue().splitlines()[0])
    assert sent["params"]["mode"] == "url" and sent["params"]["url"] == req["url"]


def test_without_form_support_it_hands_back_the_link(tmp_path):
    req = vault.request(tmp_path, "x", [dict(f) for f in FIELDS])
    req["url"] = "https://x.trycloudflare.com/link"
    vault._save_req(tmp_path, req)
    srv, tx = _server(tmp_path, [], {})
    assert "https://x.trycloudflare.com/link" in _ask(srv, req["id"]) and tx.getvalue() == ""


def test_declined_form_saves_nothing(tmp_path):
    req = vault.request(tmp_path, "x", [dict(f) for f in FIELDS])
    srv, _ = _server(tmp_path, [{"jsonrpc": "2.0", "id": "maind-1", "result": {"action": "decline"}}], {"elicitation": {}})
    assert "nothing saved" in _ask(srv, req["id"]) and vault.get(tmp_path, "phone") is None
    assert vault.get_request(tmp_path, req["id"])["state"] == "open"


def test_an_expired_request_with_a_waiting_form_is_asked_again_in_chat(tmp_path):
    req = vault.request(tmp_path, "Acme", [dict(f) for f in FIELDS], on_done=["true"])
    req["expires"] = time.time() - 1
    vault._save_req(tmp_path, req)
    (tmp_path / "forms" / "waiting").mkdir(parents=True)
    (tmp_path / "forms" / "waiting" / f"{req['id']}.json").write_text("{}")
    srv, tx = _server(tmp_path, [{"jsonrpc": "2.0", "id": "maind-1", "result": {"action": "accept",
                                  "content": {"phone": "+351 4", "visa": "No", "save": True}}}], {"elicitation": {"form": {}}})
    assert "link expired, still askable" in srv.pending()
    assert "Saved 2" in _ask(srv, req["id"]) and vault.get(tmp_path, "phone") == "+351 4"
    assert vault.get_request(tmp_path, req["id"])["state"] == "replaced"
    assert not (tmp_path / "forms" / "waiting" / f"{req['id']}.json").exists()      # the waiting form moved to the new request


def test_one_time_answers_carry_into_a_follow_up_question(tmp_path):
    req = vault.request(tmp_path, "x", [{"key": "heard", "label": "Heard from", "input": "choice", "options": ["LinkedIn", "Other"]}])
    req["once"] = {"salary": "said once"}
    vault._save_req(tmp_path, req)
    vault.answer(tmp_path, req["id"], req["token"], {"heard": "LinkedIn"})
    assert vault.value(tmp_path, "salary", req["id"]) == "said once" and vault.value(tmp_path, "heard", req["id"]) == "LinkedIn"
    assert vault.get(tmp_path, "salary") is None
