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
