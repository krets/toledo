"""The MCP server's tool layer: argument handling, batching, and output text."""

import asyncio
import json

import pytest

import toledo_db as db
import toledo_mcp as mcp


@pytest.fixture(autouse=True)
def mcp_source(monkeypatch):
    monkeypatch.setattr(db, "_default_source", "mcp")


def call(_tool, /, **args) -> str:
    """Call a tool the way a client does; errors come back as 'Error: ...' text."""
    return asyncio.run(mcp.call_tool(_tool, args))[0].text


def tools() -> dict:
    return {t.name: t for t in asyncio.run(mcp.list_tools())}


# ── Tool definitions ──────────────────────────────────────────────────────────

def test_every_batch_op_is_a_tool():
    assert mcp.BATCH_OPS <= set(tools())


def test_tool_schemas_are_well_formed():
    for t in tools().values():
        schema = t.inputSchema
        assert schema.get("type") == "object", t.name
        props = schema.get("properties", {})
        for req in schema.get("required", []):
            assert req in props, f"{t.name}: required '{req}' is not a property"


def test_apply_changes_documents_every_op():
    desc = tools()["apply_changes"].description
    for op in mcp.BATCH_OPS:
        assert f"{op}(" in desc


# ── Argument normalization ────────────────────────────────────────────────────

def test_normalize_args_aliases():
    assert mcp._normalize_args("rename_task", {"id": 3, "new_name": "x"}) == {"task": "#3", "name": "x"}
    # A canonical key that is present wins over its alias.
    assert mcp._normalize_args("set_due", {"task": "a", "due": "2030-01-01", "date": "2031-01-01"}) == {
        "task": "a", "due": "2030-01-01", "date": "2031-01-01"}
    # get_journal's own 'id' alias beats the task-wide one.
    assert mcp._normalize_args("get_journal", {"id": 5}) == {"entry": 5}
    # Event tools take event ids, not task refs.
    assert mcp._normalize_args("get_event", {"id": "e1"}) == {"id": "e1"}
    # bool is an int, but not a task id.
    assert mcp._normalize_args("get_task", {"task": True}) == {"task": True}


def test_missing_required_argument_is_reported():
    out = call("rename_task", task="x")
    assert out.startswith("Error: Missing required argument(s) for 'rename_task': name")


def test_errors_are_text_not_exceptions():
    assert call("get_task", task="nothing") == "Error: No task matching 'nothing'"


# ── Task tools ────────────────────────────────────────────────────────────────

def test_create_task_with_extras():
    out = call("create_task", name="Plan trip", priority="High", tags="travel",
               note="first thoughts", subtasks=["Book flights", {"name": "Hotel", "priority": 80}, {"name": ""}])
    t = db.resolve_task("Plan trip")
    assert out.splitlines()[0] == f"Created: 'Plan trip' [#{t['id']}, General]"
    assert "  + note" in out
    assert "  + subtask Book flights" in out
    assert "  ✗ subtask : subtask name is required" in out
    assert t["priority"] == 75 and t["tags"] == ["travel"]
    detail = db.get_task(f"#{t['id']}")
    assert detail["description"].startswith("# Plan trip")
    assert {s["name"] for s in detail["subtasks"]} == {"Book flights", "Hotel"}
    assert detail["activity"][0]["source"] == "mcp"


def test_list_tasks_output():
    db.create_task("Alpha", priority=90, tags="x", due="2000-01-01")
    db.create_task("Beta", priority=25)
    db.add_subtask("Alpha", "sub")
    out = call("list_tasks")
    lines = out.splitlines()
    assert lines[0].startswith("[Ultra High] [General     ] Alpha #x  (#1)  due:⚠ 2000-01-01  [0/1 subtasks]")
    assert lines[1].startswith("[Low       ] [General     ] Beta  (#2)")
    assert call("list_tasks", state="archive") == "No tasks found."
    assert call("list_tasks", state="nope") == "Error: Invalid state 'nope'"
    assert "── ACTIVE ──" in call("list_tasks", state="all")
    assert "Beta" not in call("list_tasks", tags="x")


def test_get_task_detail():
    db.create_task("Root", tags="work", due="2030-01-01", recurrence=7, description="Body text")
    s = db.add_subtask("Root", "Child")
    db.add_note("Root", "a note")
    out = call("get_task", task="Root")
    assert out.startswith("# Root\nID:       #1")
    assert "Tags:     #work" in out
    assert "Recurs:   every 7 days" in out
    assert f"  ○ Child  (#{s['id']})" in out
    assert "## Description\nBody text" in out
    assert "a note" in out and "(#1)" in out
    sub = call("get_task", task=f"#{s['id']}")
    assert "Parent:   Root (#1)" in sub
    assert "Tags:     (inherited: #work)" in sub


def test_write_tools():
    db.save_project("WRK", "Work")
    db.create_task("T")
    assert call("rename_task", task="T", name="Task") == "Renamed → 'Task' [#1, General]"
    assert call("reprioritize_task", task="#1", priority=75) == "Priority → 75 (High): 'Task' [#1, General]"
    assert call("reproject_task", task="#1", project="work") == "Project → 'Task' [#1, Work]"
    assert call("tag_task", task="#1", tag="a, b") == "Tags → #a #b: 'Task' [#1, Work]"
    assert call("untag_task", task="#1", tags=["a"]) == "Tags → #b: 'Task' [#1, Work]"
    assert call("set_due", task="#1", date="2030-01-01") == "Due 2030-01-01: 'Task' [#1, Work]"
    assert call("set_due", task="#1", due="") == "Due date cleared: 'Task' [#1, Work]"
    assert call("set_recurrence", task="#1", interval=3) == "Recurs every 3 days: 'Task' [#1, Work]"
    assert call("set_recurrence", task="#1", interval=0) == "Recurrence cleared: 'Task' [#1, Work]"
    assert call("update_description", task="#1", description="d") == "Description updated for 'Task' [#1, Work]"
    assert call("move_task", task="#1", state="active") == "'Task' [#1, Work] is already in 'active'"
    assert call("move_task", task="#1", state="archive") == "→ Moved 'Task' [#1, Work] to archive"
    assert call("delete_task", task="#1") == "🗑 Deleted: 'Task' [#1, Work]"


def test_done_task():
    db.create_task("Once")
    db.create_task("Often", due="2030-01-01", recurrence=1)
    assert call("done_task", task="Once", note="finished") == "✓ Completed: 'Once' [#1, General]"
    assert call("done_task", task="Often") == (
        "↻ Recurring task advanced: 'Often' [#2, General]. Next due: 2030-01-02")


def test_add_note_modes():
    db.create_task("N")
    assert call("add_note", task="N", text="hello") == "Note added to 'N' [#1, General]"
    note_id = db.get_task("N")["notes"][0]["id"]
    assert call("add_note", task="N", note_id=f"#{note_id}", note="edited") == (
        f"Note #{note_id} updated on 'N' [#1, General]")
    assert call("add_note", task="N", note_id=note_id).startswith("Error: Pass note")
    assert call("add_note", task="N", delete=True) == "Error: delete needs a note_id"
    assert call("add_note", task="N", note_id="abc").startswith("Error: note_id must be a number")
    assert call("add_note", task="N", note_id=note_id, delete=True) == (
        f"Note #{note_id} deleted from 'N' [#1, General]")
    assert db.get_task("N")["notes"] == []


def test_subtask_tools():
    db.create_task("P")
    out = call("add_subtask", task="P", title="Child")
    assert out == "Subtask created: Child [#2] under 'P' [#1, General]"
    assert call("done_subtask", task="P", subtask="child") == "✓ Subtask done: Child [#2] under 'P' [#1, General]"
    assert call("delete_subtask", task="P", subtask="#2") == (
        "🗑 Deleted subtask: Child [#2, completed] under 'P' [#1, General]")


def test_partial_match_warning():
    db.create_task("Call mom", priority=60)
    db.create_task("Call dad", priority=40)
    out = call("add_note", task="call", note="x")
    assert out.startswith("Note added to 'Call mom'")
    assert "⚠ 'call' also matches 'Call dad' [#2, General] (active)" in out


def test_search_and_upcoming():
    db.create_task("Taxes", due=db.today())
    assert "matched: name" in call("search_tasks", query="tax")
    assert call("search_tasks", query="zzz") == "No tasks match 'zzz'"
    assert call("upcoming_tasks", days=0).startswith("Tasks overdue:")
    db.complete_task("Taxes")
    assert call("upcoming_tasks") == "No tasks due within 7 days."


# ── apply_changes ─────────────────────────────────────────────────────────────

def test_apply_changes_labels_and_failures():
    out = call("apply_changes", changes=[
        {"op": "create_task", "name": "Batch", "as": "b"},
        {"op": "add_note", "task": "$b", "note": "noted"},
        {"tool": "tag_task", "task": "$b", "tags": "x"},
        {"op": "create_task", "name": "", "as": "bad"},
        {"op": "add_note", "task": "$bad", "note": "never"},
        {"op": "add_note", "task": "$nope", "note": "never"},
        {"op": "get_task", "task": "$b"},
    ])
    lines = out.splitlines()
    assert lines[0] == "3 of 7 changes applied, 4 failed or skipped:"
    assert lines[1].startswith("✓ 1. create_task: Created: 'Batch' [#1")
    assert lines[2].startswith("✓ 2. add_note")
    assert lines[3].startswith("✓ 3. tag_task")
    assert lines[4] == "✗ 4. create_task: name is required"
    assert lines[5] == "– 5. add_note: skipped, its create_task ($bad) failed"
    assert lines[6] == "✗ 6. add_note: '$nope' is not the label of an earlier create_task"
    assert lines[7] == "✗ 7. get_task: unknown op 'get_task'"
    t = db.get_task("Batch")
    assert t["tags"] == ["x"] and t["notes"][0]["text"] == "noted"


def test_apply_changes_accepts_json_string():
    out = call("apply_changes", changes=json.dumps([{"op": "create_task", "name": "J"}]))
    assert out.startswith("1 of 1 changes applied:")


@pytest.mark.parametrize("changes", [[], "[]", {"op": "create_task"}])
def test_apply_changes_rejects_non_lists(changes):
    assert call("apply_changes", changes=changes).startswith("Error: changes must be a non-empty list")


# ── Projects, tags, glossary, journal ─────────────────────────────────────────

def test_project_and_tag_tools():
    assert "Work" in call("add_project", name="Work")
    db.create_task("t", project="Work", tags="old")
    listing = call("list_projects")
    assert "Work" in listing and "General" in listing
    assert "old" in call("list_tags")
    assert "Error" not in call("rename_tag", old="old", new="new")
    assert db.list_tags()[0]["tag"] == "new"
    assert "Error" not in call("merge_projects", **{"from": "Work", "into": "General"})
    assert "Work" not in {p["name"] for p in db.list_projects().values()}


def test_journal_tools():
    db.set_glossary_entry("Krets", variants=["Crets"])
    out = call("add_journal", text="talked to crets", summary="Talked to Crets.")
    assert "⚠ Glossary terms still in the entry: 'Crets' → Krets" in out
    entry = db.list_journal()[0]
    out = call("get_journal", id=entry["id"])
    assert "talked to crets" in out
    assert "Error" not in call("update_journal", entry=entry["id"], summary="Talked to Krets.")
    assert db.get_journal(entry["id"])[0]["summary"] == "Talked to Krets."


# ── Formatting helpers ────────────────────────────────────────────────────────

@pytest.mark.parametrize("n, label", [
    (99, "Ultra High"), (76, "Ultra High"), (75, "High"), (60, "Med-High"), (50, "Medium"),
    (40, "Med-Low"), (25, "Low"), (10, "Very Low"), (1, "Very Low"),
])
def test_pri_label(n, label):
    assert mcp.pri_label(n) == label


def test_pri_label_agrees_with_keywords():
    for label, value in db.PRIORITY_KEYWORDS.items():
        assert mcp.pri_label(value) == label


def test_fmt_event_fields_hides_ids_and_names_projects():
    db.save_project("WRK", "Work")
    out = mcp.fmt_event_fields({"project": "WRK", "note_id": 4, "tags": ["a", "b"],
                                "subtask": "x", "subtask_id": 9})
    assert out == "  project=Work  tags=a,b  subtask=#9"
    assert mcp.fmt_event_fields({}) == ""
