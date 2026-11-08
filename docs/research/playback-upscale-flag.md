# Flagging a Playback for upscaling to a patched Kodi core

Date: 2026-11-08 · Ticket: #99 (map #96)

Question: through which mechanism can Kodimate mark a Playback (live or Catch-up) so that a
locally patched kodi-cb1 core can tell "upscale this one" apart from every other video? What
can the core see at the point where the renderer is configured, does the
`inputstream.ffmpegdirect` path keep the mark, and how does Kodimate start Playback today?

## Verified against

- Kodi 22.0-RC1 source tree, `~/projects/kodi-src/piers` (`version.txt`: `VERSION_MAJOR 22`,
  `VERSION_TAG RC1`). This is a source snapshot without git metadata and without the CB1
  patches. The CB1 work lives outside these files: `kodi-standalone-dv-patch/patches/kodi/`
  touches none of the files cited below, and neither do the fork's
  `packages/mediacenter/kodi/patches` (checked by grep, 2026-11-08). Line numbers below are
  from this tree.
- `~/projects/kodi-standalone-dv-patch/packaging/kodi-cb1/PKGBUILD` (the HTPC build's CMake
  flags).
- Kodimate at `5df234c`: `resources/lib/kodimate/player.py`,
  `resources/lib/kodimate/playback.py`, `docs/adr/0006-xbmc-player-direct.md`,
  `docs/adr/0007-stop-fully-before-reopening.md`.

No device test was run for this ticket. Everything below is read from source.

## Summary

1. **Use a ListItem property, read by the patch in one place:
   `CApplicationPlayerCallback::RequestVideoSettings(const CFileItem&)`.** Kodimate sets e.g.
   `kodimate.upscale` on the ListItem it already builds for every Attempt. The patch copies it
   into a new, non-persisted field on `CVideoSettings`. From there Kodi's existing plumbing
   carries it to every renderer (`CBaseRenderer::m_videoSettings`) and to
   `CVideoPlayerVideo` (via `CProcessInfo`), on every open, including an in-place
   replace by another add-on's item.
2. **The property survives both playback paths.** `VideoPlayer` keeps the whole `CFileItem` as
   `m_item`. `inputstream.ffmpegdirect` only receives a filtered copy of the properties named in
   its `listitemprops`, so an extra key is invisible to it and does it no harm.
3. **No per-file "scaling method" hook can be driven by Kodimate.** Scaling method lives in
   `CVideoSettings::m_ScalingMethod` and is stored per file in the video DB `settings` table.
   But no Python API or JSON-RPC method sets it (there is no `Player.SetVideoSettings`), and
   the DB key is the item path. Kodimate's paths change per Attempt (redirect-resolved edge
   URLs, Catch-up timestamps, pipe headers). That path is not a usable contract, but the
   **plumbing** behind it (`RequestVideoSettings` → `SetVideoSettings` → renderer) is exactly
   where the patch should hook in.
4. **Everything else is worse.** `play()` options (`windowed`), `VideoInfoTag` fields, global
   Kodi settings, window properties, URL markers and named player cores are each either
   invisible to the renderer, global and racy, sent to the provider, or not reachable from
   `xbmc.Player().play()`. See the table below.
5. **Side finding for #96:** the HTPC build is `-DCORE_PLATFORM_NAME=gbm
   -DAPP_RENDER_SYSTEM=gles`. With VA-API that means `CRendererVAAPIGLES` (a
   `CLinuxRendererGLES`) or one of the DRM-PRIME renderers. `CRendererDRMPRIME` (direct to a
   display plane) supports no scaling method at all, so the patch can only act on the GLES
   renderer path. Which one actually runs on the HTPC for 720p/1080i is for the renderer
   research ticket.

## 1. How Kodimate starts Playback today

Every Attempt (first try, Retry, Reconnect, Live Form fallback) goes through one call,
`PlaybackSession` → `KodimatePlayer.play()`:

- `playback.py:757-778`: the session decides once per Attempt (`uses_inputstream`,
  `playback.py:345-349`) whether this Attempt plays natively or through ffmpegdirect.
  - **Native** (live by default, and Catch-up when ffmpegdirect is not enabled):
    `_native_mime_and_properties` returns only a MIME type (`video/mp2t` or
    `application/x-mpegURL`) and **no properties** (`playback.py:155-159`). The URL is
    redirect-resolved first (ADR 0006, #81).
  - **ffmpegdirect timeshift** (live, with the user's timeshift setting on):
    `_TIMESHIFT_PROPERTIES` (`playback.py:137-142`): `inputstream`,
    `inputstream.ffmpegdirect.stream_mode=timeshift`, `is_realtime_stream`, `open_mode=ffmpeg`,
    plus `manifest_type=hls` for `.m3u8`.
  - **ffmpegdirect catchup** (Catch-up, with ffmpegdirect enabled): `_CATCHUP_PROPERTIES` plus
    the catch-up keys (`default_url`, `programme_start_time`/`end_time`,
    `catchup_url_format_string`, `catchup_buffer_*`, `timezone_shift`, …,
    `playback.py:838-909`).
- `player.py:171-204`, `KodimatePlayer.play(url, headers, mime_type, properties)`:
  - builds `target = url + '|' + urlencode(headers)` when there are headers;
  - `item = xbmcgui.ListItem(path=target)`; `setMimeType` + `setContentLookup(False)` when a
    MIME type is given; `item.setProperty(key, value)` for each property;
  - `xbmc.Player.play(target, item, windowed=True)`.

So there is exactly one place, `KodimatePlayer.play()`, through which every Kodimate Playback
reaches Kodi, and it always builds a fresh `ListItem`. It sets no `VideoInfoTag`. Nothing else
in Kodimate calls `xbmc.Player.play` (ADR 0007 addendum: "One `play()` at a time, and no
`PlayList` calls").

## 2. What the core carries from `play()` to the renderer

Traced in the piers tree:

| Step | Where | What happens to ListItem properties |
| --- | --- | --- |
| `ListItem.setProperty` | `interfaces/legacy/ListItem.cpp:225-262` | Key is **lower-cased**. A few keys are special (`startoffset`, `mimetype`, `totaltime`, `resumetime`, `specialsort`, `fanart_image`). Anything else is stored as a `CGUIListItem` property. |
| `Player.play(url, listitem, windowed)` | `interfaces/legacy/Player.cpp:92-119` | `windowed` goes to a global (`CMediaSettings::SetMediaStartWindowed`). The ListItem's `CFileItem` is **copied** (`new CFileItem(*listitem->item)`) and posted as `TMSG_MEDIA_PLAY` (param2 = 0). |
| copy | `guilib/GUIListItem.cpp:204` (`operator=`) | `m_mapProperties` is copied with the item. |
| `TMSG_MEDIA_PLAY` | `PlayListPlayer.cpp:963-985` | param2 == 0 → `g_application.PlayFile(*item, "", …)` directly (no playlist parsing). |
| `CApplication::PlayFile` | `application/Application.cpp:2091-2148` | `CApplicationPlay::GatherPlaybackDetails` resolves the path and start options on its own copy (`ApplicationPlay.cpp:43-170`); properties are untouched. Then `appPlayer->OpenFile(resolvedItem, options, …)`. |
| `CApplicationPlayer::OpenFile` | `application/ApplicationPlayer.cpp:87-150` | If a `VideoPlayer` is already playing, it is **reused** (no close) unless the player name or disc type differs. Then `player->OpenFile(item, options)`. |
| `CVideoPlayer::OpenFile` | `cores/VideoPlayer/VideoPlayer.cpp:827-857` | Fresh player: `m_item = file`. Running player: the item is queued as `CDVDMsgOpenFile`, and the player thread later does `m_item = msg.GetItem()` (`:3114`) followed by `Prepare()` (`:3135`). |
| `CVideoPlayer::Prepare` | `VideoPlayer.cpp:1424-1446` | Copies `m_item` and submits `cb->RequestVideoSettings(fileItem)` on the outbound-events thread, **before** `OpenInputStream()`. |
| `RequestVideoSettings` | `application/ApplicationPlayerCallback.cpp:509-527` | Loads the stored per-file `CVideoSettings` from the video DB, or the defaults, then `appPlayer->SetVideoSettings(vs)`. **This is the last place that has both the `CFileItem` and the `CVideoSettings` in hand.** |
| `CVideoPlayer::SetVideoSettings` | `VideoPlayer.cpp:6045-6048` | `m_processInfo->SetVideoSettings(settings)` and `m_renderManager.SetVideoSettings(settings)`. |
| `CRenderManager` | `VideoRenderers/RenderManager.cpp:80-86`, `:176-195` | Forwards to the live renderer. On (re)configure, a newly created renderer gets `m_playerPort->GetVideoSettings()` before `Configure()`. |
| renderer | `BaseRenderer.cpp:531-534` | `m_videoSettings = settings` for every `CBaseRenderer` subclass. `CLinuxRendererGLES` reads `m_videoSettings.m_ScalingMethod` at configure (`LinuxRendererGLES.cpp:204`) and re-checks it each update (`:714-726`), so a later change re-initialises the scaler. The GL renderer does the same (`LinuxRendererGL.cpp:246`, `:789-853`). |
| decode side | `VideoPlayerVideo.cpp:1018` | `CVideoPlayerVideo` reads the same `CProcessInfo` settings, for example the deinterlace method. |

What the renderer does **not** have: the `CFileItem`. `CRenderManager` talks to the player only
through `IRenderMsg` (`RenderManager.h:49-63`), whose only data getter is
`GetVideoSettings()`. **`CVideoSettings` is the existing per-Playback channel from the item to
the renderer.** A flag carried any other way needs new interface plumbing in the patch.

### The ffmpegdirect path

- `CInputStreamAddon` builds the addon's `INPUTSTREAM_PROPERTY` from **only** the keys listed in
  the addon's `@listitemprops` (`DVDInputStreams/InputStreamAddon.cpp:66-70`, `:161-168`). An
  unrelated key such as `kodimate.upscale` is simply not forwarded. ffmpegdirect never sees it,
  so it cannot be rejected or mangled there.
- `VideoPlayer`'s own `m_item` is the unfiltered item, the same as on the native path. Prepare
  and `RequestVideoSettings` run identically. Catch-up seeks in ffmpegdirect's catchup mode
  are demux seeks inside the open stream, not a new `OpenFile`, so the item, and the flag,
  stay as they were for the whole Attempt.

**Conclusion: a ListItem property reaches the core identically on the native, timeshift and
catchup paths.**

## 3. The existing per-file scaling method

- `ESCALINGMETHOD` (`cores/VideoSettings.h`) holds `NEAREST` … `LANCZOS3`, `SINC8`, `AUTO`,
  `SPLINE36(_FAST)`, plus hardware/software entries. The value sits in
  `CVideoSettings::m_ScalingMethod`.
- The defaults come from `guisettings.xml` `<defaultvideosettings><scalingmethod>`
  (`settings/MediaSettings.cpp:68-70`, `:206`). This is not a registered setting, so JSON-RPC
  `Settings.SetSettingValue` cannot reach it.
- Per-file values sit in the video DB `settings` table, keyed by `idFile`
  (`video/VideoDatabase.cpp:5477-5548`). `GetFileId(CFileItem)` uses the `VideoInfoTag` path,
  or else the item path (`:1015-1029`). `StoreVideoSettings` writes a row at the end of every
  file whose settings differ from the defaults, and `AddFile`s the path when needed
  (`ApplicationPlayerCallback.cpp:529-545`, `VideoDatabase.cpp:5545-5548`).
- The only writer is the GUI: `GUIDialogVideoSettings` lists the methods the renderer
  `Supports()` (`video/dialogs/GUIDialogVideoSettings.cpp:367-392`). The Python API has no
  setter. JSON-RPC's `Player.*` namespace in piers is `Open, GetActivePlayers, GetPlayers,
  GetProperties, GetItem, PlayPause, Stop, Get/SetAudioDelay, SetSpeed, SetTempo, Seek, Move,
  Zoom, Set/GetViewMode, Rotate, GoTo, SetShuffle, SetRepeat, SetPartymode, SetAudioStream,
  SetVideoStream, AddSubtitle, SetSubtitle, GetChapters` (`interfaces/json-rpc/schema/methods.json`).
  There is no `Player.SetVideoSettings`, and nothing touches scaling.

Why this cannot be the gate:

- Kodimate cannot write it, except by editing `MyVideos*.db` behind Kodi's back.
- The key is unstable. Native live Attempts play a redirect-resolved, tokenised edge URL;
  Catch-up URLs carry programme timestamps; and the path includes the `|User-Agent=…` pipe. A
  row stored against one Attempt never matches the next.
- If the patch added a new `ESCALINGMETHOD` value and **users** picked it in the dialog, "Set
  as default for all media" would leak it to every video. That breaks the #96 rule that other
  video stays untouched.

How to still reuse it: the patch can **map** the Kodimate flag onto the scaling-method
switch the renderer already has (`LinuxRendererGLES` picks its shader from `m_scalingMethod`),
with a new internal method value that the dialog never lists. If it does that, it must
keep the override out of `StoreVideoSettings`. Otherwise every Kodimate Attempt writes a
`settings` row (and a `files` row) for a throw-away URL, because `operator!=`
(`VideoSettings.cpp:48-51`) compares `m_ScalingMethod`. A separate field that is excluded
from `operator!=` and from the DB avoids that problem entirely. That is the recommendation below.

## 4. Candidate mechanisms

| Mechanism | Reaches renderer? | Per-Playback? | Kodimate can set it? | Verdict |
| --- | --- | --- | --- | --- |
| **ListItem property** (`kodimate.upscale`) | Via the patch in `RequestVideoSettings` → `CVideoSettings` | Yes, on the `CFileItem` | Yes, one line in `KodimatePlayer.play()` | **Recommended** |
| `xbmc.Player.play(..., windowed=True)` | No. A global `CMediaSettings` flag, reset in `PlayFile` (`Application.cpp:2126`) | No | Already set | Not a discriminator; any add-on can pass it |
| `ListItem` `VideoInfoTag` fields | Only via the same `CFileItem` route | Yes | Yes | Same route as a property but semantically wrong. A tag also changes `GetFileId` and DB lookups (`ApplicationPlay.cpp:118-138`, `VideoDatabase.cpp:1022-1023`) |
| inputstream properties (`inputstream.ffmpegdirect.*`) | No. Filtered to ffmpegdirect | Only on ffmpegdirect Attempts | Yes | Missing on native Attempts, which are the default for live |
| Per-file video settings / scaling method (DB) | Yes, natively | Keyed by path | **No API** | Unstable key, no writer, see §3 |
| JSON-RPC `Player.SetViewMode` etc. after start | Partly (view mode only) | After the fact | Yes | No scaling or upscaler control; it would also race the first frames |
| Global Kodi setting or `guisettings` default, toggled around Playback | Yes | **No**, global | Partly | Leaks to other video if Kodimate crashes or another add-on plays in between |
| Home-window property read by the core | Only with new plumbing | No, global | Yes | Racy and not tied to the item |
| URL marker (query or pipe key) | Through the path | Yes | Yes | Pipe keys become HTTP headers sent to the provider; a query string changes the request |
| Named player core (`playercorefactory.xml`, JSON-RPC `Player.Open` `playername`) | `IPlayer::m_name` | Yes | **No**: `xbmc.Player.play()` has no player-name argument | A different name also forces a full close and reopen (`ApplicationPlayer.cpp:110-111`) |

## 5. Recommended contract

**Kodimate side (one change, in `KodimatePlayer.play()` or the per-Attempt property dict):**

- Set `kodimate.upscale` on every Attempt's ListItem when the user's upscaling setting is on
  and the Channel qualifies. Keys are lower-cased by Kodi (`ListItem.cpp:228-229`), so use
  lower case. The value is a small string vocabulary that leaves room for per-Channel hints
  without another key. For example: `"1"` for on with defaults; later `"1;deint=…"` or a
  profile name. Absent or `"0"` means off.
- It has to go on **native and ffmpegdirect Attempts alike**. Today native Attempts carry no
  properties at all, so the flag must be added outside `_native_mime_and_properties`/
  `_TIMESHIFT_PROPERTIES`/`_CATCHUP_PROPERTIES`. In practice that means merging it in at
  `playback.py:778`, or adding a parameter on `KodimatePlayer.play()`.
- Kodimate keeps one `play()` path for all Attempts, so Retry, Reconnect and Live Form
  fallback all carry the flag with no further change.

**Core patch side (smallest surface):**

1. `cores/VideoSettings.h/.cpp`: add a field such as `std::string m_kodimateUpscale` (or a
   small struct), default empty, **excluded from `operator!=`** and never written by
   `CVideoDatabase::SetVideoSettings`.
2. `application/ApplicationPlayerCallback.cpp` `RequestVideoSettings`: after loading `vs`,
   set `vs.m_kodimateUpscale = fileItem.GetProperty("kodimate.upscale").asString()`. This
   sits in one function, on a file that CB1 does not patch today, and it runs for every open,
   including the in-place replace (`VideoPlayer.cpp:3114-3135`). An add-on that plays over a
   Kodimate stream therefore resets the flag to empty.
3. Renderer (`CLinuxRendererGLES`, or wherever the renderer research puts the pass): read
   `m_videoSettings.m_kodimateUpscale`, as it already reads `m_ScalingMethod`, and re-check it
   in the same update path so that a change re-initialises the pass.

Optionally, `StoreVideoSettings` can clear the field before comparing. That is belt and
braces if a later patch puts the flag into a compared field after all.

### Caveats to verify on the HTPC

- `RequestVideoSettings` is **asynchronous**: it is submitted to `m_outboundEvents` in
  `Prepare()`. On an in-place replace, the first frames of the new item can still render with
  the previous item's settings until `SetVideoSettings` lands. Because the renderer re-checks
  settings on update, this lasts a few frames at most. It only matters when a non-Kodimate
  item replaces a Kodimate one without a stop. Kodimate itself stops fully before reopening in
  most cases (ADR 0007). Verification: log the flag in the renderer and zap between a
  Kodimate Channel and a library file.
- The user's own "Video settings → Scaling method" choice is stored per URL as before. The
  patch must decide whether the upscaler replaces that choice or only applies when it is
  `AUTO`. That is a patch-design decision for #96.
- If the HTPC ends up on `CRendererDRMPRIME` (direct plane, `RendererDRMPRIME.cpp:293-296`:
  `Supports(ESCALINGMETHOD)` returns `false`), no GL pass runs. The flag is harmless, but the
  patch would also have to steer flagged Playback onto the GLES renderer.
- Quick check without a patch: `xbmc.Player().getPlayingItem().getProperty('kodimate.upscale')`
  during a Kodimate Playback should return the value. That confirms the item copy that
  becomes `CApplication::m_itemCurrentFile`, which is made from the same `CFileItem` as
  `VideoPlayer::m_item`.
