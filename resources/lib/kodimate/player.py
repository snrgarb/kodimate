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

An unrequested onPlayBackStopped while Kodimate's last `play()` is still
opening (no onAVStarted yet) is either that open failing -- an ffmpegdirect
OpenInputStream error reaches Python as a stop, not an error (issue #82) --
or a user Stop / JSON-RPC `Player.Stop` made while the stream opened. Only
the failure raises Kodi's "Playback failed" OK dialog, so the player waits up
to OPEN_STOP_DIALOG_WAIT_SECONDS for it (`_watch_open_stop`): with the
dialog, it closes it and forwards `on_open_failed()` (a failed Attempt);
without, `on_external_stop('stop')`. Once the item has started, or for
another add-on's item, a stop is external at once.

Every stop Kodimate makes goes through `stop()`, which never sends Kodi a
Stop right after a play (issue #80, ADR 0007): while the last `play()` is
still opening -- no onAVStarted, onPlayBackError or onPlayBackStopped/Ended
since, and less than MIN_PLAY_TO_STOP_SECONDS ago -- the stop is deferred
until the first of those callbacks or that deadline, and within
MIN_REPLACE_TO_STOP_SECONDS of a replace (a play over Kodimate's still-open
item) it waits for that too. A deferred stop that a newer `play()` overtakes
is dropped: that play replaces the item instead.

That wait runs on scheduler timers that call into Kodi, so it is
cancellable (`cancel_open_stop_watch`), and it is cancelled when the
attached window detaches (it is closing) and at script exit (`shutdown`):
no timer calls into Kodi after Kodimate has exited (ADR 0007).
"""
import threading
import time

try:
    from urllib.parse import urlencode
except ImportError:  # pragma: no cover - Python 2 fallback, unused on target
    from urllib import urlencode

import xbmc
import xbmcgui

from . import log


# How long a stop Kodimate requested waits for Kodi's onPlayBackStopped.
# Kodi answers within hundreds of ms; one it never answers (a stop while the
# item was still opening) must not swallow a later external stop for good.
REQUESTED_STOP_GRACE_SECONDS = 10

# Issue #80: on CB1 Dolby Vision builds without the 0005 patch, a Stop that
# Kodi handles while the VideoPlayer thread is still opening the input
# stream (it waits on the main thread for the DV display refresh) freezes
# Kodi for good; the window is about 1.5 s after a play and about 1 s after
# a replace. So no stop goes out before the play has resolved or this long
# after it, nor this soon after a replace.
MIN_PLAY_TO_STOP_SECONDS = 3
MIN_REPLACE_TO_STOP_SECONDS = 1

# An unrequested stop while Kodimate's play() is still opening: how long to
# look for Kodi's "Playback failed" OK dialog, and how often, before taking
# the stop as external. Kodi registers the dialog before it even dispatches
# the stop to Python and fills in its heading on the dialog's next rendered
# frame (see _watch_open_stop), so 1 s leaves many frames of margin.
OPEN_STOP_DIALOG_WAIT_SECONDS = 1.0
OPEN_STOP_DIALOG_POLL_SECONDS = 0.1
# Kodi's own strings: "Playback failed" / "One or more items failed to play".
_KODI_STR_PLAYBACK_FAILED = 16026


def read_while_playing(player, read, idle=None):
    """read() -- one of Kodi's player getters (getTime, getTotalTime,
    getPlayingFile) -- or `idle` when Kodi plays nothing or the call fails.
    Asks player.isPlaying() first: Kodi logs "EXCEPTION: Kodi is not playing
    any media file" for every such getter called while idle, even a caught
    one, and Kodimate's own playing flags lag Kodi's stop by the ~200 ms
    until onPlayBackStopped arrives (an external stop)."""
    try:
        if not player.isPlaying():
            return idle
        return read()
    except Exception:
        return idle


def _strip_pipe(path):
    return (path or '').split('|', 1)[0]


class _TimerHandle(object):
    def __init__(self, timer):
        self._timer = timer

    def cancel(self):
        self._timer.cancel()


def _timer_scheduler(delay_seconds, fn):
    timer = threading.Timer(delay_seconds, fn)
    timer.daemon = True
    timer.start()
    return _TimerHandle(timer)


class KodimatePlayer(xbmc.Player):
    clock = staticmethod(time.monotonic)
    scheduler = staticmethod(_timer_scheduler)
    sleep = staticmethod(time.sleep)
    min_play_to_stop_seconds = MIN_PLAY_TO_STOP_SECONDS
    min_replace_to_stop_seconds = MIN_REPLACE_TO_STOP_SECONDS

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
        # Issue #80: when the last play() was made, whether it was a
        # replace, and whether it has resolved (onAVStarted, onPlayBackError,
        # onPlayBackStopped/Ended) since.
        self._play_at = None
        self._replace_at = None
        self._play_resolved = True
        # A stop() held back until the play resolves; the token tells the
        # current deferral from an overtaken one's timer.
        self._stop_deferred = False
        self._deferred_token = 0
        self._deferred_timer = None
        # The current wait for Kodi's "Playback failed" dialog after an
        # unrequested stop while opening (#82): its token and pending timer.
        # _play_seq counts play() calls: an outcome is forwarded only while
        # no newer play() has been made.
        self._dialog_watch_token = 0
        self._dialog_watch_timer = None
        self._play_seq = 0
        # Held across each dialog check's Kodi calls, so that
        # cancel_open_stop_watch() returns only once no check is running.
        # Never held while forwarding to the attached session.
        self._dialog_lock = threading.RLock()
        # Guards the bookkeeping above, shared by Kodi's callback thread and
        # the session's timer threads. Never held while calling into Kodi
        # or forwarding to the attached session.
        self._state_lock = threading.Lock()

    def attach(self, session):
        self._session = session

    def detach(self, session):
        if self._session is session:
            # Its window is closing: no dialog wait may outlive it (ADR 0007).
            self.cancel_open_stop_watch()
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
            now = self.clock()
            # Kodimate's own item is still open: this play replaces it.
            replace = self._item_open and not self._other_addon_started
            # A deferred stop this play overtakes is dropped: the play
            # replaces the still-opening item, which Kodi handles on the
            # VideoPlayer thread, never joined from the main thread (#80).
            dropped = self._stop_deferred
            self._clear_deferred_stop()
            self._target = target
            self._item_open = True
            self._awaiting_start = True
            self._other_addon_started = False
            self._play_at = now
            self._replace_at = now if replace else None
            self._play_resolved = False
            self._play_seq += 1
        if dropped:
            log.debug('Player: deferred stop dropped, a new play replaces the item')
        # windowed=True: the video renders into our own WindowXML's
        # videowindow control rather than switching Kodi to its
        # fullscreenvideo window, so none of Kodi's own player OSD dialogs
        # (DialogSeekBar, the pause OSD) ever appear over our OSD.
        super(KodimatePlayer, self).play(target, item, windowed=True)

    def stop(self):
        """Stop Kodimate's item: at once, or -- while the last play() is
        still opening, or just after a replace -- as soon as that is safe
        (issue #80). Every stop Kodimate makes comes through here."""
        with self._state_lock:
            if self._other_addon_started or self._stop_deferred:
                # Another add-on's playback is not ours to stop; a deferred
                # stop is already on its way.
                return
            wait = self._stop_wait_seconds()
            if wait > 0:
                self._stop_deferred = True
                self._deferred_token += 1
                self._schedule_deferred_stop(wait)
        if wait > 0:
            log.debug('Player: stop deferred {0:.1f}s, the last play is still opening'.format(wait))
            return
        self._send_stop()

    def _send_stop(self):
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

    # -- issue #80: no Stop right after a play ------------------------------

    def _stop_wait_seconds(self):
        """How long a stop must still wait; 0 when it may go out now.
        Caller holds _state_lock."""
        if not self._item_open or self._play_at is None:
            return 0
        now = self.clock()
        wait = 0
        if not self._play_resolved:
            wait = max(wait, self._play_at + self.min_play_to_stop_seconds - now)
        if self._replace_at is not None:
            wait = max(wait, self._replace_at + self.min_replace_to_stop_seconds - now)
        return wait

    def _schedule_deferred_stop(self, wait):
        """Caller holds _state_lock."""
        if self._deferred_timer is not None:
            self._deferred_timer.cancel()
        token = self._deferred_token
        self._deferred_timer = self.scheduler(wait, lambda: self._deferred_stop_due(token))

    def _clear_deferred_stop(self):
        """Caller holds _state_lock."""
        self._stop_deferred = False
        if self._deferred_timer is not None:
            self._deferred_timer.cancel()
            self._deferred_timer = None

    def _deferred_stop_due(self, token=None, force=False):
        """The deferral's timer fired or a resolving callback arrived: send
        the stop if it is safe now, else wait the rest (`force`: the caller
        already waited it out)."""
        with self._state_lock:
            if not self._stop_deferred or (token is not None and token != self._deferred_token):
                return
            if not self._item_open:
                # The item already ended or failed on its own: nothing to stop.
                self._clear_deferred_stop()
                return
            wait = 0 if force else self._stop_wait_seconds()
            if wait > 0:
                self._schedule_deferred_stop(wait)
                return
            self._clear_deferred_stop()
        log.debug('Player: deferred stop sent')
        self._send_stop()

    def flush_deferred_stop(self):
        """Script exit: wait out a deferred stop and send it from the
        calling thread, so no timer touches Kodi after Kodimate ends."""
        with self._state_lock:
            if not self._stop_deferred:
                return
            wait = self._stop_wait_seconds()
        if wait > 0:
            self.sleep(wait)
        self._deferred_stop_due(force=True)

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

    def _playing_file(self):
        """Kodi's playing file, or '' when nothing plays."""
        return read_while_playing(self, self.getPlayingFile, idle='') or ''

    def _playing_own_item(self):
        playing = self._playing_file()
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
        playing = self._playing_file()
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
            self._play_resolved = True
        # A stop held back while this item opened can go out now (#80).
        self._deferred_stop_due()
        session = self._session
        if session is not None:
            session.on_av_started()

    def onPlayBackError(self):
        with self._state_lock:
            self._item_open = False
            self._awaiting_start = False
            self._play_resolved = True
        self._deferred_stop_due()
        session = self._session
        if session is not None:
            session.on_error()

    def onPlayBackStopped(self):
        opening = False
        with self._state_lock:
            requested = self._consume_requested_stop()
            if not requested:
                # Kodimate's own item had not started yet: its open failed
                # (issue #82), unless another add-on's item took the player.
                opening = (self._item_open and not self._play_resolved
                           and not self._other_addon_started)
                # A requested stop's answer can arrive after Kodimate's next
                # play() began: it closes the old item, never the new one
                # (nor does it resolve the new one's play, #80).
                self._item_open = False
                self._awaiting_start = False
                self._play_resolved = True
        if not requested:
            self._deferred_stop_due()
        other_addon = opening and self.playing_other_item()
        session = self._session
        if session is None:
            return
        if requested:
            session.on_stopped()
        elif other_addon:
            session.on_external_stop('other_addon')
        elif opening:
            # An open failure or a user Stop: Kodi's dialog tells them apart.
            self._watch_open_stop()
        else:
            session.on_external_stop('stop')

    def onPlayBackEnded(self):
        with self._state_lock:
            self._item_open = False
            self._awaiting_start = False
            self._play_resolved = True
        self._deferred_stop_due()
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

    # -- issue #82: an unrequested stop while opening -----------------------

    def _watch_open_stop(self):
        """Tell an open failure from a user Stop made while Kodimate's play()
        was still opening, then forward the outcome.

        Both reach Python as an unrequested onPlayBackStopped; only the
        failure raises Kodi's "Playback failed" dialog. In Kodi 21 and 22,
        VideoPlayer ends a stream it cannot open with m_error set and calls
        CApplicationPlayerCallback::OnPlayBackError. That queues
        GUI_MSG_PLAYBACK_ERROR and then, via OnPlayBackStopped,
        GUI_MSG_PLAYBACK_STOPPED (both SendThreadMessage), which the main
        thread dispatches in that order. The error handler calls
        HELPERS::ShowOKDialogText(16026, 16027): on the main thread that
        opens okdialog (12002) synchronously, and CGUIDialog::Open_Internal
        registers and initialises it before its modal loop pumps
        DispatchThreadMessages. Only then is GUI_MSG_PLAYBACK_STOPPED
        handled and XBPython::OnPlayBackStopped called. So the dialog is
        already active when Python hears the stop; its heading label is set
        in CGUIDialogBoxBase::Process on the dialog's first rendered frame,
        which can come just after. A user Stop or JSON-RPC Player.Stop goes
        through OnPlayBackStopped alone and raises no dialog (nor does a
        failure while the slideshow is up, Kodi 22). No play() argument or
        ListItem property suppresses the dialog.

        So: check now, then every OPEN_STOP_DIALOG_POLL_SECONDS for up to
        OPEN_STOP_DIALOG_WAIT_SECONDS. When the dialog is up, close it (left
        alone it sits over the recovered video or Kodimate's Failed state
        and takes the remote until OK) and forward `on_open_failed()`. When
        it never shows, forward `on_external_stop('stop')`. After a newer
        play() the outcome concerns an item that is gone: it is not
        forwarded. `cancel_open_stop_watch()` ends the wait."""
        with self._state_lock:
            self._dialog_watch_token += 1
            token = self._dialog_watch_token
            play_seq = self._play_seq
            deadline = self.clock() + OPEN_STOP_DIALOG_WAIT_SECONDS
        self._check_open_stop(token, play_seq, deadline)

    def _check_open_stop(self, token, play_seq, deadline):
        with self._dialog_lock:
            with self._state_lock:
                if token != self._dialog_watch_token:
                    return
                self._dialog_watch_timer = None
            if self._failure_dialog_up():
                xbmc.executebuiltin('Dialog.Close(okdialog)')
                log.log("Playback: closed Kodi's \"Playback failed\" dialog after an open failure Kodimate is handling")
                outcome = 'open_failed'
            elif self.clock() + OPEN_STOP_DIALOG_POLL_SECONDS > deadline + 1e-9:
                outcome = 'external'
            else:
                with self._state_lock:
                    self._dialog_watch_timer = self.scheduler(
                        OPEN_STOP_DIALOG_POLL_SECONDS,
                        lambda: self._check_open_stop(token, play_seq, deadline))
                return
            with self._state_lock:
                # Done: a later check or cancel finds nothing to do.
                self._dialog_watch_token += 1
                current = play_seq == self._play_seq
        if not current:
            log.debug('Player: stop while opening resolved after a newer play; not forwarded')
            return
        session = self._session
        if session is None:
            return
        if outcome == 'open_failed':
            session.on_open_failed()
        else:
            log.debug('Player: no "Playback failed" dialog after a stop while opening: external stop')
            session.on_external_stop('stop')

    def cancel_open_stop_watch(self):
        """End a wait for Kodi's "Playback failed" dialog: no further check
        runs and nothing is forwarded. Returns only once a check already
        inside Kodi has finished, so nothing calls into Kodi after it.
        Idempotent."""
        with self._dialog_lock:
            with self._state_lock:
                self._dialog_watch_token += 1
                timer, self._dialog_watch_timer = self._dialog_watch_timer, None
            if timer is not None:
                timer.cancel()

    @staticmethod
    def _failure_dialog_up():
        """True only while okdialog is the topmost dialog and its heading is
        exactly Kodi's "Playback failed" (string 16026). Fails closed: an
        empty heading (the dialog's first frame not drawn yet, or a
        different dialog), an unreadable Kodi string or any error is False,
        so no dialog that is not surely Kodi's failure dialog is closed.
        The caller polls."""
        try:
            if not (xbmc.getCondVisibility('Window.IsActive(okdialog)')
                    and xbmc.getCondVisibility('Window.IsDialogTopmost(okdialog)')):
                return False
            # Control.GetLabel resolves against the topmost modal dialog:
            # okdialog's heading (control 1), as checked above.
            heading = xbmc.getInfoLabel('Control.GetLabel(1)')
            expected = xbmc.getLocalizedString(_KODI_STR_PLAYBACK_FAILED)
        except Exception:
            return False
        return bool(heading) and bool(expected) and heading == expected


_player = None


def get_player():
    global _player
    if _player is None:
        _player = KodimatePlayer()
    return _player


def shutdown():
    """Script exit, without creating a player: end any wait for Kodi's
    "Playback failed" dialog, then send a stop still held back by the #80
    deferral (waiting up to MIN_PLAY_TO_STOP_SECONDS) from the calling
    thread. After this no Kodimate player timer calls into Kodi (ADR 0007)."""
    if _player is not None:
        _player.cancel_open_stop_watch()
        _player.flush_deferred_stop()
