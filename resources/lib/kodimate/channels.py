# -*- coding: utf-8 -*-
"""Pure-SQL queries for the Channel List window (issue #19)."""
from . import db, urls

_BASE_JOIN = """
    FROM channel c
    JOIN provider p ON p.id = c.provider_id
    LEFT JOIN channel_override o
        ON o.provider_id = c.provider_id AND o.channel_key = c.channel_key
    WHERE c.stale_since IS NULL
    AND p.enabled = 1 AND p.deleted_at IS NULL
"""

# A Channel whose Group is a Hidden Group (CONTEXT.md). One NOT EXISTS with
# one join, so the cost stays flat for a Provider with tens of thousands of
# Channels. Favourites is exempt (see list_channels).
_NOT_HIDDEN_GROUP = """
    NOT EXISTS (
        SELECT 1 FROM channel_group g
        JOIN group_override go
            ON go.provider_id = g.provider_id AND go.name = g.name
        WHERE g.id = c.group_id AND go.hidden = 1
    )
"""


def list_groups(conn, include_hidden=False):
    """Groups with at least one non-Stale Channel, in Groups-list order.
    Hidden Groups are left out unless `include_hidden` (the Manage Groups
    screen); those rows also carry 'hidden' and 'channel_count', all in one
    query. See CONTEXT.md "Hidden Group"."""
    if not include_hidden:
        rows = conn.execute(
            """
            SELECT g.id, g.provider_id, g.name
            FROM channel_group g
            JOIN provider p ON p.id = g.provider_id
            WHERE p.enabled = 1 AND p.deleted_at IS NULL
            AND EXISTS (
                SELECT 1 FROM channel c
                WHERE c.group_id = g.id AND c.stale_since IS NULL
            )
            AND NOT EXISTS (
                SELECT 1 FROM group_override go
                WHERE go.provider_id = g.provider_id AND go.name = g.name
                AND go.hidden = 1
            )
            ORDER BY p.sort_order, p.id, g.sort_order, g.id
            """
        ).fetchall()
        return [{'id': row[0], 'provider_id': row[1], 'name': row[2]} for row in rows]

    rows = conn.execute(
        """
        SELECT g.id, g.provider_id, g.name, COALESCE(go.hidden, 0), COUNT(c.id)
        FROM channel_group g
        JOIN provider p ON p.id = g.provider_id
        LEFT JOIN group_override go
            ON go.provider_id = g.provider_id AND go.name = g.name
        LEFT JOIN channel c
            ON c.group_id = g.id AND c.stale_since IS NULL
        WHERE p.enabled = 1 AND p.deleted_at IS NULL
        GROUP BY g.id
        HAVING COUNT(c.id) > 0
        ORDER BY p.sort_order, p.id, g.sort_order, g.id
        """
    ).fetchall()
    return [
        {'id': row[0], 'provider_id': row[1], 'name': row[2],
         'hidden': bool(row[3]), 'channel_count': row[4]}
        for row in rows
    ]


def providers_with_hidden_groups(conn):
    """Ids of Providers with at least one Hidden Group (CONTEXT.md), so a
    Groups list can drop a Provider header with no shown Groups."""
    rows = conn.execute(
        """
        SELECT DISTINCT go.provider_id
        FROM group_override go
        JOIN channel_group g
            ON g.provider_id = go.provider_id AND g.name = go.name
        WHERE go.hidden = 1
        """
    ).fetchall()
    return {row[0] for row in rows}


def _catchup_supported(row):
    """Whether the M3U Channel in raw list_channels() `row` can produce a
    Catch-up URL. Non-M3U Providers always can."""
    return True if row[9] != 'm3u' else urls.m3u_catchup_supported(
        {'stream_url': row[10], 'catchup_mode': row[11], 'catchup_source': row[12]}
    )


class _ChannelRow(dict):
    """A list_channels() row whose 'catchup_supported' is filled in on the
    first read, not up front: computing it parses the Channel's stream URL,
    and a row with no Effective Catch-up Window (catchup_days null or 0)
    never needs it -- catchup.effective_window_days() returns None for it
    whatever `url_supported` is (issue #103).

    Until it is read, 'catchup_supported' is absent from the mapping: not in
    `'catchup_supported' in row`, row.keys()/items(), dict(row), `**row`, or
    `==` against a row that has it. Readers must use row['catchup_supported']
    or row.get('catchup_supported') (get() is overridden to call
    __missing__)."""

    def __init__(self, values, raw_row=None):
        super(_ChannelRow, self).__init__(values)
        # The raw sqlite row, still to be checked; None once it is known.
        self._raw_row = raw_row

    def __missing__(self, key):
        if key == 'catchup_supported' and self._raw_row is not None:
            # Compute it before clearing _raw_row: a reader that finds no
            # cached value must never see a row with nothing left to check.
            value = _catchup_supported(self._raw_row)
            self._raw_row = None
            self['catchup_supported'] = value
            return value
        raise KeyError(key)

    def get(self, key, default=None):
        # dict.get() does not call __missing__; every reader uses .get().
        try:
            return self[key]
        except KeyError:
            return default


def list_channels(conn, group_id=None, favourites=False, show_hidden=False, provider_id=None):
    """Listable channels, each including 'epg_channel_id' (used by the
    Guide window to look up programmes via list_programmes()). Channels in a
    Hidden Group are left out unless `show_hidden`, except from Favourites
    (CONTEXT.md "Hidden Group")."""
    where = []
    params = []
    if not show_hidden:
        where.append("COALESCE(o.hidden, 0) = 0")
        if not favourites:
            where.append(_NOT_HIDDEN_GROUP)
    if group_id is not None:
        where.append("c.group_id = ?")
        params.append(group_id)
    if provider_id is not None:
        where.append("c.provider_id = ?")
        params.append(provider_id)
    if favourites:
        where.append("o.favourite = 1")

    order_by = "p.sort_order, p.id, c.position, c.id"
    if favourites:
        order_by = "o.favourite_order IS NULL, o.favourite_order, p.sort_order, p.id, c.position, c.id"

    sql = (
        "SELECT c.id, c.provider_id, c.channel_key, c.name, c.logo_url, "
        "COALESCE(o.number, c.provider_number + p.number_offset, c.position + p.number_offset) "
        "AS number, COALESCE(o.hidden, 0) AS hidden, c.epg_channel_id, "
        "COALESCE(c.catchup_days, p.catchup_days_default) AS catchup_days, "
        "p.kind, c.stream_url, c.catchup_mode, c.catchup_source, "
        "COALESCE(o.favourite, 0) AS favourite"
        + _BASE_JOIN
        + ("" if not where else " AND " + " AND ".join(where))
        + " ORDER BY " + order_by
    )
    rows = conn.execute(sql, params).fetchall()
    result = []
    for row in rows:
        values = {
            'id': row[0],
            'provider_id': row[1],
            'channel_key': row[2],
            'name': row[3],
            'logo_url': row[4],
            'number': row[5],
            'hidden': bool(row[6]),
            'epg_channel_id': row[7],
            'catchup_days': row[8],
            'favourite': bool(row[13]),
        }
        if row[9] != 'm3u' or row[8]:
            values['catchup_supported'] = _catchup_supported(row)
            result.append(_ChannelRow(values))
        else:
            # No Catch-up Window: leave the URL check to a reader that asks
            # (see _ChannelRow).
            result.append(_ChannelRow(values, row))
    return result


def available_channel_key(conn, channel_id):
    """(provider_id, channel_key) of the Channel with table id `channel_id`
    while it can still be played: not Stale, its Provider enabled and not
    Deleted. A Hidden Channel is still available (Hidden only keeps it out
    of lists). None for an unknown or gone Channel, or a non-integer id."""
    try:
        channel_id = int(channel_id)
    except (TypeError, ValueError):
        return None
    row = conn.execute(
        "SELECT c.provider_id, c.channel_key" + _BASE_JOIN + " AND c.id = ?",
        (channel_id,),
    ).fetchone()
    return (row[0], row[1]) if row is not None else None


def set_number(conn, provider_id, channel_key, number):
    """Set (or clear, with number=None) the override number for one channel."""
    def _do(conn):
        conn.execute(
            "INSERT INTO channel_override (provider_id, channel_key, number) VALUES (?, ?, ?) "
            "ON CONFLICT(provider_id, channel_key) DO UPDATE SET number = excluded.number",
            (provider_id, channel_key, number),
        )

    return db.execute_with_retry(conn, _do)


def set_hidden(conn, provider_id, channel_key, hidden):
    def _do(conn):
        conn.execute(
            "INSERT INTO channel_override (provider_id, channel_key, hidden) VALUES (?, ?, ?) "
            "ON CONFLICT(provider_id, channel_key) DO UPDATE SET hidden = excluded.hidden",
            (provider_id, channel_key, 1 if hidden else 0),
        )

    return db.execute_with_retry(conn, _do)


def set_group_hidden(conn, provider_id, name, hidden):
    """Hide or show one Group, keyed by (Provider, Group name) like a
    channel Override, so it survives Refresh."""
    def _do(conn):
        conn.execute(
            "INSERT INTO group_override (provider_id, name, hidden) VALUES (?, ?, ?) "
            "ON CONFLICT(provider_id, name) DO UPDATE SET hidden = excluded.hidden",
            (provider_id, name, 1 if hidden else 0),
        )

    return db.execute_with_retry(conn, _do)


def set_all_groups_hidden(conn, hidden, provider_id=None):
    """Show or hide every Group of every enabled, non-Deleted Provider, or
    only `provider_id`'s Groups, in one transaction (Show all / Hide all and
    a Provider header in the Manage Groups screen)."""
    value = 1 if hidden else 0

    def _do(conn):
        conn.execute("BEGIN IMMEDIATE")
        try:
            if provider_id is None:
                conn.execute(
                    "INSERT INTO group_override (provider_id, name, hidden) "
                    "SELECT g.provider_id, g.name, ? FROM channel_group g "
                    "JOIN provider p ON p.id = g.provider_id "
                    "WHERE p.enabled = 1 AND p.deleted_at IS NULL "
                    "ON CONFLICT(provider_id, name) DO UPDATE SET hidden = excluded.hidden",
                    (value,),
                )
            else:
                conn.execute(
                    "INSERT INTO group_override (provider_id, name, hidden) "
                    "SELECT provider_id, name, ? FROM channel_group WHERE provider_id = ? "
                    "ON CONFLICT(provider_id, name) DO UPDATE SET hidden = excluded.hidden",
                    (value, provider_id),
                )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise

    return db.execute_with_retry(conn, _do)


def set_favourite(conn, provider_id, channel_key, favourite):
    """Add/remove a channel from Favourites. Adding appends to the end of the
    order; removing clears the order so a later add starts fresh at the end."""
    def _do(conn):
        if favourite:
            row = conn.execute(
                "SELECT COALESCE(MAX(favourite_order), -1) + 1 FROM channel_override "
                "WHERE favourite = 1"
            ).fetchone()
            order = row[0]
            conn.execute(
                "INSERT INTO channel_override (provider_id, channel_key, favourite, favourite_order) "
                "VALUES (?, ?, 1, ?) "
                "ON CONFLICT(provider_id, channel_key) DO UPDATE "
                "SET favourite = 1, favourite_order = excluded.favourite_order",
                (provider_id, channel_key, order),
            )
        else:
            conn.execute(
                "INSERT INTO channel_override (provider_id, channel_key, favourite, favourite_order) "
                "VALUES (?, ?, 0, NULL) "
                "ON CONFLICT(provider_id, channel_key) DO UPDATE "
                "SET favourite = 0, favourite_order = NULL",
                (provider_id, channel_key),
            )

    return db.execute_with_retry(conn, _do)


def set_favourite_order(conn, ordered_keys):
    """Renumber favourite_order to 0..n-1 for [(provider_id, channel_key), ...]."""
    def _do(conn):
        conn.execute("BEGIN IMMEDIATE")
        try:
            for index, (provider_id, channel_key) in enumerate(ordered_keys):
                conn.execute(
                    "UPDATE channel_override SET favourite_order = ? "
                    "WHERE provider_id = ? AND channel_key = ?",
                    (index, provider_id, channel_key),
                )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise

    return db.execute_with_retry(conn, _do)


def reset(conn, provider_id, channel_key):
    """Clear number/hidden/favourite overrides for one channel."""
    def _do(conn):
        conn.execute(
            "DELETE FROM channel_override WHERE provider_id = ? AND channel_key = ?",
            (provider_id, channel_key),
        )

    return db.execute_with_retry(conn, _do)


# Ids per "IN (...)" query. SQLite builds older than 3.32 (still bundled with
# some Kodi platforms) allow only 999 bound variables per statement, and newer
# ones 32766, while one Provider can have 40,000 channels.
_IN_CHUNK = 900


def _id_chunks(ids):
    ids = list(ids)
    for start in range(0, len(ids), _IN_CHUNK):
        yield ids[start:start + _IN_CHUNK]


def list_programmes(conn, channel_ids, window_start, window_end):
    """Programme rows overlapping [window_start, window_end) (ISO UTC
    strings) per channel id, for channels with a matched EPG channel.
    Returns {channel_id: [{'start', 'end', 'title', 'description'}, ...]},
    sorted by start; channel ids with no matching EPG channel or no
    overlapping rows map to an empty list."""
    result = {cid: [] for cid in channel_ids}
    if not channel_ids:
        return result

    rows = []
    for chunk in _id_chunks(channel_ids):
        placeholders = ','.join('?' for _ in chunk)
        rows.extend(conn.execute(
            "SELECT c.id, pr.start, pr.end, pr.title, pr.description, pr.catchup_id, pr.icon_url "
            "FROM channel c "
            "JOIN epg_source e ON e.provider_id = c.provider_id "
            "JOIN programme pr ON pr.epg_source_id = e.id "
            "AND pr.xmltv_channel_id = c.epg_channel_id "
            "WHERE c.id IN (" + placeholders + ") AND c.epg_channel_id IS NOT NULL "
            "AND pr.start < ? AND pr.end > ? "
            "ORDER BY c.id, pr.start",
            chunk + [window_end, window_start],
        ).fetchall())
    for row in rows:
        result[row[0]].append({
            'start': row[1], 'end': row[2], 'title': row[3], 'description': row[4] or '',
            'catchup_id': row[5], 'icon': row[6],
        })
    return result


def next_programme_starts(conn, channel_ids, after_iso):
    """{channel_id: {'start', 'title'} or None}: the earliest programme
    starting at/after after_iso, per channel, for channels with a matched
    EPG channel. Channel ids with no such programme map to None."""
    result = {cid: None for cid in channel_ids}
    if not channel_ids:
        return result

    rows = []
    for chunk in _id_chunks(channel_ids):
        placeholders = ','.join('?' for _ in chunk)
        rows.extend(conn.execute(
            "SELECT c.id, MIN(pr.start), pr.title "
            "FROM channel c "
            "JOIN epg_source e ON e.provider_id = c.provider_id "
            "JOIN programme pr ON pr.epg_source_id = e.id "
            "AND pr.xmltv_channel_id = c.epg_channel_id "
            "WHERE c.id IN (" + placeholders + ") AND c.epg_channel_id IS NOT NULL "
            "AND pr.start >= ? "
            "GROUP BY c.id",
            chunk + [after_iso],
        ).fetchall())
    for row in rows:
        result[row[0]] = {'start': row[1], 'title': row[2]}
    return result


def now_titles(conn, channel_ids, now_iso):
    """{channel_id: title} for channels with a programme airing at now_iso.
    Where several rows cover now_iso (overlapping EPG data), the
    later-starting one takes precedence, matching Kodi's own EPG
    behaviour; rows are sorted by start, so that is the last row."""
    programmes = list_programmes(conn, channel_ids, now_iso, now_iso)
    return {
        cid: rows[-1]['title'] for cid, rows in programmes.items() if rows
    }
