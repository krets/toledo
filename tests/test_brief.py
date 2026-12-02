"""Morning brief: event matching, the event store, and the daily schedule."""

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import brief_scheduler
import brief_state as bs

UTC = timezone.utc


def ev(title, start, end=None, source="luma", location=None, sid=None, **kw):
    return {"title": title, "start": start, "end": end, "source": source,
            "location": location or {}, "source_event_id": sid or f"{source}:{title}:{start}", **kw}


# ── Matching ──────────────────────────────────────────────────────────────────

def test_tokens_drop_filler():
    assert bs.tokens("The Berlin AI Meetup #42 at Factory") == {"factory"}
    assert bs.tokens("Python Users Group") == {"python", "users", "group"}
    assert bs.tokens(None) == set()


def test_same_title():
    a = ev("Python Users Group Berlin", "2030-01-01T19:00")
    assert bs.same_title(a, ev("Python Users Group", "x"))
    assert not bs.same_title(a, ev("Python Conference", "x"))
    assert not bs.same_title(a, ev("", "x"))


def test_same_series_is_looser():
    a = ev("Tech Mixer Spring", "x")
    b = ev("Tech Mixer Autumn Edition Special", "x")
    assert bs.same_series(a, b) and not bs.same_title(a, b)


def test_event_span_defaults_by_source():
    start = datetime(2030, 1, 1, 19)
    assert bs.event_span(ev("x", start.isoformat(), source="meetup"))[1] == start + timedelta(hours=3)
    assert bs.event_span(ev("x", start.isoformat(), source="luma"))[1] == start + timedelta(hours=2)
    assert bs.event_span(ev("x", start.isoformat(), source=None, sid="meetup:1"))[1] == start + timedelta(hours=3)


def test_times_overlap():
    a = ev("a", "2030-01-01T19:00", "2030-01-01T21:00")
    assert bs.times_overlap(a, ev("b", "2030-01-01T20:00"))
    assert not bs.times_overlap(a, ev("b", "2030-01-01T21:00"))
    assert not bs.times_overlap(a, ev("b", None))
    assert not bs.times_overlap(a, ev("b", "2030-01-01T20:00+01:00"))  # naive vs aware


def test_same_venue():
    here = {"lat": 52.5200, "lon": 13.4050}
    near = {"lat": 52.5205, "lon": 13.4050}   # ~55 m
    far = {"lat": 52.5300, "lon": 13.4050}    # ~1.1 km
    assert bs.same_venue({"location": here}, {"location": near})
    assert not bs.same_venue({"location": here}, {"location": far})
    assert not bs.same_venue({"location": {**here, "is_online": True}}, {"location": near})
    assert bs.same_venue({"location": {"name": "Factory Görlitzer Park"}},
                         {"location": {"name": "factory görlitzer park"}})
    assert bs.same_venue({"location": {"address": "Lohmühlenstraße 65"}},
                         {"location": {"address": "Lohmühlenstraße 65, 12435 Berlin"}})
    assert not bs.same_venue({"location": {"address": "Lohmühlenstraße 65"}},
                             {"location": {"address": "Lohmühlenstraße 12"}})


def test_is_duplicate_and_collapse():
    a = ev("Python Users Group", "2030-01-01T19:00", source="meetup")
    b = ev("Python Users Group Berlin", "2030-01-01T19:30", source="luma")
    c = ev("Python Users Group", "2030-01-08T19:00", source="meetup")
    assert bs.is_duplicate(a, b)
    assert not bs.is_duplicate(a, c)  # another day
    groups = bs.collapse([a, b, c])
    assert groups == [(a, [b]), (c, [])]


def test_calendar_matching():
    event = ev("Rust Night", "2030-01-01T19:00", location={"name": "Factory", "address": "Lohmühlenstraße 65"})
    cal = {"title": "Something", "start": "2030-01-01T19:30", "all_day": 0, "location": "Factory, Berlin"}
    assert bs.entry_matches(event, cal)
    assert not bs.entry_matches(event, {**cal, "all_day": 1})
    assert not bs.entry_matches(event, {**cal, "start": "2030-01-01T21:00"})
    assert bs.calendar_matches(event, [{**cal, "location": "", "title": "Rust Night Berlin"}])


@pytest.mark.parametrize("ref, n", [("e42", 42), ("#e42", 42), ("42", 42), (" E7 ", 7), ("abc", None), ("e", None)])
def test_parse_ref(ref, n):
    assert bs.parse_ref(ref) == n


def test_assign_colors_fills_gaps():
    assert bs._assign_colors(["a", "b", "c"], {0, 2}) == {"a": 1, "b": 3, "c": 4}


# ── Event store ───────────────────────────────────────────────────────────────

@pytest.fixture
def conn(tmp_path):
    c = bs.connect(str(tmp_path / "brief.db"))
    yield c
    c.close()


def stored(title, start, h="h1", **kw):
    e = ev(title, start, **kw)
    e.update(url=f"https://example.com/{title}", content_hash=h)
    return e


def test_sync_and_list_events(conn):
    now = datetime(2030, 1, 1, tzinfo=UTC)
    rows = [stored("Python Users Group", "2030-01-05T19:00+00:00", source="meetup"),
            stored("Python Users Group Berlin", "2030-01-05T19:00+00:00", source="luma"),
            stored("Past thing", "2029-12-01T19:00+00:00")]
    bs.sync_events(conn, rows, now=now.isoformat())
    listed = bs.list_events(conn, now=now)
    assert [e["title"] for e in listed] == ["Python Users Group"]
    assert listed[0]["same"] == ["e2"]


def test_dismissed_event_returns_when_changed(conn):
    t0 = datetime(2030, 1, 1, tzinfo=UTC)
    row = stored("Rust Night", "2030-01-05T19:00+00:00")
    bs.sync_events(conn, [row], now=t0.isoformat())
    changed, unknown = bs.apply_status(conn, ["e1", "e99"], "dismissed", now=t0)
    assert [c["ref"] for c in changed] == ["e1"] and unknown == ["e99"]
    assert bs.list_events(conn, now=t0) == []

    # Same content: stays dismissed.
    bs.sync_events(conn, [row], now=(t0 + timedelta(hours=1)).isoformat())
    assert bs.list_events(conn, now=t0) == []

    # New content: back on the list, flagged as updated.
    t1 = t0 + timedelta(hours=2)
    bs.sync_events(conn, [{**row, "content_hash": "h2"}], now=t1.isoformat())
    back = bs.list_events(conn, now=t1)
    assert [e["ref"] for e in back] == ["e1"] and back[0]["updated"] is True


def test_muted_event_stays_hidden(conn):
    t0 = datetime(2030, 1, 1, tzinfo=UTC)
    row = stored("Rust Night", "2030-01-05T19:00+00:00")
    bs.sync_events(conn, [row], now=t0.isoformat())
    bs.apply_status(conn, ["e1"], "muted", now=t0)
    bs.sync_events(conn, [{**row, "content_hash": "h2"}], now=t0.isoformat())
    assert bs.list_events(conn, now=t0) == []
    assert [e["ref"] for e in bs.list_events(conn, status="muted", now=t0)] == ["e1"]


def test_new_listing_of_hidden_event_inherits_status(conn):
    t0 = datetime(2030, 1, 1, tzinfo=UTC)
    bs.sync_events(conn, [stored("Python Users Group", "2030-01-05T19:00+00:00", source="meetup")],
                   now=t0.isoformat())
    bs.apply_status(conn, ["e1"], "muted", now=t0)
    bs.sync_events(conn, [stored("Python Users Group", "2030-01-05T19:00+00:00", source="meetup"),
                          stored("Python Users Group Berlin", "2030-01-05T19:00+00:00", source="luma")],
                   now=t0.isoformat())
    assert bs.get_event(conn, "e2")["status"] == "muted"


def test_apply_status_series(conn):
    t0 = datetime(2030, 1, 1, tzinfo=UTC)
    bs.sync_events(conn, [stored("Tech Mixer", "2030-01-05T19:00+00:00"),
                          stored("Tech Mixer Berlin February", "2030-02-05T19:00+00:00"),
                          stored("Unrelated", "2030-02-06T19:00+00:00")], now=t0.isoformat())
    changed, _ = bs.apply_status(conn, ["e1"], "dismissed", series=True, now=t0)
    assert [c["ref"] for c in changed] == ["e1", "e2"]
    with pytest.raises(ValueError):
        bs.apply_status(conn, ["e1"], "deleted")


def test_events_gone_from_platforms_are_not_listed(conn):
    t0 = datetime(2030, 1, 1, tzinfo=UTC)
    bs.sync_events(conn, [stored("Gone", "2030-01-05T19:00+00:00")], now=t0.isoformat())
    bs.sync_events(conn, [stored("Still here", "2030-01-06T19:00+00:00")],
                   now=(t0 + timedelta(hours=1)).isoformat())
    assert [e["title"] for e in bs.list_events(conn, now=t0)] == ["Still here"]


def test_seed_runs_once(conn):
    bs.seed(conn, ["ai", "python", "ai"], {"work": "https://cal/ics"})
    assert bs.get_keywords(conn) == ["ai", "python"]
    conn.execute("DELETE FROM keywords")
    conn.commit()
    bs.seed(conn, ["ai"], {})
    assert bs.get_keywords(conn) == []


# ── Schedule ──────────────────────────────────────────────────────────────────

BERLIN = ZoneInfo("Europe/Berlin")


def test_schedule_window_validation():
    with pytest.raises(ValueError):
        brief_scheduler.Schedule("06:00-02:00", BERLIN)
    with pytest.raises(ValueError):
        brief_scheduler.Schedule("25:00", BERLIN)
    s = brief_scheduler.Schedule("03:30", BERLIN)
    assert s.start == s.end == 210


def test_planned_time_is_stable_and_in_window(conn):
    s = brief_scheduler.Schedule("02:00-06:00", BERLIN)
    day = date(2030, 1, 1)
    at = s.planned(conn, day)
    assert at.date() == day and 2 <= at.hour <= 6
    assert s.planned(conn, day) == at


def test_due(conn):
    s = brief_scheduler.Schedule("03:00", BERLIN)
    morning = datetime(2030, 1, 2, 4, 0, tzinfo=BERLIN)
    night = datetime(2030, 1, 2, 1, 0, tzinfo=BERLIN)
    yesterday = date(2030, 1, 1)
    long_ago = brief_scheduler.RETRY_AFTER_S + 1
    assert s.due(conn, morning, None, long_ago)                      # never ran
    assert s.due(conn, morning, yesterday, long_ago)                 # past today's slot
    assert not s.due(conn, night, yesterday, long_ago)               # before today's slot
    assert not s.due(conn, morning, morning.date(), long_ago)        # already ran today
    assert not s.due(conn, morning, None, 60)                        # just tried


def test_describe(conn):
    s = brief_scheduler.Schedule("03:00", BERLIN)
    now = datetime(2030, 1, 2, 1, 0, tzinfo=BERLIN)
    assert s.describe(conn, now, None) == (None, "due now")
    assert s.describe(conn, now, now.date()) == (None, "tomorrow at 03:00")
    at, text = s.describe(conn, now, date(2030, 1, 1))
    assert at.hour == 3 and text == "Wed 2030-01-02 03:00"
    wide = brief_scheduler.Schedule("02:00-06:00", BERLIN)
    assert wide.describe(conn, now, now.date())[1] == "tomorrow, at a random time between 02:00 and 06:00"
