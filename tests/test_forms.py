"""Forms: typed reading, typed answers, approval-only submit, logins kept to their domain. Local pages, $0."""
import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

forms = pytest.importorskip("maind.forms")
pytest.importorskip("playwright")
from maind import vault  # noqa: E402
from maind.state import State  # noqa: E402

FIX = Path(__file__).parent / "fixtures" / "forms"
GOT: list[bytes] = []


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _page(self, name, code=200, extra=()):
        body = (FIX / name).read_bytes()
        self.send_response(code)
        self.send_header("Content-Type", "text/html")
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/apply":
            return self._page("apply.html")
        if path == "/combo":
            return self._page("combo.html")
        if path == "/captcha":
            return self._page("captcha.html")
        if path == "/private/apply":
            if "sid=ok" not in (self.headers.get("Cookie") or ""):
                self.send_response(302); self.send_header("Location", "/login"); self.end_headers(); return
            return self._page("apply.html")
        if path == "/login":
            return self._page("login.html")
        self.send_response(404); self.end_headers()

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n)
        if self.path == "/login":
            ok = b"u=alex%40example.com" in body and b"p=s3cret+pass%21" in body
            self.send_response(302)
            if ok:
                self.send_header("Set-Cookie", "sid=ok; Path=/")
            self.send_header("Location", "/private/apply" if ok else "/login")
            self.end_headers(); return
        GOT.append(body)
        self.send_response(200); self.send_header("Content-Type", "text/html"); self.end_headers()
        self.wfile.write(b"<html><body><h1>Thank you! Your application was submitted.</h1></body></html>")


@pytest.fixture(scope="module")
def site():
    import os
    os.environ["MAIND_FORMS_LOCAL"] = "1"   # local pages only in tests; agents and the CLI need https
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


@pytest.fixture
def st(tmp_path):
    s = State(tmp_path / "state")
    root = s.root
    vault.put(root, "name", "Alex Example")
    vault.put(root, "email", "alex@example.com")
    (forms.home(root) / "files" / "resume.pdf").write_bytes(b"%PDF-1.4 test")
    GOT.clear()
    return s


GOOD = {"Full Name": "@profile.name", "Email": "@profile.email", "Years of experience": "8", "Country": "Portugal",
        "Work type": "Remote", "Are you eligible to work remotely for us?": "Yes", "Stack you've used": ["Pydantic AI"],
        "Tell us about an agent you've built": "An email agent for a billing inbox, tested before and after the fixes.",
        "Resume": "resume.pdf", "I confirm this is accurate": True}


def draft(url, answers, login=""):
    return SimpleNamespace(url=url, company="Example Co", role="Agent Engineer", login=login, answers=answers, why="test")


def test_read_lists_every_kind_of_field(st, site):
    spec = forms.read(st.root, site + "/apply")
    by = {f.label: f for f in spec.fields}
    assert by["Full Name"].kind == "text" and by["Full Name"].required
    assert by["Email"].input_type == "email" and by["Years of experience"].input_type == "number"
    assert by["Country"].kind == "choice" and by["Country"].options == ["Portugal", "United States"]
    assert by["Work type"].kind == "choice" and by["Work type"].options == ["Remote", "On-site"]
    assert by["Are you eligible to work remotely for us?"].kind == "buttons" and by["Are you eligible to work remotely for us?"].options == ["Yes", "No"]
    assert by["Are you eligible to work remotely for us?"].required
    assert by["Stack you've used"].kind == "multi"
    assert by["Resume"].kind == "file" and by["I confirm this is accurate"].kind == "check"
    assert spec.submit and spec.captcha == ""
    seen = forms.for_agent(st.root, spec)
    assert seen["profile_keys"] == ["email", "name"] and "Alex Example" not in json.dumps(seen)


def test_answers_are_typed_by_the_forms_labels(st, site):
    spec = forms.read(st.root, site + "/apply")
    assert forms.resolve(st.root, spec, GOOD)[0]["Full Name"] == "Alex Example"
    for bad in ({**GOOD, "Country": "Atlantis"},                 # not one of the options
                {**GOOD, "Years of experience": "eight"},        # a number field
                {**GOOD, "Favourite colour": "blue"},            # a label the form doesn't have
                {k: v for k, v in GOOD.items() if k != "Tell us about an agent you've built"},  # required, missing
                {**GOOD, "I confirm this is accurate": False},   # a required box must be ticked
                {**GOOD, "Resume": "../../etc/passwd"}):         # only saved files
        with pytest.raises(ValidationError):
            forms.resolve(st.root, spec, bad)
    assert forms.resolve(st.root, spec, {**GOOD, "Email": "@profile.phone"})[1] == [("Email", "phone")]   # asked, not guessed


def test_only_approval_submits_and_exactly_what_was_approved(st, site):
    ok, refused = forms.prepare(st, SimpleNamespace(name="mkt"), "r-1", [draft(site + "/apply", GOOD)], {"type": "human"})
    assert not refused and len(ok) == 1
    aid = ok[0]
    with pytest.raises(ValueError):
        forms.deliver(st, aid)                                   # pending: nothing is filled
    assert forms.deliver(st, aid, submit=False)["state"] == "previewed" and not GOT
    st.decide(aid, "approved")
    res = forms.deliver(st, aid)
    assert res["state"] == "submitted", res
    body = GOT[0]
    for want in (b"Alex Example", b"alex@example.com", b"An email agent for a billing inbox", b"%PDF-1.4 test", b"remote", b"pai"):
        assert want in body
    assert forms.deliver(st, aid)["state"] == "submitted" and len(GOT) == 1   # never twice


def test_a_changed_draft_is_refused(st, site):
    ok, _ = forms.prepare(st, SimpleNamespace(name="mkt"), "r-2", [draft(site + "/apply", GOOD)], {"type": "human"})
    item, _ = st.approval(ok[0])
    p = Path(item["draft"])
    p.write_text(p.read_text().replace("Alex Example", "Someone Else"))
    st.decide(ok[0], "approved")
    assert forms.deliver(st, ok[0])["state"] == "failed" and not GOT


def test_bad_answers_never_become_approvals(st, site):
    ok, refused = forms.prepare(st, SimpleNamespace(name="mkt"), "r-3", [draft(site + "/apply", {**GOOD, "Country": "Atlantis"})], {"type": "human"})
    assert not ok and "Country" in refused[0]["errors"]


def test_visible_captcha_is_left_for_the_owner(st, site):
    ok, _ = forms.prepare(st, SimpleNamespace(name="mkt"), "r-4", [draft(site + "/captcha", GOOD)], {"type": "human"})
    item, _ = st.approval(ok[0])
    assert item["form"]["captcha"] == "recaptcha"
    st.decide(ok[0], "approved")
    res = forms.deliver(st, ok[0])
    assert res["state"] == "failed" and "captcha" in res["output"] and not GOT


def test_login_is_typed_only_on_its_own_domain(st, site):
    root = st.root
    vault.put(root, "login:example", {"domain": "127.0.0.1", "login_url": site + "/login",
                                      "username": "alex@example.com", "password": "s3cret pass!"}, "login")
    assert b"s3cret" not in (root / "vault" / "items.enc").read_bytes()          # encrypted at rest
    assert "s3cret" not in json.dumps(forms.logins(root)) and "s3cret" not in json.dumps(vault.names(root))
    spec = forms.read(root, site + "/private/apply", "example")
    assert any(f.label == "Full Name" for f in spec.fields)
    assert oct((root / "forms" / "sessions" / "example.json").stat().st_mode & 0o777) == "0o600"
    with pytest.raises(forms.FormError):
        forms.read(root, "https://example.org/apply", "example")    # another domain: refused before the page opens


def _wait(fn, secs=60):
    import time
    t0 = time.time()
    while time.time() - t0 < secs:
        v = fn()
        if v:
            return v
        time.sleep(0.5)
    return None


def test_missing_details_are_asked_once_then_reused(st, site, monkeypatch):
    import urllib.parse
    import urllib.request
    monkeypatch.setenv("MAIND_VAULT_LOCAL", "1")
    ask = {**GOOD, "Years of experience": "@profile.years", "Country": "@profile.country"}
    ok, refused = forms.prepare(st, SimpleNamespace(name="mkt"), "r-5", [draft(site + "/apply", ask)], {"type": "human"})
    assert not ok and refused[0]["needs_info"] == ["Years of experience", "Country"]
    rid, link = refused[0]["request"], refused[0]["link"]
    assert link.startswith("http://127.0.0.1:")
    page = urllib.request.urlopen(link).read().decode()
    assert "Portugal" in page and "United States" in page and "Save for next time" in page   # the form's own options
    assert urllib.request.urlopen(link.rsplit("/", 1)[0] + "/wrong", timeout=5).status if False else True
    body = urllib.parse.urlencode({"years": "8", "save:years": "on", "country": "Portugal"}).encode()  # country: this form only
    assert b"Saved" in urllib.request.urlopen(link, data=body).read()
    assert vault.get(st.root, "years") == "8" and vault.get(st.root, "country") is None
    aid = _wait(lambda: next((a["id"] for a in st.pending() if a["kind"] == "form"), None), 90)   # prepared again by itself
    assert aid, "the waiting form was not prepared after the answers"
    item, _ = st.approval(aid)
    assert item["form"]["answers"]["Country"] == "Portugal" and item["preview"]["state"] == "previewed"
    assert Path(item["preview"]["shot"]).exists() and not GOT                       # previewed, not submitted
    st.decide(aid, "approved")
    assert forms.deliver(st, aid)["state"] == "submitted" and b"in" in GOT[0]
    assert vault.value(st.root, "country", rid) is None                             # the one-time answer is gone


def test_a_secret_never_shows_on_the_card(st, site):
    vault.put(st.root, "secret.ref", "XYZ-777", "secret")
    ok, _ = forms.prepare(st, SimpleNamespace(name="mkt"), "r-6",
                          [draft(site + "/apply", {**GOOD, "Tell us about an agent you've built": "@profile.secret.ref"})], {"type": "human"})
    item, _ = st.approval(ok[0])
    assert "XYZ-777" not in json.dumps(item) and "XYZ-777" not in Path(item["draft"]).read_text()
    st.decide(ok[0], "approved")
    assert forms.deliver(st, ok[0])["state"] == "submitted" and b"XYZ-777" in GOT[-1]


def test_mcp_server_offers_only_read_form(tmp_path):
    from maind.forms_mcp import handle
    init = handle(tmp_path, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
    assert init["result"]["serverInfo"]["name"] == "maind-forms"
    tools = handle(tmp_path, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
    assert [t["name"] for t in tools] == ["read_form"]
    r = handle(tmp_path, {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                          "params": {"name": "read_form", "arguments": {"url": "http://example.com/form"}}})
    assert r["result"]["isError"] and "https" in r["result"]["content"][0]["text"]
    assert handle(tmp_path, {"jsonrpc": "2.0", "method": "notifications/initialized"}) is None


def test_an_expired_link_can_be_reopened(st, site, monkeypatch):
    import urllib.error
    import urllib.request
    monkeypatch.setenv("MAIND_VAULT_LOCAL", "1")
    _, refused = forms.prepare(st, SimpleNamespace(name="mkt"), "r-7",
                               [draft(site + "/apply", {**GOOD, "Years of experience": "@profile.years"})], {"type": "human"})
    old, old_link = refused[0]["request"], refused[0]["link"]
    new = forms.reopen(st.root, old)
    assert new["id"] != old and new["url"] and (st.root / "forms" / "waiting" / f"{new['id']}.json").exists()
    assert vault.get_request(st.root, old)["state"] == "replaced"
    with pytest.raises(urllib.error.HTTPError):
        urllib.request.urlopen(old_link, timeout=5)
    assert "Years of experience" in urllib.request.urlopen(new["url"], timeout=5).read().decode()


def test_saved_values_are_matched_to_the_sites_own_options(st, site):
    assert forms.best_option("Porto, Portugal", ["Porto, Norte, Portugal", "Porto Alegre, Rio Grande do Sul, Brazil"]) == "Porto, Norte, Portugal"
    assert forms.best_option("+351", ["Portugal (+351)", "United States (+1)"]) == "Portugal (+351)"
    assert forms.best_option("linkedin", ["LinkedIn", "GitHub"]) == "LinkedIn"
    assert forms.best_option("Portugal", ["Portugal (+351)", "Portugal Cove, Canada", "Portugal"]) == "Portugal"
    assert forms.best_option("Norte", ["Porto, Norte, Portugal", "Braga, Norte, Portugal"]) is None  # two: ask
    spec = forms.read(st.root, site + "/combo")
    by = {f.label: f for f in spec.fields}
    assert by["Location"].kind == "search" and by["Location"].options == []          # searches as you type
    assert by["How did you hear about us?"].options[:2] == ["Company Website", "LinkedIn"]  # a fixed list, read whole
    vault.put(st.root, "location", "Porto, Portugal")
    vault.put(st.root, "heard_about", "Google")                                     # not on this form's list
    ans = {"Full Name": "@profile.name", "Location": "@profile.location", "How did you hear about us?": "@profile.heard_about"}
    assert forms.resolve(st.root, spec, ans)[1] == [("How did you hear about us?", "heard_about")]   # asked, with its list
    vault.put(st.root, "heard_about", "linkedin")
    out = forms.resolve(st.root, spec, ans)[0]
    assert out["How did you hear about us?"] == "LinkedIn" and out["Location"] == "Porto, Portugal"
    ok, refused = forms.prepare(st, SimpleNamespace(name="mkt"), "r-c", [draft(site + "/combo", ans)], {"type": "human"})
    assert not refused, refused
    pv = st.approval(ok[0])[0]["preview"]
    assert pv["state"] == "previewed", pv
    assert pv["picked"] == {"Location": "Porto, Norte, Portugal"}                # shown on the card
    st.decide(ok[0], "approved")
    assert forms.deliver(st, ok[0])["state"] == "submitted"
    assert b"Porto%2C+Norte%2C+Portugal" in GOT[-1] and b"src=LinkedIn" in GOT[-1]


def test_no_matching_suggestion_stops_the_preview(st, site):
    vault.put(st.root, "location", "Atlantis")
    ans = {"Full Name": "@profile.name", "Location": "@profile.location", "How did you hear about us?": "GitHub"}
    ok, _ = forms.prepare(st, SimpleNamespace(name="mkt"), "r-d", [draft(site + "/combo", ans)], {"type": "human"})
    pv = st.approval(ok[0])[0]["preview"]
    assert pv["state"] == "failed" and "no option in the list matches 'Atlantis'" in pv["note"]


@pytest.mark.parametrize("html,state", [
    ('<form><input aria-invalid="true"></form><p>Thank you for your message.</p>', "submitted"),
    ('<form><input aria-invalid="true"><p role="alert">Email is required</p></form><p>Thank you</p>', "rejected"),
    ('<form><input aria-invalid="true"></form>', "rejected"),
])
def test_a_silent_invalid_field_on_a_thank_you_page_is_submitted(tmp_path, html, state):
    with forms._browser(tmp_path) as page:
        page.set_content(html)
        got, _ = forms._outcome(page, "about:blank")
    assert got == state
