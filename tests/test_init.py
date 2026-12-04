"""`maind init`: the skeleton of a new brain (DESIGN §14). Offline."""
import json

import pytest

from maind import manifest
from maind.init import init


def test_init_makes_a_valid_brain_and_keeps_existing_files(tmp_path):
    root = tmp_path / "shop"
    root.mkdir()
    (root / "CORE.md").write_text("# mine\n")
    (root / ".gitignore").write_text("node_modules/\n")
    done = init(root, "shop", state=tmp_path / "state")
    assert "kept CORE.md (exists)" in done
    assert (root / "CORE.md").read_text() == "# mine\n"
    assert (root / "PLAN.md").is_file() and (root / "maind/agents/dev.md").is_file()
    b = manifest.load(root / "maind" / "brain.toml")
    assert manifest.check(b) == []
    assert b.m.brain.orchestrator == "dev" and b.state == (tmp_path / "state").resolve()
    gi = (root / ".gitignore").read_text().splitlines()
    assert gi[0] == "node_modules/" and "*.sqlite" in gi


def test_init_merges_claude_settings_without_losing_rules(tmp_path):
    root = tmp_path / "b"
    (root / ".claude").mkdir(parents=True)
    (root / ".claude/settings.json").write_text(json.dumps({"permissions": {"deny": ["Edit(//x/**)"]}}))
    init(root, "bb", state=tmp_path / "s")
    s = json.loads((root / ".claude/settings.json").read_text())
    assert s["permissions"]["deny"] == ["Edit(//x/**)"]
    assert any(r.endswith("approve:*)") for r in s["permissions"]["ask"])
    cmds = [h["command"] for e in s["hooks"]["SessionStart"] for h in e["hooks"]]
    assert any("status --brief" in c and str(root) in c for c in cmds)
    assert any(c.endswith(" notices") for e in s["hooks"]["UserPromptSubmit"] for c in [h["command"] for h in e["hooks"]])


def test_init_no_claude_leaves_settings_alone(tmp_path):
    root = tmp_path / "b"
    root.mkdir()
    init(root, "bb", state=tmp_path / "s", claude=False)
    assert not (root / ".claude").exists()


@pytest.mark.parametrize("kw,msg", [
    ({"name": "Bad Name"}, "name"),
    ({"name": "ok", "orch": "human"}, "orchestrator"),
    ({"name": "ok", "core": "../x.md"}, "core"),
])
def test_init_refuses_bad_input(tmp_path, kw, msg):
    root = tmp_path / "b"
    root.mkdir()
    with pytest.raises(ValueError, match=msg):
        init(root, state=tmp_path / "s", **kw)


def test_init_refuses_existing_nested_and_state_inside(tmp_path):
    root = tmp_path / "b"
    root.mkdir()
    with pytest.raises(ValueError, match="outside"):
        init(root, "bb", state=root / "state")
    init(root, "bb", state=tmp_path / "s")
    with pytest.raises(ValueError, match="already a brain"):
        init(root, "bb", state=tmp_path / "s")
    (root / "sub").mkdir()
    with pytest.raises(ValueError, match="inside it"):
        init(root / "sub", "cc", state=tmp_path / "s2")


def test_check_wants_a_dump_in_its_databases_section(tmp_path):
    import sqlite3
    root = tmp_path / "b"
    root.mkdir()
    init(root, "bb", state=tmp_path / "s", claude=False)
    (root / "data").mkdir()
    sqlite3.connect(root / "data/contacts.sqlite").execute("create table c (id integer primary key)").connection.commit()
    (root / "data/contacts.sql").write_text("-- dump\n")
    m = root / "maind/brain.toml"
    m.write_text(m.read_text() + '\n[[section]]\nname = "contacts"\nkind = "restricted"\nowner = "dev"\n'
                 f'root = "{root}/data"\ninclude = ["*.sqlite"]\n')
    assert manifest.check(manifest.load(m)) == []  # a dump in no section: untidy, no wider readers
    m.write_text(m.read_text() + '\n[[section]]\nname = "open"\nkind = "department"\nowner = "dev"\nreaders = ["*"]\n'
                 f'root = "{root}/data"\ninclude = ["*.sql"]\n')
    assert any("dump" in e for e in manifest.check(manifest.load(m)))
    m.write_text(m.read_text().replace('include = ["*.sqlite"]', 'include = ["*.sqlite", "contacts.sql"]'))
    assert manifest.check(manifest.load(m)) == []  # the longer match keeps the dump with its database


def test_init_writes_the_runner_chosen(tmp_path):
    root = tmp_path / "shop"
    root.mkdir()
    init(root, "shop", state=tmp_path / "state", runner="pydantic", claude=False)
    b = manifest.load(root / "maind" / "brain.toml")
    assert b.m.brain.runner == "pydantic" and manifest.check(b) == []
    with pytest.raises(ValueError, match="runner"):
        init(tmp_path / "shop2", "shop2", runner="openai")


EXAMPLE_CHARTERS = {"scout": "reader-web.md", "mail-reader": "reader-mail.md", "form-reader": "reader-forms.md",
                    "sales": "department.md"}


def test_the_example_brain_passes_check(tmp_path):
    """templates/brain.example.toml is what onboarding starts from: with its paths real, it must check clean."""
    from pathlib import Path
    from maind import roles
    repo = Path(__file__).resolve().parent.parent
    home = tmp_path / "you"
    text = (repo / "templates" / "brain.example.toml").read_text().replace("/home/you", str(home))
    root = home / "acme"
    for d in ("sales/data", "reports/scout", "reports/forms", "mail/inbox", "mail/reports", "maind/agents", "decisions"):
        (root / d).mkdir(parents=True, exist_ok=True)
    (root / "maind" / "brain.toml").write_text(text)
    (root / "maind" / "agents" / "dev.md").write_text("dev.")
    for name, tpl in EXAMPLE_CHARTERS.items():
        (root / "maind" / "agents" / f"{name}.md").write_text((repo / "templates" / "agents" / tpl).read_text())
    b = manifest.load(root / "maind" / "brain.toml")
    assert manifest.check(b) == []
    assert b.m.brain.version == 2 and roles.drafts_forms(b, b.agent("sales"))
    w = " ".join(roles.warnings(b))
    assert "form-reader" in w and "mail-reader" not in w  # a mail reader has no way out
    assert "scout" not in w  # it runs on an API key: no account email in its context


def _old_brain(tmp_path):
    """A brain made by an older maind: SessionStart wired with plain `maind`, no notices hook, old queue state."""
    root = tmp_path / "b"
    root.mkdir()
    init(root, "bb", state=tmp_path / "s", claude=False)
    man = root / "maind" / "brain.toml"
    (root / ".claude").mkdir()
    (root / ".claude/settings.json").write_text(json.dumps({
        "permissions": {"deny": ["Edit(//x/**)"], "ask": ["Bash(maind approve:*)", "Bash(maind decline:*)"]},
        "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": f"maind --brain {man} status --brief"}]}]}}))
    (tmp_path / "s" / "jobs" / "queued").mkdir(parents=True)
    (tmp_path / "s" / "jobs" / "queued" / "j-1.json").write_text("{}")
    (tmp_path / "s" / "tasks").mkdir()
    return root


def test_upgrade_adds_only_what_is_missing_and_is_safe_to_repeat(tmp_path):
    from maind.init import upgrade
    root = _old_brain(tmp_path)
    done = upgrade(root, today="2026-12-03")
    s = json.loads((root / ".claude/settings.json").read_text())
    assert s["permissions"] == {"deny": ["Edit(//x/**)"], "ask": ["Bash(maind approve:*)", "Bash(maind decline:*)"]}
    assert len(s["hooks"]["SessionStart"]) == 1                       # the old line counts; no second one
    assert [h["command"] for e in s["hooks"]["UserPromptSubmit"] for h in e["hooks"]][0].endswith(
        f"--brain {root / 'maind' / 'brain.toml'} notices")
    assert "UserPromptSubmit: maind notices" in done
    assert not (tmp_path / "s" / "jobs").exists() and not (tmp_path / "s" / "tasks").exists()
    assert (tmp_path / "s" / "jobs-before-0.3-2026-12-03" / "queued" / "j-1.json").exists()   # set aside, kept
    assert (tmp_path / "s" / "tasks-before-0.3-2026-12-03").is_dir()
    assert upgrade(root, today="2026-12-03") == []


def test_upgrade_keeps_new_job_folders(tmp_path):
    from maind.init import upgrade
    root = tmp_path / "b"
    root.mkdir()
    init(root, "bb", state=tmp_path / "s", claude=False)
    (tmp_path / "s" / "jobs" / "done").mkdir(parents=True)          # a 0.3 job that happens to be named "done"
    (tmp_path / "s" / "jobs" / "done" / "job.json").write_text("{}")
    assert upgrade(root, claude=False) == []
    assert (tmp_path / "s" / "jobs" / "done" / "job.json").exists()


def test_upgrade_refuses_a_folder_without_a_brain(tmp_path):
    from maind.init import upgrade
    with pytest.raises(ValueError, match="no brain here"):
        upgrade(tmp_path)


def test_init_includes_only_patterns_that_match_something(tmp_path):
    root = tmp_path / "shop"
    root.mkdir()
    init(root, "shop", state=tmp_path / "s", claude=False)
    b = manifest.load(root / "maind" / "brain.toml")
    inc = {s.name: s.include for s in b.m.section}
    assert inc["rules"] == ["maind/**"] and inc["company"] == ["PLAN.md"]
    text = (root / "maind" / "brain.toml").read_text()
    assert '# add "CLAUDE.md", "AGENTS.md", ".claude/**" once they exist' in text
    assert '# add "decisions/**" once they exist' in text


def test_init_keeps_patterns_for_files_that_exist(tmp_path):
    root = tmp_path / "shop"
    (root / "decisions").mkdir(parents=True)
    (root / "decisions" / "2026-01.md").write_text("x\n")
    (root / "AGENTS.md").write_text("x\n")
    init(root, "shop", state=tmp_path / "s")
    inc = {s.name: s.include for s in manifest.load(root / "maind" / "brain.toml").m.section}
    assert inc["rules"] == ["AGENTS.md", "maind/**", ".claude/**"]
    assert inc["company"] == ["PLAN.md", "decisions/**"]
    assert manifest.check(manifest.load(root / "maind" / "brain.toml")) == []
