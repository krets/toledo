import pytest

import toledo_db as db


@pytest.mark.parametrize("value, expected", [
    (1, 1), (99, 99), ("42", 42), (" 7 ", 7), (50.0, 50),
    ("High", 75), ("high", 75), ("ULTRA HIGH", 90), ("ultra_high", 90),
    ("Med-High", 60), ("medium high", 60), ("mid-high", 60), ("med low", 40),
    ("Medium", 50), ("Low", 25), ("very-low", 10),
])
def test_parse_priority_accepts_numbers_and_labels(value, expected):
    assert db.parse_priority(value) == expected


@pytest.mark.parametrize("value", [0, 100, -5, "0", "abc", "", True, False, 3.5])
def test_parse_priority_rejects_bad_values(value):
    with pytest.raises(db.ToledoError):
        db.parse_priority(value)


def test_every_priority_keyword_round_trips():
    for label, value in db.PRIORITY_KEYWORDS.items():
        assert db.parse_priority(label) == value


@pytest.mark.parametrize("value", ["2026-01-31", "2024-02-29"])
def test_validate_date_ok(value):
    assert db.validate_date(value) == value


@pytest.mark.parametrize("value", ["2026-02-30", "2023-02-29", "01/02/2026", "2026-1-1x", ""])
def test_validate_date_rejects(value):
    with pytest.raises(db.ToledoError):
        db.validate_date(value)


def test_slugify():
    assert db.slugify("Fix the Login Bug!") == "fix-the-login-bug"
    assert db.slugify("!!!") == "task"


@pytest.mark.parametrize("value, expected", [
    ("Urgent", "urgent"), ("#work", "work"), ("  two words ", "two-words"), ("A  B\tC", "a-b-c"),
])
def test_normalize_tag(value, expected):
    assert db.normalize_tag(value) == expected


@pytest.mark.parametrize("value", ["", "#", "   ", None, "a,b"])
def test_normalize_tag_rejects(value):
    with pytest.raises(db.ToledoError):
        db.normalize_tag(value)


@pytest.mark.parametrize("value, expected", [
    (None, []), ("", []), ("a, b ,c", ["a", "b", "c"]), (["A", "#a", "b"], ["a", "b"]),
    ('["x", "y"]', ["x", "y"]), ("work,,  ", ["work"]),
])
def test_parse_tags(value, expected):
    assert db.parse_tags(value) == expected


def test_render_worklog():
    notes = [
        {"id": 3, "ts": "2026-01-02T09:15:00", "text": "  first  ", "source": None},
        {"id": 4, "ts": "2026-01-03T10:00:00", "text": "from chat", "source": "chat"},
    ]
    assert db.render_worklog(notes) == (
        "### 2026-01-02 09:15\n\nfirst\n\n### 2026-01-03 10:00 (Chat)\n\nfrom chat\n")
    assert "### 2026-01-02 09:15 (#3)" in db.render_worklog(notes, ids=True)


def test_parse_canonical():
    assert db.parse_canonical("Anna — my manager") == ("Anna", "my manager")
    assert db.parse_canonical("Anna") == ("Anna", "")


def test_parse_worklog():
    text = "### 2026-01-02 09:15\n\nhello\n\n### 2026-01-03 10:00 (Chat)\nfrom chat\n\nstray text"
    assert db._parse_worklog(text) == [
        ("2026-01-02T09:15:00", "hello", None),
        ("2026-01-03T10:00:00", "from chat\n\nstray text", "chat"),
    ]
    assert db._parse_worklog("no header") == [(None, "no header", None)]
    assert db._parse_worklog("") == []


@pytest.mark.parametrize("slug, expected", [
    ("50-PRJ-some-name", {"priority": 50, "project": "PRJ", "name_slug": "some-name"}),
    ("20-some-name", {"priority": 20, "project": None, "name_slug": "some-name"}),
    ("plain", {"priority": db.DEFAULT_PRIORITY, "project": None, "name_slug": "plain"}),
])
def test_parse_legacy_slug(slug, expected):
    assert db._parse_legacy_slug(slug) == expected


def test_legacy_name_prefers_matching_title():
    assert db._legacy_name("fix-bug", "# Fix Bug\n\nbody") == "Fix Bug"
    assert db._legacy_name("fix-bug", "# Something else") == "fix bug"


def test_excerpt_flattens_markdown():
    assert db._excerpt("# Title\n- **one**\n> two") == "Title · one · two"
    long = db._excerpt("x" * 500, length=10)
    assert len(long) == 10 and long.endswith("…")
