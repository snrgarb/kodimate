# -*- coding: utf-8 -*-
"""Rows and OK results for the Manage Groups screen (issue #105).

The window is a thin renderer: this module builds the list rows from the
Providers and their Groups (in Groups-list order) and applies an OK on any
row kind. See docs/spec/... and CONTEXT.md "Manage Groups screen"."""
from . import channels, l10n

STR_GROUPS_MENU = 32159
STR_SHOW_ALL = 32160
STR_HIDE_ALL = 32161
STR_SHOWN_OF = 32162
STR_ALL_SHOWN = 32163
STR_NONE_SHOWN = 32164


def _provider_detail(shown, total, get_string):
    """Header detail: "N of M shown", "all shown" or "none shown"."""
    if shown == total:
        return get_string(STR_ALL_SHOWN)
    if shown == 0:
        return get_string(STR_NONE_SHOWN)
    return l10n.format_localized(get_string(STR_SHOWN_OF), (shown, total))


def build_rows(providers, groups, get_string):
    """Show all, Hide all, then every enabled Provider's header followed by
    its Groups (already in Groups-list order). `groups` is
    `channels.list_groups(conn, include_hidden=True)`: Groups with no
    non-Stale Channel never appear, and a disabled Provider is skipped."""
    rows = [
        {'kind': 'show_all', 'label': get_string(STR_SHOW_ALL)},
        {'kind': 'hide_all', 'label': get_string(STR_HIDE_ALL)},
    ]
    for provider in providers:
        if not provider.get('enabled', True):
            continue
        provider_id = provider['id']
        provider_groups = [group for group in groups
                           if group['provider_id'] == provider_id]
        shown = sum(1 for group in provider_groups if not group['hidden'])
        total = len(provider_groups)
        rows.append({
            'kind': 'provider',
            'label': provider['name'],
            'provider_id': provider_id,
            'shown': shown,
            'total': total,
            'detail': _provider_detail(shown, total, get_string),
        })
        rows.extend({
            'kind': 'group',
            'label': group['name'],
            'name': group['name'],
            'provider_id': provider_id,
            'group_id': group['id'],
            'hidden': bool(group['hidden']),
            'channel_count': group['channel_count'],
        } for group in provider_groups)
    return rows


def apply_row(conn, row, rows):
    """Apply OK on `row` and return whether it changed any Group the screen
    lists. `rows` is the current rendering, used for Show all / Hide all
    and a Provider header (any shown -> hide them all, else show all)."""
    kind = row['kind']
    if kind == 'show_all':
        changed = any(other['kind'] == 'group' and other['hidden'] for other in rows)
        channels.set_all_groups_hidden(conn, False)
        return changed
    if kind == 'hide_all':
        changed = any(other['kind'] == 'group' and not other['hidden'] for other in rows)
        channels.set_all_groups_hidden(conn, True)
        return changed
    if kind == 'provider':
        hide = row['shown'] > 0
        channels.set_all_groups_hidden(conn, hide, provider_id=row['provider_id'])
        return row['total'] > 0
    if kind == 'group':
        channels.set_group_hidden(
            conn, row['provider_id'], row['name'], not row['hidden'],
        )
        return True
    return False


def provider_row_index(rows, provider_id):
    """Index of a Provider's header, for opening the screen on it, else the
    Show all row."""
    for index, row in enumerate(rows):
        if row['kind'] == 'provider' and row['provider_id'] == provider_id:
            return index
    return 0
