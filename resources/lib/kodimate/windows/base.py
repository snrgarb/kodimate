# -*- coding: utf-8 -*-
"""BaseWindow: thin xbmcgui.WindowXML wrapper (script.plexmod BaseWindow pattern)."""
import threading

import xbmcaddon
import xbmcgui

from .. import ipc


class BaseWindow(xbmcgui.WindowXML):
    xmlFile = ''
    theme = 'Main'
    res = '1080i'
    # Kodi window id, set while this window is registered as open (issue #83).
    _registered_id = None

    def __init__(self, *args, **kwargs):
        for key, value in kwargs.items():
            setattr(self, key, value)
        super(BaseWindow, self).__init__(*args)

    @classmethod
    def open(cls, **kwargs):
        path = xbmcaddon.Addon().getAddonInfo('path')
        window = cls(cls.xmlFile, path, cls.theme, cls.res, **kwargs)
        try:
            window.doModal()
        finally:
            window._after_modal()
        return window

    def close(self):
        self._stop_background_work()
        super(BaseWindow, self).close()

    def _after_modal(self):
        """The modal loop ended, by close() or not: stop every background
        thread and timer that could touch this window's controls. Kodi frees
        them once the script ends, and a call into a freed control
        segfaults Kodi (the 10:46 crash, issue #80 investigation)."""
        self._stop_background_work()

    def _stop_background_work(self):
        """Idempotent. Under the window's `_lock` (when it has one): a timer
        or notification already waiting on the lock then sees `_closed` and
        returns without touching a control. Marks the window closed,
        unregisters it, then runs `_stop_window_work()`."""
        lock = getattr(self, '_lock', None) or threading.RLock()
        with lock:
            self._closed = True
            self._unregister_open()
            self._stop_window_work()

    def _stop_window_work(self):
        """Subclass hook: stop this window's own timers, threads and
        watchers. Caller holds the window lock; must be idempotent."""

    def _register_open(self):
        """First onInit only: this window is now the top open Kodimate
        window, the one a second launch brings forward (issues #77, #83)."""
        if self._registered_id is None:
            self._registered_id = ipc.register_current_window()

    def _unregister_open(self):
        """The window closed: it must never be brought forward again.
        Idempotent."""
        window_id, self._registered_id = self._registered_id, None
        if window_id is not None:
            ipc.unregister_window(window_id)
