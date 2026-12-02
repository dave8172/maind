"""A read-only MCP server for outside agents: one tool, read_form. Plain JSON-RPC over stdio, no SDK.

It lists a form's fields and the typed answers schema. It never types into or submits a form: that happens only in
`maind _deliver`, after the human approves. Its results are outside text and pass maind's PostToolUse scan.

Usage (the runner writes it into the run's MCP config): python -m maind.forms_mcp <state_dir>
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from .forms import FormError, for_agent, read

TOOL = {
    "name": "read_form",
    "description": ("Read a web form (a job application, a contact form): its fields, which are required, the options of "
                    "each choice, and the typed answers schema a draft must match. Reads only; nothing is typed or sent. "
                    "Draft the answers in your reply's `forms`; the human approves before anything is filled in."),
    "inputSchema": {"type": "object", "additionalProperties": False, "required": ["url"], "properties": {
        "url": {"type": "string", "description": "the form's own https URL (the application page, not the job post)"},
        "login": {"type": "string", "description": "a saved login's name, only if the form needs signing in"}}},
}


def handle(root: Path, msg: dict) -> dict | None:
    mid, method = msg.get("id"), msg.get("method", "")
    if mid is None:
        return None  # a notification
    if method == "initialize":
        res = {"protocolVersion": (msg.get("params") or {}).get("protocolVersion", "2025-06-18"),
               "capabilities": {"tools": {}}, "serverInfo": {"name": "maind-forms", "version": "0.1.0"}}
    elif method == "tools/list":
        res = {"tools": [TOOL]}
    elif method == "tools/call":
        p = msg.get("params") or {}
        a = p.get("arguments") or {}
        if p.get("name") != "read_form":
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "unknown tool"}}
        try:
            text, err = json.dumps(for_agent(root, read(root, str(a.get("url", "")), str(a.get("login", "")))), ensure_ascii=False), False
        except FormError as ex:
            text, err = str(ex), True
        except Exception as ex:  # noqa: BLE001
            text, err = f"{type(ex).__name__}: {str(ex)[:500]}", True
        res = {"content": [{"type": "text", "text": text}], "isError": err}
    elif method == "ping":
        res = {}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"no method {method}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": res}


def main() -> int:
    root = Path(sys.argv[1])
    for line in sys.stdin:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        out = handle(root, msg)
        if out is not None:
            sys.stdout.write(json.dumps(out) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
