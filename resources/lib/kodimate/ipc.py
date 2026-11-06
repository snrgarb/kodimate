# -*- coding: utf-8 -*-
"""Script-side helpers over the Window(10000) refresh-IPC properties.

See docs/design/refresh-ipc.md for the property contract.
"""
import threading
import time

import xbmc
import xbmcgui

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
