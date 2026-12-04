"""Recent-contact checks on mail and form doors (maind.repeat)."""
import sqlite3
from datetime import date
from types import SimpleNamespace

from maind import repeat
from maind.models import Door, Repeat


def brain(tmp_path, rules):
    db = tmp_path / "crm.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE jobs (company TEXT, role TEXT, state TEXT, date_applied TEXT)")
    con.execute("CREATE TABLE consulting (company TEXT, status TEXT, last_contacted TEXT)")
    con.executemany("INSERT INTO jobs VALUES (?,?,?,?)", [
        ("Nimbus Labs (seed)", "Evals Engineer", "applied", "2026-11-30"),
        ("Old Co", "AI Engineer", "applied", "2026-01-02"),
        ("Undated Inc", "Agent Engineer", "applied", ""),
        ("Lead Co", "Agent Engineer", "lead", ""),
    ])
    con.executemany("INSERT INTO consulting VALUES (?,?,?)", [("Acme AI", "contacted", "2026-11-20")])
    con.commit()
    con.close()
    door = Door(name="forms", kind="form", command="builtin", owner="mkt", repeat=rules)
    sec = SimpleNamespace(name="contacts", root=str(tmp_path))
    b = SimpleNamespace(section=lambda n: sec if n == "contacts" else (_ for _ in ()).throw(KeyError(n)),
                        m=SimpleNamespace(door=[door]))
    return b, door


JOBS = Repeat(section="contacts", db="crm.sqlite", table="jobs", date="date_applied", days=60,
              status="state", statuses=["applied", "shortlisted"], role="role")
CONSULT = Repeat(section="contacts", db="crm.sqlite", table="consulting", date="last_contacted", days=90, hold=False)
TODAY = date(2026, 12, 4)


def check(b, door, company, role=""):
    return repeat.verdict(repeat.hits(b, door, company, TODAY), role)


def test_same_role_recent_is_held(tmp_path):
    b, door = brain(tmp_path, [JOBS])
    held, _ = check(b, door, "nimbus", "Evals Engineer")
    assert held and "2026-11-30" in held


def test_other_role_goes_through_with_a_note(tmp_path):
    b, door = brain(tmp_path, [JOBS])
    held, notes = check(b, door, "Nimbus", "Founding Engineer")
    assert held is None and notes and "Evals Engineer" in notes[0]


def test_old_rows_and_leads_pass(tmp_path):
    b, door = brain(tmp_path, [JOBS])
    assert check(b, door, "Old Co", "AI Engineer") == (None, [])
    assert check(b, door, "Lead Co", "Agent Engineer") == (None, [])


def test_undated_row_counts_by_status(tmp_path):
    b, door = brain(tmp_path, [JOBS])
    held, _ = check(b, door, "Undated", "Agent Engineer")
    assert held and "no date" in held


def test_note_only_rule(tmp_path):
    b, door = brain(tmp_path, [CONSULT])
    held, notes = check(b, door, "Acme")
    assert held is None and "consulting" in notes[0]


def test_names_match_loosely_but_not_wrongly():
    assert repeat.norm("Corvid AI, Inc.") == repeat.norm("corvid ai") == "corvid"
    assert repeat.norm("Brightline (YC F24)") == "brightline"
    assert repeat.norm("Acme") != repeat.norm("Acme Robotics")


def test_problems_reports_a_missing_section(tmp_path):
    b, door = brain(tmp_path, [Repeat(section="nope", db="x.sqlite", table="t", date="d", days=5)])
    assert any("no section" in e for e in repeat.problems(b))


def test_mail_prepare_holds_outreach_only(tmp_path):
    from maind import mail
    from maind.models import EmailDraft
    from maind.state import State
    st = State(tmp_path / "state")
    tool = tmp_path / "tool.sh"
    tool.write_text("#!/bin/sh\necho 'sha: abcdef123456'\n")
    tool.chmod(0o755)
    def e(kind):
        return EmailDraft.model_validate({"type": kind, "box": "b", "from": "me@x.dev", "to": "ceo@acme.dev",
                                          "company": "Acme", "subject": "s", "body": "hi\nDave", "why": "w"})
    rule = lambda company, role="": ("reached recently (consulting)", []) if company == "Acme" else (None, [])
    ok, refused = mail.prepare(st, SimpleNamespace(name="mkt", mail_tool=None), "r-1", [e("outreach"), e("followup")],
                               {"type": "human"}, tool=str(tool), repeat=rule)
    assert len(ok) == 1 and refused[0]["type"] == "outreach" and refused[0]["checks"].startswith("held:")


def test_unknown_role_counts_as_the_same(tmp_path):
    b, door = brain(tmp_path, [JOBS])
    sqlite3.connect(tmp_path / "crm.sqlite").execute("UPDATE jobs SET role='Unknown' WHERE company='Old Co'").connection.commit()
    held, _ = repeat.verdict(repeat.hits(b, door, "Old Co", date(2026, 1, 10)), "AI Engineer")
    assert held
