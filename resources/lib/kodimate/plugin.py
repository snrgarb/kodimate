# -*- coding: utf-8 -*-
"""Plugin source routes (docs/spec/kodimate-widgets.md, ADR 0008).

The plugin only lists widget directories and hands a selected tile off to
the Kodimate script; it never plays anything and never writes the database.
"""
import os
from datetime import datetime, timezone

try:
    from urllib.parse import parse_qs
except ImportError:  # pragma: no cover
    from urlparse import parse_qs

import xbmc
import xbmcaddon
import xbmcgui
import xbmcplugin
import xbmcvfs

from . import channels, db, ipc, log, widgets

ADDON_ID = 'script.kodimate'

_STR_NO_INFO = 32083
_STR_NEXT = 32140
_STR_ALREADY_RUNNING = 32145
_STR_FAVOURITES = 32039
_STR_OPEN_IN_GUIDE = 32147
_STR_NOT_AVAILABLE = 32148

# English fallbacks: a plugin call can run while Kodi has not loaded this
# version's strings.po (issue #78); a widget must still read sensibly.
_FALLBACK = {
    _STR_NO_INFO: 'No information',
    _STR_NEXT: 'Next: %s',
    _STR_ALREADY_RUNNING: 'Kodimate is already running',
    _STR_FAVOURITES: 'Favourites',
    _STR_OPEN_IN_GUIDE: 'Open in Guide',
    _STR_NOT_AVAILABLE: 'Channel not available',
}

WIDGETS = ('favourites',)


def parse_params(query):
    """'?a=1&b=2' -> {'a': '1', 'b': '2'} (first value of each key)."""
    return {key: values[0] for key, values in parse_qs((query or '').lstrip('?')).items()}


def route(params):
    """What a plugin call asks for:
    ('root',) | ('widget', name) | ('play', channel) | ('guide', channel) |
    ('unknown',). `channel` is the raw string; the handoff checks it."""
    if 'widget' in params:
        name = params['widget']
        return ('widget', name) if name in WIDGETS else ('unknown',)
    action = params.get('action')
    if action in ('play', 'guide'):
        return (action, params.get('channel', ''))
    if not params or set(params) <= {'reload'}:
        return ('root',)
    return ('unknown',)


def text(addon, string_id):
    return addon.getLocalizedString(string_id) or _FALLBACK[string_id]


def handoff(action, channel_id, conn, running, execute, notify, bring_to_front):
    """Selecting a tile ('play') or its "Open in Guide" ('guide').

    Unknown or gone Channel: notify, nothing else. Kodimate not running:
    RunScript(script.kodimate, <action>, <id>). Running: bring it to the
    front (W2 replaces this with a Play/Guide request). Returns what it did:
    'unavailable', 'script' or 'front'."""
    if conn is None or channels.available_channel_key(conn, channel_id) is None:
        notify(_STR_NOT_AVAILABLE)
        return 'unavailable'
    if not running:
        execute('RunScript({0},{1},{2})'.format(ADDON_ID, action, int(channel_id)))
        return 'script'
    if not bring_to_front():
        notify(_STR_ALREADY_RUNNING)
    return 'front'


def _db_path(addon):
    profile = xbmcvfs.translatePath(addon.getAddonInfo('profile'))
    return os.path.join(profile, 'kodimate.db')


def _list_item(tile):
    item = xbmcgui.ListItem(tile['label'], tile['label2'], offscreen=True)
    item.setArt(tile['art'])
    tag = item.getVideoInfoTag()
    info = tile['info']
    tag.setTitle(info['title'])
    tag.setPlot(info['plot'])
    tag.setTvShowTitle(info['tvshowtitle'])
    tag.setDuration(info['duration'])
    if tile['resume'] is not None:
        tag.setResumePoint(*tile['resume'])
    for key, value in tile['properties'].items():
        item.setProperty(key, value)
    item.addContextMenuItems(tile['context_menu'])
    return item


def _folder_item(label, path, addon):
    item = xbmcgui.ListItem(label, offscreen=True)
    icon = os.path.join(addon.getAddonInfo('path'), 'icon.png')
    item.setArt({'icon': icon, 'thumb': icon})
    return (path, item, True)


def _end(handle, succeeded):
    xbmcplugin.endOfDirectory(handle, succeeded=succeeded, cacheToDisc=False)


def _strings(addon):
    return {
        'no_info': text(addon, _STR_NO_INFO),
        'next': text(addon, _STR_NEXT),
        'open_in_guide': text(addon, _STR_OPEN_IN_GUIDE),
    }


def run(argv, now=None, tz=None):
    """Entry point from plugin.py: argv is Kodi's [base url, handle, query]."""
    addon = xbmcaddon.Addon()
    handle = int(argv[1]) if len(argv) > 1 else -1
    target = route(parse_params(argv[2] if len(argv) > 2 else ''))
    kind = target[0]

    if kind == 'root':
        xbmcplugin.setContent(handle, 'videos')
        xbmcplugin.addDirectoryItems(handle, [_folder_item(
            text(addon, _STR_FAVOURITES), widgets.PLUGIN_BASE + '?widget=favourites', addon)])
        _end(handle, True)
        return

    if kind == 'unknown':
        log.log("Kodimate plugin: unknown request {0!r}".format(argv[2:3]), xbmc.LOGWARNING)
        if handle >= 0:
            _end(handle, False)
        return

    conn = db.open_db_read_only(_db_path(addon))
    try:
        if kind == 'widget':
            now = now or datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
            tiles = widgets.favourites(conn, now, _strings(addon), tz) if conn is not None else []
            xbmcplugin.setContent(handle, 'videos')
            xbmcplugin.addDirectoryItems(
                handle, [(tile['path'], _list_item(tile), False) for tile in tiles])
            _end(handle, True)
            return

        def notify(string_id):
            xbmcgui.Dialog().notification('Kodimate', text(addon, string_id))

        outcome = handoff(kind, target[1], conn, ipc.instance_running(),
                          xbmc.executebuiltin, notify, ipc.bring_to_front)
        log.log("Kodimate plugin: {0} channel {1}: {2}".format(kind, target[1], outcome))
    finally:
        if conn is not None:
            conn.close()
