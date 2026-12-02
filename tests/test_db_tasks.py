from datetime import datetime, timedelta

import pytest

import toledo_db as db


def days_from_now(n: int) -> str:
    return (datetime.now() + timedelta(days=n)).strftime("%Y-%m-%d")


def actions(ref):
    return [e["action"] for e in db.get_task(ref)["activity"]]


# ── Creation and defaults ─────────────────────────────────────────────────────

def test_fresh_database_has_default_project():
    assert db.list_projects() == {"GEN": {"name": "General", "color": ""}}


def test_create_task_defaults(task):
    t = task("  Write report  ")
    assert t["name"] == "Write report"
    assert t["state"] == "active"
    assert t["priority"] == db.DEFAULT_PRIORITY
    assert t["project"] == "GEN"
    assert t["tags"] == [] and t["subtasks"] == []
    assert t["parent_id"] is None
    assert actions(f"#{t['id']}") == ["created"]


def test_create_task_with_everything(task):
    code = db.save_project(None, "Website")
    t = task("Fix login", project="website", priority="High", due="2030-01-01",
             recurrence=7, description="desc", tags="Bugs, #urgent")
    assert t["project"] == code
    assert t["priority"] == 75
    assert t["due"] == "2030-01-01"
    assert t["recurrence"] == 7
    assert t["tags"] == ["bugs", "urgent"]
    assert db.get_task(f"#{t['id']}")["description"] == "desc"


@pytest.mark.parametrize("kw", [
    {"name": ""}, {"name": "   "}, {"name": "x", "priority": 0},
    {"name": "x", "due": "tomorrow"}, {"name": "x", "project": "Nope"},
])
def test_create_task_validation(kw):
    with pytest.raises(db.ToledoError):
        db.create_task(**kw)


def test_unknown_project_is_not_found():
    with pytest.raises(db.NotFound) as e:
        db.create_task("x", project="Nope")
    assert "General" in str(e.value)


def test_overdue_flag(task):
    assert task("old", due=days_from_now(-1))["overdue"] is True
    assert task("today", due=days_from_now(0))["overdue"] is False
    assert task("none")["overdue"] is False


# ── Lookup ────────────────────────────────────────────────────────────────────

def test_lookup_by_id_exact_and_partial(task):
    a = task("Buy milk")
    b = task("Buy milk and eggs", priority=80)
    assert db.resolve_task(f"#{a['id']}")["id"] == a["id"]
    # An exact name beats a higher-priority partial match.
    assert db.resolve_task("buy MILK")["id"] == a["id"]
    # Partial matches prefer higher priority, and ignore punctuation.
    assert db.resolve_task("milk")["id"] == b["id"]
    assert db.resolve_task("and-eggs")["id"] == b["id"]
    assert [t["id"] for t in db.other_matches("milk")] == [a["id"]]
    assert db.other_matches(f"#{a['id']}") == []


def test_lookup_prefers_active_over_completed(task):
    done = task("Report", priority=90)
    db.complete_task(f"#{done['id']}")
    live = task("Report draft", priority=10)
    assert db.resolve_task("report d")["id"] == live["id"]
    # Exact name still wins over state.
    assert db.resolve_task("Report")["id"] == done["id"]


def test_lookup_missing(task):
    task("Something")
    assert db.find_task("nothing like it") is None
    assert db.find_task("") is None
    assert db.find_task("#9999") is None
    with pytest.raises(db.NotFound):
        db.resolve_task("nothing like it")
    with pytest.raises(db.NotFound):
        db.get_task("!!!")


def test_plain_ref_does_not_match_subtasks(task):
    parent = task("Parent")
    db.add_subtask(f"#{parent['id']}", "Unique child name")
    assert db.find_task("Unique child") is None


def test_parent_slash_child_ref(task):
    parent = task("Trip")
    sub = db.add_subtask("Trip", "Book flights")
    found = db.resolve_task("trip/flights")
    assert found["id"] == sub["id"]
    assert found["parent"] == {"id": parent["id"], "name": "Trip"}


def test_slash_ref_falls_back_to_whole_name(task):
    t = task("Read A/B testing paper")
    assert db.resolve_task("A/B testing")["id"] == t["id"]


def test_slash_ref_ambiguous_subtask(task):
    task("Trip")
    db.add_subtask("Trip", "Book hotel Rome")
    db.add_subtask("Trip", "Book hotel Paris")
    with pytest.raises(db.ToledoError, match="ambiguous"):
        db.resolve_task("trip/hotel")


# ── State changes ─────────────────────────────────────────────────────────────

def test_complete_task(task):
    t = task("Do it")
    r = db.complete_task("Do it", note="  all done ")
    assert r["recurring"] is False and r["next_due"] is None
    assert r["task"]["state"] == "completed"
    detail = db.get_task(f"#{t['id']}")
    assert [n["text"] for n in detail["notes"]] == ["all done"]
    assert actions(f"#{t['id']}") == ["created", "state_changed", "note_added"]


def test_complete_recurring_advances_from_due(task):
    t = task("Water plants", due="2030-01-10", recurrence=3)
    r = db.complete_task(f"#{t['id']}")
    assert r["recurring"] is True
    assert r["next_due"] == "2030-01-13"
    assert r["task"]["state"] == "active"
    assert r["task"]["due"] == "2030-01-13"


def test_complete_recurring_without_due_starts_today(task):
    t = task("Stretch", recurrence=2)
    assert db.complete_task(f"#{t['id']}")["next_due"] == days_from_now(2)


def test_cancel_recurrence(task):
    t = task("Weekly", recurrence=7)
    d = db.cancel_recurrence(f"#{t['id']}")
    assert d["state"] == "completed" and d["recurrence"] is None
    with pytest.raises(db.ToledoError, match="not a recurring"):
        db.cancel_recurrence(f"#{t['id']}")


def test_move_task(task):
    t = task("Move me")
    ref = f"#{t['id']}"
    assert db.move_task(ref, "archive")["state"] == "archive"
    assert db.move_task(ref, "active")["state"] == "active"
    # Moving to the current state is a no-op, not an event.
    db.move_task(ref, "active")
    assert actions(ref).count("state_changed") == 2
    with pytest.raises(db.ToledoError):
        db.move_task(ref, "bogus")


def test_cannot_archive_subtask(task):
    task("Parent")
    sub = db.add_subtask("Parent", "Child")
    with pytest.raises(db.ToledoError, match="subtask"):
        db.move_task(f"#{sub['id']}", "archive")


# ── Field edits ───────────────────────────────────────────────────────────────

def test_rename(task):
    t = task("Old")
    assert db.rename_task("Old", " New ")["name"] == "New"
    log = db.get_task(f"#{t['id']}")["activity"][-1]
    assert log["action"] == "renamed" and log["old"] == "Old" and log["new"] == "New"
    with pytest.raises(db.ToledoError):
        db.rename_task("New", "  ")


def test_set_priority(task):
    t = task("P")
    assert db.set_priority(f"#{t['id']}", "low")["priority"] == 25
    with pytest.raises(db.ToledoError, match="already"):
        db.set_priority(f"#{t['id']}", 25)


def test_set_due_and_clear(task):
    t = task("D")
    ref = f"#{t['id']}"
    assert db.set_due(ref, "2031-05-05")["due"] == "2031-05-05"
    assert db.set_due(ref, "  ")["due"] is None
    assert actions(ref)[-2:] == ["due_date_set", "due_cleared"]
    with pytest.raises(db.ToledoError):
        db.set_due(ref, "5/5/2031")


def test_set_recurrence(task):
    t = task("R")
    ref = f"#{t['id']}"
    assert db.set_recurrence(ref, 5)["recurrence"] == 5
    assert db.set_recurrence(ref, 0)["recurrence"] is None
    with pytest.raises(db.ToledoError):
        db.set_recurrence(ref, -1)


def test_description_history(task, fresh_db):
    t = task("Desc")
    ref = f"#{t['id']}"
    db.set_description(ref, "v1")
    db.set_description(ref, "v2")
    assert db.get_task(ref)["description"] == "v2"
    import sqlite3
    with sqlite3.connect(fresh_db) as c:
        history = [r[0] for r in c.execute("SELECT text FROM description_history ORDER BY id")]
    assert history == ["v1"]  # the empty starting description is not archived


def test_notes_crud(task):
    t = task("N")
    ref = f"#{t['id']}"
    db.add_note(ref, "first")
    db.add_note(ref, "second")
    notes = db.get_task(ref)["notes"]
    assert [n["text"] for n in notes] == ["first", "second"]
    db.update_note(ref, notes[0]["id"], "edited")
    db.delete_note(ref, notes[1]["id"])
    assert [n["text"] for n in db.get_task(ref)["notes"]] == ["edited"]
    with pytest.raises(db.NotFound):
        db.delete_note(ref, notes[1]["id"])
    with pytest.raises(db.ToledoError):
        db.add_note(ref, "   ")
    other = task("Other")
    with pytest.raises(db.NotFound):
        db.update_note(f"#{other['id']}", notes[0]["id"], "nope")


def test_set_project_moves_whole_tree(task):
    code = db.save_project("WRK", "Work")
    t = task("Top")
    s = db.add_subtask("Top", "Mid")
    g = db.add_subtask(f"#{s['id']}", "Leaf")
    db.set_project("Top", "work")
    assert db.resolve_task(f"#{g['id']}")["project"] == code
    assert db.resolve_task(f"#{s['id']}")["project"] == code
    with pytest.raises(db.ToledoError, match="already"):
        db.set_project("Top", "WRK")
    with pytest.raises(db.ToledoError, match="subtask"):
        db.set_project(f"#{s['id']}", "GEN")


def test_set_project_without_subtasks(task):
    db.save_project("WRK", "Work")
    task("Lonely")
    assert db.set_project("Lonely", "WRK")["project"] == "WRK"


def test_delete_task_keeps_history(task):
    t = task("Doomed", tags="x")
    db.add_subtask("Doomed", "Child")
    d = db.delete_task("Doomed")
    assert d["id"] == t["id"]
    assert db.find_task(f"#{t['id']}") is None
    events = db.list_activity(task=None, action="deleted")
    assert len(events) == 1
    e = events[0]
    assert e["task_id"] is None and e["deleted"] is True
    assert e["name"] == "Doomed"
    assert e["data"]["subtasks"] == 1
    # The subtask's history is kept and snapshotted too.
    created = [e for e in db.list_activity(action="created") if e["name"] == "Child"]
    assert created and created[0]["parent"] == "Doomed"


# ── Subtasks ──────────────────────────────────────────────────────────────────

def test_subtask_lifecycle(task):
    parent = task("Parent", project=None)
    s = db.add_subtask("Parent", "Child", priority="High", due="2030-02-02")
    assert s["parent"]["id"] == parent["id"]
    assert s["parent_id"] == parent["id"] and s["priority"] == 75

    tree = db.resolve_task("Parent")["subtasks"]
    assert [x["name"] for x in tree] == ["Child"]

    done = db.set_subtask_state("Parent", "child", "completed")
    assert done["state"] == "completed"
    with pytest.raises(db.NotFound, match="active subtask"):
        db.set_subtask_state("Parent", "child", "completed")
    db.set_subtask_state("Parent", "child", "active")

    renamed = db.rename_subtask("Parent", "child", "Kid")
    assert renamed["name"] == "Kid"
    db.delete_subtask("Parent", "kid")
    assert db.resolve_task("Parent")["subtasks"] == []
    assert actions("Parent")[-4:] == [
        "subtask_completed", "subtask_reopened", "subtask_renamed", "subtask_deleted"]


def test_subtasks_nest_and_inherit_project(task):
    db.save_project("WRK", "Work")
    task("Root", project="WRK")
    a = db.add_subtask("Root", "A")
    b = db.add_subtask(f"#{a['id']}", "B")
    c = db.add_subtask(f"#{b['id']}", "C")
    assert c["project"] == "WRK"
    deep = db.resolve_task(f"#{c['id']}")
    assert [x["name"] for x in deep["ancestors"]] == ["Root", "A", "B"]
    assert deep["parent"]["name"] == "B"
    root = db.resolve_task("Root")
    assert root["subtasks"][0]["subtasks"][0]["subtasks"][0]["name"] == "C"


def test_subtask_ambiguity_and_first_match(task):
    task("P")
    db.add_subtask("P", "Call Bob", priority=60)
    db.add_subtask("P", "Call Bill", priority=40)
    with pytest.raises(db.ToledoError, match="ambiguous"):
        db.set_subtask_state("P", "call", "completed")
    r = db.set_subtask_state("P", "call", "completed", first_match=True)
    assert r["name"] == "Call Bob"


def test_subtask_requires_name(task):
    task("P")
    with pytest.raises(db.ToledoError):
        db.add_subtask("P", " ")
    with pytest.raises(db.ToledoError):
        db.set_subtask_state("P", "", "completed")
    with pytest.raises(db.ToledoError):
        db.set_subtask_state("P", "x", "archive")


def test_deleting_parent_cascades(task, fresh_db):
    task("P")
    s = db.add_subtask("P", "S")
    db.add_subtask(f"#{s['id']}", "SS")
    db.add_note(f"#{s['id']}", "a note")
    db.delete_task("P")
    import sqlite3
    with sqlite3.connect(fresh_db) as c:
        assert c.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM notes").fetchone()[0] == 0


# ── Queries ───────────────────────────────────────────────────────────────────

def test_list_tasks_orders_and_filters(task):
    db.save_project("WRK", "Work")
    low = task("low", priority=10)
    high = task("high", priority=90, project="WRK")
    done = task("done", priority=99)
    db.complete_task("done")
    assert [t["id"] for t in db.list_tasks()] == [high["id"], low["id"], done["id"]]
    assert [t["id"] for t in db.list_tasks(["active"])] == [high["id"], low["id"]]
    assert [t["id"] for t in db.list_tasks(project="work")] == [high["id"]]


def test_upcoming(task):
    soon = task("soon", due=days_from_now(3))
    task("later", due=days_from_now(30))
    late = task("late", due=days_from_now(-2))
    task("none")
    finished = task("finished", due=days_from_now(1))
    db.complete_task("finished")
    assert [t["id"] for t in db.upcoming(7)] == [late["id"], soon["id"]]
    assert finished["id"] not in [t["id"] for t in db.upcoming(7)]


def test_upcoming_includes_subtasks_of_open_parents_only(task):
    p = task("Open parent")
    s = db.add_subtask("Open parent", "due sub", due=days_from_now(1))
    q = task("Closed parent")
    db.add_subtask("Closed parent", "hidden sub", due=days_from_now(1))
    db.complete_task(f"#{q['id']}")
    ids = [t["id"] for t in db.upcoming(7)]
    assert ids == [s["id"]]
    assert p["id"] not in ids


def test_search(task):
    a = task("Quarterly Report")
    b = task("Other", description="mentions the report here")
    c = task("Third", tags="reporting")
    d = task("Fourth")
    db.add_note("Fourth", "Report sent")
    task("Unrelated")
    results = {r["id"]: r["hits"] for r in db.search("report")}
    assert results == {
        a["id"]: ["name"], b["id"]: ["description"], c["id"]: ["tags"], d["id"]: ["notes"],
    }
    assert db.search("   ") == []


def test_search_matches_subtasks(task):
    task("Parent")
    s = db.add_subtask("Parent", "Needle in hay")
    assert [r["id"] for r in db.search("needle")] == [s["id"]]


# ── Context ───────────────────────────────────────────────────────────────────

def test_context_pointer(task):
    t = task("Focus")
    assert db.get_context() is None
    assert db.set_context("Focus") == f"#{t['id']}"
    assert db.get_context() == f"#{t['id']}"
    assert db.set_context(None) is None
    assert db.get_context() is None


def test_context_cleared_when_task_closes(task):
    t = task("Focus")
    db.set_context("Focus")
    db.complete_task("Focus")
    assert db.get_context() is None
    events = db.list_activity(scope="context")
    assert [e["action"] for e in events] == ["context_cleared", "context_set"]
    assert events[0]["data"]["reason"] == "task closed"
    assert events[0]["task_id"] == t["id"]


def test_context_cleared_when_task_deleted(task):
    task("Focus")
    db.set_context("Focus")
    db.delete_task("Focus")
    assert db.get_context() is None


def test_context_rejects_subtask(task):
    task("P")
    s = db.add_subtask("P", "S")
    with pytest.raises(db.ToledoError, match="subtask"):
        db.set_context(f"#{s['id']}")
