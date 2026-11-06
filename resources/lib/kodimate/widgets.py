# -*- coding: utf-8 -*-
"""Widget tiles for skin home screens (docs/spec/kodimate-widgets.md).

Pure: no xbmc imports. Each tile is a plain dict that `kodimate.plugin`
turns into a ListItem, so the tile content is tested here without Kodi.
"""
from datetime import timedelta

from . import channels, guide, history

PLUGIN_BASE = 'plugin://script.kodimate/'

RECENT_LIMIT = 20


def play_path(channel_id):
    """Item path of a tile: selecting it runs the plugin's play route."""
    return '{0}?action=play&channel={1}'.format(PLUGIN_BASE, channel_id)


def guide_path(channel_id):
    return '{0}?action=guide&channel={1}'.format(PLUGIN_BASE, channel_id)


def _airing(programmes, now):
    """The Programme airing at `now` from start-sorted rows (datetimes);
    where rows overlap, the later-starting one wins (channels.now_titles)."""
    airing = None
    for programme in programmes:
        if programme['start'] <= now < programme['end']:
            airing = programme
    return airing


def _hhmm(dt, tz):
    return guide.utc_to_local(dt, tz).strftime('%H:%M')


def build_tile(channel, programmes, next_programme, now, strings, tz=None):
    """Tile dict for one Channel.

    `channel`: a channels.list_channels() row. `programmes`: that Channel's
    Programme rows around `now` with datetime 'start'/'end'.
    `next_programme`: {'start': datetime, 'title'} or None. `strings`:
    {'no_info', 'next' (a "Next: %s" template), 'open_in_guide'}.
    """
    programme = _airing(programmes, now)
    logo = channel.get('logo_url') or ''
    image = (programme.get('icon') if programme else None) or logo

    art = {}
    if image:
        art['thumb'] = image
        art['landscape'] = image
    if logo:
        art['icon'] = logo
        art['clearlogo'] = logo

    properties = {'kodimate.channel_id': str(channel['id'])}
    if programme is not None:
        title = programme['title'] or strings['no_info']
        total = int((programme['end'] - programme['start']).total_seconds())
        elapsed = int((now - programme['start']).total_seconds())
        info = {
            'title': title,
            'plot': programme.get('description') or '',
            'tvshowtitle': channel['name'],
            'duration': total,
        }
        resume = (max(0, min(elapsed, total)), total) if total > 0 else None
        properties['kodimate.start'] = _hhmm(programme['start'], tz)
        properties['kodimate.end'] = _hhmm(programme['end'], tz)
        properties['kodimate.live'] = '1'
    else:
        title = strings['no_info']
        # Title too, so a skin that shows ListItem.Title reads the same as
        # one that shows the Label.
        info = {'title': title, 'plot': '', 'tvshowtitle': channel['name'], 'duration': 0}
        resume = None
    if next_programme is not None and next_programme.get('title'):
        properties['kodimate.next'] = _next_text(
            strings['next'], '{0} ({1})'.format(
                next_programme['title'], _hhmm(next_programme['start'], tz)))

    return {
        'label': title,
        'label2': '{0} {1}'.format(channel['number'], channel['name']),
        'path': play_path(channel['id']),
        'art': art,
        'info': info,
        'resume': resume,
        'properties': properties,
        'context_menu': [
            (strings['open_in_guide'], 'RunPlugin({0})'.format(guide_path(channel['id']))),
        ],
    }


def _next_text(template, value):
    try:
        text = template % value
    except (TypeError, ValueError):
        text = ''
    # A missing or stale strings.po gives '' or a template with no %s.
    return text if value in text else 'Next: {0}'.format(value)


def tiles_for(conn, channel_rows, now, strings, tz=None):
    """Tiles for `channel_rows` in their order, with each Channel's airing
    and next Programme read in three queries for the whole list."""
    ids = [row['id'] for row in channel_rows]
    now_iso = guide.format_iso(now)
    # list_programmes() wants start < window end: a window ending one second
    # after now also catches a Programme starting exactly at now.
    after_iso = guide.format_iso(now + timedelta(seconds=1))
    programmes = channels.list_programmes(conn, ids, now_iso, after_iso)
    upcoming = channels.next_programme_starts(conn, ids, after_iso)
    tiles = []
    for row in channel_rows:
        rows = [
            dict(p, start=guide.parse_iso(p['start']), end=guide.parse_iso(p['end']))
            for p in programmes.get(row['id'], [])
        ]
        nxt = upcoming.get(row['id'])
        if nxt is not None:
            nxt = {'start': guide.parse_iso(nxt['start']), 'title': nxt['title']}
        tiles.append(build_tile(row, rows, nxt, now, strings, tz))
    return tiles


def favourites(conn, now, strings, tz=None):
    """Favourites widget: Favourite Channels in Favourite order, excluding
    Hidden, Stale, Disabled and Deleted (like the Guide)."""
    return tiles_for(conn, channels.list_channels(conn, favourites=True), now, strings, tz)


def recent(conn, now, strings, tz=None):
    """Recent widget: the Channels last watched, newest first, at most
    RECENT_LIMIT, excluding Hidden, Stale, Disabled and Deleted."""
    return tiles_for(conn, history.recent_channels(conn, RECENT_LIMIT), now, strings, tz)


ON_NOW_LIMIT = 50

# Listable Channels (channels._BASE_JOIN: not Stale, Disabled or Deleted;
# plus not Hidden) with a Programme airing at now, in Channel Number order
# (ties in list order, as number-entry Zapping picks). One query: the airing
# test is an EXISTS per Channel on idx_programme_channel_end, not a lookup
# per Channel from Python.
_ON_NOW_SQL = (
    "SELECT c.id, c.name, c.logo_url, "
    "COALESCE(o.number, c.provider_number + p.number_offset, c.position + p.number_offset) "
    "AS number"
    + channels._BASE_JOIN
    + " AND COALESCE(o.hidden, 0) = 0"
    " AND c.epg_channel_id IS NOT NULL"
    " AND EXISTS ("
    "SELECT 1 FROM epg_source e JOIN programme pr ON pr.epg_source_id = e.id"
    " WHERE e.provider_id = c.provider_id AND pr.xmltv_channel_id = c.epg_channel_id"
    " AND pr.end > ? AND pr.start <= ?)"
    " ORDER BY number, p.sort_order, p.id, c.position, c.id"
    " LIMIT ?"
)


def on_now_channels(conn, now, limit=ON_NOW_LIMIT):
    """Channel rows {'id', 'name', 'logo_url', 'number'} with a Programme
    airing at `now` (start <= now < end), for the On now widget."""
    now_iso = guide.format_iso(now)
    rows = conn.execute(_ON_NOW_SQL, (now_iso, now_iso, limit)).fetchall()
    return [{'id': r[0], 'name': r[1], 'logo_url': r[2], 'number': r[3]} for r in rows]


def on_now(conn, now, strings, tz=None):
    """On now widget: Channels with a Programme airing now across enabled
    Providers, in Channel Number order, at most ON_NOW_LIMIT."""
    return tiles_for(conn, on_now_channels(conn, now), now, strings, tz)
