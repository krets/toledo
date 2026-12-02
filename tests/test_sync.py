"""Task revs and the PWA's offline sync (toledo_db.sync, /api/sync)."""

import json
import sqlite3
import uuid

import pytest

import toledo_db as db
import toledo_server as server


def op(op_name, task=None, base_rev=None, **args):
    if task is not None:
        args["task"] = task
    o = {"id": str(uuid.uuid4()), "op": op_name, "args": args}
    if base_rev is not None:
        o["base_rev"] = base_rev
    return o


def rev(ref):
    return db.resolve_task(ref)["rev"]


def actions(ref):
    return [a["action"] for a in db.get_task(ref)["activity"]]


# ── Revs ──────────────────────────────────────────────────────────────────────

def test_every_write_bumps_rev(task):
    t = task("Rev")
    ref = f"#{t['id']}"
    seen = [rev(ref)]
    for write in (
        lambda: db.rename_task(ref, "Rev 2"),
        lambda: db.set_due(ref, "2030-01-01"),
        lambda: db.set_priority(ref, 75),
        lambda: db.add_note(ref, "a note"),
        lambda: db.tag_task(ref, "x"),
        lambda: db.untag_task(ref, "x"),
        lambda: db.add_subtask(ref, "child"),
        lambda: db.set_description(ref, "text"),
        lambda: db.move_task(ref, "completed"),
    ):
        write()
        seen.append(rev(ref))
    assert seen == sorted(set(seen)), seen


def test_field_revs_track_only_the_changed_field(task, fresh_db):
    t = task("Fields")
    ref = f"#{t['id']}"
    db.set_due(ref, "2030-01-01")
    due_rev = rev(ref)
    db.add_note(ref, "note")
    conn = sqlite3.connect(fresh_db)
    revs = json.loads(conn.execute("SELECT field_revs FROM tasks WHERE id = ?", (t["id"],)).fetchone()[0])
    assert set(revs) == {"due"}
    assert revs["due"] <= due_rev < rev(ref)


def test_project_merge_and_tag_rename_bump_rev(task):
    db.save_project(None, "Elsewhere")
    t = task("Moves", project="Elsewhere", tags="old")
    ref = f"#{t['id']}"
    r0 = rev(ref)
    db.merge_projects("Elsewhere", "General")
    r1 = rev(ref)
    db.rename_tag("old", "new")
    assert r0 < r1 < rev(ref)


def test_upgrade_adds_revs(fresh_db):
    conn = sqlite3.connect(fresh_db)
    conn.executescript(db.SCHEMA)
    conn.executescript("""
        ALTER TABLE tasks DROP COLUMN rev;
        ALTER TABLE tasks DROP COLUMN field_revs;
        INSERT INTO meta VALUES ('schema_version', '7');
        INSERT INTO projects VALUES ('GEN', 'General', '');
        INSERT INTO tasks (id, name, created_at, updated_at)
            VALUES (1, 'Old', '2025-01-01T00:00:00', '2025-01-01T00:00:00');
    """)
    conn.commit()
    conn.close()
    assert db.resolve_task("#1")["rev"] == 0
    db.set_due("#1", "2030-01-01")
    assert db.resolve_task("#1")["rev"] > 0


def test_nested_connect_shares_one_transaction(task):
    t = task("Nested")
    with pytest.raises(RuntimeError):
        with db.connect():
            db.rename_task(f"#{t['id']}", "Renamed")
            raise RuntimeError
    assert db.resolve_task(f"#{t['id']}")["name"] == "Nested"


# ── sync: applying ops ────────────────────────────────────────────────────────

def test_overwrite_applies_on_current_rev(task):
    t = task("Due")
    [r] = db.sync([op("set_due", f"#{t['id']}", t["rev"], due="2030-02-03")])
    assert r["status"] == "applied" and r["changed"]
    assert r["rev"] == rev(f"#{t['id']}")
    assert db.resolve_task(f"#{t['id']}")["due"] == "2030-02-03"


def test_retried_op_is_not_applied_twice(task):
    t = task("Notes")
    o = op("add_note", f"#{t['id']}", note="once")
    first = db.sync([o])
    second = db.sync([o])
    assert first == second
    assert len(db.get_task(f"#{t['id']}")["notes"]) == 1


def test_rejected_op_is_answered_the_same_on_retry(task):
    t = task("Gone")
    db.delete_task(f"#{t['id']}")
    o = op("add_note", f"#{t['id']}", note="late")
    [first] = db.sync([o])
    assert first["status"] == "rejected"
    assert db.sync([o]) == [first]


def test_noop_ops_apply_without_writing(task):
    t = task("Same", priority=75, tags="a")
    ref, r0 = f"#{t['id']}", t["rev"]
    results = db.sync([
        op("reprioritize_task", ref, r0, priority="High"),
        op("tag_task", ref, tags="a"),
        op("untag_task", ref, tags="zzz"),
        op("set_due", ref, r0, due=""),
    ])
    assert [r["status"] for r in results] == ["applied"] * 4
    assert not any(r["changed"] for r in results)
    assert rev(ref) == r0


# ── sync: conflicts ───────────────────────────────────────────────────────────

def test_field_changed_since_base_rev_is_rejected(task):
    t = task("Clash")
    ref, base = f"#{t['id']}", t["rev"]
    db.set_due(ref, "2030-01-01")                # someone else, online
    [r] = db.sync([op("set_due", ref, base, due="2031-01-01")])
    assert r["status"] == "rejected"
    assert r["conflict"]["field"] == "due"
    assert r["conflict"]["current"] == "2030-01-01"
    assert r["conflict"]["attempted"]["due"] == "2031-01-01"
    assert db.resolve_task(ref)["due"] == "2030-01-01"


def test_other_fields_changing_is_not_a_conflict(task):
    t = task("Apart")
    ref, base = f"#{t['id']}", t["rev"]
    db.set_priority(ref, 80)
    db.add_note(ref, "elsewhere")
    [r] = db.sync([op("set_due", ref, base, due="2031-01-01")])
    assert r["status"] == "applied"


def test_merges_ignore_base_rev(task):
    t = task("Merge")
    ref, base = f"#{t['id']}", t["rev"]
    db.rename_task(ref, "Merge 2")
    results = db.sync([op("add_note", ref, base, note="n"), op("tag_task", ref, base, tags="t"),
                       op("add_subtask", ref, base, name="s")])
    assert [r["status"] for r in results] == ["applied"] * 3


def test_ops_in_one_batch_chain_on_the_same_task(task):
    t = task("Chain")
    ref, base = f"#{t['id']}", t["rev"]
    results = db.sync([
        op("set_due", ref, base, due="2030-01-01"),
        op("set_due", ref, base, due="2030-01-02"),
        op("rename_task", ref, base, name="Chain 2"),
        op("rename_task", ref, base, name="Chain 3"),
    ])
    assert [r["status"] for r in results] == ["applied"] * 4
    d = db.resolve_task(ref)
    assert d["due"] == "2030-01-02" and d["name"] == "Chain 3"


def test_chain_survives_a_lost_response(task):
    t = task("Retry")
    ref, base = f"#{t['id']}", t["rev"]
    first = op("set_due", ref, base, due="2030-01-01")
    db.sync([first])                             # applied, but the client never heard
    second = op("set_due", ref, base, due="2030-01-02")
    results = db.sync([first, second])
    assert [r["status"] for r in results] == ["applied", "applied"]
    assert db.resolve_task(ref)["due"] == "2030-01-02"


def test_others_change_between_chained_ops_still_conflicts(task):
    t = task("Interleave")
    ref, base = f"#{t['id']}", t["rev"]
    first = op("set_due", ref, base, due="2030-01-01")
    db.sync([first])
    db.set_due(ref, "2035-05-05")                # someone else, after our op
    results = db.sync([first, op("set_due", ref, base, due="2030-01-02")])
    assert [r["status"] for r in results] == ["applied", "rejected"]


def test_ops_after_a_rejection_on_that_task_are_held(task):
    t, other = task("Held"), task("Other")
    ref, base = f"#{t['id']}", t["rev"]
    db.set_due(ref, "2030-01-01")
    results = db.sync([
        op("set_due", ref, base, due="2031-01-01"),
        op("add_note", ref, note="after"),
        op("add_note", f"#{other['id']}", note="unrelated"),
    ])
    assert [r["status"] for r in results] == ["rejected", "held", "applied"]
    assert db.get_task(ref)["notes"] == []


def test_overwrite_without_base_rev_is_rejected(task):
    t = task("No base")
    [r] = db.sync([op("set_due", f"#{t['id']}", due="2030-01-01")])
    assert r["status"] == "rejected" and "base_rev" in r["error"]


def test_invalid_ops_are_rejected(task):
    t = task("Bad")
    results = db.sync([
        {"op": "add_note", "args": {"task": f"#{t['id']}", "note": "x"}},
        op("explode", f"#{t['id']}"),
        op("set_due", f"#{t['id']}", t["rev"], due="tomorrow"),
        op("add_note", "Bad", note="by name"),
    ])
    assert [r["status"] for r in results] == ["rejected"] * 4


def test_a_failed_op_leaves_no_partial_write(task, monkeypatch):
    t = task("Atomic")
    ref = f"#{t['id']}"

    def boom(*a, **kw):
        raise db.ToledoError("note store broke")
    monkeypatch.setattr(db, "_add_note", boom)
    [r] = db.sync([op("done_task", ref, t["rev"], note="with note")])
    assert r["status"] == "rejected"
    assert db.resolve_task(ref)["state"] == "active"


# ── sync: offline creates ─────────────────────────────────────────────────────

def test_create_then_edit_by_temp_id():
    create = op("create_task", name="Made offline", priority="High", tags="new")
    tmp = "$" + create["id"]
    results = db.sync([
        create,
        op("add_note", tmp, note="first note"),
        op("set_due", tmp, 0, due="2030-01-01"),
    ])
    assert [r["status"] for r in results] == ["applied"] * 3
    new_id = results[0]["task_id"]
    d = db.get_task(f"#{new_id}")
    assert d["name"] == "Made offline" and d["due"] == "2030-01-01" and len(d["notes"]) == 1

    # A later batch can still name it by its temp id.
    [r] = db.sync([op("rename_task", tmp, results[2]["rev"], name="Renamed")])
    assert r["status"] == "applied" and r["task_id"] == new_id


def test_ops_on_an_unapplied_create_are_held():
    [r] = db.sync([op("add_note", "$" + str(uuid.uuid4()), note="orphan")])
    assert r["status"] == "held"


def test_offline_subtask_of_offline_task():
    create = op("create_task", name="Parent")
    sub = op("add_subtask", "$" + create["id"], name="Child")
    grandchild = op("add_subtask", "$" + sub["id"], name="Grandchild")
    results = db.sync([create, sub, grandchild])
    assert [r["status"] for r in results] == ["applied"] * 3
    parent = db.resolve_task(f"#{results[0]['task_id']}")
    assert parent["subtasks"][0]["subtasks"][0]["name"] == "Grandchild"


# ── sync: completion and deletion ─────────────────────────────────────────────

def test_recurring_completion_counts_from_done_at(task):
    t = task("Water plants", recurrence=7)
    [r] = db.sync([op("done_task", f"#{t['id']}", t["rev"], done_at="2030-03-01T09:00:00")])
    assert r["status"] == "applied"
    assert db.resolve_task(f"#{t['id']}")["due"] == "2030-03-08"


def test_recurring_completion_conflicts_if_already_advanced(task):
    t = task("Recur", recurrence=7, due="2030-03-01")
    ref, base = f"#{t['id']}", t["rev"]
    db.complete_task(ref)                        # done online meanwhile
    [r] = db.sync([op("done_task", ref, base)])
    assert r["status"] == "rejected" and r["conflict"]["field"] == "due"
    assert db.resolve_task(ref)["due"] == "2030-03-08"


def test_completing_a_completed_task_is_a_noop(task):
    t = task("Done twice")
    ref, base = f"#{t['id']}", t["rev"]
    db.complete_task(ref)
    [r] = db.sync([op("done_task", ref, base)])
    assert r["status"] == "applied" and not r["changed"]


def test_subtask_ops_log_on_the_parent(task):
    t = task("Parent")
    s = db.add_subtask(f"#{t['id']}", "Child")
    results = db.sync([op("done_task", f"#{s['id']}", s["rev"]),
                       op("move_task", f"#{s['id']}", s["rev"], state="active"),
                       op("delete_task", f"#{s['id']}", s["rev"])])
    assert [r["status"] for r in results] == ["applied"] * 3
    assert {"subtask_completed", "subtask_reopened", "subtask_deleted"} <= set(actions(f"#{t['id']}"))


def test_delete_conflicts_with_an_edit_made_since(task):
    t = task("Edited")
    ref, base = f"#{t['id']}", t["rev"]
    db.rename_task(ref, "Edited online")
    [r] = db.sync([op("delete_task", ref, base)])
    assert r["status"] == "rejected"
    assert db.find_task(ref)


def test_deleting_a_deleted_task_is_a_noop(task):
    t = task("Twice")
    ref, base = f"#{t['id']}", t["rev"]
    db.delete_task(ref)
    [r] = db.sync([op("delete_task", ref, base)])
    assert r["status"] == "applied" and not r["changed"]


# ── /api/sync ─────────────────────────────────────────────────────────────────

@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(db, "_default_source", "web")
    server.app.config["TESTING"] = True
    with server.app.test_client() as c:
        yield c


def test_sync_endpoint_returns_results_and_snapshot(client, task):
    active = task("Active", description="body")
    db.add_note(f"#{active['id']}", "a note")
    sub = db.add_subtask(f"#{active['id']}", "Child")
    done = task("Done")
    db.complete_task(f"#{done['id']}")

    r = client.post("/api/sync", json={"ops": [op("add_note", f"#{active['id']}", note="synced")]})
    assert r.status_code == 200
    body = r.json
    assert body["results"][0]["status"] == "applied"
    snap = body["snapshot"]
    assert {t["id"] for t in snap["tasks"]} == {active["id"], done["id"]}
    assert set(snap["details"]) == {str(active["id"]), str(sub["id"])}
    detail = snap["details"][str(active["id"])]
    assert detail["description"] == "body" and len(detail["notes"]) == 2
    assert detail["rev"] == rev(f"#{active['id']}")
    assert snap["tasks"][0]["subtasks"]["active"][0]["rev"] == sub["rev"]
    assert "GEN" in snap["projects"] and snap["at"]


def test_sync_endpoint_with_no_ops(client, task):
    task("Only")
    r = client.post("/api/sync", json={})
    assert r.status_code == 200 and r.json["results"] == []


def test_sync_endpoint_rejects_a_non_list(client):
    r = client.post("/api/sync", json={"ops": "nope"})
    assert r.status_code == 400
