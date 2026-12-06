import os
import re
import struct
import zlib
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

import pytest

from kodimate import autoplay, catchup, channels, db, guide, ipc, providers, urls
from kodimate.windows import guide as win_guide
from kodimate.windows.guide import GuideWindow, CHANNEL_LIST_ID
import xbmc
import xbmcaddon
import xbmcgui

_SKIN_XML = os.path.join(
    os.path.dirname(__file__), '..', 'resources', 'skins', 'Main', '1080i', 'script-kodimate-guide.xml',
)


class FakeScheduler(object):
    def __init__(self):
        self._pending = []
        self._now = 0

    def __call__(self, delay_seconds, fn):
        entry = {'due': self._now + delay_seconds, 'fn': fn, 'cancelled': False}
        self._pending.append(entry)
        return _Handle(entry)

    def advance(self, seconds):
        self._now += seconds
        due = [e for e in self._pending if not e['cancelled'] and e['due'] <= self._now]
        self._pending = [e for e in self._pending if e not in due]
        for entry in due:
            entry['fn']()

    def pending_count(self):
        return len([e for e in self._pending if not e['cancelled']])


class _Handle(object):
    def __init__(self, entry):
        self._entry = entry

    def cancel(self):
        self._entry['cancelled'] = True


class _FakeDatetime(datetime):
    _now = None

    @classmethod
    def utcnow(cls):
        return cls._now


def _window_with_scheduler(conn):
    window = GuideWindow('script-kodimate-guide.xml', '/addon', 'Main', '1080i', conn=conn)
    window.scheduler = FakeScheduler()
    window.onInit()
    return window


@pytest.fixture(autouse=True)
def _clear_db_generation():
    xbmcgui._window_properties.pop(10000, None)
    yield
    xbmcgui._window_properties.pop(10000, None)


def _bump_generation(value):
    xbmcgui.Window(10000).setProperty('script.kodimate.db_generation', str(value))


def _notify_refreshed(window):
    window._watcher.onNotification('script.kodimate', 'Other.refreshed', '{}')


def _conn(tmp_path):
    return db.open_db(str(tmp_path / "kodimate.db"))


def _provider(conn, name="P1"):
    return conn.execute(
        "INSERT INTO provider (kind, name, enabled, sort_order) VALUES ('m3u', ?, 1, 0)", (name,)
    ).lastrowid


def _channel(conn, provider_id, channel_key, name, position, epg_channel_id=None,
             stream_url='http://x/live/u/p/1.ts'):
    cursor = conn.execute(
        "INSERT INTO channel (provider_id, channel_key, name, normalised_name, stream_url, "
        "position, epg_channel_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (provider_id, channel_key, name, name.lower(), stream_url, position, epg_channel_id),
    )
    return cursor.lastrowid


def _epg_source(conn, provider_id):
    return conn.execute(
        "INSERT INTO epg_source (provider_id, url) VALUES (?, 'http://epg')", (provider_id,)
    ).lastrowid


def _programme(conn, epg_source_id, xmltv_channel_id, start, end, title, description=None):
    conn.execute(
        "INSERT INTO programme (epg_source_id, xmltv_channel_id, start, end, title, description) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (epg_source_id, xmltv_channel_id, start, end, title, description),
    )


def _window(conn):
    window = GuideWindow('script-kodimate-guide.xml', '/addon', 'Main', '1080i', conn=conn)
    window.onInit()
    return window


def test_header_shows_local_time_not_utc(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)

        class _LocalGuideWindow(GuideWindow):
            _tz = timezone(timedelta(hours=9, minutes=30))

        window = _LocalGuideWindow('script-kodimate-guide.xml', '/addon', 'Main', '1080i', conn=conn)
        window.onInit()
        expected = guide.utc_to_local(window._viewport_start, tz=window._tz)
        assert window.getProperty('guide_header0') == expected.strftime('%H:%M')
    finally:
        conn.close()


def test_guide_shows_channels_in_native_list(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        _channel(conn, pid, "b", "Beta", 1)
        window = _window(conn)
        labels = [item.getLabel() for item in window.getControl(CHANNEL_LIST_ID)._items]
        assert labels == ["Alpha", "Beta"]
    finally:
        conn.close()


def test_channel_with_no_programmes_shows_no_information_cell(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)
        cells = window._row_cells[0]
        assert len(cells) == 1
        assert cells[0]['title'] == 'String 32083'
    finally:
        conn.close()


def test_cell_proportional_to_duration(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        cid = _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        eid = _epg_source(conn, pid)
        window = _window(conn)
        viewport_start = window._viewport_start
        _programme(conn, eid, "x1", guide.format_iso(viewport_start),
                   guide.format_iso(viewport_start + timedelta(hours=1)), "Show A")
        window._load_programmes()
        window._relayout()
        cells = window._row_cells[0]
        assert cells[0]['title'] == 'Show A'
        assert cells[0]['width'] == _third_of_grid(win_guide._GRID_WIDTH)
        # The remaining two-thirds of the viewport is a filler cell.
        assert cells[1]['filler'] is True
    finally:
        conn.close()


def _third_of_grid(grid_width):
    # 1-hour cell out of a 3-hour viewport is one third of the grid.
    return int(round(grid_width / 3.0))


def test_empty_row_shows_next_programme_hint(tmp_path, monkeypatch):
    # Issue #62: a channel with no Programme anywhere in the 3-hour
    # viewport gets a spanning filler that reads "No Event Scheduled" plus
    # a "Next: ..." hint for the first later Programme, instead of the
    # plain "No information" filler.
    #
    # The clock is frozen (rather than using the real wall clock) so the
    # expected "Later Show (String 32130 HH:MM)" label doesn't drift with
    # the time of day the test happens to run.
    monkeypatch.setattr(win_guide, 'datetime', _FakeDatetime)
    _FakeDatetime._now = datetime(2026, 1, 5, 12, 0)
    # strings.po's real "Next: %s" (the fake's own strings carry no '%s').
    original = xbmcaddon.Addon.getLocalizedString
    monkeypatch.setattr(xbmcaddon.Addon, 'getLocalizedString',
                        lambda self, i: 'Next: %s' if i == 32140 else original(self, i))
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        cid = _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        eid = _epg_source(conn, pid)
        window = _window(conn)
        viewport_start = window._viewport_start
        programme_start = viewport_start + timedelta(hours=5)
        _programme(conn, eid, "x1", guide.format_iso(programme_start),
                   guide.format_iso(viewport_start + timedelta(hours=6)), "Later Show")
        window._load_programmes()
        window._relayout()

        cells = window._row_cells[0]
        assert len(cells) == 1
        assert cells[0]['filler'] is True
        assert cells[0]['title'] == 'String 32139'
        assert 'Later Show' in cells[0]['secondary']
        # The expected hint is computed the same way the window builds it,
        # so the assertion stays correct regardless of the machine's
        # timezone.
        expected_hint = guide.next_programme_hint(
            [{'start': programme_start, 'title': 'Later Show'}],
            guide.viewport_end(viewport_start), _FakeDatetime._now, 'String 32130', tz=window._tz,
        )
        assert cells[0]['secondary'] == 'Next: ' + expected_hint

        _no_event_image, no_event_label, no_event_desc = window._pool[0][0]
        assert no_event_label.getLabel() == '[COLOR FFFFFFFF]String 32139[/COLOR]'
        assert 'Later Show' in no_event_desc.getLabel()
    finally:
        conn.close()


def test_channel_with_only_past_programme_shows_no_information_not_stale_hint(tmp_path):
    # A channel with a matched EPG source whose only Programme row ended
    # before the viewport (nothing upcoming) must still fall back to the
    # plain "No information" filler, proving next_programme_starts's own
    # start >= after_iso filter -- not just the absence of any programme
    # row at all -- is what keeps a past show from being mistaken for a
    # "Next: ..." hint.
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        cid = _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        eid = _epg_source(conn, pid)
        window = _window(conn)
        viewport_start = window._viewport_start
        _programme(conn, eid, "x1", guide.format_iso(viewport_start - timedelta(hours=2)),
                   guide.format_iso(viewport_start - timedelta(hours=1)), "Earlier Show")
        window._load_programmes()
        window._relayout()

        assert window._next_by_channel[cid] is None
        cells = window._row_cells[0]
        assert len(cells) == 1
        assert cells[0]['title'] == 'String 32083'
    finally:
        conn.close()


def test_left_right_move_cursor_between_programmes(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        eid = _epg_source(conn, pid)
        window = _window(conn)
        viewport_start = window._viewport_start
        _programme(conn, eid, "x1", guide.format_iso(viewport_start),
                   guide.format_iso(viewport_start + timedelta(hours=1)), "Show A")
        _programme(conn, eid, "x1", guide.format_iso(viewport_start + timedelta(hours=1)),
                   guide.format_iso(viewport_start + timedelta(hours=2)), "Show B")
        window._load_programmes()
        window._relayout()

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))  # column -> grid, cell 0
        assert window._zone == 'grid'
        assert window._cursor_time == viewport_start

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))
        assert window._cursor_time == viewport_start + timedelta(hours=1)

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))
        assert window._cursor_time == viewport_start
    finally:
        conn.close()


def test_left_from_leftmost_cell_scrolls_viewport_one_slot(tmp_path):
    # Bug fix: Left/Right must always move (scrolling the viewport by one
    # slot at the cell edge) rather than doing nothing just because there
    # happens to be no earlier programme in the data. (issue #46 follow-up:
    # Left in the grid zone always moves the cursor/scrolls time -- the
    # grid<->column edge is Back, not Left; see test_back_from_grid_moves_to_column.)
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        eid = _epg_source(conn, pid)
        window = _window(conn)
        viewport_start = window._viewport_start
        _programme(conn, eid, "x1", guide.format_iso(viewport_start),
                   guide.format_iso(viewport_start + timedelta(hours=1)), "Show A")
        window._load_programmes()
        window._relayout()
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))  # column -> grid, cell 0

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))

        assert window._zone == 'grid'
        assert window._viewport_start == viewport_start - timedelta(minutes=30)
        assert window._cursor_time == window._viewport_start
    finally:
        conn.close()


def test_up_down_keeps_time_position_across_channels(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        _channel(conn, pid, "b", "Beta", 1, epg_channel_id="x2")
        eid = _epg_source(conn, pid)
        window = _window(conn)
        viewport_start = window._viewport_start
        _programme(conn, eid, "x1", guide.format_iso(viewport_start),
                   guide.format_iso(viewport_start + timedelta(hours=1)), "A Show")
        _programme(conn, eid, "x2", guide.format_iso(viewport_start),
                   guide.format_iso(viewport_start + timedelta(hours=1, minutes=30)), "B Show")
        window._load_programmes()
        window._relayout()

        list_control = window.getControl(CHANNEL_LIST_ID)
        list_control.selectItem(1)
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_DOWN))

        # Cursor time position (viewport_start) is preserved across the
        # move; on Beta's row that time falls inside "B Show".
        assert window._cursor_time == viewport_start
        row_index = 1 - window._top_row
        cells = window._row_cells[row_index]
        cursor_cell = next(c for c in cells if c['start'] <= window._cursor_time < c['end'])
        assert cursor_cell['title'] == 'B Show'
    finally:
        conn.close()


def test_down_over_long_past_starting_programme_does_not_move_viewport(tmp_path):
    # Regression for bug 1: Alpha's current programme started hours before
    # the viewport; Down to Beta must not carry that old start time or
    # scroll the viewport.
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        _channel(conn, pid, "b", "Beta", 1, epg_channel_id="x2")
        eid = _epg_source(conn, pid)
        window = _window(conn)
        viewport_start = window._viewport_start
        _programme(conn, eid, "x1", guide.format_iso(viewport_start - timedelta(hours=5)),
                   guide.format_iso(viewport_start + timedelta(hours=1)), "Old Movie")
        _programme(conn, eid, "x2", guide.format_iso(viewport_start),
                   guide.format_iso(viewport_start + timedelta(hours=1)), "B Show")
        window._load_programmes()
        window._relayout()

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_DOWN))

        assert window._viewport_start == viewport_start
        assert window._cursor_time == viewport_start
        row_index = 1 - window._top_row
        cells = window._row_cells[row_index]
        cursor_cell = next(c for c in cells if c['start'] <= window._cursor_time < c['end'])
        assert cursor_cell['title'] == 'B Show'
    finally:
        conn.close()


def test_left_onto_several_hour_programme_scrolls_one_slot(tmp_path):
    # Regression for bug 2: Left onto an off-screen multi-hour programme
    # must scroll by one 30-minute slot, not snap to the programme's start.
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        eid = _epg_source(conn, pid)
        window = _window(conn)
        t0 = window._viewport_start
        _programme(conn, eid, "x1", guide.format_iso(t0 - timedelta(hours=4)),
                   guide.format_iso(t0), "Long Movie")
        _programme(conn, eid, "x1", guide.format_iso(t0), guide.format_iso(t0 + timedelta(hours=1)),
                   "Current")
        window._load_programmes()
        window._relayout()
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))  # column -> grid, cell 0

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))

        assert window._viewport_start == t0 - timedelta(minutes=30)
        assert window._cursor_time == window._viewport_start
    finally:
        conn.close()


def test_next_item_and_prev_item_skip_twelve_hours(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)
        t0 = window._viewport_start

        window.onAction(xbmcgui.Action(win_guide._ACTION_NEXT_ITEM))
        assert window._viewport_start == t0 + timedelta(hours=guide.SKIP_HOURS)

        window.onAction(xbmcgui.Action(win_guide._ACTION_PREV_ITEM))
        assert window._viewport_start == t0
    finally:
        conn.close()


def test_skip_clamps_at_ceiling(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)
        now = datetime.utcnow()
        _, ceiling = window._clamp_bounds(now)

        for _ in range(40):  # far more than enough to hit the ceiling
            window.onAction(xbmcgui.Action(win_guide._ACTION_NEXT_ITEM))

        assert window._viewport_start <= ceiling
    finally:
        conn.close()


def test_remote_0_jumps_to_now(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)
        window.onAction(xbmcgui.Action(win_guide._ACTION_NEXT_ITEM))

        window.onAction(xbmcgui.Action(win_guide._ACTION_REMOTE_0))

        assert window._viewport_start == guide.round_down_30_local(window._cursor_time, window._tz)
    finally:
        conn.close()


def test_page_up_page_down_route_into_vertical_move(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        _channel(conn, pid, "b", "Beta", 1)
        window = _window(conn)

        list_control = window.getControl(CHANNEL_LIST_ID)
        list_control.selectItem(1)
        window.onAction(xbmcgui.Action(win_guide._ACTION_PAGE_DOWN))

        assert window._last_selected == 1
    finally:
        conn.close()


def test_past_cell_is_dimmed_but_cursor_cell_is_not(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        eid = _epg_source(conn, pid)
        window = _window(conn)
        t0 = window._viewport_start
        now_snapshot = datetime.utcnow()
        _programme(conn, eid, "x1", guide.format_iso(t0), guide.format_iso(now_snapshot), "Past Show")
        _programme(conn, eid, "x1", guide.format_iso(now_snapshot),
                   guide.format_iso(t0 + timedelta(hours=2)), "Current Show")
        window._load_programmes()
        # Put the travel axis on "Current Show" so "Past Show" is dimmed
        # without being the cursor cell.
        window._cursor_time = now_snapshot
        window._zone = 'grid'
        window._relayout()

        past_image, past_label, past_desc = window._pool[0][0]
        current_image, current_label, current_desc = window._pool[0][1]
        assert past_label.getLabel() == '[COLOR FF808080]Past Show[/COLOR]'
        assert current_label.getLabel() == '[COLOR FFFFFFFF]Current Show[/COLOR]'
        past_range = guide.cell_time_range({'start': t0, 'end': now_snapshot, 'filler': False}, window._tz)
        current_range = guide.cell_time_range(
            {'start': now_snapshot, 'end': t0 + timedelta(hours=2), 'filler': False}, window._tz,
        )
        assert past_desc.getLabel() == '[COLOR FF606060]%s[/COLOR]' % past_range
        assert current_desc.getLabel() == '[COLOR FFFFFFFF]%s[/COLOR]' % current_range
    finally:
        conn.close()


def test_cell_shows_time_range_below_title_with_colour_by_state(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        eid = _epg_source(conn, pid)
        window = _window(conn)
        t0 = window._viewport_start
        now_snapshot = datetime.utcnow()
        _programme(conn, eid, "x1", guide.format_iso(t0), guide.format_iso(now_snapshot), "Past Show",
                   description="About the past show")
        _programme(conn, eid, "x1", guide.format_iso(now_snapshot),
                   guide.format_iso(t0 + timedelta(hours=2)), "Current Show",
                   description="About the current show")
        window._load_programmes()
        window._cursor_time = now_snapshot
        window._zone = 'grid'
        window._relayout()

        _past_image, _past_label, past_desc = window._pool[0][0]
        _current_image, _current_label, current_desc = window._pool[0][1]
        past_range = guide.cell_time_range({'start': t0, 'end': now_snapshot, 'filler': False}, window._tz)
        current_range = guide.cell_time_range(
            {'start': now_snapshot, 'end': t0 + timedelta(hours=2), 'filler': False}, window._tz,
        )
        assert past_desc.getLabel() == '[COLOR FF606060]%s[/COLOR]' % past_range
        assert current_desc.getLabel() == '[COLOR FFFFFFFF]%s[/COLOR]' % current_range
    finally:
        conn.close()


def test_filler_cell_description_is_empty(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        window = _window(conn)
        window._load_programmes()
        window._relayout()

        _no_info_image, _no_info_label, no_info_desc = window._pool[0][0]
        assert no_info_desc.getLabel() == ''
    finally:
        conn.close()


def test_no_information_cell_is_never_dimmed(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        window = _window(conn)
        # No programmes at all -> the whole (past-and-future) viewport
        # renders as a single "No information" cell that must not dim.
        window._load_programmes()
        window._relayout()

        no_info_image, no_info_label, _no_info_desc = window._pool[0][0]
        assert 'FF808080' not in no_info_label.getLabel()
    finally:
        conn.close()


def test_relayout_highlights_filler_cell_when_axis_falls_in_a_former_gap(tmp_path):
    # Gaps between programmes are now filled with "No information" filler
    # cells, so a cursor_time between A and B lands exactly on the filler
    # cell it falls in, not (via a nearest-cell fallback) on B.
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        eid = _epg_source(conn, pid)
        window = _window(conn)
        t0 = window._viewport_start
        _programme(conn, eid, "x1", guide.format_iso(t0), guide.format_iso(t0 + timedelta(minutes=30)), "A")
        _programme(conn, eid, "x1", guide.format_iso(t0 + timedelta(hours=1)),
                   guide.format_iso(t0 + timedelta(hours=2)), "B")
        window._load_programmes()
        # 50 minutes in: inside the filler gap between A's end (30m) and
        # B's start (1h).
        window._cursor_time = t0 + timedelta(minutes=50)
        window._zone = 'grid'
        window._relayout()

        cells = window._row_cells[0]
        gap_cell = next(c for c in cells if c['filler'])
        assert gap_cell['start'] == t0 + timedelta(minutes=30)
        assert gap_cell['end'] == t0 + timedelta(hours=1)
        _gap_image, gap_label, _gap_desc = window._pool[0][gap_cell['pool_index']]
        assert gap_label.getLabel() == '[COLOR FFFFFFFF]%s[/COLOR]' % window._no_info_title
    finally:
        conn.close()


def test_swap_cursor_cell_restores_past_color_not_plain_text_color(tmp_path):
    # Review fix 2: the cheap Left/Right swap path must restore the old
    # cursor cell to the dimmed past color when it has since ended, not
    # the plain future/present text color.
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        eid = _epg_source(conn, pid)
        window = _window(conn)
        t0 = window._viewport_start
        now_snapshot = datetime.utcnow()
        _programme(conn, eid, "x1", guide.format_iso(t0), guide.format_iso(now_snapshot), "Past Show")
        _programme(conn, eid, "x1", guide.format_iso(now_snapshot),
                   guide.format_iso(t0 + timedelta(hours=2)), "Current Show")
        window._load_programmes()
        window._relayout()
        window._zone = 'grid'

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))

        past_cell = next(c for c in window._row_cells[0] if c['title'] == 'Past Show')
        _past_image, past_label, _past_desc = window._pool[0][past_cell['pool_index']]
        assert past_label.getLabel() == '[COLOR FF808080]Past Show[/COLOR]'
    finally:
        conn.close()


def test_swap_cursor_row_restores_past_color_not_plain_text_color(tmp_path):
    # Review fix 2, other swap path: Down away from a now-past cell must
    # restore it to the dimmed past color, not the plain text color.
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        _channel(conn, pid, "b", "Beta", 1, epg_channel_id="x2")
        eid = _epg_source(conn, pid)
        window = _window(conn)
        t0 = window._viewport_start
        now_snapshot = datetime.utcnow()
        _programme(conn, eid, "x1", guide.format_iso(t0), guide.format_iso(now_snapshot), "Past Show")
        _programme(conn, eid, "x2", guide.format_iso(t0), guide.format_iso(t0 + timedelta(hours=1)), "B Show")
        window._load_programmes()
        window._relayout()

        list_control = window.getControl(CHANNEL_LIST_ID)
        list_control.selectItem(1)
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_DOWN))

        past_cell = next(c for c in window._row_cells[0] if c['title'] == 'Past Show')
        _past_image, past_label, _past_desc = window._pool[0][past_cell['pool_index']]
        assert past_label.getLabel() == '[COLOR FF808080]Past Show[/COLOR]'
    finally:
        conn.close()


def test_right_on_empty_row_scrolls_viewport_and_lands_on_right_edge_filler(tmp_path):
    # Bug fix: Right on a row with no programmes ("No information") must
    # still scroll the viewport, landing on the filler cell that now
    # covers the newly-revealed right edge, not do nothing. The whole row
    # is one filler cell, so its 'start' is the new viewport_start.
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        window = _window(conn)
        t0 = window._viewport_start
        window._load_programmes()
        window._relayout()

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))  # column -> grid, on the row's only cell
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))

        assert window._viewport_start == t0 + timedelta(minutes=30)
        assert window._cursor_time == window._viewport_start
        cell = window._find_cell(window._focused_row_index(), window._cursor_time)
        assert cell['filler'] is True
        assert cell['start'] == window._viewport_start
        assert cell['end'] == guide.viewport_end(window._viewport_start)
    finally:
        conn.close()


def test_left_on_empty_row_scrolls_viewport_back_one_slot(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        window = _window(conn)
        t0 = window._viewport_start
        window._load_programmes()
        window._relayout()
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))  # column -> grid, on the row's only cell

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))

        assert window._viewport_start == t0 - timedelta(minutes=30)
        assert window._cursor_time == window._viewport_start
    finally:
        conn.close()


def test_right_from_programme_into_gap_then_into_next_programme(tmp_path):
    # Right from a real programme first lands on the filler gap after it,
    # then a second Right lands on the following programme.
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        eid = _epg_source(conn, pid)
        window = _window(conn)
        t0 = window._viewport_start
        _programme(conn, eid, "x1", guide.format_iso(t0), guide.format_iso(t0 + timedelta(minutes=30)), "A")
        _programme(conn, eid, "x1", guide.format_iso(t0 + timedelta(hours=1)),
                   guide.format_iso(t0 + timedelta(hours=2)), "B")
        window._load_programmes()
        window._relayout()

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))  # column -> grid, cell 0 ('A')
        assert window._cursor_time == t0

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))
        assert window._cursor_time == t0 + timedelta(minutes=30)
        cell = window._find_cell(window._focused_row_index(), window._cursor_time)
        assert cell['filler'] is True

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))
        assert window._cursor_time == t0 + timedelta(hours=1)
        cell = window._find_cell(window._focused_row_index(), window._cursor_time)
        assert cell['title'] == 'B'
    finally:
        conn.close()


def test_left_at_retention_floor_off_screen_target_is_a_no_op(tmp_path):
    # A clamped scroll that lands exactly back on the current viewport_start
    # (Left at the retention floor) must not relayout: nothing moved, so
    # programmes should not be reloaded and the grid should not rebuild.
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        window = _window(conn)
        floor, _ceiling = window._clamp_bounds(datetime.utcnow())
        channel_id = window._channel_rows[0]['id']
        window._viewport_start = floor
        window._cursor_time = floor
        window._programmes_by_channel = {
            channel_id: [
                {'start': floor - timedelta(hours=1), 'end': floor, 'title': 'Prev Show'},
                {'start': floor, 'end': floor + timedelta(hours=1), 'title': 'Current Show'},
            ]
        }
        window._load_programmes = lambda: None  # keep the seeded data
        window._zone = 'grid'
        window._relayout()

        load_calls = []
        window._load_programmes = lambda: load_calls.append(1)
        relayout_calls = []
        window._relayout = lambda: relayout_calls.append(1)

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))

        assert window._viewport_start == floor
        assert window._cursor_time == floor
        assert load_calls == []
        assert relayout_calls == []
    finally:
        conn.close()


def test_back_closes_window(tmp_path):
    # Back from the column opens the Groups list, Back there returns to the
    # Channel panel's channel rows, and Back on those closes (issue #88).
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)
        closed = []
        window.close = lambda: closed.append(True)
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))
        assert closed == []
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))
        assert closed == [True]
    finally:
        conn.close()


def test_ok_on_cell_is_a_no_op(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)
        window.onClick(CHANNEL_LIST_ID)  # must not raise
    finally:
        conn.close()


def test_pool_overflow_logs_warning(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        eid = _epg_source(conn, pid)
        window = _window(conn)
        viewport_start = window._viewport_start
        # 30 back-to-back 6-minute programmes fill the whole 180-minute
        # viewport, exceeding the 28-column pool.
        for i in range(30):
            start = viewport_start + timedelta(minutes=6 * i)
            end = start + timedelta(minutes=6)
            _programme(conn, eid, "x1", guide.format_iso(start), guide.format_iso(end),
                       "Show %d" % i)
        xbmc.log_calls[:] = []
        window._load_programmes()
        window._relayout()
        assert any(
            "pool exhausted" in msg and level == xbmc.LOGWARNING
            for msg, level in xbmc.log_calls
        )
    finally:
        conn.close()


def test_horizontal_viewport_jump_is_instant_and_clips_edge_cell(tmp_path):
    # User feedback: horizontal scrolling (Left/Right) must be instant, no
    # slide or fade animation. A programme starting before the new
    # viewport must also clip to the grid's left edge (x=0) rather than
    # spill off-screen.
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        eid = _epg_source(conn, pid)
        window = _window(conn)
        t0 = window._viewport_start
        _programme(conn, eid, "x1", guide.format_iso(t0 - timedelta(minutes=90)),
                   guide.format_iso(t0), "Before")
        _programme(conn, eid, "x1", guide.format_iso(t0), guide.format_iso(t0 + timedelta(hours=1)),
                   "Current")
        window._load_programmes()
        window._relayout()
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))  # column -> grid, cell 0

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))

        assert window._viewport_start == t0 - timedelta(minutes=30)
        edge_cell = window._row_cells[0][0]
        assert edge_cell['title'] == 'Before'
        assert edge_cell['x'] == 0
        edge_image, edge_label, _edge_desc = window._pool[0][0]
        assert edge_image._animations == []
        assert edge_label._animations == []
    finally:
        conn.close()


def test_vertical_row_scroll_is_instant(tmp_path):
    # User feedback: the vertical row-scroll slide/fade "felt like rubber
    # banding" -- Up/Down that changes the list's top row must now be
    # instant too, attaching no animation, matching horizontal scrolling.
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        for i in range(win_guide._VISIBLE_ROWS + 1):
            _channel(conn, pid, "c%d" % i, "Chan %d" % i, i)
        window = _window(conn)
        list_control = window.getControl(CHANNEL_LIST_ID)
        list_control.selectItem(win_guide._VISIBLE_ROWS)

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_DOWN))

        assert window._top_row == 1
        for row_pool in window._pool:
            for image, label, desc_label in row_pool:
                assert image._animations == []
                assert label._animations == []
                assert desc_label._animations == []
    finally:
        conn.close()


def test_in_viewport_cursor_move_does_not_touch_animations(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        eid = _epg_source(conn, pid)
        window = _window(conn)
        viewport_start = window._viewport_start
        _programme(conn, eid, "x1", guide.format_iso(viewport_start),
                   guide.format_iso(viewport_start + timedelta(hours=1)), "Show A")
        _programme(conn, eid, "x1", guide.format_iso(viewport_start + timedelta(hours=1)),
                   guide.format_iso(viewport_start + timedelta(hours=2)), "Show B")
        window._load_programmes()
        window._relayout()

        image_a, _label_a, _desc_a = window._pool[0][0]
        image_b, _label_b, _desc_b = window._pool[0][1]
        image_a._animations = ['sentinel']
        image_b._animations = ['sentinel']

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))

        assert image_a._animations == ['sentinel']
        assert image_b._animations == ['sentinel']
    finally:
        conn.close()


# -- catch-up glyph/greying (issue #28) ------------------------------------

def test_playable_past_cell_has_no_glyph_and_is_not_greyed(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        cid = _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        conn.execute("UPDATE channel SET catchup_days = 3 WHERE id = ?", (cid,))
        eid = _epg_source(conn, pid)
        window = _window(conn)
        t0 = window._viewport_start
        now_snapshot = datetime.utcnow()
        _programme(conn, eid, "x1", guide.format_iso(t0), guide.format_iso(now_snapshot), "Past Show")
        _programme(conn, eid, "x1", guide.format_iso(now_snapshot),
                   guide.format_iso(t0 + timedelta(hours=2)), "Current Show")
        window._load_programmes()
        window._cursor_time = now_snapshot  # cursor on "Current Show", not the past cell
        window._relayout()

        past_label = window._pool[0][0][1]
        assert past_label.getLabel() == '[COLOR FFFFFFFF]Past Show[/COLOR]'
    finally:
        conn.close()


def test_channel_list_item_catchup_property_reflects_catchup_days(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        cid = _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        _channel(conn, pid, "b", "Beta", 1, epg_channel_id="x2")
        conn.execute("UPDATE channel SET catchup_days = 3 WHERE id = ?", (cid,))
        window = _window(conn)

        items = window.getControl(CHANNEL_LIST_ID)._items
        assert items[0].getProperty('catchup') == '1'
        assert items[1].getProperty('catchup') == '0'
    finally:
        conn.close()


def test_channel_list_item_carries_logo_property(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        cid = _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        _channel(conn, pid, "b", "Beta", 1, epg_channel_id="x2")
        conn.execute("UPDATE channel SET logo_url = ? WHERE id = ?", ("http://x/alpha.png", cid))
        window = _window(conn)

        items = window.getControl(CHANNEL_LIST_ID)._items
        assert items[0].getProperty('logo') == 'http://x/alpha.png'
        assert items[1].getProperty('logo') == ''
    finally:
        conn.close()


def test_channel_list_item_carries_initials_property(tmp_path):
    conn = _conn(tmp_path)
    try:
        _provider_id = _provider(conn)
        _channel(conn, _provider_id, "a", "Alpha", 0, epg_channel_id="x1")
        window = _window(conn)

        column_item = window.getControl(CHANNEL_LIST_ID)._items[0]
        assert column_item.getProperty('initials') == guide.channel_initials('Alpha')
    finally:
        conn.close()


def test_unplayable_past_cell_has_no_glyph_and_is_greyed(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        # No catchup_days on channel or provider -> no Catch-up Window.
        eid = _epg_source(conn, pid)
        window = _window(conn)
        t0 = window._viewport_start
        now_snapshot = datetime.utcnow()
        _programme(conn, eid, "x1", guide.format_iso(t0), guide.format_iso(now_snapshot), "Past Show")
        _programme(conn, eid, "x1", guide.format_iso(now_snapshot),
                   guide.format_iso(t0 + timedelta(hours=2)), "Current Show")
        window._load_programmes()
        window._cursor_time = now_snapshot
        window._relayout()

        past_label = window._pool[0][0][1]
        assert past_label.getLabel() == '[COLOR FF808080]Past Show[/COLOR]'
    finally:
        conn.close()


# -- catchup_supported laziness (issue #103, GO-01) ------------------------

# Every catchup_mode urls.py knows, plus one it does not, with and without a
# catchup_source, XC-shaped and plain URLs, with and without catchup_days:
# the shapes test_urls.py covers.
_CATCHUP_MODES = (
    'default', 'append', 'shift', 'timeshift', 'flussonic', 'flussonic-hls',
    'flussonic-ts', 'fs', 'xc', 'vod', 'bogus',
)


def _catchup_variety(conn):
    """One M3U Channel per mode x catchup_source x URL shape x catchup_days
    combination. Returns {channel_key: the urls.m3u_catchup_supported()
    input for it}."""
    pid = _provider(conn)
    fixtures = {}
    for mode in _CATCHUP_MODES:
        for source in (None, 'http://host/vod?from={utc}'):
            for stream_url in ('http://host/live.m3u8', 'https://xc.example/live/user/pass/7.ts'):
                for days in (None, 0, 7):
                    key = 'c%d' % (len(fixtures) + 1)
                    conn.execute(
                        "INSERT INTO channel (provider_id, channel_key, name, normalised_name, "
                        "stream_url, position, catchup_days, catchup_mode, catchup_source) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (pid, key, key, key, stream_url, len(fixtures), days, mode, source),
                    )
                    fixtures[key] = {
                        'stream_url': stream_url, 'catchup_mode': mode,
                        'catchup_source': source, 'catchup_days': days,
                    }
    return fixtures


def test_window_days_unchanged_for_every_m3u_shape(tmp_path):
    conn = _conn(tmp_path)
    try:
        fixtures = _catchup_variety(conn)
        window = _window(conn)
        column_items = window.getControl(CHANNEL_LIST_ID)._items
        for index, row in enumerate(window._channel_rows):
            fixture = fixtures[row['channel_key']]
            expected = catchup.effective_window_days(
                fixture['catchup_days'], None,
                url_supported=urls.m3u_catchup_supported(fixture),
            )
            assert window._window_days_for_channel(index) == expected
            assert column_items[index].getProperty('catchup') == ('1' if expected else '0')
    finally:
        conn.close()


def test_unsupported_m3u_url_past_cell_is_greyed_despite_catchup_days(tmp_path):
    # default mode, no catchup-source, non-XC live URL: the Channel's mode
    # cannot produce a Catch-up URL at all, so it must be treated as
    # unplayable even though catchup_days is set (issue #39).
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        cid = _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1",
                        stream_url='http://cdn.example/a.m3u8')
        conn.execute("UPDATE channel SET catchup_days = 3 WHERE id = ?", (cid,))
        eid = _epg_source(conn, pid)
        window = _window(conn)
        t0 = window._viewport_start
        now_snapshot = datetime.utcnow()
        _programme(conn, eid, "x1", guide.format_iso(t0), guide.format_iso(now_snapshot), "Past Show")
        _programme(conn, eid, "x1", guide.format_iso(now_snapshot),
                   guide.format_iso(t0 + timedelta(hours=2)), "Current Show")
        window._load_programmes()
        window._cursor_time = now_snapshot
        window._relayout()

        past_label = window._pool[0][0][1]
        assert past_label.getLabel() == '[COLOR FF808080]Past Show[/COLOR]'
    finally:
        conn.close()


def test_unsupported_m3u_url_past_cell_dialog_is_info_only(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        cid = _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1",
                        stream_url='http://cdn.example/a.m3u8')
        conn.execute("UPDATE channel SET catchup_days = 3 WHERE id = ?", (cid,))
        eid = _epg_source(conn, pid)
        window, dialog_cls, playback_cls = _guide_window_with_fakes(conn, None)
        t0 = window._viewport_start
        now_snapshot = datetime.utcnow()
        _programme(conn, eid, "x1", guide.format_iso(t0), guide.format_iso(now_snapshot), "Past Show")
        window._load_programmes()
        window._cursor_time = t0
        window._zone = 'grid'
        window._relayout()

        window.onClick(CHANNEL_LIST_ID)

        assert dialog_cls.opened_with['actions'] == []
    finally:
        conn.close()


class _FakeDialog(object):
    opened_with = None
    result = None

    @classmethod
    def open(cls, **kwargs):
        cls.opened_with = kwargs
        return cls()


class _FakePlaybackWindow(object):
    opened_with = None

    @classmethod
    def open(cls, **kwargs):
        cls.opened_with = kwargs
        return cls()


def _guide_window_with_fakes(conn, dialog_result):
    class _Dialog(_FakeDialog):
        result = dialog_result

    class _Playback(_FakePlaybackWindow):
        pass

    class _Window(GuideWindow):
        dialog_cls = _Dialog
        playback_cls = _Playback

    window = _Window('script-kodimate-guide.xml', '/addon', 'Main', '1080i', conn=conn)
    window.onInit()
    return window, _Dialog, _Playback


def test_ok_on_live_cell_opens_dialog_with_watch_live_action_and_dispatches(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        eid = _epg_source(conn, pid)
        window, dialog_cls, playback_cls = _guide_window_with_fakes(conn, 'watch_live')
        t0 = window._viewport_start
        now_snapshot = datetime.utcnow()
        _programme(conn, eid, "x1", guide.format_iso(now_snapshot - timedelta(minutes=10)),
                   guide.format_iso(now_snapshot + timedelta(minutes=10)), "Live Show")
        window._load_programmes()
        window._cursor_time = now_snapshot
        window._zone = 'grid'
        window._relayout()

        window.onClick(CHANNEL_LIST_ID)

        assert dialog_cls.opened_with['actions'] == ['watch_live']
        assert playback_cls.opened_with is not None
        assert 'catchup' not in playback_cls.opened_with
    finally:
        conn.close()


def test_ok_on_live_cell_with_window_dispatches_start_over_as_catchup(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        cid = _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        conn.execute("UPDATE channel SET catchup_days = 3 WHERE id = ?", (cid,))
        eid = _epg_source(conn, pid)
        window, dialog_cls, playback_cls = _guide_window_with_fakes(conn, 'start_over')
        now_snapshot = datetime.utcnow()
        start = now_snapshot - timedelta(minutes=10)
        end = now_snapshot + timedelta(minutes=10)
        _programme(conn, eid, "x1", guide.format_iso(start), guide.format_iso(end), "Live Show")
        window._load_programmes()
        window._cursor_time = now_snapshot
        window._zone = 'grid'
        window._relayout()

        window.onClick(CHANNEL_LIST_ID)

        assert dialog_cls.opened_with['actions'] == ['watch_live', 'start_over']
        assert playback_cls.opened_with['catchup']['title'] == 'Live Show'
        assert playback_cls.opened_with['catchup']['start'] == win_guide._epoch(start)
    finally:
        conn.close()


def test_ok_on_playable_past_cell_dispatches_play_catchup(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        cid = _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        conn.execute("UPDATE channel SET catchup_days = 3 WHERE id = ?", (cid,))
        eid = _epg_source(conn, pid)
        window, dialog_cls, playback_cls = _guide_window_with_fakes(conn, 'play_catchup')
        t0 = window._viewport_start
        now_snapshot = datetime.utcnow()
        _programme(conn, eid, "x1", guide.format_iso(t0), guide.format_iso(now_snapshot), "Past Show")
        window._load_programmes()
        window._cursor_time = t0
        window._zone = 'grid'
        window._relayout()

        window.onClick(CHANNEL_LIST_ID)

        assert dialog_cls.opened_with['actions'] == ['play_catchup']
        assert playback_cls.opened_with['catchup']['title'] == 'Past Show'
    finally:
        conn.close()


def test_ok_on_filler_cell_does_not_open_dialog(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window, dialog_cls, playback_cls = _guide_window_with_fakes(conn, None)

        window.onClick(CHANNEL_LIST_ID)

        assert dialog_cls.opened_with is None
    finally:
        conn.close()


def test_ok_on_no_information_cell_covering_now_plays_the_channel_live(tmp_path):
    # TiviMate starts the channel from a "No information" cell that covers
    # now; channels with no EPG at all have nothing else to press in the grid.
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window, dialog_cls, playback_cls = _guide_window_with_fakes(conn, None)
        window._cursor_time = datetime.utcnow()
        window._zone = 'grid'
        window._relayout()
        cell = window._find_cell(window._focused_row_index(), window._cursor_time)
        assert cell['filler'] is True

        window.onClick(CHANNEL_LIST_ID)

        assert dialog_cls.opened_with is None
        assert playback_cls.opened_with is not None
        assert playback_cls.opened_with['snapshot']['channel_key'] == 'a'
        assert 'catchup' not in playback_cls.opened_with
    finally:
        conn.close()


def test_ok_on_no_information_gap_between_programmes_covering_now_plays_live(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        eid = _epg_source(conn, pid)
        window, dialog_cls, playback_cls = _guide_window_with_fakes(conn, None)
        now_snapshot = datetime.utcnow()
        _programme(conn, eid, "x1", guide.format_iso(now_snapshot + timedelta(minutes=20)),
                   guide.format_iso(now_snapshot + timedelta(minutes=40)), "Later Show")
        window._load_programmes()
        window._cursor_time = now_snapshot
        window._zone = 'grid'
        window._relayout()

        window.onClick(CHANNEL_LIST_ID)

        assert dialog_cls.opened_with is None
        assert playback_cls.opened_with['snapshot']['channel_key'] == 'a'
    finally:
        conn.close()


def test_ok_on_a_future_no_information_cell_does_nothing(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        eid = _epg_source(conn, pid)
        window, dialog_cls, playback_cls = _guide_window_with_fakes(conn, None)
        now_snapshot = datetime.utcnow()
        _programme(conn, eid, "x1", guide.format_iso(now_snapshot - timedelta(minutes=10)),
                   guide.format_iso(now_snapshot + timedelta(minutes=10)), "Live Show")
        window._load_programmes()
        window._cursor_time = now_snapshot + timedelta(minutes=30)
        window._zone = 'grid'
        window._relayout()
        cell = window._find_cell(window._focused_row_index(), window._cursor_time)
        assert cell['filler'] is True

        window.onClick(CHANNEL_LIST_ID)

        assert dialog_cls.opened_with is None
        assert playback_cls.opened_with is None
    finally:
        conn.close()


def test_ok_on_a_past_no_information_cell_does_nothing(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        eid = _epg_source(conn, pid)
        window, dialog_cls, playback_cls = _guide_window_with_fakes(conn, None)
        now_snapshot = datetime.utcnow()
        t0 = window._viewport_start
        if now_snapshot - t0 < timedelta(minutes=2):
            pytest.skip('no room for a past gap this close to the viewport start')
        _programme(conn, eid, "x1", guide.format_iso(now_snapshot - timedelta(minutes=1)),
                   guide.format_iso(now_snapshot + timedelta(minutes=10)), "Live Show")
        window._load_programmes()
        window._cursor_time = t0
        window._zone = 'grid'
        window._relayout()
        cell = window._find_cell(window._focused_row_index(), window._cursor_time)
        assert cell['filler'] is True

        window.onClick(CHANNEL_LIST_ID)

        assert dialog_cls.opened_with is None
        assert playback_cls.opened_with is None
    finally:
        conn.close()


def test_generation_change_keeps_channel_focus_and_viewport_offset(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        for i in range(win_guide._VISIBLE_ROWS + 2):
            _channel(conn, pid, "c%d" % i, "Chan%d" % i, i)
        window = _window(conn)
        list_control = window.getControl(CHANNEL_LIST_ID)
        list_control.selectItem(win_guide._VISIBLE_ROWS)  # scrolls the viewport down
        window._handle_vertical_move()
        old_top_row = window._top_row
        old_offset = list_control.getSelectedPosition() - old_top_row

        conn.execute("UPDATE channel SET name = 'Renamed' WHERE channel_key = 'c%d' " % win_guide._VISIBLE_ROWS)
        _bump_generation(2)
        _notify_refreshed(window)

        new_selected = list_control.getSelectedPosition()
        assert list_control.getListItem(new_selected).getLabel() == 'Renamed'
        assert new_selected - window._top_row == old_offset
    finally:
        conn.close()


def test_generation_change_selects_nearest_row_when_focused_channel_went_stale(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        _channel(conn, pid, "b", "Beta", 1)
        window = _window(conn)
        list_control = window.getControl(CHANNEL_LIST_ID)
        list_control.selectItem(1)  # Beta

        conn.execute("UPDATE channel SET stale_since = '2026-01-01T00:00:00' WHERE channel_key = 'b'")
        _bump_generation(2)
        _notify_refreshed(window)

        assert list_control.size() == 1
        assert list_control.getSelectedPosition() == 0
    finally:
        conn.close()


def test_generation_change_deferred_under_modal_then_applied_after_dialog_closes(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        eid = _epg_source(conn, pid)
        window, dialog_cls, playback_cls = _guide_window_with_fakes(conn, None)
        viewport_start = window._viewport_start
        _programme(conn, eid, "x1", guide.format_iso(viewport_start),
                   guide.format_iso(viewport_start + timedelta(hours=1)), "Show A")
        window._load_programmes()
        window._relayout()
        window._zone = 'grid'

        class _BumpingDialog(_FakeDialog):
            result = None

            @classmethod
            def open(cls, **kwargs):
                conn.execute("UPDATE channel SET name = 'Alpha2' WHERE channel_key = 'a'")
                _bump_generation(2)
                _notify_refreshed(window)
                return super(_BumpingDialog, cls).open(**kwargs)

        window.dialog_cls = _BumpingDialog

        list_control = window.getControl(CHANNEL_LIST_ID)
        assert list_control.getListItem(0).getLabel() == 'Alpha'

        window.onClick(CHANNEL_LIST_ID)

        assert list_control.getListItem(0).getLabel() == 'Alpha2'
    finally:
        conn.close()


def test_generation_watcher_stopped_on_close(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)
        window.close()
        assert window._watcher._stopped is True
    finally:
        conn.close()


def test_reentering_oninit_does_not_rebuild_pool_or_now_line(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        _channel(conn, pid, "b", "Beta", 1)
        window = _window(conn)

        added_before = len(window._added_controls)
        now_line_before = window.now_line
        watcher_before = window._watcher
        top_row_before = window._top_row
        viewport_start_before = window._viewport_start
        cursor_time_before = window._cursor_time
        selected_before = window.getControl(CHANNEL_LIST_ID).getSelectedPosition()

        window.onInit()

        assert len(window._added_controls) == added_before
        assert window.now_line is now_line_before
        assert window._watcher is watcher_before
        assert window._top_row == top_row_before
        assert window._viewport_start == viewport_start_before
        assert window._cursor_time == cursor_time_before
        assert window.getControl(CHANNEL_LIST_ID).getSelectedPosition() == selected_before
    finally:
        conn.close()


def test_reentering_oninit_applies_deferred_refresh(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)

        list_control = window.getControl(CHANNEL_LIST_ID)
        assert list_control.getListItem(0).getLabel() == 'Alpha'

        conn.execute("UPDATE channel SET name = 'Alpha2' WHERE channel_key = 'a'")
        _bump_generation(2)
        window._render_pending = True

        window.onInit()

        assert window._render_pending is False
        assert list_control.getListItem(0).getLabel() == 'Alpha2'
    finally:
        conn.close()


def test_default_filter_is_all_channels(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)
        assert window.getProperty('guide_filter') == 'String 32038'
    finally:
        conn.close()


def test_group_filter_restricts_rows_and_sets_header(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        gid = conn.execute(
            "INSERT INTO channel_group (provider_id, name, sort_order) VALUES (?, 'Sports', 0)",
            (pid,),
        ).lastrowid
        _channel(conn, pid, "a", "Alpha", 0)
        cid = _channel(conn, pid, "b", "Beta", 1)
        conn.execute("UPDATE channel SET group_id = ? WHERE id = ?", (gid, cid))
        window = GuideWindow('script-kodimate-guide.xml', '/addon', 'Main', '1080i',
                              conn=conn, group_id=gid)
        window.onInit()
        assert [row['name'] for row in window._channel_rows] == ['Beta']
        assert window.getProperty('guide_filter') == 'Sports'
    finally:
        conn.close()


def test_provider_filter_restricts_rows_and_sets_header(tmp_path):
    conn = _conn(tmp_path)
    try:
        pa = _provider(conn, name="Provider A")
        pb = _provider(conn, name="Provider B")
        _channel(conn, pa, "a", "Alpha", 0)
        _channel(conn, pb, "b", "Beta", 1)
        window = GuideWindow('script-kodimate-guide.xml', '/addon', 'Main', '1080i',
                              conn=conn, provider_id=pa)
        window.onInit()
        assert [row['name'] for row in window._channel_rows] == ['Alpha']
        assert window.getProperty('guide_filter') == 'Provider A'
    finally:
        conn.close()


def test_provider_filter_unknown_provider_id_falls_back_to_all_label(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = GuideWindow('script-kodimate-guide.xml', '/addon', 'Main', '1080i',
                              conn=conn, provider_id=999)
        window.onInit()
        assert window.getProperty('guide_filter') == 'String 32038'
        assert window._channel_rows == []
    finally:
        conn.close()


def test_provider_and_group_filter_combined_restricts_to_group(tmp_path):
    conn = _conn(tmp_path)
    try:
        pa = _provider(conn, name="Provider A")
        pb = _provider(conn, name="Provider B")
        gid = conn.execute(
            "INSERT INTO channel_group (provider_id, name, sort_order) VALUES (?, 'Sports', 0)",
            (pa,),
        ).lastrowid
        cid = _channel(conn, pa, "a", "Alpha", 0)
        conn.execute("UPDATE channel SET group_id = ? WHERE id = ?", (gid, cid))
        _channel(conn, pa, "c", "Charlie", 1)
        _channel(conn, pb, "b", "Beta", 0)
        window = GuideWindow('script-kodimate-guide.xml', '/addon', 'Main', '1080i',
                              conn=conn, provider_id=pa, group_id=gid)
        window.onInit()
        assert [row['name'] for row in window._channel_rows] == ['Alpha']
    finally:
        conn.close()


def test_generation_change_keeps_provider_filter(tmp_path):
    conn = _conn(tmp_path)
    try:
        pa = _provider(conn, name="Provider A")
        pb = _provider(conn, name="Provider B")
        _channel(conn, pa, "a", "Alpha", 0)
        _channel(conn, pb, "b", "Beta", 1)
        window = GuideWindow('script-kodimate-guide.xml', '/addon', 'Main', '1080i',
                              conn=conn, provider_id=pa)
        window.onInit()
        _bump_generation(1)
        _notify_refreshed(window)
        assert [row['name'] for row in window._channel_rows] == ['Alpha']
    finally:
        conn.close()


def test_favourites_filter_restricts_rows_and_sets_header(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        _channel(conn, pid, "b", "Beta", 1)
        conn.execute(
            "INSERT INTO channel_override (provider_id, channel_key, favourite) VALUES (?, 'b', 1)",
            (pid,),
        )
        window = GuideWindow('script-kodimate-guide.xml', '/addon', 'Main', '1080i',
                              conn=conn, favourites=True)
        window.onInit()
        assert [row['name'] for row in window._channel_rows] == ['Beta']
        assert window.getProperty('guide_filter') == 'String 32039'
    finally:
        conn.close()


def test_focus_channel_id_selects_initial_cursor(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        cid_b = _channel(conn, pid, "b", "Beta", 1)
        window = GuideWindow('script-kodimate-guide.xml', '/addon', 'Main', '1080i',
                              conn=conn, focus_channel_id=cid_b)
        window.onInit()
        assert window.getControl(CHANNEL_LIST_ID).getSelectedPosition() == 1
        assert window._last_selected == 1
    finally:
        conn.close()




def test_generation_change_keeps_group_filter(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        gid = conn.execute(
            "INSERT INTO channel_group (provider_id, name, sort_order) VALUES (?, 'Sports', 0)",
            (pid,),
        ).lastrowid
        _channel(conn, pid, "a", "Alpha", 0)
        cid = _channel(conn, pid, "b", "Beta", 1)
        conn.execute("UPDATE channel SET group_id = ? WHERE id = ?", (gid, cid))
        window = GuideWindow('script-kodimate-guide.xml', '/addon', 'Main', '1080i',
                              conn=conn, group_id=gid)
        window.onInit()
        _bump_generation(1)
        _notify_refreshed(window)
        assert [row['name'] for row in window._channel_rows] == ['Beta']
    finally:
        conn.close()


def test_empty_favourites_filter_is_a_no_op_grid_no_exceptions(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = GuideWindow('script-kodimate-guide.xml', '/addon', 'Main', '1080i',
                              conn=conn, favourites=True)
        window.onInit()
        assert window._channel_rows == []
        assert window.getProperty('guide_filter') == 'String 32039'
        for action_id in (xbmcgui.ACTION_MOVE_LEFT, xbmcgui.ACTION_MOVE_RIGHT,
                           xbmcgui.ACTION_MOVE_UP, xbmcgui.ACTION_MOVE_DOWN):
            window.onAction(xbmcgui.Action(action_id))
        assert window._zone == 'column'  # Right on an empty channel panel
        closed = []
        window.close = lambda: closed.append(True)
        for _ in range(3):  # column -> Groups list -> channel rows -> close
            window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))
        assert closed == [True]
    finally:
        conn.close()


# -- Icon rail / focus zones (issue #46) ------------------------------------

def test_opens_with_column_zone_focused_on_channel_list(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)
        assert window._zone == 'column'
        assert window.getFocusId() == CHANNEL_LIST_ID
        assert window.getFocusId() not in (
            win_guide.RAIL_LIVETV_ID, win_guide.RAIL_CATCHUP_ID, win_guide.RAIL_SETTINGS_ID,
        )
    finally:
        conn.close()


def test_rail_selected_property_set_to_livetv(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)
        assert window.getProperty('rail_selected') == 'livetv'
    finally:
        conn.close()


def _sports_setup(conn):
    """P1 with Alpha (no group) and Beta in 'Sports'. Groups list rows:
    All channels, Favourites, P1, Sports."""
    pid = _provider(conn, name="P1")
    gid = conn.execute(
        "INSERT INTO channel_group (provider_id, name, sort_order) VALUES (?, 'Sports', 0)",
        (pid,),
    ).lastrowid
    _channel(conn, pid, "a", "Alpha", 0)
    cid_b = _channel(conn, pid, "b", "Beta", 1)
    conn.execute("UPDATE channel SET group_id = ? WHERE id = ?", (gid, cid_b))
    return pid, gid


def _panel_labels(window, control_id):
    return [item.getLabel() for item in window.getControl(control_id)._items]


def test_after_init_channel_panel_lists_filter_channels_with_column_channel_selected(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        cid_b = _channel(conn, pid, "b", "Beta Sports", 1)
        _channel(conn, pid, "c", "Gamma", 2)
        conn.execute("UPDATE channel SET logo_url = 'http://l/b.png' WHERE id = ?", (cid_b,))
        window = GuideWindow('script-kodimate-guide.xml', '/addon', 'Main', '1080i',
                              conn=conn, focus_channel_id=cid_b)
        window.onInit()

        rows = window.getControl(win_guide.PANEL_CHANNELS_ID)
        assert _panel_labels(window, win_guide.PANEL_CHANNELS_ID) == ['Alpha', 'Beta Sports', 'Gamma']
        assert rows.getSelectedPosition() == 1
        assert window.getControl(CHANNEL_LIST_ID).getSelectedPosition() == 1
        beta = rows.getListItem(1)
        assert beta.getProperty('number') == str(window._channel_rows[1]['number'])
        assert beta.getProperty('logo') == 'http://l/b.png'
        assert beta.getProperty('initials') == 'BS'
        assert window.getProperty('panel_mode') == 'channels'
        assert window.getProperty('guide_filter') == 'String 32038'
    finally:
        conn.close()


def test_channel_panel_header_shows_group_filter_name(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid, gid = _sports_setup(conn)
        window = GuideWindow('script-kodimate-guide.xml', '/addon', 'Main', '1080i',
                              conn=conn, group_id=gid, provider_id=pid)
        window.onInit()
        assert window.getProperty('guide_filter') == 'Sports'
        assert _panel_labels(window, win_guide.PANEL_CHANNELS_ID) == ['Beta']
    finally:
        conn.close()


def test_channel_panel_marks_playing_channel(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        _channel(conn, pid, "b", "Beta", 1)
        autoplay.remember_last_channel(conn, pid, "b")
        window = _window(conn)
        rows = window.getControl(win_guide.PANEL_CHANNELS_ID)
        assert [item.getProperty('playing') for item in rows._items] == ['0', '1']
    finally:
        conn.close()


def test_left_from_column_focuses_channel_rows_on_the_same_channel(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        for i, name in enumerate(("Alpha", "Beta", "Gamma")):
            _channel(conn, pid, name.lower(), name, i)
        window = _window(conn)
        window.getControl(CHANNEL_LIST_ID).selectItem(2)
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_DOWN))

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))

        assert window._zone == 'panel'
        assert window.getFocusId() == win_guide.PANEL_CHANNELS_ID
        assert window.getControl(win_guide.PANEL_CHANNELS_ID).getSelectedPosition() == 2
        assert window.getProperty('panel_mode') == 'channels'
    finally:
        conn.close()


def test_panel_selection_follows_column_on_every_vertical_move_without_focus_or_relist(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        for i, name in enumerate(("Alpha", "Beta", "Gamma", "Delta")):
            _channel(conn, pid, name.lower(), name, i, epg_channel_id="x%d" % i)
        window = _window(conn)
        column = window.getControl(CHANNEL_LIST_ID)
        panel = window.getControl(win_guide.PANEL_CHANNELS_ID)
        panel_items = list(panel._items)

        column.selectItem(2)
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_DOWN))  # in the column
        assert panel.getSelectedPosition() == 2
        assert window.getFocusId() == CHANNEL_LIST_ID

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))  # into the grid
        column.selectItem(3)
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_DOWN))
        assert panel.getSelectedPosition() == 3
        column.selectItem(1)
        window.onAction(xbmcgui.Action(win_guide._ACTION_PAGE_UP))
        assert panel.getSelectedPosition() == 1
        assert window.getFocusId() == CHANNEL_LIST_ID
        assert panel._items == panel_items  # selected, not re-listed
    finally:
        conn.close()


def test_panel_selection_follows_column_across_refresh_and_filter_change(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid, _gid = _sports_setup(conn)
        _channel(conn, pid, "c", "Gamma", 2)
        window = _window(conn)
        column = window.getControl(CHANNEL_LIST_ID)
        panel = window.getControl(win_guide.PANEL_CHANNELS_ID)
        column.selectItem(1)  # Beta
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_DOWN))
        panel.selectItem(2)  # out of step (Gamma): the refresh puts it back

        _channel(conn, pid, "0", "Aardvark", -1)  # lands above Beta
        _bump_generation(2)
        _notify_refreshed(window)

        assert column.getSelectedPosition() == 2
        assert panel.getSelectedPosition() == 2
        assert panel.getSelectedItem().getLabel() == 'Beta'

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))  # Groups list
        groups = window.getControl(win_guide.PANEL_LIST_ID)
        groups.selectItem(3)  # 'Sports'
        window.onClick(win_guide.PANEL_LIST_ID)

        assert panel.getSelectedPosition() == column.getSelectedPosition() == 0
        assert panel.getSelectedItem().getLabel() == 'Beta'
    finally:
        conn.close()


def test_left_from_panel_reaches_rail(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))  # column -> panel

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))

        assert window._zone == 'rail'
        assert window.getFocusId() == win_guide.RAIL_LIVETV_ID
    finally:
        conn.close()


def test_right_from_rail_returns_to_panel(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))  # column -> panel
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))  # panel -> rail

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))

        assert window._zone == 'panel'
        assert window.getFocusId() == win_guide.PANEL_CHANNELS_ID
    finally:
        conn.close()


def test_right_on_channel_row_selects_it_in_the_column(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        for i, name in enumerate(("Alpha", "Beta", "Gamma")):
            _channel(conn, pid, name.lower(), name, i)
        window = _window(conn)
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))  # column -> panel
        window.getControl(win_guide.PANEL_CHANNELS_ID).selectItem(2)

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))

        assert window._zone == 'column'
        assert window.getFocusId() == CHANNEL_LIST_ID
        assert window.getControl(CHANNEL_LIST_ID).getSelectedPosition() == 2
        assert window.getProperty('strip_channel_name') == 'Gamma'
    finally:
        conn.close()


def test_ok_on_channel_row_selects_it_in_the_column_and_watches_it(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        _channel(conn, pid, "b", "Beta", 1)
        window, _dialog_cls, playback_cls = _guide_window_with_fakes(conn, None)
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))  # column -> panel
        window.getControl(win_guide.PANEL_CHANNELS_ID).selectItem(1)

        window.onClick(win_guide.PANEL_CHANNELS_ID)

        assert window.getControl(CHANNEL_LIST_ID).getSelectedPosition() == 1
        assert playback_cls.opened_with['snapshot']['channel_key'] == 'b'
        assert window._zone == 'column'
        assert window.getFocusId() == CHANNEL_LIST_ID
    finally:
        conn.close()


def test_ok_on_header_opens_groups_list_with_active_row_selected(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid, gid = _sports_setup(conn)
        window = GuideWindow('script-kodimate-guide.xml', '/addon', 'Main', '1080i',
                              conn=conn, group_id=gid, provider_id=pid)
        window.onInit()
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))  # column -> panel
        window.setFocusId(win_guide.PANEL_HEADER_ID)  # Up from the first row (skin)

        window.onClick(win_guide.PANEL_HEADER_ID)

        groups = window.getControl(win_guide.PANEL_LIST_ID)
        assert window.getProperty('panel_mode') == 'groups'
        assert window._zone == 'panel'
        assert window.getFocusId() == win_guide.PANEL_LIST_ID
        assert _panel_labels(window, win_guide.PANEL_LIST_ID) == [
            'String 32038', 'String 32039', 'P1', 'Sports',
        ]
        assert groups.getSelectedPosition() == 3
        assert [item.getProperty('active') for item in groups._items] == ['0', '0', '0', '1']
        assert window.getProperty('guide_filter') == 'Sports'
    finally:
        conn.close()


def test_after_init_groups_list_lists_all_favourites_and_provider_groups(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn, name="P1")
        gid = conn.execute(
            "INSERT INTO channel_group (provider_id, name, sort_order) VALUES (?, 'Sports', 0)",
            (pid,),
        ).lastrowid
        cid_a = _channel(conn, pid, "a", "Alpha", 0)
        conn.execute("UPDATE channel SET group_id = ? WHERE id = ?", (gid, cid_a))
        window = _window(conn)

        panel = window.getControl(win_guide.PANEL_LIST_ID)
        labels = [item.getLabel() for item in panel._items]
        assert labels == ['String 32038', 'String 32039', 'P1', 'Sports']
        assert panel.getSelectedPosition() == 0
        active_flags = [item.getProperty('active') for item in panel._items]
        assert active_flags == ['1', '0', '0', '0']
        assert window.getProperty('panel_mode') == 'channels'
        assert window.getProperty('panel_heading') == ''
    finally:
        conn.close()


def test_ok_on_group_row_applies_filter_and_returns_to_channel_rows(tmp_path):
    conn = _conn(tmp_path)
    try:
        _sports_setup(conn)
        window = _window(conn)
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))  # column -> panel
        window.onClick(win_guide.PANEL_HEADER_ID)  # Groups list
        original_viewport = window._viewport_start
        groups = window.getControl(win_guide.PANEL_LIST_ID)
        groups.selectItem(3)  # 'Sports'

        window.onClick(win_guide.PANEL_LIST_ID)

        assert window.getProperty('guide_filter') == 'Sports'
        assert window._viewport_start == original_viewport
        assert [item.getLabel() for item in window.getControl(CHANNEL_LIST_ID)._items] == ['Beta']
        assert window.getProperty('strip_channel_name') == 'Beta'
        assert window.getProperty('panel_mode') == 'channels'
        assert window._zone == 'panel'
        assert window.getFocusId() == win_guide.PANEL_CHANNELS_ID
        assert _panel_labels(window, win_guide.PANEL_CHANNELS_ID) == ['Beta']
        assert window.getControl(win_guide.PANEL_CHANNELS_ID).getSelectedPosition() == 0
        assert groups.getListItem(3).getProperty('active') == '1'
        assert groups.getListItem(0).getProperty('active') == '0'
    finally:
        conn.close()


def test_right_on_group_row_applies_filter_and_returns_to_channel_rows(tmp_path):
    conn = _conn(tmp_path)
    try:
        _sports_setup(conn)
        window = _window(conn)
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))  # column -> Groups list
        window.getControl(win_guide.PANEL_LIST_ID).selectItem(3)  # 'Sports'

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))

        assert window.getProperty('guide_filter') == 'Sports'
        assert [row['name'] for row in window._channel_rows] == ['Beta']
        assert window.getProperty('panel_mode') == 'channels'
        assert window.getFocusId() == win_guide.PANEL_CHANNELS_ID
        assert _panel_labels(window, win_guide.PANEL_CHANNELS_ID) == ['Beta']
    finally:
        conn.close()


def test_ok_on_favourites_row_applies_favourites_filter(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        _channel(conn, pid, "b", "Beta", 1)
        channels.set_favourite(conn, pid, "b", True)
        window = _window(conn)
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))  # column -> Groups list
        window.getControl(win_guide.PANEL_LIST_ID).selectItem(1)  # Favourites

        window.onClick(win_guide.PANEL_LIST_ID)

        assert window.getProperty('guide_filter') == 'String 32039'
        assert _panel_labels(window, win_guide.PANEL_CHANNELS_ID) == ['Beta']
        assert [item.getLabel() for item in window.getControl(CHANNEL_LIST_ID)._items] == ['Beta']
    finally:
        conn.close()


def test_back_in_groups_list_returns_to_channel_rows_without_change(tmp_path):
    conn = _conn(tmp_path)
    try:
        _sports_setup(conn)
        window = _window(conn)
        window.getControl(CHANNEL_LIST_ID).selectItem(1)
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_DOWN))
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))  # column -> panel
        window.onClick(win_guide.PANEL_HEADER_ID)  # Groups list
        window.getControl(win_guide.PANEL_LIST_ID).selectItem(3)  # 'Sports', not picked
        closed = []
        window.close = lambda: closed.append(True)

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))

        assert closed == []
        assert window.getProperty('panel_mode') == 'channels'
        assert window._zone == 'panel'
        assert window.getFocusId() == win_guide.PANEL_CHANNELS_ID
        assert window.getControl(win_guide.PANEL_CHANNELS_ID).getSelectedPosition() == 1
        assert window.getProperty('guide_filter') == 'String 32038'
        assert _panel_labels(window, win_guide.PANEL_CHANNELS_ID) == ['Alpha', 'Beta']
    finally:
        conn.close()


def test_ok_on_provider_header_collapses_and_expands(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn, name="P1")
        gid = conn.execute(
            "INSERT INTO channel_group (provider_id, name, sort_order) VALUES (?, 'Sports', 0)",
            (pid,),
        ).lastrowid
        cid = _channel(conn, pid, "a", "Alpha", 0)
        conn.execute("UPDATE channel SET group_id = ? WHERE id = ?", (gid, cid))
        window = _window(conn)
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))  # column -> Groups list
        panel = window.getControl(win_guide.PANEL_LIST_ID)
        panel.selectItem(2)  # provider header 'P1'

        window.onClick(win_guide.PANEL_LIST_ID)

        labels = [item.getLabel() for item in panel._items]
        assert labels == ['String 32038', 'String 32039', 'P1']
        assert panel.getSelectedPosition() == 2
        assert window.getFocusId() == win_guide.PANEL_LIST_ID
        assert window._zone == 'panel'
        assert window.getProperty('panel_mode') == 'groups'

        window.onClick(win_guide.PANEL_LIST_ID)

        labels = [item.getLabel() for item in panel._items]
        assert labels == ['String 32038', 'String 32039', 'P1', 'Sports']
    finally:
        conn.close()


def test_right_on_provider_header_returns_to_channel_rows_without_changing_filter(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn, name="P1")
        gid = conn.execute(
            "INSERT INTO channel_group (provider_id, name, sort_order) VALUES (?, 'Sports', 0)",
            (pid,),
        ).lastrowid
        cid = _channel(conn, pid, "a", "Alpha", 0)
        conn.execute("UPDATE channel SET group_id = ? WHERE id = ?", (gid, cid))
        window = _window(conn)
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))  # column -> Groups list
        window.getControl(win_guide.PANEL_LIST_ID).selectItem(2)  # provider header 'P1'

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))

        assert window._zone == 'panel'
        assert window.getProperty('panel_mode') == 'channels'
        assert window.getFocusId() == win_guide.PANEL_CHANNELS_ID
        assert window._group_id is None
        assert window._favourites is False
        assert window._collapsed == set()
        assert window.getProperty('guide_filter') == 'String 32038'
    finally:
        conn.close()


def test_right_on_panel_header_focuses_column(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))  # column -> panel
        window.setFocusId(win_guide.PANEL_HEADER_ID)

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))

        assert window._zone == 'column'
        assert window.getFocusId() == CHANNEL_LIST_ID
    finally:
        conn.close()


def test_back_from_column_opens_groups_list_with_focus_in_it(tmp_path):
    conn = _conn(tmp_path)
    try:
        _sports_setup(conn)
        window = _window(conn)
        closed = []
        window.close = lambda: closed.append(True)

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))

        assert closed == []
        assert window._zone == 'panel'
        assert window.getProperty('panel_mode') == 'groups'
        assert window.getFocusId() == win_guide.PANEL_LIST_ID
        assert window.getControl(win_guide.PANEL_LIST_ID).getSelectedPosition() == 0  # All channels
    finally:
        conn.close()


def test_back_in_panel_closes_window(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))  # column -> panel
        closed = []
        window.close = lambda: closed.append(True)

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))

        assert closed == [True]
        assert window._group_id is None
        assert window._favourites is False
    finally:
        conn.close()


def test_back_on_panel_header_closes_window(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))  # column -> panel
        window.setFocusId(win_guide.PANEL_HEADER_ID)
        closed = []
        window.close = lambda: closed.append(True)

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))

        assert closed == [True]
    finally:
        conn.close()


def _hint_verbs(window):
    return [window.getProperty('hint%d_verb' % n) for n in range(1, 6)]


def _hint_textures(window):
    return [window.getProperty('hint%d_texture' % n) for n in range(1, 6)]


def test_hint_slots_on_channel_rows_read_ok_watch_right_guide_back_close(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))  # column -> panel

        assert _hint_verbs(window) == ['String 32131', 'String 32082', 'String 32099', '', '']
        assert _hint_textures(window) == ['hint_ok.png', 'hint_right.png', 'hint_back.png', '', '']
        assert window.getProperty('hint3_key') == 'Back'
    finally:
        conn.close()


def test_hint_slots_follow_focus_onto_the_panel_header_and_back(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))  # column -> panel

        window.setFocusId(win_guide.PANEL_HEADER_ID)  # the skin's Up from the first row
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_UP))

        assert _hint_verbs(window) == ['String 32132', 'String 32099', '', '', '']

        window.setFocusId(win_guide.PANEL_CHANNELS_ID)  # the skin's Down from the header
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_DOWN))

        assert _hint_verbs(window) == ['String 32131', 'String 32082', 'String 32099', '', '']
    finally:
        conn.close()


def test_hint_slots_in_groups_list_read_ok_select_back_channels(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))  # column -> Groups list

        assert _hint_verbs(window) == ['String 32142', 'String 32138', '', '', '']
        assert _hint_textures(window) == ['hint_ok.png', 'hint_back.png', '', '', '']
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_DOWN))
        assert _hint_verbs(window) == ['String 32142', 'String 32138', '', '', '']
    finally:
        conn.close()


@pytest.mark.parametrize('zone_action', [None, xbmcgui.ACTION_MOVE_RIGHT])
def test_hint_slots_in_column_and_grid_read_ok_watch_back_groups_time_info_favourite(tmp_path, zone_action):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)
        if zone_action is not None:
            window.onAction(xbmcgui.Action(zone_action))  # column -> grid

        assert _hint_verbs(window) == [
            'String 32131', 'String 32132', 'String 32133', 'String 32134', 'String 32135',
        ]
        assert _hint_textures(window) == [
            'hint_ok.png', 'hint_back.png', 'hint_lr.png', 'hint_info.png', 'hint_star.png',
        ]
        assert window.getProperty('hint2_key') == 'Back'
    finally:
        conn.close()


def test_toggling_favourite_under_favourites_filter_relists_channel_rows(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        _channel(conn, pid, "b", "Beta", 1)
        channels.set_favourite(conn, pid, "a", True)
        channels.set_favourite(conn, pid, "b", True)
        window = GuideWindow('script-kodimate-guide.xml', '/addon', 'Main', '1080i',
                              conn=conn, favourites=True)
        window.onInit()

        window.onAction(xbmcgui.Action(win_guide._ACTION_LONG_PRESS_OK))

        assert _panel_labels(window, win_guide.PANEL_CHANNELS_ID) == ['Beta']
    finally:
        conn.close()


def test_generation_change_relists_channel_rows_keeping_selected_channel(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "b", "Beta", 1)
        _channel(conn, pid, "c", "Gamma", 2)
        window = _window(conn)
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))  # column -> panel
        window.getControl(win_guide.PANEL_CHANNELS_ID).selectItem(1)  # Gamma

        _channel(conn, pid, "a", "Alpha", 0)
        _bump_generation(2)
        _notify_refreshed(window)

        assert _panel_labels(window, win_guide.PANEL_CHANNELS_ID) == ['Alpha', 'Beta', 'Gamma']
        assert window.getControl(win_guide.PANEL_CHANNELS_ID).getSelectedPosition() == 2
    finally:
        conn.close()


def test_generation_change_under_modal_relists_channel_rows_after_it_closes(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window, _dialog_cls, _playback_cls = _guide_window_with_fakes(conn, None)
        seen = {}

        class _Playback(_FakePlaybackWindow):
            @classmethod
            def open(cls, **kwargs):
                _channel(conn, pid, "b", "Beta", 1)
                _bump_generation(2)
                _notify_refreshed(window)
                seen['during'] = _panel_labels(window, win_guide.PANEL_CHANNELS_ID)
                return cls()

        window.playback_cls = _Playback

        window.onClick(CHANNEL_LIST_ID)  # column OK -> playback (modal)

        assert seen['during'] == ['Alpha']
        assert _panel_labels(window, win_guide.PANEL_CHANNELS_ID) == ['Alpha', 'Beta']
    finally:
        conn.close()


def test_refresh_in_place_relists_panel_and_keeps_active_filter(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn, name="P1")
        gid = conn.execute(
            "INSERT INTO channel_group (provider_id, name, sort_order) VALUES (?, 'Sports', 0)",
            (pid,),
        ).lastrowid
        cid_a = _channel(conn, pid, "a", "Alpha", 0)
        conn.execute("UPDATE channel SET group_id = ? WHERE id = ?", (gid, cid_a))
        window = GuideWindow('script-kodimate-guide.xml', '/addon', 'Main', '1080i',
                              conn=conn, group_id=gid, provider_id=pid)
        window.onInit()
        panel = window.getControl(win_guide.PANEL_LIST_ID)

        news_gid = conn.execute(
            "INSERT INTO channel_group (provider_id, name, sort_order) VALUES (?, 'News', 1)",
            (pid,),
        ).lastrowid
        cid_b = _channel(conn, pid, "b", "Beta", 1)
        conn.execute("UPDATE channel SET group_id = ? WHERE id = ?", (news_gid, cid_b))
        _bump_generation(2)
        _notify_refreshed(window)

        labels = [item.getLabel() for item in panel._items]
        assert labels == ['String 32038', 'String 32039', 'P1', 'Sports', 'News']
        assert window.getProperty('guide_filter') == 'Sports'
        active_index = labels.index('Sports')
        assert panel.getListItem(active_index).getProperty('active') == '1'
    finally:
        conn.close()


def test_refresh_in_place_selects_active_group_row_not_its_old_position(tmp_path):
    # Review fix: the panel re-render after a non-fallback generation change
    # must re-select the active filter's row, not keep the panel selection
    # by position -- a new group sorting before it would otherwise land the
    # selection on the wrong row.
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn, name="P1")
        gid = conn.execute(
            "INSERT INTO channel_group (provider_id, name, sort_order) VALUES (?, 'Sports', 5)",
            (pid,),
        ).lastrowid
        cid_a = _channel(conn, pid, "a", "Alpha", 0)
        conn.execute("UPDATE channel SET group_id = ? WHERE id = ?", (gid, cid_a))
        window = GuideWindow('script-kodimate-guide.xml', '/addon', 'Main', '1080i',
                              conn=conn, group_id=gid, provider_id=pid)
        window.onInit()
        panel = window.getControl(win_guide.PANEL_LIST_ID)

        alpha_gid = conn.execute(
            "INSERT INTO channel_group (provider_id, name, sort_order) VALUES (?, 'Alpha', 0)",
            (pid,),
        ).lastrowid
        cid_b = _channel(conn, pid, "b", "Beta", 1)
        conn.execute("UPDATE channel SET group_id = ? WHERE id = ?", (alpha_gid, cid_b))
        _bump_generation(2)
        _notify_refreshed(window)

        labels = [item.getLabel() for item in panel._items]
        assert labels == ['String 32038', 'String 32039', 'P1', 'Alpha', 'Sports']
        assert window.getProperty('guide_filter') == 'Sports'
        sports_index = labels.index('Sports')
        assert panel.getSelectedPosition() == sports_index
        active_flags = [item.getProperty('active') for item in panel._items]
        assert active_flags == ['1' if i == sports_index else '0' for i in range(len(labels))]
        assert [row['name'] for row in window._channel_rows] == ['Alpha']
    finally:
        conn.close()


def test_refresh_in_place_drops_removed_group_keeps_active_filter_selected(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn, name="P1")
        gid = conn.execute(
            "INSERT INTO channel_group (provider_id, name, sort_order) VALUES (?, 'Sports', 5)",
            (pid,),
        ).lastrowid
        cid_a = _channel(conn, pid, "a", "Alpha", 0)
        conn.execute("UPDATE channel SET group_id = ? WHERE id = ?", (gid, cid_a))
        news_gid = conn.execute(
            "INSERT INTO channel_group (provider_id, name, sort_order) VALUES (?, 'News', 0)",
            (pid,),
        ).lastrowid
        cid_b = _channel(conn, pid, "b", "Beta", 1)
        conn.execute("UPDATE channel SET group_id = ? WHERE id = ?", (news_gid, cid_b))
        window = GuideWindow('script-kodimate-guide.xml', '/addon', 'Main', '1080i',
                              conn=conn, group_id=gid, provider_id=pid)
        window.onInit()
        panel = window.getControl(win_guide.PANEL_LIST_ID)
        assert [item.getLabel() for item in panel._items] == [
            'String 32038', 'String 32039', 'P1', 'News', 'Sports',
        ]

        conn.execute("UPDATE channel SET stale_since = '2026-01-01T00:00:00' WHERE id = ?", (cid_b,))
        conn.execute("DELETE FROM channel_group WHERE id = ?", (news_gid,))
        _bump_generation(2)
        _notify_refreshed(window)

        labels = [item.getLabel() for item in panel._items]
        assert labels == ['String 32038', 'String 32039', 'P1', 'Sports']
        assert window.getProperty('guide_filter') == 'Sports'
        sports_index = labels.index('Sports')
        assert panel.getSelectedPosition() == sports_index
        assert panel.getListItem(sports_index).getProperty('active') == '1'
    finally:
        conn.close()


def test_refresh_in_place_keeps_collapsed_provider_header_across_relist(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn, name="P1")
        gid = conn.execute(
            "INSERT INTO channel_group (provider_id, name, sort_order) VALUES (?, 'Sports', 0)",
            (pid,),
        ).lastrowid
        cid = _channel(conn, pid, "a", "Alpha", 0)
        conn.execute("UPDATE channel SET group_id = ? WHERE id = ?", (gid, cid))
        window = _window(conn)
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))  # column -> panel
        panel = window.getControl(win_guide.PANEL_LIST_ID)
        panel.selectItem(2)  # provider header 'P1'
        window.onClick(win_guide.PANEL_LIST_ID)  # collapse
        assert [item.getLabel() for item in panel._items] == ['String 32038', 'String 32039', 'P1']

        news_gid = conn.execute(
            "INSERT INTO channel_group (provider_id, name, sort_order) VALUES (?, 'News', 1)",
            (pid,),
        ).lastrowid
        cid_b = _channel(conn, pid, "b", "Beta", 1)
        conn.execute("UPDATE channel SET group_id = ? WHERE id = ?", (news_gid, cid_b))
        _bump_generation(2)
        _notify_refreshed(window)

        labels = [item.getLabel() for item in panel._items]
        assert labels == ['String 32038', 'String 32039', 'P1']
    finally:
        conn.close()


def test_generation_change_under_modal_relists_panel_and_keeps_active_filter(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn, name="P1")
        gid = conn.execute(
            "INSERT INTO channel_group (provider_id, name, sort_order) VALUES (?, 'Sports', 5)",
            (pid,),
        ).lastrowid
        cid_a = _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        conn.execute("UPDATE channel SET group_id = ? WHERE id = ?", (gid, cid_a))
        eid = _epg_source(conn, pid)
        window, dialog_cls, playback_cls = _guide_window_with_fakes(conn, None)
        window._group_id = gid
        window._provider_id = pid
        window._channel_rows = window._query_rows()
        window._populate_channel_list()
        window._update_filter_header()
        window._render_panel()
        viewport_start = window._viewport_start
        _programme(conn, eid, "x1", guide.format_iso(viewport_start),
                   guide.format_iso(viewport_start + timedelta(hours=1)), "Show A")
        window._load_programmes()
        window._relayout()
        window._zone = 'grid'
        panel = window.getControl(win_guide.PANEL_LIST_ID)

        class _BumpingDialog(_FakeDialog):
            result = None

            @classmethod
            def open(cls, **kwargs):
                alpha_gid = conn.execute(
                    "INSERT INTO channel_group (provider_id, name, sort_order) VALUES (?, 'Alpha', 0)",
                    (pid,),
                ).lastrowid
                cid_b = _channel(conn, pid, "b", "Beta", 1)
                conn.execute("UPDATE channel SET group_id = ? WHERE id = ?", (alpha_gid, cid_b))
                _bump_generation(2)
                _notify_refreshed(window)
                return super(_BumpingDialog, cls).open(**kwargs)

        window.dialog_cls = _BumpingDialog

        labels_before = [item.getLabel() for item in panel._items]
        assert 'Alpha' not in labels_before

        window.onClick(CHANNEL_LIST_ID)

        labels = [item.getLabel() for item in panel._items]
        assert labels == ['String 32038', 'String 32039', 'P1', 'Alpha', 'Sports']
        assert window.getProperty('guide_filter') == 'Sports'
        sports_index = labels.index('Sports')
        assert panel.getSelectedPosition() == sports_index
        assert panel.getListItem(sports_index).getProperty('active') == '1'
    finally:
        conn.close()


def test_generation_change_under_modal_deleting_active_group_falls_back_to_all(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn, name="P1")
        gid = conn.execute(
            "INSERT INTO channel_group (provider_id, name, sort_order) VALUES (?, 'Sports', 0)",
            (pid,),
        ).lastrowid
        cid_a = _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        conn.execute("UPDATE channel SET group_id = ? WHERE id = ?", (gid, cid_a))
        eid = _epg_source(conn, pid)
        window, dialog_cls, playback_cls = _guide_window_with_fakes(conn, None)
        window._group_id = gid
        window._channel_rows = window._query_rows()
        window._populate_channel_list()
        window._update_filter_header()
        window._render_panel()
        viewport_start = window._viewport_start
        _programme(conn, eid, "x1", guide.format_iso(viewport_start),
                   guide.format_iso(viewport_start + timedelta(hours=1)), "Show A")
        window._load_programmes()
        window._relayout()
        window._zone = 'grid'
        panel = window.getControl(win_guide.PANEL_LIST_ID)

        class _BumpingDialog(_FakeDialog):
            result = None

            @classmethod
            def open(cls, **kwargs):
                conn.execute(
                    "UPDATE channel SET stale_since = '2026-01-01T00:00:00' WHERE id = ?", (cid_a,)
                )
                conn.execute("DELETE FROM channel_group WHERE id = ?", (gid,))
                _bump_generation(2)
                _notify_refreshed(window)
                return super(_BumpingDialog, cls).open(**kwargs)

        window.dialog_cls = _BumpingDialog

        window.onClick(CHANNEL_LIST_ID)

        assert window.getProperty('guide_filter') == 'String 32038'
        assert panel.getSelectedPosition() == 0
        assert panel.getListItem(0).getProperty('active') == '1'
    finally:
        conn.close()


def test_applying_empty_favourites_yields_empty_list_no_exception(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))  # column -> panel
        panel = window.getControl(win_guide.PANEL_LIST_ID)
        panel.selectItem(1)  # Favourites

        window.onClick(win_guide.PANEL_LIST_ID)

        assert window._channel_rows == []
        assert window.getProperty('guide_filter') == 'String 32039'
        assert window._zone == 'panel'
        assert window.getControl(CHANNEL_LIST_ID)._items == []
    finally:
        conn.close()


def test_generation_change_falls_back_to_all_when_group_vanishes(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        gid = conn.execute(
            "INSERT INTO channel_group (provider_id, name, sort_order) VALUES (?, 'Sports', 0)",
            (pid,),
        ).lastrowid
        cid = _channel(conn, pid, "a", "Alpha", 0)
        conn.execute("UPDATE channel SET group_id = ? WHERE id = ?", (gid, cid))
        window = GuideWindow('script-kodimate-guide.xml', '/addon', 'Main', '1080i',
                              conn=conn, group_id=gid)
        window.onInit()

        conn.execute("UPDATE channel SET stale_since = '2026-01-01T00:00:00' WHERE id = ?", (cid,))
        conn.execute("DELETE FROM channel_group WHERE id = ?", (gid,))
        _bump_generation(2)
        _notify_refreshed(window)

        assert window._group_id is None
        assert window._favourites is False
        assert window._provider_id is None
        assert window.getProperty('guide_filter') == 'String 32038'
        assert window.getControl(CHANNEL_LIST_ID).getSelectedPosition() == -1
        assert window._top_row == 0
    finally:
        conn.close()


def test_generation_change_falls_back_to_first_group_and_reselects_it_in_panel(tmp_path):
    # Review fix 2: the panel re-render after a fallback must not clamp
    # against the stale (pre-rebuild) row count, and must select the
    # fallback's row -- not whatever position happened to be selected in the
    # old (now-gone) 'Sports' section. The fallback is the first group, not
    # All channels (tens of thousands of rows with a large Provider).
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn, name="P1")
        gid = conn.execute(
            "INSERT INTO channel_group (provider_id, name, sort_order) VALUES (?, 'Sports', 0)",
            (pid,),
        ).lastrowid
        cid = _channel(conn, pid, "a", "Alpha", 0)
        conn.execute("UPDATE channel SET group_id = ? WHERE id = ?", (gid, cid))
        news_gid = conn.execute(
            "INSERT INTO channel_group (provider_id, name, sort_order) VALUES (?, 'News', 1)",
            (pid,),
        ).lastrowid
        _channel(conn, pid, "b", "Beta", 1)  # outside the vanishing group, no group
        cid_c = _channel(conn, pid, "c", "Gamma", 2)  # in a different, surviving group
        conn.execute("UPDATE channel SET group_id = ? WHERE id = ?", (news_gid, cid_c))
        window = GuideWindow('script-kodimate-guide.xml', '/addon', 'Main', '1080i',
                              conn=conn, group_id=gid)
        window.onInit()
        panel = window.getControl(win_guide.PANEL_LIST_ID)
        assert [item.getLabel() for item in panel._items] == [
            'String 32038', 'String 32039', 'P1', 'Sports', 'News',
        ]
        panel.selectItem(3)  # 'Sports'

        conn.execute("UPDATE channel SET stale_since = '2026-01-01T00:00:00' WHERE id = ?", (cid,))
        conn.execute("DELETE FROM channel_group WHERE id = ?", (gid,))
        _bump_generation(2)
        _notify_refreshed(window)

        assert window.getProperty('guide_filter') == 'News'
        labels = [item.getLabel() for item in panel._items]
        assert 'Sports' not in labels
        assert labels[panel.getSelectedPosition()] == 'News'
        assert panel.getListItem(panel.getSelectedPosition()).getProperty('active') == '1'
        channel_labels = [item.getLabel() for item in window.getControl(CHANNEL_LIST_ID)._items]
        assert channel_labels == ['Gamma']
    finally:
        conn.close()


def test_left_on_rail_is_a_no_op(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))
        assert window._zone == 'rail'
        assert window.getFocusId() == win_guide.RAIL_LIVETV_ID
    finally:
        conn.close()




def test_right_from_column_enters_grid_with_cell_highlighted_at_travel_axis(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        eid = _epg_source(conn, pid)
        window = _window(conn)
        viewport_start = window._viewport_start
        _programme(conn, eid, "x1", guide.format_iso(viewport_start),
                   guide.format_iso(viewport_start + timedelta(hours=1)), "Show A")
        window._load_programmes()
        window._relayout()

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))

        assert window._zone == 'grid'
        assert window.getFocusId() == CHANNEL_LIST_ID
        cell = window._row_cells[0][0]
        image, _label, _desc = window._pool[0][cell['pool_index']]
        assert image._color_diffuse == 'FF116EB9'
    finally:
        conn.close()


def test_no_cell_highlighted_while_in_column_zone(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        eid = _epg_source(conn, pid)
        window = _window(conn)
        viewport_start = window._viewport_start
        _programme(conn, eid, "x1", guide.format_iso(viewport_start),
                   guide.format_iso(viewport_start + timedelta(hours=1)), "Show A")
        window._load_programmes()
        window._relayout()

        for image, _label, _desc in window._pool[0]:
            if image.isVisible():
                assert image._color_diffuse != 'FF116EB9'
    finally:
        conn.close()


def test_back_from_grid_opens_groups_list_and_clears_the_cursor(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        eid = _epg_source(conn, pid)
        window = _window(conn)
        viewport_start = window._viewport_start
        _programme(conn, eid, "x1", guide.format_iso(viewport_start),
                   guide.format_iso(viewport_start + timedelta(hours=1)), "Show A")
        window._load_programmes()
        window._relayout()
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))  # column -> grid, cell 0
        closed = []
        window.close = lambda: closed.append(True)

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))

        assert closed == []
        assert window._zone == 'panel'
        assert window.getProperty('panel_mode') == 'groups'
        assert window.getFocusId() == win_guide.PANEL_LIST_ID
        cell = window._row_cells[0][0]
        image, _label, _desc = window._pool[0][cell['pool_index']]
        assert image._color_diffuse != 'FF116EB9'
        assert window.getProperty('hint1_verb') == 'String 32142'
        assert window.getProperty('hint2_texture') == 'hint_back.png'
    finally:
        conn.close()


def test_left_from_non_first_cell_still_moves_cursor(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        eid = _epg_source(conn, pid)
        window = _window(conn)
        viewport_start = window._viewport_start
        _programme(conn, eid, "x1", guide.format_iso(viewport_start),
                   guide.format_iso(viewport_start + timedelta(hours=1)), "Show A")
        _programme(conn, eid, "x1", guide.format_iso(viewport_start + timedelta(hours=1)),
                   guide.format_iso(viewport_start + timedelta(hours=2)), "Show B")
        window._load_programmes()
        window._relayout()
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))  # grid, cell 0
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))  # cell 1 (Show B)

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))

        assert window._zone == 'grid'
        assert window._cursor_time == viewport_start
    finally:
        conn.close()


def test_up_down_ignored_while_zone_is_rail(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        _channel(conn, pid, "b", "Beta", 1)
        window = _window(conn)
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))
        list_control = window.getControl(CHANNEL_LIST_ID)
        selected_before = list_control.getSelectedPosition()

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_DOWN))

        assert list_control.getSelectedPosition() == selected_before
    finally:
        conn.close()


def test_ok_on_column_row_plays_live_with_channel_snapshot(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window, dialog_cls, playback_cls = _guide_window_with_fakes(conn, None)
        assert window._zone == 'column'

        window.onClick(CHANNEL_LIST_ID)

        assert playback_cls.opened_with is not None
        assert playback_cls.opened_with['snapshot']['channel_key'] == 'a'
        assert dialog_cls.opened_with is None
    finally:
        conn.close()


def test_focus_reasserted_after_playback_closes_with_no_focused_control(tmp_path):
    # Focus robustness (real-Kodi regression): if the modal that closed
    # left no control focused (e.g. PlaybackWindow closing itself after a
    # stream failure without Kodi re-running onInit), the Guide must still
    # come back with a focused control.
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window, dialog_cls, playback_cls = _guide_window_with_fakes(conn, None)

        class _NoFocusPlayback(object):
            @classmethod
            def open(cls, **kwargs):
                window._focus_id = 0
                return cls()

        window.playback_cls = _NoFocusPlayback

        window.onClick(CHANNEL_LIST_ID)

        assert window.getFocusId() == CHANNEL_LIST_ID
    finally:
        conn.close()


def test_ok_on_catchup_rail_opens_stubbed_catchup_browser_and_defers_generation_change(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)

        calls = []

        class _FakeCatchup(object):
            @classmethod
            def open(cls, **kwargs):
                calls.append(kwargs)
                conn.execute("UPDATE channel SET name = 'Alpha2' WHERE channel_key = 'a'")
                _bump_generation(2)
                _notify_refreshed(window)
                return cls()

        window.catchup_cls = _FakeCatchup
        list_control = window.getControl(CHANNEL_LIST_ID)
        assert list_control.getListItem(0).getLabel() == 'Alpha'

        window.onClick(win_guide.RAIL_CATCHUP_ID)

        assert calls and calls[0]['conn'] is conn
        assert list_control.getListItem(0).getLabel() == 'Alpha2'
    finally:
        conn.close()


def test_ok_on_settings_rail_opens_addon_settings(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)
        xbmcaddon.open_settings_calls[:] = []

        window.onClick(win_guide.RAIL_SETTINGS_ID)

        assert xbmcaddon.open_settings_calls == [True]
    finally:
        conn.close()


def test_ok_on_settings_rail_defers_generation_change_until_after(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)
        xbmcaddon.open_settings_calls[:] = []

        def _bumping_open_settings(self):
            xbmcaddon.open_settings_calls.append(True)
            conn.execute("UPDATE channel SET name = 'Alpha2' WHERE channel_key = 'a'")
            _bump_generation(2)
            _notify_refreshed(window)

        monkeypatch.setattr(xbmcaddon.Addon, 'openSettings', _bumping_open_settings)
        list_control = window.getControl(CHANNEL_LIST_ID)
        assert list_control.getListItem(0).getLabel() == 'Alpha'

        window.onClick(win_guide.RAIL_SETTINGS_ID)

        assert xbmcaddon.open_settings_calls == [True]
        assert list_control.getListItem(0).getLabel() == 'Alpha2'
    finally:
        conn.close()


def test_skin_pins_rail_and_channel_list_horizontal_navigation_to_self():
    tree = ET.parse(_SKIN_XML)
    controls_by_id = {}
    for control in tree.getroot().iter('control'):
        control_id = control.get('id')
        if control_id is not None:
            controls_by_id[control_id] = control
    for control_id in ('601', '602', '603', '500', '520', '521', '522'):
        control = controls_by_id[control_id]
        assert control.find('onleft').text == control_id
        assert control.find('onright').text == control_id


def test_skin_panel_is_permanent_with_no_open_state():
    with open(_SKIN_XML) as f:
        xml_text = f.read()
    assert 'rail_open' not in xml_text
    assert 'panel_open' not in xml_text
    tree = ET.parse(_SKIN_XML)
    ids = {c.get('id') for c in tree.getroot().iter('control') if c.get('id') is not None}
    assert {'520', '521', '522'} <= ids


def _skin_ids():
    return {c.get('id'): c for c in ET.parse(_SKIN_XML).getroot().iter('control') if c.get('id')}


def _xy_wh(control):
    return tuple(int(control.findtext(tag)) for tag in ('posx', 'posy', 'width', 'height'))


def test_skin_channel_panel_header_shows_filter_and_moves_down_into_the_shown_list():
    header = _skin_ids()[str(win_guide.PANEL_HEADER_ID)]
    assert header.get('type') == 'button'
    assert header.findtext('label') == '$INFO[Window.Property(guide_filter)]'
    assert _xy_wh(header) == (win_guide._PANEL_X, 69, win_guide._PANEL_WIDTH, 65)
    downs = [(d.get('condition'), d.text) for d in header.findall('ondown')]
    assert downs == [('String.IsEqual(Window.Property(panel_mode),groups)', '520'), (None, '522')]


def test_skin_channel_rows_and_groups_list_share_the_rect_and_switch_on_panel_mode():
    ids = _skin_ids()
    rows = ids[str(win_guide.PANEL_CHANNELS_ID)]
    groups = ids[str(win_guide.PANEL_LIST_ID)]
    for control in (rows, groups):
        x, y, width, _height = _xy_wh(control)
        assert (x, y, width) == (win_guide._PANEL_X, 134, win_guide._PANEL_WIDTH)
        assert control.findtext('onup') == str(win_guide.PANEL_HEADER_ID)
    assert rows.findtext('visible') == '!String.IsEqual(Window.Property(panel_mode),groups)'
    assert groups.findtext('visible') == 'String.IsEqual(Window.Property(panel_mode),groups)'
    assert rows.find('itemlayout').get('height') == '63'
    text = ET.tostring(rows, encoding='unicode')
    for needle in ('ListItem.Property(number)', 'ListItem.Property(initials)', 'ListItem.Property(logo)',
                   'ListItem.Property(playing)', 'ff2d3134', 'ff126cb5', 'ff1e96e6'):
        assert needle in text


def test_focus_channel_id_outside_filtered_rows_defaults_to_first_row(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        cid_a = _channel(conn, pid, "a", "Alpha", 0)
        _channel(conn, pid, "b", "Beta", 1)
        window = GuideWindow('script-kodimate-guide.xml', '/addon', 'Main', '1080i',
                              conn=conn, favourites=True, focus_channel_id=cid_a)
        window.onInit()
        assert window._channel_rows == []
        assert window.getControl(CHANNEL_LIST_ID).getSelectedPosition() == -1
        assert window._top_row == 0
    finally:
        conn.close()


# -- Programme detail strip (issue #54) --------------------------------------

def test_strip_properties_after_init_for_programme_airing_now(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        cid = _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        conn.execute(
            "UPDATE channel SET catchup_days = 3, logo_url = 'http://x/alpha.png' WHERE id = ?",
            (cid,),
        )
        eid = _epg_source(conn, pid)
        now = datetime.utcnow()
        start = now - timedelta(minutes=30)
        end = now + timedelta(minutes=30)
        _programme(conn, eid, "x1", guide.format_iso(start), guide.format_iso(end),
                   "Current Show", "About the current show")

        class _LocalGuideWindow(GuideWindow):
            _tz = timezone(timedelta(hours=9, minutes=30))

        window = _LocalGuideWindow('script-kodimate-guide.xml', '/addon', 'Main', '1080i', conn=conn)
        window.onInit()

        assert window.getProperty('strip_channel_name') == 'Alpha'
        assert window.getProperty('strip_channel_number') == '0'
        assert window.getProperty('strip_channel_logo') == 'http://x/alpha.png'
        # No programme icon on this row: strip_image stays empty and the
        # skin draws the channel logo itself, centred and not stretched.
        assert window.getProperty('strip_image') == ''
        assert window.getProperty('strip_title') == 'Current Show'
        assert window.getProperty('strip_description') == 'About the current show'
        assert window.getProperty('strip_live') == '1'
        # A currently-airing programme is 'live', not 'past_playable' --
        # LIVE and Catch-up are mutually exclusive, driven by state.
        assert window.getProperty('strip_catchup') == ''
        assert int(window.getProperty('strip_progress')) > 0
        assert window.getProperty('strip_remaining') != ''

        start_local = guide.utc_to_local(start, tz=window._tz)
        end_local = guide.utc_to_local(end, tz=window._tz)
        expected_times = '%s - %s (1h)' % (start_local.strftime('%H:%M'), end_local.strftime('%H:%M'))
        assert window.getProperty('strip_times') == expected_times
        assert window.getProperty('strip_date').startswith('String 32130')
    finally:
        conn.close()


def test_strip_live_and_catchup_are_mutually_exclusive_for_live_programme(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        cid = _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        conn.execute("UPDATE channel SET catchup_days = 3 WHERE id = ?", (cid,))
        eid = _epg_source(conn, pid)
        now = datetime.utcnow()
        start = now - timedelta(minutes=30)
        end = now + timedelta(minutes=30)
        _programme(conn, eid, "x1", guide.format_iso(start), guide.format_iso(end), "Current Show")
        window = _window(conn)

        assert window.getProperty('strip_live') == '1'
        assert window.getProperty('strip_catchup') == ''
    finally:
        conn.close()


def test_strip_shows_catchup_not_live_for_past_playable_programme(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        cid = _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        conn.execute("UPDATE channel SET catchup_days = 3 WHERE id = ?", (cid,))
        eid = _epg_source(conn, pid)
        window = _window(conn)
        now = datetime.utcnow()
        past_start = now - timedelta(hours=2)
        past_end = now - timedelta(hours=1)
        _programme(conn, eid, "x1", guide.format_iso(past_start), guide.format_iso(past_end),
                   "Past Show")
        window._load_programmes()

        # Put the cursor directly on the past cell rather than depending on
        # viewport-scrolling navigation to land exactly on it.
        window._zone = 'grid'
        window._cursor_time = past_start
        window._update_strip()

        assert window.getProperty('strip_title') == 'Past Show'
        assert window.getProperty('strip_live') == ''
        assert window.getProperty('strip_catchup') == '1'
    finally:
        conn.close()


def test_strip_no_catchup_for_past_programme_without_catchup_window(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        eid = _epg_source(conn, pid)
        window = _window(conn)
        now = datetime.utcnow()
        past_start = now - timedelta(hours=2)
        past_end = now - timedelta(hours=1)
        _programme(conn, eid, "x1", guide.format_iso(past_start), guide.format_iso(past_end),
                   "Past Show")
        window._load_programmes()

        window._zone = 'grid'
        window._cursor_time = past_start
        window._update_strip()

        assert window.getProperty('strip_title') == 'Past Show'
        assert window.getProperty('strip_live') == ''
        assert window.getProperty('strip_catchup') == ''
    finally:
        conn.close()


def test_strip_image_uses_programme_icon_over_channel_logo(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        cid = _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        conn.execute("UPDATE channel SET logo_url = 'http://x/alpha.png' WHERE id = ?", (cid,))
        eid = _epg_source(conn, pid)
        viewport_start = guide.round_down_30_local(datetime.utcnow(), None)
        conn.execute(
            "INSERT INTO programme (epg_source_id, xmltv_channel_id, start, end, title, icon_url) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (eid, "x1", guide.format_iso(viewport_start),
             guide.format_iso(viewport_start + timedelta(hours=1)), "Show A", "http://x/show-a.png"),
        )
        window = _window(conn)

        assert window.getProperty('strip_image') == 'http://x/show-a.png'
    finally:
        conn.close()


def test_strip_image_empty_when_no_icon_and_no_channel_logo(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)

        assert window.getProperty('strip_image') == ''
    finally:
        conn.close()


def test_strip_remaining_falls_back_to_bare_duration_when_string_not_loaded(tmp_path, monkeypatch):
    # issue #54 follow-up: if strings.po's #32129 hasn't loaded yet,
    # getLocalizedString(32129) can return a plain '' with no '%s' --
    # '' % duration raises TypeError in real Python, which must not abort
    # onInit.
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        eid = _epg_source(conn, pid)
        now = datetime.utcnow()
        start = now - timedelta(minutes=30)
        end = now + timedelta(minutes=30)
        _programme(conn, eid, "x1", guide.format_iso(start), guide.format_iso(end), "Current Show")

        real_get = xbmcaddon.Addon.getLocalizedString

        def _flaky_get(self, string_id):
            if string_id == win_guide._STR_REMAINING:
                return ''
            return real_get(self, string_id)

        monkeypatch.setattr(xbmcaddon.Addon, 'getLocalizedString', _flaky_get)

        window = _window(conn)  # must not raise

        assert window.getProperty('strip_remaining') == guide.format_duration_short(30 * 60)
    finally:
        conn.close()


def test_strip_channel_with_no_programmes_shows_no_information(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)

        assert window.getProperty('strip_title') == 'String 32083'
        assert window.getProperty('strip_times') == ''
        assert window.getProperty('strip_live') == ''
        assert window.getProperty('strip_hd') == ''
        assert window.getProperty('strip_catchup') == ''
    finally:
        conn.close()


def test_strip_no_programme_shows_no_badges_even_when_channel_qualifies(tmp_path):
    # issue #54: "A channel with no programme shows 'No information' and no
    # badges" -- an HD-named, catch-up-enabled channel must not leak its HD
    # or Catch-up badge (or LIVE) onto the strip when there is no programme
    # under the cursor.
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        cid = _channel(conn, pid, "a", "Alpha HD", 0)
        conn.execute("UPDATE channel SET catchup_days = 3 WHERE id = ?", (cid,))
        window = _window(conn)

        assert window.getProperty('strip_title') == 'String 32083'
        assert window.getProperty('strip_live') == ''
        assert window.getProperty('strip_hd') == ''
        assert window.getProperty('strip_catchup') == ''
    finally:
        conn.close()


def test_strip_no_badges_in_gap_between_programmes(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        cid = _channel(conn, pid, "a", "Alpha HD", 0, epg_channel_id="x1")
        conn.execute("UPDATE channel SET catchup_days = 3 WHERE id = ?", (cid,))
        eid = _epg_source(conn, pid)
        window = _window(conn)
        viewport_start = window._viewport_start
        # Programme ends well before the cursor time (viewport_start), so
        # the cursor sits in the trailing gap.
        _programme(conn, eid, "x1", guide.format_iso(viewport_start - timedelta(hours=1)),
                   guide.format_iso(viewport_start - timedelta(minutes=30)), "Before")
        window._load_programmes()
        window._relayout()

        assert window.getProperty('strip_title') == 'String 32083'
        assert window.getProperty('strip_live') == ''
        assert window.getProperty('strip_hd') == ''
        assert window.getProperty('strip_catchup') == ''
    finally:
        conn.close()


def test_strip_hd_flag_set_for_hd_channel_name(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha HD", 0, epg_channel_id="x1")
        _channel(conn, pid, "b", "Beta", 1)
        eid = _epg_source(conn, pid)
        window = _window(conn)
        viewport_start = window._viewport_start
        _programme(conn, eid, "x1", guide.format_iso(viewport_start),
                   guide.format_iso(viewport_start + timedelta(hours=1)), "Show A")
        window._load_programmes()
        window._relayout()

        assert window.getProperty('strip_hd') == '1'

        window.getControl(CHANNEL_LIST_ID).selectItem(1)
        window._handle_vertical_move()

        assert window.getProperty('strip_hd') == ''
    finally:
        conn.close()


def test_strip_follows_focused_row_after_down(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        _channel(conn, pid, "b", "Beta", 1, epg_channel_id="x2")
        eid = _epg_source(conn, pid)
        window = _window(conn)
        viewport_start = window._viewport_start
        _programme(conn, eid, "x2", guide.format_iso(viewport_start),
                   guide.format_iso(viewport_start + timedelta(hours=1)), "Beta Show")
        window._load_programmes()
        window._relayout()

        window.getControl(CHANNEL_LIST_ID).selectItem(1)
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_DOWN))

        assert window.getProperty('strip_channel_name') == 'Beta'
        assert window.getProperty('strip_title') == 'Beta Show'
    finally:
        conn.close()


def test_strip_follows_cursor_into_future_cell_on_right(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        eid = _epg_source(conn, pid)
        window = _window(conn)
        viewport_start = window._viewport_start
        _programme(conn, eid, "x1", guide.format_iso(viewport_start),
                   guide.format_iso(viewport_start + timedelta(hours=1)), "Show A")
        _programme(conn, eid, "x1", guide.format_iso(viewport_start + timedelta(hours=1)),
                   guide.format_iso(viewport_start + timedelta(hours=2)), "Show B")
        window._load_programmes()
        window._relayout()

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))  # column -> grid, cell 0
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))  # cell 0 -> cell 1 (future)

        assert window.getProperty('strip_title') == 'Show B'
        assert window.getProperty('strip_live') == ''
        assert window.getProperty('strip_remaining') == ''
    finally:
        conn.close()


def test_strip_shows_first_row_after_applying_group(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn, name="P1")
        gid = conn.execute(
            "INSERT INTO channel_group (provider_id, name, sort_order) VALUES (?, 'Sports', 0)",
            (pid,),
        ).lastrowid
        _channel(conn, pid, "a", "Alpha", 0)
        cid_b = _channel(conn, pid, "b", "Beta", 1, epg_channel_id="x2")
        conn.execute("UPDATE channel SET group_id = ? WHERE id = ?", (gid, cid_b))
        eid = _epg_source(conn, pid)
        window = _window(conn)
        viewport_start = window._viewport_start
        _programme(conn, eid, "x2", guide.format_iso(viewport_start),
                   guide.format_iso(viewport_start + timedelta(hours=1)), "Beta Show")
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))  # column -> panel
        panel = window.getControl(win_guide.PANEL_LIST_ID)
        panel.selectItem(3)  # 'Sports'

        window.onClick(win_guide.PANEL_LIST_ID)

        assert window.getProperty('strip_channel_name') == 'Beta'
        assert window.getProperty('strip_title') == 'Beta Show'
    finally:
        conn.close()


def test_strip_shows_renamed_programme_after_generation_refresh(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        eid = _epg_source(conn, pid)
        window = _window(conn)
        now = datetime.utcnow()
        start = now - timedelta(minutes=30)
        end = now + timedelta(minutes=30)
        pid_row = _programme(conn, eid, "x1", guide.format_iso(start), guide.format_iso(end), "Old Title")
        window._load_programmes()
        window._relayout()

        conn.execute("UPDATE programme SET title = 'New Title' WHERE epg_source_id = ?", (eid,))
        _bump_generation(2)
        _notify_refreshed(window)

        assert window.getProperty('strip_title') == 'New Title'
    finally:
        conn.close()


def test_strip_property_names_appear_in_skin():
    with open(_SKIN_XML) as f:
        xml_text = f.read()
    for prop in (
        'strip_title', 'strip_live', 'strip_hd', 'strip_catchup',
        'strip_times', 'strip_remaining', 'strip_description',
        'strip_channel_logo', 'strip_channel_name', 'strip_date',
    ):
        assert prop in xml_text
    assert 'System.Time' in xml_text


def _strip_group():
    # The strip is the top-level group holding the progress fill (531).
    root = ET.parse(_SKIN_XML).getroot()
    for group in root.find('controls').findall('control'):
        if group.get('type') == 'group' and any(
                c.get('id') == str(win_guide._STRIP_PROGRESS_FILL_ID) for c in group.iter('control')):
            return group
    raise AssertionError('strip group not found')


def test_skin_strip_has_no_panel_and_no_placeholder_tiles():
    strip = _strip_group()
    diffuses = [c.findtext('colordiffuse') for c in strip.iter('control')]
    assert 'ff181818' not in diffuses
    for texture in strip.iter('texture'):
        # A transparent fallback (bug: failed logo keeps the last one) is
        # not a placeholder tile.
        assert texture.get('fallback') in (None, 'transparent.png')
    root = ET.parse(_SKIN_XML).getroot()
    assert root.findtext('backgroundcolor') == 'ff0e0e10'


def test_skin_strip_preview_draws_logo_at_most_half_the_slot():
    strip = _strip_group()
    images = [c for c in strip.findall('control') if c.get('type') == 'image']
    preview = images[0]
    slot_w, slot_h = int(preview.findtext('width')), int(preview.findtext('height'))
    assert (slot_w, slot_h) == (376, 214)
    logo = next(c for c in images if 'strip_channel_logo' in (c.findtext('texture') or ''))
    assert logo.findtext('aspectratio') == 'keep'
    assert int(logo.findtext('width')) <= slot_w // 2
    assert int(logo.findtext('height')) <= slot_h // 2
    # Centred in the slot.
    assert int(logo.findtext('posx')) - int(preview.findtext('posx')) == (slot_w - int(logo.findtext('width'))) // 2
    assert int(logo.findtext('posy')) - int(preview.findtext('posy')) == (slot_h - int(logo.findtext('height'))) // 2


def test_skin_strip_progress_track_matches_progress_width_constant():
    strip = _strip_group()
    fill = next(c for c in strip.iter('control') if c.get('id') == str(win_guide._STRIP_PROGRESS_FILL_ID))
    track = next(c for c in strip.iter('control')
                 if c.get('type') == 'image' and c.findtext('posx') == fill.findtext('posx')
                 and c.get('id') is None)
    assert int(track.findtext('width')) == win_guide._STRIP_PROGRESS_WIDTH


def test_strip_progress_fill_width_scales_to_the_372_px_track(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        eid = _epg_source(conn, pid)
        now = datetime.utcnow()
        _programme(conn, eid, "x1", guide.format_iso(now - timedelta(minutes=30)),
                   guide.format_iso(now + timedelta(minutes=30)), "Current Show")
        window = _window(conn)

        assert win_guide._STRIP_PROGRESS_WIDTH == 372
        progress = int(window.getProperty('strip_progress'))
        fill = window.getControl(win_guide._STRIP_PROGRESS_FILL_ID)
        assert fill.getWidth() == int(372 * progress / 100.0)
    finally:
        conn.close()


def test_skin_header_date_label_shares_time_labels_rect_alignment():
    root = ET.parse(_SKIN_XML).getroot()
    by_id = {c.get('id'): c for c in root.iter('control') if c.get('id')}
    date_label = by_id[str(win_guide._HEADER_DATE_LABEL_ID)]
    for control_id in win_guide._HEADER_LABEL_IDS + win_guide._HEADER_NOW_LABEL_IDS:
        label = by_id[str(control_id)]
        for tag in ('posy', 'height', 'aligny'):
            assert label.findtext(tag) == date_label.findtext(tag), (control_id, tag)


def test_skin_now_badge_is_a_red_pill_of_the_badge_size():
    root = ET.parse(_SKIN_XML).getroot()
    by_id = {c.get('id'): c for c in root.iter('control') if c.get('id')}
    image = by_id[str(win_guide._NOW_BADGE_IMAGE_ID)]
    assert image.findtext('texture') == 'pill.png'
    assert image.findtext('colordiffuse') == 'ffd33133'
    for control_id in (win_guide._NOW_BADGE_IMAGE_ID, win_guide._NOW_BADGE_LABEL_ID):
        control = by_id[str(control_id)]
        assert int(control.findtext('width')) == win_guide._NOW_BADGE_WIDTH
        assert int(control.findtext('height')) == win_guide._NOW_BADGE_HEIGHT


def test_skin_rounded_textures_exist():
    media_dir = os.path.join(os.path.dirname(_SKIN_XML), '..', 'media')
    for name in ('pill.png', 'rounded.png', 'rounded_outline.png'):
        assert os.path.isfile(os.path.join(media_dir, name)), name


# -- EPG grid polish (issue #55) ---------------------------------------------

def test_progress_bar_visible_only_for_cell_spanning_now(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        eid = _epg_source(conn, pid)
        window = _window(conn)
        now = datetime.utcnow()
        # Anchor the viewport comfortably ahead of `now` so the "Past show"
        # segment can't be squeezed to nothing by real-clock/30-min-boundary
        # timing luck.
        viewport_start = guide.round_down_30_local(now - timedelta(hours=1), window._tz)
        window._viewport_start = viewport_start
        _programme(conn, eid, "x1", guide.format_iso(viewport_start),
                   guide.format_iso(now - timedelta(minutes=10)), "Past show")
        _programme(conn, eid, "x1", guide.format_iso(now - timedelta(minutes=10)),
                   guide.format_iso(now + timedelta(minutes=10)), "Now show")
        _programme(conn, eid, "x1", guide.format_iso(now + timedelta(minutes=10)),
                   guide.format_iso(viewport_start + timedelta(hours=3)), "Future show")
        window._load_programmes()
        window._relayout()

        cells = window._row_cells[0]
        assert [c['title'] for c in cells] == ['Past show', 'Now show', 'Future show']
        past_cell, now_cell, future_cell = cells
        assert window._progress_pool[0][past_cell['pool_index']].isVisible() is False
        assert window._progress_pool[0][future_cell['pool_index']].isVisible() is False
        progress_image = window._progress_pool[0][now_cell['pool_index']]
        assert progress_image.isVisible() is True
        cell_image = window._pool[0][now_cell['pool_index']][0]
        assert 0 < progress_image.getWidth() < cell_image.getWidth()
    finally:
        conn.close()


def test_progress_bar_hidden_for_no_information_filler_cell(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)
        cells = window._row_cells[0]
        assert cells[0]['filler'] is True
        progress_image = window._progress_pool[0][cells[0]['pool_index']]
        assert progress_image.isVisible() is False
    finally:
        conn.close()


def test_header_now_slot_and_label_set_when_now_in_viewport(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)
        now = datetime.utcnow()
        expected_slot = guide.header_now_slot(window._viewport_start, now)
        assert window.getProperty('guide_header_now') == str(expected_slot)
        assert window.getProperty('guide_now_label') == guide.utc_to_local(now, window._tz).strftime('%H:%M')
    finally:
        conn.close()


def test_now_badge_sits_in_time_row_centred_on_now_line(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    try:
        # Mid-slot, away from either edge, so the badge is not clamped.
        monkeypatch.setattr(win_guide, 'datetime', _FakeDatetime)
        _FakeDatetime._now = datetime(2026, 11, 6, 12, 40)
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)

        badge_image = window.getControl(win_guide._NOW_BADGE_IMAGE_ID)
        badge_label = window.getControl(win_guide._NOW_BADGE_LABEL_ID)
        assert badge_image.getY() == win_guide._NOW_BADGE_Y
        assert badge_label.getY() == win_guide._NOW_BADGE_Y
        assert badge_image.getX() == window.now_line.getX() - win_guide._NOW_BADGE_WIDTH // 2
        assert badge_label.getX() == window.now_line.getX() - win_guide._NOW_BADGE_WIDTH // 2
    finally:
        conn.close()


def test_now_badge_is_vertically_centred_in_the_time_header():
    assert win_guide._NOW_BADGE_Y == (
        win_guide._HEADER_Y + (win_guide._HEADER_HEIGHT - win_guide._NOW_BADGE_HEIGHT) // 2)


def test_now_line_is_live_red(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)

        assert window.now_line._color_diffuse == 'FFD33133'
    finally:
        conn.close()


def test_header_band_and_date_label_span_the_channel_column_and_timeline(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)

        column_x = win_guide._COLUMN_X
        band = window.getControl(win_guide._HEADER_BAND_ID)
        date_label = window.getControl(win_guide._HEADER_DATE_LABEL_ID)
        assert (band.getX(), band.getY()) == (column_x, win_guide._HEADER_Y)
        assert band.getWidth() == win_guide._GRID_X + win_guide._GRID_WIDTH - column_x
        # Same y as the time labels, so (with the skin's shared height and
        # aligny) the day label sits on their baseline.
        time_label = window.getControl(win_guide._HEADER_LABEL_IDS[0])
        assert date_label.getY() == time_label.getY() == win_guide._HEADER_Y
        assert date_label.getX() == column_x + win_guide._HEADER_DATE_INSET
        # The day label ends where the timeline starts.
        assert date_label.getX() + date_label.getWidth() == win_guide._GRID_X
    finally:
        conn.close()


def test_header_now_slot_and_label_empty_when_viewport_jumped_away(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)
        window._skip_viewport(guide.SKIP_HOURS)
        assert window.getProperty('guide_header_now') == ''
        assert window.getProperty('guide_now_label') == ''
    finally:
        conn.close()


def test_playing_property_set_only_on_matching_channel_row(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        _channel(conn, pid, "b", "Beta", 1)
        autoplay.remember_last_channel(conn, pid, "b")
        window = _window(conn)
        control = window.getControl(CHANNEL_LIST_ID)
        assert control.getListItem(0).getProperty('playing') == '0'
        assert control.getListItem(1).getProperty('playing') == '1'
    finally:
        conn.close()


def test_playing_property_survives_generation_refresh(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        _channel(conn, pid, "b", "Beta", 1)
        autoplay.remember_last_channel(conn, pid, "b")
        window = _window(conn)

        _bump_generation(2)
        _notify_refreshed(window)

        control = window.getControl(CHANNEL_LIST_ID)
        assert control.getListItem(1).getProperty('playing') == '1'
    finally:
        conn.close()


def test_playing_property_all_zero_when_no_last_channel_stored(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)
        control = window.getControl(CHANNEL_LIST_ID)
        assert control.getListItem(0).getProperty('playing') == '0'
    finally:
        conn.close()


# -- Remote-hint bar, Info action, long-press Favourite (issue #56) ---------

def test_hint_bar_matches_column_zone_after_init(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)
        addon = xbmcaddon.Addon()
        assert window.getProperty('hint_bar') == guide.hint_text('column', addon.getLocalizedString)
    finally:
        conn.close()


def test_hint_bar_matches_grid_zone_after_right(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)
        window._handle_right()
        addon = xbmcaddon.Addon()
        assert window.getProperty('hint_bar') == guide.hint_text('grid', addon.getLocalizedString)
    finally:
        conn.close()


def test_hint_bar_matches_panel_zone_after_left(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)
        window._handle_left()
        addon = xbmcaddon.Addon()
        assert window.getProperty('hint_bar') == guide.hint_text('panel', addon.getLocalizedString)
    finally:
        conn.close()


def test_hint_bar_restored_after_returning_from_panel(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)
        window._handle_left()  # column -> panel, channels mode
        window._handle_right()  # selects the highlighted channel row -> column
        addon = xbmcaddon.Addon()
        assert window.getProperty('hint_bar') == guide.hint_text('column', addon.getLocalizedString)
    finally:
        conn.close()


def test_hint_bar_hidden_during_modal_and_restored_after(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window, dialog_cls, playback_cls = _guide_window_with_fakes(conn, None)
        captured = {}

        class _Playback(_FakePlaybackWindow):
            @classmethod
            def open(cls, **kwargs):
                captured['hint_bar'] = window.getProperty('hint_bar')
                cls.opened_with = kwargs
                return cls()

        window.playback_cls = _Playback

        window.onClick(CHANNEL_LIST_ID)

        assert captured['hint_bar'] == ''
        addon = xbmcaddon.Addon()
        assert window.getProperty('hint_bar') == guide.hint_text('column', addon.getLocalizedString)
    finally:
        conn.close()


def test_skin_hint_bar_property_appears_in_skin():
    with open(_SKIN_XML) as f:
        xml_text = f.read()
    assert 'Window.Property(hint_bar)' in xml_text


def test_hint_bar_slot_properties_after_init(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)
        addon = xbmcaddon.Addon()
        assert window.getProperty('hint1_icon') == 'OK'
        assert window.getProperty('hint1_key') == ''
        assert window.getProperty('hint1_verb') == addon.getLocalizedString(guide.STR_HINT_WATCH)
        assert window.getProperty('hint1_texture') == 'hint_ok.png'
        assert window.getProperty('hint5_key') == addon.getLocalizedString(guide.STR_HINT_LONG_PRESS)
        assert window.getProperty('hint5_texture') == 'hint_star.png'
    finally:
        conn.close()


def test_hint_bar_slots_4_and_5_cleared_on_channel_rows(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)
        window._handle_left()
        for n in (4, 5):
            assert window.getProperty('hint%d_key' % n) == ''
            assert window.getProperty('hint%d_icon' % n) == ''
            assert window.getProperty('hint%d_texture' % n) == ''
    finally:
        conn.close()


def test_skin_hint_slot_properties_appear_in_skin():
    with open(_SKIN_XML) as f:
        xml_text = f.read()
    for n in range(1, 6):
        for suffix in ('texture', 'key', 'verb'):
            assert 'Window.Property(hint%d_%s)' % (n, suffix) in xml_text


def test_skin_hint_textures_exist():
    media_dir = os.path.join(
        os.path.dirname(_SKIN_XML), '..', 'media',
    )
    for name in (
        'hint_ok.png', 'hint_left.png', 'hint_right.png',
        'hint_lr.png', 'hint_info.png', 'hint_star.png', 'hint_back.png',
    ):
        assert os.path.isfile(os.path.join(media_dir, name)), name


def test_info_on_column_row_opens_dialog_for_current_programme(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        eid = _epg_source(conn, pid)
        window, dialog_cls, playback_cls = _guide_window_with_fakes(conn, None)
        now_snapshot = datetime.utcnow()
        _programme(conn, eid, "x1", guide.format_iso(now_snapshot - timedelta(minutes=10)),
                   guide.format_iso(now_snapshot + timedelta(minutes=10)), "Live Show", "A description")
        window._load_programmes()

        window.onAction(xbmcgui.Action(win_guide._ACTION_SHOW_INFO))

        assert dialog_cls.opened_with is not None
        assert dialog_cls.opened_with['title'] == 'Live Show'
        assert dialog_cls.opened_with['description'] == 'A description'
    finally:
        conn.close()


def test_info_on_cell_opens_dialog_for_that_cells_programme(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        eid = _epg_source(conn, pid)
        window, dialog_cls, playback_cls = _guide_window_with_fakes(conn, None)
        t0 = window._viewport_start
        _programme(conn, eid, "x1", guide.format_iso(t0), guide.format_iso(t0 + timedelta(hours=1)),
                   "Now Show")
        _programme(conn, eid, "x1", guide.format_iso(t0 + timedelta(hours=1)),
                   guide.format_iso(t0 + timedelta(hours=2)), "Future Show")
        window._load_programmes()
        window._zone = 'grid'
        window._relayout()
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))  # cell 0 -> cell 1 (Future Show)

        window.onAction(xbmcgui.Action(win_guide._ACTION_SHOW_INFO))

        assert dialog_cls.opened_with is not None
        assert dialog_cls.opened_with['title'] == 'Future Show'
    finally:
        conn.close()


def test_info_on_row_with_no_current_programme_opens_nothing(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window, dialog_cls, playback_cls = _guide_window_with_fakes(conn, None)

        window.onAction(xbmcgui.Action(win_guide._ACTION_SHOW_INFO))

        assert dialog_cls.opened_with is None
    finally:
        conn.close()


def test_info_on_filler_cell_opens_no_dialog(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window, dialog_cls, playback_cls = _guide_window_with_fakes(conn, None)
        window._zone = 'grid'
        window._relayout()

        window.onAction(xbmcgui.Action(win_guide._ACTION_SHOW_INFO))

        assert dialog_cls.opened_with is None
    finally:
        conn.close()


def test_long_press_ok_toggles_favourite_and_updates_list_item(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)
        control = window.getControl(CHANNEL_LIST_ID)
        assert control.getListItem(0).getProperty('favourite') == '0'

        window.onAction(xbmcgui.Action(win_guide._ACTION_LONG_PRESS_OK))

        rows = channels.list_channels(conn)
        assert rows[0]['favourite'] is True
        control = window.getControl(CHANNEL_LIST_ID)
        assert control.getListItem(0).getProperty('favourite') == '1'
        assert control.getSelectedPosition() == 0

        window.onAction(xbmcgui.Action(win_guide._ACTION_LONG_PRESS_OK))

        rows = channels.list_channels(conn)
        assert rows[0]['favourite'] is False
        control = window.getControl(CHANNEL_LIST_ID)
        assert control.getListItem(0).getProperty('favourite') == '0'
        assert control.getSelectedPosition() == 0
    finally:
        conn.close()


def test_long_press_ok_toggles_favourite_for_grid_row(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        eid = _epg_source(conn, pid)
        window = _window(conn)
        viewport_start = window._viewport_start
        _programme(conn, eid, "x1", guide.format_iso(viewport_start),
                   guide.format_iso(viewport_start + timedelta(hours=1)), "Show A")
        window._load_programmes()
        window._relayout()
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))  # column -> grid, cell 0

        window.onAction(xbmcgui.Action(win_guide._ACTION_LONG_PRESS_OK))

        rows = channels.list_channels(conn)
        assert rows[0]['favourite'] is True
        control = window.getControl(CHANNEL_LIST_ID)
        assert control.getListItem(0).getProperty('favourite') == '1'
        assert window._zone == 'grid'
    finally:
        conn.close()


def test_long_press_favourite_removes_row_under_active_favourites_filter(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        _channel(conn, pid, "b", "Beta", 1)
        channels.set_favourite(conn, pid, "a", True)
        channels.set_favourite(conn, pid, "b", True)
        window = GuideWindow('script-kodimate-guide.xml', '/addon', 'Main', '1080i',
                              conn=conn, favourites=True)
        window.onInit()
        window.getControl(CHANNEL_LIST_ID).selectItem(1)

        window.onAction(xbmcgui.Action(win_guide._ACTION_LONG_PRESS_OK))

        control = window.getControl(CHANNEL_LIST_ID)
        assert len(window._channel_rows) == 1
        assert control.getSelectedPosition() == 0
        addon = xbmcaddon.Addon()
        assert window.getProperty('hint_bar') == guide.hint_text('column', addon.getLocalizedString)
    finally:
        conn.close()




def test_now_tick_moves_marker_without_relayout(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    try:
        monkeypatch.setattr(win_guide, 'datetime', _FakeDatetime)
        _FakeDatetime._now = datetime(2026, 1, 1, 12, 0)
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window_with_scheduler(conn)

        before_now_x = window.now_line.getX()
        before_badge_x = window.getControl(win_guide._NOW_BADGE_IMAGE_ID).getX()
        before_label = window.getProperty('guide_now_label')
        before_header_now = window.getProperty('guide_header_now')
        before_viewport = window._viewport_start
        before_cursor = window._cursor_time
        before_selected = window.getControl(CHANNEL_LIST_ID).getSelectedPosition()

        _FakeDatetime._now = before_viewport + timedelta(minutes=31)
        relayout_calls = []
        monkeypatch.setattr(window, '_relayout', lambda: relayout_calls.append(1))

        window._on_now_tick()

        after_now_x = window.now_line.getX()
        after_badge_x = window.getControl(win_guide._NOW_BADGE_IMAGE_ID).getX()
        assert after_now_x > before_now_x
        assert after_badge_x > before_badge_x
        assert window.getProperty('guide_now_label') != before_label
        assert window.getProperty('guide_header_now') != before_header_now
        assert relayout_calls == []
        assert window._viewport_start == before_viewport
        assert window._cursor_time == before_cursor
        assert window.getControl(CHANNEL_LIST_ID).getSelectedPosition() == before_selected
    finally:
        conn.close()


def test_now_tick_updates_cell_progress(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    try:
        monkeypatch.setattr(win_guide, 'datetime', _FakeDatetime)
        _FakeDatetime._now = datetime(2026, 1, 1, 12, 0)
        pid = _provider(conn)
        _channel(conn, pid, "a", "Ongoing-ch", 0, epg_channel_id="x1")
        _channel(conn, pid, "b", "Ending-ch", 1, epg_channel_id="x2")
        _channel(conn, pid, "c", "Starting-ch", 2, epg_channel_id="x3")
        eid = _epg_source(conn, pid)
        window = _window_with_scheduler(conn)
        t0 = window._viewport_start

        _programme(conn, eid, "x1", guide.format_iso(t0), guide.format_iso(t0 + timedelta(hours=1)), "Ongoing")
        _programme(conn, eid, "x2", guide.format_iso(t0 + timedelta(minutes=-30)),
                   guide.format_iso(t0 + timedelta(minutes=5)), "Ending")
        _programme(conn, eid, "x3", guide.format_iso(t0 + timedelta(minutes=5)),
                   guide.format_iso(t0 + timedelta(minutes=40)), "Starting")
        window._load_programmes()
        window._relayout()

        def _cell_progress_control(row, title):
            for cell in window._row_cells[row]:
                if cell['title'] == title:
                    return window._progress_pool[row][cell['pool_index']]
            raise AssertionError('cell not found: %s' % title)

        ongoing_before = _cell_progress_control(0, 'Ongoing').getWidth()

        _FakeDatetime._now = t0 + timedelta(minutes=10)
        window._on_now_tick()

        ongoing_after = _cell_progress_control(0, 'Ongoing')
        assert ongoing_after.getWidth() > ongoing_before

        ending_control = _cell_progress_control(1, 'Ending')
        assert ending_control.isVisible() is False

        starting_control = _cell_progress_control(2, 'Starting')
        assert starting_control.isVisible() is True
        assert starting_control.getWidth() > 1
    finally:
        conn.close()


def test_now_tick_hides_marker_when_now_leaves_viewport(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    try:
        monkeypatch.setattr(win_guide, 'datetime', _FakeDatetime)
        _FakeDatetime._now = datetime(2026, 1, 1, 12, 0)
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window_with_scheduler(conn)

        _FakeDatetime._now = guide.viewport_end(window._viewport_start) + timedelta(minutes=1)
        window._on_now_tick()

        assert window.now_line.isVisible() is False
        assert window.getProperty('guide_now_label') == ''
        assert window.getProperty('guide_header_now') == ''
    finally:
        conn.close()


def test_now_tick_paused_during_modal(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    try:
        monkeypatch.setattr(win_guide, 'datetime', _FakeDatetime)
        _FakeDatetime._now = datetime(2026, 1, 1, 12, 0)
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window_with_scheduler(conn)

        before_label = window.getProperty('guide_now_label')
        before_header_now = window.getProperty('guide_header_now')
        before_now_x = window.now_line.getX()

        window._enter_modal()
        _FakeDatetime._now = window._viewport_start + timedelta(minutes=31)
        window.scheduler.advance(60)

        assert window.scheduler.pending_count() == 0
        assert window.getProperty('guide_now_label') == before_label
        assert window.getProperty('guide_header_now') == before_header_now
        assert window.now_line.getX() == before_now_x

        window._exit_modal()
        assert window.scheduler.pending_count() == 1
    finally:
        conn.close()


def test_now_tick_stops_on_close(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    try:
        monkeypatch.setattr(win_guide, 'datetime', _FakeDatetime)
        _FakeDatetime._now = datetime(2026, 1, 1, 12, 0)
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window_with_scheduler(conn)

        before_label = window.getProperty('guide_now_label')
        before_header_now = window.getProperty('guide_header_now')
        before_now_x = window.now_line.getX()

        window.close()
        assert window.scheduler.pending_count() == 0

        _FakeDatetime._now = window._viewport_start + timedelta(minutes=31)
        window._on_now_tick()

        assert window.getProperty('guide_now_label') == before_label
        assert window.getProperty('guide_header_now') == before_header_now
        assert window.now_line.getX() == before_now_x
    finally:
        conn.close()


def test_reentrant_oninit_rearms_lost_now_tick(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    try:
        monkeypatch.setattr(win_guide, 'datetime', _FakeDatetime)
        _FakeDatetime._now = datetime(2026, 1, 1, 12, 0)
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window_with_scheduler(conn)

        window._now_tick_timer.cancel()
        window._now_tick_timer = None
        assert window.scheduler.pending_count() == 0

        window.onInit()

        assert window.scheduler.pending_count() == 1
    finally:
        conn.close()


def test_oninit_registers_the_guide_as_the_window_to_bring_forward(tmp_path, monkeypatch):
    # issue #77: a second Kodimate launch activates this window instead of
    # starting a second script.
    from kodimate import ipc
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        monkeypatch.setattr(xbmcgui, '_current_window_id', 13001)
        window = _window(conn)
        assert xbmcgui.Window(10000).getProperty('script.kodimate.front_window') == '13001'
        assert ipc.open_window_ids() == [13001]
        window.close()
    finally:
        conn.close()


def test_reinit_does_not_register_whatever_window_is_active_then(tmp_path, monkeypatch):
    # issue #83: bring_to_front activates the Guide and then Playback in a
    # row; when the Guide's onInit callback runs, Playback may already be
    # the active window.
    from kodimate import ipc
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        monkeypatch.setattr(xbmcgui, '_current_window_id', 13001)
        window = _window(conn)
        ipc.register_window(13002)
        monkeypatch.setattr(xbmcgui, '_current_window_id', 13002)

        window.onInit()

        assert ipc.open_window_ids() == [13001, 13002]
        window.close()
    finally:
        conn.close()


def test_closing_the_guide_unregisters_it(tmp_path, monkeypatch):
    from kodimate import ipc
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        monkeypatch.setattr(xbmcgui, '_current_window_id', 13001)
        window = _window(conn)

        window.close()

        assert ipc.open_window_ids() == []
        assert xbmcgui.Window(10000).getProperty('script.kodimate.front_window') == ''
    finally:
        conn.close()


def test_the_guide_modal_loop_ending_unregisters_it(tmp_path, monkeypatch):
    from kodimate import ipc
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        monkeypatch.setattr(xbmcgui, '_current_window_id', 13001)
        window = _window(conn)

        window._after_modal()

        assert ipc.open_window_ids() == []
    finally:
        conn.close()


# -- empty channel list (Kodi's getSelectedPosition() is -1) ------

def test_empty_guide_with_no_providers_opens_without_error(tmp_path):
    conn = _conn(tmp_path)
    try:
        window = _window_with_scheduler(conn)
        assert window._channel_rows == []
        assert window._top_row == 0
        assert all(cells == [] for cells in window._row_cells)
        assert window.getProperty('strip_channel_name') == ''
        assert window.getProperty('hint_bar') != ''
        assert window._initialised
    finally:
        conn.close()


def test_every_key_on_an_empty_guide_is_a_harmless_no_op(tmp_path):
    conn = _conn(tmp_path)
    try:
        window = _window_with_scheduler(conn)
        action_ids = (
            xbmcgui.ACTION_MOVE_RIGHT, xbmcgui.ACTION_MOVE_RIGHT, xbmcgui.ACTION_MOVE_LEFT,
            xbmcgui.ACTION_MOVE_UP, xbmcgui.ACTION_MOVE_DOWN,
            win_guide._ACTION_PAGE_UP, win_guide._ACTION_PAGE_DOWN,
            win_guide._ACTION_NEXT_ITEM, win_guide._ACTION_PREV_ITEM,
            win_guide._ACTION_REMOTE_0, win_guide._ACTION_SHOW_INFO,
            win_guide._ACTION_LONG_PRESS_OK,
        )
        for zone in ('column', 'grid'):
            window._zone = zone
            for action_id in action_ids:
                window.onAction(xbmcgui.Action(action_id))
                window._zone = zone
            window.onClick(CHANNEL_LIST_ID)
        window._zone = 'panel'
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))
        window.onClick(win_guide.PANEL_LIST_ID)
        window.scheduler.advance(win_guide._NOW_TICK_SECONDS)
        _notify_refreshed(window)
        assert window._channel_rows == []
        assert window._top_row == 0
    finally:
        conn.close()


def test_refresh_that_brings_first_channels_into_an_empty_guide_shows_them(tmp_path):
    conn = _conn(tmp_path)
    try:
        window = _window_with_scheduler(conn)
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        _bump_generation(2)
        _notify_refreshed(window)
        assert [row['name'] for row in window._channel_rows] == ['Alpha']
        assert window.getControl(CHANNEL_LIST_ID).getSelectedPosition() == 0
        assert window._top_row == 0
        assert len(window._row_cells[0]) == 1
        assert window.getProperty('strip_channel_name') == 'Alpha'
    finally:
        conn.close()


def test_refresh_that_empties_the_guide_clears_rows_without_error(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window_with_scheduler(conn)
        conn.execute("UPDATE provider SET enabled = 0")
        _bump_generation(2)
        _notify_refreshed(window)
        assert window._channel_rows == []
        assert all(cells == [] for cells in window._row_cells)
        assert window.getProperty('strip_channel_name') == ''
    finally:
        conn.close()


def test_failed_first_init_closes_the_guide_so_kodimate_can_exit(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    try:
        window = GuideWindow('script-kodimate-guide.xml', '/addon', 'Main', '1080i', conn=conn)
        window.scheduler = FakeScheduler()

        def boom():
            raise RuntimeError('boom')
        monkeypatch.setattr(window, '_relayout', boom)
        closed = []
        monkeypatch.setattr(window, 'close', lambda: closed.append(True))
        window.onInit()
        assert closed == [True]
    finally:
        conn.close()


def test_ui_thread_moves_hold_the_window_lock(tmp_path, monkeypatch):
    # The Monitor thread (_on_generation_change) swaps _channel_rows and
    # programmes under self._lock; the UI-thread handlers that read them and
    # move the viewport must take the same lock.
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window_with_scheduler(conn)
        held = []
        real_load = window._load_programmes

        def spy():
            held.append(window._lock._is_owned())
            real_load()
        monkeypatch.setattr(window, '_load_programmes', spy)
        window._zone = 'grid'
        window.onAction(xbmcgui.Action(win_guide._ACTION_NEXT_ITEM))
        window.onAction(xbmcgui.Action(win_guide._ACTION_REMOTE_0))
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))
        assert held and all(held)
    finally:
        conn.close()


# -- the now badge never covers the day label ---------------------

@pytest.mark.parametrize('minutes', [0, 1, 2, 5])
def test_now_badge_never_starts_left_of_the_timeline(tmp_path, monkeypatch, minutes):
    conn = _conn(tmp_path)
    try:
        monkeypatch.setattr(win_guide, 'datetime', _FakeDatetime)
        _FakeDatetime._now = datetime(2026, 11, 6, 12, 0)
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window_with_scheduler(conn)
        _FakeDatetime._now = window._viewport_start + timedelta(minutes=minutes)
        window._refresh_now_marker()
        badge_image = window.getControl(win_guide._NOW_BADGE_IMAGE_ID)
        badge_label = window.getControl(win_guide._NOW_BADGE_LABEL_ID)
        assert badge_image.getX() >= win_guide._GRID_X
        assert badge_label.getX() == badge_image.getX()
        # The red line itself still marks the true time.
        assert window.now_line.getX() < win_guide._GRID_X + win_guide._NOW_BADGE_WIDTH
    finally:
        conn.close()


def test_now_badge_never_runs_off_the_right_edge(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    try:
        monkeypatch.setattr(win_guide, 'datetime', _FakeDatetime)
        _FakeDatetime._now = datetime(2026, 11, 6, 12, 0)
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window_with_scheduler(conn)
        _FakeDatetime._now = window._viewport_start + timedelta(minutes=179)
        window._refresh_now_marker()
        badge_x = window.getControl(win_guide._NOW_BADGE_IMAGE_ID).getX()
        assert badge_x + win_guide._NOW_BADGE_WIDTH <= 1920
    finally:
        conn.close()


def test_skin_strip_preview_images_hidden_without_their_image():
    # No fallback tiles: with no programme image and no channel logo (or no
    # Channel focused at all) only the preview's backing shows.
    strip = _strip_group()
    previews = [
        control for control in strip.findall('control')
        if control.get('type') == 'image'
        and ('strip_image' in (control.findtext('texture') or '')
             or 'strip_channel_logo' in (control.findtext('texture') or ''))
    ]
    assert len(previews) == 2
    for image in previews:
        prop = 'strip_image' if 'strip_image' in image.findtext('texture') else 'strip_channel_logo'
        assert '!String.IsEmpty(Window.Property(%s))' % prop in image.findtext('visible')
        assert image.find('texture').get('fallback') == 'transparent.png'


def test_skin_logo_and_preview_images_fall_back_to_a_transparent_texture():
    # Kodi keeps the last texture when a new one fails to load (a logo URL
    # that 404s), so without a fallback the strip, the Channel column and
    # the Channel panel would show the previous channel's logo. A fully
    # transparent fallback leaves only the empty tile or backing.
    root, _by_id = _skin_by_id()
    dynamic = [t for t in root.iter('texture') if (t.text or '').startswith('$INFO[')
               and any(p in t.text for p in ('ListItem.Property(logo)', 'strip_channel_logo', 'strip_image'))]
    assert len(dynamic) == 7  # strip preview x2 and logo tile, column x2, panel x2
    for texture in dynamic:
        assert texture.get('fallback') == 'transparent.png', texture.text
    media_dir = os.path.join(os.path.dirname(_SKIN_XML), '..', 'media')
    with open(os.path.join(media_dir, 'transparent.png'), 'rb') as f:
        data = f.read()
    assert data.startswith(b'\x89PNG\r\n\x1a\n')
    width, height, depth, colour_type = struct.unpack('>IIBB', data[16:26])
    assert (depth, colour_type) == (8, 6)  # 8-bit RGBA
    idat = data.index(b'IDAT')
    length = struct.unpack('>I', data[idat - 4:idat])[0]
    pixels = zlib.decompress(data[idat + 4:idat + 4 + length])
    rows = [pixels[r * (1 + 4 * width) + 1:(r + 1) * (1 + 4 * width)] for r in range(height)]
    assert all(row[3::4] == b'\x00' * width for row in rows)  # alpha 0 everywhere


def test_a_modal_loop_that_ends_without_close_stops_the_now_tick(tmp_path):
    # 10:46 crash (issue #80 investigation): a Kodimate timer thread called
    # Control.setPosition after the window was gone. The Guide's now-line
    # tick re-arms itself, so it must stop however the window went away.
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)

        class _Guide(GuideWindow):
            def doModal(self):
                self.onInit()

        scheduler = FakeScheduler()
        window = _Guide.open(conn=conn, scheduler=scheduler)

        assert window._closed is True
        assert scheduler.pending_count() == 0
        assert window._watcher._stopped is True
        window._on_now_tick()  # a tick that had already fired
        assert scheduler.pending_count() == 0
    finally:
        conn.close()


# -- time header labels sit at their slot start; the badge hides what it covers --

def _header_window(conn, monkeypatch, minutes_past):
    monkeypatch.setattr(win_guide, 'datetime', _FakeDatetime)
    _FakeDatetime._now = datetime(2026, 11, 6, 12, 0)
    pid = _provider(conn)
    _channel(conn, pid, "a", "Alpha", 0)
    window = _window_with_scheduler(conn)
    _FakeDatetime._now = window._viewport_start + timedelta(minutes=minutes_past)
    window._refresh_now_marker()
    return window


def _hidden_slots(window):
    return [i for i in range(win_guide._HEADER_SLOTS)
            if window.getProperty('guide_header%d_hidden' % i) == 'true']


def test_header_labels_are_placed_at_their_slot_start(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    try:
        window = _header_window(conn, monkeypatch, 20)
        expected = guide.header_label_xs(
            window._viewport_start, win_guide._GRID_X, win_guide._GRID_WIDTH,
            slots=win_guide._HEADER_SLOTS, slot_minutes=win_guide._SLOT_MINUTES,
            padding=win_guide._HEADER_LABEL_PADDING)
        assert expected[0] == win_guide._GRID_X + win_guide._HEADER_LABEL_PADDING
        for i in range(win_guide._HEADER_SLOTS):
            for control_id in (win_guide._HEADER_LABEL_IDS[i], win_guide._HEADER_NOW_LABEL_IDS[i]):
                assert window.getControl(control_id).getX() == expected[i]
                assert window.getControl(control_id).getY() == win_guide._HEADER_Y
    finally:
        conn.close()


def test_now_line_uses_the_same_mapping_as_the_header(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    try:
        window = _header_window(conn, monkeypatch, 30)
        # Exactly on the second slot's boundary: the line sits on its left edge.
        label_x = window.getControl(win_guide._HEADER_LABEL_IDS[1]).getX()
        assert window.now_line.getX() == label_x - win_guide._HEADER_LABEL_PADDING
    finally:
        conn.close()


@pytest.mark.parametrize('minutes_past, hidden', [
    (2, [0]),    # hh:02 -- badge sits on the hh:00 label
    (11, [0]),   # hh:11 -- badge still clips the hh:00 label's right side
    (20, []),    # hh:20 -- clear of both labels
    (29, [1]),   # hh:29 -- badge reaches into the hh:30 label
    (32, [1]),
    # Edges measured on the TV (run 2): a grey "HH:MM" label's ink is 71 px
    # wide and starts 5 px into the label; the white now-slot label (font12)
    # is narrower, 60 px. 30 min = 202.5 px (grid 1215 px), badge 64 px centred.
    # The badge leaving the white now-slot label (its right edge, 60 px):
    (15 + 12 / 60.0, [0]),      # badge's left edge still on the hh:00 ink
    (15 + 48 / 60.0, []),       # 15:48 past: clear of it
    (17.9, []),
    (45 + 12 / 60.0, [1]),      # same for the hh:30 label once it is the now slot
    (45 + 48 / 60.0, []),
    # The badge reaching the next, grey label (71 px):
    (27.0, []),                 # 3:00 before hh:30: not yet on its ink
    (27 + 24 / 60.0, [1]),      # 2:36 before: badge reaches the hh:30 ink
    (57.0, []),
    (57 + 24 / 60.0, [2]),
])
def test_now_badge_hides_the_label_it_overlaps(tmp_path, monkeypatch, minutes_past, hidden):
    conn = _conn(tmp_path)
    try:
        window = _header_window(conn, monkeypatch, minutes_past)
        assert _hidden_slots(window) == hidden
    finally:
        conn.close()


def test_no_label_hidden_when_now_is_outside_the_viewport(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    try:
        window = _header_window(conn, monkeypatch, 2)
        window._skip_viewport(guide.SKIP_HOURS)
        assert _hidden_slots(window) == []
    finally:
        conn.close()


def test_skin_header_labels_are_left_aligned_and_honour_the_hidden_flag():
    root = ET.parse(_SKIN_XML).getroot()
    by_id = {c.get('id'): c for c in root.iter('control') if c.get('id')}
    for i in range(win_guide._HEADER_SLOTS):
        for control_id in (win_guide._HEADER_LABEL_IDS[i], win_guide._HEADER_NOW_LABEL_IDS[i]):
            control = by_id[str(control_id)]
            assert control.findtext('label') == '$INFO[Window.Property(guide_header%d)]' % i
            assert control.findtext('align', 'left') == 'left'
            assert 'String.IsEmpty(Window.Property(guide_header%d_hidden))' % i in control.findtext('visible')


# -- Icon rail: Guide and Favourites destinations (issue #87) ----------------

def _two_channels_one_favourite(conn):
    pid = _provider(conn)
    _channel(conn, pid, "a", "Alpha", 0)
    _channel(conn, pid, "b", "Beta", 1)
    channels.set_favourite(conn, pid, "b", True)
    return pid


def test_ok_on_favourites_rail_filters_to_favourites_and_focuses_channel_column(tmp_path):
    conn = _conn(tmp_path)
    try:
        _two_channels_one_favourite(conn)
        window = _window(conn)
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))
        assert window._zone == 'rail'
        window.setFocusId(win_guide.RAIL_FAVOURITES_ID)

        window.onClick(win_guide.RAIL_FAVOURITES_ID)

        assert window._favourites is True
        assert [row['name'] for row in window._channel_rows] == ['Beta']
        assert window.getControl(CHANNEL_LIST_ID).getListItem(0).getLabel() == 'Beta'
        assert window._zone == 'column'
        assert window.getFocusId() == CHANNEL_LIST_ID
        assert window.getProperty('guide_filter') == 'String 32039'
        assert window.getProperty('rail_selected') == 'favourites'
    finally:
        conn.close()


def test_left_back_to_rail_after_favourites_lands_on_favourites_item(tmp_path):
    conn = _conn(tmp_path)
    try:
        _two_channels_one_favourite(conn)
        window = _window(conn)
        window.onClick(win_guide.RAIL_FAVOURITES_ID)

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))

        assert window.getFocusId() == win_guide.RAIL_FAVOURITES_ID
    finally:
        conn.close()


def test_ok_on_guide_rail_clears_favourites_filter_and_focuses_channel_column(tmp_path):
    conn = _conn(tmp_path)
    try:
        _two_channels_one_favourite(conn)
        window = _window(conn)
        window.onClick(win_guide.RAIL_FAVOURITES_ID)

        window.onClick(win_guide.RAIL_LIVETV_ID)

        assert window._favourites is False
        assert [row['name'] for row in window._channel_rows] == ['Alpha', 'Beta']
        assert window.getFocusId() == CHANNEL_LIST_ID
        assert window.getProperty('rail_selected') == 'livetv'
    finally:
        conn.close()


def test_ok_on_guide_rail_keeps_a_group_filter(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _two_channels_one_favourite(conn)
        window = _window(conn)
        group_id = 7
        window._group_id = group_id
        window._provider_id = pid
        applied = []
        window._apply_filter = applied.append

        window.onClick(win_guide.RAIL_LIVETV_ID)

        assert applied == []
        assert (window._group_id, window._provider_id) == (group_id, pid)
        assert window.getFocusId() == CHANNEL_LIST_ID
    finally:
        conn.close()


def test_favourites_from_catchup_browser_opens_guide_with_favourites_filter(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _two_channels_one_favourite(conn)
        conn.execute("UPDATE channel SET catchup_days = 3 WHERE provider_id = ?", (pid,))
        window = _window(conn)

        class _BrowserPressingFavourites(win_guide.CatchupBrowserWindow):
            def doModal(self):
                self.onInit()
                self.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))
                self.setFocusId(win_guide.RAIL_FAVOURITES_ID)
                self.onClick(win_guide.RAIL_FAVOURITES_ID)

        window.catchup_cls = _BrowserPressingFavourites
        window.onClick(win_guide.RAIL_CATCHUP_ID)

        assert window._favourites is True
        assert [row['name'] for row in window._channel_rows] == ['Beta']
        assert window._zone == 'column'
        assert window.getFocusId() == CHANNEL_LIST_ID
        assert window.getProperty('rail_selected') == 'favourites'
    finally:
        conn.close()


def test_returning_from_catchup_browser_without_favourites_keeps_filter(tmp_path):
    conn = _conn(tmp_path)
    try:
        _two_channels_one_favourite(conn)
        window = _window(conn)

        class _BrowserPressingGuide(win_guide.CatchupBrowserWindow):
            def doModal(self):
                self.onInit()
                self.onClick(win_guide.RAIL_LIVETV_ID)

        window.catchup_cls = _BrowserPressingGuide
        window.onClick(win_guide.RAIL_CATCHUP_ID)

        assert window._favourites is False
        assert [row['name'] for row in window._channel_rows] == ['Alpha', 'Beta']
    finally:
        conn.close()


def _skin_controls_by_id(path):
    tree = ET.parse(path)
    return {c.get('id'): c for c in tree.getroot().iter('control') if c.get('id') is not None}


_CATCHUP_SKIN_XML = os.path.join(
    os.path.dirname(__file__), '..', 'resources', 'skins', 'Main', '1080i',
    'script-kodimate-catchup-browser.xml',
)


@pytest.mark.parametrize('skin', [_SKIN_XML, _CATCHUP_SKIN_XML])
def test_skin_rail_is_119_wide_with_four_items_in_order(skin):
    controls = _skin_controls_by_id(skin)
    order = ['601', '602', '604', '603']
    for index, control_id in enumerate(order):
        button = controls[control_id]
        assert button.find('width').text == '119'
        assert button.find('height').text == '124'
        assert int(button.find('posy').text) == 71 + 138 * index
        assert button.find('onup').text == order[index - 1]
        assert button.find('ondown').text == order[(index + 1) % len(order)]
        assert button.find('onleft').text == control_id
        assert button.find('onright').text == control_id
        assert button.find('texturefocus').get('colordiffuse') == 'ff126cb5'
    with open(skin) as f:
        xml_text = f.read()
    assert 'ff131518' in xml_text  # the rail's own background
    assert 'ff11588f' in xml_text  # selected destination fill
    assert 'Window.Property(rail_selected),favourites' in xml_text
    assert '$ADDON[script.kodimate 32146]' in xml_text  # "Guide"


def test_rail_favourites_icon_and_guide_string_exist():
    root = os.path.join(os.path.dirname(__file__), '..', 'resources')
    icon = os.path.join(root, 'skins', 'Main', 'media', 'favourites.png')
    with open(icon, 'rb') as f:
        assert f.read(8) == b'\x89PNG\r\n\x1a\n'
    with open(os.path.join(root, 'language', 'resource.language.en_gb', 'strings.po')) as f:
        po = f.read()
    assert 'msgctxt "#32146"\nmsgid "Guide"\nmsgstr ""' in po


# -- Live TV v2: grid geometry, Channel column, cursor treatment (#86) --------

def test_geometry_constants_match_the_v2_layout():
    assert win_guide._RAIL_WIDTH == 119
    assert (win_guide._PANEL_X, win_guide._PANEL_WIDTH) == (133, 370)
    assert win_guide._COLUMN_X == 519
    assert win_guide._COLUMN_X + win_guide._COLUMN_WIDTH == 695
    assert win_guide._GRID_X == 697
    assert win_guide._GRID_WIDTH == 1215
    assert win_guide._GRID_X + win_guide._GRID_WIDTH == 1912
    assert (win_guide._HEADER_Y, win_guide._GRID_Y) == (311, 367)
    assert win_guide._ROW_HEIGHT == 80
    assert win_guide._VISIBLE_ROWS == 7
    assert win_guide._HINT_BAR_Y == 367 + 7 * 80 + 8


def _skin_by_id():
    root = ET.parse(_SKIN_XML).getroot()
    return root, {c.get('id'): c for c in root.iter('control') if c.get('id')}


def _rect(control):
    return tuple(int(control.findtext(tag)) for tag in ('posx', 'posy', 'width', 'height'))


def test_skin_channel_column_matches_the_geometry_constants():
    _root, by_id = _skin_by_id()
    column = by_id[str(CHANNEL_LIST_ID)]
    assert _rect(column) == (
        win_guide._COLUMN_X, win_guide._GRID_Y, win_guide._COLUMN_WIDTH,
        win_guide._VISIBLE_ROWS * win_guide._ROW_HEIGHT,
    )
    for layout in ('itemlayout', 'focusedlayout'):
        node = column.find(layout)
        assert int(node.get('width')) == win_guide._COLUMN_WIDTH
        assert int(node.get('height')) == win_guide._ROW_HEIGHT
    # Logo tile and initials, no grey placeholder square.
    text = ET.tostring(column, encoding='unicode')
    assert 'ff2d3134' in text
    assert 'ListItem.Property(initials)' in text
    assert 'channel-placeholder.png' not in text


def test_skin_focused_channel_cell_depends_on_the_zone():
    # Only the zone with focus shows the full fill: with focus on the grid,
    # rail, panel or Groups list the column's selected row takes the
    # unfocused fill and the accent bar.
    _root, by_id = _skin_by_id()
    focused = by_id[str(CHANNEL_LIST_ID)].find('focusedlayout')
    fills = {c.findtext('colordiffuse'): c.findtext('visible') for c in focused.iter('control')
             if c.findtext('texture') == 'white.png'}
    column = 'String.IsEqual(Window.Property(guide_zone),column)'
    assert fills['ff126cb5'] == column
    assert fills['ff1b2125'] == '!' + column
    assert fills['ff1e96e6'] == '!' + column
    assert fills['ffffffff'] == column + ' + String.IsEqual(ListItem.Property(playing),1)'


def test_skin_hint_bar_sits_under_the_last_row_with_no_background():
    root, _by_id = _skin_by_id()
    groups = [g for g in root.iter('control') if g.get('type') == 'group'
              and g.findtext('visible') == '!String.IsEmpty(Window.Property(hint_bar))']
    assert len(groups) == 1
    children = list(groups[0].findall('control'))
    assert [c.get('type') for c in children] == ['grouplist']
    assert _rect(children[0]) == (
        win_guide._COLUMN_X, win_guide._HINT_BAR_Y,
        win_guide._GRID_X + win_guide._GRID_WIDTH - win_guide._COLUMN_X, win_guide._HINT_BAR_HEIGHT,
    )


def test_guide_zone_property_follows_the_zone(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        window = _window(conn)
        assert window.getProperty('guide_zone') == 'column'
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))
        assert window.getProperty('guide_zone') == 'grid'
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))  # opens the Groups list
        assert window.getProperty('guide_zone') == 'panel'
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))  # channel rows
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))  # Right on a row -> column
        assert window.getProperty('guide_zone') == 'column'
    finally:
        conn.close()


def test_cell_text_sits_at_the_v2_offsets(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        eid = _epg_source(conn, pid)
        window = _window(conn)
        viewport_start = window._viewport_start
        _programme(conn, eid, "x1", guide.format_iso(viewport_start),
                   guide.format_iso(viewport_start + timedelta(hours=1)), "Show A")
        window._load_programmes()
        window._relayout()
        image, label, desc = window._pool[0][0]
        assert (image.getX(), image.getY()) == (win_guide._GRID_X, win_guide._GRID_Y)
        assert image.getHeight() == win_guide._ROW_HEIGHT - 2
        assert (label.getX(), label.getY()) == (win_guide._GRID_X + 12, win_guide._GRID_Y + 10)
        assert (desc.getX(), desc.getY()) == (win_guide._GRID_X + 12, win_guide._GRID_Y + 44)
        assert image._color_diffuse == 'FF1D2022'
    finally:
        conn.close()


def _airing_window(conn):
    # Row 0: an airing programme then a later one, so Right moves the
    # cursor off the airing cell without scrolling.
    pid = _provider(conn)
    _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
    eid = _epg_source(conn, pid)
    window = _window(conn)
    now = datetime.utcnow()
    window._viewport_start = guide.round_down_30_local(now - timedelta(hours=1), window._tz)
    _programme(conn, eid, "x1", guide.format_iso(now - timedelta(minutes=10)),
               guide.format_iso(now + timedelta(minutes=10)), "Now show")
    _programme(conn, eid, "x1", guide.format_iso(now + timedelta(minutes=10)),
               guide.format_iso(now + timedelta(hours=3)), "Later show")
    window._cursor_time = now
    window._load_programmes()
    window._relayout()
    return window


def _progress_colour(window, title):
    for cell in window._row_cells[0]:
        if cell['title'] == title:
            return window._progress_pool[0][cell['pool_index']]._color_diffuse
    raise AssertionError('cell not found: %s' % title)


def test_cursor_cell_progress_uses_the_light_variant(tmp_path):
    conn = _conn(tmp_path)
    try:
        window = _airing_window(conn)
        # Column zone: no cursor cell, the airing cell keeps the blue line.
        assert _progress_colour(window, 'Now show') == 'FF2594E7'

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))  # column -> grid
        assert window._zone == 'grid'
        assert _progress_colour(window, 'Now show') == 'FF96DAFA'

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))  # cursor -> "Later show"
        assert _progress_colour(window, 'Now show') == 'FF2594E7'

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))  # back onto the airing cell
        assert _progress_colour(window, 'Now show') == 'FF96DAFA'
    finally:
        conn.close()


# -- issue #91: a Widget's Play or Guide request to the running Kodimate -----

def _post_request(kind, channel_id):
    """What the plugin does when Kodimate is running, then the running
    script hearing the NotifyAll."""
    ipc.post_request(kind, channel_id, execute=lambda cmd: None)
    ipc.request_router.watcher.onNotification('script.kodimate', 'Other.play_request', '{}')


def _activations():
    return [cmd for cmd in xbmc.executebuiltin_calls if cmd.startswith('ActivateWindow(')]


def _selected_key(window):
    row = window._channel_row_at(window.getControl(CHANNEL_LIST_ID).getSelectedPosition())
    return row['channel_key']


def test_play_request_plays_the_channel_like_the_guides_ok(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        bravo = _channel(conn, pid, "b", "Beta", 1)
        window, _dialog_cls, playback_cls = _guide_window_with_fakes(conn, None)
        seen_at_open = {}

        class _Playback(playback_cls):
            @classmethod
            def open(cls, **kwargs):
                seen_at_open['activations'] = _activations()
                seen_at_open['selected'] = _selected_key(window)
                return super(_Playback, cls).open(**kwargs)

        window.playback_cls = _Playback
        del xbmc.executebuiltin_calls[:]

        _post_request('play', bravo)

        assert _Playback.opened_with['snapshot']['channel_key'] == 'b'
        assert 'catchup' not in _Playback.opened_with
        # The Live TV view came forward first, on the Channel, so Back from
        # the Playback window lands here and not Home (issue #83).
        assert seen_at_open == {'activations': ['ActivateWindow(13000)'], 'selected': 'b'}
        assert window._zone == 'column'
    finally:
        conn.close()


def test_guide_request_focuses_the_channel_without_playing(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        bravo = _channel(conn, pid, "b", "Beta", 1)
        window, _dialog_cls, playback_cls = _guide_window_with_fakes(conn, None)
        window._zone = 'rail'
        del xbmc.executebuiltin_calls[:]

        _post_request('guide', bravo)

        assert playback_cls.opened_with is None
        assert _selected_key(window) == 'b'
        assert window.getControl(win_guide.PANEL_CHANNELS_ID).getSelectedPosition() == 1
        assert window._zone == 'column'
        assert _activations() == ['ActivateWindow(13000)']
    finally:
        conn.close()


def test_guide_request_for_a_channel_the_filter_hides_shows_all_channels(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        bravo = _channel(conn, pid, "b", "Beta", 1)
        conn.execute(
            "INSERT INTO channel_override (provider_id, channel_key, favourite) VALUES (?, 'a', 1)", (pid,))
        window = GuideWindow('script-kodimate-guide.xml', '/addon', 'Main', '1080i',
                             conn=conn, favourites=True)
        window.onInit()
        assert [row['channel_key'] for row in window._channel_rows] == ['a']

        _post_request('guide', bravo)

        assert window._favourites is False
        assert _selected_key(window) == 'b'
    finally:
        conn.close()


def test_play_request_waits_for_the_programme_dialog_then_plays(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0, epg_channel_id="x1")
        bravo = _channel(conn, pid, "b", "Beta", 1)
        eid = _epg_source(conn, pid)
        window, _dialog_cls, playback_cls = _guide_window_with_fakes(conn, None)
        viewport_start = window._viewport_start
        _programme(conn, eid, "x1", guide.format_iso(viewport_start),
                   guide.format_iso(viewport_start + timedelta(hours=1)), "Show A")
        window._load_programmes()
        window._zone = 'grid'
        window._relayout()
        inside = {}

        class _RequestingDialog(_FakeDialog):
            result = None

            @classmethod
            def open(cls, **kwargs):
                _post_request('play', bravo)
                inside['opened'] = playback_cls.opened_with
                return super(_RequestingDialog, cls).open(**kwargs)

        window.dialog_cls = _RequestingDialog

        window.onClick(CHANNEL_LIST_ID)

        assert inside == {'opened': None}  # nothing while the dialog was up
        assert playback_cls.opened_with['snapshot']['channel_key'] == 'b'
    finally:
        conn.close()


def test_with_playback_open_a_play_request_goes_to_it_and_a_guide_request_waits(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        bravo = _channel(conn, pid, "b", "Beta", 1)
        _channel(conn, pid, "c", "Gamma", 2)
        gamma = conn.execute("SELECT id FROM channel WHERE channel_key = 'c'").fetchone()[0]
        window, _dialog_cls, _playback_cls = _guide_window_with_fakes(conn, None)
        zapped = []
        inside = {}

        class _Playback(object):
            opened = []

            @classmethod
            def open(cls, **kwargs):
                cls.opened.append(kwargs['snapshot']['channel_key'])
                token = ipc.request_router.add(('play',), lambda kind, cid: zapped.append(cid))
                _post_request('play', bravo)
                _post_request('guide', gamma)
                inside['selected'] = _selected_key(window)
                ipc.request_router.remove(token)
                return cls()

        window.playback_cls = _Playback

        window.onClick(CHANNEL_LIST_ID)  # Guide's OK on Alpha

        # One Playback window, which zapped itself: no second one opened.
        assert _Playback.opened == ['a'] and zapped == [bravo]
        # The Guide request did not touch playback; the view is on Gamma
        # once Playback closes.
        assert inside == {'selected': 'a'}
        assert _selected_key(window) == 'c'
    finally:
        conn.close()


def test_a_closed_guide_no_longer_takes_requests(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        window = _window(conn)
        assert ipc.request_router.watcher is not None
        window.close()
        assert ipc.request_router.watcher is None
    finally:
        conn.close()


def _many_channels_with_programmes(conn, count, viewport_start):
    pid = _provider(conn)
    eid = _epg_source(conn, pid)
    for i in range(count):
        _channel(conn, pid, "c%d" % i, "Chan %d" % i, i, epg_channel_id="x%d" % i)
        _programme(conn, eid, "x%d" % i, guide.format_iso(viewport_start),
                   guide.format_iso(viewport_start + timedelta(hours=1)), "Show %d" % i)
    return pid, eid


def _record_programme_queries(monkeypatch):
    queried = []
    real = channels.list_programmes

    def spy(conn, channel_ids, window_start, window_end):
        queried.append(list(channel_ids))
        return real(conn, channel_ids, window_start, window_end)

    monkeypatch.setattr(channels, 'list_programmes', spy)
    return queried


def test_opening_a_large_guide_loads_programmes_for_a_block_of_rows_only(tmp_path, monkeypatch):
    # A 40k-channel Provider made the Guide parse every channel's programmes
    # on open (3 s on a fast PC). Only the rows around the screen load.
    conn = _conn(tmp_path)
    try:
        viewport_start = guide.round_down_30_local(datetime.utcnow(), None)
        _many_channels_with_programmes(conn, 300, viewport_start)
        queried = _record_programme_queries(monkeypatch)
        window = _window(conn)
        loaded = sum(len(ids) for ids in queried)
        assert 0 < loaded <= win_guide._VISIBLE_ROWS + 2 * win_guide._PROGRAMME_BLOCK_PAD
        assert window._row_cells[0][0]['title'] == 'Show 0'
    finally:
        conn.close()


def test_scrolling_past_the_loaded_block_loads_the_new_rows(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    try:
        viewport_start = guide.round_down_30_local(datetime.utcnow(), None)
        _many_channels_with_programmes(conn, 300, viewport_start)
        window = _window(conn)
        queried = _record_programme_queries(monkeypatch)
        list_control = window.getControl(CHANNEL_LIST_ID)
        for _ in range(win_guide._VISIBLE_ROWS + 2 * win_guide._PROGRAMME_BLOCK_PAD + 5):
            list_control.selectItem(list_control.getSelectedPosition() + 1)
            window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_DOWN))
        selected = list_control.getSelectedPosition()
        focused_row = selected - window._top_row
        assert window._row_cells[focused_row][0]['title'] == 'Show %d' % selected
        # Loaded in blocks, not once per row.
        assert 0 < len(queried) <= 3
    finally:
        conn.close()


def test_page_jump_far_down_shows_that_rows_programmes_and_next_hint(tmp_path, monkeypatch):
    monkeypatch.setattr(win_guide, 'datetime', _FakeDatetime)
    _FakeDatetime._now = datetime(2026, 1, 5, 12, 0)
    original = xbmcaddon.Addon.getLocalizedString
    monkeypatch.setattr(xbmcaddon.Addon, 'getLocalizedString',
                        lambda self, i: 'Next: %s' if i == 32140 else original(self, i))
    conn = _conn(tmp_path)
    try:
        viewport_start = guide.round_down_30_local(_FakeDatetime._now, None)
        pid, eid = _many_channels_with_programmes(conn, 300, viewport_start)
        # Row 299 has nothing in the viewport, only a later programme.
        conn.execute("DELETE FROM programme WHERE xmltv_channel_id = 'x299'")
        _programme(conn, eid, "x299", guide.format_iso(viewport_start + timedelta(hours=5)),
                   guide.format_iso(viewport_start + timedelta(hours=6)), "Later Show")
        window = _window(conn)
        list_control = window.getControl(CHANNEL_LIST_ID)
        list_control.selectItem(250)
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_DOWN))
        assert window._row_cells[250 - window._top_row][0]['title'] == 'Show 250'
        list_control.selectItem(299)
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_DOWN))
        cell = window._row_cells[299 - window._top_row][0]
        assert cell['filler'] is True
        assert 'Later Show' in cell['secondary']
    finally:
        conn.close()


def _grouped(conn):
    """Provider with groups News (Alpha) and Sport (Beta, Gamma)."""
    pid = _provider(conn)
    news = conn.execute("INSERT INTO channel_group (provider_id, name, sort_order) "
                        "VALUES (?, 'News', 0)", (pid,)).lastrowid
    sport = conn.execute("INSERT INTO channel_group (provider_id, name, sort_order) "
                         "VALUES (?, 'Sport', 1)", (pid,)).lastrowid
    ids = {}
    for key, name, pos, gid in (("a", "Alpha", 0, news), ("b", "Beta", 1, sport), ("c", "Gamma", 2, sport)):
        ids[name] = _channel(conn, pid, key, name, pos)
        conn.execute("UPDATE channel SET group_id = ? WHERE id = ?", (gid, ids[name]))
    return pid, news, sport, ids


def _main_guide(conn, **kwargs):
    window = GuideWindow('script-kodimate-guide.xml', '/addon', 'Main', '1080i', conn=conn,
                         restore_last_list=True, start_in_groups=True, **kwargs)
    window.onInit()
    return window


def _column_labels(window):
    return [item.getLabel() for item in window.getControl(CHANNEL_LIST_ID)._items]


def test_main_guide_opens_on_first_group_with_groups_list_focused_not_all_channels(tmp_path):
    conn = _conn(tmp_path)
    try:
        _grouped(conn)
        window = _main_guide(conn)
        assert window.getProperty('guide_filter') == 'News'
        assert _column_labels(window) == ['Alpha']
        assert window._zone == 'panel'
        assert window._panel_mode == guide.PANEL_GROUPS
        assert window.getFocusId() == win_guide.PANEL_LIST_ID
        panel = window.getControl(win_guide.PANEL_LIST_ID)
        assert panel.getListItem(panel.getSelectedPosition()).getLabel() == 'News'
    finally:
        conn.close()


def test_main_guide_reopens_on_the_last_picked_group(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid, news, sport, _ = _grouped(conn)
        first = _main_guide(conn)
        first._apply_filter({'provider_id': pid, 'group_id': sport, 'favourites': False})
        first.close()

        window = _main_guide(conn)
        assert window.getProperty('guide_filter') == 'Sport'
        assert _column_labels(window) == ['Beta', 'Gamma']
        panel = window.getControl(win_guide.PANEL_LIST_ID)
        assert panel.getListItem(panel.getSelectedPosition()).getLabel() == 'Sport'
    finally:
        conn.close()


def test_main_guide_keeps_the_last_list_and_focuses_last_channel_in_it(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid, news, sport, ids = _grouped(conn)
        first = _main_guide(conn)
        first._apply_filter({'provider_id': pid, 'group_id': sport, 'favourites': False})
        first.close()
        window = _main_guide(conn, focus_channel_id=ids['Gamma'])
        assert window.getControl(CHANNEL_LIST_ID).getSelectedPosition() == 1
    finally:
        conn.close()


def test_show_channel_request_switches_to_its_group_when_last_list_hides_it(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid, news, sport, ids = _grouped(conn)
        window = GuideWindow('script-kodimate-guide.xml', '/addon', 'Main', '1080i', conn=conn,
                             restore_last_list=True, focus_must_show=True,
                             focus_channel_id=ids['Gamma'])
        window.onInit()
        assert window.getProperty('guide_filter') == 'Sport'
        assert _column_labels(window)[window.getControl(CHANNEL_LIST_ID).getSelectedPosition()] == 'Gamma'
        assert window._zone == 'column'
    finally:
        conn.close()


def test_rail_guide_from_favourites_returns_to_last_group_not_all_channels(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid, news, sport, ids = _grouped(conn)
        window = _main_guide(conn)
        window._apply_filter({'provider_id': pid, 'group_id': sport, 'favourites': False})
        window._show_from_rail(win_guide.RAIL_FAVOURITES_ID, True)
        assert window._favourites is True
        window._show_from_rail(win_guide.RAIL_LIVETV_ID, False)
        assert window.getProperty('guide_filter') == 'Sport'
    finally:
        conn.close()


def test_focusing_a_channel_the_filter_hides_switches_to_its_group(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid, news, sport, ids = _grouped(conn)
        window = _main_guide(conn)
        window._focus_channel(ids['Beta'], any_filter=True)
        assert window.getProperty('guide_filter') == 'Sport'
        assert _column_labels(window)[window.getControl(CHANNEL_LIST_ID).getSelectedPosition()] == 'Beta'
    finally:
        conn.close()


# -- lazy Channel panel (issue #103, GO-01) --------------------------------

def _assert_panel_matches_column(window):
    """The Channel panel's rows are the Channel column's: same labels in the
    same order, same number/logo/initials, same selected index."""
    column = window.getControl(CHANNEL_LIST_ID)
    panel = window.getControl(win_guide.PANEL_CHANNELS_ID)
    assert len(panel._items) == len(window._channel_rows)
    assert [item.getLabel() for item in panel._items] == \
        [item.getLabel() for item in column._items]
    for item, row in zip(panel._items, window._channel_rows):
        assert item.getProperty('number') == str(row['number'])
        assert item.getProperty('logo') == (row.get('logo_url') or '')
        assert item.getProperty('initials') == guide.channel_initials(row['name'])
    assert panel.getSelectedPosition() == column.getSelectedPosition()


def test_open_in_groups_builds_no_channel_panel_rows_until_shown(tmp_path):
    conn = _conn(tmp_path)
    try:
        _grouped(conn)
        window = _main_guide(conn)

        assert window.getProperty('panel_mode') == 'groups'
        assert _column_labels(window) == ['Alpha']
        assert window.getControl(win_guide.PANEL_CHANNELS_ID).size() == 0

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))  # groups -> channel rows

        assert window.getProperty('panel_mode') == 'channels'
        assert _panel_labels(window, win_guide.PANEL_CHANNELS_ID) == ['Alpha']
    finally:
        conn.close()


def test_channel_panel_rows_built_on_first_show_match_the_column(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid, news, sport, ids = _grouped(conn)
        autoplay.remember_last_channel(conn, pid, "c")  # Gamma is playing
        window = GuideWindow('script-kodimate-guide.xml', '/addon', 'Main', '1080i', conn=conn,
                             restore_last_list=True, start_in_groups=True,
                             focus_must_show=True, focus_channel_id=ids['Gamma'])
        window.onInit()

        assert window.getControl(CHANNEL_LIST_ID).getSelectedPosition() == 1  # Gamma, in Sport
        assert window.getControl(win_guide.PANEL_CHANNELS_ID).size() == 0

        groups = window.getControl(win_guide.PANEL_LIST_ID)
        groups.selectItem(2)  # the P1 header
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))  # provider -> channel rows

        assert window.getProperty('panel_mode') == 'channels'
        _assert_panel_matches_column(window)
        assert window.getControl(win_guide.PANEL_CHANNELS_ID).getSelectedPosition() == 1
    finally:
        conn.close()


def test_picking_a_group_row_builds_panel_rows_that_match_the_column(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid, news, sport, ids = _grouped(conn)
        conn.execute(
            "UPDATE channel SET logo_url = 'http://l/beta.png' WHERE id = ?", (ids['Beta'],))
        autoplay.remember_last_channel(conn, pid, "c")  # Gamma is playing
        window = _main_guide(conn)

        groups = window.getControl(win_guide.PANEL_LIST_ID)
        groups.selectItem(4)  # 'Sport'
        window.onClick(win_guide.PANEL_LIST_ID)

        assert window.getProperty('panel_mode') == 'channels'
        _assert_panel_matches_column(window)
        items = window.getControl(win_guide.PANEL_CHANNELS_ID)._items
        assert [item.getProperty('playing') for item in items] == ['0', '1']
        assert items[0].getProperty('logo') == 'http://l/beta.png'
    finally:
        conn.close()


def test_channel_panel_is_rebuilt_after_a_refresh_while_the_groups_list_shows(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid, news, sport, ids = _grouped(conn)
        window = _main_guide(conn)
        assert window.getControl(win_guide.PANEL_CHANNELS_ID).size() == 0

        # Build the panel first, so the rebuild below cannot lean on the
        # dirty flag _first_init left set.
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))  # groups -> channel rows
        assert _panel_labels(window, win_guide.PANEL_CHANNELS_ID) == ['Alpha']
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))  # panel -> column
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))  # column -> groups
        assert window.getProperty('panel_mode') == 'groups'

        delta = _channel(conn, pid, "d", "Delta", 2)
        conn.execute("UPDATE channel SET group_id = ? WHERE id = ?", (news, delta))
        _bump_generation(9)
        _notify_refreshed(window)

        # Still the Groups list: the Channel panel's old rows are left as is.
        assert window.getProperty('panel_mode') == 'groups'
        assert _panel_labels(window, win_guide.PANEL_CHANNELS_ID) == ['Alpha']

        window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))  # groups -> channel rows

        assert _panel_labels(window, win_guide.PANEL_CHANNELS_ID) == \
            _column_labels(window) == ['Alpha', 'Delta']
    finally:
        conn.close()


def test_channel_panel_is_rebuilt_after_a_filter_change_from_the_groups_list(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid, news, sport, ids = _grouped(conn)
        window = _main_guide(conn)
        assert _column_labels(window) == ['Alpha']

        # Built for News first, so the rebuild cannot lean on _first_init's
        # dirty flag.
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))  # groups -> channel rows
        assert _panel_labels(window, win_guide.PANEL_CHANNELS_ID) == ['Alpha']

        window.onClick(win_guide.PANEL_HEADER_ID)  # header -> Groups list
        assert window.getProperty('panel_mode') == 'groups'
        window.getControl(win_guide.PANEL_LIST_ID).selectItem(4)  # 'Sport'
        window.onClick(win_guide.PANEL_LIST_ID)

        assert window.getProperty('panel_mode') == 'channels'
        assert _column_labels(window) == ['Beta', 'Gamma']
        assert _panel_labels(window, win_guide.PANEL_CHANNELS_ID) == ['Beta', 'Gamma']
    finally:
        conn.close()


def test_channel_panel_is_rebuilt_after_a_favourite_toggle_from_the_lazy_panel(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        _channel(conn, pid, "b", "Beta", 1)
        channels.set_favourite(conn, pid, "a", True)
        channels.set_favourite(conn, pid, "b", True)
        window = GuideWindow('script-kodimate-guide.xml', '/addon', 'Main', '1080i',
                             conn=conn, favourites=True, start_in_groups=True)
        window.onInit()
        assert window.getControl(win_guide.PANEL_CHANNELS_ID).size() == 0

        # Built on the first show, so the toggle below cannot lean on
        # _first_init's dirty flag.
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))  # groups -> channel rows
        assert _panel_labels(window, win_guide.PANEL_CHANNELS_ID) == ['Alpha', 'Beta']
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))  # panel -> column

        window.onAction(xbmcgui.Action(win_guide._ACTION_LONG_PRESS_OK))

        assert _column_labels(window) == ['Beta']
        assert _panel_labels(window, win_guide.PANEL_CHANNELS_ID) == ['Beta']
    finally:
        conn.close()


def test_channel_panel_marks_the_channel_playing_now_when_shown_again(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        _channel(conn, pid, "b", "Beta", 1)
        _channel(conn, pid, "c", "Gamma", 2)
        autoplay.remember_last_channel(conn, pid, "a")  # Alpha is playing
        window = _window(conn)
        panel = window.getControl(win_guide.PANEL_CHANNELS_ID)
        assert [item.getProperty('playing') for item in panel._items] == ['1', '0', '0']

        autoplay.remember_last_channel(conn, pid, "c")  # Gamma plays now
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))  # column -> groups
        assert window.getProperty('panel_mode') == 'groups'
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))  # groups -> channel rows

        assert [item.getProperty('playing') for item in panel._items] == ['0', '0', '1']
    finally:
        conn.close()


def test_open_logs_the_live_tv_view_ready_line_with_the_channel_count(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        for position, name in enumerate(("Alpha", "Beta", "Gamma")):
            _channel(conn, pid, name.lower(), name, position)
        xbmc.log_calls[:] = []

        _window(conn)

        lines = [msg for msg, level in xbmc.log_calls
                 if level == xbmc.LOGINFO and 'Live TV view ready' in msg]
        assert len(lines) == 1
        # 3 Channel column rows, 3 Channel panel rows and 3 Groups list rows
        # (All channels, Favourites, the P1 header) for this open.
        assert re.search(
            r'Live TV view ready in \d+ ms \(3 channels, 9 list items\); timed from _first_init$',
            lines[0])
    finally:
        conn.close()


def test_open_computes_each_channels_initials_once(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        for position, name in enumerate(("Alpha", "Beta Sports", "Gamma")):
            _channel(conn, pid, name.lower(), name, position)
        computed = []
        real_initials = guide.channel_initials

        def _counting_initials(name):
            computed.append(name)
            return real_initials(name)

        monkeypatch.setattr(guide, 'channel_initials', _counting_initials)
        window = _window(conn)

        # Column and Channel panel rows both show: still one call per row.
        assert sorted(computed) == ['Alpha', 'Beta Sports', 'Gamma']
        assert window.getControl(win_guide.PANEL_CHANNELS_ID).size() == 3
    finally:
        conn.close()


def test_open_fetches_groups_and_providers_once(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", "Alpha", 0)
        calls = {'groups': 0, 'providers': 0}
        real_groups = channels.list_groups
        real_providers = providers.list_providers

        def _counting_groups(conn):
            calls['groups'] += 1
            return real_groups(conn)

        def _counting_providers(conn):
            calls['providers'] += 1
            return real_providers(conn)

        monkeypatch.setattr(channels, 'list_groups', _counting_groups)
        monkeypatch.setattr(providers, 'list_providers', _counting_providers)
        window = _window(conn)

        assert calls == {'groups': 1, 'providers': 1}
        assert window.getProperty('guide_filter') == 'String 32038'
    finally:
        conn.close()

