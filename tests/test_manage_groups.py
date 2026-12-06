"""Tests for the Manage Groups screen (issue #105, GF-02)."""
import xbmcaddon
import xbmcgui

from kodimate import channels, db, ipc, manage_groups, providers
from kodimate.windows import providers as providers_window
from kodimate.windows.manage_groups import LIST_ID, ManageGroupsWindow
from kodimate.windows.providers import MANAGE_GROUPS_BUTTON_ID, ProvidersWindow

_STRINGS = {
    manage_groups.STR_SHOW_ALL: 'Show all',
    manage_groups.STR_HIDE_ALL: 'Hide all',
    manage_groups.STR_SHOWN_OF: '%d of %d shown',
    manage_groups.STR_ALL_SHOWN: 'all shown',
    manage_groups.STR_NONE_SHOWN: 'none shown',
}


def _strings(string_id):
    return _STRINGS[string_id]


def _conn(tmp_path):
    return db.open_db(str(tmp_path / "kodimate.db"))


def _provider(conn, name="P1", enabled=1, sort_order=0):
    return conn.execute(
        "INSERT INTO provider (kind, name, enabled, sort_order) VALUES ('m3u', ?, ?, ?)",
        (name, enabled, sort_order),
    ).lastrowid


def _group(conn, provider_id, name="Group A", sort_order=0):
    return conn.execute(
        "INSERT INTO channel_group (provider_id, name, sort_order) VALUES (?, ?, ?)",
        (provider_id, name, sort_order),
    ).lastrowid


def _channel(conn, provider_id, channel_key, group_id):
    return conn.execute(
        "INSERT INTO channel (provider_id, channel_key, name, normalised_name, stream_url, "
        "group_id, position) VALUES (?, ?, ?, ?, 'http://x', ?, 0)",
        (provider_id, channel_key, channel_key, channel_key, group_id),
    ).lastrowid


def _rows(conn):
    return manage_groups.build_rows(
        providers.list_providers(conn),
        channels.list_groups(conn, include_hidden=True),
        _strings,
    )


def _manage_window(conn, **kwargs):
    window = ManageGroupsWindow(
        'script-kodimate-manage-groups.xml', '/addon', 'Main', '1080i',
        conn=conn, **kwargs)
    window.onInit()
    return window


def _providers_window(conn):
    window = ProvidersWindow(
        'script-kodimate-providers.xml', '/addon', 'Main', '1080i', conn=conn)
    window.onInit()
    return window


def _select(window, kind, provider_id=None, group_name=None):
    for index, row in enumerate(window._rows):
        if row['kind'] != kind:
            continue
        if provider_id is not None and row.get('provider_id') != provider_id:
            continue
        if group_name is not None and row.get('name') != group_name:
            continue
        window.getControl(LIST_ID).selectItem(index)
        return index
    raise AssertionError("no %s row in %r" % (kind, window._rows))


def _select_provider(window, provider_id):
    control = window.getControl(providers_window.LIST_ID)
    for index, item in enumerate(control._items):
        if item.getProperty('provider_id') == str(provider_id):
            control.selectItem(index)
            return
    raise AssertionError("provider %s not in list" % provider_id)


def _hidden(conn):
    return {row['name']: row['hidden']
            for row in channels.list_groups(conn, include_hidden=True)}


def _ticks(window):
    return {item.getProperty('group_id'): item.getProperty('checked')
            for item in window.getControl(LIST_ID)._items
            if item.getProperty('kind') == 'group'}


# -- T11: rows --------------------------------------------------------------

def test_build_rows_lists_enabled_providers_with_counts_and_ticks(tmp_path):
    conn = _conn(tmp_path)
    try:
        alpha = _provider(conn, "Alpha", sort_order=0)
        beta = _provider(conn, "Beta", sort_order=1)
        disabled = _provider(conn, "Gone", enabled=0, sort_order=2)
        news = _group(conn, alpha, "News", 0)
        sports = _group(conn, alpha, "Sports", 1)
        _group(conn, alpha, "Empty", 2)
        movies = _group(conn, beta, "Movies", 0)
        gone = _group(conn, disabled, "D1", 0)
        _channel(conn, alpha, "news1", news)
        _channel(conn, alpha, "sports1", sports)
        _channel(conn, alpha, "sports2", sports)
        _channel(conn, beta, "movie1", movies)
        _channel(conn, disabled, "d1", gone)
        channels.set_group_hidden(conn, alpha, "Sports", True)

        rows = _rows(conn)

        assert [(row['kind'], row['label']) for row in rows] == [
            ('show_all', 'Show all'),
            ('hide_all', 'Hide all'),
            ('provider', 'Alpha'),
            ('group', 'News'),
            ('group', 'Sports'),
            ('provider', 'Beta'),
            ('group', 'Movies'),
        ]
        assert rows[2]['detail'] == '1 of 2 shown'
        assert rows[5]['detail'] == 'all shown'
        assert [(row['hidden'], row['channel_count'])
                for row in rows if row['kind'] == 'group'] == [
            (False, 1), (True, 2), (False, 1),
        ]
        assert all(row['label'] != 'Empty' for row in rows)
        assert all(row.get('provider_id') != disabled for row in rows)
    finally:
        conn.close()


def test_provider_detail_shows_none_shown_when_every_group_is_hidden(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        one = _group(conn, pid, "One", 0)
        two = _group(conn, pid, "Two", 1)
        _channel(conn, pid, "a", one)
        _channel(conn, pid, "b", two)
        channels.set_all_groups_hidden(conn, True)

        rows = _rows(conn)

        provider_row = next(row for row in rows if row['kind'] == 'provider')
        assert provider_row['detail'] == 'none shown'
    finally:
        conn.close()


# -- T12: OK on each row kind ----------------------------------------------

def test_ok_show_all_shows_every_group_and_keeps_its_row(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        one = _group(conn, pid, "One", 0)
        two = _group(conn, pid, "Two", 1)
        _channel(conn, pid, "a", one)
        _channel(conn, pid, "b", two)
        channels.set_group_hidden(conn, pid, "One", True)
        window = _manage_window(conn)

        index = _select(window, 'show_all')
        window.onClick(LIST_ID)

        assert _hidden(conn) == {'One': False, 'Two': False}
        assert _ticks(window) == {str(one): '1', str(two): '1'}
        assert window.getControl(LIST_ID).getSelectedPosition() == index
        assert window.getFocusId() == LIST_ID
    finally:
        conn.close()


def test_ok_hide_all_hides_every_group_and_keeps_its_row(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        one = _group(conn, pid, "One", 0)
        two = _group(conn, pid, "Two", 1)
        _channel(conn, pid, "a", one)
        _channel(conn, pid, "b", two)
        window = _manage_window(conn)

        index = _select(window, 'hide_all')
        window.onClick(LIST_ID)

        assert _hidden(conn) == {'One': True, 'Two': True}
        assert _ticks(window) == {str(one): '0', str(two): '0'}
        assert window.getControl(LIST_ID).getSelectedPosition() == index
        assert window.getFocusId() == LIST_ID
    finally:
        conn.close()


def test_ok_provider_header_hides_all_then_shows_all_and_keeps_its_row(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        one = _group(conn, pid, "One", 0)
        two = _group(conn, pid, "Two", 1)
        _channel(conn, pid, "a", one)
        _channel(conn, pid, "b", two)
        channels.set_group_hidden(conn, pid, "One", True)
        window = _manage_window(conn)

        index = _select(window, 'provider', provider_id=pid)
        window.onClick(LIST_ID)
        assert _hidden(conn) == {'One': True, 'Two': True}
        assert window.getControl(LIST_ID).getSelectedPosition() == index

        # None shown now: the same header shows them all again.
        window.onClick(LIST_ID)
        assert _hidden(conn) == {'One': False, 'Two': False}
        assert window.getControl(LIST_ID).getSelectedPosition() == index
        assert window.getFocusId() == LIST_ID
    finally:
        conn.close()


def test_ok_group_row_toggles_it_and_keeps_its_row(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        one = _group(conn, pid, "One", 0)
        _channel(conn, pid, "a", one)
        window = _manage_window(conn)

        index = _select(window, 'group', provider_id=pid, group_name="One")
        window.onClick(LIST_ID)
        assert _hidden(conn) == {'One': True}
        assert window.getControl(LIST_ID).getSelectedPosition() == index

        window.onClick(LIST_ID)
        assert _hidden(conn) == {'One': False}
        assert window.getControl(LIST_ID).getSelectedPosition() == index
        assert window.getFocusId() == LIST_ID
    finally:
        conn.close()


# -- T13: entry points on the Providers screen -----------------------------

def test_manage_groups_button_is_visible_and_opens_on_show_all(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    try:
        _provider(conn, "One")
        window = _providers_window(conn)
        assert window.getControl(MANAGE_GROUPS_BUTTON_ID).isVisible()

        calls = []

        class _FakeManageGroups(object):
            @classmethod
            def open(cls, **kwargs):
                calls.append(kwargs)

        monkeypatch.setattr(providers_window, 'ManageGroupsWindow', _FakeManageGroups)
        window.onClick(MANAGE_GROUPS_BUTTON_ID)

        assert calls == [{'conn': conn, 'focus_provider_id': None}]
    finally:
        conn.close()


def test_context_menu_groups_opens_on_that_providers_header(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn, "One")
        window = _providers_window(conn)
        _select_provider(window, pid)
        calls = []

        class _FakeManageGroups(object):
            @classmethod
            def open(cls, **kwargs):
                calls.append(kwargs)

        monkeypatch.setattr(providers_window, 'ManageGroupsWindow', _FakeManageGroups)
        seen = {}

        def fake_contextmenu(self, options):
            seen['options'] = options
            return options.index(
                xbmcaddon.Addon().getLocalizedString(manage_groups.STR_GROUPS_MENU))

        monkeypatch.setattr(xbmcgui.Dialog, 'contextmenu', fake_contextmenu)
        window.getFocusId = lambda: providers_window.LIST_ID
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_CONTEXT_MENU))

        assert calls == [{'conn': conn, 'focus_provider_id': pid}]
    finally:
        conn.close()


def test_no_enabled_providers_hides_button_and_context_menu_item(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn, "Disabled", enabled=0)
        window = _providers_window(conn)
        assert not window.getControl(MANAGE_GROUPS_BUTTON_ID).isVisible()
        _select_provider(window, pid)
        seen = {}

        def fake_contextmenu(self, options):
            seen['options'] = options
            return -1

        monkeypatch.setattr(xbmcgui.Dialog, 'contextmenu', fake_contextmenu)
        window.getFocusId = lambda: providers_window.LIST_ID
        window.onAction(xbmcgui.Action(xbmcgui.ACTION_CONTEXT_MENU))

        groups_label = xbmcaddon.Addon().getLocalizedString(manage_groups.STR_GROUPS_MENU)
        assert groups_label not in seen['options']
    finally:
        conn.close()


def test_manage_groups_window_focuses_show_all_or_a_provider_header(tmp_path):
    conn = _conn(tmp_path)
    try:
        first = _provider(conn, "First", sort_order=0)
        second = _provider(conn, "Second", sort_order=1)
        for pid, name in ((first, "A"), (second, "B")):
            group = _group(conn, pid, name, 0)
            _channel(conn, pid, name.lower(), group)

        show_all = _manage_window(conn)
        assert show_all.getControl(LIST_ID).getSelectedPosition() == 0
        assert show_all.getFocusId() == LIST_ID

        on_second = _manage_window(conn, focus_provider_id=second)
        expected = next(index for index, row in enumerate(on_second._rows)
                        if row['kind'] == 'provider' and row['provider_id'] == second)
        assert on_second.getControl(LIST_ID).getSelectedPosition() == expected
        assert on_second.getFocusId() == LIST_ID
    finally:
        conn.close()


# -- T14: closing and the Generation ---------------------------------------

def test_close_after_a_change_advances_the_generation_once(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        group = _group(conn, pid, "One", 0)
        _channel(conn, pid, "a", group)
        calls = []
        monkeypatch.setattr(ipc, 'advance_generation', lambda *a, **k: calls.append((a, k)))

        window = _manage_window(conn)
        _select(window, 'group', provider_id=pid, group_name="One")
        window.onClick(LIST_ID)
        window.close()

        assert calls == [((), {})]
    finally:
        conn.close()


def test_close_without_a_change_does_not_advance_the_generation(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        group = _group(conn, pid, "One", 0)
        _channel(conn, pid, "a", group)
        calls = []
        monkeypatch.setattr(ipc, 'advance_generation', lambda *a, **k: calls.append((a, k)))

        window = _manage_window(conn)
        window.close()

        assert calls == []
    finally:
        conn.close()


def test_show_all_when_nothing_is_hidden_is_not_a_change(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        group = _group(conn, pid, "One", 0)
        _channel(conn, pid, "a", group)
        calls = []
        monkeypatch.setattr(ipc, 'advance_generation', lambda *a, **k: calls.append((a, k)))

        window = _manage_window(conn)
        _select(window, 'show_all')
        window.onClick(LIST_ID)
        window.close()

        assert calls == []
    finally:
        conn.close()
