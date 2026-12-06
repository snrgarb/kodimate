import sqlite3

from kodimate import catchup, channels, db, urls


def _conn(tmp_path):
    return db.open_db(str(tmp_path / "kodimate.db"))


def _provider(conn, name="P1", enabled=1, deleted_at=None, sort_order=0, number_offset=0):
    cursor = conn.execute(
        "INSERT INTO provider (kind, name, enabled, deleted_at, sort_order, number_offset) "
        "VALUES ('m3u', ?, ?, ?, ?, ?)",
        (name, enabled, deleted_at, sort_order, number_offset),
    )
    return cursor.lastrowid


def _group(conn, provider_id, name="Group A", sort_order=0):
    cursor = conn.execute(
        "INSERT INTO channel_group (provider_id, name, sort_order) VALUES (?, ?, ?)",
        (provider_id, name, sort_order),
    )
    return cursor.lastrowid


def _channel(conn, provider_id, channel_key, name="Chan", group_id=None,
             provider_number=None, position=0, stale_since=None, logo_url=None):
    cursor = conn.execute(
        "INSERT INTO channel (provider_id, channel_key, name, normalised_name, stream_url, "
        "group_id, provider_number, position, stale_since, logo_url) "
        "VALUES (?, ?, ?, ?, 'http://x', ?, ?, ?, ?, ?)",
        (provider_id, channel_key, name, name.lower(), group_id, provider_number, position,
         stale_since, logo_url),
    )
    return cursor.lastrowid


def _override(conn, provider_id, channel_key, number=None, hidden=0, favourite=0,
               favourite_order=None):
    conn.execute(
        "INSERT INTO channel_override (provider_id, channel_key, number, hidden, favourite, "
        "favourite_order) VALUES (?, ?, ?, ?, ?, ?)",
        (provider_id, channel_key, number, hidden, favourite, favourite_order),
    )


def test_numbering_uses_override_number_when_present(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn, number_offset=100)
        _channel(conn, pid, "a", provider_number=5, position=0)
        _override(conn, pid, "a", number=999)
        rows = channels.list_channels(conn)
        assert rows[0]['number'] == 999
    finally:
        conn.close()


def test_numbering_falls_back_to_provider_number_plus_offset(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn, number_offset=100)
        _channel(conn, pid, "a", provider_number=5, position=0)
        rows = channels.list_channels(conn)
        assert rows[0]['number'] == 105
    finally:
        conn.close()


def test_numbering_falls_back_to_position_plus_offset_when_no_provider_number(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn, number_offset=100)
        _channel(conn, pid, "a", provider_number=None, position=3)
        rows = channels.list_channels(conn)
        assert rows[0]['number'] == 103
    finally:
        conn.close()


def test_catchup_days_coalesces_channel_over_provider_default(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        conn.execute("UPDATE provider SET catchup_days_default = 5 WHERE id = ?", (pid,))
        _channel(conn, pid, "a", position=0)
        conn.execute("UPDATE channel SET catchup_days = 2 WHERE provider_id = ? AND channel_key = 'a'", (pid,))
        rows = channels.list_channels(conn)
        assert rows[0]['catchup_days'] == 2
    finally:
        conn.close()


def test_catchup_days_falls_back_to_provider_default(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        conn.execute("UPDATE provider SET catchup_days_default = 5 WHERE id = ?", (pid,))
        _channel(conn, pid, "a", position=0)
        rows = channels.list_channels(conn)
        assert rows[0]['catchup_days'] == 5
    finally:
        conn.close()


def test_catchup_supported_true_for_xtream_provider(tmp_path):
    conn = _conn(tmp_path)
    try:
        cursor = conn.execute(
            "INSERT INTO provider (kind, name, enabled) VALUES ('xtream', 'X1', 1)"
        )
        pid = cursor.lastrowid
        conn.execute(
            "INSERT INTO channel (provider_id, channel_key, name, normalised_name, stream_url, "
            "position) VALUES (?, 'a', 'Chan', 'chan', 'http://x/live/u/p/1.ts', 0)",
            (pid,),
        )
        rows = channels.list_channels(conn)
        assert rows[0]['catchup_supported'] is True
    finally:
        conn.close()


def test_catchup_supported_false_for_m3u_default_mode_non_xc_url(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        conn.execute(
            "INSERT INTO channel (provider_id, channel_key, name, normalised_name, stream_url, "
            "position, catchup_mode) VALUES (?, 'a', 'Chan', 'chan', 'http://cdn.example/a.m3u8', "
            "0, 'default')",
            (pid,),
        )
        rows = channels.list_channels(conn)
        assert rows[0]['catchup_supported'] is False
    finally:
        conn.close()


def test_catchup_supported_true_for_m3u_default_mode_xc_shaped_url(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        conn.execute(
            "INSERT INTO channel (provider_id, channel_key, name, normalised_name, stream_url, "
            "position, catchup_mode) VALUES (?, 'a', 'Chan', 'chan', "
            "'https://xc.example/live/u/p/1.ts', 0, 'default')",
            (pid,),
        )
        rows = channels.list_channels(conn)
        assert rows[0]['catchup_supported'] is True
    finally:
        conn.close()


# -- catchup_supported laziness and equivalence (issue #103, GO-01) --------

# Every catchup_mode urls.py knows, plus one it does not (falls back to
# 'default'), the two catchup_source shapes and the URL shapes test_urls.py
# covers.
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


def test_catchup_supported_keeps_its_value_for_every_m3u_shape(tmp_path):
    conn = _conn(tmp_path)
    try:
        fixtures = _catchup_variety(conn)
        rows = {row['channel_key']: row for row in channels.list_channels(conn)}
        for key, fixture in fixtures.items():
            expected = urls.m3u_catchup_supported(fixture)
            assert rows[key]['catchup_supported'] is expected
            # What the Guide and the Catch-up browser derive from the row.
            assert catchup.effective_window_days(
                rows[key]['catchup_days'], None, url_supported=rows[key]['catchup_supported'],
            ) == catchup.effective_window_days(
                fixture['catchup_days'], None, url_supported=expected,
            )
    finally:
        conn.close()


def test_list_channels_checks_the_catchup_url_only_where_a_window_needs_it(
        tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        for position, (key, days) in enumerate((("null", None), ("zero", 0), ("days", 7))):
            conn.execute(
                "INSERT INTO channel (provider_id, channel_key, name, normalised_name, "
                "stream_url, position, catchup_days, catchup_mode) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 'default')",
                (pid, key, key, key, 'http://host/%s.m3u8' % key, position, days),
            )
        checked = []

        def _check(channel):
            checked.append(channel['stream_url'])
            return True

        monkeypatch.setattr(urls, 'm3u_catchup_supported', _check)
        channels.list_channels(conn)
        assert checked == ['http://host/days.m3u8']
    finally:
        conn.close()


def test_stale_channel_excluded(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", stale_since="2026-01-01T00:00:00Z")
        assert channels.list_channels(conn) == []
    finally:
        conn.close()


def test_hidden_channel_excluded_by_default_and_flagged_when_shown(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a")
        _override(conn, pid, "a", hidden=1)
        assert channels.list_channels(conn) == []
        rows = channels.list_channels(conn, show_hidden=True)
        assert len(rows) == 1
        assert rows[0]['hidden'] is True
    finally:
        conn.close()


def test_disabled_provider_channel_excluded(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn, enabled=0)
        _channel(conn, pid, "a")
        assert channels.list_channels(conn) == []
    finally:
        conn.close()


def test_deleted_provider_channel_excluded(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn, deleted_at="2026-01-01T00:00:00Z")
        _channel(conn, pid, "a")
        assert channels.list_channels(conn) == []
    finally:
        conn.close()


def test_empty_group_not_listed_in_list_groups(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        gid = _group(conn, pid, name="Empty")
        _channel(conn, pid, "a", group_id=gid, stale_since="2026-01-01T00:00:00Z")
        assert channels.list_groups(conn) == []
    finally:
        conn.close()


def test_non_empty_group_listed(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        gid = _group(conn, pid, name="Sports")
        _channel(conn, pid, "a", group_id=gid)
        rows = channels.list_groups(conn)
        assert rows == [{'id': gid, 'provider_id': pid, 'name': "Sports"}]
    finally:
        conn.close()


def test_ordering_by_provider_then_position(tmp_path):
    conn = _conn(tmp_path)
    try:
        p2 = _provider(conn, name="P2", sort_order=1)
        p1 = _provider(conn, name="P1", sort_order=0)
        _channel(conn, p2, "x", name="X", position=0)
        _channel(conn, p1, "b", name="B", position=1)
        _channel(conn, p1, "a", name="A", position=0)
        rows = channels.list_channels(conn)
        assert [r['name'] for r in rows] == ["A", "B", "X"]
    finally:
        conn.close()


def test_same_channel_key_in_two_providers_yields_two_rows(tmp_path):
    conn = _conn(tmp_path)
    try:
        p1 = _provider(conn, name="P1", sort_order=0)
        p2 = _provider(conn, name="P2", sort_order=1)
        _channel(conn, p1, "same", name="Same1")
        _channel(conn, p2, "same", name="Same2")
        rows = channels.list_channels(conn)
        assert len(rows) == 2
        assert {r['provider_id'] for r in rows} == {p1, p2}
    finally:
        conn.close()


def test_favourites_filter_and_order(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", name="A", position=0)
        _channel(conn, pid, "b", name="B", position=1)
        _channel(conn, pid, "c", name="C", position=2)
        _override(conn, pid, "a", favourite=1, favourite_order=2)
        _override(conn, pid, "b", favourite=1, favourite_order=1)
        rows = channels.list_channels(conn, favourites=True)
        assert [r['name'] for r in rows] == ["B", "A"]
    finally:
        conn.close()


def test_list_groups_orders_by_provider_sort_order_then_group_sort_order(tmp_path):
    conn = _conn(tmp_path)
    try:
        pa = _provider(conn, name="A", sort_order=1)
        pb = _provider(conn, name="B", sort_order=0)
        ga2 = _group(conn, pa, name="A2", sort_order=1)
        ga1 = _group(conn, pa, name="A1", sort_order=0)
        gb = _group(conn, pb, name="B1", sort_order=0)
        _channel(conn, pa, "a2", group_id=ga2)
        _channel(conn, pa, "a1", group_id=ga1)
        _channel(conn, pb, "b1", group_id=gb)
        rows = channels.list_groups(conn)
        assert [r['name'] for r in rows] == ["B1", "A1", "A2"]
    finally:
        conn.close()


def test_group_id_filter(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        g1 = _group(conn, pid, name="G1")
        g2 = _group(conn, pid, name="G2")
        _channel(conn, pid, "a", name="A", group_id=g1)
        _channel(conn, pid, "b", name="B", group_id=g2)
        rows = channels.list_channels(conn, group_id=g1)
        assert [r['name'] for r in rows] == ["A"]
    finally:
        conn.close()


def test_provider_id_filter(tmp_path):
    conn = _conn(tmp_path)
    try:
        pa = _provider(conn, name="PA")
        pb = _provider(conn, name="PB")
        _channel(conn, pa, "a", name="A")
        _channel(conn, pb, "b", name="B")
        rows = channels.list_channels(conn, provider_id=pa)
        assert [r['name'] for r in rows] == ["A"]
    finally:
        conn.close()


def test_provider_id_and_group_id_filter_combined(tmp_path):
    conn = _conn(tmp_path)
    try:
        pa = _provider(conn, name="PA")
        pb = _provider(conn, name="PB")
        ga = _group(conn, pa, name="GA")
        _channel(conn, pa, "a1", name="A1", group_id=ga)
        _channel(conn, pa, "a2", name="A2")
        _channel(conn, pb, "b", name="B")
        rows = channels.list_channels(conn, provider_id=pa, group_id=ga)
        assert [r['name'] for r in rows] == ["A1"]
    finally:
        conn.close()


def test_set_number_upserts_and_reflects_in_list_channels(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", provider_number=5, position=0)
        channels.set_number(conn, pid, "a", 42)
        rows = channels.list_channels(conn)
        assert rows[0]['number'] == 42
        channels.set_number(conn, pid, "a", 7)
        rows = channels.list_channels(conn)
        assert rows[0]['number'] == 7
    finally:
        conn.close()


def test_set_hidden_upserts_and_reflects_in_list_channels(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", position=0)
        channels.set_hidden(conn, pid, "a", True)
        assert channels.list_channels(conn) == []
        channels.set_hidden(conn, pid, "a", False)
        assert len(channels.list_channels(conn)) == 1
    finally:
        conn.close()


def test_set_favourite_appends_at_end_of_order(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", name="A", position=0)
        _channel(conn, pid, "b", name="B", position=1)
        _override(conn, pid, "a", favourite=1, favourite_order=0)
        channels.set_favourite(conn, pid, "b", True)
        rows = channels.list_channels(conn, favourites=True)
        assert [r['name'] for r in rows] == ["A", "B"]
    finally:
        conn.close()


def test_set_favourite_false_removes_from_favourites(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", position=0)
        _override(conn, pid, "a", favourite=1, favourite_order=0)
        channels.set_favourite(conn, pid, "a", False)
        assert channels.list_channels(conn, favourites=True) == []
    finally:
        conn.close()


def test_set_favourite_order_renumbers(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", name="A", position=0)
        _channel(conn, pid, "b", name="B", position=1)
        _override(conn, pid, "a", favourite=1, favourite_order=0)
        _override(conn, pid, "b", favourite=1, favourite_order=1)
        channels.set_favourite_order(conn, [(pid, "b"), (pid, "a")])
        rows = channels.list_channels(conn, favourites=True)
        assert [r['name'] for r in rows] == ["B", "A"]
    finally:
        conn.close()


def test_reset_deletes_override_row(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        _channel(conn, pid, "a", provider_number=5, position=0)
        _override(conn, pid, "a", number=999, hidden=1, favourite=1, favourite_order=0)
        channels.reset(conn, pid, "a")
        row = conn.execute(
            "SELECT * FROM channel_override WHERE provider_id = ? AND channel_key = 'a'", (pid,)
        ).fetchone()
        assert row is None
        rows = channels.list_channels(conn)
        assert rows[0]['number'] == 5
        assert rows[0]['hidden'] is False
    finally:
        conn.close()


def _epg_source(conn, provider_id, url="http://epg"):
    cursor = conn.execute(
        "INSERT INTO epg_source (provider_id, url) VALUES (?, ?)", (provider_id, url)
    )
    return cursor.lastrowid


def _programme(conn, epg_source_id, xmltv_channel_id, start, end, title, description=None):
    conn.execute(
        "INSERT INTO programme (epg_source_id, xmltv_channel_id, start, end, title, description) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (epg_source_id, xmltv_channel_id, start, end, title, description),
    )


def test_list_programmes_returns_rows_overlapping_window(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        cid = _channel(conn, pid, "a")
        conn.execute("UPDATE channel SET epg_channel_id = 'x1' WHERE id = ?", (cid,))
        eid = _epg_source(conn, pid)
        _programme(conn, eid, "x1", "2026-01-01T12:00:00Z", "2026-01-01T13:00:00Z", "Show A",
                   description="About show A")
        _programme(conn, eid, "x1", "2026-01-01T09:00:00Z", "2026-01-01T10:00:00Z", "Before window")
        result = channels.list_programmes(
            conn, [cid], "2026-01-01T11:00:00Z", "2026-01-01T14:00:00Z"
        )
        assert [p['title'] for p in result[cid]] == ["Show A"]
        assert result[cid][0]['description'] == "About show A"
    finally:
        conn.close()


def test_list_programmes_description_empty_string_when_null(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        cid = _channel(conn, pid, "a")
        conn.execute("UPDATE channel SET epg_channel_id = 'x1' WHERE id = ?", (cid,))
        eid = _epg_source(conn, pid)
        _programme(conn, eid, "x1", "2026-01-01T12:00:00Z", "2026-01-01T13:00:00Z", "Show A")
        result = channels.list_programmes(
            conn, [cid], "2026-01-01T11:00:00Z", "2026-01-01T14:00:00Z"
        )
        assert result[cid][0]['description'] == ""
    finally:
        conn.close()


def test_list_programmes_includes_catchup_id(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        cid = _channel(conn, pid, "a")
        conn.execute("UPDATE channel SET epg_channel_id = 'x1' WHERE id = ?", (cid,))
        eid = _epg_source(conn, pid)
        conn.execute(
            "INSERT INTO programme (epg_source_id, xmltv_channel_id, start, end, title, catchup_id) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (eid, "x1", "2026-01-01T12:00:00Z", "2026-01-01T13:00:00Z", "Show A", "cid-1"),
        )
        result = channels.list_programmes(
            conn, [cid], "2026-01-01T11:00:00Z", "2026-01-01T14:00:00Z"
        )
        assert result[cid][0]['catchup_id'] == "cid-1"
    finally:
        conn.close()


def test_list_programmes_empty_for_channel_without_epg_match(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        cid = _channel(conn, pid, "a")
        result = channels.list_programmes(
            conn, [cid], "2026-01-01T11:00:00Z", "2026-01-01T14:00:00Z"
        )
        assert result[cid] == []
    finally:
        conn.close()


def test_now_titles_returns_title_for_channel_airing_now(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        cid = _channel(conn, pid, "a")
        conn.execute("UPDATE channel SET epg_channel_id = 'x1' WHERE id = ?", (cid,))
        eid = _epg_source(conn, pid)
        _programme(conn, eid, "x1", "2026-01-01T11:00:00Z", "2026-01-01T12:00:00Z", "Now Show")
        result = channels.now_titles(conn, [cid], "2026-01-01T11:30:00Z")
        assert result[cid] == "Now Show"
    finally:
        conn.close()


def test_now_titles_prefers_later_starting_overlap(tmp_path):
    # Umbrella 09:30-16:00 overlapping a replay 11:00-11:30; the
    # later-starting replay should win for a channel airing at 11:15.
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        cid = _channel(conn, pid, "a")
        conn.execute("UPDATE channel SET epg_channel_id = 'x1' WHERE id = ?", (cid,))
        eid = _epg_source(conn, pid)
        _programme(conn, eid, "x1", "2026-01-01T09:30:00Z", "2026-01-01T16:00:00Z", "Live: Race Day")
        _programme(conn, eid, "x1", "2026-01-01T11:00:00Z", "2026-01-01T11:30:00Z", "Racing Replay: 1")
        result = channels.now_titles(conn, [cid], "2026-01-01T11:15:00Z")
        assert result[cid] == "Racing Replay: 1"
    finally:
        conn.close()


def test_now_titles_omits_channel_without_current_programme(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        cid = _channel(conn, pid, "a")
        result = channels.now_titles(conn, [cid], "2026-01-01T11:30:00Z")
        assert cid not in result
    finally:
        conn.close()


def test_list_programmes_includes_icon_url(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        cid = _channel(conn, pid, "a")
        conn.execute("UPDATE channel SET epg_channel_id = 'x1' WHERE id = ?", (cid,))
        eid = _epg_source(conn, pid)
        conn.execute(
            "INSERT INTO programme (epg_source_id, xmltv_channel_id, start, end, title, icon_url) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (eid, "x1", "2026-01-01T12:00:00Z", "2026-01-01T13:00:00Z", "Show A", "http://x/show-a.png"),
        )
        result = channels.list_programmes(
            conn, [cid], "2026-01-01T11:00:00Z", "2026-01-01T14:00:00Z"
        )
        assert result[cid][0]['icon'] == "http://x/show-a.png"
    finally:
        conn.close()


def test_list_programmes_icon_none_when_not_set(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        cid = _channel(conn, pid, "a")
        conn.execute("UPDATE channel SET epg_channel_id = 'x1' WHERE id = ?", (cid,))
        eid = _epg_source(conn, pid)
        _programme(conn, eid, "x1", "2026-01-01T12:00:00Z", "2026-01-01T13:00:00Z", "Show A")
        result = channels.list_programmes(
            conn, [cid], "2026-01-01T11:00:00Z", "2026-01-01T14:00:00Z"
        )
        assert result[cid][0]['icon'] is None
    finally:
        conn.close()


def test_next_programme_starts_returns_earliest_at_or_after(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        cid = _channel(conn, pid, "a")
        conn.execute("UPDATE channel SET epg_channel_id = 'x1' WHERE id = ?", (cid,))
        eid = _epg_source(conn, pid)
        _programme(conn, eid, "x1", "2026-01-01T18:00:00Z", "2026-01-01T19:00:00Z", "Later Show")
        _programme(conn, eid, "x1", "2026-01-02T09:00:00Z", "2026-01-02T10:00:00Z", "Even Later Show")
        result = channels.next_programme_starts(conn, [cid], "2026-01-01T15:00:00Z")
        assert result[cid] == {'start': "2026-01-01T18:00:00Z", 'title': "Later Show"}
    finally:
        conn.close()


def test_next_programme_starts_ignores_programme_before_after(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        cid = _channel(conn, pid, "a")
        conn.execute("UPDATE channel SET epg_channel_id = 'x1' WHERE id = ?", (cid,))
        eid = _epg_source(conn, pid)
        _programme(conn, eid, "x1", "2026-01-01T10:00:00Z", "2026-01-01T11:00:00Z", "Too Early")
        result = channels.next_programme_starts(conn, [cid], "2026-01-01T15:00:00Z")
        assert result[cid] is None
    finally:
        conn.close()


def test_next_programme_starts_none_for_channel_without_epg_match(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        cid = _channel(conn, pid, "a")
        result = channels.next_programme_starts(conn, [cid], "2026-01-01T15:00:00Z")
        assert result[cid] is None
    finally:
        conn.close()


def test_available_channel_key_includes_hidden_but_not_stale_disabled_or_deleted(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        hidden = _channel(conn, pid, "h")
        _override(conn, pid, "h", hidden=1)
        stale = _channel(conn, pid, "s", stale_since="2026-11-01T00:00:00Z")
        off = _channel(conn, _provider(conn, name="Off", enabled=0), "o")
        gone = _channel(conn, _provider(conn, name="Gone", deleted_at="2026-11-01"), "g")

        assert channels.available_channel_key(conn, hidden) == (pid, "h")
        assert channels.available_channel_key(conn, str(hidden)) == (pid, "h")
        for channel_id in (stale, off, gone, 9999, None, "x"):
            assert channels.available_channel_key(conn, channel_id) is None
    finally:
        conn.close()


def test_programme_queries_split_long_id_lists_under_sqlite_variable_limit(tmp_path, monkeypatch):
    # Old SQLite builds allow 999 bound variables; a 40k-channel Provider
    # passes every channel id. Each statement must stay under the limit and
    # the results must still cover every id.
    conn = db.open_db(str(tmp_path / 'k.db'))
    try:
        conn.execute("INSERT INTO provider (id, kind, name, enabled, sort_order, m3u_url) "
                     "VALUES (1, 'm3u', 'P', 1, 0, 'http://x')")
        conn.execute("INSERT INTO epg_source (id, provider_id, url) VALUES (1, 1, 'http://e')")
        count = 2000
        for i in range(count):
            conn.execute(
                "INSERT INTO channel (id, provider_id, channel_key, name, normalised_name, "
                "stream_url, position, epg_channel_id) VALUES (?, 1, ?, ?, ?, 'http://s', ?, ?)",
                (i + 1, 'k%d' % i, 'C%d' % i, 'c%d' % i, i, 'x%d' % i))
            conn.execute(
                "INSERT INTO programme (epg_source_id, xmltv_channel_id, start, end, title) "
                "VALUES (1, ?, '2026-01-01T10:00:00Z', '2026-01-01T11:00:00Z', ?)",
                ('x%d' % i, 'T%d' % i))
        ids = list(range(1, count + 1))
        conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 999)

        programmes = channels.list_programmes(
            conn, ids, '2026-01-01T09:00:00Z', '2026-01-01T12:00:00Z')
        upcoming = channels.next_programme_starts(conn, ids, '2026-01-01T00:00:00Z')

        assert all(programmes[i] and programmes[i][0]['title'] == 'T%d' % (i - 1) for i in ids)
        assert all(upcoming[i]['title'] == 'T%d' % (i - 1) for i in ids)
    finally:
        conn.close()


# -- Hidden Group (CONTEXT.md, issue #105) ---------------------------------
def test_hidden_group_drops_its_channels_but_not_its_favourites(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        sports = _group(conn, pid, name="Sports", sort_order=0)
        news = _group(conn, pid, name="News", sort_order=1)
        _channel(conn, pid, "s1", name="S1", group_id=sports, position=0)
        _channel(conn, pid, "s2", name="S2", group_id=sports, position=1)
        _channel(conn, pid, "n1", name="N1", group_id=news, position=2)
        _override(conn, pid, "s2", favourite=1, favourite_order=0)

        channels.set_group_hidden(conn, pid, "Sports", True)

        assert [group['name'] for group in channels.list_groups(conn)] == ["News"]
        assert [row['name'] for row in channels.list_channels(conn)] == ["N1"]
        assert channels.list_channels(conn, group_id=sports) == []
        assert [row['name'] for row in channels.list_channels(conn, favourites=True)] == ["S2"]
    finally:
        conn.close()


def test_list_groups_include_hidden_reports_flag_and_channel_count(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        sports = _group(conn, pid, name="Sports", sort_order=0)
        news = _group(conn, pid, name="News", sort_order=1)
        _channel(conn, pid, "s1", group_id=sports)
        _channel(conn, pid, "s2", group_id=sports,
                 stale_since="2026-01-01T00:00:00Z")
        _channel(conn, pid, "n1", group_id=news)

        channels.set_group_hidden(conn, pid, "Sports", True)

        rows = channels.list_groups(conn, include_hidden=True)
        assert [(row['name'], row['hidden'], row['channel_count']) for row in rows] == [
            ("Sports", True, 1), ("News", False, 1),
        ]
        assert channels.list_groups(conn) == [
            {'id': news, 'provider_id': pid, 'name': "News"},
        ]
    finally:
        conn.close()


def test_set_all_groups_hidden_toggles_all_then_only_one_provider(tmp_path):
    conn = _conn(tmp_path)
    try:
        pa = _provider(conn, name="A", sort_order=0)
        pb = _provider(conn, name="B", sort_order=1)
        pd = _provider(conn, name="D", enabled=0, sort_order=2)
        ga = _group(conn, pa, name="A1")
        gb = _group(conn, pb, name="B1")
        gd = _group(conn, pd, name="D1")
        for provider_id, group_id, key in ((pa, ga, "a"), (pb, gb, "b"), (pd, gd, "d")):
            _channel(conn, provider_id, key, group_id=group_id)

        channels.set_all_groups_hidden(conn, True)
        assert [row['hidden'] for row in channels.list_groups(conn, include_hidden=True)] == [
            True, True,
        ]
        assert channels.list_groups(conn) == []
        # A disabled Provider's Groups are left alone.
        assert conn.execute(
            "SELECT 1 FROM group_override WHERE provider_id = ? AND hidden = 1", (pd,)
        ).fetchone() is None

        channels.set_all_groups_hidden(conn, False)
        assert [row['hidden'] for row in channels.list_groups(conn, include_hidden=True)] == [
            False, False,
        ]

        channels.set_all_groups_hidden(conn, True, provider_id=pa)
        assert [(row['name'], row['hidden'])
                for row in channels.list_groups(conn, include_hidden=True)] == [
            ("A1", True), ("B1", False),
        ]
    finally:
        conn.close()


# -- Group lookups use the v8 index (issue #105) ----------------------------
def _statement_plans(conn, call):
    """Every EXPLAIN QUERY PLAN detail line for the SQL `call` runs."""
    statements = []
    conn.set_trace_callback(statements.append)
    try:
        call()
    finally:
        conn.set_trace_callback(None)
    return [
        row[3]
        for sql in statements
        for row in conn.execute("EXPLAIN QUERY PLAN " + sql)
    ]


def test_group_queries_search_channel_with_the_group_index(tmp_path):
    conn = _conn(tmp_path)
    try:
        pid = _provider(conn)
        group = _group(conn, pid)
        _channel(conn, pid, "a", group_id=group)
        _channel(conn, pid, "b", group_id=group,
                 stale_since="2026-01-01T00:00:00Z")

        queries = [
            ("list_groups", lambda: channels.list_groups(conn)),
            ("list_groups include_hidden",
             lambda: channels.list_groups(conn, include_hidden=True)),
            ("list_channels group_id",
             lambda: channels.list_channels(conn, group_id=group)),
        ]
        for name, call in queries:
            plan = _statement_plans(conn, call)
            assert any(
                "SEARCH c USING" in line and "idx_channel_group_stale" in line
                for line in plan
            ), (name, plan)
            assert not any("SCAN c" in line for line in plan), (name, plan)
    finally:
        conn.close()
