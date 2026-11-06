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
