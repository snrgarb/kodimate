# -*- coding: utf-8 -*-
import pytest

from kodimate import autoplay, channels, db, playback


def _conn(tmp_path):
    return db.open_db(str(tmp_path / "kodimate.db"))


def _provider(conn, name="P1", enabled=1, deleted_at=None, sort_order=0):
    cursor = conn.execute(
        "INSERT INTO provider (kind, name, enabled, deleted_at, sort_order) "
        "VALUES ('m3u', ?, ?, ?, ?)",
        (name, enabled, deleted_at, sort_order),
    )
    return cursor.lastrowid


def _channel(conn, provider_id, channel_key, name="Chan", position=0, stale_since=None):
    conn.execute(
        "INSERT INTO channel (provider_id, channel_key, name, normalised_name, stream_url, "
        "position, stale_since) VALUES (?, ?, ?, ?, 'http://x', ?, ?)",
        (provider_id, channel_key, name, name.lower(), position, stale_since),
    )


def _override(conn, provider_id, channel_key, hidden=0):
    conn.execute(
        "INSERT INTO channel_override (provider_id, channel_key, hidden) VALUES (?, ?, ?)",
        (provider_id, channel_key, hidden),
    )


def test_resolve_returns_remembered_listable_channel(tmp_path):
    conn = _conn(tmp_path)
    pid = _provider(conn)
    _channel(conn, pid, "a", position=0)
    _channel(conn, pid, "b", position=1)
    autoplay.remember_last_channel(conn, pid, "b")

    assert autoplay.resolve_autoplay_channel(conn) == (pid, "b")


def test_resolve_falls_back_when_remembered_channel_is_stale(tmp_path):
    conn = _conn(tmp_path)
    pid = _provider(conn)
    _channel(conn, pid, "a", position=0)
    _channel(conn, pid, "b", position=1, stale_since="2024-01-01T00:00:00Z")
    autoplay.remember_last_channel(conn, pid, "b")

    assert autoplay.resolve_autoplay_channel(conn) == (pid, "a")


def test_resolve_falls_back_when_remembered_channel_is_hidden(tmp_path):
    conn = _conn(tmp_path)
    pid = _provider(conn)
    _channel(conn, pid, "a", position=0)
    _channel(conn, pid, "b", position=1)
    _override(conn, pid, "b", hidden=1)
    autoplay.remember_last_channel(conn, pid, "b")

    assert autoplay.resolve_autoplay_channel(conn) == (pid, "a")


def test_resolve_falls_back_when_remembered_provider_disabled(tmp_path):
    conn = _conn(tmp_path)
    pid = _provider(conn)
    _channel(conn, pid, "a", position=0)
    pid2 = _provider(conn, name="P2", enabled=0)
    _channel(conn, pid2, "b", position=0)
    autoplay.remember_last_channel(conn, pid2, "b")

    assert autoplay.resolve_autoplay_channel(conn) == (pid, "a")


def test_resolve_falls_back_when_remembered_provider_deleted(tmp_path):
    conn = _conn(tmp_path)
    pid = _provider(conn)
    _channel(conn, pid, "a", position=0)
    pid2 = _provider(conn, name="P2", deleted_at="2024-01-01T00:00:00Z")
    _channel(conn, pid2, "b", position=0)
    autoplay.remember_last_channel(conn, pid2, "b")

    assert autoplay.resolve_autoplay_channel(conn) == (pid, "a")


def test_resolve_uses_first_listable_when_nothing_remembered(tmp_path):
    conn = _conn(tmp_path)
    pid = _provider(conn)
    _channel(conn, pid, "a", position=0)
    _channel(conn, pid, "b", position=1)

    assert autoplay.resolve_autoplay_channel(conn) == (pid, "a")


def test_resolve_returns_none_when_no_listable_channels(tmp_path):
    conn = _conn(tmp_path)
    pid = _provider(conn)
    _channel(conn, pid, "a", position=0, stale_since="2024-01-01T00:00:00Z")

    assert autoplay.resolve_autoplay_channel(conn) is None


def test_startup_snapshot_matches_resolved_channel(tmp_path):
    conn = _conn(tmp_path)
    pid = _provider(conn)
    _channel(conn, pid, "a", position=0)

    snapshot = autoplay.startup_snapshot(conn)

    assert snapshot['channel_key'] == 'a'
    assert snapshot['provider_id'] == pid


def test_startup_snapshot_none_when_nothing_listable(tmp_path):
    conn = _conn(tmp_path)
    pid = _provider(conn)
    _channel(conn, pid, "a", position=0, stale_since="2024-01-01T00:00:00Z")

    assert autoplay.startup_snapshot(conn) is None


def test_last_channel_id_returns_remembered_channel_row_id(tmp_path):
    conn = _conn(tmp_path)
    pid = _provider(conn)
    _channel(conn, pid, "a", position=0)
    _channel(conn, pid, "b", position=1)
    autoplay.remember_last_channel(conn, pid, "b")

    row_id = conn.execute(
        "SELECT id FROM channel WHERE provider_id = ? AND channel_key = 'b'", (pid,)
    ).fetchone()[0]
    assert autoplay.last_channel_id(conn) == row_id


def test_last_channel_id_falls_back_to_first_row_when_remembered_not_listable(tmp_path):
    conn = _conn(tmp_path)
    pid = _provider(conn)
    _channel(conn, pid, "a", position=0)
    _channel(conn, pid, "b", position=1, stale_since="2024-01-01T00:00:00Z")
    autoplay.remember_last_channel(conn, pid, "b")

    row_id = conn.execute(
        "SELECT id FROM channel WHERE provider_id = ? AND channel_key = 'a'", (pid,)
    ).fetchone()[0]
    assert autoplay.last_channel_id(conn) == row_id


def test_last_channel_id_none_when_nothing_listable(tmp_path):
    conn = _conn(tmp_path)
    pid = _provider(conn)
    _channel(conn, pid, "a", position=0, stale_since="2024-01-01T00:00:00Z")

    assert autoplay.last_channel_id(conn) is None


# -- fallback is the first row list_channels() returns (issue #103, GO-01) --

@pytest.mark.parametrize('case, expected', (
    ('nothing_remembered', 'a'),
    ('stale_first', 'b'),
    ('hidden_first', 'b'),
    ('disabled_first_provider', 'b'),
    ('two_providers_sort_order', 'b'),
))
def test_autoplay_fallback_is_the_first_listed_channel(tmp_path, case, expected):
    conn = _conn(tmp_path)
    try:
        if case == 'nothing_remembered':
            pid = _provider(conn)
            _channel(conn, pid, "a", position=0)
            _channel(conn, pid, "b", position=1)
        elif case == 'stale_first':
            pid = _provider(conn)
            _channel(conn, pid, "a", position=0, stale_since="2024-01-01T00:00:00Z")
            _channel(conn, pid, "b", position=1)
        elif case == 'hidden_first':
            pid = _provider(conn)
            _channel(conn, pid, "a", position=0)
            _channel(conn, pid, "b", position=1)
            _override(conn, pid, "a", hidden=1)
        elif case == 'disabled_first_provider':
            disabled = _provider(conn, name="P0", enabled=0, sort_order=0)
            pid = _provider(conn, name="P1", sort_order=1)
            _channel(conn, disabled, "a", position=0)
            _channel(conn, pid, "b", position=0)
        elif case == 'two_providers_sort_order':
            late = _provider(conn, name="P9", sort_order=9)
            pid = _provider(conn, name="P1", sort_order=1)
            _channel(conn, late, "a", position=0)
            _channel(conn, pid, "b", position=0)

        first = channels.list_channels(conn)[0]
        assert first['channel_key'] == expected
        assert autoplay.resolve_autoplay_channel(conn) == (
            first['provider_id'], first['channel_key'],
        )
    finally:
        conn.close()


def test_fallback_skips_channels_in_a_hidden_group(tmp_path):
    conn = _conn(tmp_path)
    pid = _provider(conn)
    gid = conn.execute(
        "INSERT INTO channel_group (provider_id, name, sort_order) VALUES (?, 'Sports', 0)",
        (pid,),
    ).lastrowid
    _channel(conn, pid, "a", position=0)
    _channel(conn, pid, "b", position=1)
    conn.execute(
        "UPDATE channel SET group_id = ? WHERE provider_id = ? AND channel_key = 'a'",
        (gid, pid),
    )
    channels.set_group_hidden(conn, pid, "Sports", True)

    assert autoplay.resolve_autoplay_channel(conn) == (pid, "b")


def test_remembered_channel_in_a_hidden_group_still_autoplays(tmp_path):
    conn = _conn(tmp_path)
    pid = _provider(conn)
    gid = conn.execute(
        "INSERT INTO channel_group (provider_id, name, sort_order) VALUES (?, 'Sports', 0)",
        (pid,),
    ).lastrowid
    _channel(conn, pid, "a", position=0)
    _channel(conn, pid, "b", position=1)
    conn.execute(
        "UPDATE channel SET group_id = ? WHERE provider_id = ? AND channel_key = 'b'",
        (gid, pid),
    )
    channels.set_group_hidden(conn, pid, "Sports", True)
    autoplay.remember_last_channel(conn, pid, "b")

    assert autoplay.resolve_autoplay_channel(conn) == (pid, "b")


def test_play_request_for_a_channel_in_a_hidden_group_still_plays(tmp_path):
    conn = _conn(tmp_path)
    pid = _provider(conn)
    gid = conn.execute(
        "INSERT INTO channel_group (provider_id, name, sort_order) VALUES (?, 'Sports', 0)",
        (pid,),
    ).lastrowid
    cid = conn.execute(
        "INSERT INTO channel (provider_id, channel_key, name, normalised_name, stream_url, "
        "group_id, position) VALUES (?, 'a', 'Alpha', 'alpha', 'http://x/a', ?, 0)",
        (pid, gid),
    ).lastrowid
    channels.set_group_hidden(conn, pid, "Sports", True)

    key = channels.available_channel_key(conn, cid)
    assert key == (pid, "a")
    assert playback.load_snapshot(conn, *key)['channel_key'] == "a"
