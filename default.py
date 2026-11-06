import os
import sys
import uuid

_ADDON_PATH = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_ADDON_PATH, 'resources', 'lib'))
_STRINGS_PO = os.path.join(_ADDON_PATH, 'resources', 'language', 'resource.language.en_gb',
                           'strings.po')

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

from kodimate import autoplay, db, ipc, l10n, log, player, providers
from kodimate.windows.guide import GuideWindow
from kodimate.windows.playback import PlaybackWindow
from kodimate.windows.providers import ProvidersWindow

_STR_ALREADY_RUNNING = 32145


def run():
    log.log("Kodimate script started")
    if not l10n.strings_loaded(xbmcaddon.Addon(), _STRINGS_PO):
        # Issue #78: Kodi has not loaded strings.po in this process (add-on
        # copied in while Kodi ran); every label would be blank.
        log.log("Kodimate strings not loaded by Kodi; asking user to restart Kodi",
                xbmc.LOGWARNING)
        xbmcgui.Dialog().ok(l10n.RESTART_HEADING, l10n.RESTART_MESSAGE)
        return
    arg = sys.argv[1] if len(sys.argv) > 1 else None
    if arg == 'providers':
        # Settings > Manage providers, usually from inside the running
        # Kodimate: no Playback Session, so no single-instance lock.
        _run_providers()
        return
    instance = ipc.InstanceLock(uuid.uuid4().hex)
    if not instance.acquire():
        # One Kodimate script, so one Playback Session, at a time (issue #77).
        log.log("Kodimate already running: bringing it to the front, no second Playback Session")
        if not ipc.bring_to_front():
            # Nothing published to activate (e.g. only the providers screen
            # is up): say so rather than do nothing visible.
            xbmcgui.Dialog().notification(
                'Kodimate', xbmcaddon.Addon().getLocalizedString(_STR_ALREADY_RUNNING))
        return
    instance.start_heartbeat()
    try:
        _run_main()
    finally:
        try:
            # Issue #80: a stop held back right after a play still goes out,
            # from this thread, before the script ends; and no player timer
            # calls into Kodi after it (ADR 0007).
            player.shutdown()
        finally:
            instance.release()


def _open_db():
    addon = xbmcaddon.Addon()
    profile = xbmcvfs.translatePath(addon.getAddonInfo('profile'))
    return addon, db.open_db(os.path.join(profile, 'kodimate.db'))


def _run_providers():
    _, conn = _open_db()
    try:
        ProvidersWindow.open(conn=conn)
    finally:
        conn.close()


def _run_main():
    addon, conn = _open_db()
    try:
        if providers.count_enabled(conn) == 0:
            ProvidersWindow.open(conn=conn)
            if providers.count_enabled(conn) == 0:
                # Back from the first-run Providers screen with nothing
                # added: an empty Guide is useless, so leave.
                log.log("Kodimate: no enabled providers after the Providers screen; exiting")
                return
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
