# -*- coding: utf-8 -*-
import threading
from datetime import datetime, timedelta

import pytest

from kodimate import autoplay, channels, db, history, ipc, playback
from kodimate.windows.playback import (
    PlaybackWindow, GROUPS_LIST_ID, CHANNELS_LIST_ID, PROGRESS_FILL_ID,
    PROGRAMME_ROW_ID, SEEK_ROW_ID, BTN_REWIND_ID, BTN_PLAYPAUSE_ID,
    BTN_FASTFORWARD_ID, BTN_LIVE_ID, IDLE_FOCUS_ID,
)
import xbmc
import xbmcgui


@pytest.fixture(autouse=True)
def _clear_db_generation():
    xbmcgui._window_properties.pop(10000, None)
    xbmc._conditions.clear()
    yield
    xbmcgui._window_properties.pop(10000, None)
    xbmc._conditions.clear()


def _bump_generation(value):
    xbmcgui.Window(10000).setProperty('script.kodimate.db_generation', str(value))


def _notify_refreshed(window):
    window._watcher.onNotification('script.kodimate', 'Other.refreshed', '{}')


class FakePlayer(object):
    def __init__(self):
        self.plays = []
        self.stop_calls = 0
        self.attached = None
        self.detached = None
        self.detached_all = []
        self.time = 0
        self.time_raises = False
        self.total_time = 0
        self.seek_calls = []
        self.pause_calls = 0
        self.other_playing = False
        self.is_playing = True
        self.get_time_calls = 0
        self.get_total_time_calls = 0

    def isPlaying(self):
        return self.is_playing

    def play(self, url, headers, mime_type=None, properties=None):
        self.plays.append((url, headers))

    def stop(self):
        self.stop_calls += 1

    def playing_other_item(self):
        return self.other_playing

    def getTime(self):
        self.get_time_calls += 1
        if self.time_raises:
            raise RuntimeError('no time')
        return self.time

    def getTotalTime(self):
        self.get_total_time_calls += 1
        return self.total_time

    def seekTime(self, seconds):
        self.seek_calls.append(seconds)
        self.time = seconds

    def pause(self):
        self.pause_calls += 1
        xbmc.set_condition('Player.Paused', not xbmc.getCondVisibility('Player.Paused'))

    def attach(self, session):
        self.attached = session

    def detach(self, session):
        self.detached = session
        self.detached_all.append(session)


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


class FakeClock(object):
    def __init__(self):
        self.value = 0.0

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


class FakeNow(object):
    def __init__(self, value):
        self.value = value

    def __call__(self):
        return self.value


# -- DB helpers (same shape as tests/test_channels.py) -----------------------

def _conn(tmp_path):
    return db.open_db(str(tmp_path / "kodimate.db"))


def _provider(conn, name="P1", number_offset=0):
    cursor = conn.execute(
        "INSERT INTO provider (kind, name, enabled, sort_order, number_offset) "
        "VALUES ('m3u', ?, 1, 0, ?)",
        (name, number_offset),
    )
    return cursor.lastrowid


def _group(conn, provider_id, name="Group A", sort_order=0):
    cursor = conn.execute(
        "INSERT INTO channel_group (provider_id, name, sort_order) VALUES (?, ?, ?)",
        (provider_id, name, sort_order),
    )
    return cursor.lastrowid


def _channel(conn, provider_id, channel_key, name="Chan", group_id=None, position=0, logo_url=None):
    cursor = conn.execute(
        "INSERT INTO channel (provider_id, channel_key, name, normalised_name, stream_url, "
        "group_id, position, logo_url) VALUES (?, ?, ?, ?, 'http://x', ?, ?, ?)",
        (provider_id, channel_key, name, name.lower(), group_id, position, logo_url),
    )
    return cursor.lastrowid


def _override_number(conn, provider_id, channel_key, number):
    conn.execute(
        "INSERT INTO channel_override (provider_id, channel_key, number) VALUES (?, ?, ?)",
        (provider_id, channel_key, number),
    )


def _epg_source(conn, provider_id, url="http://epg"):
    cursor = conn.execute(
        "INSERT INTO epg_source (provider_id, url) VALUES (?, ?)", (provider_id, url)
    )
    return cursor.lastrowid


def _programme(conn, epg_source_id, xmltv_channel_id, start, end, title):
    conn.execute(
        "INSERT INTO programme (epg_source_id, xmltv_channel_id, start, end, title) "
        "VALUES (?, ?, ?, ?, ?)",
        (epg_source_id, xmltv_channel_id, start, end, title),
    )


def _setup_channel(conn, provider_id=None, channel_key='a', name='Alpha', group_id=None,
                    position=0, logo_url=None):
    if provider_id is None:
        provider_id = _provider(conn)
    _channel(conn, provider_id, channel_key, name=name, group_id=group_id,
             position=position, logo_url=logo_url)
    conn.execute(
        "UPDATE channel SET epg_channel_id = ? WHERE provider_id = ? AND channel_key = ?",
        (channel_key, provider_id, channel_key),
    )
    snapshot = playback.load_snapshot(conn, provider_id, channel_key)
    return provider_id, snapshot


def _window(conn, snapshot, probe_results=None, **overrides):
    probe_results = list(probe_results or [])

    def probe(url, headers):
        return probe_results.pop(0)

    kwargs = dict(
        conn=conn, snapshot=snapshot,
        player=FakePlayer(), probe=probe, scheduler=FakeScheduler(),
        clock=FakeClock(), persist_learned_form=lambda *a: None,
        osd_hide_seconds=3, number_commit_delay=1.5,
        seek_steps=[-600, -300, -180, -60, -30, -10, 10, 30, 60, 180, 300, 600],
        seek_delay_ms=750,
    )
    kwargs.update(overrides)
    window = PlaybackWindow(
        'script-kodimate-playback.xml', '/addon', 'Main', '1080i', **kwargs
    )
    return window


# -- basic session wiring (unchanged behaviour) -------------------------------

def test_onInit_starts_connecting(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn, name='Alpha')
    window = _window(conn, snapshot)
    window.onInit()

    assert window.getProperty('state') == 'connecting'
    assert window.getProperty('channel_name') == 'Alpha'
    assert len(window.player.plays) == 1


_FFMPEGDIRECT_ENABLED = 'System.AddonIsEnabled(inputstream.ffmpegdirect)'


@pytest.mark.parametrize('installed, setting, timeshift, catchup_inputstream', [
    (False, False, False, False),
    (False, True, False, False),
    (True, False, False, True),
    (True, True, True, True),
])
def test_session_uses_ffmpegdirect_only_when_enabled(
        tmp_path, monkeypatch, installed, setting, timeshift, catchup_inputstream):
    import xbmcaddon
    monkeypatch.setitem(xbmc._conditions, _FFMPEGDIRECT_ENABLED, installed)
    monkeypatch.setitem(xbmcaddon._settings, 'live_timeshift', setting)
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)

    window.onInit()

    assert window.session.live_timeshift is timeshift
    assert window.session.catchup_inputstream is catchup_inputstream


def test_playing_clears_status_text(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()

    window.session.on_av_started()

    assert window.getProperty('state') == 'playing'
    assert window.getProperty('status_text') == ''


def test_ok_while_failed_starts_a_new_session(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot, probe_results=[401])
    window.onInit()
    window.session.on_error()
    assert window.getProperty('state') == 'failed'
    failed_session = window.session

    window._close_list()
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_SELECT_ITEM))

    assert window.session is not failed_session
    assert window.getProperty('state') == 'connecting'
    assert window.getProperty('reason') == ''


def test_no_busy_dialog_builtin_issued(tmp_path):
    xbmc.executebuiltin_calls[:] = []
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)

    window.onInit()
    window.session.on_av_started()

    assert not any('busydialognocancel' in c for c in xbmc.executebuiltin_calls)


def test_on_init_inhibits_screensaver(tmp_path):
    xbmc.executebuiltin_calls[:] = []
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)

    window.onInit()

    assert 'InhibitScreensaver(true)' in xbmc.executebuiltin_calls


def test_close_uninhibits_screensaver_once(tmp_path):
    xbmc.executebuiltin_calls[:] = []
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()

    window.close()

    assert xbmc.executebuiltin_calls.count('InhibitScreensaver(false)') == 1

    window.close()

    assert xbmc.executebuiltin_calls.count('InhibitScreensaver(false)') == 1


# -- info bar ------------------------------------------------------------

def test_bar_shows_number_logo_name_now_next_and_times(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn, channel_key='a', name='Alpha',
                                            logo_url='http://logo/a.png')
    eid = _epg_source(conn, provider_id)
    _programme(conn, eid, 'a', '2026-01-01T11:30:00Z', '2026-01-01T12:00:00Z', 'Now Show')
    _programme(conn, eid, 'a', '2026-01-01T12:00:00Z', '2026-01-01T12:30:00Z', 'Next Show')
    now = datetime(2026, 1, 1, 11, 45)
    window = _window(conn, snapshot, now_fn=FakeNow(now), _tz=None)

    window.onInit()

    assert window.getProperty('channel_number') == str(snapshot['number'])
    assert window.getProperty('channel_logo') == 'http://logo/a.png'
    assert window.getProperty('now_title') == 'Now Show'
    assert window.getProperty('next_title') == 'Next Show'
    assert window.getProperty('bar_visible') == '1'


def test_osd_position_defaults_to_top(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot, osd_position=None)

    assert window.getProperty('osd_position') == 'top'


def test_osd_position_bottom_override(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot, osd_position='bottom')

    assert window.getProperty('osd_position') == 'bottom'


def test_osd_position_invalid_value_normalises_to_top(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot, osd_position='sideways')

    assert window.getProperty('osd_position') == 'top'


def test_bar_shows_no_information_when_no_programme(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot, now_fn=FakeNow(datetime(2026, 1, 1, 11, 45)))

    window.onInit()

    assert window.getProperty('now_title') == 'String 32083'
    assert window.getProperty('next_title') == ''


def test_bar_auto_hides_after_delay_while_playing(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot, osd_hide_seconds=3)
    window.onInit()

    window.session.on_av_started()
    assert window.getProperty('bar_visible') == '1'

    window.scheduler.advance(3)
    assert window.getProperty('bar_visible') == '0'


def test_bar_does_not_auto_hide_while_connecting(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot, osd_hide_seconds=3)
    window.onInit()

    window.scheduler.advance(10)

    assert window.getProperty('bar_visible') == '1'


def test_ok_toggles_bar_and_rearms_auto_hide_while_playing(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot, osd_hide_seconds=3)
    window.onInit()
    window.session.on_av_started()
    window.scheduler.advance(3)
    assert window.getProperty('bar_visible') == '0'

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_SELECT_ITEM))
    assert window.getProperty('bar_visible') == '1'

    window.scheduler.advance(3)
    assert window.getProperty('bar_visible') == '0'


def test_tick_updates_progress_fill_width(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn, channel_key='a')
    eid = _epg_source(conn, provider_id)
    _programme(conn, eid, 'a', '2026-01-01T11:00:00Z', '2026-01-01T12:00:00Z', 'Now Show')
    now = FakeNow(datetime(2026, 1, 1, 11, 30))
    window = _window(conn, snapshot, now_fn=now)
    window.onInit()
    window.session.on_av_started()

    window._tick()

    assert window.getControl(704).getWidth() == 300  # 50% of PROGRESS_WIDTH(600)
    assert window.getControl(705).getX() == 1236  # 940 + 300 - 4
    assert window.getControl(705).getY() == 78
    assert window.getControl(706).getX() == 1232  # 940 + 300 - 8 (focused, 16px knob)
    assert window.getControl(706).getY() == 74


def test_tick_updates_progress_while_bar_hidden(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn, channel_key='a')
    eid = _epg_source(conn, provider_id)
    _programme(conn, eid, 'a', '2026-01-01T11:00:00Z', '2026-01-01T12:00:00Z', 'Now Show')
    now = FakeNow(datetime(2026, 1, 1, 11, 30))
    window = _window(conn, snapshot, now_fn=now)
    window.onInit()
    window.session.on_av_started()
    window._hide_bar()
    assert window.getProperty('bar_visible') == '0'

    window._tick()

    assert window.getControl(704).getWidth() == 300  # 50% of PROGRESS_WIDTH(600)


# -- Groups/Channels overlay --------------------------------------------

def test_up_down_opens_overlay_without_touching_stream(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    plays_before = len(window.player.plays)
    stops_before = window.player.stop_calls
    window.setFocusId(BTN_PLAYPAUSE_ID)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_DOWN))

    assert window.getProperty('list_visible') == '1'
    assert window.getFocusId() == 201
    assert len(window.player.plays) == plays_before
    assert window.player.stop_calls == stops_before


def test_ok_on_channel_row_zaps_and_closes_list(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn, channel_key='a', name='Alpha')
    _channel(conn, provider_id, 'b', name='Bravo', position=1)
    window = _window(conn, snapshot)
    window.onInit()
    window.setFocusId(PROGRAMME_ROW_ID)
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_UP))
    channels_control = window.getControl(201)
    target_position = next(
        i for i, item in enumerate(channels_control._items) if item.getProperty('channel_key') == 'b'
    )
    channels_control.selectItem(target_position)

    window.onClick(201)
    window.on_stopped()  # old stream's stop callback, arriving after abort()

    assert window.getProperty('list_visible') == '0'
    assert window.getProperty('channel_name') == 'Bravo'
    assert window.session.state == 'connecting'


def test_click_on_channels_list_ignored_when_list_closed(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn, channel_key='a', name='Alpha')
    _channel(conn, provider_id, 'b', name='Bravo', position=1)
    window = _window(conn, snapshot)
    window.onInit()
    window.setFocusId(PROGRAMME_ROW_ID)
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_UP))
    channels_control = window.getControl(201)
    target_position = next(
        i for i, item in enumerate(channels_control._items) if item.getProperty('channel_key') == 'b'
    )
    channels_control.selectItem(target_position)
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))
    assert window._list_open is False
    plays_before = len(window.player.plays)
    state_before = window.session.state

    window.onClick(201)

    assert len(window.player.plays) == plays_before
    assert window.session.state == state_before


def test_click_on_channels_list_ignored_when_list_closed_during_catchup(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn, channel_key='a', name='Alpha', position=0)
    _channel(conn, provider_id, 'b', name='Bravo', position=1)
    start_dt = datetime(2026, 1, 1, 10, 0)
    end_dt = datetime(2026, 1, 1, 11, 0)
    catchup = {'start': 0, 'end': 3600, 'now': 3600, 'title': 'Old Show',
               'start_dt': start_dt, 'end_dt': end_dt, 'catchup_id': None}
    window = _window(conn, snapshot, catchup=catchup)
    window.onInit()
    window.setFocusId(PROGRAMME_ROW_ID)
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_UP))
    channels_control = window.getControl(201)
    target_position = next(
        i for i, item in enumerate(channels_control._items) if item.getProperty('channel_key') == 'b'
    )
    channels_control.selectItem(target_position)
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))
    assert window._list_open is False

    window.onClick(201)

    assert window.catchup is not None
    assert window.getProperty('catchup') == '1'


def test_overlay_channel_row_gets_now_title_property(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn, channel_key='a', name='Alpha')
    eid = _epg_source(conn, provider_id)
    _programme(conn, eid, 'a', '2026-01-01T11:00:00Z', '2026-01-01T12:00:00Z', 'Now Show')
    now = datetime(2026, 1, 1, 11, 30)
    window = _window(conn, snapshot, now_fn=FakeNow(now))
    window.onInit()
    window.setFocusId(PROGRAMME_ROW_ID)
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_UP))
    channels_control = window.getControl(201)
    alpha = next(
        item for item in channels_control._items if item.getProperty('channel_key') == 'a'
    )
    assert alpha.getProperty('now_title') == 'Now Show'


def test_overlay_channel_row_now_title_empty_when_no_current_programme(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn, channel_key='a', name='Alpha')
    _channel(conn, provider_id, 'b', name='Bravo', position=1)
    window = _window(conn, snapshot, now_fn=FakeNow(datetime(2026, 1, 1, 11, 30)))
    window.onInit()
    window.setFocusId(PROGRAMME_ROW_ID)
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_UP))
    channels_control = window.getControl(201)
    bravo = next(
        item for item in channels_control._items if item.getProperty('channel_key') == 'b'
    )
    assert bravo.getProperty('now_title') == ''


def test_bar_shows_new_channel_name_while_connecting_after_zap(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn, channel_key='a', name='Alpha')
    _channel(conn, provider_id, 'b', name='Bravo', position=1)
    window = _window(conn, snapshot)
    window.onInit()

    window._zap(provider_id, 'b')
    window.on_stopped()  # old stream's stop callback, arriving after abort()

    assert window.getProperty('channel_name') == 'Bravo'
    assert window.session.state == 'connecting'
    assert window.getProperty('bar_visible') == '1'


# -- number entry --------------------------------------------------------

def test_digit_shown_and_commits_after_delay(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn, channel_key='a', name='Alpha', position=0)
    _channel(conn, provider_id, 'b', name='Bravo', position=5)
    window = _window(conn, snapshot, number_commit_delay=1.5)
    window.onInit()

    window.onAction(xbmcgui.Action(58 + 5))  # ACTION_REMOTE_5 -> digit 5

    assert window.getProperty('digits') == '5'

    window.scheduler.advance(1.5)

    assert window.getProperty('digits') == ''
    assert window.getProperty('channel_name') == 'Bravo'


def test_ok_commits_digits_immediately(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn, channel_key='a', name='Alpha', position=0)
    _channel(conn, provider_id, 'b', name='Bravo', position=5)
    window = _window(conn, snapshot)
    window.onInit()

    window.onAction(xbmcgui.Action(58 + 5))
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_SELECT_ITEM))

    assert window.getProperty('digits') == ''
    assert window.getProperty('channel_name') == 'Bravo'


def test_duplicate_number_resolves_to_first_in_list_order(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn, channel_key='a', name='Alpha', position=0)
    _channel(conn, provider_id, 'b', name='Bravo', position=1)
    _override_number(conn, provider_id, 'a', 5)
    _override_number(conn, provider_id, 'b', 5)
    window = _window(conn, snapshot)
    window.onInit()

    window.onAction(xbmcgui.Action(58 + 5))
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_SELECT_ITEM))

    assert window.getProperty('channel_name') == 'Alpha'


def test_back_while_digits_pending_cancels_entry(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.onAction(xbmcgui.Action(58 + 5))

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))

    assert window.getProperty('digits') == ''
    # The digit press itself already aborted the in-flight connect per
    # spec; Back only needs to clear the pending entry, not re-abort.
    assert window.player.detached is window.session


# -- Back layering ---------------------------------------------------------

def test_back_hides_bar_then_leaves(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    assert window.getProperty('bar_visible') == '1'

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))
    assert window.getProperty('bar_visible') == '0'
    assert window.player.detached is None

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))
    assert window.session in window.player.detached_all


def test_back_closes_list_before_bar(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window.setFocusId(BTN_PLAYPAUSE_ID)
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_DOWN))
    assert window.getProperty('list_visible') == '1'

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))

    assert window.getProperty('list_visible') == '0'
    assert window.getProperty('bar_visible') == '1'
    assert window.player.detached is None


# -- Failed ----------------------------------------------------------------

def test_failed_sets_reason_and_opens_list(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot, probe_results=[401])
    window.onInit()

    window.session.on_error()

    assert window.getProperty('state') == 'failed'
    assert window.getProperty('reason') == 'login_rejected'
    assert window.getProperty('list_visible') == '1'
    assert window.getFocusId() == 201


def test_ok_on_bare_video_while_failed_starts_new_session(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot, probe_results=[401])
    window.onInit()
    window.session.on_error()
    window._close_list()  # user pressed Back to close the auto-opened list
    failed_session = window.session

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_SELECT_ITEM))

    assert window.session is not failed_session
    assert window.getProperty('state') == 'connecting'


# -- abort-before-new-action during Connecting/Reconnecting -----------------

def test_zap_during_connecting_cancels_timer_and_stops_player(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn, channel_key='a', name='Alpha')
    _channel(conn, provider_id, 'b', name='Bravo', position=1)
    window = _window(conn, snapshot)
    window.onInit()
    assert window.scheduler.pending_count() >= 1  # start timeout armed
    old_session = window.session
    stops_before = window.player.stop_calls

    window._zap(provider_id, 'b')

    assert window.player.stop_calls > stops_before
    assert window.player.detached is old_session

    window.on_stopped()  # old stream's stop callback, arriving after abort()

    assert window.getProperty('channel_name') == 'Bravo'


def test_digit_during_connecting_aborts_and_stops_player(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn, channel_key='a', name='Alpha', position=0)
    _channel(conn, provider_id, 'b', name='Bravo', position=4)
    window = _window(conn, snapshot)
    window.onInit()
    old_session = window.session
    stops_before = window.player.stop_calls

    window.onAction(xbmcgui.Action(58 + 5))

    assert window.player.stop_calls > stops_before
    assert window.player.detached is old_session


def test_back_during_connecting_and_list_open_aborts_before_closing(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.setFocusId(BTN_PLAYPAUSE_ID)
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_DOWN))
    assert window.getProperty('list_visible') == '1'
    stops_before = window.player.stop_calls
    old_session = window.session

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))

    assert window.player.stop_calls > stops_before
    assert window.getProperty('list_visible') == '0'
    assert window.player.detached is old_session
    assert window.getProperty('state') == 'stopped'
    assert window.getProperty('status_text') == ''


def test_digit_commit_no_match_during_connecting_leaves_stopped_state(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn, channel_key='a', name='Alpha', position=0)
    window = _window(conn, snapshot)
    window.onInit()
    old_session = window.session
    plays_before = len(window.player.plays)

    # No channel is numbered 9 -> commit finds no match.
    window.onAction(xbmcgui.Action(58 + 9))  # ACTION_REMOTE_9 -> digit 9
    window.scheduler.advance(1.5)

    assert window.getProperty('digits') == ''
    assert window.getProperty('state') == 'stopped'
    assert window.player.detached is old_session
    assert len(window.player.plays) == plays_before


def test_ok_while_stopped_starts_a_new_session(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn, channel_key='a', name='Alpha', position=0)
    window = _window(conn, snapshot)
    window.onInit()
    window.onAction(xbmcgui.Action(58 + 9))  # aborts the connecting session -> 'stopped'
    window.scheduler.advance(1.5)
    assert window.getProperty('state') == 'stopped'
    stopped_session = window.session

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_SELECT_ITEM))

    assert window.session is not stopped_session
    assert window.getProperty('state') == 'connecting'


def test_probe_in_flight_discarded_when_aborted_by_digit_press(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn, channel_key='a', name='Alpha')
    events = []

    def slow_probe(url, headers):
        events.append('probe-start')
        window.onAction(xbmcgui.Action(58 + 9))  # digit press aborts the in-flight session
        events.append('probe-end')
        return 401

    window = _window(conn, snapshot, probe_results=None)
    window.probe = slow_probe
    window.onInit()

    window.session.on_error()

    assert events == ['probe-start', 'probe-end']
    assert window.getProperty('state') == 'stopped'
    assert window.getProperty('digits') == '9'


def test_tick_does_nothing_after_close(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window._tick()
    now_title_before = window.getProperty('now_title')
    window.close()

    window.setProperty('now_title', 'sentinel')
    window.setProperty('stream_res', '')
    width_before = window.getControl(PROGRESS_FILL_ID).getWidth()
    xbmc._info_labels['Player.Process(videowidth)'] = '3,840'
    xbmc._info_labels['Player.Process(videoheight)'] = '2,160'
    xbmc._info_labels['VideoPlayer.VideoCodec'] = 'hevc'
    xbmc._info_labels['Player.Process(videofps)'] = '50.000'
    xbmc._info_labels['VideoPlayer.AudioCodec'] = 'eac3'
    xbmc._info_labels['VideoPlayer.AudioChannels'] = '6'
    try:
        window._tick()
    finally:
        xbmc._info_labels.clear()

    assert window.getProperty('now_title') == 'sentinel'
    assert window.getProperty('stream_res') == ''
    assert window.getControl(PROGRESS_FILL_ID).getWidth() == width_before


def test_close_works_when_thread_is_none(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window._thread = None

    window.close()


def test_probe_in_flight_discarded_when_aborted_by_zap(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn, channel_key='a', name='Alpha')
    _channel(conn, provider_id, 'b', name='Bravo', position=1)
    events = []

    def slow_probe(url, headers):
        events.append('probe-start')
        window._zap(provider_id, 'b')
        events.append('probe-end')
        return 401

    window = _window(conn, snapshot, probe_results=None)
    window.probe = slow_probe
    window.onInit()

    window.session.on_error()
    window.scheduler.advance(3)  # pending-transition fallback: no stop callback arrives here

    assert events == ['probe-start', 'probe-end']
    assert window.getProperty('channel_name') == 'Bravo'


def test_on_state_never_blocks_on_window_lock(tmp_path):
    # Lock-order deadlock regression: PlaybackSession calls on_state (which
    # reaches _show_bar) while holding its own internal lock, while the UI
    # thread can hold window._lock and call session.abort() (which takes
    # that same session lock). If _show_bar took window._lock, one thread
    # holding window._lock while another holds the session lock -- each
    # wanting the other's lock -- would deadlock. Prove the callback path
    # never blocks on window._lock by holding it from another thread and
    # driving the callback concurrently.
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()

    held = threading.Event()
    release = threading.Event()

    def hold_window_lock():
        with window._lock:
            held.set()
            release.wait(2.0)

    holder = threading.Thread(target=hold_window_lock)
    holder.daemon = True
    holder.start()
    assert held.wait(1.0)

    try:
        finished = threading.Event()

        def call_on_av_started():
            window.session.on_av_started()
            finished.set()

        caller = threading.Thread(target=call_on_av_started)
        caller.daemon = True
        caller.start()
        caller.join(1.0)

        assert finished.is_set(), 'on_av_started blocked on window._lock'
        assert window.getProperty('bar_visible') == '1'
    finally:
        release.set()
        holder.join(1.0)


# -- catch-up (issue #28) --------------------------------------------------

class RecordingNotify(object):
    def __init__(self):
        self.calls = []

    def __call__(self, heading, message):
        self.calls.append((heading, message))


def test_catchup_property_set_when_catchup_session(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    start_dt = datetime(2026, 1, 1, 10, 0)
    end_dt = datetime(2026, 1, 1, 11, 0)
    catchup = {'start': 0, 'end': 3600, 'now': 3600, 'title': 'Old Show',
               'start_dt': start_dt, 'end_dt': end_dt, 'catchup_id': None}
    window = _window(conn, snapshot, catchup=catchup)
    window.onInit()

    assert window.getProperty('catchup') == '1'
    assert window.getProperty('now_title') == 'Old Show'
    assert window.getProperty('next_title') == ''


def test_catchup_failure_toasts_provider_and_closes_without_opening_list(tmp_path):
    # The addon.getLocalizedString() fake returns a plain "String <id>"
    # placeholder with no %s slot, so the %-substitution against
    # provider_name isn't exercised here (same pre-existing limitation as
    # the untested connection_limit "%d connections" string); this test
    # covers that notify() is called with the provider snapshot present and
    # that Failed's list-opening path is skipped for catch-up.
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn)
    conn.execute("UPDATE provider SET name = 'Acme' WHERE id = ?", (provider_id,))
    snapshot = playback.load_snapshot(conn, provider_id, snapshot['channel_key'])
    start_dt = datetime(2026, 1, 1, 10, 0)
    end_dt = datetime(2026, 1, 1, 11, 0)
    catchup = {'start': 0, 'end': 3600, 'now': 3600, 'title': 'Old Show',
               'start_dt': start_dt, 'end_dt': end_dt, 'catchup_id': None}
    calls = []
    notify = lambda heading, message: calls.append((heading, message))
    window = _window(conn, snapshot, catchup=catchup, probe_results=[401], notify=notify)
    window.onInit()

    window.session.on_error()

    assert len(calls) == 1
    assert calls[0][0] == 'Kodimate'
    assert window.getProperty('list_visible') == '0'


def test_zapping_from_catchup_starts_a_live_session(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn, channel_key='a', name='Alpha', position=0)
    _channel(conn, provider_id, 'b', name='Bravo', position=1)
    start_dt = datetime(2026, 1, 1, 10, 0)
    end_dt = datetime(2026, 1, 1, 11, 0)
    catchup = {'start': 0, 'end': 3600, 'now': 3600, 'title': 'Old Show',
               'start_dt': start_dt, 'end_dt': end_dt, 'catchup_id': None}
    window = _window(conn, snapshot, catchup=catchup)
    window.onInit()
    assert window.getProperty('catchup') == '1'

    window._zap(provider_id, 'b')

    assert window.catchup is None
    assert window.getProperty('catchup') == '0'
    assert window.getProperty('channel_name') == 'Bravo'


def test_catchup_bar_width_reflects_player_time_once_playing(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    snapshot['catchup_mode'] = 'shift'
    start_dt = datetime(2026, 1, 1, 10, 0)
    end_dt = datetime(2026, 1, 1, 11, 0)
    catchup = {'start': 0, 'end': 3600, 'now': 3600, 'title': 'Old Show',
               'start_dt': start_dt, 'end_dt': end_dt, 'catchup_id': None}
    window = _window(conn, snapshot, catchup=catchup)
    window.onInit()

    assert window.getControl(704).getWidth() == 0

    window.player.time = 900
    window.session.on_av_started()
    window._tick()

    assert window.getControl(704).getWidth() == 150  # 25% of PROGRESS_WIDTH(600)
    assert window.getControl(705).getX() == 1086  # 940 + 150 - 4
    assert window.getControl(705).getY() == 78


def test_catchup_tick_updates_width_as_player_time_advances(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    snapshot['catchup_mode'] = 'shift'
    start_dt = datetime(2026, 1, 1, 10, 0)
    end_dt = datetime(2026, 1, 1, 11, 0)
    catchup = {'start': 0, 'end': 3600, 'now': 3600, 'title': 'Old Show',
               'start_dt': start_dt, 'end_dt': end_dt, 'catchup_id': None}
    window = _window(conn, snapshot, catchup=catchup)
    window.onInit()
    window.session.on_av_started()

    window.player.time = 1800
    window._tick()

    assert window.getControl(704).getWidth() == 300  # 50% of PROGRESS_WIDTH(600)


def test_catchup_bar_width_survives_getTime_raising(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    snapshot['catchup_mode'] = 'shift'
    start_dt = datetime(2026, 1, 1, 10, 0)
    end_dt = datetime(2026, 1, 1, 11, 0)
    catchup = {'start': 0, 'end': 3600, 'now': 3600, 'title': 'Old Show',
               'start_dt': start_dt, 'end_dt': end_dt, 'catchup_id': None}
    window = _window(conn, snapshot, catchup=catchup)
    window.onInit()
    window.player.time_raises = True
    window.session.on_av_started()
    window._tick()

    assert window.getControl(704).getWidth() == 0


def test_catchup_elapsed_after_rebuild_uses_getTime_directly_not_doubled(tmp_path):
    # ffmpegdirect catchup mode already includes the session's buffer
    # offset in getTime(): elapsed must be getTime() alone once AV has
    # started, not offset + getTime() (which would double-count it).
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    snapshot['catchup_mode'] = 'shift'
    start_dt = datetime(2026, 1, 1, 10, 0)
    end_dt = datetime(2026, 1, 1, 11, 0)
    catchup = {'start': 0, 'end': 3600, 'now': 3600, 'title': 'Old Show',
               'start_dt': start_dt, 'end_dt': end_dt, 'catchup_id': None, 'offset': 600}
    window = _window(conn, snapshot, catchup=catchup)
    window.onInit()
    window.session.on_av_started()
    window.player.time = 610  # N + 10

    assert window._catchup_elapsed_seconds() == 610


def test_catchup_native_seek_within_programme_with_nonzero_offset_session(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    now = datetime(2026, 1, 1, 12, 30)
    start_dt = datetime(2026, 1, 1, 12, 0)  # Show3 12:00-13:00, airing now
    end_dt = datetime(2026, 1, 1, 13, 0)
    catchup_dict = {
        'start': _epoch(start_dt), 'end': _epoch(end_dt), 'now': _epoch(now),
        'title': 'Show3', 'start_dt': start_dt, 'end_dt': end_dt, 'catchup_id': None,
        'offset': 600,
    }
    window = _window(conn, snapshot, now_fn=FakeNow(now), catchup=catchup_dict)
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 0
    window.player.time = 700  # absolute elapsed position within the programme
    window.setFocusId(SEEK_ROW_ID)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))
    window.scheduler.advance(0.75)

    assert window.player.seek_calls == [690]
    assert window.catchup is catchup_dict  # unchanged: native seek, no rebuild


# -- generation change (issue #32) --------------------------------------

def test_generation_change_refreshes_now_next_without_touching_stream(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn, name='Alpha')
    eid = _epg_source(conn, provider_id)
    _programme(conn, eid, 'a', '2026-01-01T11:30:00Z', '2026-01-01T12:00:00Z', 'Now Show')
    now = datetime(2026, 1, 1, 11, 45)
    window = _window(conn, snapshot, now_fn=FakeNow(now))
    window.onInit()
    window.session.on_av_started()

    conn.execute("UPDATE programme SET title = 'Updated Show' WHERE title = 'Now Show'")
    _bump_generation(2)
    _notify_refreshed(window)

    assert window.getProperty('now_title') == 'Updated Show'
    assert window.player.stop_calls == 0
    assert window.session is not None


def test_generation_change_deferred_while_digits_pending_then_applied_on_commit(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn, name='Alpha')
    eid = _epg_source(conn, provider_id)
    _programme(conn, eid, 'a', '2026-01-01T11:30:00Z', '2026-01-01T12:00:00Z', 'Now Show')
    now = datetime(2026, 1, 1, 11, 45)
    window = _window(conn, snapshot, now_fn=FakeNow(now))
    window.onInit()
    window.session.on_av_started()

    window._on_digit(9)

    conn.execute("UPDATE programme SET title = 'Updated Show' WHERE title = 'Now Show'")
    _bump_generation(2)
    _notify_refreshed(window)

    assert window.getProperty('now_title') == 'Now Show'

    window._cancel_digit_entry()

    assert window.getProperty('now_title') == 'Updated Show'


def test_generation_change_reselects_overlay_channel_by_key(tmp_path):
    conn = _conn(tmp_path)
    p1, snapshot_a = _setup_channel(conn, channel_key='a', name='Alpha')
    _channel(conn, p1, 'b', name='Beta', position=1)
    window = _window(conn, snapshot_a)
    window.onInit()
    window.session.on_av_started()
    window._open_list()

    conn.execute("UPDATE channel SET name = 'Alpha2' WHERE channel_key = 'a'")
    _bump_generation(2)
    _notify_refreshed(window)

    channels_control = window.getControl(CHANNELS_LIST_ID)
    assert channels_control.getSelectedItem().getProperty('channel_key') == 'a'
    assert channels_control.getSelectedItem().getLabel() == 'Alpha2'


def test_generation_change_overlay_selects_nearest_number_when_stale(tmp_path):
    conn = _conn(tmp_path)
    p1, snapshot_a = _setup_channel(conn, channel_key='a', name='Alpha', position=0)
    _channel(conn, p1, 'b', name='Beta', position=1)
    _channel(conn, p1, 'c', name='Gamma', position=2)
    window = _window(conn, snapshot_a)
    window.onInit()
    window.session.on_av_started()
    window._open_list()

    conn.execute("UPDATE channel SET stale_since = '2026-01-01T00:00:00' WHERE channel_key = 'a'")
    _bump_generation(2)
    _notify_refreshed(window)

    channels_control = window.getControl(CHANNELS_LIST_ID)
    # 'a' (number 0) went Stale; the nearest remaining channel by number is
    # 'b' (number 1), not 'c' (number 2).
    assert channels_control.getSelectedItem().getProperty('channel_key') == 'b'
    # The snapshot/session are untouched -- still playing 'a'.
    assert window.player.stop_calls == 0


def test_generation_watcher_stopped_on_close(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.close()


# -- autoplay: remembering the last channel (issue #29) -----------------

def test_onInit_records_live_session_as_last_channel(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn, channel_key='a', name='Alpha')
    window = _window(conn, snapshot)
    window.onInit()

    assert autoplay.resolve_autoplay_channel(conn) == (provider_id, 'a')


def test_zap_updates_last_channel(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn, channel_key='a', name='Alpha')
    _channel(conn, provider_id, 'b', name='Bravo', position=1)
    window = _window(conn, snapshot)
    window.onInit()

    window._zap(provider_id, 'b')
    window.on_stopped()  # old stream's stop callback, arriving after abort()

    assert autoplay.resolve_autoplay_channel(conn) == (provider_id, 'b')


def test_catchup_session_does_not_overwrite_last_channel(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn, channel_key='a', name='Alpha')
    _channel(conn, provider_id, 'b', name='Bravo', position=1)
    autoplay.remember_last_channel(conn, provider_id, 'b')
    start_dt = datetime(2026, 1, 1, 10, 0)
    end_dt = datetime(2026, 1, 1, 11, 0)
    catchup = {'start': 0, 'end': 3600, 'now': 3600, 'title': 'Old Show',
               'start_dt': start_dt, 'end_dt': end_dt, 'catchup_id': None}
    window = _window(conn, snapshot, catchup=catchup)
    window.onInit()

    assert autoplay.resolve_autoplay_channel(conn) == (provider_id, 'b')


# -- Recent (issue #94) ---------------------------------------------------

def test_entering_playing_records_the_channel_in_recent(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn, channel_key='a')
    window = _window(conn, snapshot, now_fn=lambda: datetime(2026, 11, 6, 10, 15, 30))
    window.onInit()
    assert history.recent_keys(conn) == []  # Connecting is not watching yet

    window.session.on_av_started()

    assert conn.execute(
        "SELECT provider_id, channel_key, last_played_at FROM channel_history"
    ).fetchall() == [(provider_id, 'a', '2026-11-06T10:15:30Z')]


def test_a_failed_session_is_not_recorded_in_recent(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot, probe_results=[401])
    window.onInit()

    window.session.on_error()

    assert window.getProperty('state') == 'failed'
    assert history.recent_keys(conn) == []


def test_a_catchup_session_counts_against_its_channel_in_recent(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn, channel_key='a', name='Alpha')
    _channel(conn, provider_id, 'b', name='Bravo', position=1)
    history.record_played(conn, provider_id, 'b', '2026-01-01T00:00:00Z')
    snapshot['catchup_mode'] = 'shift'
    catchup = {'start': 0, 'end': 3600, 'now': 3600, 'title': 'Old Show',
               'start_dt': datetime(2026, 1, 1, 10, 0), 'end_dt': datetime(2026, 1, 1, 11, 0),
               'catchup_id': None}
    window = _window(conn, snapshot, catchup=catchup)
    window.onInit()

    window.session.on_av_started()

    assert history.recent_keys(conn) == [(provider_id, 'a'), (provider_id, 'b')]


def test_a_recent_write_failure_does_not_disturb_playback(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()

    def boom(*args):
        raise RuntimeError('disk full')
    monkeypatch.setattr(history, 'record_played', boom)
    window.session.on_av_started()

    assert window.getProperty('state') == 'playing'


# -- stream info -------------------------------------------------------

def test_tick_sets_stream_properties_while_playing(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    xbmc._info_labels['Player.Process(videowidth)'] = '3,840'
    xbmc._info_labels['Player.Process(videoheight)'] = '2,160'
    xbmc._info_labels['VideoPlayer.VideoCodec'] = 'hevc'
    xbmc._info_labels['Player.Process(videofps)'] = '50.000'
    xbmc._info_labels['VideoPlayer.AudioCodec'] = 'eac3'
    xbmc._info_labels['VideoPlayer.AudioChannels'] = '6'
    try:
        window._tick()
        assert window.getProperty('stream_res') == '4K'
        assert window.getProperty('stream_fps') == '50fps'
        assert window.getProperty('stream_vcodec') == 'HEVC'
        assert window.getProperty('stream_audio') == 'EAC3 5.1'
    finally:
        xbmc._info_labels.clear()


def test_tick_leaves_stream_properties_unset_until_all_resolved(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    xbmc._info_labels['Player.Process(videowidth)'] = '3,840'
    xbmc._info_labels['Player.Process(videoheight)'] = '2,160'
    xbmc._info_labels['VideoPlayer.VideoCodec'] = 'hevc'
    xbmc._info_labels['Player.Process(videofps)'] = '0'
    xbmc._info_labels['VideoPlayer.AudioCodec'] = 'eac3'
    xbmc._info_labels['VideoPlayer.AudioChannels'] = '6'
    try:
        window._tick()
        assert window.getProperty('stream_res') == ''
        assert window.getProperty('stream_fps') == ''
        assert window.getProperty('stream_vcodec') == ''
        assert window.getProperty('stream_audio') == ''

        xbmc._info_labels['Player.Process(videofps)'] = '50'
        window._tick()
        assert window.getProperty('stream_res') == '4K'
        assert window.getProperty('stream_fps') == '50fps'
        assert window.getProperty('stream_vcodec') == 'HEVC'
        assert window.getProperty('stream_audio') == 'EAC3 5.1'
    finally:
        xbmc._info_labels.clear()


def test_zap_clears_stream_properties(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn, channel_key='a', name='Alpha')
    _channel(conn, provider_id, 'b', name='Bravo', position=1)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window.setProperty('stream_res', '4K')
    window.setProperty('stream_fps', '50fps')
    window.setProperty('stream_vcodec', 'HEVC')
    window.setProperty('stream_audio', 'EAC3 5.1')

    window._zap(provider_id, 'b')
    window.on_stopped()  # old stream's stop callback, arriving after abort()

    assert window.getProperty('stream_res') == ''
    assert window.getProperty('stream_fps') == ''
    assert window.getProperty('stream_vcodec') == ''
    assert window.getProperty('stream_audio') == ''


def test_open_list_on_init_opens_the_overlay(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn, channel_key='a', name='Alpha')
    window = _window(conn, snapshot, open_list_on_init=True)
    window.onInit()

    assert window.getProperty('list_visible') == '1'
    assert window._list_open is True


# -- OSD Left/Right programme stepping (issue #30) --------------------------

import calendar as _calendar


def _epoch(dt):
    return _calendar.timegm(dt.utctimetuple())


def _setup_channel_with_programmes(conn):
    provider_id, snapshot = _setup_channel(conn, channel_key='a', name='Alpha')
    eid = _epg_source(conn, provider_id)
    _programme(conn, eid, 'a', '2026-01-01T10:00:00Z', '2026-01-01T11:00:00Z', 'Show1')
    _programme(conn, eid, 'a', '2026-01-01T11:00:00Z', '2026-01-01T12:00:00Z', 'Show2')
    _programme(conn, eid, 'a', '2026-01-01T12:00:00Z', '2026-01-01T13:00:00Z', 'Show3')
    _programme(conn, eid, 'a', '2026-01-01T13:00:00Z', '2026-01-01T14:00:00Z', 'Show4')
    snapshot['catchup_mode'] = 'shift'
    snapshot['catchup_days'] = 3
    return provider_id, snapshot


def test_left_right_do_not_open_list(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    now = datetime(2026, 1, 1, 12, 30)
    window = _window(conn, snapshot, now_fn=FakeNow(now))
    window.onInit()
    window.session.on_av_started()
    window.setFocusId(PROGRAMME_ROW_ID)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))

    assert window.getProperty('list_visible') == '0'
    assert window._list_open is False


def test_up_down_still_open_list_in_playback(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    now = datetime(2026, 1, 1, 12, 30)
    window = _window(conn, snapshot, now_fn=FakeNow(now))
    window.onInit()
    window.session.on_av_started()
    window.setFocusId(PROGRAMME_ROW_ID)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_UP))

    assert window.getProperty('list_visible') == '1'


def test_step_left_updates_osd_immediately_without_stream_change(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    now = datetime(2026, 1, 1, 12, 30)
    window = _window(conn, snapshot, now_fn=FakeNow(now))
    window.onInit()
    window.session.on_av_started()
    window.setFocusId(PROGRAMME_ROW_ID)
    plays_before = len(window.player.plays)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))

    assert window.getProperty('now_title') == 'Show2'
    assert len(window.player.plays) == plays_before


def test_step_commits_after_debounce_with_exactly_one_play(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    now = datetime(2026, 1, 1, 12, 30)
    window = _window(conn, snapshot, now_fn=FakeNow(now))
    window.onInit()
    window.session.on_av_started()
    window.setFocusId(PROGRAMME_ROW_ID)
    plays_before = len(window.player.plays)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))
    window.scheduler.advance(1.5)
    window.on_stopped()  # old stream's stop callback, arriving after abort()

    assert len(window.player.plays) == plays_before + 1
    assert window.catchup is not None
    assert window.catchup['title'] == 'Show2'


def test_rapid_left_presses_commit_only_once(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    now = datetime(2026, 1, 1, 12, 30)
    window = _window(conn, snapshot, now_fn=FakeNow(now))
    window.onInit()
    window.session.on_av_started()
    window.setFocusId(PROGRAMME_ROW_ID)
    plays_before = len(window.player.plays)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))
    window.scheduler.advance(0.5)
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))
    window.scheduler.advance(0.5)
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))

    assert len(window.player.plays) == plays_before
    assert window.getProperty('now_title') == 'Show1'

    window.scheduler.advance(1.5)
    window.on_stopped()  # old stream's stop callback, arriving after abort()

    assert len(window.player.plays) == plays_before + 1
    assert window.catchup['title'] == 'Show1'


def test_step_clamps_at_earliest_loaded_programme(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    now = datetime(2026, 1, 1, 10, 30)  # Show1 is "now"
    window = _window(conn, snapshot, now_fn=FakeNow(now))
    window.onInit()
    window.session.on_av_started()
    window.setFocusId(PROGRAMME_ROW_ID)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))

    assert window.getProperty('now_title') == 'Show1'
    assert window.scheduler.pending_count() == 0 or window._step_timer is None


def test_back_cancels_pending_step_and_restores_osd(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    now = datetime(2026, 1, 1, 12, 30)
    window = _window(conn, snapshot, now_fn=FakeNow(now))
    window.onInit()
    window.session.on_av_started()
    window.setFocusId(PROGRAMME_ROW_ID)
    plays_before = len(window.player.plays)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))
    assert window.getProperty('now_title') == 'Show2'

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))

    assert window.getProperty('now_title') == 'Show3'
    assert window._step_programme is None
    window.scheduler.advance(1.5)
    assert len(window.player.plays) == plays_before


def test_step_to_now_while_in_catchup_goes_live(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    now = datetime(2026, 1, 1, 12, 30)  # Show3 airing now
    start_dt = datetime(2026, 1, 1, 11, 0)
    end_dt = datetime(2026, 1, 1, 12, 0)
    catchup_dict = {
        'start': _epoch(start_dt), 'end': _epoch(end_dt), 'now': _epoch(now),
        'title': 'Show2', 'start_dt': start_dt, 'end_dt': end_dt, 'catchup_id': None,
    }
    window = _window(conn, snapshot, now_fn=FakeNow(now), catchup=catchup_dict)
    window.onInit()
    window.session.on_av_started()
    window.setFocusId(PROGRAMME_ROW_ID)
    assert window.getProperty('catchup') == '1'

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))
    window.scheduler.advance(1.5)
    window.on_stopped()  # old stream's stop callback, arriving after abort()

    assert window.catchup is None
    assert window.getProperty('catchup') == '0'


def test_ok_on_bar_visible_opens_dialog_and_starts_catchup(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    now = datetime(2026, 1, 1, 12, 30)  # Show3 airing now

    class _Dialog(object):
        opened_with = None
        result = 'start_over'

        @classmethod
        def open(cls, **kwargs):
            _Dialog.opened_with = kwargs
            return cls()

    window = _window(conn, snapshot, now_fn=FakeNow(now), dialog_cls=_Dialog)
    window.onInit()
    window.session.on_av_started()
    window.setFocusId(PROGRAMME_ROW_ID)
    plays_before = len(window.player.plays)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_SELECT_ITEM))
    window.on_stopped()  # old stream's stop callback, arriving after abort()

    assert _Dialog.opened_with['title'] == 'Show3'
    assert 'start_over' in _Dialog.opened_with['actions']
    assert window.catchup is not None
    assert window.catchup['title'] == 'Show3'
    assert len(window.player.plays) == plays_before + 1


def test_ok_on_bar_visible_watch_live_from_catchup(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    now = datetime(2026, 1, 1, 12, 30)
    start_dt = datetime(2026, 1, 1, 11, 0)
    end_dt = datetime(2026, 1, 1, 12, 0)
    catchup_dict = {
        'start': _epoch(start_dt), 'end': _epoch(end_dt), 'now': _epoch(now),
        'title': 'Show2', 'start_dt': start_dt, 'end_dt': end_dt, 'catchup_id': None,
    }

    class _Dialog(object):
        result = 'watch_live'

        @classmethod
        def open(cls, **kwargs):
            return cls()

    window = _window(conn, snapshot, now_fn=FakeNow(now), catchup=catchup_dict, dialog_cls=_Dialog)
    window.onInit()
    window.session.on_av_started()
    window.setFocusId(PROGRAMME_ROW_ID)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_SELECT_ITEM))
    window.on_stopped()  # old stream's stop callback, arriving after abort()

    assert window.catchup is None
    assert window.getProperty('catchup') == '0'


def test_ok_on_bar_visible_cancels_pending_step(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    now = datetime(2026, 1, 1, 12, 30)

    class _Dialog(object):
        result = None

        @classmethod
        def open(cls, **kwargs):
            return cls()

    window = _window(conn, snapshot, now_fn=FakeNow(now), dialog_cls=_Dialog)
    window.onInit()
    window.session.on_av_started()
    window.setFocusId(PROGRAMME_ROW_ID)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_SELECT_ITEM))

    assert window._step_timer is None
    assert window._step_programme is None


# -- CATCH-UP position/duration label (issue #30) ----------------------------

def test_catchup_bar_shows_position_over_duration(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    snapshot['catchup_mode'] = 'shift'
    start_dt = datetime(2026, 1, 1, 10, 0)
    end_dt = datetime(2026, 1, 1, 11, 0)
    catchup_dict = {'start': 0, 'end': 3600, 'now': 3600, 'title': 'Old Show',
                     'start_dt': start_dt, 'end_dt': end_dt, 'catchup_id': None}
    window = _window(conn, snapshot, catchup=catchup_dict)
    window.onInit()
    window.player.time = 900
    window.session.on_av_started()
    window._tick()

    assert window.getProperty('now_times') == u'0:15:00 / 1:00:00'


# -- Up-next countdown (issue #30) -------------------------------------------

def _catchup_end_setup(conn, next_state='live'):
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    start_dt = datetime(2026, 1, 1, 11, 0)
    end_dt = datetime(2026, 1, 1, 12, 0)
    now = datetime(2026, 1, 1, 12, 30) if next_state == 'live' else datetime(2026, 1, 1, 13, 30)
    catchup_dict = {
        'start': _epoch(start_dt), 'end': _epoch(end_dt), 'now': _epoch(end_dt),
        'title': 'Show2', 'start_dt': start_dt, 'end_dt': end_dt, 'catchup_id': None,
    }
    window = _window(conn, snapshot, now_fn=FakeNow(now), catchup=catchup_dict)
    return window


def test_tick_reaching_duration_starts_upnext_countdown(tmp_path):
    conn = _conn(tmp_path)
    window = _catchup_end_setup(conn)
    window.onInit()
    window.session.on_av_started()
    window.player.time = 3600  # duration = end(3600) - start(0) = 3600

    window._tick()

    assert window.getProperty('upnext') == '1'
    assert window.getProperty('upnext_title') == 'Show3'
    assert window.getProperty('upnext_seconds') == '5'
    assert window.player.stop_calls == 0  # video kept playing under the countdown


def test_upnext_countdown_ticks_down_and_awaits_stopped_before_playing_next(tmp_path):
    conn = _conn(tmp_path)
    window = _catchup_end_setup(conn)
    window.onInit()
    window.session.on_av_started()
    window.player.time = 3600
    window._tick()
    plays_before = len(window.player.plays)

    for _ in range(5):
        window.scheduler.advance(1)

    assert window.getProperty('upnext') == '0'
    assert window.player.stop_calls == 1
    assert len(window.player.plays) == plays_before  # not yet -- awaiting onPlayBackStopped

    window.on_stopped()

    assert len(window.player.plays) == plays_before + 1
    assert window.catchup is None  # Show3 is airing now -> live
    assert window.getProperty('catchup') == '0'


def test_upnext_fallback_timer_proceeds_if_stopped_callback_never_arrives(tmp_path):
    conn = _conn(tmp_path)
    window = _catchup_end_setup(conn)
    window.onInit()
    window.session.on_av_started()
    window.player.time = 3600
    window._tick()
    plays_before = len(window.player.plays)

    for _ in range(5):
        window.scheduler.advance(1)  # expiry: player.stop() called, awaiting callback
    window.scheduler.advance(3)  # fallback fires

    assert len(window.player.plays) == plays_before + 1
    assert window.catchup is None


def test_upnext_next_programme_past_starts_catchup_session(tmp_path):
    conn = _conn(tmp_path)
    window = _catchup_end_setup(conn, next_state='past')
    window.onInit()
    window.session.on_av_started()
    window.player.time = 3600
    window._tick()
    for _ in range(5):
        window.scheduler.advance(1)
    plays_before = len(window.player.plays)

    window.on_stopped()

    assert len(window.player.plays) == plays_before + 1
    assert window.catchup is not None
    assert window.catchup['title'] == 'Show3'


def test_upnext_no_next_programme_closes_window(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn, channel_key='a', name='Alpha')
    eid = _epg_source(conn, provider_id)
    start_dt = datetime(2026, 1, 1, 11, 0)
    end_dt = datetime(2026, 1, 1, 12, 0)
    _programme(conn, eid, 'a', '2026-01-01T11:00:00Z', '2026-01-01T12:00:00Z', 'Show2')
    now = datetime(2026, 1, 1, 12, 30)
    catchup_dict = {
        'start': _epoch(start_dt), 'end': _epoch(end_dt), 'now': _epoch(end_dt),
        'title': 'Show2', 'start_dt': start_dt, 'end_dt': end_dt, 'catchup_id': None,
    }
    window = _window(conn, snapshot, now_fn=FakeNow(now), catchup=catchup_dict)
    window.onInit()
    window.session.on_av_started()
    window.player.time = 3600
    window._tick()

    for _ in range(5):
        window.scheduler.advance(1)
    window.on_stopped()

    assert window._stop_event.is_set()


def test_back_during_upnext_countdown_aborts_and_closes(tmp_path):
    conn = _conn(tmp_path)
    window = _catchup_end_setup(conn)
    window.onInit()
    window.session.on_av_started()
    window.player.time = 3600
    window._tick()

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))

    assert window._stop_event.is_set()
    assert window.player.stop_calls >= 1


def test_up_down_during_upnext_cancels_countdown_and_opens_list(tmp_path):
    conn = _conn(tmp_path)
    window = _catchup_end_setup(conn)
    window.onInit()
    window.session.on_av_started()
    window.player.time = 3600
    window._tick()
    window.setFocusId(PROGRAMME_ROW_ID)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_UP))

    assert window.getProperty('upnext') == '0'
    assert window.getProperty('list_visible') == '1'


def test_on_ended_near_duration_routes_to_upnext_instead_of_reconnect(tmp_path):
    conn = _conn(tmp_path)
    window = _catchup_end_setup(conn)
    window.onInit()
    window.session.on_av_started()
    window.player.time = 3598  # within the 5s tolerance of duration=3600

    window.on_ended()

    assert window.getProperty('upnext') == '1'
    assert window.getProperty('state') != 'reconnecting'


# -- Back from Catch-up (issue #30) ------------------------------------------

def test_back_on_bare_video_bar_hidden_in_catchup_closes_and_stops(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    snapshot['catchup_mode'] = 'shift'
    start_dt = datetime(2026, 1, 1, 10, 0)
    end_dt = datetime(2026, 1, 1, 11, 0)
    catchup_dict = {'start': 0, 'end': 3600, 'now': 3600, 'title': 'Old Show',
                     'start_dt': start_dt, 'end_dt': end_dt, 'catchup_id': None}
    window = _window(conn, snapshot, catchup=catchup_dict)
    window.onInit()
    window.session.on_av_started()
    window._hide_bar()
    assert window.getProperty('bar_visible') == '0'

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))

    assert window._stop_event.is_set()
    assert window.player.stop_calls >= 1


def test_action_stop_aborts_and_closes(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    stops_before = window.player.stop_calls

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_STOP))

    assert window.player.stop_calls > stops_before
    assert window._stop_event.is_set()


# -- OSD transport controls: seek stepping, pause/resume, behind-live -------

def test_bar_shown_defaults_focus_to_seek_row(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()

    assert window.getFocusId() == SEEK_ROW_ID


def test_programme_row_up_opens_list(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.setFocusId(PROGRAMME_ROW_ID)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_UP))

    assert window.getProperty('list_visible') == '1'


def test_programme_row_down_moves_focus_to_seek_row(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.setFocusId(PROGRAMME_ROW_ID)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_DOWN))

    assert window.getFocusId() == SEEK_ROW_ID
    assert window.getProperty('list_visible') == '0'


def test_seek_row_up_moves_focus_to_programme_row(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.setFocusId(SEEK_ROW_ID)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_UP))

    assert window.getFocusId() == PROGRAMME_ROW_ID
    assert window.getProperty('list_visible') == '0'


def test_seek_row_down_moves_focus_to_playpause_button(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.setFocusId(SEEK_ROW_ID)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_DOWN))

    assert window.getFocusId() == BTN_PLAYPAUSE_ID
    assert window.getProperty('list_visible') == '0'


def test_seek_left_in_buffer_calls_seektime_natively(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    now = datetime(2026, 1, 1, 12, 30)
    window = _window(conn, snapshot, now_fn=FakeNow(now))
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 100
    window.player.time = 50
    window.setFocusId(SEEK_ROW_ID)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))
    assert window.getProperty('seek_step') == '-10s'

    window.scheduler.advance(0.75)

    assert window.player.seek_calls == [40]
    assert window.getProperty('seek_step') == ''
    assert window.catchup is None


def test_seek_forward_past_buffer_end_on_live_session_clamps_to_live(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    now = datetime(2026, 1, 1, 12, 30)
    window = _window(
        conn, snapshot, now_fn=FakeNow(now),
        seek_steps=[-6000, 6000],
    )
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 100
    window.player.time = 40
    window.setFocusId(SEEK_ROW_ID)
    plays_before = len(window.player.plays)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_BIG_STEP_FORWARD))
    window.scheduler.advance(0.75)

    assert window.player.seek_calls == [100]
    assert window.getProperty('behind_live') == '0'
    assert len(window.player.plays) == plays_before
    assert window.catchup is None


def test_rewind_inside_buffer_grows_behind_counter(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    now = datetime(2026, 1, 1, 12, 30)
    window = _window(conn, snapshot, now_fn=FakeNow(now))
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 100
    window.player.time = 100
    window.setFocusId(SEEK_ROW_ID)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))
    window.scheduler.advance(0.75)

    assert window.player.seek_calls == [90]
    assert window.getProperty('behind_text') == '-00:10'
    assert window.getProperty('behind_live') == '1'


def test_seek_outside_buffer_rebuilds_catchup_session(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    now = datetime(2026, 1, 1, 12, 30)  # Show3 12:00-13:00 airing
    window = _window(
        conn, snapshot, now_fn=FakeNow(now),
        seek_steps=[-3600, -1800, -600, 600, 1800, 3600],
    )
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 100
    window.player.time = 50
    window.setFocusId(SEEK_ROW_ID)
    plays_before = len(window.player.plays)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_BIG_STEP_BACK))
    window.scheduler.advance(0.75)
    window.on_stopped()  # old stream's stop callback, arriving after abort()

    assert window.catchup is not None
    assert window.catchup['title'] == 'Show2'
    assert window.catchup['offset'] > 0
    assert len(window.player.plays) == plays_before + 1


def test_seek_left_on_unseekable_live_stream_starts_over_airing_programme(tmp_path):
    # Regression: rewind on a live, unseekable (getTotalTime()==0) TS stream
    # used to _zap() the live URL for a still-airing programme, which the
    # provider then refused as an immediate reconnect ("unavailable"). It
    # must instead rebuild a Catch-up (Start Over) session for that
    # programme, and only once the old stream's own stop callback (or the
    # fallback) arrives -- never forwarding that stop to the new session.
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    now = datetime(2026, 1, 1, 12, 30)  # Show3 12:00-13:00 airing
    window = _window(conn, snapshot, now_fn=FakeNow(now))
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 0  # unseekable live TS: no player buffer
    window.player.time = 0
    window.setFocusId(SEEK_ROW_ID)
    plays_before = len(window.player.plays)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))
    window.scheduler.advance(0.75)

    # The old stream's stop callback has not arrived yet: no new play, and
    # the OSD shows 'connecting', never a 'stopped' flash.
    assert len(window.player.plays) == plays_before
    assert window.getProperty('state') == 'connecting'

    old_session = window.session
    window.on_stopped()  # old stream's stop callback, arriving after abort()

    assert window.session is not old_session
    assert window.catchup is not None
    assert window.catchup['title'] == 'Show3'
    assert window.catchup['start'] == _epoch(datetime(2026, 1, 1, 12, 0))
    # now (12:30) is 1800s into Show3 (12:00-13:00); a 10s rewind targets 1790s in.
    assert window.catchup['offset'] == 1790
    assert len(window.player.plays) == plays_before + 1


def test_seek_rebuild_fallback_starts_session_if_no_stop_arrives(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    now = datetime(2026, 1, 1, 12, 30)  # Show3 12:00-13:00 airing
    window = _window(conn, snapshot, now_fn=FakeNow(now))
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 0
    window.player.time = 0
    window.setFocusId(SEEK_ROW_ID)
    plays_before = len(window.player.plays)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))
    window.scheduler.advance(0.75)
    assert len(window.player.plays) == plays_before

    window.scheduler.advance(3)  # no stop callback ever arrives

    assert window.catchup is not None
    assert window.catchup['title'] == 'Show3'
    assert len(window.player.plays) == plays_before + 1


def test_seek_rebuild_old_stream_stop_not_forwarded_to_old_session(tmp_path):
    # The defect: the outgoing session's onPlayBackStopped/Ended, arriving
    # after _replace_session() already asked it to abort, used to be
    # forwarded straight to whatever `self.session` was (see
    # _on_player_stop_or_end) -- by the time it arrived that was already
    # the freshly-started new session, so the stale callback aborted it.
    # It must instead be consumed to drive the deferred transition, never
    # reach a session's on_stopped/on_ended at all.
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    now = datetime(2026, 1, 1, 12, 30)  # Show3 12:00-13:00 airing
    window = _window(conn, snapshot, now_fn=FakeNow(now))
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 0
    window.player.time = 0
    window.setFocusId(SEEK_ROW_ID)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))
    window.scheduler.advance(0.75)
    old_session = window.session
    stop_forwarded = []
    old_session.on_stopped = lambda: stop_forwarded.append(True)

    window.on_stopped()  # old stream's stop callback, arriving after abort()

    assert stop_forwarded == []
    assert window.session is not old_session
    assert window.catchup is not None


def test_back_while_transition_pending_cancels_it(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    now = datetime(2026, 1, 1, 12, 30)  # Show3 12:00-13:00 airing
    window = _window(conn, snapshot, now_fn=FakeNow(now))
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 0
    window.player.time = 0
    window.setFocusId(SEEK_ROW_ID)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))
    window.scheduler.advance(0.75)
    assert window.getProperty('state') == 'connecting'

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))

    assert window.getProperty('state') == 'stopped'
    assert window._pending_transition is None

    window.on_stopped()  # a late stop callback must not resurrect the transition

    assert window.catchup is None
    assert window.getProperty('state') == 'stopped'


def test_seek_left_in_buffer_on_channel_without_catchup_window_is_native(tmp_path):
    # All live sessions now play through the ffmpegdirect timeshift buffer,
    # so a rewind inside that buffer is native even without a Catch-up
    # Window -- the window only gates starting a Catch-up session. The
    # rewind/fast-forward on-screen buttons stay hidden on such a channel
    # (seekable == '0'); remote rewind/skip actions still reach the seek
    # path directly.
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 100
    window.player.time = 50
    window.setFocusId(SEEK_ROW_ID)

    assert window.getProperty('seekable') == '0'

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))
    window.scheduler.advance(0.75)

    assert window.player.seek_calls == [40]
    assert window.catchup is None


def test_seek_button_click_in_buffer_on_channel_without_catchup_window_is_native(tmp_path):
    # The rewind button is hidden (seekable == '0'), but its control id
    # stays reachable (e.g. a lingering remote/focus click) and must keep
    # seeking natively rather than being blocked.
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 100
    window.player.time = 50

    window.onClick(BTN_REWIND_ID)
    window.scheduler.advance(0.75)

    assert window.player.seek_calls == [40]
    assert window.catchup is None


def test_seek_before_buffer_on_channel_without_catchup_window_clamps_to_buffer_start(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    calls = []
    notify = lambda heading, message: calls.append((heading, message))
    window = _window(conn, snapshot, notify=notify)
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 100
    window.player.time = 5
    window.setFocusId(SEEK_ROW_ID)
    plays_before = len(window.player.plays)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))
    window.scheduler.advance(0.75)

    assert window.player.seek_calls == [0]
    assert len(window.player.plays) == plays_before
    assert window.catchup is None
    assert calls == []


def test_seek_before_buffer_not_yet_built_on_channel_without_catchup_window_does_nothing(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 0
    window.player.time = 0
    window.setFocusId(SEEK_ROW_ID)
    plays_before = len(window.player.plays)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))
    window.scheduler.advance(0.75)

    assert window.player.seek_calls == []
    assert len(window.player.plays) == plays_before
    assert window.catchup is None


def test_pause_still_works_on_channel_without_catchup_window(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 100
    window.player.time = 50

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_PAUSE))

    assert window.getProperty('paused') == '1'
    assert window.player.pause_calls == 1

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_PAUSE))

    assert window.getProperty('paused') == '0'
    assert window.player.pause_calls == 2


def test_seekable_property_set_when_channel_has_catchup_window(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    snapshot['catchup_days'] = 3
    snapshot['catchup_mode'] = 'shift'
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 100
    window.player.time = 50
    window.setFocusId(SEEK_ROW_ID)

    assert window.getProperty('seekable') == '1'

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))
    assert window.getProperty('seek_step') == '-10s'
    window.scheduler.advance(0.75)
    assert window.player.seek_calls == [40]


def test_button_row_excludes_rewind_and_fastforward_when_not_seekable(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    assert window.getProperty('seekable') == '0'

    assert BTN_REWIND_ID not in window._visible_button_row_ids()
    assert BTN_FASTFORWARD_ID not in window._visible_button_row_ids()


def test_pause_cancels_pending_seek(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    snapshot['catchup_days'] = 3
    snapshot['catchup_mode'] = 'shift'
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 100
    window.player.time = 50
    window.setFocusId(SEEK_ROW_ID)
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))
    assert window.getProperty('seek_step') == '-10s'

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_PAUSE))

    assert window.getProperty('seek_step') == ''
    assert window._seek_timer is None
    window.scheduler.advance(0.75)
    assert window.player.seek_calls == []


def test_seek_committed_while_paused_in_buffer_stays_paused(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    snapshot['catchup_days'] = 3
    snapshot['catchup_mode'] = 'shift'
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 100
    window.player.time = 50
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_PAUSE))
    assert window.getProperty('paused') == '1'
    window.setFocusId(SEEK_ROW_ID)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))
    window.scheduler.advance(0.75)

    assert window.player.seek_calls == [40]
    assert window.getProperty('paused') == '1'


def test_seek_committed_while_paused_beyond_buffer_clears_paused(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    now = datetime(2026, 1, 1, 12, 30)  # Show3 12:00-13:00 airing
    window = _window(
        conn, snapshot, now_fn=FakeNow(now),
        seek_steps=[-3600, -1800, -600, 600, 1800, 3600],
    )
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 100
    window.player.time = 50
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_PAUSE))
    assert window.getProperty('paused') == '1'
    window.setFocusId(SEEK_ROW_ID)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_BIG_STEP_BACK))
    window.scheduler.advance(0.75)
    assert window.getProperty('paused') == '0'  # cleared synchronously, not deferred

    window.on_stopped()  # old stream's stop callback, arriving after abort()

    assert window.catchup is not None
    assert window.catchup['title'] == 'Show2'
    assert window.getProperty('paused') == '0'


def test_seek_forward_past_live_edge_goes_live(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    now = datetime(2026, 1, 1, 12, 30)
    start_dt = datetime(2026, 1, 1, 11, 0)
    end_dt = datetime(2026, 1, 1, 12, 0)
    catchup_dict = {
        'start': _epoch(start_dt), 'end': _epoch(end_dt), 'now': _epoch(now),
        'title': 'Show2', 'start_dt': start_dt, 'end_dt': end_dt, 'catchup_id': None,
    }
    window = _window(
        conn, snapshot, now_fn=FakeNow(now), catchup=catchup_dict,
        seek_steps=[-6000, 6000],
    )
    window.onInit()
    window.session.on_av_started()
    window.setFocusId(SEEK_ROW_ID)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_BIG_STEP_FORWARD))
    window.scheduler.advance(0.75)
    window.on_stopped()  # old stream's stop callback, arriving after abort()

    assert window.catchup is None
    assert window.getProperty('catchup') == '0'


def test_seek_in_catchup_range_is_native_even_with_zero_total_time(tmp_path):
    # Regression: the catch-up stream is a fixed range served over HTTP,
    # whose getTotalTime() is frequently 0 -- treating that as "no buffer"
    # forced a rebuild on every single FF/rewind press inside a catch-up
    # session ("fast-forward in a catch-up session completely broken").
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    now = datetime(2026, 1, 1, 12, 30)
    start_dt = datetime(2026, 1, 1, 12, 0)  # Show3 12:00-13:00, airing now
    end_dt = datetime(2026, 1, 1, 13, 0)
    catchup_dict = {
        'start': _epoch(start_dt), 'end': _epoch(end_dt), 'now': _epoch(now),
        'title': 'Show3', 'start_dt': start_dt, 'end_dt': end_dt, 'catchup_id': None,
    }
    window = _window(conn, snapshot, now_fn=FakeNow(now), catchup=catchup_dict)
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 0  # HTTP TS: getTotalTime() commonly 0
    window.player.time = 100
    window.setFocusId(SEEK_ROW_ID)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))
    window.scheduler.advance(0.75)

    assert window.player.seek_calls == [90]
    assert window.catchup is catchup_dict  # unchanged: native seek, no rebuild


def test_seek_leaving_catchup_programme_clamps_natively_without_rebuild(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    now = datetime(2026, 1, 1, 12, 30)
    start_dt = datetime(2026, 1, 1, 12, 0)  # Show3 12:00-13:00, airing now
    end_dt = datetime(2026, 1, 1, 13, 0)
    catchup_dict = {
        'start': _epoch(start_dt), 'end': _epoch(end_dt), 'now': _epoch(now),
        'title': 'Show3', 'start_dt': start_dt, 'end_dt': end_dt, 'catchup_id': None,
    }
    window = _window(conn, snapshot, now_fn=FakeNow(now), catchup=catchup_dict)
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 0
    window.player.time = 5  # near the very start of the buffered file
    window.setFocusId(SEEK_ROW_ID)
    plays_before = len(window.player.plays)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))  # -10s: before session_start
    window.scheduler.advance(0.75)

    # A Catch-up seek never rebuilds the URL (ffmpegdirect re-expands it
    # itself); it clamps natively at the programme start instead.
    assert window.player.seek_calls == [0]
    assert len(window.player.plays) == plays_before
    assert window.catchup is catchup_dict


def test_commit_seek_dropped_while_transition_pending(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 100
    window.player.time = 50
    window.setFocusId(SEEK_ROW_ID)
    window._pending_transition = lambda: None

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))
    window.scheduler.advance(0.75)

    assert window.player.seek_calls == []
    assert window.getProperty('seek_step') == ''


def test_commit_seek_dropped_when_not_playing(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 100
    window.player.time = 50
    window.setFocusId(SEEK_ROW_ID)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))
    window.setProperty('state', 'connecting')  # e.g. a Drop mid-debounce
    window.scheduler.advance(0.75)

    assert window.player.seek_calls == []
    assert window.getProperty('seek_step') == ''


def test_pause_toggles_player_and_property(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 100
    window.player.time = 50

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_PAUSE))

    assert window.getProperty('paused') == '1'
    assert window.player.pause_calls == 1
    assert window.getProperty('bar_visible') == '1'


def test_ok_with_button_row_focus_does_not_open_dialog_or_double_toggle(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)

    class _Dialog(object):
        @classmethod
        def open(cls, **kwargs):
            raise AssertionError('dialog should not open with button-row focus')

    window = _window(conn, snapshot, dialog_cls=_Dialog)
    window.onInit()
    window.session.on_av_started()
    window.setFocusId(BTN_PLAYPAUSE_ID)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_SELECT_ITEM))
    window.onClick(BTN_PLAYPAUSE_ID)

    assert window.getProperty('paused') == '1'
    assert window.player.pause_calls == 1


def test_ok_with_seek_row_focus_toggles_pause_once(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)

    class _Dialog(object):
        @classmethod
        def open(cls, **kwargs):
            raise AssertionError('dialog should not open with seek-row focus')

    window = _window(conn, snapshot, dialog_cls=_Dialog)
    window.onInit()
    window.session.on_av_started()
    window.setFocusId(SEEK_ROW_ID)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_SELECT_ITEM))
    window.onClick(SEEK_ROW_ID)

    assert window.getProperty('paused') == '1'
    assert window.player.pause_calls == 1


def test_ok_with_programme_row_focus_opens_dialog(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    now = datetime(2026, 1, 1, 12, 30)  # Show3 airing now

    class _Dialog(object):
        opened_with = None
        result = None

        @classmethod
        def open(cls, **kwargs):
            cls.opened_with = kwargs
            return cls()

    window = _window(conn, snapshot, now_fn=FakeNow(now), dialog_cls=_Dialog)
    window.onInit()
    window.session.on_av_started()
    window.setFocusId(PROGRAMME_ROW_ID)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_SELECT_ITEM))

    assert _Dialog.opened_with is not None
    assert _Dialog.opened_with['title'] == 'Show3'


def test_resume_within_buffer_is_native_toggle(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    now = FakeNow(datetime(2026, 1, 1, 12, 30))
    window = _window(conn, snapshot, now_fn=now)
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 100
    window.player.time = 50
    plays_before = len(window.player.plays)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_PAUSE))
    now.value = now.value + timedelta(seconds=5)
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_PLAYER_PLAYPAUSE))

    assert window.getProperty('paused') == '0'
    assert window.player.pause_calls == 2
    assert window.catchup is None
    assert len(window.player.plays) == plays_before


def test_catchup_session_pause_resume_is_always_native_toggle(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    now = datetime(2026, 1, 1, 12, 30)
    start_dt = datetime(2026, 1, 1, 11, 0)
    end_dt = datetime(2026, 1, 1, 12, 0)
    catchup_dict = {
        'start': _epoch(start_dt), 'end': _epoch(end_dt), 'now': _epoch(now),
        'title': 'Show2', 'start_dt': start_dt, 'end_dt': end_dt, 'catchup_id': None,
    }
    window = _window(conn, snapshot, now_fn=FakeNow(now), catchup=catchup_dict)
    window.onInit()
    window.session.on_av_started()
    plays_before = len(window.player.plays)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_PAUSE))
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_PLAYER_PLAYPAUSE))

    assert window.getProperty('paused') == '0'
    assert window.player.pause_calls == 2
    assert len(window.player.plays) == plays_before


def test_back_to_live_button_click_zaps_live(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    now = datetime(2026, 1, 1, 12, 30)
    start_dt = datetime(2026, 1, 1, 11, 0)
    end_dt = datetime(2026, 1, 1, 12, 0)
    catchup_dict = {
        'start': _epoch(start_dt), 'end': _epoch(end_dt), 'now': _epoch(now),
        'title': 'Show2', 'start_dt': start_dt, 'end_dt': end_dt, 'catchup_id': None,
    }
    window = _window(conn, snapshot, now_fn=FakeNow(now), catchup=catchup_dict)
    window.onInit()
    window.session.on_av_started()

    window.onClick(BTN_LIVE_ID)
    window.on_stopped()  # old stream's stop callback, arriving after abort()

    assert window.catchup is None
    assert window.getProperty('catchup') == '0'


def test_behind_live_property_for_catchup_session(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    now = datetime(2026, 1, 1, 12, 30)
    start_dt = datetime(2026, 1, 1, 11, 0)
    end_dt = datetime(2026, 1, 1, 12, 0)
    catchup_dict = {
        'start': _epoch(start_dt), 'end': _epoch(end_dt), 'now': _epoch(now),
        'title': 'Show2', 'start_dt': start_dt, 'end_dt': end_dt, 'catchup_id': None,
    }
    window = _window(conn, snapshot, now_fn=FakeNow(now), catchup=catchup_dict)
    window.onInit()
    window.session.on_av_started()

    # Catch-up is always "behind live": the Back to live button (715) stays
    # reachable (bare behind_live=1), but the red LIVE pill and the blue
    # "-MM:SS" behind pill are both gated on !catchup in the skin, so only
    # the CATCH-UP pill (catchup=1) should be showing, never those two.
    assert window.getProperty('behind_live') == '1'
    assert window.getProperty('catchup') == '1'
    assert window.getProperty('behind_text') == ''


def test_behind_live_property_when_live_but_behind_buffer(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 100
    window.player.time = 40

    window._update_behind_live()

    assert window.getProperty('behind_live') == '1'
    assert window.getProperty('behind_text') == '-01:00'


def test_behind_live_property_zero_when_at_live_edge(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 100
    window.player.time = 100

    window._update_behind_live()

    assert window.getProperty('behind_live') == '0'
    assert window.getProperty('behind_text') == ''


def test_behind_live_property_zero_within_ffmpegdirect_demux_latency(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 62
    window.player.time = 60

    window._update_behind_live()

    assert window.getProperty('behind_live') == '0'
    assert window.getProperty('behind_text') == ''


def test_pause_action_skips_extra_toggle_when_kodi_already_paused(tmp_path):
    # Real Kodi 21: ACTION_PAUSE/PLAYPAUSE reach our onAction *and* are then
    # handled by CApplication::OnAction, which pauses the player itself
    # before our callback runs. Our own player.pause() must not also fire,
    # or the two toggles cancel out and playback never actually pauses.
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    xbmc.set_condition('Player.Paused', True)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_PAUSE))

    assert window.getProperty('paused') == '1'
    assert window.player.pause_calls == 0


def test_resume_action_skips_extra_toggle_when_kodi_already_resumed(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    now = FakeNow(datetime(2026, 1, 1, 12, 30))
    window = _window(conn, snapshot, now_fn=now)
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 0
    xbmc.set_condition('Player.Paused', True)
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_PAUSE))
    assert window.player.pause_calls == 0
    plays_before = len(window.player.plays)

    xbmc.set_condition('Player.Paused', False)
    now.value = now.value + timedelta(seconds=5)
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_PLAYER_PLAYPAUSE))

    assert window.getProperty('paused') == '0'
    assert window.player.pause_calls == 0
    assert len(window.player.plays) == plays_before


def test_click_playpause_still_toggles_player(tmp_path):
    # onClick has no app-level action involved, so player.pause() must
    # still fire on every click regardless of the (default-false) condition.
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()

    window.onClick(BTN_PLAYPAUSE_ID)

    assert window.getProperty('paused') == '1'
    assert window.player.pause_calls == 1


def test_pause_on_live_session_pauses_natively_even_when_player_cannot_pause(tmp_path):
    # inputstream.ffmpegdirect in timeshift mode reports Player.CanPause as
    # false even though pausing works fine -- it must not gate pausing.
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    xbmc.set_condition('Player.CanPause', False)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_PAUSE))

    assert window.getProperty('paused') == '1'
    assert window.getProperty('state') == 'playing'
    assert window.player.pause_calls == 1


def test_behind_text_grows_on_tick_while_paused_as_buffer_advances(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 60
    window.player.time = 0

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_PAUSE))
    window._tick()
    assert window.getProperty('behind_text') == '-01:00'

    window.player.total_time = 90
    window._tick()
    assert window.getProperty('behind_text') == '-01:30'


def test_resume_on_live_session_pauses_player_again_without_new_session(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    plays_before = len(window.player.plays)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_PAUSE))
    xbmc.set_condition('Player.Paused', True)
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_PLAYER_PLAYPAUSE))

    assert window.getProperty('paused') == '0'
    assert window.player.pause_calls == 2
    assert len(window.player.plays) == plays_before


def test_live_button_click_seeks_to_buffer_end_and_clears_paused(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 60
    window.player.time = 30
    plays_before = len(window.player.plays)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_PAUSE))
    window.onClick(BTN_LIVE_ID)

    assert window.player.seek_calls == [60]
    assert window.getProperty('paused') == '0'
    assert window.getProperty('behind_live') == '0'
    assert len(window.player.plays) == plays_before


def test_start_over_airing_programme_duration_is_full_programme(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    now = datetime(2026, 1, 1, 12, 30)
    start_dt = datetime(2026, 1, 1, 12, 0)
    end_dt = datetime(2026, 1, 1, 13, 0)  # Show3 12:00-13:00, still airing
    catchup_dict = {
        'start': _epoch(start_dt), 'end': _epoch(end_dt), 'now': _epoch(now),
        'title': 'Show3', 'start_dt': start_dt, 'end_dt': end_dt, 'catchup_id': None,
    }
    window = _window(conn, snapshot, now_fn=FakeNow(now), catchup=catchup_dict)
    window.onInit()
    window.session.on_av_started()

    assert window._catchup_duration_seconds() == _epoch(end_dt) - _epoch(start_dt)


def test_programme_live_true_for_start_over_while_programme_still_airing(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    now = datetime(2026, 1, 1, 12, 30)  # Show3 12:00-13:00 airing
    start_dt = datetime(2026, 1, 1, 12, 0)
    end_dt = datetime(2026, 1, 1, 13, 0)
    catchup_dict = {
        'start': _epoch(start_dt), 'end': _epoch(end_dt), 'now': _epoch(now),
        'title': 'Show3', 'start_dt': start_dt, 'end_dt': end_dt, 'catchup_id': None,
    }
    window = _window(conn, snapshot, now_fn=FakeNow(now), catchup=catchup_dict)
    window.onInit()
    window.session.on_av_started()

    assert window.getProperty('programme_live') == '1'


def test_programme_live_false_for_genuine_catchup_replay(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    now = datetime(2026, 1, 1, 12, 30)
    start_dt = datetime(2026, 1, 1, 11, 0)
    end_dt = datetime(2026, 1, 1, 12, 0)
    catchup_dict = {
        'start': _epoch(start_dt), 'end': _epoch(end_dt), 'now': _epoch(now),
        'title': 'Show2', 'start_dt': start_dt, 'end_dt': end_dt, 'catchup_id': None,
    }
    window = _window(conn, snapshot, now_fn=FakeNow(now), catchup=catchup_dict)
    window.onInit()
    window.session.on_av_started()

    assert window.getProperty('programme_live') == '0'


def test_programme_live_flips_to_false_once_programme_ends(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    now = FakeNow(datetime(2026, 1, 1, 12, 30))  # Show3 12:00-13:00 airing
    start_dt = datetime(2026, 1, 1, 12, 0)
    end_dt = datetime(2026, 1, 1, 13, 0)
    catchup_dict = {
        'start': _epoch(start_dt), 'end': _epoch(end_dt), 'now': _epoch(now.value),
        'title': 'Show3', 'start_dt': start_dt, 'end_dt': end_dt, 'catchup_id': None,
    }
    window = _window(conn, snapshot, now_fn=now, catchup=catchup_dict)
    window.onInit()
    window.session.on_av_started()
    assert window.getProperty('programme_live') == '1'

    now.value = now.value + timedelta(hours=1)
    window._tick()

    assert window.getProperty('programme_live') == '0'


def test_button_row_left_right_moves_focus(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    snapshot['catchup_days'] = 3
    snapshot['catchup_mode'] = 'shift'
    window = _window(conn, snapshot)
    window.onInit()
    window.setFocusId(BTN_PLAYPAUSE_ID)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))
    assert window.getFocusId() == BTN_REWIND_ID

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))
    assert window.getFocusId() == BTN_FASTFORWARD_ID


def test_button_row_left_right_skips_hidden_back_to_live_button(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    snapshot['catchup_days'] = 3
    snapshot['catchup_mode'] = 'shift'
    window = _window(conn, snapshot)
    window.onInit()
    assert window.getProperty('behind_live') == '0'
    window.setFocusId(BTN_FASTFORWARD_ID)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))

    assert window.getFocusId() == BTN_FASTFORWARD_ID


def test_button_row_left_right_reaches_back_to_live_button_when_behind(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.setProperty('behind_live', '1')
    window.setFocusId(BTN_FASTFORWARD_ID)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_RIGHT))

    assert window.getFocusId() == BTN_LIVE_ID


def test_button_row_up_moves_focus_to_seek_row(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.setFocusId(BTN_PLAYPAUSE_ID)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_UP))

    assert window.getFocusId() == SEEK_ROW_ID


def test_button_row_down_opens_list(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.setFocusId(BTN_PLAYPAUSE_ID)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_DOWN))

    assert window.getProperty('list_visible') == '1'


def test_remote_action_with_bar_hidden_only_shows_bar(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window._hide_bar()
    assert window.getProperty('bar_visible') == '0'

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))

    assert window.getProperty('bar_visible') == '1'
    assert window.getProperty('seek_step') == ''
    assert window.player.seek_calls == []


def test_pause_action_works_regardless_of_bar_visibility(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window._hide_bar()

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_PAUSE))

    assert window.getProperty('paused') == '1'


def test_rewind_forward_remote_actions_seek(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    snapshot['catchup_days'] = 3
    snapshot['catchup_mode'] = 'shift'
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 100
    window.player.time = 50

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_PLAYER_REWIND))
    assert window.getProperty('seek_step') == '-10s'
    window.scheduler.advance(0.75)
    assert window.player.seek_calls == [40]

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_PLAYER_FORWARD))
    window.scheduler.advance(0.75)
    assert window.player.seek_calls == [40, 50]


# -- issue #77: external stop / another add-on's playback end the session; close and
# re-init never leave a session or transition running ---------------------

def _zap_pending(conn):
    provider_id, snapshot = _setup_channel(conn, channel_key='a', name='Alpha')
    _channel(conn, provider_id, 'b', name='Bravo', position=1)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window._zap(provider_id, 'b')  # outgoing session aborted, awaiting its stop callback
    assert window._pending_transition is not None
    return window


def test_external_stop_shows_stopped_and_makes_no_reconnect_attempts(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window.clock.advance(10)
    plays_before = len(window.player.plays)

    window.on_external_stop('stop')
    for _ in range(6):
        window.clock.advance(10)
        window.scheduler.advance(10)

    assert window.getProperty('state') == 'stopped'
    assert window.getProperty('status_text') == ''
    assert window.getProperty('list_visible') == '0'
    assert len(window.player.plays) == plays_before


def test_ok_after_an_external_stop_starts_a_fresh_session(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window.on_external_stop('stop')
    plays_before = len(window.player.plays)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_SELECT_ITEM))

    assert len(window.player.plays) == plays_before + 1
    assert window.getProperty('state') == 'connecting'


def test_stop_classed_external_while_a_transition_awaits_our_own_stop_runs_the_transition(tmp_path):
    # The outgoing session was already stopped by Kodimate, so any stop now
    # is the answer to that stop, whatever the player made of it.
    conn = _conn(tmp_path)
    window = _zap_pending(conn)
    plays_before = len(window.player.plays)

    window.on_external_stop('stop')

    assert len(window.player.plays) == plays_before + 1
    assert window.getProperty('channel_name') == 'Bravo'
    assert window.session.state == 'connecting'


def test_other_addon_playback_cancels_a_pending_transition(tmp_path):
    conn = _conn(tmp_path)
    window = _zap_pending(conn)
    plays_before = len(window.player.plays)

    window.on_external_stop('other_addon')
    window.on_stopped()
    window.scheduler.advance(3)  # the transition's fallback timer

    assert len(window.player.plays) == plays_before
    assert window.getProperty('state') == 'stopped'


def test_close_aborts_an_alive_session_so_no_reconnects_run_after_it(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    session = window.session
    session.on_av_started()
    window.clock.advance(10)

    window.close()
    session.on_ended()  # a Drop arriving after the window closed
    window.scheduler.advance(0)
    window.scheduler.advance(30)

    assert window.player.stop_calls == 1
    assert len(window.player.plays) == 1
    assert session.state != 'reconnecting'


def test_close_detaches_the_window_from_the_player(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()

    window.close()

    assert window.player.detached is window


def test_close_ends_the_players_wait_for_kodis_failure_dialog(tmp_path, monkeypatch):
    # ADR 0007: the #82 wait after a stop while opening runs on timers that
    # call into Kodi; it must not outlive the window.
    from kodimate import player as player_module
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    scheduler = FakeScheduler()
    real = player_module.KodimatePlayer()
    real.clock = lambda: scheduler._now
    real.scheduler = scheduler
    real.isPlaying = lambda: False
    window = _window(conn, snapshot, player=real)
    real.attach(window)
    real.play('http://cdn.example/a.ts')
    real.onPlayBackStopped()  # stop while opening: wait for the dialog
    checks = []
    monkeypatch.setattr(xbmc, 'getCondVisibility', lambda c: checks.append(c) or False)

    window.close()
    for _ in range(20):
        scheduler.advance(0.1)

    assert checks == []
    assert scheduler.pending_count() == 0


def test_close_drops_a_pending_transition(tmp_path):
    conn = _conn(tmp_path)
    window = _zap_pending(conn)
    plays_before = len(window.player.plays)

    window.close()
    window.on_stopped()  # the outgoing session's stop callback, after close
    window.scheduler.advance(3)

    assert len(window.player.plays) == plays_before


def test_reinit_does_not_start_a_second_session_or_thread(tmp_path):
    # Kodi re-runs onInit whenever the window is activated again (e.g.
    # brought back to the front by a second launch).
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    session = window.session
    thread = window._thread
    session.on_av_started()

    window.onInit()

    assert window.session is session
    assert window._thread is thread
    assert len(window.player.plays) == 1
    assert session.state == 'playing'
    window.close()


def test_oninit_registers_the_window_over_the_guide(tmp_path, monkeypatch):
    from kodimate import ipc
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    ipc.register_window(13003)
    window = _window(conn, snapshot)
    monkeypatch.setattr(xbmcgui, '_current_window_id', 13004)

    window.onInit()

    assert ipc.open_window_ids() == [13003, 13004]
    assert xbmcgui.Window(10000).getProperty('script.kodimate.front_window') == '13004'
    window.close()


def test_reinit_does_not_register_another_active_window(tmp_path, monkeypatch):
    from kodimate import ipc
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    ipc.register_window(13003)
    window = _window(conn, snapshot)
    monkeypatch.setattr(xbmcgui, '_current_window_id', 13004)
    window.onInit()
    monkeypatch.setattr(xbmcgui, '_current_window_id', 13003)

    window.onInit()

    assert ipc.open_window_ids() == [13003, 13004]
    window.close()


def test_closing_playback_hands_the_front_back_to_the_guide(tmp_path, monkeypatch):
    # issue #83: front_window stayed on the closed Playback window, and
    # every later launch re-activated it.
    from kodimate import ipc
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    ipc.register_window(13003)
    window = _window(conn, snapshot)
    monkeypatch.setattr(xbmcgui, '_current_window_id', 13004)
    window.onInit()
    window.session.on_av_started()

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))  # hides the bar
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))  # leaves

    assert ipc.open_window_ids() == [13003]
    assert xbmcgui.Window(10000).getProperty('script.kodimate.front_window') == '13003'
    calls = []
    assert ipc.bring_to_front(execute=calls.append) is True
    assert calls == ['ActivateWindow(13003)']


def test_the_modal_loop_ending_unregisters_playback(tmp_path, monkeypatch):
    from kodimate import ipc
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    ipc.register_window(13003)
    window = _window(conn, snapshot)
    monkeypatch.setattr(xbmcgui, '_current_window_id', 13004)
    window.onInit()

    window._after_modal()

    assert ipc.open_window_ids() == [13003]


def test_a_closed_window_activated_again_starts_nothing_and_restores_kodimate(
        tmp_path, monkeypatch):
    # issue #83: Kodi can still show a closed Playback window (its Python
    # object lives on); OK there started a session nothing drove.
    from kodimate import ipc
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    ipc.register_window(13003)
    window = _window(conn, snapshot)
    monkeypatch.setattr(xbmcgui, '_current_window_id', 13004)
    window.onInit()
    window.session.on_av_started()
    window._abort_and_close()
    plays = len(window.player.plays)
    xbmc.executebuiltin_calls[:] = []

    window.onInit()
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_SELECT_ITEM))

    assert len(window.player.plays) == plays
    assert ipc.open_window_ids() == [13003]
    assert xbmc.executebuiltin_calls == ['ActivateWindow(13003)']


def test_back_in_a_closed_window_restores_kodimate(tmp_path, monkeypatch):
    from kodimate import ipc
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    ipc.register_window(13003)
    window = _window(conn, snapshot)
    monkeypatch.setattr(xbmcgui, '_current_window_id', 13004)
    window.onInit()
    window._abort_and_close()
    xbmc.executebuiltin_calls[:] = []

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))

    assert xbmc.executebuiltin_calls == ['ActivateWindow(13003)']


def test_start_new_session_never_runs_in_a_closed_window(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window._abort_and_close()
    plays = len(window.player.plays)

    window._start_new_session()

    assert len(window.player.plays) == plays


def test_a_click_in_a_closed_window_starts_nothing(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window._open_list()
    window._abort_and_close()
    plays = len(window.player.plays)

    window.onClick(CHANNELS_LIST_ID)

    assert len(window.player.plays) == plays


# -- empty strings (Kodi has not loaded strings.po, issue #78) --------------

def test_connection_limit_status_with_empty_strings_does_not_raise(tmp_path, strings_missing):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    snapshot['max_connections'] = 2
    window = _window(conn, snapshot)
    window.onInit()

    window._on_state('failed', 'connection_limit')

    assert window.getProperty('status_text') == '2'


def test_catchup_unavailable_toast_with_empty_strings_does_not_raise(tmp_path, strings_missing):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn)
    conn.execute("UPDATE provider SET name = 'Acme' WHERE id = ?", (provider_id,))
    snapshot = playback.load_snapshot(conn, provider_id, snapshot['channel_key'])
    catchup = {'start': 0, 'end': 3600, 'now': 3600, 'title': 'Old Show',
               'start_dt': datetime(2026, 1, 1, 10, 0), 'end_dt': datetime(2026, 1, 1, 11, 0),
               'catchup_id': None}
    calls = []
    window = _window(conn, snapshot, catchup=catchup, probe_results=[401],
                     notify=lambda heading, message: calls.append((heading, message)))
    window.onInit()

    window.session.on_error()

    assert calls == [('Kodimate', 'Acme')]


# -- stall detection (issue #79) ----------------------------------------------

def _run_frozen(window, seconds):
    for _ in range(seconds):
        window.clock.advance(1)
        window.scheduler.advance(1)


def _stall_seconds():
    return playback.STALL_TIMEOUT_SECONDS + 2 * playback.STALL_POLL_SECONDS


def test_stalled_live_session_shows_reconnecting(tmp_path):
    import xbmcaddon
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window.player.time = 15  # Player.Time frozen

    _run_frozen(window, _stall_seconds())

    assert window.getProperty('state') == 'reconnecting'
    assert window.getProperty('status_text') == xbmcaddon.Addon().getLocalizedString(32085)
    assert window.player.stop_calls == 1


def test_user_pause_in_the_window_is_not_a_stall(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window.player.time = 15

    window._toggle_pause()
    _run_frozen(window, 3 * _stall_seconds())

    assert window.getProperty('paused') == '1'
    assert window.session.state == 'playing'
    assert window.player.stop_calls == 0


def test_kodi_caching_without_a_pause_is_a_stall(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window.player.time = 15
    xbmc.set_condition('Player.Paused', False)
    xbmc.set_condition('Player.Caching', True)

    _run_frozen(window, _stall_seconds())

    assert window.session.state == 'reconnecting'


def test_a_pause_kodi_reports_wins_over_caching(tmp_path):
    # Paused by the user (e.g. Kodi's own pause key or JSON-RPC) while Kodi
    # also reports Caching: a pause is never a stall.
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window.player.time = 15
    xbmc.set_condition('Player.Paused', True)
    xbmc.set_condition('Player.Caching', True)

    _run_frozen(window, 3 * _stall_seconds())

    assert window.session.state == 'playing'
    assert window.player.stop_calls == 0


def test_kodimates_own_pause_wins_over_caching(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window.player.time = 15
    window._toggle_pause()
    xbmc.set_condition('Player.Paused', False)  # Kodi has not caught up yet
    xbmc.set_condition('Player.Caching', True)

    _run_frozen(window, 3 * _stall_seconds())

    assert window.session.state == 'playing'


def test_stall_reading_never_asks_kodi_for_the_time_when_nothing_plays(tmp_path):
    # Kodi logs "EXCEPTION: Kodi is not playing any media file" for every
    # getTime() made while idle (e.g. on an external stop), even a caught one.
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.player.is_playing = False

    assert window._stall_position() is None
    assert window.player.get_time_calls == 0

    window.player.is_playing = True
    window.player.time = 42
    assert window._stall_position() == 42


# -- replacing an ffmpegdirect stream waits for a full stop (ADR 0007) ---------

def _ffmpegdirect(monkeypatch, timeshift):
    import xbmcaddon
    monkeypatch.setitem(xbmc._conditions, _FFMPEGDIRECT_ENABLED, True)
    monkeypatch.setitem(xbmcaddon._settings, 'live_timeshift', timeshift)


def _busy_player(window, busy):
    """isPlaying() for the window's fake player: busy[0]."""
    window.player.isPlaying = lambda: busy[0]


def _timeshift_zap_pending(tmp_path, monkeypatch):
    _ffmpegdirect(monkeypatch, timeshift=True)
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn, channel_key='a', name='Alpha')
    _channel(conn, provider_id, 'b', name='Bravo', position=1)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    busy = [True]
    _busy_player(window, busy)
    plays_before = len(window.player.plays)
    window._zap(provider_id, 'b')
    return window, busy, plays_before


def test_zap_off_a_timeshift_stream_waits_for_full_stop_and_settle(tmp_path, monkeypatch):
    window, busy, plays_before = _timeshift_zap_pending(tmp_path, monkeypatch)

    busy[0] = False
    window.on_stopped()  # outgoing stream's stop callback
    assert len(window.player.plays) == plays_before  # callback alone does not open
    _run_frozen(window, playback.STOP_POLL_SECONDS)
    assert len(window.player.plays) == plays_before  # settling
    _run_frozen(window, playback.STOP_SETTLE_SECONDS)

    assert len(window.player.plays) == plays_before + 1
    assert window.snapshot['channel_key'] == 'b'


def test_zap_off_a_timeshift_stream_does_not_open_while_player_is_busy(tmp_path, monkeypatch):
    window, busy, plays_before = _timeshift_zap_pending(tmp_path, monkeypatch)
    window.on_stopped()

    _run_frozen(window, 10)  # well past the native path's 3 s fallback
    assert len(window.player.plays) == plays_before

    busy[0] = False
    _run_frozen(window, playback.STOP_POLL_SECONDS + playback.STOP_SETTLE_SECONDS)
    assert len(window.player.plays) == plays_before + 1


def test_zap_off_a_timeshift_stream_that_never_stops_fails_unavailable(tmp_path, monkeypatch):
    window, busy, plays_before = _timeshift_zap_pending(tmp_path, monkeypatch)

    _run_frozen(window, playback.STOP_WAIT_LIMIT_SECONDS + playback.STOP_POLL_SECONDS)

    # ADR 0007: a stream still busy after the limit fails the session as
    # Unavailable; Stopped is only for external stops (CONTEXT.md).
    import xbmcaddon
    assert len(window.player.plays) == plays_before
    assert window.getProperty('state') == 'failed'
    assert window.getProperty('reason') == 'unavailable'
    assert window.getProperty('status_text') == xbmcaddon.Addon().getLocalizedString(32086)
    assert window.getProperty('list_visible') == '1'
    assert window._pending_transition is None


def test_other_addon_playback_during_the_full_stop_wait_cancels_the_zap(tmp_path, monkeypatch):
    window, busy, plays_before = _timeshift_zap_pending(tmp_path, monkeypatch)

    window.on_external_stop('other_addon')
    busy[0] = False
    _run_frozen(window, 3 * (playback.STOP_POLL_SECONDS + playback.STOP_SETTLE_SECONDS))

    assert len(window.player.plays) == plays_before
    assert window.getProperty('state') == 'stopped'


def test_catchup_rebuild_through_ffmpegdirect_waits_for_full_stop(tmp_path, monkeypatch):
    _ffmpegdirect(monkeypatch, timeshift=False)  # outgoing live stream is native
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    now = datetime(2026, 1, 1, 12, 30)  # Show3 12:00-13:00 airing
    window = _window(conn, snapshot, now_fn=FakeNow(now))
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 0
    window.player.time = 0
    busy = [False]
    _busy_player(window, busy)
    window.setFocusId(SEEK_ROW_ID)
    plays_before = len(window.player.plays)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_LEFT))
    window.scheduler.advance(0.75)
    window.on_stopped()
    assert len(window.player.plays) == plays_before

    _run_frozen(window, playback.STOP_POLL_SECONDS + playback.STOP_SETTLE_SECONDS)

    assert window.catchup is not None
    assert window.catchup['title'] == 'Show3'
    assert len(window.player.plays) == plays_before + 1


def test_zap_off_a_native_stream_still_opens_on_the_stop_callback(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn, channel_key='a', name='Alpha')
    _channel(conn, provider_id, 'b', name='Bravo', position=1)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    plays_before = len(window.player.plays)

    window._zap(provider_id, 'b')
    window.on_stopped()

    assert len(window.player.plays) == plays_before + 1


def test_an_end_while_another_addons_item_has_the_player_shows_stopped_not_reconnecting(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window.clock.advance(10)
    window.player.other_playing = True
    stops_before = window.player.stop_calls

    window.on_ended()
    window.scheduler.advance(0)
    window.scheduler.advance(30)

    assert window.getProperty('state') == 'stopped'
    assert window.player.stop_calls == stops_before
    assert len(window.player.plays) == 1


def test_reactivating_the_window_shows_the_osd_bar_again(tmp_path):
    # A second Kodimate launch brings the running window forward: the user
    # sees the bar for the playing Channel, which then hides as usual.
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window.scheduler.advance(window.osd_hide_seconds)
    assert window.getProperty('bar_visible') == '0'

    window.onInit()

    assert window.getProperty('bar_visible') == '1'
    window.scheduler.advance(window.osd_hide_seconds)
    assert window.getProperty('bar_visible') == '0'
    window.close()


# -- 10:46 crash (issue #80 investigation): a Kodimate timer thread called
# Control.setPosition after the window was gone, and Kodi segfaulted. No
# background thread may touch the window once it closed. ------------------------

def test_timers_already_running_when_the_window_closed_touch_nothing(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn, channel_key='a', name='Alpha')
    _channel(conn, provider_id, 'b', name='Bravo', position=1)
    _override_number(conn, provider_id, 'b', 7)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window._on_digit(7)  # a Number-entry commit is pending
    in_flight = [e['fn'] for e in window.scheduler._pending if not e['cancelled']]
    assert in_flight

    window.close()
    window.getControl(PROGRESS_FILL_ID).setWidth(123)
    window.setProperty('bar_visible', 'sentinel')
    for fn in in_flight:  # fired just before close() cancelled them
        fn()

    assert len(window.player.plays) == 1
    assert window.getControl(PROGRESS_FILL_ID).getWidth() == 123
    assert window.getProperty('bar_visible') == 'sentinel'


def test_no_timer_is_armed_and_no_state_shown_after_close(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.close()
    window.setProperty('state', 'sentinel')

    window._on_state('playing', None)  # a session callback racing the close
    window._show_bar(arm_hide=True)

    assert window.scheduler.pending_count() == 0
    assert window.getProperty('state') == 'sentinel'


def test_progress_tick_skips_rather_than_wait_for_a_busy_window(tmp_path):
    # close() holds the window lock while it joins the progress thread: a
    # tick must never block on that lock, and never draws without it.
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window.getControl(PROGRESS_FILL_ID).setWidth(123)
    held, release = threading.Event(), threading.Event()

    def holder():
        with window._lock:
            held.set()
            release.wait(5)
    thread = threading.Thread(target=holder)
    thread.start()
    held.wait(5)
    try:
        ticker = threading.Thread(target=window._tick)
        ticker.start()
        ticker.join(1)
        assert not ticker.is_alive()
        assert window.getControl(PROGRESS_FILL_ID).getWidth() == 123
    finally:
        release.set()
        thread.join(5)
    window.close()


def test_catchup_failure_closes_from_a_timer_not_from_the_session_thread(tmp_path):
    # The failure is reported under the session's lock; closing there would
    # take the window lock in the opposite order to the UI thread's abort.
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    catchup = {'start': 0, 'end': 3600, 'now': 3600, 'title': 'Old Show',
               'start_dt': datetime(2026, 1, 1, 10, 0), 'end_dt': datetime(2026, 1, 1, 11, 0),
               'catchup_id': None}
    window = _window(conn, snapshot, catchup=catchup,
                     notify=lambda heading, message: None)
    session_lock_held_at_close = []
    real_close = window.close

    def close():
        session_lock_held_at_close.append(window.session._lock.locked())
        real_close()
    window.close = close

    window.onInit()  # this M3U Channel has no Catch-up URL: Failed at once
    assert window.getProperty('reason') == 'catchup_unavailable'
    assert session_lock_held_at_close == []

    window.scheduler.advance(0)

    assert session_lock_held_at_close == [False]
    assert window._stop_event.is_set()


def test_a_modal_loop_that_ends_without_close_still_stops_all_background_work(tmp_path):
    # e.g. Kodi itself takes the window down: nothing may keep running and
    # touch it after the script ends.
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)

    class _Window(PlaybackWindow):
        def doModal(self):
            self.onInit()
            self.session.on_av_started()

    kwargs = dict(
        conn=conn, snapshot=snapshot, player=FakePlayer(), probe=lambda u, h: 200,
        scheduler=FakeScheduler(), clock=FakeClock(), persist_learned_form=lambda *a: None,
        osd_hide_seconds=3, number_commit_delay=1.5, seek_steps=[-10, 10], seek_delay_ms=750,
    )
    window = _Window.open(**kwargs)

    assert window._closed
    assert window._stop_event.is_set()
    assert window.scheduler.pending_count() == 0
    assert window.player.stop_calls == 1


# -- issue #82: a failed open is a failed Attempt; the OSD resets after a stop --

def test_open_failure_of_a_reconnect_attempt_makes_the_next_attempt(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window.clock.advance(60)
    window.on_ended()  # Drop
    window.scheduler.advance(0)  # Reconnect Attempt 1
    plays_before = len(window.player.plays)

    window.on_open_failed()
    window.scheduler.advance(playback.RECONNECT_DELAYS[1])

    assert window.getProperty('state') == 'reconnecting'
    assert len(window.player.plays) == plays_before + 1


def test_open_failure_while_a_transition_awaits_our_own_stop_runs_the_transition(tmp_path):
    conn = _conn(tmp_path)
    window = _zap_pending(conn)
    plays_before = len(window.player.plays)

    window.on_open_failed()

    assert len(window.player.plays) == plays_before + 1
    assert window.getProperty('channel_name') == 'Bravo'


def test_external_stop_clears_the_behind_live_badge_and_the_pause(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 100
    window.player.time = 57
    window._update_behind_live()
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_PAUSE))
    assert window.getProperty('behind_text') == '-00:43'
    assert window.getProperty('paused') == '1'

    window.on_external_stop('stop')

    assert window.getProperty('state') == 'stopped'
    assert window.getProperty('paused') == '0'
    assert window.getProperty('behind_live') == '0'
    assert window.getProperty('behind_text') == ''


def test_failed_session_clears_the_behind_live_badge(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 100
    window.player.time = 40
    window._update_behind_live()
    window.clock.advance(60)
    window.on_ended()  # Drop

    for delay in playback.RECONNECT_DELAYS:
        window.scheduler.advance(delay)
        window.on_open_failed()

    assert window.getProperty('state') == 'failed'
    assert window.getProperty('behind_text') == ''


# -- bug G: OK on bare video (bar hidden) only shows the bar -----------------

_CATCHUP = {'start': 0, 'end': 3600, 'now': 3600, 'title': 'Old Show',
            'start_dt': datetime(2026, 1, 1, 10, 0), 'end_dt': datetime(2026, 1, 1, 11, 0),
            'catchup_id': None}


def _playing_window_bar_hidden(tmp_path, catchup=None):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    if catchup is not None:
        snapshot['catchup_mode'] = 'shift'
        catchup = dict(catchup)
    window = _window(conn, snapshot, osd_hide_seconds=3, catchup=catchup)
    window.onInit()
    window.session.on_av_started()
    window.scheduler.advance(3)
    assert window.getProperty('bar_visible') == '0'
    return window


@pytest.mark.parametrize('catchup', [None, _CATCHUP])
def test_hiding_the_bar_moves_focus_to_the_idle_control(tmp_path, catchup):
    window = _playing_window_bar_hidden(tmp_path, catchup)

    assert window.getFocusId() == IDLE_FOCUS_ID


@pytest.mark.parametrize('catchup', [None, _CATCHUP])
@pytest.mark.parametrize('click_first', [True, False])
def test_ok_on_bare_video_only_shows_the_bar(tmp_path, catchup, click_first):
    """One OK reaches both onClick(focused control) and onAction(SELECT);
    Kodi queues the click first. Neither order may pause."""
    window = _playing_window_bar_hidden(tmp_path, catchup)
    focused = window.getFocusId()
    plays_before = len(window.player.plays)

    if click_first:
        window.onClick(focused)
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_SELECT_ITEM))
    if not click_first:
        window.onClick(focused)

    assert window.getProperty('bar_visible') == '1'
    assert window.getProperty('paused') == '0'
    assert window.player.pause_calls == 0
    assert window.player.seek_calls == []
    assert len(window.player.plays) == plays_before
    assert window.getFocusId() == SEEK_ROW_ID


@pytest.mark.parametrize('catchup', [None, _CATCHUP])
@pytest.mark.parametrize('control_id', [
    SEEK_ROW_ID, BTN_REWIND_ID, BTN_PLAYPAUSE_ID, BTN_FASTFORWARD_ID, BTN_LIVE_ID,
    PROGRAMME_ROW_ID,
])
def test_click_on_a_bar_control_is_ignored_while_the_bar_is_hidden(tmp_path, catchup, control_id):
    """Even if focus stayed on a (hidden) bar control, a click on it while
    the bar is hidden does nothing: the OK only shows the bar."""
    window = _playing_window_bar_hidden(tmp_path, catchup)
    window.player.total_time = 100
    window.player.time = 40
    window.setProperty('behind_live', '1')
    plays_before = len(window.player.plays)

    window.onClick(control_id)
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_SELECT_ITEM))

    assert window.getProperty('bar_visible') == '1'
    assert window.getProperty('paused') == '0'
    assert window.getProperty('seek_step') == ''
    assert window.player.pause_calls == 0
    assert window.player.seek_calls == []
    assert len(window.player.plays) == plays_before


def test_second_ok_with_bar_visible_on_seek_row_pauses(tmp_path):
    window = _playing_window_bar_hidden(tmp_path)
    window.onClick(window.getFocusId())
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_SELECT_ITEM))

    window.onClick(SEEK_ROW_ID)
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_SELECT_ITEM))

    assert window.getProperty('paused') == '1'
    assert window.player.pause_calls == 1


def test_pause_action_with_bar_hidden_still_pauses(tmp_path):
    window = _playing_window_bar_hidden(tmp_path)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_PLAYER_PLAYPAUSE))

    assert window.getProperty('paused') == '1'
    assert window.player.pause_calls == 1


def test_bar_hiding_while_the_list_is_open_keeps_list_focus(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot, osd_hide_seconds=3)
    window.onInit()
    window.session.on_av_started()
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_DOWN))  # seek row -> buttons
    window.onAction(xbmcgui.Action(xbmcgui.ACTION_MOVE_DOWN))  # buttons -> list
    assert window.getFocusId() == CHANNELS_LIST_ID

    window._hide_bar()

    assert window.getFocusId() == CHANNELS_LIST_ID


@pytest.mark.parametrize('bar_visible, expected_focus', [
    ('1', SEEK_ROW_ID), ('0', IDLE_FOCUS_ID),
])
def test_closing_the_list_moves_focus_off_it(tmp_path, bar_visible, expected_focus):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window._open_list()
    window.setProperty('bar_visible', bar_visible)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_NAV_BACK))

    assert window.getProperty('list_visible') == '0'
    assert window.getFocusId() == expected_focus


# -- bug F2: no Kodi player getter while Kodi plays nothing ------------------

def test_tick_after_kodi_stopped_asks_no_player_time(tmp_path):
    """Kodi has stopped (external stop) but its onPlayBackStopped callback
    has not arrived yet: Kodimate's _playing is still True. The 1 Hz tick
    must not call getTime/getTotalTime, which make Kodi log
    "EXCEPTION: Kodi is not playing any media file"."""
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window.player.total_time = 100
    window.player.time = 40
    window.player.is_playing = False
    window.player.get_time_calls = 0
    window.player.get_total_time_calls = 0

    window._tick()
    window._update_behind_live()

    assert window.player.get_time_calls == 0
    assert window.player.get_total_time_calls == 0
    assert window.getProperty('behind_live') == '0'


def test_seek_and_go_live_after_kodi_stopped_ask_no_player_time(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    window.player.is_playing = False
    window.player.get_time_calls = 0
    window.player.get_total_time_calls = 0

    window._seek_press(-1)
    window.scheduler.advance(1)
    window._go_live()
    window._stall_position()

    assert window.player.get_time_calls == 0
    assert window.player.get_total_time_calls == 0


# -- issue #91: a Widget's Play request to the running Kodimate ---------------

def _post_play_request(channel_id):
    """What the plugin does when Kodimate is running, then the running
    script hearing the NotifyAll."""
    ipc.post_request('play', channel_id, execute=lambda cmd: None)
    ipc.request_router.watcher.onNotification('script.kodimate', 'Other.play_request', '{}')


def _activations():
    return [cmd for cmd in xbmc.executebuiltin_calls if cmd.startswith('ActivateWindow(')]


def test_play_request_zaps_the_running_session_and_brings_kodimate_forward(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn, channel_key='a', name='Alpha')
    bravo = _channel(conn, provider_id, 'b', name='Bravo', position=1)
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    old_session = window.session
    del xbmc.executebuiltin_calls[:]

    _post_play_request(bravo)
    window.on_stopped()  # the old stream's stop callback, after the zap's abort

    # Zapped like OK on the channel list: the old session ended first, one
    # new session for Bravo, never two alive at once.
    assert window.player.detached is old_session
    assert window.session is not old_session
    assert window.snapshot['channel_key'] == 'b'
    assert window.getProperty('channel_name') == 'Bravo'
    assert len(window.player.plays) == 2
    assert _activations() != []
    assert xbmcgui.Window(10000).getProperty('script.kodimate.play_request') == ''


def test_play_request_from_catchup_starts_a_live_session(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn, channel_key='a', name='Alpha')
    alpha = conn.execute("SELECT id FROM channel WHERE channel_key = 'a'").fetchone()[0]
    start_dt, end_dt = datetime(2026, 1, 1, 11, 0), datetime(2026, 1, 1, 12, 0)
    catchup_dict = {
        'start': _epoch(start_dt), 'end': _epoch(end_dt), 'now': _epoch(end_dt),
        'title': 'Show2', 'start_dt': start_dt, 'end_dt': end_dt, 'catchup_id': None,
    }
    window = _window(conn, snapshot, catchup=catchup_dict)
    window.onInit()
    window.session.on_av_started()

    _post_play_request(alpha)
    window.on_stopped()

    assert window.catchup is None
    assert window.getProperty('catchup') == '0'
    assert window.snapshot['channel_key'] == 'a'


def test_play_request_for_the_channel_already_playing_keeps_its_session(tmp_path):
    conn = _conn(tmp_path)
    _, snapshot = _setup_channel(conn, channel_key='a', name='Alpha')
    alpha = conn.execute("SELECT id FROM channel WHERE channel_key = 'a'").fetchone()[0]
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    session = window.session

    _post_play_request(alpha)

    assert window.session is session and session.state == 'playing'
    assert len(window.player.plays) == 1
    assert window.getProperty('bar_visible') == '1'


def test_play_request_for_a_gone_channel_leaves_playback_alone(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn, channel_key='a', name='Alpha')
    bravo = _channel(conn, provider_id, 'b', name='Bravo', position=1)
    conn.execute("UPDATE channel SET stale_since = '2026-01-01T00:00:00Z' WHERE id = ?", (bravo,))
    window = _window(conn, snapshot)
    window.onInit()
    window.session.on_av_started()
    session = window.session

    _post_play_request(bravo)

    assert window.session is session and session.state == 'playing'


def test_play_request_waits_for_the_programme_dialog_then_zaps(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel_with_programmes(conn)
    bravo = _channel(conn, provider_id, 'b', name='Bravo', position=1)
    now = datetime(2026, 1, 1, 12, 30)
    seen_inside = {}

    class _Dialog(object):
        result = 'start_over'

        @classmethod
        def open(cls, **kwargs):
            _post_play_request(bravo)
            seen_inside['plays'] = len(window.player.plays)
            seen_inside['channel'] = window.snapshot['channel_key']
            return cls()

    window = _window(conn, snapshot, now_fn=FakeNow(now), dialog_cls=_Dialog)
    window.onInit()
    window.session.on_av_started()
    window.setFocusId(PROGRAMME_ROW_ID)

    window.onAction(xbmcgui.Action(xbmcgui.ACTION_SELECT_ITEM))
    window.on_stopped()

    assert seen_inside == {'plays': 1, 'channel': 'a'}  # nothing while the dialog was up
    # Then one zap, to the requested Channel; the dialog's Start Over is dropped.
    assert window.snapshot['channel_key'] == 'b'
    assert window.catchup is None
    assert len(window.player.plays) == 2


def test_a_closed_playback_window_no_longer_takes_play_requests(tmp_path):
    conn = _conn(tmp_path)
    provider_id, snapshot = _setup_channel(conn, channel_key='a', name='Alpha')
    _channel(conn, provider_id, 'b', name='Bravo', position=1)
    window = _window(conn, snapshot)
    window.onInit()
    assert ipc.request_router.watcher is not None

    window.close()

    assert ipc.request_router.watcher is None
