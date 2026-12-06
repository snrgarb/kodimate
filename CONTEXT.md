# Kodimate

Kodimate (`script.kodimate`) is a Kodi addon providing a TiviMate-style IPTV client with its own UI. This context defines the vocabulary for channels, EPG, and playback within that UI.

## Language

**Provider**:
A configured source of Channels and EPG. Two kinds: M3U Provider (playlist URL/file) and Xtream Provider (Xtream Codes server + username + password). Many may be configured at once.
_Avoid_: Source, playlist, account

**M3U Provider**:
A Provider defined by a playlist URL or file.

**Xtream Provider**:
A Provider defined by an Xtream Codes server address, username, and password.

**Provider Form**:
The screen for adding or editing one Provider. Its fields depend on the Provider's kind, which is chosen when the Provider is created and never changes afterwards.
_Avoid_: settings page, wizard

**Test Connection**:
An action on the Provider Form that checks the entered details against the Provider without saving anything: for an Xtream Provider, that the credentials are accepted; for an M3U Provider, that the playlist can be fetched and parsed. Its outcome never blocks saving.
_Avoid_: verify, validate

**Disabled**:
The state of a Provider the user has switched off. Its Channels are excluded from lists, Guide, Zapping, and Favourites but nothing is deleted; re-enabling triggers a Refresh.
_Avoid_: paused, inactive

**Deleted**:
The state of a Provider the user has removed but whose Channels, Groups, Programmes, and Overrides have not yet been purged. A Deleted Provider and everything under it is invisible everywhere; the purge happens in the background.
_Avoid_: removed, archived

**Channel**:
A live stream offered by one Provider. The same channel offered by two Providers is two separate Channels; Channels are never merged across Providers. Each Channel has a stable **Channel Key** identifying it across Refreshes.
_Avoid_: Stream

**Channel Key**:
The stable identity of a Channel within its Provider. For an Xtream Provider, the provider's stream id. For an M3U Provider, the `tvg-id` when present and unique in the playlist; otherwise the stream URL with scheme and query string stripped (host and path); if that still collides, the full URL.
_Avoid_: id, uid

**Stale**:
The state of a Channel absent from its Provider's latest Refresh. Stale Channels are excluded from lists, Guide, and Zapping but keep their Overrides; a Channel continuously Stale for 7 days is purged during Refresh. A Channel that goes Stale while playing keeps playing until the user leaves it.
_Avoid_: deleted, orphaned

**Override**:
A user-made change that survives Refresh: a Channel's Channel Number, Hidden, Favourite and Favourite order, keyed by Channel Key; or a Group's Hidden (Hidden Group), keyed by (Provider, Group name). There is no custom name or logo.
_Avoid_: customisation, user settings

**Hidden**:
An Override that excludes a Channel from list, Guide, and Zapping while keeping it configured.

**Hidden Group**:
An Override on a Group, keyed by (Provider, Group name), that keeps its Channels out of browsing: the Group's row is not listed in the Groups list (nor is a Provider header with no shown Groups), and its Channels are left out of All channels, the Guide, Zapping, Recent and the Catch-up browser's all-channels list. Favourites still lists them, and Play requests, Widgets and autoplay of the last-watched Channel still play them; the autoplay fallback skips them. It survives Refresh like a channel Override, and a Group the Provider adds on a later Refresh is shown.
_Avoid_: category filter, group filter

**Group**:
A Provider-supplied category of Channels (M3U `group-title`, Xtream live category), identified by (Provider, name). Each Channel belongs to exactly one Group. An M3U `group-title` containing `;` uses only its first segment. A Group with no non-Stale Channels is not shown, and a Group may be a Hidden Group.
_Avoid_: Category

**Channel Number**:
The number shown and used for zapping a Channel. Comes from the Provider (tvg-chno / Xtream num) if present, otherwise from Provider order; the user may override it, and Providers may have number offsets applied. Numbers are labels, not keys: duplicates are allowed. Number-entry Zapping selects the first Channel in list order (Provider order, then Channel order within Provider).

**Live TV view**:
The screen the addon opens into after startup autoplay: an Icon rail, a permanent Channel panel beside it, the Guide, and a Programme detail strip above it. Back from the Guide opens the Groups list; Back on the Groups list closes the view. Replaces the former separate channel list and home menu.
_Avoid_: channel list, home screen, main menu

**Icon rail**:
The always-visible strip of destinations (Guide, Catch-up, Favourites, Settings) at the edge of the Live TV view and the Catch-up browser. Guide shows the Live TV view; Favourites shows it with the Favourites filter, focus in the Channel column. Highlights the current destination (a focused item looks different from the selected one) and never steals focus when the view opens. 119 px wide on its own background, icons with labels beneath, never hidden or slid.
_Avoid_: sidebar, home menu

**Channel panel**:
The permanent full-height panel between the Icon rail and the Guide (issue #88, #104). Its rect holds the Groups list (below) and nothing else: no filter header, no channel rows of its own. Left from the Channel column opens it on the active filter's row; Right from the Icon rail does too. Back on it closes the Live TV view.
_Avoid_: Groups panel, channel list, channel rows

**Groups list**:
The list of filters in the Channel panel: All channels, Favourites, and each enabled Provider's Groups under collapsible Provider headers, the active filter's row carrying the blue accent. Opened by Left from the Channel column, by Right from the Icon rail, or by Back from the Channel column or the grid, with focus in it on the active filter's row. OK or Right on a filter row applies that filter to the Guide (Channel column, grid, Programme detail strip and the active marker) and moves focus to the Channel column's first row; OK on a Provider header toggles its collapse; Right on a Provider header moves to the Channel column without changing the filter; Back closes the view.
_Avoid_: Groups picker, Groups drawer, Groups panel

**Manage Groups screen**:
Opened from the Providers screen's "Manage Groups" button or a Provider's "Groups…" context item, it is one list covering every enabled Provider: Show all, Hide all, then each Provider's header ("N of M shown", "all shown" or "none shown") and its Groups with a tick and channel count. OK toggles the focused Group, a Provider's header (hides all of its Groups if any are shown, else shows them all), Show all or Hide all; changes save immediately and Back closes. When anything changed it advances the Generation so an open Live TV view re-renders. It is not offered when no Provider is enabled.
_Avoid_: group filter screen, category manager

**Guide**:
The EPG grid inside the Live TV view, showing Channels down the side against a scrolling timeline of Programmes.
_Avoid_: EPG grid, TV guide

**Channel column**:
The Guide's list of Channels, one per row with number and a logo tile (placeholder when the Channel has no logo); the name lives in the Programme detail strip; together with the programme cells it forms the Guide grid.
_Avoid_: Channel list (its name before the Guide and the channel list merged into the Live TV view)

**Programme detail strip**:
The strip across the top of the Live TV view showing the focused Channel's logo and name, the focused Programme's title, times, duration, progress and remaining time, a short description, and LIVE/HD/Catch-up badges; follows the focused row and cursor cell; shows "No information" when there is no Programme.
_Avoid_: Now strip

**Remote-hint bar**:
The bar along the bottom of the Live TV view listing what OK, Back, Left/Right, Info and long-press do in the current focus zone; shown only while browsing, hidden while Playback is up. In the Channel column and the grid it reads OK Watch · Back Groups · ← → Time · Info Details · Long press Favourite; in the Groups list (the Channel panel) OK Select · Back Close; on the Icon rail OK Open.

**Programme**:
One scheduled broadcast on a Channel, keyed by its EPG Source channel id and start time, with title, subtitle, description, start, end, icon, category, and catch-up id, sourced from XMLTV or Xtream EPG.
_Avoid_: Program, show, event

**EPG Source**:
Where Programmes come from for a given Provider: Xtream xmltv, a playlist-declared XMLTV URL, or a user override XMLTV URL that replaces the Provider's own source. Each EPG Source belongs to exactly one Provider. At Refresh, each Channel is matched to an EPG Source channel by `tvg-id`/`epg_channel_id` first, falling back to **Normalised Name**. A Provider with no EPG Source still shows its Channels in the Guide, with a "No information" placeholder.

**Normalised Name**:
A Channel name lowercased, with non-alphanumeric characters removed and a trailing HD/FHD/UHD/4K suffix stripped. Used only for EPG matching.

**Catch-up**:
Playing a past Programme from the Provider's archive. The canonical term for this feature; "archive" and "timeshift" are used only for the Provider's own boundary/terminology and the Timeshift buffer. A Programme is playable via Catch-up when its Channel has a Catch-up Window, it started within that window, and it has started (in-progress Programmes play as Start Over). Catch-up is programme-driven: a Channel with no Programmes offers no Catch-up. Seeking within a Catch-up Programme is addon-driven: `inputstream.ffmpegdirect`'s catchup mode requests the seek target itself, using a URL format string, rather than Kodimate rebuilding a URL.
_Avoid_: Archive, timeshift (except Provider-side terminology and the Timeshift buffer)

**Catch-up Window**:
The number of days back a Channel supports Catch-up. Set per-Channel; if absent, falls back to the Provider's default. An Xtream Provider's `tv_archive=0` means no Catch-up regardless of any duration value. A Channel value always beats the Provider default. There is no user-configurable cap.

**Timeshift buffer**:
`inputstream.ffmpegdirect`'s local disk buffer of a live Playback Session, giving it native pause/rewind/jump-to-live. The native span of Behind live. Only present when the user turns on the timeshift setting and ffmpegdirect is enabled; otherwise a live session plays in Kodi's own player and has no Timeshift buffer (ADR 0006, amended 2026-11-06). Wiped at Kodi start; its size cap is set in ffmpegdirect's own settings, not Kodimate's.
_Avoid_: cache, DVR buffer

**Behind live**:
A live Playback Session's position lagging real time, whether inside the Timeshift buffer (native pause/seek/jump-to-live) or via Catch-up. Seeking beyond the Timeshift buffer, or inside a Catch-up Programme, is addon-driven (ffmpegdirect catchup mode), not a Kodimate URL rebuild.

**Start Over**:
Playing the currently airing Programme from its beginning via Catch-up. A special case of Catch-up, not a separate feature.
_Avoid_: restart, replay

**Programme info dialog**:
The single dialog showing a Programme's title, times, and description with actions (Play Catch-up, Watch live). Opened from the Guide, the Catch-up browser, and the OSD.
_Avoid_: details popup, EPG popup

**Catch-up browser**:
The screen listing past Programmes per Channel, grouped by day, for Channels with a Catch-up Window.
_Avoid_: archive browser, replay list

**Origin screen**:
The screen a playback session was started from (Live TV view, Catch-up browser); Back from playback returns there.

**Favourite**:
A user-marked Channel, held in a single flat user-ordered list; there are no multiple lists.
_Avoid_: Bookmark

**Recent**:
The Channels whose Playback Sessions most recently reached Playing, newest first, one entry per Channel (playing it again moves it to the top). A Catch-up session counts against its Channel; a session that never reaches Playing does not count. Kept per Channel Key like Overrides, so it survives Refresh; the newest 50 are kept, and the Recent Widget shows up to 20, skipping Hidden, Stale, Disabled and Deleted.
_Avoid_: history, recently played, last watched

**Widget**:
A read-only directory of Channels that Kodimate serves as a plugin source (`plugin://script.kodimate/?widget=...`) for a skin to show as a home-screen row, e.g. Favourites. Each tile shows the Channel's airing Programme (or "No information") with its progress; selecting it hands the Channel to the Kodimate script, which plays it in its own player. A Widget excludes Hidden, Stale, Disabled and Deleted, like the Guide, and never writes or triggers a Refresh (ADR 0008).
_Avoid_: shelf, row, home menu

**Play request**:
A Widget tile's hand-off to a Kodimate script that is already running: the plugin posts the Channel in a Window(10000) property and wakes the script with `NotifyAll`. The running script takes it once. A Playback window that is open zaps to the Channel, the way OK in its channel list does. With no Playback window open, the Live TV view plays the Channel as its OK does. Either way the script then comes to the front, and no second Playback Session starts. A **Guide request** ("Open in Guide") is the same hand-off, but the Live TV view only focuses the Channel (switching to All channels if the filter hides it) and playback is not touched. A request more than 10 s old when it is read is ignored. One that arrives while a dialog of Kodimate's is open waits until the dialog closes, as a Refresh does.
_Avoid_: remote play, deep link

**Zapping**:
Switching Channels during playback, via up/down navigation or number entry.
_Avoid_: Channel switching

**OSD**:
The on-screen display shown over live video, presenting channel and programme information.

**Playback Session**:
One Channel's playback from the moment it is selected (by Zapping, Catch-up, or startup autoplay) until the user leaves it or selects another Channel. Moves through the states Connecting, Playing, Reconnecting, Failed, and Stopped. A Playback Session keeps the Channel as it was when the session started; a Refresh never changes or interrupts a running session.
_Avoid_: stream session, play session

**Connecting**:
The Playback Session state from selection until video is confirmed to be playing. Shown as black video with a spinner and the OSD bar for the selected Channel.

**Playing**:
The Playback Session state in which video is confirmed to be playing.

**Reconnecting**:
The Playback Session state entered on a Drop. A bounded number of Attempts are made to resume; if none succeeds the session becomes Failed.

**Drop**:
A Playing session's stream ending or failing without anyone asking it to (Kodi reports it ended or errored), or a Stall. A Drop leads to Reconnecting; an external stop never does.
_Avoid_: disconnect, outage

**Stall**:
A live Playing session whose playback position has not moved for 20 s (Kodi stuck caching while the stream stays open). Treated as a Drop. Never a Stall: the user's pause, or playing Behind live inside the Timeshift buffer (the position still moves). Before the first Attempt, Kodimate stops the stalled stream and waits until it is fully gone (ADR 0007).
_Avoid_: freeze, hang

**Stopped**:
The terminal Playback Session state after an external stop: a stop Kodimate did not ask for (Kodi's own Stop, JSON-RPC `Player.Stop`), or another add-on starting playback. No Attempts follow. Kodimate's own stops (Zapping, a Stall, a start timeout) never end a session this way. Kodi also reports a stream that fails to open as a stop. So while an Attempt is still opening, Kodimate tells the two apart by Kodi's "Playback failed" dialog, which only a failed open raises: with the dialog, the stop is a failed Attempt (issue #82) and Kodimate closes the dialog; with no dialog within about 1 s, it is an external stop.

**Failed**:
The terminal Playback Session state after every Attempt (including any Live Form fallback) has failed. The user stays in the player with the Failure Reason shown and the channel list open; selecting the same Channel again starts a fresh Playback Session.

**Attempt**:
One try at starting a Channel's stream within a Playback Session. Attempts differ only by Live Form and timing; the Channel's headers are applied afresh on every Attempt.

**Live Form**:
The stream URL variant used for an Xtream Provider's live Channels: `ts` or `m3u8`. Each Xtream Provider has one Live Form in effect: the user's override if set, otherwise the form learned from a successful fallback, otherwise `ts`. M3U Providers have no Live Form.
_Avoid_: stream format, output format, container

**Failure Reason**:
The user-facing category of a Failed Playback Session: Unavailable (stream could not be started or resumed), Login rejected (the Provider refused the credentials), or Connection limit (the Provider refused because too many connections are in use).
_Avoid_: error code, HTTP status

**Refresh**:
Re-fetching a Provider's Channels and EPG.
_Avoid_: Sync, reload

**Generation**:
A counter that advances each time a Refresh commits new Channels or Programmes, and when the Manage Groups screen saves Group visibility. Screens re-render when the Generation they were drawn from is no longer current.
_Avoid_: version, revision, timestamp
