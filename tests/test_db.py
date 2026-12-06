from kodimate import db

EXPECTED_TABLES = {
    'provider', 'epg_source', 'epg_channel', 'channel_group',
    'channel', 'channel_override', 'group_override', 'programme', 'meta',
}


def _tables(conn):
    return {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    )}


def _indexes(conn):
    return {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='index'"
    )}


def test_open_db_creates_v1_schema(tmp_path):
    conn = db.open_db(str(tmp_path / "kodimate.db"))
    try:
        assert EXPECTED_TABLES <= _tables(conn)
        version = conn.execute(
            "SELECT value FROM meta WHERE key='schema_version'"
        ).fetchone()[0]
        assert version == str(db.SCHEMA_VERSION)
    finally:
        conn.close()


def test_open_db_sets_pragmas(tmp_path):
    conn = db.open_db(str(tmp_path / "kodimate.db"))
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == 'wal'
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 1
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    finally:
        conn.close()


def test_v1_db_migrates_and_gains_allowed_output_formats_column(tmp_path):
    path = str(tmp_path / "kodimate.db")
    import sqlite3
    conn = sqlite3.connect(path)
    conn.execute(
        """CREATE TABLE provider (
            id INTEGER PRIMARY KEY,
            kind TEXT NOT NULL,
            name TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1
        )"""
    )
    conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("INSERT INTO meta (key, value) VALUES ('schema_version', '1')")
    conn.commit()
    conn.close()

    conn = db.open_db(path)
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(provider)").fetchall()}
        assert 'allowed_output_formats' in columns
        version = conn.execute(
            "SELECT value FROM meta WHERE key='schema_version'"
        ).fetchone()[0]
        assert version == str(db.SCHEMA_VERSION)
    finally:
        conn.close()


def test_v1_db_migrates_and_gains_server_timezone_column(tmp_path):
    path = str(tmp_path / "kodimate.db")
    import sqlite3
    conn = sqlite3.connect(path)
    conn.execute(
        """CREATE TABLE provider (
            id INTEGER PRIMARY KEY,
            kind TEXT NOT NULL,
            name TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1
        )"""
    )
    conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("INSERT INTO meta (key, value) VALUES ('schema_version', '1')")
    conn.commit()
    conn.close()

    conn = db.open_db(path)
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(provider)").fetchall()}
        assert 'server_timezone' in columns
    finally:
        conn.close()


def test_v6_db_migrates_to_v8_adding_group_override(tmp_path):
    path = str(tmp_path / "kodimate.db")
    conn = db.open_db(path)
    try:
        conn.execute("DROP TABLE group_override")
        conn.execute("UPDATE meta SET value = '6' WHERE key = 'schema_version'")
        conn.execute("INSERT INTO provider (id, kind, name) VALUES (1, 'm3u', 'P1')")
        conn.execute(
            "INSERT INTO channel_group (id, provider_id, name, sort_order) VALUES (1, 1, 'Sports', 0)"
        )
        conn.execute(
            "INSERT INTO channel (id, provider_id, channel_key, name, normalised_name, "
            "stream_url, group_id, position) VALUES (1, 1, 'a', 'Alpha', 'alpha', 'http://x', 1, 0)"
        )
        conn.execute(
            "INSERT INTO channel_override (provider_id, channel_key, hidden) VALUES (1, 'a', 1)"
        )
        conn.execute(
            "INSERT INTO channel_history (provider_id, channel_key, last_played_at) "
            "VALUES (1, 'a', '2026-01-01T00:00:00Z')"
        )
    finally:
        conn.close()

    conn = db.open_db(path)
    try:
        assert 'group_override' in _tables(conn)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(group_override)")}
        assert columns == {'provider_id', 'name', 'hidden'}
        assert conn.execute(
            "SELECT value FROM meta WHERE key = 'schema_version'"
        ).fetchone()[0] == str(db.SCHEMA_VERSION)
        assert conn.execute("SELECT COUNT(*) FROM channel_override").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM channel_history").fetchone()[0] == 1
        assert conn.execute("SELECT name FROM channel_group WHERE id = 1").fetchone()[0] == 'Sports'
        assert conn.execute("SELECT name FROM channel WHERE id = 1").fetchone()[0] == 'Alpha'

        # Migrating again is a no-op: same version, same data.
        db.migrate(conn)
        assert conn.execute(
            "SELECT value FROM meta WHERE key = 'schema_version'"
        ).fetchone()[0] == str(db.SCHEMA_VERSION)
        assert conn.execute("SELECT COUNT(*) FROM group_override").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM channel").fetchone()[0] == 1
    finally:
        conn.close()


def test_v7_db_migrates_to_v8_adding_channel_group_index(tmp_path):
    path = str(tmp_path / "kodimate.db")
    conn = db.open_db(path)
    try:
        conn.execute("DROP INDEX idx_channel_group_stale")
        conn.execute("UPDATE meta SET value = '7' WHERE key = 'schema_version'")
        conn.execute("INSERT INTO provider (id, kind, name) VALUES (1, 'm3u', 'P1')")
        conn.execute(
            "INSERT INTO channel_group (id, provider_id, name, sort_order) VALUES (1, 1, 'Sports', 0)"
        )
        conn.execute(
            "INSERT INTO channel (id, provider_id, channel_key, name, normalised_name, "
            "stream_url, group_id, position) VALUES (1, 1, 'a', 'Alpha', 'alpha', 'http://x', 1, 0)"
        )
    finally:
        conn.close()

    conn = db.open_db(path)
    try:
        assert 'idx_channel_group_stale' in _indexes(conn)
        assert conn.execute(
            "SELECT value FROM meta WHERE key = 'schema_version'"
        ).fetchone()[0] == '8'
        assert conn.execute("SELECT name FROM channel_group WHERE id = 1").fetchone()[0] == 'Sports'
        assert conn.execute("SELECT name FROM channel WHERE id = 1").fetchone()[0] == 'Alpha'

        # Migrating again is a no-op: same version, same data, index kept.
        db.migrate(conn)
        assert conn.execute(
            "SELECT value FROM meta WHERE key = 'schema_version'"
        ).fetchone()[0] == '8'
        assert conn.execute(
            "SELECT COUNT(*) FROM sqlite_master "
            "WHERE type = 'index' AND name = 'idx_channel_group_stale'"
        ).fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM channel").fetchone()[0] == 1
    finally:
        conn.close()


def test_open_db_second_open_is_a_no_op(tmp_path):
    path = str(tmp_path / "kodimate.db")

    conn1 = db.open_db(path)
    tables1 = _tables(conn1)
    version1 = conn1.execute(
        "SELECT value FROM meta WHERE key='schema_version'"
    ).fetchone()[0]
    conn1.close()

    conn2 = db.open_db(path)
    tables2 = _tables(conn2)
    version2 = conn2.execute(
        "SELECT value FROM meta WHERE key='schema_version'"
    ).fetchone()[0]
    conn2.close()

    assert tables1 == tables2
    assert version1 == version2
