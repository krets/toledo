"""Opening old databases, and importing the legacy file tree."""

import json
import sqlite3

import toledo_db as db


def _old_database(path):
    """A schema-1 database: activity without scope, tasks with a slug, the
    term → canonical glossary table, priorities on the old lower-is-higher scale."""
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE activity (
            id      INTEGER PRIMARY KEY,
            task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
            ts      TEXT NOT NULL,
            action  TEXT NOT NULL,
            data    TEXT NOT NULL DEFAULT '{}'
        );
        CREATE TABLE glossary (term TEXT PRIMARY KEY, canonical TEXT NOT NULL);
    """)
    conn.executescript(db.SCHEMA)
    conn.executescript("""
        ALTER TABLE tasks ADD COLUMN slug TEXT;
        INSERT INTO meta VALUES ('schema_version', '1');
        INSERT INTO projects VALUES ('GEN', 'General', '');
        INSERT INTO tasks (id, name, slug, priority, project, created_at, updated_at)
            VALUES (1, 'Old task', 'old-task', 20, 'Travel', '2025-01-01T00:00:00', '2025-01-01T00:00:00');
        INSERT INTO projects VALUES ('TRV', 'Travel', '');
        INSERT INTO tasks (id, name, slug, priority, project, created_at, updated_at)
            VALUES (2, 'Orphan', 'orphan', 50, 'MISC', '2025-01-01T00:00:00', '2025-01-01T00:00:00');
        INSERT INTO activity (task_id, ts, action, data)
            VALUES (1, '2025-01-01T00:00:00', 'reprioritized', '{"old_priority": 30, "new_priority": 20, "slug": "old-task"}');
        INSERT INTO glossary VALUES ('ana / hannah', 'Anna — my manager');
    """)
    conn.commit()
    conn.close()


def test_upgrade_old_database(fresh_db):
    _old_database(fresh_db)
    t = db.resolve_task("#1")
    assert t["priority"] == 80  # flipped to higher = more important
    assert t["project"] == "TRV"  # repointed from the name it was stored under
    assert db.list_projects()["MISC"]["name"] == "Misc"  # leftover registered

    log = db.get_task("#1")["activity"]
    assert log[0]["old_priority"] == 70 and log[0]["new_priority"] == 80
    assert "slug" not in log[0]

    assert db.list_glossary() == [{"id": 1, "name": "Anna", "notes": "my manager",
                                   "variants": ["ana", "hannah"]}]

    conn = sqlite3.connect(fresh_db)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(tasks)")}
    assert "slug" not in cols
    assert "scope" in {r[1] for r in conn.execute("PRAGMA table_info(activity)")}
    version = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0]
    assert int(version) == db.SCHEMA_VERSION
    conn.close()

    backups = list(fresh_db.parent.glob("toledo.db.schema1-*.bak"))
    assert len(backups) == 1
    upgraded = db.list_activity(scope="system")
    assert upgraded[0]["action"] == "schema_upgraded"
    assert upgraded[0]["data"]["from_version"] == 1


def test_current_database_is_not_backed_up_again(fresh_db, task):
    task("x")
    db._initialized.clear()
    task("y")
    assert list(fresh_db.parent.glob("*.bak")) == []


def _legacy_tree(root):
    tasks = root / "tasks"
    (tasks / "active").mkdir(parents=True)
    (tasks / "projects.json").write_text(json.dumps({"web": "Website", "trv": {"name": "Travel", "color": "#0f0"}}))
    (tasks / "glossary.json").write_text(json.dumps({"crets": "Krets"}))

    t = tasks / "active" / "20-WEB-fix-login"
    t.mkdir()
    (t / "description.md").write_text("# Fix Login\n\nBroken on Safari.")
    (t / "due.txt").write_text("2030-03-03\n")
    (t / "recurrence.txt").write_text("0")
    (t / "activity.log").write_text(
        '{"ts": "2025-01-01T10:00:00", "action": "created"}\nnot json\n')
    (t / "worklog.md").write_text("### 2025-01-02 11:00 (Chat)\n\nLooked into it.\n")
    (t / "description_archive").mkdir()
    (t / "description_archive" / "desc_20250101_090000.md").write_text("older")
    sub = t / "subtasks" / "completed" / "10-repro"
    sub.mkdir(parents=True)

    done = tasks / "completed" / "50-TRV-book-hotel"
    done.mkdir(parents=True)
    (root / ".context").write_text("20-WEB-fix-login")
    return tasks


def test_migrate_from_files(tmp_path, fresh_db):
    tasks_dir = _legacy_tree(tmp_path)
    with db.connect() as c:
        counts = db.migrate_from_files(c, tasks_dir, tmp_path / ".context")
    assert counts == {"projects": 2, "tasks": 2, "subtasks": 1, "notes": 1, "glossary": 1}

    t = db.get_task("Fix Login")
    assert t["project"] == "WEB" and t["priority"] == 20
    assert t["due"] == "2030-03-03" and t["recurrence"] is None
    assert t["created"] == "2025-01-01T10:00:00"
    assert t["notes"][0]["source"] == "chat" and t["notes"][0]["text"] == "Looked into it."
    sub = t["subtasks"][0]
    assert sub["name"] == "repro" and sub["state"] == "completed" and sub["project"] == "WEB"

    assert db.resolve_task("book hotel")["state"] == "completed"
    assert db.list_projects()["TRV"]["color"] == "#0f0"
    assert db.get_context() == f"#{t['id']}"
    assert db.list_glossary()[0]["variants"] == ["crets"]
