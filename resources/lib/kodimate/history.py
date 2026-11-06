# -*- coding: utf-8 -*-
"""Recent: the Channels whose Playback Sessions most recently reached
Playing (CONTEXT.md "Recent", docs/spec/kodimate-widgets.md).

One `channel_history` row per Channel, keyed by (provider_id, channel_key)
like Overrides so it survives Refresh. The script writes it (ADR 0003: the
UI process writes user state); the plugin only reads it.
"""
from . import channels, db

MAX_ROWS = 50

# Newest first. A replaced row gets a new rowid, so rowid breaks ties
# between two plays within the same second.
_ORDER = "last_played_at DESC, rowid DESC"


def record_played(conn, provider_id, channel_key, played_at):
    """Mark the Channel as played at `played_at` (ISO 'YYYY-MM-DDTHH:MM:SSZ',
    UTC) and trim the table to the newest MAX_ROWS rows, in one transaction."""
    def _do(conn):
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                "INSERT OR REPLACE INTO channel_history (provider_id, channel_key, last_played_at) "
                "VALUES (?, ?, ?)",
                (provider_id, channel_key, played_at),
            )
            conn.execute(
                "DELETE FROM channel_history WHERE rowid NOT IN ("
                "SELECT rowid FROM channel_history ORDER BY " + _ORDER + " LIMIT ?)",
                (MAX_ROWS,),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise

    return db.execute_with_retry(conn, _do)


def _table_exists(conn):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'channel_history'"
    ).fetchone() is not None


def recent_keys(conn):
    """[(provider_id, channel_key)] newest first; [] when the database has
    not been migrated to a schema with channel_history yet (the plugin's
    read-only connection never migrates)."""
    if not _table_exists(conn):
        return []
    rows = conn.execute(
        "SELECT provider_id, channel_key FROM channel_history ORDER BY " + _ORDER
    ).fetchall()
    return [(row[0], row[1]) for row in rows]


def recent_channels(conn, limit=20):
    """channels.list_channels() rows of the Recent Channels, newest first, at
    most `limit`. Hidden, Stale, Disabled and Deleted are left out (like the
    Guide) before the limit applies."""
    keys = recent_keys(conn)
    if not keys:
        return []
    listable = {(row['provider_id'], row['channel_key']): row for row in channels.list_channels(conn)}
    rows = [listable[key] for key in keys if key in listable]
    return rows[:limit]
