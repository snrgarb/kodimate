from datetime import datetime, timedelta, timezone

from kodimate import db, history, widgets

UTC = timezone.utc
NOW = datetime(2026, 11, 6, 10, 15, 0)
STRINGS = {'no_info': 'No information', 'next': 'Next: %s', 'open_in_guide': 'Open in Guide'}


def _channel(**kwargs):
    row = {'id': 7, 'number': 501, 'name': 'Fox Sports 501', 'logo_url': 'http://logo/501.png'}
    row.update(kwargs)
    return row


def _prog(start, end, title='Live Cricket', icon=None, description='Day 2'):
    return {'start': start, 'end': end, 'title': title, 'icon': icon, 'description': description}


# -- build_tile ---------------------------------------------------------------

def test_airing_programme_fills_label_info_progress_and_times():
    programme = _prog(datetime(2026, 11, 6, 10, 0), datetime(2026, 11, 6, 11, 0))
    tile = widgets.build_tile(_channel(), [programme], None, NOW, STRINGS, tz=UTC)

    assert tile['label'] == 'Live Cricket'
    assert tile['label2'] == '501 Fox Sports 501'
    assert tile['info'] == {
        'title': 'Live Cricket', 'plot': 'Day 2', 'tvshowtitle': 'Fox Sports 501', 'duration': 3600,
    }
    assert tile['resume'] == (900, 3600)
    assert tile['properties'] == {
        'kodimate.channel_id': '7', 'kodimate.start': '10:00', 'kodimate.end': '11:00',
        'kodimate.live': '1',
    }


def test_no_programme_reads_no_information_without_progress_or_times():
    tile = widgets.build_tile(_channel(), [], None, NOW, STRINGS, tz=UTC)

    assert tile['label'] == 'No information'
    assert tile['info']['title'] == 'No information'
    assert tile['info']['plot'] == ''
    assert tile['info']['duration'] == 0
    assert tile['resume'] is None
    assert tile['properties'] == {'kodimate.channel_id': '7'}


def test_programmes_that_are_not_airing_now_are_ignored():
    past = _prog(datetime(2026, 11, 6, 9, 0), datetime(2026, 11, 6, 10, 15), title='Past')
    tile = widgets.build_tile(_channel(), [past], None, NOW, STRINGS, tz=UTC)
    assert tile['label'] == 'No information'


def test_overlapping_rows_take_the_later_starting_programme():
    rows = [
        _prog(datetime(2026, 11, 6, 9, 0), datetime(2026, 11, 6, 11, 0), title='Early'),
        _prog(datetime(2026, 11, 6, 10, 0), datetime(2026, 11, 6, 11, 0), title='Late'),
    ]
    assert widgets.build_tile(_channel(), rows, None, NOW, STRINGS, tz=UTC)['label'] == 'Late'


def test_programme_image_is_thumb_and_landscape_logo_is_icon_and_clearlogo():
    programme = _prog(datetime(2026, 11, 6, 10, 0), datetime(2026, 11, 6, 11, 0), icon='http://img/p.jpg')
    tile = widgets.build_tile(_channel(), [programme], None, NOW, STRINGS, tz=UTC)
    assert tile['art'] == {
        'thumb': 'http://img/p.jpg', 'landscape': 'http://img/p.jpg',
        'icon': 'http://logo/501.png', 'clearlogo': 'http://logo/501.png',
    }
    assert 'poster' not in tile['art']


def test_thumb_and_landscape_fall_back_to_the_logo():
    programme = _prog(datetime(2026, 11, 6, 10, 0), datetime(2026, 11, 6, 11, 0), icon=None)
    tile = widgets.build_tile(_channel(), [programme], None, NOW, STRINGS, tz=UTC)
    assert tile['art']['thumb'] == 'http://logo/501.png'
    assert tile['art']['landscape'] == 'http://logo/501.png'


def test_no_logo_and_no_image_sets_no_art():
    tile = widgets.build_tile(_channel(logo_url=None), [], None, NOW, STRINGS, tz=UTC)
    assert tile['art'] == {}


def test_next_programme_property():
    nxt = {'start': datetime(2026, 11, 6, 11, 0), 'title': 'News'}
    tile = widgets.build_tile(_channel(), [], nxt, NOW, STRINGS, tz=UTC)
    assert tile['properties']['kodimate.next'] == 'Next: News (11:00)'


def test_next_property_survives_a_template_without_placeholder():
    # Strings not loaded (issue #78) give '' for the template.
    nxt = {'start': datetime(2026, 11, 6, 11, 0), 'title': 'News'}
    tile = widgets.build_tile(_channel(), [], nxt, NOW, dict(STRINGS, next=''), tz=UTC)
    assert tile['properties']['kodimate.next'] == 'Next: News (11:00)'


def test_times_are_local():
    aest = timezone(timedelta(hours=11))
    programme = _prog(datetime(2026, 11, 6, 10, 0), datetime(2026, 11, 6, 11, 0))
    tile = widgets.build_tile(_channel(), [programme], None, NOW, STRINGS, tz=aest)
    assert tile['properties']['kodimate.start'] == '21:00'
    assert tile['properties']['kodimate.end'] == '22:00'


def test_path_plays_through_the_plugin_and_context_menu_opens_the_guide():
    tile = widgets.build_tile(_channel(), [], None, NOW, STRINGS, tz=UTC)
    assert tile['path'] == 'plugin://script.kodimate/?action=play&channel=7'
    assert tile['context_menu'] == [
        ('Open in Guide', 'RunPlugin(plugin://script.kodimate/?action=guide&channel=7)'),
    ]


# -- favourites over the database ---------------------------------------------

def _conn(tmp_path):
    return db.open_db(str(tmp_path / 'kodimate.db'))


def _provider(conn, enabled=1, deleted_at=None):
    cur = conn.execute(
        "INSERT INTO provider (kind, name, enabled, deleted_at, sort_order) VALUES ('m3u', 'P', ?, ?, 0)",
        (enabled, deleted_at))
    return cur.lastrowid


def _channel_row(conn, pid, key, name, position, epg=None, stale_since=None, logo=None):
    cur = conn.execute(
        "INSERT INTO channel (provider_id, channel_key, name, normalised_name, stream_url, position, "
        "epg_channel_id, stale_since, logo_url) VALUES (?, ?, ?, ?, 'http://x', ?, ?, ?, ?)",
        (pid, key, name, name.lower(), position, epg, stale_since, logo))
    return cur.lastrowid


def _favourite(conn, pid, key, order, hidden=0):
    conn.execute(
        "INSERT INTO channel_override (provider_id, channel_key, hidden, favourite, favourite_order) "
        "VALUES (?, ?, ?, 1, ?)", (pid, key, hidden, order))


def _epg(conn, pid, xmltv_id, start, end, title, icon=None):
    row = conn.execute("SELECT id FROM epg_source WHERE provider_id = ?", (pid,)).fetchone()
    if row is None:
        source_id = conn.execute(
            "INSERT INTO epg_source (provider_id, url) VALUES (?, 'http://epg')", (pid,)).lastrowid
    else:
        source_id = row[0]
    conn.execute(
        "INSERT INTO programme (epg_source_id, xmltv_channel_id, start, end, title, icon_url) "
        "VALUES (?, ?, ?, ?, ?, ?)", (source_id, xmltv_id, start, end, title, icon))


def test_favourites_in_favourite_order_excluding_hidden_and_stale(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        a = _channel_row(conn, pid, 'a', 'Alpha', 1)
        b = _channel_row(conn, pid, 'b', 'Bravo', 2)
        _channel_row(conn, pid, 'h', 'Hidden', 3)
        _channel_row(conn, pid, 's', 'Stale', 4, stale_since='2026-11-01T00:00:00Z')
        _channel_row(conn, pid, 'n', 'NotFav', 5)
        _favourite(conn, pid, 'b', 0)
        _favourite(conn, pid, 'a', 1)
        _favourite(conn, pid, 'h', 2, hidden=1)
        _favourite(conn, pid, 's', 3)

        tiles = widgets.favourites(conn, NOW, STRINGS, tz=UTC)

        assert [t['properties']['kodimate.channel_id'] for t in tiles] == [str(b), str(a)]
    finally:
        conn.close()


def test_favourites_exclude_disabled_and_deleted_providers(tmp_path):
    conn = _conn(tmp_path)
    try:
        off = _provider(conn, enabled=0)
        gone = _provider(conn, deleted_at='2026-11-01T00:00:00Z')
        _channel_row(conn, off, 'a', 'Alpha', 1)
        _channel_row(conn, gone, 'b', 'Bravo', 1)
        _favourite(conn, off, 'a', 0)
        _favourite(conn, gone, 'b', 1)
        assert widgets.favourites(conn, NOW, STRINGS, tz=UTC) == []
    finally:
        conn.close()


def test_favourites_read_airing_and_next_programmes(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel_row(conn, pid, 'a', 'Alpha', 1, epg='alpha.au', logo='http://logo/a.png')
        _channel_row(conn, pid, 'b', 'Bravo', 2, epg='bravo.au')
        _favourite(conn, pid, 'a', 0)
        _favourite(conn, pid, 'b', 1)
        _epg(conn, pid, 'alpha.au', '2026-11-06T09:00:00Z', '2026-11-06T10:00:00Z', 'Before')
        _epg(conn, pid, 'alpha.au', '2026-11-06T10:00:00Z', '2026-11-06T11:00:00Z', 'Now on',
             icon='http://img/now.jpg')
        _epg(conn, pid, 'alpha.au', '2026-11-06T11:00:00Z', '2026-11-06T12:00:00Z', 'After')
        # Starts exactly at now: airing.
        _epg(conn, pid, 'bravo.au', '2026-11-06T10:15:00Z', '2026-11-06T10:45:00Z', 'Just started')

        alpha, bravo = widgets.favourites(conn, NOW, STRINGS, tz=UTC)

        assert alpha['label'] == 'Now on'
        assert alpha['art']['thumb'] == 'http://img/now.jpg'
        assert alpha['resume'] == (900, 3600)
        assert alpha['properties']['kodimate.next'] == 'Next: After (11:00)'
        assert bravo['label'] == 'Just started'
        assert bravo['resume'] == (0, 1800)
        assert 'kodimate.next' not in bravo['properties']
    finally:
        conn.close()


# -- on_now over the database -------------------------------------------------

def _set_number(conn, pid, key, number, hidden=0):
    conn.execute(
        "INSERT INTO channel_override (provider_id, channel_key, number, hidden) VALUES (?, ?, ?, ?)",
        (pid, key, number, hidden))


def _ids(tiles):
    return [int(t['properties']['kodimate.channel_id']) for t in tiles]


def test_on_now_lists_only_channels_with_a_programme_airing_now(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        airing = _channel_row(conn, pid, 'a', 'Airing', 1, epg='a.au')
        starts_now = _channel_row(conn, pid, 's', 'StartsNow', 2, epg='s.au')
        _channel_row(conn, pid, 'e', 'EndedAtNow', 3, epg='e.au')
        _channel_row(conn, pid, 'l', 'Later', 4, epg='l.au')
        _channel_row(conn, pid, 'n', 'NoEpg', 5)
        _epg(conn, pid, 'a.au', '2026-11-06T10:00:00Z', '2026-11-06T11:00:00Z', 'Match')
        _epg(conn, pid, 's.au', '2026-11-06T10:15:00Z', '2026-11-06T10:45:00Z', 'Fresh')
        _epg(conn, pid, 'e.au', '2026-11-06T09:00:00Z', '2026-11-06T10:15:00Z', 'Over')
        _epg(conn, pid, 'l.au', '2026-11-06T10:16:00Z', '2026-11-06T11:00:00Z', 'Soon')

        tiles = widgets.on_now(conn, NOW, STRINGS, tz=UTC)

        assert _ids(tiles) == [airing, starts_now]
        assert [t['label'] for t in tiles] == ['Match', 'Fresh']
        assert tiles[0]['resume'] == (900, 3600)
        assert tiles[0]['path'] == widgets.play_path(airing)
    finally:
        conn.close()


def test_on_now_excludes_hidden_stale_disabled_and_deleted(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        off = _provider(conn, enabled=0)
        gone = _provider(conn, deleted_at='2026-11-01T00:00:00Z')
        shown = _channel_row(conn, pid, 'a', 'Shown', 1, epg='x.au')
        _channel_row(conn, pid, 'h', 'Hidden', 2, epg='x.au')
        _channel_row(conn, pid, 's', 'Stale', 3, epg='x.au', stale_since='2026-11-01T00:00:00Z')
        _channel_row(conn, off, 'd', 'Disabled', 1, epg='x.au')
        _channel_row(conn, gone, 'g', 'Deleted', 1, epg='x.au')
        _set_number(conn, pid, 'h', None, hidden=1)
        for provider in (pid, off, gone):
            _epg(conn, provider, 'x.au', '2026-11-06T10:00:00Z', '2026-11-06T11:00:00Z', 'On')

        assert _ids(widgets.on_now(conn, NOW, STRINGS, tz=UTC)) == [shown]
    finally:
        conn.close()


def test_on_now_programme_must_come_from_the_channels_own_provider(tmp_path):
    conn = _conn(tmp_path)
    try:
        mine = _provider(conn)
        other = _provider(conn)
        _channel_row(conn, mine, 'a', 'Alpha', 1, epg='x.au')
        _epg(conn, mine, 'x.au', '2026-11-06T08:00:00Z', '2026-11-06T09:00:00Z', 'Earlier')
        _epg(conn, other, 'x.au', '2026-11-06T10:00:00Z', '2026-11-06T11:00:00Z', 'Elsewhere')
        assert widgets.on_now(conn, NOW, STRINGS, tz=UTC) == []
    finally:
        conn.close()


def test_on_now_is_in_channel_number_order_across_providers(tmp_path):
    conn = _conn(tmp_path)
    try:
        first = _provider(conn)
        second = _provider(conn)
        # Numbers from position: first provider 1, 2; second provider 1, 2;
        # an override moves 'z' to the front. Ties go in list order.
        a1 = _channel_row(conn, first, 'a', 'A1', 1, epg='x.au')
        a2 = _channel_row(conn, first, 'z', 'A2', 2, epg='x.au')
        b1 = _channel_row(conn, second, 'b', 'B1', 1, epg='x.au')
        b2 = _channel_row(conn, second, 'c', 'B2', 2, epg='x.au')
        _set_number(conn, first, 'z', 0)
        for provider in (first, second):
            _epg(conn, provider, 'x.au', '2026-11-06T10:00:00Z', '2026-11-06T11:00:00Z', 'On')

        tiles = widgets.on_now(conn, NOW, STRINGS, tz=UTC)

        assert _ids(tiles) == [a2, a1, b1, b2]
        assert [t['label2'] for t in tiles] == ['0 A2', '1 A1', '1 B1', '2 B2']
    finally:
        conn.close()


def test_on_now_is_capped_at_fifty_lowest_numbers(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        ids = [_channel_row(conn, pid, 'k%d' % n, 'Ch %d' % n, n, epg='x.au') for n in range(60, 0, -1)]
        _epg(conn, pid, 'x.au', '2026-11-06T10:00:00Z', '2026-11-06T11:00:00Z', 'On')

        tiles = widgets.on_now(conn, NOW, STRINGS, tz=UTC)

        assert len(tiles) == widgets.ON_NOW_LIMIT == 50
        assert _ids(tiles) == list(reversed(ids))[:50]
    finally:
        conn.close()


def test_on_now_with_nothing_airing_is_empty(tmp_path):
    conn = _conn(tmp_path)
    try:
        _channel_row(conn, _provider(conn), 'a', 'Alpha', 1, epg='x.au')
        assert widgets.on_now(conn, NOW, STRINGS, tz=UTC) == []
    finally:
        conn.close()


# -- recent -------------------------------------------------------------------

def test_recent_lists_last_watched_newest_first_with_tile_content(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        a = _channel_row(conn, pid, 'a', 'Alpha', 1, epg='alpha.au')
        b = _channel_row(conn, pid, 'b', 'Bravo', 2)
        _channel_row(conn, pid, 'h', 'Hidden', 3)
        _favourite(conn, pid, 'h', 0, hidden=1)
        _epg(conn, pid, 'alpha.au', '2026-11-06T10:00:00Z', '2026-11-06T11:00:00Z', 'Now on')
        history.record_played(conn, pid, 'a', '2026-11-06T09:00:00Z')
        history.record_played(conn, pid, 'h', '2026-11-06T09:30:00Z')
        history.record_played(conn, pid, 'b', '2026-11-06T10:00:00Z')

        bravo, alpha = widgets.recent(conn, NOW, STRINGS, tz=UTC)

        assert bravo['path'] == widgets.play_path(b)
        assert bravo['label'] == 'No information'
        assert alpha['path'] == widgets.play_path(a)
        assert alpha['label'] == 'Now on'
        assert alpha['resume'] == (900, 3600)
    finally:
        conn.close()


def test_recent_is_capped_at_twenty(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        for n in range(widgets.RECENT_LIMIT + 3):
            _channel_row(conn, pid, 'k{0}'.format(n), 'C{0}'.format(n), n)
            history.record_played(conn, pid, 'k{0}'.format(n), '2026-11-06T09:{0:02d}:00Z'.format(n))

        tiles = widgets.recent(conn, NOW, STRINGS, tz=UTC)

        assert widgets.RECENT_LIMIT == 20
        assert len(tiles) == 20
        assert tiles[0]['label2'].endswith(' C22')
        assert tiles[-1]['label2'].endswith(' C3')
    finally:
        conn.close()
