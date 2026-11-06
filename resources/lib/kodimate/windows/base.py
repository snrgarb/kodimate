# -*- coding: utf-8 -*-
"""BaseWindow: thin xbmcgui.WindowXML wrapper (script.plexmod BaseWindow pattern)."""
import xbmcaddon
import xbmcgui


class BaseWindow(xbmcgui.WindowXML):
    xmlFile = ''
    theme = 'Main'
    res = '1080i'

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

    def _after_modal(self):
        """The modal loop ended, by close() or not: stop every background
        thread and timer that could touch this window's controls. Kodi frees
        them once the script ends, and a call into a freed control
        segfaults Kodi (the 10:46 crash, issue #80 investigation)."""
