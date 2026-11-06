# Kodimate widgets (home-screen content for skins)

Status: accepted 2026-11-06 (user: "use kodimate widgets").
Target: Arctic Fuse 3 on the HTPC (kodi-cb1, Kodi 22); must work with any skin that takes `plugin://` widget paths (Estuary, AF2/3, Nimbus…).

## Problem

The user has a "Kodimate" shortcut on Arctic Fuse 3's home menu. When it is highlighted the home screen is empty (`~/projects/kodimate-work/ui-review/screenshots/af3-home.png`). Skins fill a home item's rows from a content path, almost always a `plugin://` directory. Kodimate is only an `xbmc.python.script`, so it has no content path to give the skin.

## Solution

Kodimate also becomes a **plugin source** (a second `xbmc.python.pluginsource` extension in the same add-on, library `plugin.py`, `<provides>video</provides>`). It serves read-only directories of Channels that skins show as widgets. Selecting a tile hands off to the Kodimate script, which plays the Channel in its own player (ADR 0006); the plugin never plays anything itself.

Widgets (paths are stable API; the user types them into the skin's widget editor):

| Widget | Path | Content | Order |
|---|---|---|---|
| Favourites | `plugin://script.kodimate/?widget=favourites` | Favourite Channels | Favourite order |
| On now | `plugin://script.kodimate/?widget=on_now` | Channels with a Programme airing now, all enabled Providers | Channel Number |
| Recent | `plugin://script.kodimate/?widget=recent` | Channels the user last watched, most recent first, max 20 | last watched |

All three exclude Hidden, Stale, Disabled and Deleted, like the Guide. `on_now` is capped at 50 items.

A root listing `plugin://script.kodimate/` lists, first, a non-folder item **Open Kodimate** (`?action=open`), then the three widgets as folders, so skins' "browse for a widget" pickers find them without typing. Open Kodimate is there because Kodi's `RunAddon(script.kodimate)` and the Video add-ons browser now open this root rather than the script (ADR 0008): selecting it runs `RunScript(script.kodimate)`, or brings a running Kodimate to the front (`ipc.bring_to_front`) the way a second launch does. (Changed 2026-11-06 in W3 #92; the root originally listed only the widgets.)

### Tile content

Each item is a non-folder video ListItem:

- **Label:** the airing Programme's title, or "No information" when there is none. **Label2:** "<number> <channel name>".
- **Art:** `thumb` and `landscape` = the Programme's image, falling back to the Channel logo; `icon` and `clearlogo` = the Channel logo; `poster` is not set.
- **Info (InfoTagVideo):** title = Programme title, plot = description, `tvshowtitle` = channel name, duration = Programme length. Progress is a resume point (elapsed, total) so skins draw their normal progress bar (`ListItem.PercentPlayed`).
- **Properties:** `kodimate.channel_id`, `kodimate.start` and `kodimate.end` (local "HH:MM"), `kodimate.live` = 1 while airing, and `kodimate.next` = "Next: <title> (HH:MM)" when known.
- **Context menu:** "Open in Guide" (opens the Live TV view focused on that Channel without playing it).

### Selecting a tile

The item path is `plugin://script.kodimate/?action=play&channel=<channel id>`, with IsPlayable unset, so Kodi runs the plugin rather than expecting a stream. The plugin then:

- **Kodimate not running** (no live `InstanceLock`): `RunScript(script.kodimate, play, <channel id>)`. `default.py` gains a `play <id>` argument, which opens the PlaybackWindow for that Channel (the same path startup autoplay uses, including its Live TV view underneath) instead of the autoplay snapshot.
- **Kodimate running:** posts a **Play request** to the running instance (a Window(10000) property plus a `NotifyAll` notification, the same shape as the Refresh request in `ipc.request_refresh`). The running instance zaps to the Channel the way the Guide's OK does, and brings itself to the front (`ipc.bring_to_front`). No second Playback Session ever starts (issue #77).
- **Unknown or gone Channel** (deleted, Stale, Provider disabled): a notification "Channel not available" and nothing else.

"Open in Guide" uses the same two paths with `guide <id>` / a Guide request.

### Freshness

- The plugin ends directories with `cacheToDisc=False`.
- Kodi re-reads a widget only when its path changes or the window reloads. The service sets `Window(10000).Property(kodimate.widgets)` to a token that changes at every Generation change and at each minute a Programme boundary passes for a Favourite or on-now Channel (at most once a minute). Each widget path gains a `&reload=$INFO[Window(Home).Property(kodimate.widgets)]` suffix where the skin allows it. For AF3 the setup notes say how to add it; ticket W4 confirms whether AF3's widget editor accepts `$INFO` or needs its own reload mechanism.
- A widget build must take under 300 ms for 50 items on the HTPC, read-only, over the WAL database (ADR 0003). It must never trigger a Refresh.

### Recent

**Recent** is a new domain term: the Channels whose Playback Sessions most recently reached Playing, newest first, one entry per Channel, keyed by Channel Key (so it survives Refresh like Overrides). It is stored in a new `channel_history` table (provider_id, channel_key, last_played_at), capped at 50 rows, and written when a Playback Session enters Playing. Catch-up sessions count against the Channel.

The Recent rail item from the wireframe (D3 in `live-tv-wireframe-v2.md`) is **not** part of this spec; it can reuse this table later.

## Out of scope

- Widgets for Catch-up programmes or search.
- Any skin edits shipped by Kodimate. Kodimate only provides paths; the user, or this project's TV agent for the user's own setup, adds them in the skin.
- Kodi PVR integration (ADR 0004 stands).

## Acceptance (whole feature)

- [ ] The three paths list the right Channels with the tile content above; the root lists the three widgets.
- [ ] Selecting a tile plays the Channel in Kodimate's player, from both "not running" and "running"; never two sessions.
- [ ] Widgets update after a Refresh and when the airing Programme changes.
- [ ] On the HTPC, the AF3 Kodimate home item shows Favourites and On now rows, verified with screenshots.
- [ ] CONTEXT.md: **Widget**, **Play request**, **Recent** added; ADR for "add-on is both script and plugin source" (why not a separate plugin add-on: one id, one database, one settings set).

## Tickets

1. W1: Plugin source and the Favourites widget, with tap-to-play when Kodimate is not running (tracer bullet; also proves `plugin://script.kodimate/` resolves on Kodi 22).
2. W2: Play/Guide requests to a running Kodimate (handoff when already open; Open in Guide).
3. W3: On now widget and the root listing.
4. W4: Widget freshness (service token, reload suffix), AF3 setup on the HTPC, and setup notes in `docs/`.
5. W5: Recent: `channel_history` and the Recent widget.
