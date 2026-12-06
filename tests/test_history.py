import sqlite3

from kodimate import channels, db, history


def _conn(tmp_path):
    return db.open_db(str(tmp_path / 'kodimate.db'))


def _provider(conn, enabled=1, deleted_at=None):
    return conn.execute(
        "INSERT INTO provider (kind, name, enabled, deleted_at, sort_order) VALUES ('m3u', 'P', ?, ?, 0)",
        (enabled, deleted_at)).lastrowid


def _channel(conn, pid, key, position=0, stale_since=None):
    return conn.execute(
        "INSERT INTO channel (provider_id, channel_key, name, normalised_name, stream_url, position, "
        "stale_since) VALUES (?, ?, ?, ?, 'http://x', ?, ?)",
        (pid, key, key.upper(), key, position, stale_since)).lastrowid


def _at(minute):
    return '2026-11-06T10:{0:02d}:00Z'.format(minute)


# -- migration -----------------------------------------------------------------

def test_new_database_has_channel_history(tmp_path):
    conn = _conn(tmp_path)
    columns = [row[1] for row in conn.execute("PRAGMA table_info(channel_history)").fetchall()]
    assert columns == ['provider_id', 'channel_key', 'last_played_at']


def test_v5_database_gains_channel_history_and_keeps_its_data(tmp_path):
    path = str(tmp_path / 'kodimate.db')
    conn = db.open_db(path)
    pid = _provider(conn)
    conn.execute("INSERT INTO channel_override (provider_id, channel_key, favourite) VALUES (?, 'a', 1)",
                 (pid,))
    conn.execute("DROP TABLE channel_history")
    conn.execute("UPDATE meta SET value = '5' WHERE key = 'schema_version'")
    conn.close()

    conn = db.open_db(path)

    assert conn.execute("SELECT COUNT(*) FROM channel_history").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM channel_override").fetchone()[0] == 1
    assert conn.execute(
        "SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0] == str(db.SCHEMA_VERSION)


def test_read_only_connection_to_an_unmigrated_database_reads_no_recent(tmp_path):
    path = str(tmp_path / 'kodimate.db')
    conn = db.open_db(path)
    pid = _provider(conn)
    _channel(conn, pid, 'a')
    conn.execute("DROP TABLE channel_history")
    conn.execute("UPDATE meta SET value = '5' WHERE key = 'schema_version'")
    conn.close()

    reader = db.open_db_read_only(path)
    try:
        assert history.recent_keys(reader) == []
        assert history.recent_channels(reader) == []
        # Still unmigrated: the reader never creates the table.
        assert reader.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE name = 'channel_history'").fetchone()[0] == 0
    finally:
        reader.close()


# -- writes and the cap --------------------------------------------------------

def test_record_played_keeps_one_row_per_channel_newest_first(tmp_path):
    conn = _conn(tmp_path)
    history.record_played(conn, 1, 'a', _at(0))
    history.record_played(conn, 1, 'b', _at(1))
    history.record_played(conn, 1, 'a', _at(2))

    assert history.recent_keys(conn) == [(1, 'a'), (1, 'b')]
    assert conn.execute(
        "SELECT last_played_at FROM channel_history WHERE channel_key = 'a'").fetchone()[0] == _at(2)


def test_plays_within_the_same_second_order_by_the_later_write(tmp_path):
    conn = _conn(tmp_path)
    history.record_played(conn, 1, 'a', _at(0))
    history.record_played(conn, 1, 'b', _at(0))
    history.record_played(conn, 1, 'a', _at(0))

    assert history.recent_keys(conn) == [(1, 'a'), (1, 'b')]


def test_history_is_capped_at_the_newest_fifty(tmp_path):
    conn = _conn(tmp_path)
    for n in range(history.MAX_ROWS + 5):
        history.record_played(conn, 1, 'k{0}'.format(n), '2026-11-06T10:00:{0:02d}Z'.format(n))

    keys = history.recent_keys(conn)
    assert len(keys) == history.MAX_ROWS
    assert keys[0] == (1, 'k54')
    assert keys[-1] == (1, 'k5')


def test_record_played_retries_while_the_database_is_locked(tmp_path, monkeypatch):
    conn = _conn(tmp_path)
    monkeypatch.setattr(db, '_RETRY_SLEEP_SECONDS', 0)
    real_execute = conn.execute
    failures = []

    class Flaky(object):
        def execute(self, sql, *args):
            if sql.startswith('BEGIN') and not failures:
                failures.append(sql)
                raise sqlite3.OperationalError('database is locked')
            return real_execute(sql, *args)

    history.record_played(Flaky(), 1, 'a', _at(0))

    assert failures == ['BEGIN IMMEDIATE']
    assert history.recent_keys(conn) == [(1, 'a')]


# -- listing -------------------------------------------------------------------

def test_recent_channels_exclude_hidden_stale_disabled_and_deleted(tmp_path):
    conn = _conn(tmp_path)
    pid = _provider(conn)
    off = _provider(conn, enabled=0)
    gone = _provider(conn, deleted_at='2026-11-01T00:00:00Z')
    for key in ('ok', 'hidden', 'older'):
        _channel(conn, pid, key)
    _channel(conn, pid, 'stale', stale_since='2026-11-05T00:00:00Z')
    _channel(conn, off, 'off')
    _channel(conn, gone, 'gone')
    conn.execute("INSERT INTO channel_override (provider_id, channel_key, hidden) VALUES (?, 'hidden', 1)",
                 (pid,))
    history.record_played(conn, pid, 'older', _at(0))
    history.record_played(conn, pid, 'ok', _at(1))
    history.record_played(conn, pid, 'hidden', _at(2))
    history.record_played(conn, pid, 'stale', _at(3))
    history.record_played(conn, off, 'off', _at(4))
    history.record_played(conn, gone, 'gone', _at(5))
    history.record_played(conn, pid, 'purged', _at(6))  # no channel row any more

    assert [row['channel_key'] for row in history.recent_channels(conn)] == ['ok', 'older']


def test_recent_channels_apply_the_limit_after_exclusions(tmp_path):
    conn = _conn(tmp_path)
    pid = _provider(conn)
    for n in range(25):
        _channel(conn, pid, 'k{0}'.format(n), position=n)
        history.record_played(conn, pid, 'k{0}'.format(n), '2026-11-06T10:00:{0:02d}Z'.format(n))
    conn.execute("INSERT INTO channel_override (provider_id, channel_key, hidden) VALUES (?, 'k24', 1)",
                 (pid,))

    rows = history.recent_channels(conn, limit=20)

    assert [row['channel_key'] for row in rows] == ['k{0}'.format(n) for n in range(23, 3, -1)]


def test_recent_leaves_out_channels_in_a_hidden_group(tmp_path):
    conn = _conn(tmp_path)
    pid = _provider(conn)
    gid = conn.execute(
        "INSERT INTO channel_group (provider_id, name, sort_order) VALUES (?, 'Sports', 0)",
        (pid,),
    ).lastrowid
    a = _channel(conn, pid, "a")
    _channel(conn, pid, "b", position=1)
    conn.execute("UPDATE channel SET group_id = ? WHERE id = ?", (gid, a))
    history.record_played(conn, pid, "a", _at(1))
    history.record_played(conn, pid, "b", _at(2))
    assert [row['channel_key'] for row in history.recent_channels(conn)] == ['b', 'a']

    channels.set_group_hidden(conn, pid, "Sports", True)

    assert [row['channel_key'] for row in history.recent_channels(conn)] == ['b']
