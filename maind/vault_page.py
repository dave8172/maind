"""Serve one vault request as a one-time https page, then close.

Usage (started detached by `maind vault ask`): python -m maind.vault_page <state_dir> <request_id> [--local]

- Listens on 127.0.0.1 only. A Cloudflare quick tunnel (`cloudflared tunnel --url`, free, no account, no DNS) gives it
  a random https address for as long as this process lives. --local skips the tunnel (reach it over SSH instead).
- Only /<request>/<token> exists; anything else is a 404. One submit, or an hour, then the page and tunnel close.
- What's typed goes from the owner's browser straight into the vault. No model sees it; the chat only ever shows the link.
"""
from __future__ import annotations

import html
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

from . import vault

HEAD = {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
        "X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'"}
CSS = ("body{font:16px/1.45 system-ui,sans-serif;max-width:34rem;margin:1.5rem auto;padding:0 1rem;color:#111}"
       "label{display:block;font-weight:600;margin:1.1rem 0 .3rem}input[type=text],input[type=email],input[type=tel],"
       "input[type=number],input[type=password],select,textarea{width:100%;box-sizing:border-box;padding:.55rem;font:inherit;"
       "border:1px solid #888;border-radius:6px}textarea{min-height:6rem}.save{font-weight:400;font-size:.9rem;margin:.35rem 0 0}"
       ".note{color:#555;font-size:.9rem}button{margin-top:1.4rem;padding:.7rem 1.4rem;font:inherit;font-weight:600;"
       "border:0;border-radius:6px;background:#111;color:#fff}.err{color:#a00}")


def page(req: dict, error: str = "") -> str:
    e = html.escape
    rows = []
    for f in req["fields"]:
        k, lab = e(f["key"]), e(f["label"])
        if f["kind"] == "login":
            rows.append(f"<label for='{k}-u'>{lab}: username</label><input type=text id='{k}-u' name='{k}:username' "
                        f"value='{e(f.get('default_username', ''))}' autocomplete=off>"
                        f"<label for='{k}-p'>{lab}: password</label><input type=password id='{k}-p' name='{k}:password' autocomplete=off>"
                        f"<p class=note>Used only on {e(f['domain'])}.</p>")
        elif f["kind"] == "secret":
            rows.append(f"<label for='{k}'>{lab}</label><input type=password id='{k}' name='{k}' autocomplete=off>")
        elif f.get("input") == "choice":
            opts = "".join(f"<option{' selected' if o == f.get('default') else ''}>{e(o)}</option>" for o in f.get("options", []))
            rows.append(f"<label for='{k}'>{lab}</label><select id='{k}' name='{k}'><option value=''>Choose…</option>{opts}</select>")
        elif f.get("input") == "textarea":
            rows.append(f"<label for='{k}'>{lab}</label><textarea id='{k}' name='{k}'>{e(str(f.get('default', '')))}</textarea>")
        else:
            t = f.get("input") if f.get("input") in ("email", "tel", "number") else "text"
            rows.append(f"<label for='{k}'>{lab}</label><input type={t} id='{k}' name='{k}' value='{e(str(f.get('default', '')))}'>")
        if f.get("hint"):
            rows.append(f"<p class=note>{e(f['hint'])}</p>")
        rows.append(f"<label class=save><input type=checkbox name='save:{k}' checked> Save for next time</label>")
    err = f"<p class=err>{e(error)}</p>" if error else ""
    return (f"<!doctype html><meta name=viewport content='width=device-width,initial-scale=1'><title>maind: {e(req['why'])}</title>"
            f"<style>{CSS}</style><h1 style='font-size:1.3rem'>{e(req['why'])}</h1>"
            "<p class=note>This goes straight into your maind vault on your own server. No AI model sees it. "
            "Untick “Save for next time” to use a value for this one form only.</p>"
            f"{err}<form method=post>{''.join(rows)}<button>Save</button></form>")


def done_page(n: int) -> str:
    return (f"<!doctype html><meta name=viewport content='width=device-width,initial-scale=1'><style>{CSS}</style>"
            f"<h1 style='font-size:1.3rem'>Saved</h1><p>{n} answer{'s' if n != 1 else ''} stored. This link no longer works; "
            "you can close the page and go back to the chat.</p>")


def serve(root: Path, rid: str, local: bool = False) -> int:
    req = vault.get_request(root, rid)
    path = f"/{rid}/{req['token']}"
    stop = threading.Event()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code: int, body: str):
            b = body.encode()
            self.send_response(code)
            for k, v in HEAD.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            if self.path != path:
                return self._send(404, "not found")
            r = vault.get_request(root, rid)
            if r["state"] != "open":
                return self._send(410, f"This form is {r['state']}.")
            self._send(200, page(r))

        def do_POST(self):
            if self.path != path:
                return self._send(404, "not found")
            n = min(int(self.headers.get("Content-Length") or 0), 200_000)
            form = {k: v[0] for k, v in parse_qs(self.rfile.read(n).decode("utf-8", "replace"), keep_blank_values=True).items()}
            try:
                r = vault.answer(root, rid, req["token"], form)
            except vault.VaultError as ex:
                return self._send(400, page(vault.get_request(root, rid), str(ex)))
            self._send(200, done_page(len(r["fields"])))
            if r.get("on_done"):  # e.g. re-prepare the form that was waiting for these answers
                with open(Path(root) / "vault" / "requests" / f"{rid}.log", "a") as log:
                    subprocess.Popen(r["on_done"], start_new_session=True, stdout=log, stderr=subprocess.STDOUT,
                                     env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parent.parent)})
            stop.set()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    tunnel = None
    base = f"http://127.0.0.1:{port}"
    if not local:
        tunnel = subprocess.Popen(["cloudflared", "tunnel", "--no-autoupdate", "--url", base],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        found = threading.Event()
        holder = {}

        def watch():
            for line in tunnel.stderr:
                m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", line)
                if m and not found.is_set():
                    holder["url"] = m.group(0)
                    found.set()
        threading.Thread(target=watch, daemon=True).start()
        if not found.wait(45):
            tunnel.terminate()
            r = vault.get_request(root, rid)
            r["state"] = "failed"
            vault._save_req(root, r)
            srv.shutdown()
            return 1
        base = holder["url"]
        import urllib.request  # hand out the link only once it answers from outside (a fresh tunnel name can lag)
        t0 = time.time()
        while time.time() - t0 < 30:
            try:
                if urllib.request.urlopen(base + path, timeout=5).status == 200:
                    break
            except Exception:
                time.sleep(1.5)
    r = vault.get_request(root, rid)
    r["url"] = base + path
    vault._save_req(root, r)
    while not stop.wait(3):  # close early once it's answered elsewhere (in the chat) or replaced
        if time.time() > req["expires"] or vault.get_request(root, rid)["state"] != "open":
            break
    time.sleep(1.5)  # let the "Saved" page reach the browser
    srv.shutdown()
    if tunnel:
        tunnel.terminate()
    return 0


if __name__ == "__main__":
    sys.exit(serve(Path(sys.argv[1]), sys.argv[2], local="--local" in sys.argv))
