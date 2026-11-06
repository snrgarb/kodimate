# A Playback Session opens a new stream only after the one it stopped is fully gone

A live Playback Session can stall without Kodi reporting an error (issue #79): Playing, Player.Caching true, Player.Time frozen while the Timeshift buffer keeps growing. The session now treats no playback progress for `STALL_TIMEOUT_SECONDS` as a Drop and makes Reconnect Attempts. Unlike an ordinary Drop, the stalled stream is still open, so the session has to stop it itself before opening the next. On 2026-11-06 stopping a stalled `inputstream.ffmpegdirect` timeshift stream and opening a new one about 2 s later crashed Kodi (issue #80, root cause not yet known).

We decided that whenever the session stops a stream itself and then opens another (a stall, or an Attempt that hit the start timeout while still opening), it waits until the old stream is fully gone:

1. `player.stop()`.
2. Poll `isPlaying()` every `STOP_POLL_SECONDS` until it is false, and wait for that stream's `onPlayBackStopped`/`Ended`/`Error`. Kodi sends that callback from `CVideoPlayer::OnExit`, after the player thread has exited. If `isPlaying()` is false but no callback arrives within `STOP_CALLBACK_WAIT_SECONDS`, carry on anyway.
3. Wait another `STOP_SETTLE_SECONDS`, then open the next stream.
4. If the player still reports playing after `STOP_WAIT_LIMIT_SECONDS`, the session becomes Failed (Unavailable) rather than open over a stream that never went away.

While the session waits, every player callback is consumed as the old stream's teardown. It is never counted as a failed Attempt, and it never reaches the next stream.

## Considered Options

- Stop, then open at once (the previous behaviour after a start timeout). This is the sequence that crashed Kodi.
- Play the new item straight over the stalled one without an explicit stop. Kodi's `PlayFile` then closes the old input stream internally, right before it opens the new one, so it is the same stop-then-open sequence with no chance to wait. Issue #80 saw the crash on "stopped *or replaced*".

## Consequences

- Recovering from a stall takes about `STALL_TIMEOUT_SECONDS` + teardown + `STOP_SETTLE_SECONDS`. A start timeout now adds the teardown wait and the settle before the next Attempt or probe.
- This makes the crash less likely but cannot rule it out while #80 is open. If the HTPC still crashes after a full stop and the settle, the workaround must come from #80.
- Stall detection covers live sessions only. A Catch-up stream legitimately stops moving at its programme's end, which goes to Up-next.
- The window's own session replacement (Zapping, the live-to-Catch-up rebuild, the programme-step Catch-up) uses the same wait when the outgoing session played through ffmpegdirect, or when the new session is a Catch-up through ffmpegdirect. Zapping between native streams still opens on the old stream's stop callback, or after the 3 s fallback, so it stays fast. Up-next keeps its own wait for the old stream's stop.
- External stops (issue #77): while the session waits, Kodi's first onPlayBackStopped is the old stream's teardown. That holds even when it arrives too late for `KodimatePlayer`'s 10 s grace and is reported as external. A later external stop, or another add-on starting playback, ends the session (Stopped) and cancels the wait.

## Addendum 2026-11-06: what #80 turned out to be

The #80 investigation on the HTPC (Kodi 22.0-RC1 CB1 fork, ffmpegdirect 22.2.10) found two Kodi bugs, neither in inputstream.ffmpegdirect and neither caused by the stall:

1. **Segfault** in `CPlayListPlayer::OnApplicationMessage`: once anything has made the video playlist current (JSON-RPC `Player.Open` of a file, a library or Emby item, a playlist), the first add-on `play(url, listitem)` sets its position to -1 and the second one dereferences `playlist[-1]`. Fixed upstream in xbmc/xbmc `d9ab26f056` (2026-10-01). `PlayList.clear()` followed by an add-on play triggers it too.
2. **Permanent freeze** in CB1's Dolby Vision code: the VideoPlayer thread's `OpenInputStream()` waits on the main thread for the DV display refresh. A Stop that the main thread handles in that window (about 1.5 s after a play, about 1 s after a replace) joins the VideoPlayer thread, and neither moves again.

The HTPC now runs Kodi with both fixed, but Kodimate must stay safe on builds without them (stock Kodi 22 before d9ab26f, CB1/LibreELEC builds without the DV patch). The stop-then-play order of this ADR is safe with any gap once the stop has been handled, so the sequence above stands. On top of it Kodimate now enforces:

- **No stop right after a play.** `KodimatePlayer.stop()` is the only way Kodimate stops anything: window close, Zapping, the start timeout, stall recovery and Reconnect Attempts all go through it. While the last `play()` is still opening (no `onAVStarted`, `onPlayBackError` or `onPlayBackStopped`/`Ended` since, and less than `MIN_PLAY_TO_STOP_SECONDS` = 3 s ago), the stop is held back until the first of those callbacks or that deadline. A stop within `MIN_REPLACE_TO_STOP_SECONDS` = 1 s of a replace (a play over Kodimate's still-open item) waits for that too. If the item fails or ends on its own meanwhile, no stop is sent. A deferred stop is still a requested stop, so its `onPlayBackStopped` still confirms the StopWait. Its 10 s grace counts from when the stop is actually sent.
- **A deferred stop overtaken by a new `play()` is dropped.** The play then replaces the opening item, which Kodi handles on the VideoPlayer thread and never joins from the main thread. In practice that is Number-entry Zapping or OK on a Stopped window within 3 s of the last play. Session replacement waits for the stop callback or its 3 s fallback, so it rarely overtakes.
- **The deferred stop goes out before the script ends.** `default.py` waits out a deferral (`player.shutdown()`, which also ends the dialog wait below), so no stop is lost and no timer calls into Kodi after Kodimate has exited.
- **One `play()` at a time, and no `PlayList` calls.** A Playback Session opens a stream only after the previous one is stopped or gone. The window keeps one alive session, and the instance lock (#77) keeps one Kodimate script. Kodimate never calls `PlayList.clear()` or plays through the video playlist.

Recovery by replacing the stalled stream (a play over it, no stop) would also have been safe on every build. In the HTPC tests, stop-then-play reached the screen in about 1 s and did no worse than a replace, so we kept stop-then-play.

The investigation also found a separate crash, at 10:46:53: a Python timer thread (`Thread-27`, no target, so a `threading.Timer`) segfaulted in `xbmcgui.Control.setPosition` after Kodimate's script had ended and Kodi had freed its windows. Every window timer and background thread (the Playback window's timers and 1 Hz progress thread, the Guide's now-line tick, the Providers poll thread) now stops when the window closes or its modal loop ends by any other route. Each one checks a closed flag under the window's lock before it touches a control.

## Addendum 2026-11-06: a stop while an Attempt opens (issue #82)

Kodi reports a stream that fails to open (ffmpegdirect `OpenInputStream - error opening`) as `onPlayBackStopped`, the same callback as a user Stop or JSON-RPC `Player.Stop` during the open. Counting every unrequested stop while opening as a failed Attempt made a user Stop during a 6-20 s open start the next Attempt.

Only the failure raises Kodi's "Playback failed" OK dialog (okdialog, heading string 16026). In Kodi 21 and 22, `CApplicationPlayerCallback::OnPlayBackError` queues `GUI_MSG_PLAYBACK_ERROR`, then `GUI_MSG_PLAYBACK_STOPPED`. The main thread dispatches them in order. The error handler opens the dialog synchronously (`ShowOKDialogText` → `CGUIDialog::Open_Internal`), registering it before its modal loop pumps the next thread message, so the dialog is active before Python hears the stop. Its heading is filled in on the dialog's first rendered frame, which can come a moment later.

So after an unrequested stop while its play() is still opening, `KodimatePlayer` checks for that dialog at once and then every 0.1 s for up to 1 s (`OPEN_STOP_DIALOG_WAIT_SECONDS`). If it appears, Kodimate closes it and the Attempt failed. If not, the stop is external and the session ends (Stopped). Only an okdialog that is topmost and whose heading is exactly Kodi's string 16026 is closed. An empty or unreadable heading fails closed. A newer play() made during the wait means the outcome is not forwarded. Kodi 22 skips the dialog while the slideshow is up, so an open failure there is taken as an external stop.

This wait runs on scheduler timers that call into Kodi. It is cancelled when the Playback window closes (it detaches from the player), and at script exit (`player.shutdown()`). Cancelling waits for a check already running inside Kodi to finish, so no timer calls into Kodi after Kodimate has exited.
