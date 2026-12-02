"""The human's vault: their own details and logins, encrypted at rest, collected through a one-time secure form.

- Items: `field` (name, phone, salary... shown to the owner on approval cards), `secret` (never shown, never sent to a model),
  and `login` (a site's domain, login page, username and password). Agents only ever see item names.
- At rest: one Fernet-encrypted file (AES-128-CBC + HMAC-SHA256, `cryptography`). The key sits beside it, mode 0600:
  this keeps values out of backups, greps, logs and agent views; it does not protect against root on this box.
- Collecting: `request()` makes a one-time form (saved values prefilled, secrets never; "save for next time" ticked by
  default). `serve()` puts it behind a short-lived https link (a Cloudflare quick tunnel, free, no account) that closes
  after one submit or an hour. Unsaved answers are kept for that request only and dropped once used.
"""
from __future__ import annotations

import json
import os
import re
import secrets as pysecrets
import time
from pathlib import Path

KEY = re.compile(r"^[a-z][a-z0-9_.:-]{0,79}$")
TTL = int(os.environ.get("MAIND_VAULT_TTL", 60 * 60))  # one hour: answers relayed by phone take a while


class VaultError(Exception):
    pass


def _dir(root: Path) -> Path:
    d = Path(root) / "vault"
    for sub in ("", "requests"):
        (d / sub).mkdir(parents=True, exist_ok=True)
        os.chmod(d / sub, 0o700)
    return d


def _write(p: Path, data: bytes) -> None:
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.chmod(p, 0o600)


def _fernet(root: Path):
    try:
        from cryptography.fernet import Fernet
    except ImportError as ex:
        raise VaultError("the vault needs `cryptography`: pip install maind[forms]") from ex
    k = _dir(root) / "key"
    if not k.exists():
        _write(k, Fernet.generate_key())
    return Fernet(k.read_bytes())


def _load(root: Path, name: str = "items") -> dict:
    p = _dir(root) / f"{name}.enc"
    return json.loads(_fernet(root).decrypt(p.read_bytes())) if p.exists() else {}


def _save(root: Path, data: dict, name: str = "items") -> None:
    _write(_dir(root) / f"{name}.enc", _fernet(root).encrypt(json.dumps(data, ensure_ascii=False).encode()))


# ---------- items ----------

def put(root: Path, key: str, value, kind: str = "field", label: str = "") -> None:
    if not KEY.match(key):
        raise VaultError(f"bad item name {key!r}: lowercase letters, digits and . _ : -")
    if kind not in ("field", "secret", "login"):
        raise VaultError(f"bad kind {kind}")
    items = _load(root)
    items[key] = {"kind": kind, "value": value, "label": label or items.get(key, {}).get("label", ""), "saved_at": _now()}
    _save(root, items)


def get(root: Path, key: str):
    it = _load(root).get(key)
    return None if it is None else it["value"]


def kind(root: Path, key: str) -> str | None:
    it = _load(root).get(key)
    return None if it is None else it["kind"]


def remove(root: Path, key: str) -> bool:
    items = _load(root)
    if key in items:
        del items[key]
        _save(root, items)
        return True
    return False


def names(root: Path) -> list[dict]:
    """What anyone but the fill step may see: names, kinds, labels, dates. Never values."""
    return [{"name": k, "kind": v["kind"], "label": v.get("label", ""), "saved_at": v.get("saved_at", "")}
            for k, v in sorted(_load(root).items())]


def login(root: Path, site: str) -> dict | None:
    v = get(root, f"login:{site}")
    return v if isinstance(v, dict) else None


def masked(value, k: str) -> str:
    if k == "field":
        return str(value)
    if k == "login":
        return f"signs in as {value.get('username', '?')} on {value.get('domain', '?')}"
    return "•" * 8


# ---------- one-time requests ----------

def request(root: Path, why: str, fields: list[dict], on_done: list[str] | None = None) -> dict:
    """A one-time form. Each field: {key, label, kind: field|secret|login, input: text|textarea|number|email|tel|choice,
    options, domain/login_url for a login}. Saved field values are prefilled; secrets and passwords never are."""
    if not fields:
        raise VaultError("nothing to ask")
    for f in fields:
        if not KEY.match(f["key"]):
            raise VaultError(f"bad item name {f['key']!r}")
        f.setdefault("kind", "field")
        f.setdefault("label", f["key"])
        f.setdefault("input", "text")
        if f["kind"] == "field":
            saved = get(root, f["key"])
            if saved is not None:
                f["default"] = saved
        if f["kind"] == "login":
            saved = login(root, f["key"].split(":", 1)[-1])
            if saved:
                f["default_username"] = saved.get("username", "")
    rid = "v-" + time.strftime("%Y%m%d-%H%M%S") + "-" + pysecrets.token_hex(2)
    req = {"id": rid, "why": why, "fields": fields, "token": pysecrets.token_urlsafe(24), "at": _now(),
           "expires": time.time() + TTL, "state": "open", "on_done": on_done or [], "url": ""}
    _save_req(root, req)
    return req


def _req_path(root: Path, rid: str) -> Path:
    if not re.fullmatch(r"v-\d{8}-\d{6}-[0-9a-f]{4}", rid):
        raise VaultError(f"no request {rid}")
    return _dir(root) / "requests" / f"{rid}.enc"


def _save_req(root: Path, req: dict) -> None:
    _write(_req_path(root, req["id"]), _fernet(root).encrypt(json.dumps(req, ensure_ascii=False).encode()))


def get_request(root: Path, rid: str) -> dict:
    p = _req_path(root, rid)
    if not p.exists():
        raise VaultError(f"no request {rid}")
    req = json.loads(_fernet(root).decrypt(p.read_bytes()))
    if req["state"] == "open" and time.time() > req["expires"]:
        req["state"] = "expired"
    return req


def requests(root: Path) -> list[dict]:
    out = []
    for p in sorted((_dir(root) / "requests").glob("v-*.enc")):
        r = get_request(root, p.stem)
        out.append({k: r[k] for k in ("id", "why", "state", "url", "at")} | {"fields": [f["label"] for f in r["fields"]]})
    return out


def answer(root: Path, rid: str, token: str, form: dict) -> dict:
    """The page's submit. Saves ticked answers to the vault; unticked ones stay with this request only."""
    req = get_request(root, rid)
    if not pysecrets.compare_digest(token, req["token"]):
        raise VaultError("wrong link")
    if req["state"] != "open":
        raise VaultError(f"this form is {req['state']}")
    once = dict(req.get("once") or {})  # one-time answers carried from an earlier question for the same form
    for f in req["fields"]:
        k, save = f["key"], form.get(f"save:{f['key']}") == "on"
        if f["kind"] == "login":
            user, pw = form.get(f"{k}:username", "").strip(), form.get(f"{k}:password", "")
            if not user or not pw:
                raise VaultError(f"{f['label']}: username and password are both needed")
            val = {"domain": f["domain"], "login_url": f["login_url"], "username": user, "password": pw}
        else:
            val = form.get(k, "")
            val = val.strip() if f["kind"] == "field" else val
            if not val and f.get("required", True):
                raise VaultError(f"{f['label']} is empty")
            if f.get("input") == "choice" and val not in f.get("options", []):
                raise VaultError(f"{f['label']}: pick one of the options")
        if save:
            put(root, k, val, f["kind"], f["label"])
        else:
            once[k] = val
    req.update(state="answered", answered_at=_now(), once=once, token="")
    _save_req(root, req)
    return req


def value(root: Path, key: str, rid: str | None = None):
    """A value for the fill step: this request's one-time answer first, then the vault."""
    if rid:
        try:
            once = get_request(root, rid).get("once") or {}
            if key in once:
                return once[key]
        except VaultError:
            pass
    return get(root, key)


def close(root: Path, rid: str) -> None:
    """Drop a request's one-time answers once they've been used (or it's no longer needed)."""
    try:
        req = get_request(root, rid)
    except VaultError:
        return
    req.update(once={}, token="", state="closed" if req["state"] in ("answered", "closed") else req["state"])
    _save_req(root, req)


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
