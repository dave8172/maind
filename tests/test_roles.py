"""Roles (DESIGN §3): readers read, departments decide, doors act. Offline: manifest checks only."""
import textwrap
from pathlib import Path

import pytest

from maind import manifest, roles
from maind.runner import Refused, run


def _brain(tmp_path, *, agents_extra="", sections_extra="", doors="", version=2, edit=None):
    root = tmp_path / "co"
    (root / "maind" / "agents").mkdir(parents=True, exist_ok=True)
    for d in ("reports", "mkt", "inbox"):
        (root / d).mkdir(exist_ok=True)
    for n in ("dev", "scout", "mkt"):
        (root / "maind" / "agents" / f"{n}.md").write_text(f"{n} charter.")
    (root / "CORE.md").write_text("# Core\n")
    (root / "PLAN.md").write_text("# Plan\n")
    send = tmp_path / "send"
    send.write_text("#!/bin/sh\n")
    toml = textwrap.dedent(f"""
        [brain]
        name = "co"
        state = "{tmp_path / 'state'}"
        orchestrator = "dev"
        judge_model = ""
        version = {version}

        [[section]]
        name = "core"
        kind = "core"
        owner = "human"
        readers = ["*"]
        root = "{root}"
        include = ["CORE.md"]
        load = true

        [[section]]
        name = "company"
        kind = "company"
        owner = "dev"
        root = "{root}"
        include = ["PLAN.md"]

        [[section]]
        name = "rules"
        kind = "rules"
        owner = "human"
        root = "{root}/maind"

        [[section]]
        name = "reports"
        kind = "department"
        owner = "scout"
        readers = ["mkt", "dev"]
        root = "{root}/reports"
        outside = true
        open = true

        [[section]]
        name = "marketing"
        kind = "department"
        owner = "mkt"
        root = "{root}/mkt"

        [[section]]
        name = "inbox"
        kind = "restricted"
        owner = "dev"
        root = "{root}/inbox"
        outside = true
        {sections_extra}

        [[agent]]
        name = "dev"
        role = "orchestrator"
        charter = "agents/dev.md"

        [[agent]]
        name = "scout"
        role = "reader"
        source = "web"
        charter = "agents/scout.md"
        tools = ["Read", "Glob", "Grep", "WebSearch", "WebFetch"]

        [[agent]]
        name = "mkt"
        role = "department"
        charter = "agents/mkt.md"
        {agents_extra}

        [[door]]
        name = "send"
        kind = "mail"
        command = "{send}"
        owner = "mkt"
        {doors}
    """)
    if edit:
        toml = edit(toml)
    p = root / "maind" / "brain.toml"
    p.write_text(toml)
    return manifest.load(p)


def _errs(b):
    return " | ".join(manifest.check(b))


def test_v2_brain_is_ok_and_warns_about_the_claude_runner(tmp_path):
    b = _brain(tmp_path)
    assert manifest.check(b) == []
    w = " ".join(roles.warnings(b))
    assert "scout" in w and "account email" in w
    b.agent("scout").runner = "pydantic"
    assert "account email" not in " ".join(roles.warnings(b))


def test_reader_sees_only_open_sections(tmp_path):
    b = _brain(tmp_path)
    b.section("marketing").readers = ["scout"]
    assert "a reader sees only open sections, not marketing" in _errs(b)
    assert "together" in _errs(b)  # web + private + a way out
    b.section("marketing").open = True
    assert manifest.check(b) == []


def test_reader_has_one_source(tmp_path):
    b = _brain(tmp_path)
    b.agent("scout").tools += ["mcp__crm__search"]
    assert "may not hold ['mcp__crm__search']" in _errs(b)
    b = _brain(tmp_path)
    b.agent("scout").forms = True
    assert "read_form belongs to a forms reader" in _errs(b)
    b.agent("scout").source = None
    b.agent("scout").forms = False
    assert "exactly one source" in _errs(b)


def test_mcp_reader_lists_its_read_tools(tmp_path):
    b = _brain(tmp_path)
    a = b.agent("scout")
    a.source, a.tools = "mcp:crm", ["Read", "mcp__crm__search"]
    assert "mcp_read_tools" in _errs(b)
    a.mcp_read_tools = ["search"]
    assert "needs mcp_config" in _errs(b)
    cfg = tmp_path / "crm.json"
    a.mcp_config = str(cfg)
    assert "unreadable" in _errs(b)
    cfg.write_text('{"mcpServers": {"hubspot": {"command": "x"}}}')  # a different key filters every tool out
    assert "must match source mcp:crm" in _errs(b)
    cfg.write_text('{"mcpServers": {"crm": {"command": "x"}}}')
    assert manifest.check(b) == []
    a.tools.append("mcp__crm__delete")  # a write tool is a door, never an agent's
    assert "mcp__crm__delete" in _errs(b)


def test_department_holds_no_outside_tools(tmp_path):
    b = _brain(tmp_path)
    b.agent("mkt").tools = ["Read", "WebFetch"]
    e = _errs(b)
    assert "inside agents hold no outside tools" in e and "together" in e  # its own private section + web
    b = _brain(tmp_path)
    b.section("inbox").readers = ["mkt"]  # raw mail goes to a reader, never a department
    assert "raw outside section inbox" in _errs(b)


def test_reader_owns_only_its_report_section(tmp_path):
    b = _brain(tmp_path)
    b.section("company").owner = "scout"
    assert "a reader owns only its report section" in _errs(b)
    b = _brain(tmp_path)
    b.section("reports").open = False
    assert "a reader owns only its report section" in _errs(b)


def test_raw_outside_text_is_saved_by_a_trusted_tool(tmp_path):
    b = _brain(tmp_path)
    b.section("inbox").owner = "mkt"
    assert "raw outside text is saved by a trusted tool" in _errs(b)


def test_company_and_restricted_are_never_open(tmp_path):
    b = _brain(tmp_path)
    b.section("company").open = True
    b.section("inbox").open = True
    e = _errs(b)
    assert "a company section is never open" in e and "a restricted section is never open" in e


@pytest.mark.parametrize("extra, why", [
    ('model = "sonnet"', "a door is code, not a model"),
    ('charter = "agents/mkt.md"', "a door is code, not a model"),
])
def test_door_is_never_a_model(tmp_path, extra, why):
    assert why in _errs(_brain(tmp_path, doors=extra))


def test_door_owner_and_command(tmp_path):
    b = _brain(tmp_path)
    b.m.door[0].owner = "scout"
    assert "owner must be a department or the orchestrator" in _errs(b)
    b = _brain(tmp_path)
    b.m.door[0].command = "/nowhere/send"
    assert "not found" in _errs(b)
    b = _brain(tmp_path)
    b.m.door[0].name = "mkt"
    assert "taken by an agent" in _errs(b)


def test_v2_wants_roles_not_zones_and_one_orchestrator(tmp_path):
    b = _brain(tmp_path)
    b.agent("mkt").zone = "outside"
    assert "version 2 uses role, not zone" in _errs(b)
    b = _brain(tmp_path)
    b.agent("mkt").role = None
    assert "needs a role" in _errs(b)
    b = _brain(tmp_path)
    b.agent("mkt").role = "orchestrator"
    assert "exactly one agent has role orchestrator" in _errs(b)
    b = _brain(tmp_path)
    b.agent("mkt").source = "web"
    assert "only readers have a source" in _errs(b)


def test_v1_brain_keeps_zones_and_warns_about_mixed_agents(tmp_path):
    def to_v1(t):
        return (t.replace('role = "orchestrator"', 'zone = "trusted"')
                 .replace('role = "reader"\nsource = "web"', 'zone = "outside"')
                 .replace('role = "department"', 'zone = "outside"')
                 .replace("outside = true\nopen = true\n", "")  # report sections and doors are v2
                 .split("[[door]]")[0])
    b = _brain(tmp_path, version=1, edit=to_v1)
    assert manifest.check(b) == []
    b.section("marketing").readers = ["scout"]  # web + a private section + a way out
    assert manifest.check(b) == []  # v1 behaviour is unchanged ...
    w = " ".join(roles.warnings(b))
    assert "scout" in w and "before version = 2" in w  # ... but the owner sees what v2 would refuse
    b.agent("mkt").role = "department"
    assert "role and source need version = 2" in _errs(b)


def test_run_refuses_a_brain_that_breaks_its_roles(tmp_path):
    b = _brain(tmp_path)
    b.section("marketing").readers = ["scout"]
    with pytest.raises(Refused, match="role rules"):
        run(b, "scout", "look", {"type": "human", "words": "look"}, judge_on=False)


def test_mcp_server_and_mail_tool_stay_off_the_wrong_agents(tmp_path):
    b = _brain(tmp_path)
    b.agent("scout").mcp_config = str(tmp_path / "mcp.json")
    assert "an MCP server belongs to an mcp reader" in _errs(b)
    b = _brain(tmp_path)
    b.agent("scout").mail_tool = str(tmp_path / "send")
    assert "sending mail is a door" in _errs(b)
    b = _brain(tmp_path)
    b.agent("mkt").mcp_config = str(tmp_path / "mcp.json")  # an MCP server is outside input and a way out
    e = _errs(b)
    assert "inside agents hold no outside tools" in e and "an MCP server" in e and "together" in e


MAIL_READER = """
        [[agent]]
        name = "mailr"
        role = "reader"
        source = "mail"
        charter = "agents/scout.md"
"""
MAIL_REPORTS = """
        [[section]]
        name = "mail-reports"
        kind = "department"
        owner = "mailr"
        readers = ["mkt"]
        root = "{root}"
        outside = true
"""


def _mail_brain(tmp_path):
    (tmp_path / "co" / "mailrep").mkdir(parents=True, exist_ok=True)
    b = _brain(tmp_path, agents_extra=MAIL_READER, sections_extra=MAIL_REPORTS.format(root=tmp_path / "co" / "mailrep"))
    b.section("inbox").readers = ["mailr"]
    return b


def test_a_mail_reader_reads_the_raw_mail_and_keeps_its_report_private(tmp_path):
    b = _mail_brain(tmp_path)
    assert manifest.check(b) == []
    b.agent("mailr").tools += ["WebFetch"]  # a way out next to the mail: refused
    e = _errs(b)
    assert "may not hold ['WebFetch']" in e and "together" in e


def test_only_a_mail_reader_reads_raw_mail(tmp_path):
    b = _mail_brain(tmp_path)
    b.section("inbox").readers = ["scout"]  # a web reader with the mail: the three meet
    e = _errs(b)
    assert "not inbox" in e and "together" in e
    b = _mail_brain(tmp_path)
    b.section("inbox").readers = ["mkt"]  # a department never reads raw outside text
    assert "inside agents hold no outside tools or raw outside text" in _errs(b)


def test_a_web_reader_report_must_be_open(tmp_path):
    b = _brain(tmp_path)
    b.section("reports").open = False
    assert "a reader owns only its report section" in _errs(b)


FORM_DOOR = """
        [[door]]
        name = "fill"
        kind = "form"
        command = "builtin"
        owner = "mkt"
"""


def test_builtin_is_for_a_form_door_only(tmp_path):
    assert manifest.check(_brain(tmp_path, doors=FORM_DOOR)) == []
    b = _brain(tmp_path, doors=FORM_DOOR.replace('kind = "form"', 'kind = "post"'))
    assert "only a form door is builtin" in _errs(b)


def test_doors_decide_what_a_department_may_put_in_its_reply(tmp_path):
    b = _brain(tmp_path)
    mkt, scout = b.agent("mkt"), b.agent("scout")
    assert roles.mail_tool(b, mkt) == str(tmp_path / "send") and not roles.drafts_forms(b, mkt)
    assert roles.mail_tool(b, scout) is None
    b = _brain(tmp_path, doors=FORM_DOOR)
    assert roles.drafts_forms(b, b.agent("mkt"))
    b.agent("scout").source, b.agent("scout").forms = "forms", True
    assert not roles.drafts_forms(b, b.agent("scout"))  # a forms reader reads forms; it never drafts one


def test_v1_keeps_mail_tool_and_forms_on_the_agent(tmp_path):
    b = _brain(tmp_path)
    b.m.brain.version = 1
    b.m.door.clear()
    a = b.agent("mkt")
    a.mail_tool, a.forms = "/bin/true", True
    assert roles.mail_tool(b, a) == "/bin/true" and roles.drafts_forms(b, a)


def test_claude_runner_allows_an_mcp_readers_listed_read_tools_only(tmp_path, monkeypatch):
    import json
    import subprocess
    from maind import runner
    from maind.state import State
    b = _brain(tmp_path)
    a = b.agent("scout")
    a.source, a.tools, a.mcp_read_tools = "mcp:crm", ["Read"], ["search", "get"]
    a.mcp_config = str(tmp_path / "mcp.json")
    seen = {}
    monkeypatch.setattr(runner.subprocess, "run",
                        lambda cmd, **kw: seen.setdefault("cmd", cmd) and subprocess.CompletedProcess(cmd, 1, "", "x"))
    rd, view = tmp_path / "rd", tmp_path / "view"
    rd.mkdir(), view.mkdir()
    runner._run_claude(State(b.state), a, "p", "t", view, rd, "sonnet")
    allow = json.loads((rd / "settings.json").read_text())["permissions"]["allow"]
    assert allow == ["mcp__crm__search", "mcp__crm__get"]
    assert seen["cmd"][seen["cmd"].index("--mcp-config") + 1] == a.mcp_config and "--strict-mcp-config" in seen["cmd"]


def test_the_claude_runner_takes_claude_models_only(tmp_path):
    b = _brain(tmp_path)
    b.agent("mkt").model = "openai:gpt-5.2"
    assert "isn't a Claude model" in _errs(b)
    b.agent("mkt").runner = "pydantic"  # any provider Pydantic AI supports
    assert manifest.check(b) == []
    b.m.brain.judge_model = "openai:gpt-5-mini"
    e = _errs(b)
    assert "the judge openai:gpt-5-mini runs on this agent's claude runner" in e and "agent mkt" not in e
    b.m.brain.runner = "pydantic"
    assert manifest.check(b) == []
    b.agent("mkt").model = "anthropic:claude-sonnet-5-5"
    assert manifest.check(b) == []
