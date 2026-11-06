import os
import sys

_ADDON_PATH = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_ADDON_PATH, 'resources', 'lib'))
_STRINGS_PO = os.path.join(_ADDON_PATH, 'resources', 'language', 'resource.language.en_gb',
                           'strings.po')

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

from kodimate import autoplay, db, l10n, log, providers
from kodimate.windows.guide import GuideWindow
from kodimate.windows.playback import PlaybackWindow
from kodimate.windows.providers import ProvidersWindow


def run():
    log.log("Kodimate script started")
    addon = xbmcaddon.Addon()
    if not l10n.strings_loaded(addon, _STRINGS_PO):
        # Issue #78: Kodi has not loaded strings.po in this process (add-on
        # copied in while Kodi ran); every label would be blank.
        log.log("Kodimate strings not loaded by Kodi; asking user to restart Kodi",
                xbmc.LOGWARNING)
        xbmcgui.Dialog().ok(l10n.RESTART_HEADING, l10n.RESTART_MESSAGE)
        return
    profile = xbmcvfs.translatePath(addon.getAddonInfo('profile'))
    conn = db.open_db(os.path.join(profile, 'kodimate.db'))
    try:
        arg = sys.argv[1] if len(sys.argv) > 1 else None
        if arg == 'providers':
            ProvidersWindow.open(conn=conn)
            return
        if providers.count_enabled(conn) == 0:
            ProvidersWindow.open(conn=conn)
        else:
            if addon.getSettingBool('autoplay_last_channel'):
                snapshot = autoplay.startup_snapshot(conn)
                if snapshot is not None:
                    PlaybackWindow.open(
                        conn=conn, snapshot=snapshot,
                        open_list_on_init=addon.getSettingBool('autoplay_overlay_list'),
                    )
        GuideWindow.open(conn=conn, focus_channel_id=autoplay.last_channel_id(conn))
    finally:
        conn.close()


if __name__ == '__main__':
    try:
        run()
    except Exception:
        log.log("Kodimate script failed", xbmc.LOGERROR)
        raise
