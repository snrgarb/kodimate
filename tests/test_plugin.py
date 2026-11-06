import os
import time
from datetime import datetime, timezone

import pytest

import xbmc
import xbmcgui
import xbmcplugin

from kodimate import db, history, ipc, plugin

NOW = datetime(2026, 11, 6, 10, 15, 0)


# -- routing ------------------------------------------------------------------

@pytest.mark.parametrize('query, expected', [
    ('', ('root',)),
    ('?', ('root',)),
    ('?reload=123', ('root',)),
    ('?widget=favourites', ('widget', 'favourites')),
    ('?widget=favourites&reload=42', ('widget', 'favourites')),
    ('?widget=on_now', ('widget', 'on_now')),
    ('?widget=recent', ('widget', 'recent')),
    ('?widget=nope', ('unknown',)),
    ('?action=open', ('open',)),
    ('?action=play&channel=12', ('play', '12')),
    ('?action=guide&channel=12', ('guide', '12')),
    ('?action=play', ('play', '')),
    ('?action=record&channel=1', ('unknown',)),
    ('?foo=bar', ('unknown',)),
])
def test_route(query, expected):
    assert plugin.route(plugin.parse_params(query)) == expected


# -- handoff ------------------------------------------------------------------

@pytest.fixture
def conn(tmp_path):
    connection = db.open_db(str(tmp_path / 'kodimate.db'))
    yield connection
    connection.close()


def _provider(conn, enabled=1):
    return conn.execute(
        "INSERT INTO provider (kind, name, enabled, sort_order) VALUES ('m3u', 'P', ?, 0)",
        (enabled,)).lastrowid


def _channel(conn, pid, key='a', stale_since=None):
    return conn.execute(
        "INSERT INTO channel (provider_id, channel_key, name, normalised_name, stream_url, position, "
        "stale_since) VALUES (?, ?, 'Alpha', 'alpha', 'http://x', 1, ?)",
        (pid, key, stale_since)).lastrowid


class _Calls(object):
    def __init__(self, front=True):
        self.executed = []
        self.notified = []
        self.posted = []
        self.fronted = 0
        self._front = front

    def handoff(self, action, channel_id, conn, running):
        return plugin.handoff(action, channel_id, conn, running, self.executed.append,
                              self.notified.append, self.post_request)

    def post_request(self, action, channel_id):
        self.posted.append((action, channel_id))

    def bring_to_front(self):
        self.fronted += 1
        return self._front


def test_play_when_kodimate_is_not_running_runs_the_script(conn):
    cid = _channel(conn, _provider(conn))
    calls = _Calls()
    assert calls.handoff('play', str(cid), conn, running=False) == 'script'
    assert calls.executed == ['RunScript(script.kodimate,play,{0})'.format(cid)]
    assert calls.notified == [] and calls.posted == []


def test_guide_when_kodimate_is_not_running_runs_the_script_with_guide(conn):
    cid = _channel(conn, _provider(conn))
    calls = _Calls()
    calls.handoff('guide', str(cid), conn, running=False)
    assert calls.executed == ['RunScript(script.kodimate,guide,{0})'.format(cid)]


@pytest.mark.parametrize('action', ['play', 'guide'])
def test_when_kodimate_is_running_posts_a_request_to_it(conn, action):
    cid = _channel(conn, _provider(conn))
    calls = _Calls()
    assert calls.handoff(action, str(cid), conn, running=True) == 'request'
    assert calls.posted == [(action, cid)]
    assert calls.executed == [] and calls.notified == []


@pytest.mark.parametrize('setup', ['unknown', 'stale', 'disabled', 'garbage'])
def test_unavailable_channel_only_notifies(conn, setup):
    if setup == 'stale':
        cid = _channel(conn, _provider(conn), stale_since='2026-11-01T00:00:00Z')
    elif setup == 'disabled':
        cid = _channel(conn, _provider(conn, enabled=0))
    elif setup == 'garbage':
        cid = 'abc'
    else:
        cid = 999
    for running in (False, True):
        calls = _Calls()
        assert calls.handoff('play', str(cid), conn, running=running) == 'unavailable'
        assert calls.notified == [plugin._STR_NOT_AVAILABLE]
        assert calls.executed == [] and calls.posted == []


def test_no_database_means_not_available():
    calls = _Calls()
    assert calls.handoff('play', '1', None, running=False) == 'unavailable'


# -- run() through the fakes ----------------------------------------------------

@pytest.fixture
def profile(tmp_path, monkeypatch):
    monkeypatch.setattr(plugin.xbmcvfs, 'translatePath', lambda path: str(tmp_path))
    xbmcplugin.directories.clear()
    xbmc.executebuiltin_calls[:] = []
    xbmcgui._window_properties.setdefault(10000, {}).pop('script.kodimate.instance', None)
    return tmp_path


def _seed_favourite(path):
    conn = db.open_db(os.path.join(str(path), 'kodimate.db'))
    pid = _provider(conn)
    cid = conn.execute(
        "INSERT INTO channel (provider_id, channel_key, name, normalised_name, stream_url, position, "
        "logo_url) VALUES (?, 'a', 'Alpha', 'alpha', 'http://x', 1, 'http://logo/a.png')",
        (pid,)).lastrowid
    conn.execute("INSERT INTO channel_override (provider_id, channel_key, favourite, favourite_order) "
                 "VALUES (?, 'a', 1, 0)", (pid,))
    conn.close()
    return cid


def test_favourites_widget_lists_non_folder_items_without_disc_cache(profile):
    cid = _seed_favourite(profile)

    plugin.run(['plugin://script.kodimate/', '3', '?widget=favourites'], now=NOW, tz=timezone.utc)

    directory = xbmcplugin.directories[3]
    assert directory['end'] == {'succeeded': True, 'cacheToDisc': False}
    assert directory['content'] == 'videos'
    [(url, item, is_folder)] = directory['items']
    assert url == 'plugin://script.kodimate/?action=play&channel={0}'.format(cid)
    assert is_folder is False
    assert item.getLabel() == 'String 32083'  # "No information" via the fake addon
    assert item.getLabel2().endswith(' Alpha')
    assert item.getArt('clearlogo') == 'http://logo/a.png'
    assert item.getProperty('kodimate.channel_id') == str(cid)
    assert item.getProperty('IsPlayable') == ''
    assert item.getVideoInfoTag().values['TvShowTitle'] == 'Alpha'
    assert 'ResumePoint' not in item.getVideoInfoTag().values
    assert item.context_menu == [
        ('String 32147', 'RunPlugin(plugin://script.kodimate/?action=guide&channel={0})'.format(cid)),
    ]


def test_widget_sets_the_resume_point_while_a_programme_airs(profile):
    cid = _seed_favourite(profile)
    conn = db.open_db(os.path.join(str(profile), 'kodimate.db'))
    conn.execute("UPDATE channel SET epg_channel_id = 'a.au' WHERE id = ?", (cid,))
    conn.execute("INSERT INTO epg_source (provider_id, url) SELECT provider_id, 'u' FROM channel WHERE id = ?",
                 (cid,))
    conn.execute("INSERT INTO programme (epg_source_id, xmltv_channel_id, start, end, title) "
                 "SELECT id, 'a.au', '2026-11-06T10:00:00Z', '2026-11-06T11:00:00Z', 'Match' FROM epg_source")
    conn.close()

    plugin.run(['plugin://script.kodimate/', '3', '?widget=favourites'], now=NOW, tz=timezone.utc)

    [(_, item, _)] = xbmcplugin.directories[3]['items']
    assert item.getLabel() == 'Match'
    assert item.getVideoInfoTag().values['ResumePoint'] == (900, 3600)
    assert item.getProperty('kodimate.live') == '1'


def test_widget_with_no_database_yet_is_an_empty_directory(profile):
    plugin.run(['plugin://script.kodimate/', '3', '?widget=favourites'], now=NOW)

    assert xbmcplugin.directories[3]['items'] == []
    assert xbmcplugin.directories[3]['end']['succeeded'] is True
    assert not os.path.exists(os.path.join(str(profile), 'kodimate.db'))


def test_widget_never_writes_the_database(profile):
    _seed_favourite(profile)
    path = os.path.join(str(profile), 'kodimate.db')
    conn = db.open_db_read_only(path)
    with pytest.raises(Exception):
        conn.execute("DELETE FROM channel")
    conn.close()


def test_root_lists_open_kodimate_first_then_the_widgets_as_folders(profile):
    plugin.run(['plugin://script.kodimate/', '1', ''])

    directory = xbmcplugin.directories[1]
    assert [(url, item.getLabel(), is_folder) for url, item, is_folder in directory['items']] == [
        ('plugin://script.kodimate/?action=open', 'String 32157', False),
        ('plugin://script.kodimate/?widget=favourites', 'String 32039', True),
        ('plugin://script.kodimate/?widget=on_now', 'String 32155', True),
        ('plugin://script.kodimate/?widget=recent', 'String 32156', True),
    ]
    assert directory['end'] == {'succeeded': True, 'cacheToDisc': False}


def test_root_labels_fall_back_to_english(strings_missing):
    import xbmcaddon
    addon = xbmcaddon.Addon()
    labels = [label for _, label, _ in plugin.root_items(lambda sid: plugin.text(addon, sid))]
    assert labels == ['Open Kodimate', 'Favourites', 'On now', 'Recent']


def test_every_root_path_routes_somewhere():
    for path, _, _ in plugin.root_items(str):
        assert plugin.route(plugin.parse_params(path.split('?', 1)[1])) != ('unknown',)


# -- open ---------------------------------------------------------------------

def test_open_when_not_running_runs_the_script():
    calls = _Calls()
    assert plugin.open_kodimate(False, calls.executed.append, calls.notified.append,
                                calls.bring_to_front) == 'script'
    assert calls.executed == ['RunScript(script.kodimate)'] and calls.fronted == 0


def test_open_when_running_brings_it_to_the_front():
    calls = _Calls()
    assert plugin.open_kodimate(True, calls.executed.append, calls.notified.append,
                                calls.bring_to_front) == 'front'
    assert calls.executed == [] and calls.fronted == 1 and calls.notified == []


def test_open_when_running_with_no_window_says_so():
    calls = _Calls(front=False)
    plugin.open_kodimate(True, calls.executed.append, calls.notified.append, calls.bring_to_front)
    assert calls.notified == [plugin._STR_ALREADY_RUNNING] and calls.executed == []


def test_open_route_runs_the_script_without_a_database(profile):
    plugin.run(['plugin://script.kodimate/', '4', '?action=open'])

    assert xbmc.executebuiltin_calls == ['RunScript(script.kodimate)']
    assert xbmcplugin.directories == {}
    assert not os.path.exists(os.path.join(str(profile), 'kodimate.db'))


def test_open_route_brings_a_running_kodimate_forward(profile):
    home = xbmcgui.Window(10000)
    home.setProperty('script.kodimate.instance', 'other;{0}'.format(int(time.time())))
    home.setProperty('script.kodimate.window_stack', '13003')

    plugin.run(['plugin://script.kodimate/', '4', '?action=open'])

    assert xbmc.executebuiltin_calls == ['ActivateWindow(13003)']
    home.setProperty('script.kodimate.instance', '')


# -- on_now and recent through run() ------------------------------------------

def test_on_now_widget_lists_airing_channels(profile):
    cid = _seed_favourite(profile)
    conn = db.open_db(os.path.join(str(profile), 'kodimate.db'))
    conn.execute("UPDATE channel SET epg_channel_id = 'a.au' WHERE id = ?", (cid,))
    conn.execute("INSERT INTO epg_source (provider_id, url) SELECT provider_id, 'u' FROM channel WHERE id = ?",
                 (cid,))
    conn.execute("INSERT INTO programme (epg_source_id, xmltv_channel_id, start, end, title) "
                 "SELECT id, 'a.au', '2026-11-06T10:00:00Z', '2026-11-06T11:00:00Z', 'Match' FROM epg_source")
    conn.close()

    plugin.run(['plugin://script.kodimate/', '5', '?widget=on_now'], now=NOW, tz=timezone.utc)

    directory = xbmcplugin.directories[5]
    assert directory['end'] == {'succeeded': True, 'cacheToDisc': False}
    [(url, item, is_folder)] = directory['items']
    assert url == 'plugin://script.kodimate/?action=play&channel={0}'.format(cid)
    assert is_folder is False
    assert item.getLabel() == 'Match'


def test_on_now_widget_with_no_database_yet_is_empty(profile):
    plugin.run(['plugin://script.kodimate/', '5', '?widget=on_now'], now=NOW)
    assert xbmcplugin.directories[5]['items'] == []
    assert xbmcplugin.directories[5]['end']['succeeded'] is True


def test_recent_widget_is_a_successful_directory(profile):
    _seed_favourite(profile)
    plugin.run(['plugin://script.kodimate/', '6', '?widget=recent'], now=NOW)
    assert xbmcplugin.directories[6]['end'] == {'succeeded': True, 'cacheToDisc': False}


def test_unknown_request_ends_the_directory_unsuccessfully(profile):
    plugin.run(['plugin://script.kodimate/', '2', '?widget=nope'])
    assert xbmcplugin.directories[2]['end']['succeeded'] is False


def test_play_route_runs_the_script_when_not_running(profile):
    cid = _seed_favourite(profile)

    plugin.run(['plugin://script.kodimate/', '-1', '?action=play&channel={0}'.format(cid)])

    assert xbmc.executebuiltin_calls == ['RunScript(script.kodimate,play,{0})'.format(cid)]
    assert xbmcplugin.directories == {}


@pytest.mark.parametrize('action', ['play', 'guide'])
def test_route_posts_a_request_to_a_running_kodimate(profile, action):
    cid = _seed_favourite(profile)
    home = xbmcgui.Window(10000)
    home.setProperty('script.kodimate.instance', 'other;{0}'.format(int(time.time())))
    home.setProperty('script.kodimate.window_stack', '13003,13004')

    plugin.run(['plugin://script.kodimate/', '-1', '?action={0}&channel={1}'.format(action, cid)])

    # The running script comes to the front itself, once it has the request.
    assert xbmc.executebuiltin_calls == ['NotifyAll(script.kodimate,play_request)']
    assert ipc.take_request(home) == (action, cid)
    home.setProperty('script.kodimate.instance', '')


def test_play_route_for_a_gone_channel_notifies(profile, monkeypatch):
    _seed_favourite(profile)
    toasts = []
    monkeypatch.setattr(xbmcgui.Dialog, 'notification',
                        lambda self, heading, message, *a, **k: toasts.append((heading, message)))

    plugin.run(['plugin://script.kodimate/', '-1', '?action=play&channel=999'])

    assert toasts == [('Kodimate', 'String 32148')]
    assert xbmc.executebuiltin_calls == []


def test_text_falls_back_to_english_when_strings_are_not_loaded(strings_missing):
    import xbmcaddon
    assert plugin.text(xbmcaddon.Addon(), plugin._STR_NO_INFO) == 'No information'


def test_recent_widget_lists_last_watched_newest_first(profile):
    conn = db.open_db(os.path.join(str(profile), 'kodimate.db'))
    pid = _provider(conn)
    a = _channel(conn, pid, 'a')
    b = _channel(conn, pid, 'b')
    history.record_played(conn, pid, 'a', '2026-11-06T09:00:00Z')
    history.record_played(conn, pid, 'b', '2026-11-06T09:05:00Z')
    conn.close()

    plugin.run(['plugin://script.kodimate/', '4', '?widget=recent'], now=NOW, tz=timezone.utc)

    directory = xbmcplugin.directories[4]
    assert directory['end'] == {'succeeded': True, 'cacheToDisc': False}
    assert [url for url, _, _ in directory['items']] == [
        'plugin://script.kodimate/?action=play&channel={0}'.format(b),
        'plugin://script.kodimate/?action=play&channel={0}'.format(a),
    ]
    assert all(is_folder is False for _, _, is_folder in directory['items'])


def test_recent_widget_on_a_database_not_yet_migrated_is_an_empty_directory(profile):
    path = os.path.join(str(profile), 'kodimate.db')
    conn = db.open_db(path)
    _channel(conn, _provider(conn), 'a')
    conn.execute("DROP TABLE channel_history")
    conn.execute("UPDATE meta SET value = '5' WHERE key = 'schema_version'")
    conn.close()

    plugin.run(['plugin://script.kodimate/', '4', '?widget=recent'], now=NOW)

    assert xbmcplugin.directories[4]['items'] == []
    assert xbmcplugin.directories[4]['end']['succeeded'] is True
