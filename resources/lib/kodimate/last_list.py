# -*- coding: utf-8 -*-
"""The Guide's last-opened list (pure SQL, no xbmc imports).

The Guide opens on the list the user last picked in the Groups list, not on
All channels: with a large Provider "All" is tens of thousands of rows nobody
browses. A filter state is {'provider_id', 'group_id', 'favourites'}, as
guide.picked_filter returns it. A group is stored by Provider and name, not by
id, so the choice survives a Refresh that rebuilds the Provider's groups.
"""
import json

from . import channels, db

_KEY = 'guide_last_list'
# The last list that was not Favourites: where the rail's Guide button goes.
_KEY_BROWSE = 'guide_last_browse_list'

ALL = {'provider_id': None, 'group_id': None, 'favourites': False}
FAVOURITES = {'provider_id': None, 'group_id': None, 'favourites': True}


def save(conn, state):
    """Remember `state` as the last-opened list."""
    if state.get('favourites'):
        value = {'kind': 'favourites'}
    elif state.get('group_id') is not None:
        row = conn.execute(
            "SELECT provider_id, name FROM channel_group WHERE id = ?", (state['group_id'],)
        ).fetchone()
        if row is None:
            return
        value = {'kind': 'group', 'provider_id': row[0], 'name': row[1]}
    elif state.get('provider_id') is not None:
        value = {'kind': 'provider', 'provider_id': state['provider_id']}
    else:
        value = {'kind': 'all'}

    keys = [_KEY] if value['kind'] == 'favourites' else [_KEY, _KEY_BROWSE]

    def _do(conn):
        for key in keys:
            conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, json.dumps(value)),
            )

    db.execute_with_retry(conn, _do)


def load(conn, key=_KEY):
    """The saved list as a filter state, or None when nothing is saved or
    it no longer shows anything (group gone or empty, Provider disabled)."""
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    if row is None:
        return None
    try:
        value = json.loads(row[0])
        kind = value['kind']
    except (ValueError, TypeError, KeyError):
        return None
    if kind == 'all':
        return dict(ALL)
    if kind == 'favourites':
        return dict(FAVOURITES)
    if kind == 'group':
        for group in channels.list_groups(conn):
            if group['provider_id'] == value.get('provider_id') and group['name'] == value.get('name'):
                return {'provider_id': group['provider_id'], 'group_id': group['id'], 'favourites': False}
        return None
    if kind == 'provider':
        enabled = conn.execute(
            "SELECT 1 FROM provider WHERE id = ? AND enabled = 1 AND deleted_at IS NULL",
            (value.get('provider_id'),),
        ).fetchone()
        return {'provider_id': value['provider_id'], 'group_id': None, 'favourites': False} \
            if enabled else None
    return None


def default(conn, favourites=True):
    """The list to show when none is saved (or the saved one is gone):
    Favourites when there are any (and `favourites`), else the first group
    in Groups-list order, else All channels (a Provider without groups)."""
    if favourites and channels.list_channels(conn, favourites=True):
        return dict(FAVOURITES)
    groups = channels.list_groups(conn)
    if groups:
        return {'provider_id': groups[0]['provider_id'], 'group_id': groups[0]['id'], 'favourites': False}
    return dict(ALL)


def initial(conn):
    """The list the Guide opens on."""
    return load(conn) or default(conn)


def browse(conn):
    """Where the rail's Guide button goes from Favourites: the last list
    that was not Favourites, else the first group."""
    return load(conn, _KEY_BROWSE) or default(conn, favourites=False)


def channel_group(conn, channel_id):
    """Filter state for `channel_id`'s own group (or its Provider when it
    has none), or None for an unknown channel. A Hidden Group is treated
    like a Group that is gone: the filter falls to All channels."""
    row = conn.execute(
        "SELECT c.provider_id, c.group_id, COALESCE(go.hidden, 0) "
        "FROM channel c "
        "LEFT JOIN channel_group g ON g.id = c.group_id "
        "LEFT JOIN group_override go "
        "ON go.provider_id = g.provider_id AND go.name = g.name "
        "WHERE c.id = ?",
        (channel_id,),
    ).fetchone()
    if row is None:
        return None
    if row[1] is None:
        return {'provider_id': row[0], 'group_id': None, 'favourites': False}
    if row[2]:
        return dict(ALL)
    return {'provider_id': row[0], 'group_id': row[1], 'favourites': False}
