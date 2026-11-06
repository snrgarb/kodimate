import importlib.util
import os
from datetime import datetime

import pytest

from kodimate import db, history, widget_token

NOW = datetime(2026, 11, 6, 10, 15, 0)
# 2026-11-06T10:15:00Z
NOW_EPOCH = 1793960100


class _Clock(object):
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


class _Token(object):
    """A WidgetToken over a scripted snapshot, recording what it publishes."""

    def __init__(self, t=NOW_EPOCH + 30, last_token=None):
        self.clock = _Clock(t)
        self.snapshot = ('a',)
        self.reads = []
        self.published = []
        self.token = widget_token.WidgetToken(
            self._read, self.published.append, self.clock, last_token=last_token)

    def _read(self, now):
        self.reads.append(now)
        if isinstance(self.snapshot, Exception):
            raise self.snapshot
        return self.snapshot


def test_utc_now_matches_the_epoch():
    assert widget_token.utc_now(NOW_EPOCH + 0.7) == NOW


# -- WidgetToken ------------------------------------------------------------------

def test_first_tick_publishes_a_token():
    t = _Token()
    assert t.token.tick(1) is True
    assert t.published == [str(NOW_EPOCH + 30)]
    assert t.reads == [widget_token.utc_now(NOW_EPOCH + 30)]


def test_no_read_before_the_next_minute():
    t = _Token()
    t.token.tick(1)
    t.clock.t = NOW_EPOCH + 60  # 10:16:00, before the 10:16:01 check
    assert t.token.tick(1) is False
    assert len(t.reads) == 1


def test_checks_just_after_each_wall_clock_minute():
    t = _Token()
    t.token.tick(1)
    t.clock.t = NOW_EPOCH + 61  # 10:16:01
    t.token.tick(1)
    assert len(t.reads) == 2
    t.clock.t = NOW_EPOCH + 90
    t.token.tick(1)
    assert len(t.reads) == 2
    t.clock.t = NOW_EPOCH + 121
    t.token.tick(1)
    assert len(t.reads) == 3


def test_same_snapshot_keeps_the_token():
    t = _Token()
    t.token.tick(1)
    t.clock.t = NOW_EPOCH + 61
    assert t.token.tick(1) is False
    assert len(t.published) == 1


def test_changed_snapshot_publishes_a_new_token():
    t = _Token()
    t.token.tick(1)
    t.snapshot = ('b',)
    t.clock.t = NOW_EPOCH + 61
    assert t.token.tick(1) is True
    assert t.published == [str(NOW_EPOCH + 30), str(NOW_EPOCH + 61)]


def test_generation_change_publishes_at_once_without_waiting_a_minute():
    t = _Token()
    t.token.tick(1)
    t.clock.t = NOW_EPOCH + 40
    assert t.token.tick(2) is True
    assert t.published[-1] == str(NOW_EPOCH + 40)


def test_tokens_strictly_increase_within_one_second():
    t = _Token()
    t.token.tick(1)
    t.token.tick(2)
    t.token.tick(3)
    assert t.published == [str(NOW_EPOCH + 30), str(NOW_EPOCH + 31), str(NOW_EPOCH + 32)]


def test_starts_above_a_token_left_by_an_earlier_service_run():
    t = _Token(last_token=str(NOW_EPOCH + 500))
    t.token.tick(1)
    assert t.published == [str(NOW_EPOCH + 501)]


def test_ignores_a_garbage_last_token():
    t = _Token(last_token='')
    t.token.tick(1)
    assert t.published == [str(NOW_EPOCH + 30)]


def test_failed_read_retries_at_the_next_minute_not_every_tick():
    t = _Token()
    t.snapshot = RuntimeError('db locked')
    with pytest.raises(RuntimeError):
        t.token.tick(1)
    t.clock.t = NOW_EPOCH + 31
    assert t.token.tick(1) is False
    assert len(t.reads) == 1
    t.snapshot = ('a',)
    t.clock.t = NOW_EPOCH + 61
    assert t.token.tick(1) is True
    assert len(t.reads) == 2


# -- snapshot over the database ---------------------------------------------------

def _conn(tmp_path):
    return db.open_db(str(tmp_path / 'kodimate.db'))


def _provider(conn):
    return conn.execute(
        "INSERT INTO provider (kind, name, enabled, sort_order) VALUES ('m3u', 'P', 1, 0)").lastrowid


def _channel(conn, pid, key, position, epg=None):
    return conn.execute(
        "INSERT INTO channel (provider_id, channel_key, name, normalised_name, stream_url, position, "
        "epg_channel_id) VALUES (?, ?, ?, ?, 'http://x', ?, ?)",
        (pid, key, key, key, position, epg)).lastrowid


def _override(conn, pid, key, favourite=0, order=None, hidden=0):
    conn.execute(
        "INSERT OR REPLACE INTO channel_override (provider_id, channel_key, hidden, favourite, "
        "favourite_order) VALUES (?, ?, ?, ?, ?)", (pid, key, hidden, favourite, order))


def _programme(conn, pid, xmltv_id, start, end, title='Show'):
    row = conn.execute("SELECT id FROM epg_source WHERE provider_id = ?", (pid,)).fetchone()
    source_id = row[0] if row else conn.execute(
        "INSERT INTO epg_source (provider_id, url) VALUES (?, 'http://epg')", (pid,)).lastrowid
    conn.execute(
        "INSERT INTO programme (epg_source_id, xmltv_channel_id, start, end, title) "
        "VALUES (?, ?, ?, ?, ?)", (source_id, xmltv_id, start, end, title))


@pytest.fixture
def conn(tmp_path):
    connection = _conn(tmp_path)
    yield connection
    connection.close()


def test_snapshot_lists_favourites_in_order_and_on_now_with_airing_starts(conn):
    pid = _provider(conn)
    fav_epg = _channel(conn, pid, 'fe', 1, epg='fe.au')
    fav_none = _channel(conn, pid, 'fn', 2)
    other = _channel(conn, pid, 'ot', 3, epg='ot.au')
    _override(conn, pid, 'fn', favourite=1, order=0)
    _override(conn, pid, 'fe', favourite=1, order=1)
    _programme(conn, pid, 'fe.au', '2026-11-06T10:00:00Z', '2026-11-06T10:30:00Z')
    _programme(conn, pid, 'ot.au', '2026-11-06T09:00:00Z', '2026-11-06T11:00:00Z')

    assert widget_token.snapshot(conn, NOW) == (
        ((fav_none, None), (fav_epg, '2026-11-06T10:00:00Z')),
        ((fav_epg, '2026-11-06T10:00:00Z'), (other, '2026-11-06T09:00:00Z')),
        (),
    )


def test_snapshot_changes_when_a_programme_boundary_passes(conn):
    pid = _provider(conn)
    _channel(conn, pid, 'a', 1, epg='a.au')
    _override(conn, pid, 'a', favourite=1, order=0)
    _programme(conn, pid, 'a.au', '2026-11-06T10:00:00Z', '2026-11-06T10:30:00Z')
    _programme(conn, pid, 'a.au', '2026-11-06T10:30:00Z', '2026-11-06T11:00:00Z')

    before = widget_token.snapshot(conn, datetime(2026, 11, 6, 10, 29, 1))
    after = widget_token.snapshot(conn, datetime(2026, 11, 6, 10, 30, 1))
    assert before != after
    assert widget_token.snapshot(conn, datetime(2026, 11, 6, 10, 31, 1)) == after


def test_snapshot_changes_when_a_favourite_programme_ends_with_nothing_after(conn):
    pid = _provider(conn)
    _channel(conn, pid, 'a', 1, epg='a.au')
    _override(conn, pid, 'a', favourite=1, order=0)
    _programme(conn, pid, 'a.au', '2026-11-06T10:00:00Z', '2026-11-06T10:30:00Z')

    assert (widget_token.snapshot(conn, datetime(2026, 11, 6, 10, 29, 1))
            != widget_token.snapshot(conn, datetime(2026, 11, 6, 10, 30, 1)))


def test_snapshot_changes_when_favourites_change_or_a_channel_is_hidden(conn):
    pid = _provider(conn)
    _channel(conn, pid, 'a', 1)
    _channel(conn, pid, 'b', 2, epg='b.au')
    _programme(conn, pid, 'b.au', '2026-11-06T10:00:00Z', '2026-11-06T11:00:00Z')
    first = widget_token.snapshot(conn, NOW)

    _override(conn, pid, 'a', favourite=1, order=0)
    favourited = widget_token.snapshot(conn, NOW)
    assert favourited != first

    _override(conn, pid, 'b', hidden=1)
    assert widget_token.snapshot(conn, NOW) != favourited


def test_snapshot_changes_when_a_channel_is_played(conn):
    pid = _provider(conn)
    a = _channel(conn, pid, 'a', 1)
    b = _channel(conn, pid, 'b', 2)
    history.record_played(conn, pid, 'a', '2026-11-06T10:00:00Z')
    assert widget_token.snapshot(conn, NOW)[2] == ((a, None),)

    history.record_played(conn, pid, 'b', '2026-11-06T10:10:00Z')
    assert widget_token.snapshot(conn, NOW)[2] == ((b, None), (a, None))


def test_snapshot_ignores_channels_in_no_widget(conn):
    pid = _provider(conn)
    _channel(conn, pid, 'a', 1, epg='a.au')
    empty = widget_token.snapshot(conn, NOW)
    # A Programme for a Channel that is neither a Favourite nor airing now.
    _programme(conn, pid, 'a.au', '2026-11-06T12:00:00Z', '2026-11-06T13:00:00Z')
    assert widget_token.snapshot(conn, NOW) == empty == ((), (), ())


# -- service wiring ---------------------------------------------------------------

def _service():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    spec = importlib.util.spec_from_file_location('service', os.path.join(root, 'service.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Window(object):
    def __init__(self, props=None):
        self.props = dict(props or {})

    def getProperty(self, key):
        return self.props.get(key, '')

    def setProperty(self, key, value):
        self.props[key] = value


def test_service_publishes_the_token_on_window_10000_property_kodimate_widgets(conn):
    window = _Window()
    token = _service()._widget_token(conn, window, clock=_Clock(NOW_EPOCH))
    token.tick(1)
    assert window.props == {'kodimate.widgets': str(NOW_EPOCH)}


def test_service_continues_from_the_property_an_earlier_run_left(conn):
    window = _Window({'kodimate.widgets': str(NOW_EPOCH + 9)})
    token = _service()._widget_token(conn, window, clock=_Clock(NOW_EPOCH))
    token.tick(1)
    assert window.props['kodimate.widgets'] == str(NOW_EPOCH + 10)
