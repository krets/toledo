"""The web server's JSON API, through Flask's test client."""

import json
from urllib.parse import quote

import pytest

import toledo_db as db
import toledo_server as server


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(db, "_default_source", "web")
    server.app.config["TESTING"] = True
    with server.app.test_client() as c:
        yield c


def make(client, name="Task", **kw):
    """Create a task; its 'path' is the ref as the PWA puts it in a URL."""
    r = client.post("/api/tasks", json={"name": name, **kw})
    assert r.status_code == 201, r.json
    return {**r.json, "path": quote(r.json["ref"], safe="")}


# ── Pages ─────────────────────────────────────────────────────────────────────

def test_index_is_stamped(client):
    r = client.get("/")
    assert r.status_code == 200
    body = r.get_data(as_text=True)
    assert "__TOLEDO_UI_BUILD__" not in body and server.UI_BUILD in body


def test_service_worker_headers(client):
    r = client.get("/sw.js")
    assert r.status_code == 200
    assert r.headers["Content-Type"] == "application/javascript"
    assert "no-store" in r.headers["Cache-Control"]


def test_version(client):
    v = client.get("/api/version").json
    assert set(v) == {"commit", "built", "ui", "started"}


# ── Tasks ─────────────────────────────────────────────────────────────────────

def test_create_and_get(client):
    t = make(client, "Write tests", priority="High", tags=["qa"], due="2030-01-01", recur=3)
    assert t["ref"] == f"#{t['id']}"
    assert t["priority"] == 75 and t["tags"] == ["qa"] and t["recurrence"] == 3
    assert t["subtasks"] == {"active": [], "completed": []}

    detail = client.get(f"/api/tasks/{t['path']}").json
    assert detail["name"] == "Write tests"
    assert detail["log"][0]["action"] == "created"
    assert detail["log"][0]["source"] == "web"
    assert detail["worklog"] == ""


def test_create_requires_name(client):
    r = client.post("/api/tasks", json={})
    assert r.status_code == 400 and "name" in r.json["error"]


@pytest.mark.parametrize("url", [
    "/api/upcoming?days=abc", "/api/journal?limit=x", "/api/journal?offset=1.5",
    "/api/activity?limit=x", "/api/activity?offset=x",
])
def test_malformed_numeric_params_are_bad_requests(client, url):
    r = client.get(url)
    assert r.status_code == 400 and "whole number" in r.json["error"]


def test_empty_numeric_param_uses_default(client):
    assert client.get("/api/upcoming?days=").status_code == 200


def test_errors_map_to_status_codes(client):
    assert client.get("/api/tasks/nothing-here").status_code == 404
    r = client.post("/api/tasks", json={"name": "x", "priority": 500})
    assert r.status_code == 400 and "out of range" in r.json["error"]
    client.post("/api/projects", json={"code": "A", "name": "Alpha"})
    r = client.post("/api/projects", json={"code": "B", "name": "Alpha"})
    assert r.status_code == 409


def test_list_tasks_filters(client):
    client.post("/api/projects", json={"code": "WRK", "name": "Work"})
    a = make(client, "a", priority=10, project="WRK", tags="x")
    b = make(client, "b", priority=90)
    c = make(client, "c")
    client.post(f"/api/tasks/{c['path']}/done")
    client.post(f"/api/tasks/{b['path']}/archive")

    names = lambda r: [t["name"] for t in r.json]
    assert names(client.get("/api/tasks")) == ["c", "a"]
    assert names(client.get("/api/tasks?all=true")) == ["b", "c", "a"]
    assert names(client.get("/api/tasks?state=archive")) == ["b"]
    assert names(client.get("/api/tasks?project=wrk")) == ["a"]
    assert names(client.get("/api/tasks?tag=x")) == ["a"]


def test_task_actions(client):
    t = make(client, "Act")
    ref = t["path"]
    assert client.post(f"/api/tasks/{ref}/note", json={"text": "n1"}).json == {"ok": True}
    note_id = client.get(f"/api/tasks/{ref}").json["notes"][0]["id"]
    client.patch(f"/api/tasks/{ref}/notes/{note_id}", json={"text": "n1 edited"})
    assert client.post(f"/api/tasks/{ref}/due", json={"date": "2030-05-05"}).json == {"due": "2030-05-05"}
    assert client.post(f"/api/tasks/{ref}/reprioritize", json={"priority": 80}).json["priority"] == 80
    assert client.post(f"/api/tasks/{ref}/reprioritize", json={}).status_code == 400
    client.post(f"/api/tasks/{ref}/edit", json={"text": "new description"})
    assert client.post(f"/api/tasks/{ref}/rename", json={"name": "Renamed"}).json["name"] == "Renamed"
    assert client.post(f"/api/tasks/{ref}/tags", json={"tags": "a,b"}).json["tags"] == ["a", "b"]
    assert client.delete(f"/api/tasks/{ref}/tags", json={"tags": ["a"]}).json["tags"] == ["b"]

    detail = client.get(f"/api/tasks/{ref}").json
    assert detail["description"] == "new description"
    assert "n1 edited" in detail["worklog"]

    client.delete(f"/api/tasks/{ref}/notes/{note_id}")
    assert client.get(f"/api/tasks/{ref}").json["notes"] == []


def test_done_recurring(client):
    t = make(client, "Recur", due="2030-01-01", recur=7)
    assert client.post(f"/api/tasks/{t['path']}/done").json == {"recurring": True, "next_due": "2030-01-08"}
    assert client.post(f"/api/tasks/{t['path']}/cancel").json == {"state": "completed"}


def test_archive_twice(client):
    t = make(client)
    assert client.post(f"/api/tasks/{t['path']}/archive").json == {"state": "archive"}
    assert client.post(f"/api/tasks/{t['path']}/archive").status_code == 400


def test_move_and_delete(client):
    t = make(client)
    assert client.post(f"/api/tasks/{t['path']}/move", json={"state": "completed"}).json == {"state": "completed"}
    assert client.post(f"/api/tasks/{t['path']}/move", json={"state": "nope"}).status_code == 400
    assert client.delete(f"/api/tasks/{t['path']}").json == {"deleted": True}
    assert client.get(f"/api/tasks/{t['path']}").status_code == 404


def test_reproject(client):
    client.post("/api/projects", json={"code": "WRK", "name": "Work"})
    t = make(client)
    assert client.post(f"/api/tasks/{t['path']}/reproject", json={"project": "Work"}).json["project"] == "WRK"


def test_subtask_endpoints(client):
    t = make(client, "Parent")
    ref = t["path"]
    r = client.post(f"/api/tasks/{ref}/sub", json={"name": "Child"})
    assert r.status_code == 201
    sub_ref = r.json["ref"]
    assert client.post(f"/api/tasks/{ref}/subdone", json={"sub": "child"}).json == {"ok": True}
    tree = client.get(f"/api/tasks/{ref}").json["subtasks"]
    assert [s["ref"] for s in tree["completed"]] == [sub_ref]
    client.post(f"/api/tasks/{ref}/subundo", json={"sub": sub_ref})
    assert client.post(f"/api/tasks/{ref}/subrename", json={"sub": sub_ref, "name": "Kid"}).json == {"ref": sub_ref}
    assert client.post(f"/api/tasks/{ref}/subrename", json={"sub": sub_ref}).status_code == 400
    assert client.post(f"/api/tasks/{ref}/subdone", json={}).status_code == 400
    assert client.delete(f"/api/tasks/{ref}/sub/kid").json == {"deleted": True}
    assert client.get(f"/api/tasks/{ref}").json["subtasks"]["active"] == []


def test_upcoming_and_search(client):
    make(client, "Soon", due=db.today())
    make(client, "Never")
    assert [t["name"] for t in client.get("/api/upcoming?days=3").json] == ["Soon"]
    hits = client.get("/api/search?q=nev").json
    assert [(h["name"], h["hits"]) for h in hits] == [("Never", ["name"])]


# ── Projects, tags, context ───────────────────────────────────────────────────

def test_project_endpoints(client):
    r = client.post("/api/projects", json={"code": "abc", "name": "Letters"})
    assert r.json["ABC"] == {"name": "Letters", "color": "#6b9ce8"}
    assert client.post("/api/projects", json={"name": "x"}).status_code == 400
    r = client.patch("/api/projects/abc", json={"color": "#000"})
    assert r.json["ABC"]["color"] == "#000"
    assert client.delete("/api/projects/ABC").json == {"deleted": True}
    assert "ABC" not in client.get("/api/projects").json


def test_tag_endpoints(client):
    make(client, tags="old")
    assert client.get("/api/tags").json == [{"tag": "old", "tasks": 1, "active": 1}]
    r = client.patch("/api/tags/old", json={"name": "new"})
    assert [t["tag"] for t in r.json] == ["new"]


def test_context_endpoints(client):
    t = make(client, "Focus")
    assert client.get("/api/ctx").json == {"context": None}
    assert client.post("/api/ctx", json={}).status_code == 400
    assert client.post("/api/ctx", json={"task": "focus"}).json == {"context": t["ref"]}
    assert client.delete("/api/ctx").json == {"context": None}


def test_status_lists_active_tasks(client):
    make(client, "Visible task", tags="x")
    status = client.get("/api/status").json["status"]
    assert "**Visible task**" in status and "Tags: #x" in status


# ── Journal, glossary, activity ───────────────────────────────────────────────

def test_journal_endpoints(client):
    r = client.post("/api/journal", json={"raw": "today I did things", "title": "T"})
    assert r.status_code == 201
    jid = r.json["id"]
    assert r.json["source"] == "web"
    assert client.get(f"/api/journal/{jid}").json["raw"] == "today I did things"
    assert client.patch(f"/api/journal/{jid}", json={"summary": "S"}).json["summary"] == "S"
    assert [j["id"] for j in client.get("/api/journal?q=things").json] == [jid]
    assert client.delete(f"/api/journal/{jid}").json == {"deleted": True}
    assert client.get(f"/api/journal/{jid}").status_code == 404


def test_journal_summarize_failure_keeps_entry(client, monkeypatch):
    def boom(raw):
        raise server.SummarizeFailed("Summarize failed: offline")
    monkeypatch.setattr(server, "draft_summary", boom)
    r = client.post("/api/journal", json={"raw": "dump", "summarize": True})
    assert r.status_code == 201
    assert r.json["summary_error"] == "Summarize failed: offline"
    assert db.get_journal(r.json["id"])[0]["raw"] == "dump"


def test_journal_summarize_success(client, monkeypatch):
    monkeypatch.setattr(server, "draft_summary",
                        lambda raw: {"title": "Auto", "summary": "short", "glossary_left": []})
    r = client.post("/api/journal", json={"raw": "dump", "summarize": True})
    assert r.json["title"] == "Auto" and r.json["summary"] == "short"


def test_glossary_endpoints(client):
    r = client.post("/api/glossary", json={"name": "Anna", "variants": "Ana\nHannah\n"})
    assert r.status_code == 201 and r.json["variants"] == ["Ana", "Hannah"]
    eid = r.json["id"]
    r = client.put(f"/api/glossary/{eid}", json={"name": "Anna", "notes": "boss", "variants": ["ana", "Annie"]})
    assert r.json["variants"] == ["Ana", "Annie"] and r.json["notes"] == "boss"
    assert client.put("/api/glossary/999", json={"name": "x"}).status_code == 404
    assert client.delete(f"/api/glossary/{eid}").json == {"deleted": True}
    assert client.get("/api/glossary").json == []


def test_activity_endpoints(client):
    make(client, "a")
    make(client, "b")
    events = client.get("/api/activity?scope=task&limit=1").json
    assert len(events) == 1 and events[0]["name"] == "b"
    assert client.get("/api/activity?scope=task&order=asc").json[0]["name"] == "a"
    assert client.get("/api/activity/count?scope=task").json == {"count": 2}
    assert client.get("/api/activity?scope=nope").status_code == 400


# ── LLM settings ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("llm, expected", [
    ({"provider": "groq"}, "groq"),
    ({"model": "anthropic/claude-x"}, "anthropic"),
    ({"model": "ollama_chat/llama3"}, "ollama"),
    ({"model": "claude-something"}, "anthropic"),
    ({"model": "gemini-pro"}, "gemini"),
    ({"model": "local", "base_url": "http://x"}, "custom"),
    ({}, "openai"),
])
def test_infer_provider(llm, expected):
    assert server.infer_provider(llm) == expected


def test_resolve_llm():
    assert server.resolve_llm({"model": "gpt-x", "api_key": "k"}) == ("gpt-x", "k", None)
    llm = {"provider": "ollama", "model": "ollama_chat/llama3"}
    assert server.resolve_llm(llm) == ("ollama_chat/llama3", None, "http://localhost:11434")
    llm = {"provider": "openai", "model": "gpt-4o", "api_keys": {"openai": "sk"}}
    assert server.resolve_llm(llm) == ("openai/gpt-4o", "sk", None)
    assert server.resolve_llm(llm, provider="anthropic", model="claude", api_key="ak") == (
        "anthropic/claude", "ak", None)


def test_settings_round_trip_hides_keys(client):
    r = client.put("/api/settings", json={"provider": "openai", "model": "openai/gpt-4o",
                                          "api_key": "sk-secret-1234", "token_limit": 100})
    assert r.status_code == 200
    body = r.json
    assert body["llm"] == {"provider": "openai", "model": "gpt-4o", "base_url": ""}
    assert body["chat"]["token_limit"] == 500  # clamped
    openai = next(p for p in body["providers"] if p["id"] == "openai")
    assert openai["key_hint"] == "…1234"
    assert "sk-secret" not in json.dumps(body)

    saved = db.load_config()
    assert saved["llm"]["api_keys"] == {"openai": "sk-secret-1234"}
    assert (db.CONFIG_PATH.stat().st_mode & 0o777) == 0o600

    r = client.put("/api/settings", json={"provider": "openai", "model": "gpt-4o", "clear_api_key": True})
    assert db.load_config()["llm"]["api_keys"] == {}


def test_settings_migrates_legacy_key(client):
    db.save_config({"llm": {"model": "claude-3", "api_key": "legacy"}})
    client.put("/api/settings", json={"provider": "openai", "model": "gpt-4o"})
    llm = db.load_config()["llm"]
    assert "api_key" not in llm and llm["api_keys"] == {"anthropic": "legacy"}


def test_settings_validation(client):
    assert client.put("/api/settings", json={"provider": "nope", "model": "x"}).status_code == 400
    assert client.put("/api/settings", json={"provider": "openai"}).status_code == 400
    r = client.put("/api/settings", json={"provider": "openai", "model": "x", "token_limit": "lots"})
    assert r.status_code == 400


# ── Chat tools ────────────────────────────────────────────────────────────────

def test_chat_tools_write_with_chat_source():
    out = server.execute_chat_tool("create_task", {"name": "From chat", "tags": "x"})
    assert out.startswith("Success: Created task #")
    assert server.execute_chat_tool("add_subtask", {"task": "From chat", "name": "s"}).startswith("Success")
    assert server.execute_chat_tool("done_subtask", {"task": "From chat", "subtask": "s"}).startswith("Success")
    assert server.execute_chat_tool("set_due", {"task": "From chat", "date": "2030-01-01"}).startswith("Success")
    assert server.execute_chat_tool("set_due", {"task": "From chat"}).startswith("Error")
    assert server.execute_chat_tool("done_task", {"task": "From chat"}) .startswith("Success: Completed")
    sources = {e["data"].get("source") for e in db.list_activity(scope="task")}
    assert sources == {"chat"}


def test_chat_tool_errors_are_strings():
    assert server.execute_chat_tool("done_task", {"task": "missing"}).startswith("Error executing done_task")
    assert server.execute_chat_tool("frobnicate", {}) == "Unknown tool: frobnicate"
