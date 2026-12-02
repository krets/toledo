"""Shared fixtures. Every module under test reads Path.home() at import time,
so HOME is pointed at a throwaway directory before any of them is imported,
and each test gets a database of its own."""

import atexit
import os
import shutil
import tempfile

_HOME = tempfile.mkdtemp(prefix="toledo-test-home-")
atexit.register(shutil.rmtree, _HOME, ignore_errors=True)
os.environ["HOME"] = _HOME
os.environ["TOLEDO_NO_MIGRATE"] = "1"
os.environ.pop("TOLEDO_DB", None)

import pytest  # noqa: E402

import toledo_db as db  # noqa: E402

assert str(db.TOLEDO_HOME).startswith(_HOME), "toledo_db was imported before HOME was redirected"


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    """A new, empty database for every test."""
    path = tmp_path / "toledo.db"
    monkeypatch.setenv("TOLEDO_DB", str(path))
    monkeypatch.setattr(db, "_default_source", None)
    monkeypatch.setattr(db, "TOLEDO_HOME", tmp_path)
    monkeypatch.setattr(db, "CONFIG_PATH", tmp_path / "config.json")
    yield path
    db._initialized.discard(str(path.resolve()))


@pytest.fixture
def task():
    """Create a task with a few sensible defaults."""
    def make(name="Task", **kw):
        return db.create_task(name, **kw)
    return make
