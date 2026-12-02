"""Activity log, glossary and journal."""

from datetime import datetime, timedelta

import pytest

import toledo_db as db


# ── Activity ──────────────────────────────────────────────────────────────────

def test_activity_records_source(task, monkeypatch):
    task("a")
    db.set_default_source("web")
    task("b")
    task("c", source="chat")
    by_name = {e["name"]: e["data"].get("source") for e in db.list_activity(action="created")}
    assert by_name == {"a": None, "b": "web", "c": "chat"}
    assert [e["name"] for e in db.list_activity(source="none", action="created")] == ["a"]
    assert {e["name"] for e in db.list_activity(source="web,chat", action="created")} == {"b", "c"}
    with pytest.raises(db.ToledoError, match="Unknown source"):
        db.list_activity(source="email")


def test_activity_filters(task):
    db.save_project("W", "Work")
    t = task("Top", project="W")
    s = db.add_subtask("Top", "Sub")
    db.add_note(f"#{s['id']}", "hi")
    task("Elsewhere")

    # A task filter includes its subtasks' events.
    ids = {e["task_id"] for e in db.list_activity(task="Top")}
    assert ids == {t["id"], s["id"]}
    assert {e["name"] for e in db.list_activity(project="Work", scope="task")} == {"Top", "Sub"}
    assert db.count_activity(scope="task") == len(db.list_activity(scope="task", limit=None))
    with pytest.raises(db.ToledoError, match="Unknown scope"):
        db.list_activity(scope="bogus")


def test_activity_order_and_paging(task):
    for n in range(5):
        task(f"t{n}")
    newest = [e["name"] for e in db.list_activity(action="created")]
    assert newest == ["t4", "t3", "t2", "t1", "t0"]
    oldest = [e["name"] for e in db.list_activity(action="created", oldest_first=True)]
    assert oldest == newest[::-1]
    page = [e["name"] for e in db.list_activity(action="created", limit=2, offset=1)]
    assert page == ["t3", "t2"]


def test_activity_date_bounds(task):
    task("today")
    today = db.today()
    tomorrow = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")
    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    assert db.count_activity(scope="task", since=today, until=today) == 1
    assert db.count_activity(scope="task", since=tomorrow) == 0
    assert db.count_activity(scope="task", until=yesterday) == 0
    with pytest.raises(db.ToledoError):
        db.count_activity(until="2026-13-01")


def test_activity_project_filter_includes_project_events():
    db.save_project("A", "Alpha")
    db.save_project("B", "Beta")
    db.merge_projects("A", "B")
    actions = [e["action"] for e in db.list_activity(project="B", scope="project")]
    assert actions == ["project_merged", "project_created"]


def test_activity_open_ref_points_at_top_level(task):
    t = task("Top")
    s = db.add_subtask("Top", "Sub")
    e = db.list_activity(task=f"#{s['id']}")[0]
    assert e["open"] == f"#{t['id']}" and e["parent"] == "Top"


# ── Glossary ──────────────────────────────────────────────────────────────────

def test_glossary_create_and_edit():
    e = db.set_glossary_entry("Anna", notes="my manager", variants=["Ana", "Hannah"])
    assert e["created"] and e["changed"]
    assert e["variants"] == ["Ana", "Hannah"]

    same = db.set_glossary_entry("Anna")
    assert not same["created"] and not same["changed"]
    assert same["notes"] == "my manager"  # notes=None keeps them

    # Names match in any case; a different case recases the entry.
    recased = db.set_glossary_entry("ANNA")
    assert recased["id"] == e["id"] and recased["changed"] and recased["name"] == "ANNA"
    db.set_glossary_entry("Anna")

    e = db.set_glossary_entry("Anna", notes="", remove_variants=["hannah"])
    assert e["notes"] == "" and e["variants"] == ["Ana"]

    renamed = db.set_glossary_entry("Anne", entry_id=e["id"])
    assert renamed["id"] == e["id"] and renamed["name"] == "Anne"
    assert [g["name"] for g in db.list_glossary()] == ["Anne"]


def test_glossary_conflicts():
    db.set_glossary_entry("Anna", variants=["Ana"])
    db.set_glossary_entry("Bob")
    with pytest.raises(db.ToledoError, match="already a variant"):
        db.set_glossary_entry("Bob", variants=["ana"])
    with pytest.raises(db.ToledoError, match="already a variant"):
        db.set_glossary_entry("Ana")
    with pytest.raises(db.ToledoError, match="name of another"):
        db.set_glossary_entry("Bob", variants=["Anna"])
    bob = db.list_glossary()[1]
    with pytest.raises(db.ToledoError, match="already exists"):
        db.set_glossary_entry("Anna", entry_id=bob["id"])
    with pytest.raises(db.NotFound):
        db.set_glossary_entry("X", entry_id=999)
    with pytest.raises(db.ToledoError):
        db.set_glossary_entry(" ")


def test_glossary_variant_equal_to_name_is_skipped():
    assert db.set_glossary_entry("Anna", variants=["anna", " "])["variants"] == []


def test_glossary_remove():
    e = db.set_glossary_entry("Anna", variants=["Ana"])
    with pytest.raises(db.NotFound):
        db.remove_glossary_entry("Ana")  # a variant does not name the entry
    assert db.remove_glossary_entry(str(e["id"]))["name"] == "Anna"
    assert db.list_glossary() == []
    actions = [x["action"] for x in db.list_activity(scope="glossary")]
    assert actions == ["glossary_removed", "glossary_set"]


def test_glossary_line():
    assert db.glossary_line({"name": "A", "notes": "", "variants": []}) == "A"
    assert db.glossary_line({"name": "A", "notes": "n", "variants": ["b", "c"]}) == "A — n  [heard as: b, c]"


def test_glossary_hits():
    db.set_glossary_entry("Krets", variants=["Crets", "Kret"])
    db.set_glossary_entry("Anna Smith", variants=["Anna"])
    hits = db.glossary_hits("Met crets and Kretschmer. Anna Smith said hi.")
    # Whole words only, and a variant inside its own name is not a mishearing.
    assert hits == [("Crets", "Krets")]


def test_legacy_glossary_folding(fresh_db):
    with db.connect() as c:
        db._insert_legacy_glossary(c, "ana / hannah", "Anna — my manager")
        db._insert_legacy_glossary(c, "anna", "Anna — runs the team")
        db._insert_legacy_glossary(c, "xyz", "This is a sentence about something. It is long.")
    entries = {e["name"]: e for e in db.list_glossary()}
    assert entries["Anna"]["variants"] == ["ana", "hannah"]
    assert entries["Anna"]["notes"] == "my manager; runs the team"
    assert entries["xyz"]["notes"].startswith("This is a sentence")


# ── Journal ───────────────────────────────────────────────────────────────────

def test_journal_add_and_get():
    j = db.add_journal("  raw dump ", summary="sum", title="Day")
    assert j["date"] == db.today()
    assert j["raw"] == "raw dump" and j["summary"] == "sum" and j["has_summary"]
    assert db.get_journal()[0]["id"] == j["id"]
    assert db.get_journal(f"#{j['id']}")[0]["id"] == j["id"]
    assert db.get_journal("today")[0]["id"] == j["id"]
    with pytest.raises(db.ToledoError):
        db.add_journal(" ", summary=" ")
    with pytest.raises(db.ToledoError):
        db.add_journal("x", date="yesterday")


def test_journal_refs():
    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    a = db.add_journal("a", date="2026-01-01")
    b = db.add_journal("b", date="2026-01-01")
    y = db.add_journal("y", date=yesterday)
    assert db.get_journal("latest")[0]["id"] == y["id"]
    assert db.get_journal("yesterday")[0]["id"] == y["id"]
    assert [j["id"] for j in db.get_journal("2026-01-01")] == [b["id"], a["id"]]
    with pytest.raises(db.NotFound):
        db.get_journal("2020-01-01")
    with pytest.raises(db.ToledoError, match="not a journal ref"):
        db.get_journal("someday")
    with pytest.raises(db.ToledoError, match="several"):
        db.update_journal("2026-01-01", title="x")


def test_list_journal_filters():
    db.add_journal("apple pie", date="2026-01-01")
    db.add_journal("banana", title="Fruit", date="2026-01-05")
    db.add_journal("cherry", summary="APPLE again", date="2026-01-10")
    assert [j["raw"] if "raw" in j else j["excerpt"] for j in db.list_journal()] == [
        "APPLE again", "banana", "apple pie"]
    assert len(db.list_journal(query="apple")) == 2
    assert len(db.list_journal(query="fruit")) == 1
    assert len(db.list_journal(since="2026-01-05")) == 2
    assert len(db.list_journal(until="2026-01-05")) == 2
    assert len(db.list_journal(limit=1, offset=2)) == 1
    assert "raw" not in db.list_journal()[0]


def test_update_journal():
    j = db.add_journal("raw", title="T")
    u = db.update_journal(j["id"], summary="new summary", date="2026-02-02")
    assert u["summary"] == "new summary" and u["date"] == "2026-02-02"
    log = db.list_activity(scope="journal")[0]
    assert log["action"] == "journal_updated"
    assert set(log["data"]["fields"]) == {"summary", "entry_date"}
    with pytest.raises(db.ToledoError, match="nothing to update"):
        db.update_journal(j["id"])
    with pytest.raises(db.ToledoError, match="needs a raw or summary"):
        db.update_journal(j["id"], raw="", summary="")


def test_update_journal_without_change_is_not_logged():
    j = db.add_journal("raw")
    db.update_journal(j["id"], raw="raw")
    assert [e["action"] for e in db.list_activity(scope="journal")] == ["journal_added"]


def test_delete_journal():
    j = db.add_journal("raw")
    db.delete_journal(j["id"])
    assert db.list_journal() == []
    with pytest.raises(db.NotFound):
        db.delete_journal(j["id"])
