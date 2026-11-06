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
is `on_external_stop('other_addon')`. Kodi can report Kodimate's item replaced
by another add-on's as onPlayBackEnded: while the player holds another
add-on's item that is `on_external_stop('other_addon')` too, never a Drop, and
Kodimate never stops another add-on's playback.
"""
import threading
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
        # One timestamp per stop() Kodimate made on an open item that Kodi
        # has not answered yet; each onPlayBackStopped consumes the oldest
        # one still inside REQUESTED_STOP_GRACE_SECONDS.
        self._stop_requests = []
        self._awaiting_start = False
        self._target = None
        # Another add-on's item started since Kodimate's last play().
        self._other_addon_started = False
        # Guards the bookkeeping above, shared by Kodi's callback thread and
        # the session's timer threads. Never held while calling into Kodi
        # or forwarding to the attached session.
        self._state_lock = threading.Lock()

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
        with self._state_lock:
            self._target = target
            self._item_open = True
            self._awaiting_start = True
            self._other_addon_started = False
        # windowed=True: the video renders into our own WindowXML's
        # videowindow control rather than switching Kodi to its
        # fullscreenvideo window, so none of Kodi's own player OSD dialogs
        # (DialogSeekBar, the pause OSD) ever appear over our OSD.
        super(KodimatePlayer, self).play(target, item, windowed=True)

    def stop(self):
        with self._state_lock:
            if self._other_addon_started:
                # The player belongs to another add-on now: Kodimate's item
                # is already gone and its playback is not ours to stop.
                return
            if self._item_open:
                self._stop_requests.append(self.clock())
            self._item_open = False
            self._awaiting_start = False
        super(KodimatePlayer, self).stop()

    def _consume_requested_stop(self):
        """True when this stop callback answers a stop() Kodimate made:
        drop requests Kodi never answered within the grace, then consume
        the oldest remaining one. Caller holds _state_lock."""
        now = self.clock()
        self._stop_requests = [
            at for at in self._stop_requests if now - at <= REQUESTED_STOP_GRACE_SECONDS
        ]
        if not self._stop_requests:
            return False
        self._stop_requests.pop(0)
        return True

    def _playing_own_item(self):
        try:
            playing = self.getPlayingFile()
        except Exception:
            return False
        with self._state_lock:
            target = self._target
        return bool(playing) and _strip_pipe(playing) == _strip_pipe(target)

    def playing_other_item(self):
        """True while the player holds an item Kodimate did not play: another
        add-on's playback started since Kodimate's last play(), or Kodi
        reports a playing file that is not Kodimate's (getPlayingFile, a Kodi
        call: timer threads ask it before taking the session lock)."""
        with self._state_lock:
            if self._other_addon_started:
                return True
            target = self._target
        try:
            playing = self.getPlayingFile()
        except Exception:
            return False
        return bool(playing) and _strip_pipe(playing) != _strip_pipe(target)

    def onPlayBackStarted(self):
        with self._state_lock:
            awaiting_start = self._awaiting_start
            self._awaiting_start = False
        if awaiting_start or self._playing_own_item():
            return
        with self._state_lock:
            self._other_addon_started = True
        session = self._session
        if session is not None:
            session.on_external_stop('other_addon')

    def onAVStarted(self):
        with self._state_lock:
            self._awaiting_start = False
        session = self._session
        if session is not None:
            session.on_av_started()

    def onPlayBackError(self):
        with self._state_lock:
            self._item_open = False
            self._awaiting_start = False
        session = self._session
        if session is not None:
            session.on_error()

    def onPlayBackStopped(self):
        with self._state_lock:
            requested = self._consume_requested_stop()
            if not requested:
                # A requested stop's answer can arrive after Kodimate's next
                # play() began: it closes the old item, never the new one.
                self._item_open = False
                self._awaiting_start = False
        session = self._session
        if session is None:
            return
        if requested:
            session.on_stopped()
        else:
            session.on_external_stop('stop')

    def onPlayBackEnded(self):
        with self._state_lock:
            self._item_open = False
            self._awaiting_start = False
        other_addon = self.playing_other_item()
        session = self._session
        if session is None:
            return
        if other_addon:
            # Kodimate's item was replaced by another add-on's: an external
            # stop, not a Drop to reconnect over the other playback.
            session.on_external_stop('other_addon')
        else:
            session.on_ended()


_player = None


def get_player():
    global _player
    if _player is None:
        _player = KodimatePlayer()
    return _player
