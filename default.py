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

from kodimate import autoplay, channels, db, ipc, l10n, log, playback, player, providers
from kodimate.windows.guide import GuideWindow
from kodimate.windows.playback import PlaybackWindow
from kodimate.windows.providers import ProvidersWindow

_STR_ALREADY_RUNNING = 32145
_STR_NOT_AVAILABLE = 32148


def parse_request(argv):
    """('play'|'guide', channel id) for `RunScript(script.kodimate, play|guide,
    <id>)` (a Widget tile handing off, docs/spec/kodimate-widgets.md), else
    None. A malformed id gives id None: the Channel is then not available."""
    if len(argv) < 2 or argv[1] not in ('play', 'guide'):
        return None
    try:
        channel_id = int(argv[2])
    except (IndexError, ValueError):
        channel_id = None
    return argv[1], channel_id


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
        _run_main(parse_request(sys.argv))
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


def _run_main(request=None):
    addon, conn = _open_db()
    try:
        if request is not None:
            _run_request(addon, conn, *request)
            return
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
        # The last-opened list with the Groups list showing, not All channels
        # (tens of thousands of rows with a large Provider).
        GuideWindow.open(conn=conn, focus_channel_id=autoplay.last_channel_id(conn),
                         restore_last_list=True, start_in_groups=True)
    finally:
        conn.close()


def _run_request(addon, conn, action, channel_id):
    """`play <id>`: the startup autoplay path for that Channel (Playback,
    then the Live TV view on the last-watched Channel). `guide <id>`: the
    Live TV view focused on it, nothing played."""
    key = channels.available_channel_key(conn, channel_id)
    snapshot = playback.load_snapshot(conn, *key) if key is not None else None
    if snapshot is None:
        log.log("Kodimate: {0} request for channel {1}: not available".format(action, channel_id))
        xbmcgui.Dialog().notification('Kodimate', addon.getLocalizedString(_STR_NOT_AVAILABLE))
        return
    if action == 'play':
        PlaybackWindow.open(conn=conn, snapshot=snapshot, open_list_on_init=False)
        channel_id = autoplay.last_channel_id(conn)
    # The last-opened list, or the channel's own group when it is not in it.
    GuideWindow.open(conn=conn, focus_channel_id=channel_id,
                     restore_last_list=True, focus_must_show=True)


if __name__ == '__main__':
    try:
        run()
    except Exception:
        log.log("Kodimate script failed", xbmc.LOGERROR)
        raise
