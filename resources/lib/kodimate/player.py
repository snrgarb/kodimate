# -*- coding: utf-8 -*-
"""Single owned `xbmc.Player` instance (ADR 0006), forwarding callbacks to
whichever PlaybackSession is currently attached.

Only one `xbmc.Player` may ever exist in the addon process; `get_player()`
returns that singleton. Headers are applied via Kodi's `|User-Agent=...`
pipe-suffix URL convention, rebuilt fresh on every Attempt.

It also tells Kodimate's own stops apart from external ones (issue #77):
Kodi's onPlayBackStopped is forwarded as `on_stopped()` only when it answers a
`stop()` Kodimate made on an item that was still open, and as
`on_external_stop('stop')` otherwise (Kodi's own Stop, JSON-RPC
`Player.Stop`); an onPlayBackStarted for an item Kodimate did not ask to play
is `on_external_stop('foreign')`.
"""
import time

try:
    from urllib.parse import urlencode
except ImportError:  # pragma: no cover - Python 2 fallback, unused on target
    from urllib import urlencode

import xbmc
import xbmcgui


# How long a stop Kodimate requested waits for Kodi's onPlayBackStopped.
# Kodi answers within hundreds of ms; one it never answers (a stop while the
# item was still opening) must not swallow a later external stop for good.
REQUESTED_STOP_GRACE_SECONDS = 10


def _strip_pipe(path):
    return (path or '').split('|', 1)[0]


class KodimatePlayer(xbmc.Player):
    clock = staticmethod(time.monotonic)

    def __init__(self):
        super(KodimatePlayer, self).__init__()
        self._session = None
        self._item_open = False
        self._stop_requested_at = None
        self._awaiting_start = False
        self._target = None

    def attach(self, session):
        self._session = session

    def detach(self, session):
        if self._session is session:
            self._session = None

    def play(self, url, headers=None, mime_type=None, properties=None):
        target = url
        if headers:
            target = url + '|' + urlencode(headers)
        item = xbmcgui.ListItem(path=target)
        if mime_type:
            item.setMimeType(mime_type)
            item.setContentLookup(False)
        for key, value in (properties or {}).items():
            item.setProperty(key, value)
        self._target = target
        self._item_open = True
        self._awaiting_start = True
        # windowed=True: the video renders into our own WindowXML's
        # videowindow control rather than switching Kodi to its
        # fullscreenvideo window, so none of Kodi's own player OSD dialogs
        # (DialogSeekBar, the pause OSD) ever appear over our OSD.
        super(KodimatePlayer, self).play(target, item, windowed=True)

    def stop(self):
        if self._item_open:
            self._stop_requested_at = self.clock()
        self._item_open = False
        self._awaiting_start = False
        super(KodimatePlayer, self).stop()

    def _consume_requested_stop(self):
        requested_at = self._stop_requested_at
        self._stop_requested_at = None
        return requested_at is not None and self.clock() - requested_at <= REQUESTED_STOP_GRACE_SECONDS

    def _playing_own_item(self):
        try:
            playing = self.getPlayingFile()
        except Exception:
            return False
        return bool(playing) and _strip_pipe(playing) == _strip_pipe(self._target)

    def onPlayBackStarted(self):
        if self._awaiting_start:
            self._awaiting_start = False
            return
        if self._playing_own_item():
            return
        if self._session is not None:
            self._session.on_external_stop('foreign')

    def onAVStarted(self):
        self._awaiting_start = False
        if self._session is not None:
            self._session.on_av_started()

    def onPlayBackError(self):
        self._item_open = False
        self._awaiting_start = False
        if self._session is not None:
            self._session.on_error()

    def onPlayBackStopped(self):
        requested = self._consume_requested_stop()
        if not requested:
            # A requested stop's answer can arrive after Kodimate's next
            # play() began: it closes the old item, never the new one.
            self._item_open = False
            self._awaiting_start = False
        if self._session is None:
            return
        if requested:
            self._session.on_stopped()
        else:
            self._session.on_external_stop('stop')

    def onPlayBackEnded(self):
        self._item_open = False
        self._awaiting_start = False
        if self._session is not None:
            self._session.on_ended()


_player = None


def get_player():
    global _player
    if _player is None:
        _player = KodimatePlayer()
    return _player
