"""Web forms a department fills in (job applications, contact forms): read typed, approved by the human, filled by code.

- read(): a headless browser lists the form's fields: label, kind, required, options. That's outside text.
- answers_model(): a Pydantic model whose fields are the form's labels. A draft's answers must validate against it:
  a choice can only be one of the form's options, a required field can't be empty, an unknown label is refused.
- prepare(): an agent's form drafts (from a clean reply) -> re-read the form here, resolve @profile values, validate,
  write the draft once -> an approval carrying exactly what will be typed.
- deliver(): only after the human approves. Re-read the form and stop if it changed, fill each field, check what the
  page now holds, screenshot, submit, report what the page said. No model anywhere in filling or submitting.
- The owner's details and logins live in the encrypted vault (vault.py). Agents see item names and write "@profile.<key>";
  values are filled in here, so they never pass through an agent. A key the vault doesn't have yet opens a one-time
  secure form for the owner (a link in chat, saved values prefilled, "save for next time" ticked by default); when they
  submit, the draft is prepared again by itself. Secrets stay "@vault:<key>" in drafts and cards until the fill.
  Logins are typed only into a password field on the saved domain.
- The approval card carries a screenshot of the real form filled with the owner's answers (nothing submitted or uploaded).

Needs Playwright (`pip install playwright`). Any Chromium works: Playwright's own, or MAIND_CHROME, or one found in
the usual caches.
"""
from __future__ import annotations

import fcntl
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Literal, Optional
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model

from . import vault

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36"
SITE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
DONE_TEXT = re.compile(r"thank(s| you)|application (was |has been )?(submitted|received|sent)|we('ve| have) received|successfully (submitted|applied)", re.I)


class FormError(Exception):
    pass


# ---------- what a form looks like ----------

class FormField(BaseModel):
    label: str
    kind: Literal["text", "choice", "buttons", "multi", "check", "file", "search"]
    input_type: str = ""          # email, tel, number, textarea... a hint for the drafter
    required: bool = False
    options: list[str] = Field(default_factory=list)
    sel: str = ""                 # CSS selector for the control (or the group's container)
    option_sels: dict[str, str] = Field(default_factory=dict)
    maxlength: int | None = None


class FormSpec(BaseModel):
    url: str
    title: str = ""
    fields: list[FormField]
    submit: str | None = None     # selector of the submit button
    captcha: str = ""             # "", "invisible recaptcha", "recaptcha", "hcaptcha", "turnstile"...

    def sha(self) -> str:
        """What the human approved: the labels, kinds and options. Selectors may shift between loads; these may not."""
        core = [[f.label, f.kind, f.required, f.options] for f in self.fields]
        return hashlib.sha256(json.dumps(core, ensure_ascii=False).encode()).hexdigest()[:16]


def answers_model(spec: FormSpec, files: list[str]) -> type[BaseModel]:
    """A typed model of the form: one field per label (the alias), so answers are checked before anyone sees them."""
    defs = {}
    for i, f in enumerate(spec.fields):
        extra: dict = {}
        if f.kind in ("choice", "buttons") or (f.kind == "search" and f.options):
            t = Literal[tuple(f.options)] if f.options else str
        elif f.kind == "multi":
            t = list[Literal[tuple(f.options)]] if f.options else list[str]
        elif f.kind == "check":
            t = Literal[True] if f.required else bool
        elif f.kind == "file":
            t = Literal[tuple(files)] if files else Literal["(no files saved: maind form files)"]
        else:
            t = str
            extra = {"min_length": 1, "max_length": f.maxlength or 10000}
            if f.input_type == "number":
                extra["pattern"] = r"^-?\d+(\.\d+)?$"
            elif f.input_type == "email":
                extra["pattern"] = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"
        desc = f"{f.kind}{' (' + f.input_type + ')' if f.input_type else ''}{'; required' if f.required else ''}"
        if f.required:
            defs[f"f{i}"] = (t, Field(..., alias=f.label, description=desc, **extra))
        else:
            defs[f"f{i}"] = (Optional[t], Field(None, alias=f.label, description=desc, **extra))
    return create_model("FormAnswers", __config__=ConfigDict(extra="forbid", populate_by_name=False), **defs)


# ---------- the human's own data: profile, files, logins ----------

def home(root: Path) -> Path:
    d = Path(root) / "forms"
    for sub in ("", "files", "sessions", "drafts", "runs", "waiting"):
        (d / sub).mkdir(parents=True, exist_ok=True)
        os.chmod(d / sub, 0o700)
    return d


def _write_private(p: Path, data) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(data if isinstance(data, str) else json.dumps(data, indent=1, ensure_ascii=False))
    os.chmod(p, 0o600)


def profile(root: Path) -> list[str]:
    """The names of the owner's saved details (never the values)."""
    return [i["name"] for i in vault.names(root) if i["kind"] in ("field", "secret")]


def files(root: Path) -> list[str]:
    return sorted(p.name for p in (home(root) / "files").iterdir() if p.is_file() and not p.name.startswith("."))


def logins(root: Path) -> list[dict]:
    """Saved logins without their passwords."""
    out = []
    for i in vault.names(root):
        if i["kind"] == "login":
            c = vault.login(root, i["name"].split(":", 1)[1]) or {}
            out.append({"site": i["name"].split(":", 1)[1], "domain": c.get("domain", ""), "username": c.get("username", "")})
    return out


def _cred(root: Path, site: str) -> dict:
    c = vault.login(root, site) if SITE.match(site or "") else None
    if not c:
        raise FormError(f"no saved login '{site}'")
    return c


def _host_ok(url: str, domain: str) -> bool:
    u = urlparse(url)
    h = (u.hostname or "").lower()
    return u.scheme in ("https", "http") and (h == domain or h.endswith("." + domain))


# ---------- the browser ----------

def _exe() -> str | None:
    if os.environ.get("MAIND_CHROME"):
        return os.environ["MAIND_CHROME"]
    for pat in ("~/.cache/ms-playwright/chromium_headless_shell-*/*/chrome-headless-shell",
                "~/.cache/ms-playwright/chromium-*/chrome-linux64/chrome",
                "~/.cache/puppeteer/chrome/*/chrome-linux64/chrome"):
        hits = sorted(glob.glob(os.path.expanduser(pat)))
        if hits:
            return hits[-1]
    return None


@contextmanager
def _browser(root: Path, site: str = ""):
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as ex:
        raise FormError("forms need Playwright: pip install playwright") from ex
    session = home(root) / "sessions" / f"{site}.json" if site else None
    with sync_playwright() as p:
        try:
            br = p.chromium.launch()
        except Exception:  # noqa: BLE001  Playwright's own build isn't downloaded: use any Chromium on the box
            exe = _exe()
            if not exe:
                raise FormError("no Chromium found: `python -m playwright install chromium`, or set MAIND_CHROME")
            br = p.chromium.launch(executable_path=exe)
        ctx = br.new_context(user_agent=UA, viewport={"width": 1280, "height": 1800},
                             storage_state=str(session) if session and session.exists() else None)
        ctx.set_default_timeout(20000)
        try:
            yield ctx.new_page()
            if session:
                _write_private(session, json.dumps(ctx.storage_state()))
        finally:
            br.close()


def _settle(page, ms: int = 1500) -> None:
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:  # noqa: BLE001  pages that keep a connection open never go idle
        pass
    page.wait_for_timeout(ms)


def _pw_visible(page):
    return page.locator("input[type=password]:visible")


def _open(page, root: Path, url: str, site: str) -> None:
    """Go to the form, logging in first with a saved login if the site asks for one."""
    if site:
        cred = _cred(root, site)
        if not _host_ok(url, cred["domain"]):
            raise FormError(f"login '{site}' is for {cred['domain']}, and this form is on {urlparse(url).hostname}")
    page.goto(url, timeout=60000)
    _settle(page)
    if not site:
        return
    if not _pw_visible(page).count() and _host_ok(page.url, cred["domain"]) and urlparse(page.url).path == urlparse(url).path:
        return  # already signed in (saved session)
    if not _pw_visible(page).count():
        page.goto(cred["login_url"], timeout=60000)
        _settle(page)
    for _ in range(2):  # some sites ask for the username first, then the password on a second screen
        if not _host_ok(page.url, cred["domain"]):
            raise FormError(f"the login page moved to {urlparse(page.url).hostname}, not {cred['domain']}: nothing typed")
        pw = _pw_visible(page)
        user = page.locator("input[autocomplete=username]:visible, input[type=email]:visible, input[type=text]:visible").first
        if pw.count():
            if user.count():
                user.fill(cred["username"])
            pw.first.fill(cred["password"])
            pw.first.press("Enter")
            _settle(page, 2500)
            break
        if user.count():
            user.fill(cred["username"])
            user.press("Enter")
            _settle(page)
    if _pw_visible(page).count():
        raise FormError("the login didn't go through (a wrong password, a code or a captcha): the owner logs in themselves once")
    page.goto(url, timeout=60000)
    _settle(page)


# Runs in the page. Lists the form's fields with a label, kind, options and a selector each.
EXTRACT = r"""() => {
  const vis = e => !!e && !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const clean = s => (s || '').replace(/[\s ]+/g, ' ').replace(/\s*\*\s*$/, '').trim();
  const txt = e => clean(e ? (e.innerText || e.textContent) : '');
  const uniq = s => { try { return document.querySelectorAll(s).length === 1; } catch (_) { return false; } };
  const path = e => { const parts = []; while (e && e.nodeType === 1 && e !== document.body) {
      let i = 1, s = e; while ((s = s.previousElementSibling)) if (s.tagName === e.tagName) i++;
      parts.unshift(`${e.tagName.toLowerCase()}:nth-of-type(${i})`); e = e.parentElement; }
    return 'body > ' + parts.join(' > '); };
  const sel = e => { if (e.id && uniq('#' + CSS.escape(e.id))) return '#' + CSS.escape(e.id);
    if (e.name) { const s = `${e.tagName.toLowerCase()}[name="${CSS.escape(e.name)}"]` + (e.type === 'radio' || e.type === 'checkbox' ? `[value="${CSS.escape(e.value)}"]` : '');
      if (uniq(s)) return s; }
    return path(e); };
  const own = e => { if (e.labels && e.labels.length) return txt(e.labels[0]);
    const a = e.getAttribute('aria-label'); if (a) return clean(a);
    const lb = e.getAttribute('aria-labelledby'); if (lb) return clean(lb.split(/\s+/).map(i => txt(document.getElementById(i))).join(' '));
    return ''; };
  const req = (e, box) => !!(e && (e.required || e.getAttribute('aria-required') === 'true')) ||
    !!(box && box.querySelector('[class*="required" i], abbr[title*="required" i]')) ||
    !!(box && /\*\s*$/.test((box.querySelector('label, legend') || {}).innerText || ''));
  const question = (e, skip) => { const fs = e.closest('fieldset');
    if (fs) { const lg = fs.querySelector('legend'); if (lg && txt(lg)) return [txt(lg), fs]; }
    let a = e.parentElement;
    for (let d = 0; a && d < 7 && a !== document.body && a.tagName !== 'FORM'; d++, a = a.parentElement) {
      const lines = (a.innerText || '').split('\n').map(clean).filter(l => l && !skip.includes(l));
      if (lines.length) return [lines[0], a]; }
    return ['', null]; };
  const SKIP = /^(g-recaptcha|h-captcha|cf-turnstile)/;
  const out = [], seen = new Set();
  const short = b => { const t = txt(b); return t && t.length <= 24 && !/submit|apply|upload|send/i.test(t); };
  for (const e of document.querySelectorAll('input, textarea, select, [role=combobox]')) {
    if (seen.has(e)) continue;
    const tag = e.tagName.toLowerCase(), type = (tag === 'input' ? (e.getAttribute('type') || 'text') : tag).toLowerCase();
    if (['hidden', 'submit', 'button', 'image', 'reset', 'password'].includes(type) || SKIP.test(e.name || '') || SKIP.test(e.id || '')) continue;
    if (type === 'radio') {
      const group = e.name ? [...document.querySelectorAll(`input[type=radio][name="${CSS.escape(e.name)}"]`)] : [e];
      group.forEach(g => seen.add(g));
      const opts = group.map(g => own(g) || g.value), osel = {}; group.forEach((g, i) => osel[opts[i]] = sel(g));
      const [q, box] = question(e, opts);
      out.push({label: q || e.name, kind: 'choice', required: group.some(g => g.required) || req(null, box), options: opts, sel: sel(e), option_sels: osel});
      continue; }
    if (type === 'checkbox') {
      // a hidden checkbox behind Yes/No buttons (Ashby and others): the buttons are the field
      let box = e.parentElement, btns = [];
      for (let d = 0; box && d < 4 && !btns.length; d++, box = box.parentElement) {
        const b = [...box.querySelectorAll('button')].filter(x => vis(x) && short(x)); if (b.length >= 2 && !vis(e)) { btns = b; break; } }
      if (btns.length) { const opts = btns.map(txt); const [q, qb] = question(btns[0], opts);
        out.push({label: q, kind: 'buttons', required: req(e, qb), options: opts, sel: sel(box)}); continue; }
      const group = e.name ? [...document.querySelectorAll(`input[type=checkbox][name="${CSS.escape(e.name)}"]`)] : [e];
      if (group.length > 1) { group.forEach(g => seen.add(g));
        const opts = group.map(g => own(g) || g.value), osel = {}; group.forEach((g, i) => osel[opts[i]] = sel(g));
        const [q, qb] = question(e, opts);
        out.push({label: q || e.name, kind: 'multi', required: req(null, qb), options: opts, sel: sel(e), option_sels: osel}); continue; }
      const l = own(e); const [q, qb] = l ? [l, e.parentElement] : question(e, []);
      // a lone box under its own heading ("Privacy Notice*" over "Acknowledge/ Confirm"): the heading names it and
      // may carry the required mark
      const [h, hb] = l ? question(e, [l]) : ['', null];
      out.push({label: h ? `${h}: ${q}` : (q || e.name), kind: 'check', required: req(e, qb) || req(null, hb), sel: sel(e)}); continue; }
    if (type === 'file') { const l = own(e); const [q, qb] = l ? [l, e.closest('div')] : question(e, []);
      out.push({label: q || e.name || 'file', kind: 'file', required: req(e, qb), sel: sel(e)}); continue; }
    if (!vis(e)) continue;
    const combo = e.getAttribute('role') === 'combobox', ph = clean(e.getAttribute('placeholder'));
    // a search box's placeholder ("Start typing...") isn't its question: prefer the label above it
    let l = own(e) || (combo ? '' : ph), [q, qb] = l ? [l, e.closest('div')] : question(e, ph ? [ph] : []);
    if (!q) q = ph;
    if (tag === 'select') { const opts = [...e.options].filter(o => o.value !== '' && !o.disabled).map(o => clean(o.text));
      out.push({label: q || e.name, kind: 'choice', required: req(e, qb), options: opts, sel: sel(e)}); continue; }
    out.push({label: q || e.name, kind: combo ? 'search' : 'text', input_type: combo ? '' : type, required: req(e, qb), sel: sel(e),
              maxlength: e.maxLength > 0 ? e.maxLength : null});
  }
  const subs = [...document.querySelectorAll('button, input[type=submit]')].filter(b => vis(b) && /submit|apply|send/i.test(b.innerText || b.value || ''));
  const sub = subs.filter(b => !/upload/i.test(b.innerText || '')).pop();
  const frames = [...document.querySelectorAll('iframe')].map(f => f.src || '');
  let captcha = '';
  for (const s of frames) {
    if (/recaptcha\/(api2|enterprise)\/anchor/.test(s)) captcha = /size=invisible/.test(s) ? 'invisible recaptcha' : 'recaptcha';
    else if (/hcaptcha/.test(s)) captcha = /size=invisible/.test(s) ? 'invisible hcaptcha' : 'hcaptcha';
    else if (/challenges\.cloudflare\.com/.test(s)) captcha = 'turnstile'; }
  return {title: document.title, fields: out, submit: sub ? sel(sub) : null, captcha};
}"""


def _spec(page, url: str) -> FormSpec:
    raw = page.evaluate(EXTRACT)
    fields, count = [], {}
    for f in raw["fields"]:
        label = f["label"] or "(unlabelled)"
        count[label] = count.get(label, 0) + 1
        if count[label] > 1:
            label = f"{label} ({count[label]})"
        fields.append(FormField(**{**f, "label": label[:300]}))
    for f in fields:
        if f.kind == "search" and not f.options:
            f.options = _search_list(page, f)
    return FormSpec(url=url, title=raw["title"][:200], fields=fields, submit=raw["submit"], captcha=raw["captcha"])


def _search_list(page, f: FormField) -> list[str]:
    """A search box backed by a fixed list shows the whole list on the down arrow; one that searches as you type
    (places, schools) shows nothing until typed into. Returns the fixed list, or [] for a type-to-search box."""
    try:
        loc = page.locator(f.sel).first
        loc.click()
        page.keyboard.press("ArrowDown")
        page.wait_for_timeout(800)
        opts = [o.inner_text().strip() for o in page.get_by_role("option").all() if o.is_visible()]
        page.keyboard.press("Escape")
        loc.evaluate("e => e.blur()")
        return list(dict.fromkeys(o for o in opts if o))[:200]
    except Exception:  # noqa: BLE001
        return []


def _norm(x: str) -> list[str]:
    return re.findall(r"\+?\w+", str(x).casefold())


def best_option(value, options: list[str]) -> str | None:
    """The owner's saved value -> the site's own option: exact first (case and punctuation aside), then the one option that
    holds all their words ("Porto, Portugal" -> "Porto, Norte, Portugal"; "+351" -> "Portugal (+351)") or whose words are
    all in theirs ("LinkedIn job post" -> "LinkedIn"). Two equally good options -> None: ask, don't guess."""
    v = _norm(value)
    if not v:
        return None
    for o in options:
        if _norm(o) == v:
            return o
    vs = set(v)
    cands = [o for o in options if vs <= set(_norm(o)) or (set(_norm(o)) and set(_norm(o)) <= vs)]
    if not cands:
        return None
    score = {o: len(vs ^ set(_norm(o))) for o in cands}
    best = min(score.values())
    top = [o for o in cands if score[o] == best]
    return top[0] if len(top) == 1 else None


def read(root: Path, url: str, site: str = "") -> FormSpec:
    """Open the form (signed in if site names a saved login) and list its fields. Reads only: nothing is typed."""
    local = os.environ.get("MAIND_FORMS_LOCAL") == "1" and re.match(r"^http://127\.0\.0\.1:\d+/", url)  # tests only
    if not (url.startswith("https://") or local):
        raise FormError("forms are read over https only")
    with _browser(root, site) as page:
        _open(page, root, url, site)
        spec = _spec(page, url)
    if not spec.fields:
        raise FormError("no form fields found on that page (a link to the form itself, or a page that needs a login?)")
    return spec


def for_agent(root: Path, spec: FormSpec) -> dict:
    """What an agent sees: the fields and the typed answers schema, the profile's keys (not values), file names."""
    return {"url": spec.url, "title": spec.title, "captcha": spec.captcha,
            "fields": [{"label": f.label, "kind": f.kind, "type": f.input_type, "required": f.required, "options": f.options}
                       for f in spec.fields],
            "answers_schema": answers_model(spec, files(root)).model_json_schema(by_alias=True),
            "profile_keys": profile(root), "files": files(root), "logins": [l["site"] for l in logins(root)],
            "how": ("Answer by label. For any fact about the owner (contact details, salary, notice, visa, years...) write "
                    "\"@profile.<key>\" with a short lowercase key, saved or not: a key the owner hasn't saved yet is asked "
                    "of them in a secure form and saved for next time. Never guess such a fact. Leave out optional "
                    "fields you have no answer for.")}


def resolve(root: Path, spec: FormSpec, answers: dict, rid: str | None = None) -> tuple[dict, list[tuple[str, str]]]:
    """Swap @profile.<key> for the owner's values and check every answer against the form's typed model.
    Returns (answers, needs): needs lists (label, key) the vault doesn't hold yet; then nothing is validated.
    A secret stays "@vault:<key>" in what's returned; it is checked here and filled in only at the fill."""
    vals, out, needs, secret = {}, {}, [], {}
    for label, v in answers.items():
        if isinstance(v, str) and v.startswith("@profile."):
            key = v[len("@profile."):]
            if not vault.KEY.match(key):
                raise FormError(f"'{label}': bad profile key {key!r}")
            got = vault.value(root, key, rid)
            if got is None:
                needs.append((label, key))
                continue
            if vault.kind(root, key) == "secret":
                secret[label] = key
            v = got
        vals[label] = v
    if needs:
        return {}, needs
    for f in spec.fields:  # the owner's saved wording -> this form's own option, so the card shows what will be picked
        v = vals.get(f.label)
        if isinstance(v, str) and f.options and f.kind in ("choice", "buttons", "search") and v not in f.options:
            hit = best_option(v, f.options)
            if hit:
                vals[f.label] = hit
            elif str(answers.get(f.label, "")).startswith("@profile."):
                needs.append((f.label, answers[f.label][len("@profile."):]))  # ask the owner, with this form's own list
            # else: left as is, and the typed model below refuses it with the form's options
    if needs:
        return {}, needs
    model = answers_model(spec, files(root))
    m = model.model_validate(vals)
    for i, f in enumerate(spec.fields):
        got = getattr(m, f"f{i}")
        if got not in (None, []):
            out[f.label] = f"@vault:{secret[f.label]}" if f.label in secret else got
    return out, []


def _ask_fields(spec: FormSpec, needs: list[tuple[str, str]], company: str) -> list[dict]:
    by = {f.label: f for f in spec.fields}
    out, seen = [], set()
    for label, key in needs:
        if key in seen:
            continue
        seen.add(key)
        f = by.get(label)
        inp = "text"
        if f is not None:
            inp = ("choice" if f.kind in ("choice", "buttons") or (f.kind == "search" and f.options) else "textarea" if f.input_type == "textarea"
                   else f.input_type if f.input_type in ("email", "tel", "number") else "text")
        out.append({"key": key, "label": label, "kind": "secret" if key.startswith("secret.") else "field", "input": inp,
                    "options": f.options if f is not None and inp == "choice" else [],
                    "hint": f"Asked by the {company} form. Saved as “{key}”, so other forms can reuse it."})
    return out


def open_request(root: Path, why: str, fields: list[dict], on_done: list[str] | None = None, wait: int = 50) -> dict:
    """Make a vault request and put its page online (detached). Returns the request with its link, once known."""
    req = vault.request(root, why, fields, on_done)
    local = ["--local"] if os.environ.get("MAIND_VAULT_LOCAL") == "1" else []  # tests, or a box reached over SSH
    subprocess.Popen([sys.executable, "-m", "maind.vault_page", str(root), req["id"], *local], start_new_session=True,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parent.parent)})
    t0 = time.time()
    while time.time() - t0 < wait:
        r = vault.get_request(root, req["id"])
        if r.get("url") or r["state"] != "open":
            return r
        time.sleep(1)
    return vault.get_request(root, req["id"])


# ---------- drafts -> approvals ----------

def _answers(d) -> dict:
    """label -> answer, from a FormDraft (a list of pairs) or anything holding a plain map."""
    return d.answer_map() if hasattr(d, "answer_map") else dict(d.answers)


def prepare(st, agent, run_id: str, drafts: list, origin: dict, rid: str | None = None,
            repeat=None) -> tuple[list[str], list[dict]]:
    """Each draft: re-read the form here, resolve and validate the answers, write it once, preview it, propose it.
    A draft that needs the owner's details first waits: a secure form goes to them, and their submit prepares it again.
    `repeat(company, role) -> (held, notes)`: the form door's recent-contact check (maind.repeat); held drafts get no card."""
    root = st.root
    proposals, refused = [], []
    for i, d in enumerate(drafts):
        held, notes = repeat(d.company, getattr(d, "role", "")) if repeat else (None, [])
        if held:
            refused.append({"url": d.url, "company": d.company, "errors": f"held: {held}"})
            continue
        try:
            spec = read(root, d.url, d.login)
            answers, needs = resolve(root, spec, _answers(d), rid)
        except (FormError, ValidationError, vault.VaultError) as ex:
            refused.append({"url": d.url, "company": d.company, "errors": str(ex)[:1500]})
            continue
        except Exception as ex:  # noqa: BLE001  a page that won't load is a refused draft, not a crashed run
            refused.append({"url": d.url, "company": d.company, "errors": f"{type(ex).__name__}: {str(ex)[:500]}"})
            continue
        if needs:
            req = open_request(root, f"{d.company}: {d.role or spec.title}", _ask_fields(spec, needs, d.company),
                               on_done=[sys.executable, "-m", "maind.forms", "resume", str(root), "REQ"])
            req["on_done"] = [x if x != "REQ" else req["id"] for x in req["on_done"]]
            if rid:  # a follow-up question: keep the one-time answers the owner already gave for this form
                req["once"] = {**(vault.get_request(root, rid).get("once") or {}), **(req.get("once") or {})}
            vault._save_req(root, req)
            if rid:
                vault.close(root, rid)
            _write_private(home(root) / "waiting" / f"{req['id']}.json",
                           {"draft": {**{k: getattr(d, k) for k in ("url", "company", "role", "login", "why")}, "answers": _answers(d)},
                            "agent": agent.name, "run": run_id, "origin": origin})
            refused.append({"url": d.url, "company": d.company, "needs_info": [l for l, _ in needs],
                            "request": req["id"], "link": req.get("url", ""),
                            "errors": f"waiting for the owner's answers: {req.get('url') or 'link not up yet: maind vault requests'}"})
            continue
        missing = [f.label for f in spec.fields if f.required and f.label not in answers]
        draft = {"url": d.url, "company": d.company, "role": d.role, "login": d.login, "request": rid or "",
                 "spec": spec.model_dump(), "spec_sha": spec.sha(), "answers": answers}
        path = home(root) / "drafts" / f"{run_id}-{i}.json"
        _write_private(path, draft)
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        login_as = next((l["username"] for l in logins(root) if l["site"] == d.login), "") if d.login else ""
        shown = {k: ("•••••••• (" + v[7:] + ", from the vault)" if isinstance(v, str) and v.startswith("@vault:") else v)
                 for k, v in answers.items()}
        shot = home(root) / "runs" / f"preview-{run_id}-{i}"
        pv = fill(root, draft, shot, submit=False)  # the card shows the real form, filled: nothing sent or uploaded
        aid = st.propose({
            "kind": "form", "doer": agent.name, "origin": origin, "run": run_id,
            "text": f"form for {d.company}: {d.role or spec.title}", "why": d.why,
            "form": {"url": d.url, "company": d.company, "role": d.role, "title": spec.title, "login": d.login,
                     "login_as": login_as, "captcha": spec.captcha, "answers": shown, "missing_required": missing,
                     "fields": len(spec.fields)},
            "preview": {"state": pv["state"], "shot": str(shot / "filled.png"), "note": pv.get("output", ""),
                        "picked": pv.get("picked") or {}},
            "draft": str(path), "sha": sha, **({"repeat": notes} if notes else {})})
        proposals.append(aid)
    return proposals, refused


def reopen(root: Path, rid: str, serve: bool = True) -> dict:
    """A fresh request for the same questions (the first expired, or the owner lost it). The old link stops working.
    serve=False: no page, for asking in the chat (plain fields only; secrets always need the page)."""
    old = vault.get_request(root, rid)
    if old["state"] == "answered":
        raise FormError(f"{rid} is already answered")
    fields = [{k: v for k, v in f.items() if k not in ("default", "default_username")} for f in old["fields"]]
    on_done = [x if x != rid else "REQ" for x in old.get("on_done") or []]
    new = open_request(root, old["why"], fields, on_done) if serve else vault.request(root, old["why"], fields, on_done)
    new["on_done"] = [x if x != "REQ" else new["id"] for x in new["on_done"]]
    new["once"] = dict(old.get("once") or {})  # one-time answers the owner already gave for this form
    vault._save_req(root, new)
    w = home(root) / "waiting" / f"{rid}.json"
    if w.exists():
        w.rename(home(root) / "waiting" / f"{new['id']}.json")
    vault.close(root, rid)
    old = vault.get_request(root, rid)
    old["state"] = "replaced"
    vault._save_req(root, old)
    return vault.get_request(root, new["id"])


def resume(root: Path, rid: str) -> tuple[list[str], list[dict]]:
    """After the owner answers a request: prepare the waiting draft again, with their answers."""
    from types import SimpleNamespace
    from .state import State
    w = home(root) / "waiting" / f"{rid}.json"
    if not w.exists():
        raise FormError(f"no form waiting on {rid}")
    rec = json.loads(w.read_text())
    st = State(Path(root))
    out = prepare(st, SimpleNamespace(name=rec["agent"]), f"{rec['run']}-{rid[-4:]}",
                  [SimpleNamespace(**rec["draft"])], rec["origin"], rid=rid)
    w.unlink()
    return out


# ---------- after the human approves ----------

def _fill(page, f: FormField, v, folder: Path) -> str:
    """Put one answer in; return what the page now holds, for the check before submitting."""
    loc = page.locator(f.sel).first
    if f.kind == "text":
        loc.fill(str(v))
        return loc.input_value()
    if f.kind == "search":
        v = str(v)
        queries = [v] + ([v.split(",")[0].strip()] if "," in v else [])  # "Porto, Portugal" may need just "Porto"
        for q in queries:
            loc.click()
            loc.fill(q)
            page.wait_for_timeout(1800)
            opts = [o for o in page.get_by_role("option").all() if o.is_visible()]
            texts = [o.inner_text().strip() for o in opts]
            hit = best_option(v, texts)
            if hit:
                opts[texts.index(hit)].click()
                page.wait_for_timeout(400)
                return hit
        loc.fill("")
        page.keyboard.press("Escape")
        return ""
    if f.kind == "choice":
        if f.option_sels:
            r = page.locator(f.option_sels[v]).first
            r.check(force=True)
            return v if r.is_checked() else ""
        page.select_option(f.sel, label=v)
        return page.locator(f.sel).first.evaluate("e => e.options[e.selectedIndex].text").strip()
    if f.kind == "buttons":
        loc.get_by_role("button", name=v, exact=True).first.click()
        return v
    if f.kind == "multi":
        for o, s in f.option_sels.items():
            page.locator(s).first.set_checked(o in v, force=True)
        return v
    if f.kind == "check":
        loc.set_checked(bool(v), force=True)
        return loc.is_checked()
    if f.kind == "file":
        p = folder / v
        loc.set_input_files(str(p))
        return v
    raise FormError(f"can't fill a {f.kind}")


def _outcome(page, before: str) -> tuple[str, str]:
    body = page.evaluate("document.body.innerText")[:20000]
    for fr in page.frames:
        u = fr.url
        if ("recaptcha" in u and "bframe" in u) or ("hcaptcha" in u and "challenge" in u):
            box = fr.frame_element().bounding_box()
            if box and box["width"] > 50 and box["height"] > 50:
                return "captcha", "a captcha challenge appeared: the owner submits this one themselves"
    errs = page.locator("[aria-invalid=true]:visible, [role=alert]:visible")
    done = DONE_TEXT.search(body)
    if errs.count():
        msgs = "; ".join(t.strip() for t in errs.all_inner_texts() if t.strip())[:600]
        # A field left marked invalid with no message, on a page that says thanks, was sent
        # (a real contact form: its thank-you page was recorded as rejected). Any error text still rejects.
        if not (done and not msgs):
            return "rejected", msgs or f"{errs.count()} fields marked invalid"
    if done:
        return "submitted", done.group(0)
    return "unconfirmed", ("the page changed to " + page.url) if page.url != before else "no confirmation on the page"


def deliver(st, aid: str, submit: bool = True) -> dict:
    """Fill the approved form exactly as approved; submit unless this is a preview. One form at a time."""
    item, p = st.approval(aid)
    if item.get("kind") != "form":
        raise ValueError(f"{aid} is not a form")
    if submit and item.get("status") != "approved":
        raise ValueError(f"{aid} is not approved")
    if submit and (item.get("delivery") or {}).get("state") in ("filling", "submitted", "unconfirmed", "rejected", "captcha"):
        return item["delivery"]  # never submits twice
    raw = Path(item["draft"]).read_bytes()
    if hashlib.sha256(raw).hexdigest() != item["sha"]:
        res = {"state": "failed", "at": _now(), "output": "the draft changed after it was proposed: nothing filled"}
        if submit:
            item["delivery"] = res
            st.write(p, item)
        return res
    d = json.loads(raw)
    root = st.root
    out = home(root) / "runs" / aid
    if submit:
        item["delivery"] = {"state": "filling", "at": _now()}
        st.write(p, item)
    res = fill(root, d, out, submit)
    if submit:
        item, p = st.approval(aid)
        item["delivery"] = res
        st.write(p, item)
        if d.get("request"):
            vault.close(root, d["request"])  # one-time answers are dropped once the form went
    return res


def fill(root: Path, d: dict, out: Path, submit: bool) -> dict:
    """Open the form, check it's the one approved, fill every answer, check the page took them, screenshot;
    then submit only if asked. One form at a time on this box."""
    out.mkdir(parents=True, exist_ok=True)
    with open(home(root) / ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            with _browser(root, d["login"]) as page:
                _open(page, root, d["url"], d["login"])
                spec = _spec(page, d["url"])
                if spec.sha() != d["spec_sha"]:
                    raise FormError("the form changed since it was approved (fields, options or labels): nothing filled")
                folder, wrong, picked = home(root) / "files", [], {}
                for f in spec.fields:
                    if f.label not in d["answers"]:
                        continue
                    v = d["answers"][f.label]
                    if isinstance(v, str) and v.startswith("@vault:"):
                        v = vault.value(root, v[7:], d.get("request") or None)
                        if v is None:
                            raise FormError(f"{f.label}: its vault value is gone")
                    if f.kind == "file" and not submit:
                        continue  # a preview never uploads a file (some sites send it on pick)
                    got = _fill(page, f, v, folder)
                    if f.kind in ("text", "choice", "check") and got != v:
                        wrong.append(f"{f.label}: page holds {str(got)[:80]!r}")
                    elif f.kind == "search":
                        if not got:
                            wrong.append(f"{f.label}: no option in the list matches {str(v)[:80]!r}")
                        elif got != v:
                            picked[f.label] = got
                page.screenshot(path=str(out / "filled.png"), full_page=True)
                if wrong:
                    raise FormError("the page didn't take some answers, so nothing was submitted: " + "; ".join(wrong))
                if not submit:
                    return {"state": "previewed", "at": _now(), "output": f"filled, not submitted: {out / 'filled.png'}", "picked": picked}
                if not spec.submit:
                    raise FormError("no submit button found: nothing submitted")
                if spec.captcha in ("recaptcha", "hcaptcha", "turnstile"):
                    raise FormError(f"the form has a visible {spec.captcha}: filled, not submitted; the owner submits it themselves")
                before = page.url
                page.locator(spec.submit).first.click()
                _settle(page, 4000)
                page.screenshot(path=str(out / "after.png"), full_page=True)
                state, note = _outcome(page, before)
                return {"state": state, "at": _now(), "output": note, "shots": str(out)}
        except Exception as ex:  # noqa: BLE001
            return {"state": "failed", "at": _now(), "output": f"{type(ex).__name__}: {str(ex)[:800]}", "shots": str(out)}


def start(st, aid: str, brain_path: Path) -> Path:
    """After the human approves: queue the fill on its job's queue (the monitor runs it). Returns its log."""
    from . import jobs, manifest, monitor
    item, _ = st.approval(aid)
    job, run = jobs.job_of_card(st.root, item)
    step = monitor.enqueue(manifest.load(Path(brain_path)), "deliver", {"id": aid}, job=job, run=run, name="form")
    return monitor.log_path(st.root, step["id"])


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


if __name__ == "__main__":  # started by a vault page after the owner answers: python -m maind.forms resume <state> <request>
    if len(sys.argv) == 4 and sys.argv[1] == "resume":
        ok, bad = resume(Path(sys.argv[2]), sys.argv[3])
        print(json.dumps({"proposals": ok, "refused": bad}, ensure_ascii=False))
