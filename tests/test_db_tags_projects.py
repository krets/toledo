import pytest

import toledo_db as db


# ── Tags ──────────────────────────────────────────────────────────────────────

def test_tag_and_untag(task):
    task("T")
    assert db.tag_task("T", "b, A")["tags"] == ["a", "b"]
    # Adding a mix of new and existing tags adds only the new ones.
    assert db.tag_task("T", ["a", "c"])["tags"] == ["a", "b", "c"]
    with pytest.raises(db.ToledoError, match="already has"):
        db.tag_task("T", "a")
    assert db.untag_task("T", "a, zzz")["tags"] == ["b", "c"]
    with pytest.raises(db.ToledoError, match="doesn't have"):
        db.untag_task("T", "zzz")
    with pytest.raises(db.ToledoError):
        db.tag_task("T", "")


def test_subtasks_inherit_tags(task):
    task("Root", tags="work")
    mid = db.add_subtask("Root", "Mid")
    db.tag_task(f"#{mid['id']}", "urgent")
    leaf = db.add_subtask(f"#{mid['id']}", "Leaf")

    d = db.resolve_task(f"#{leaf['id']}")
    assert d["tags"] == ["urgent", "work"]
    assert d["inherited_tags"] == ["urgent", "work"]

    root = db.resolve_task("Root")
    sub = root["subtasks"][0]
    assert sub["tags"] == ["urgent", "work"] and sub["inherited_tags"] == ["work"]
    assert sub["subtasks"][0]["inherited_tags"] == ["urgent", "work"]


def test_cannot_tag_or_untag_inherited(task):
    root = task("Root", tags="work")
    s = db.add_subtask("Root", "S")
    with pytest.raises(db.ToledoError, match="tasks above it"):
        db.tag_task(f"#{s['id']}", "work")
    with pytest.raises(db.ToledoError, match=f"comes from #{root['id']} Root"):
        db.untag_task(f"#{s['id']}", "work")


def test_own_tag_matching_inherited_is_not_double_listed(task):
    task("Root")
    s = db.add_subtask("Root", "S")
    db.tag_task(f"#{s['id']}", "x")
    db.tag_task("Root", "x")
    d = db.resolve_task(f"#{s['id']}")
    assert d["tags"] == ["x"] and d["inherited_tags"] == []
    # The subtask's own copy can still be removed.
    assert db.untag_task(f"#{s['id']}", "x")["tags"] == ["x"]


def test_list_tasks_by_tags(task):
    a = task("A", tags="x")
    b = task("B", tags="x, y")
    task("C", tags="z")
    assert {t["id"] for t in db.list_tasks(tags="x")} == {a["id"], b["id"]}
    assert {t["id"] for t in db.list_tasks(tags="x, y", match_all=True)} == {b["id"]}
    assert {t["id"] for t in db.list_tasks(tags=["y", "z"])} == {b["id"], db.resolve_task("C")["id"]}


def test_list_tasks_by_tag_surfaces_tagged_subtasks(task):
    task("Plain parent")
    s = db.add_subtask("Plain parent", "Tagged child")
    db.tag_task(f"#{s['id']}", "focus")
    deep = db.add_subtask(f"#{s['id']}", "Grandchild")
    db.tag_task(f"#{deep['id']}", "focus-too")

    listed = db.list_tasks(tags="focus")
    assert [t["id"] for t in listed] == [s["id"]]
    assert listed[0]["parent"]["name"] == "Plain parent"

    # A subtask whose ancestor is already listed is folded into that card.
    listed = db.list_tasks(tags="focus, focus-too")
    assert [t["id"] for t in listed] == [s["id"]]


def test_tagged_subtask_of_archived_task_is_hidden(task):
    p = task("Old")
    s = db.add_subtask("Old", "Child")
    db.tag_task(f"#{s['id']}", "x")
    db.move_task(f"#{p['id']}", "archive")
    assert db.list_tasks(tags="x") == []


def test_list_tags_counts(task):
    task("A", tags="x, y")
    task("B", tags="x")
    db.complete_task("B")
    assert db.list_tags() == [
        {"tag": "x", "tasks": 2, "active": 1},
        {"tag": "y", "tasks": 1, "active": 1},
    ]


def test_rename_tag(task):
    task("A", tags="old")
    assert db.rename_tag("#OLD", "new") == ("old", "new", 1)
    assert db.resolve_task("A")["tags"] == ["new"]
    assert db.list_activity(scope="tag")[0]["action"] == "tag_renamed"


def test_rename_tag_merges(task):
    task("A", tags="old, new")
    task("B", tags="old")
    assert db.rename_tag("old", "new") == ("old", "new", 2)
    assert db.resolve_task("A")["tags"] == ["new"]
    assert db.resolve_task("B")["tags"] == ["new"]
    assert [t["tag"] for t in db.list_tags()] == ["new"]
    assert db.list_activity(scope="tag")[0]["action"] == "tag_merged"


def test_rename_tag_errors(task):
    with pytest.raises(db.NotFound):
        db.rename_tag("ghost", "x")
    with pytest.raises(db.ToledoError):
        db.rename_tag("same", "#Same")


# ── Projects ──────────────────────────────────────────────────────────────────

def test_save_project_derives_code():
    assert db.save_project(None, "Website") == "WEB"
    assert db.save_project(None, "Webinar") == "WEB2"
    assert db.save_project(None, "!!") == "PRJ"
    assert db.save_project("trv", "Travel", "#fff") == "TRV"
    assert db.list_projects()["TRV"] == {"name": "Travel", "color": "#fff"}


def test_save_project_updates_existing_and_keeps_color():
    db.save_project("TRV", "Travel", "#fff")
    db.save_project("TRV", "Trips")
    assert db.list_projects()["TRV"] == {"name": "Trips", "color": "#fff"}
    acts = [e["action"] for e in db.list_activity(scope="project")]
    assert acts[:2] == ["project_renamed", "project_created"]


def test_project_name_must_be_unique():
    db.save_project("A", "Alpha")
    with pytest.raises(db.Conflict):
        db.save_project("B", "alpha")
    db.save_project("B", "Beta")
    with pytest.raises(db.Conflict):
        db.update_project("B", name="ALPHA")


def test_find_project_by_code_or_name():
    db.save_project("ABC", "Letters")
    assert db.find_project("abc") == "ABC"
    assert db.find_project("letters") == "ABC"
    assert db.project_name("ABC") == "Letters"
    assert db.project_name("ZZZ") == "ZZZ"
    with pytest.raises(db.ToledoError):
        db.find_project(" ")


def test_code_beats_name_when_both_match():
    db.save_project("FOO", "Bar")
    db.save_project("BAR", "Something")
    assert db.find_project("bar") == "BAR"


def test_update_project():
    db.save_project("A", "Alpha")
    assert db.update_project("alpha", name="Aleph", color="#123") == "A"
    assert db.list_projects()["A"] == {"name": "Aleph", "color": "#123"}
    with pytest.raises(db.ToledoError):
        db.update_project("A", name=" ")
    acts = [e["action"] for e in db.list_activity(scope="project")]
    assert acts[:2] == ["project_recolored", "project_renamed"]


def test_remove_project(task):
    db.save_project("A", "Alpha")
    task("t", project="A")
    with pytest.raises(db.Conflict, match="still has 1"):
        db.remove_project("A")
    db.delete_task("t")
    assert db.remove_project("A") == "Alpha"
    with pytest.raises(db.Conflict, match="only project"):
        db.remove_project("GEN")


def test_merge_projects(task):
    db.save_project("A", "Alpha")
    db.save_project("B", "Beta")
    t = task("t", project="A")
    db.add_subtask("t", "s")
    assert db.merge_projects("Alpha", "beta") == ("Alpha", "Beta", 1)
    assert "A" not in db.list_projects()
    assert db.resolve_task(f"#{t['id']}")["project"] == "B"
    assert db.resolve_task("t/s")["project"] == "B"
    with pytest.raises(db.ToledoError, match="itself"):
        db.merge_projects("B", "beta")
