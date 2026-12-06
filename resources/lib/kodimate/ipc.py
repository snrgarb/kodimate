# -*- coding: utf-8 -*-
"""Script-side helpers over the Window(10000) refresh-IPC properties.

See docs/design/refresh-ipc.md for the property contract.
"""
import json
import threading
import time

import xbmc
import xbmcgui

from . import log

_PREFIX = 'script.kodimate.'
_WINDOW_ID = 10000


def _default_window():
    return xbmcgui.Window(_WINDOW_ID)


def request_refresh(ids_or_all, ui=True, window=None):
    window = window or _default_window()
    if isinstance(ids_or_all, (list, tuple)):
        value = ','.join(str(i) for i in ids_or_all)
    else:
        value = str(ids_or_all)
    if ui:
        value += ';ui'
    window.setProperty(_PREFIX + 'refresh_request', value)


def refreshing_ids(window=None):
    window = window or _default_window()
    raw = window.getProperty(_PREFIX + 'refreshing')
    if not raw:
        return []
    return [x for x in raw.split(',') if x]


def db_generation(window=None):
    window = window or _default_window()
    raw = window.getProperty(_PREFIX + 'db_generation')
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 0


def pop_refresh_result(provider_id, window=None):
    window = window or _default_window()
    key = _PREFIX + 'refresh_result.{0}'.format(provider_id)
    value = window.getProperty(key)
    if value:
        window.setProperty(key, '')
    return value or None


def refreshed_builtin(generation, provider_ids=()):
    """The NotifyAll wake-up the service sends after a Refresh; the script
    sends the same one for a change it made itself (docs/design/refresh-ipc.md)."""
    payload = json.dumps({
        "generation": generation,
        "providers": [int(i) for i in provider_ids],
    })
    escaped = payload.replace('\\', '\\\\').replace('"', '\\"')
    return 'NotifyAll(script.kodimate,refreshed,"{0}")'.format(escaped)


def _notify_refreshed(generation):
    xbmc.executebuiltin(refreshed_builtin(generation))


def advance_generation(window=None, notify=None):
    """Advance `db_generation` and send the `refreshed` wake-up from the
    script side, for a change the service did not make (the Manage Groups
    screen's Group Overrides), so open views re-render. `notify(generation)`
    defaults to the NotifyAll builtin. Returns the new generation."""
    window = window or _default_window()
    generation = db_generation(window) + 1
    window.setProperty(_PREFIX + 'db_generation', str(generation))
    (notify or _notify_refreshed)(generation)
    return generation


class GenerationWatcher(xbmc.Monitor):
    """Wakes on the service's `NotifyAll(script.kodimate, refreshed, ...)` and
    calls `on_change(generation)` when `db_generation` actually moved (the
    JSON notification payload is ignored -- the property is the truth). See
    docs/design/refresh-ipc.md."""

    def __init__(self, on_change, window=None):
        super(GenerationWatcher, self).__init__()
        self._on_change = on_change
        self._window = window
        self._stopped = False
        self.generation = db_generation(window)

    def onNotification(self, sender, method, data):
        if self._stopped:
            return
        if sender == 'script.kodimate' and method.endswith('refreshed'):
            self.check()

    def check(self):
        if self._stopped:
            return
        generation = db_generation(self._window)
        if generation != self.generation:
            self.generation = generation
            self._on_change(generation)

    def stop(self):
        self._stopped = True


class PendingRequests(object):
    """Tracks manual (';ui') refresh requests until confirmed in flight or
    complete, to drive the "service not running" toast (docs/design/refresh-ipc.md:
    "If refreshing has not changed 10 s after a request, the script toasts").

    A request is cleared as soon as its id (or, for 'all', any id) appears in
    `refreshing`, its `db_generation` baseline changes, or a refresh_result
    arrives for it; only a request still pending after `timeout_seconds`
    triggers a timeout.
    """

    def __init__(self, timeout_seconds=10):
        self._timeout = timeout_seconds
        self._pending = {}  # key (str provider id, or 'all') -> (requested_at, generation)

    def add(self, key, now, generation):
        self._pending[str(key)] = (now, generation)

    def observe(self, refreshing, generation):
        """Clear entries confirmed in flight: a per-id request whose id is in
        `refreshing`, or the 'all' request once any id is in `refreshing` or
        `generation` has moved past its baseline (a refresh may start and
        finish within one poll tick and never be observed in `refreshing`)."""
        refreshing_set = set(refreshing)
        for key, (_, requested_generation) in list(self._pending.items()):
            if key in refreshing_set:
                del self._pending[key]
            elif key == 'all' and (refreshing_set or generation != requested_generation):
                del self._pending[key]

    def observe_result(self, provider_id):
        """Clear the pending entry for provider_id, and for 'all' if pending."""
        self._pending.pop(str(provider_id), None)
        self._pending.pop('all', None)

    def timed_out(self, now):
        """Return and remove the keys whose timeout has elapsed."""
        expired = []
        for key, (requested_at, _) in list(self._pending.items()):
            if now - requested_at > self._timeout:
                expired.append(key)
                del self._pending[key]
        return expired


# -- single running script (issue #77) ----------------------------------------
#
# Every `RunAddon(script.kodimate)` starts a new Python interpreter, so only
# Window(10000) properties are shared between two launches. The running
# script holds `instance` = "<token>;<heartbeat epoch>", refreshed by a
# heartbeat thread; a value older than INSTANCE_STALE_SECONDS belongs to a
# script that died without releasing it.
#
# `window_stack` lists the ids of the Kodimate windows that are open, bottom
# (the Guide) to top (e.g. Playback over it), for a second launch to bring
# forward (issue #83). A window registers itself on its first onInit and
# unregisters when it closes. `front_window` is always the top of that list,
# or empty: it never names a window that has closed.

INSTANCE_STALE_SECONDS = 30
INSTANCE_HEARTBEAT_SECONDS = 5
# How long a launch waits after writing its token before re-reading it: long
# enough for a second launch that saw the lock empty at the same moment to
# have written its own token over ours.
INSTANCE_SETTLE_SECONDS = 0.4
_INSTANCE_KEY = _PREFIX + 'instance'
_FRONT_WINDOW_KEY = _PREFIX + 'front_window'
_WINDOW_STACK_KEY = _PREFIX + 'window_stack'


class InstanceLock(object):
    def __init__(self, token, clock=None, window=None, heartbeat_seconds=INSTANCE_HEARTBEAT_SECONDS,
                 sleep=None):
        self._token = token
        self._clock = clock or time.time
        self._sleep = sleep or time.sleep
        self._window = window
        self._heartbeat_seconds = heartbeat_seconds
        self._stop = threading.Event()
        self._thread = None

    def _win(self):
        return self._window or _default_window()

    def _holder(self):
        raw = self._win().getProperty(_INSTANCE_KEY)
        token, _, beat = raw.partition(';')
        try:
            return token, float(beat)
        except ValueError:
            return None, None

    def _write(self):
        self._win().setProperty(_INSTANCE_KEY, '{0};{1}'.format(self._token, int(self._clock())))

    def acquire(self):
        """True when this launch may run; False while another live Kodimate
        script holds the lock."""
        token, beat = self._holder()
        if token and token != self._token and self._clock() - beat < INSTANCE_STALE_SECONDS:
            return False
        self._write()
        # Two launches can both find the lock free and both write their
        # token; the property keeps whichever was written last. Reading it
        # back at once would only ever see our own write, so wait for any
        # concurrent writer to land first: only the token still there after
        # the settle wins, and the other launch backs off.
        self._sleep(INSTANCE_SETTLE_SECONDS)
        if self._holder()[0] != self._token:
            return False
        # Windows a dead instance left registered are long gone.
        _write_window_stack([], self._win())
        return True

    def heartbeat(self):
        if self._holder()[0] == self._token:
            self._write()

    def start_heartbeat(self):
        self._thread = threading.Thread(target=self._heartbeat_loop, name='kodimate-instance-heartbeat')
        self._thread.daemon = True
        self._thread.start()

    def _heartbeat_loop(self):
        while not self._stop.wait(self._heartbeat_seconds):
            self.heartbeat()

    def release(self):
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(5.0)
        if self._holder()[0] == self._token:
            window = self._win()
            window.setProperty(_INSTANCE_KEY, '')
            _write_window_stack([], window)


def instance_running(window=None, clock=None):
    """True while a live Kodimate script holds the InstanceLock: a token with
    a heartbeat younger than INSTANCE_STALE_SECONDS. Read-only, for callers
    (the plugin source) that hand off to the script rather than run it."""
    raw = (window or _default_window()).getProperty(_INSTANCE_KEY)
    token, _, beat = raw.partition(';')
    try:
        beat = float(beat)
    except ValueError:
        return False
    return bool(token) and (clock or time.time)() - beat < INSTANCE_STALE_SECONDS


def open_window_ids(window=None):
    """Ids of the open Kodimate windows, bottom to top."""
    raw = (window or _default_window()).getProperty(_WINDOW_STACK_KEY)
    ids = []
    for part in raw.split(','):
        try:
            ids.append(int(part))
        except ValueError:
            pass
    return ids


def _write_window_stack(ids, window):
    window.setProperty(_WINDOW_STACK_KEY, ','.join(str(i) for i in ids))
    window.setProperty(_FRONT_WINDOW_KEY, str(ids[-1]) if ids else '')


def register_window(window_id, window=None):
    """A Kodimate window has opened on top of the others."""
    window = window or _default_window()
    window_id = int(window_id)
    ids = [i for i in open_window_ids(window) if i != window_id]
    ids.append(window_id)
    _write_window_stack(ids, window)


def unregister_window(window_id, window=None):
    """A Kodimate window has closed (idempotent)."""
    window = window or _default_window()
    ids = open_window_ids(window)
    if int(window_id) in ids:
        _write_window_stack([i for i in ids if i != int(window_id)], window)


def register_current_window(window=None):
    """Called from a Kodimate window's first onInit, when doModal() has just
    made it the active window: register it and return its id (None if Kodi
    can't say). Never on a later onInit: by the time that callback runs,
    another window may already be active (bring_to_front activates several
    in a row)."""
    try:
        window_id = int(xbmcgui.getCurrentWindowId())
    except Exception:
        return None
    register_window(window_id, window=window)
    return window_id


def bring_to_front(window=None, execute=None):
    """Second launch: activate the running script's windows instead of
    starting another one. False when no window is open.

    Every open window is activated, bottom to top, not just the top one.
    After Home, Kodi's window history is [Home]: ActivateWindow(Playback)
    alone would make Playback's close() (Kodi's PreviousWindow) go back to
    Home, stranding the Guide's modal loop off screen (issue #83).
    Activating the Guide first and then Playback rebuilds the history as
    [Home, Guide, Playback]. Kodi's ActivateWindow builtin skips a window
    that is already active."""
    window = window or _default_window()
    ids = [str(i) for i in open_window_ids(window)]
    if not ids:
        # A running 0.3.0 script publishes only front_window.
        legacy = window.getProperty(_FRONT_WINDOW_KEY)
        ids = [legacy] if legacy else []
    if not ids:
        return False
    execute = execute or xbmc.executebuiltin
    for window_id in ids:
        execute('ActivateWindow({0})'.format(window_id))
    return True


# -- Play and Guide requests to a running Kodimate (issue #91) ---------------
#
# A Widget tile selected while Kodimate runs (docs/spec/kodimate-widgets.md):
# the plugin writes `play_request` = "<play|guide>;<channel id>;<epoch>" and
# sends `NotifyAll(script.kodimate, play_request)`. The running script's
# RequestRouter takes the request once (it clears the property) and hands it
# to its topmost window that handles that kind: a Playback window zaps, the
# Live TV view plays (Guide's OK) or focuses the Channel. A request older
# than REQUEST_STALE_SECONDS when it is read is dropped: its tap is long
# gone (a notification nobody heard, a script that was starting up).

REQUEST_STALE_SECONDS = 10
REQUEST_KINDS = ('play', 'guide')
_REQUEST_KEY = _PREFIX + 'play_request'
_REQUEST_METHOD = 'play_request'


def post_request(kind, channel_id, window=None, clock=None, execute=None):
    """Plugin side: ask the running Kodimate to play ('play') or focus in
    the Live TV view ('guide') the Channel with table id `channel_id`."""
    if kind not in REQUEST_KINDS:
        raise ValueError(kind)
    window = window or _default_window()
    window.setProperty(_REQUEST_KEY, '{0};{1};{2:.3f}'.format(
        kind, int(channel_id), (clock or time.time)()))
    (execute or xbmc.executebuiltin)('NotifyAll(script.kodimate,{0})'.format(_REQUEST_METHOD))


def _read_request(window):
    """(kind, channel id, posted epoch) of the posted request, or None
    (nothing posted, or a garbled value)."""
    parts = window.getProperty(_REQUEST_KEY).split(';')
    if len(parts) != 3 or parts[0] not in REQUEST_KINDS:
        return None
    try:
        return parts[0], int(parts[1]), float(parts[2])
    except ValueError:
        return None


def take_request(window=None, clock=None):
    """Consume the posted request: (kind, channel id) when it is fresh,
    else None. The property is cleared either way, so a request is acted
    on at most once and a stale or garbled one never lingers."""
    window = window or _default_window()
    if not window.getProperty(_REQUEST_KEY):
        return None
    request = _read_request(window)
    window.setProperty(_REQUEST_KEY, '')
    if request is None:
        return None
    kind, channel_id, posted = request
    if (clock or time.time)() - posted > REQUEST_STALE_SECONDS:
        return None
    return kind, channel_id


class RequestWatcher(xbmc.Monitor):
    """Calls `on_request()` on `NotifyAll(script.kodimate, play_request)`."""

    def __init__(self, on_request):
        super(RequestWatcher, self).__init__()
        self._on_request = on_request
        self._stopped = False

    def onNotification(self, sender, method, data):
        if self._stopped:
            return
        if sender == 'script.kodimate' and method.endswith(_REQUEST_METHOD):
            self._on_request()

    def stop(self):
        self._stopped = True


class RequestRouter(object):
    """In the running script: hands each posted request to the topmost open
    window that handles its kind. Windows add themselves on their first
    onInit and remove themselves when they close, so the stack mirrors the
    window stack: Playback (handles 'play') over the Live TV view (handles
    'play' and 'guide'). A request no open window handles is taken and
    dropped, and Kodimate is only brought to the front."""

    def __init__(self, window=None, clock=None, front=None, watcher_cls=None):
        self._window = window
        self._clock = clock
        self._front = front
        self._watcher_cls = watcher_cls or RequestWatcher
        self._lock = threading.Lock()
        self._handlers = []
        self._watcher = None

    def add(self, kinds, callback):
        """Register `callback(kind, channel_id)` for `kinds` on top of the
        stack; returns the token for remove()."""
        token = (tuple(kinds), callback)
        with self._lock:
            self._handlers.append(token)
            if self._watcher is None:
                self._watcher = self._watcher_cls(self.check)
        return token

    def remove(self, token):
        """Idempotent."""
        with self._lock:
            if token in self._handlers:
                self._handlers.remove(token)
            if not self._handlers and self._watcher is not None:
                self._watcher.stop()
                self._watcher = None

    def reset(self):
        """Forget every handler (tests)."""
        with self._lock:
            del self._handlers[:]
            if self._watcher is not None:
                self._watcher.stop()
                self._watcher = None

    @property
    def watcher(self):
        return self._watcher

    def check(self):
        """Take the posted request, if any, and dispatch it. Runs the
        handler outside the router's lock: the Live TV view's handler opens
        the Playback window, which blocks until it closes. True when a
        window got the request."""
        window = self._window or _default_window()
        with self._lock:
            if not self._handlers:
                return False
            taken = take_request(window, self._clock)
            if taken is None:
                return False
            kind, channel_id = taken
            target = None
            for kinds, callback in reversed(self._handlers):
                if kind in kinds:
                    target = callback
                    break
        if target is None:
            log.log('Kodimate: {0} request for channel {1}: no open window handles it'.format(
                kind, channel_id))
            (self._front or bring_to_front)()
            return False
        target(kind, channel_id)
        return True


request_router = RequestRouter()
