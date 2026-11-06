# -*- coding: utf-8 -*-
"""Playback Session state machine (issue #24, CONTEXT.md "Playback Session").

`PlaybackSession` owns the Connecting -> Playing -> Reconnecting -> Failed
state machine for one Channel. All I/O collaborators (player, probe,
scheduler, clock, persistence, logging) are injected so the machine itself
has no xbmc*/network/DB dependency and is unit-testable with fakes.

The Channel snapshot is loaded once via `load_snapshot()` from the channel
and provider rows and is never re-read for the life of the session
(Reconnect Attempts reuse it verbatim).
"""
import json
import threading

try:
    from urllib.parse import urlparse, urlencode
except ImportError:  # pragma: no cover - Python 2 fallback, unused on target
    from urlparse import urlparse
    from urllib import urlencode

from . import fetch
from . import log as log_module
from . import tz
from . import urls

START_TIMEOUT_SECONDS = 30
EARLY_DROP_SECONDS = 5
MAX_START_ATTEMPTS = 2
RECONNECT_DELAYS = (0, 3, 6)
PROBE_TIMEOUT_SECONDS = 5

# Stall watchdog (issue #79): a live session that is Playing but whose
# player position has not moved by STALL_PROGRESS_SECONDS for
# STALL_TIMEOUT_SECONDS (user pause excluded) is treated as a Drop.
STALL_TIMEOUT_SECONDS = 20
STALL_POLL_SECONDS = 2
STALL_PROGRESS_SECONDS = 1.0

# Replacing a stream Kodimate itself stopped (StopWait: a stall, a start
# timeout, the window replacing an ffmpegdirect session):
# never open the next stream until the old one is fully gone (ADR 0007,
# issue #80). Poll isPlaying() every STOP_POLL_SECONDS; the stream is gone
# once the player is idle and its stop callback has arrived (or
# STOP_CALLBACK_WAIT_SECONDS passed without one); then wait
# STOP_SETTLE_SECONDS more. If the player is still busy after
# STOP_WAIT_LIMIT_SECONDS, fail rather than open over it.
STOP_POLL_SECONDS = 1
STOP_CALLBACK_WAIT_SECONDS = 5
STOP_SETTLE_SECONDS = 3
STOP_WAIT_LIMIT_SECONDS = 30

_NO_FALLBACK = object()


def load_snapshot(conn, provider_id, channel_key):
    """Build a Channel snapshot for a Playback Session, or None if not found."""
    row = conn.execute(
        "SELECT c.channel_key, c.name, c.stream_url, c.headers_json, "
        "COALESCE(o.number, c.provider_number + p.number_offset, "
        "c.position + p.number_offset) AS number, "
        "p.id, p.kind, p.xtream_host, p.xtream_username, p.xtream_password, "
        "p.user_agent, p.stream_format, p.learned_stream_format, "
        "p.allowed_output_formats, p.max_connections, c.id, c.logo_url, "
        "p.name, c.catchup_mode, c.catchup_source, c.catchup_correction_hours, "
        "p.catchup_correction_hours, p.catchup_url_form, "
        "COALESCE(c.catchup_days, p.catchup_days_default), p.server_timezone "
        "FROM channel c "
        "JOIN provider p ON p.id = c.provider_id "
        "LEFT JOIN channel_override o "
        "ON o.provider_id = c.provider_id AND o.channel_key = c.channel_key "
        "WHERE c.provider_id = ? AND c.channel_key = ?",
        (provider_id, channel_key),
    ).fetchone()
    if row is None:
        return None
    headers = json.loads(row[3]) if row[3] else {}
    allowed_output_formats = json.loads(row[13]) if row[13] else None
    return {
        'channel_key': row[0],
        'name': row[1],
        'stream_url': row[2],
        'headers': headers,
        'number': row[4],
        'provider_id': row[5],
        'kind': row[6],
        'xtream_host': row[7],
        'xtream_username': row[8],
        'xtream_password': row[9],
        'user_agent': row[10],
        'stream_format': row[11],
        'learned_stream_format': row[12],
        'allowed_output_formats': allowed_output_formats,
        'max_connections': row[14],
        'id': row[15],
        'logo_url': row[16],
        'provider_name': row[17],
        'catchup_mode': row[18],
        'catchup_source': row[19],
        'catchup_correction_hours': row[20],
        'provider_catchup_correction_hours': row[21],
        'catchup_url_form': row[22],
        'catchup_days': row[23],
        'server_timezone': row[24],
    }


def fetch_probe(url, headers):
    """Production `probe` collaborator: a bounded Range GET via fetch.probe_stream."""
    return fetch.probe_stream(url, headers=headers, timeout=PROBE_TIMEOUT_SECONDS)


def resolve_redirect(url, headers):
    """Production `resolver` collaborator: learns the edge's tokenised URL
    with a single no-follow request, so the player's own request is the
    only one that ever fetches the stream."""
    return fetch.resolve_redirect(url, headers=headers)


def _apply_manifest_mime(url, properties):
    path = urlparse(url).path
    if path.endswith('.ts'):
        return 'video/mp2t'
    if path.endswith('.m3u8'):
        properties['inputstream.ffmpegdirect.manifest_type'] = 'hls'
        return 'application/x-mpegURL'
    return None


# FFmpeg's own network I/O, not Kodi's cURL (ffmpegdirect's default for
# http). With the cURL path, ffmpegdirect 21.3.8 on LibreELEC 12.2 hangs or
# crashes Kodi (SIGSEGV) on live MPEG-TS streams that redirect to a long
# tokenised URL; the FFmpeg path plays them. Pipe-suffix headers still apply:
# ffmpegdirect maps them to FFmpeg http options (user_agent, cookies, headers).
_OPEN_MODE = 'ffmpeg'

_TIMESHIFT_PROPERTIES = {
    'inputstream': 'inputstream.ffmpegdirect',
    'inputstream.ffmpegdirect.stream_mode': 'timeshift',
    'inputstream.ffmpegdirect.is_realtime_stream': 'true',
    'inputstream.ffmpegdirect.open_mode': _OPEN_MODE,
}

_CATCHUP_PROPERTIES = {
    'inputstream': 'inputstream.ffmpegdirect',
    'inputstream.ffmpegdirect.stream_mode': 'catchup',
    'inputstream.ffmpegdirect.is_realtime_stream': 'true',
    'inputstream.ffmpegdirect.open_mode': _OPEN_MODE,
}


FFMPEGDIRECT_ID = 'inputstream.ffmpegdirect'


def _native_mime_and_properties(url):
    """Kodi's own player (no inputstream addon): only the MIME type, so
    Kodi skips its content lookup and demuxes TS/HLS with its core FFmpeg."""
    return _apply_manifest_mime(url, {}), {}


def _timeshift_mime_and_properties(url):
    """A live Attempt through inputstream.ffmpegdirect in timeshift mode
    (issue #73), for pause/rewind inside a disk buffer. Only when the user
    turned timeshift on; otherwise live plays natively (ADR 0006, amended
    2026-11-06)."""
    properties = dict(_TIMESHIFT_PROPERTIES)
    return _apply_manifest_mime(url, properties), properties


class _TimerHandle(object):
    def __init__(self, timer):
        self._timer = timer

    def cancel(self):
        self._timer.cancel()


def timer_scheduler(delay_seconds, fn):
    """Production `scheduler` collaborator: threading.Timer."""
    timer = threading.Timer(delay_seconds, fn)
    timer.daemon = True
    timer.start()
    return _TimerHandle(timer)


class StopWait(object):
    """Wait until a stream that was just stopped is fully gone before
    anything opens the next one (ADR 0007, issue #80).

    The caller stops the player itself, then calls `start()`. Every
    STOP_POLL_SECONDS the wait asks `player.isPlaying()` (outside `lock`);
    the stream is gone once the player is idle and its stop/end/error
    callback has arrived (`confirm()`), or STOP_CALLBACK_WAIT_SECONDS passed
    without one. After a further STOP_SETTLE_SECONDS it calls `on_gone()`.
    If the player is still busy after STOP_WAIT_LIMIT_SECONDS it calls
    `on_stuck()` instead. Both run with `lock` held (the owner's lock, which
    also guards `confirm()`/`cancel()`), never after `cancel()`.

    Shared by PlaybackSession (a stall, a start timeout) and PlaybackWindow
    (replacing an inputstream.ffmpegdirect session), so the sequence and its
    timings live in one place."""

    def __init__(self, player, scheduler, clock, lock, on_gone, on_stuck, logger=None,
                 label='Playback'):
        self._player = player
        self._scheduler = scheduler
        self._clock = clock
        self._lock = lock
        self._on_gone = on_gone
        self._on_stuck = on_stuck
        self._logger = logger if logger is not None else log_module
        self._label = label
        self._since = None
        self._timer = None
        self.active = False
        self.callback_seen = False

    def start(self):
        self._since = self._clock()
        self.active = True
        self._schedule(STOP_POLL_SECONDS, self._poll)

    def confirm(self):
        """The stopped stream's own stop/end/error callback arrived."""
        self.callback_seen = True

    def cancel(self):
        self.active = False
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _schedule(self, delay, fn):
        self._timer = self._scheduler(delay, fn)

    def _player_is_playing(self):
        try:
            return bool(self._player.isPlaying())
        except Exception:
            return False

    def _poll(self):
        playing = self._player_is_playing()  # Kodi call, lock not held
        with self._lock:
            if not self.active:
                return
            elapsed = self._clock() - self._since
            if not playing and (self.callback_seen or elapsed >= STOP_CALLBACK_WAIT_SECONDS):
                self._logger.log(
                    '{0}: stopped stream gone after {1:.1f}s (callback={2}); '
                    'opening next in {3}s'.format(
                        self._label, elapsed, 'yes' if self.callback_seen else 'no',
                        STOP_SETTLE_SECONDS,
                    )
                )
                self._schedule(STOP_SETTLE_SECONDS, self._settled)
                return
            if elapsed >= STOP_WAIT_LIMIT_SECONDS:
                self._logger.log(
                    '{0}: stopped stream still busy after {1:.1f}s; '
                    'not opening a new stream over it'.format(self._label, elapsed)
                )
                self.cancel()
                self._on_stuck()
                return
            self._schedule(STOP_POLL_SECONDS, self._poll)

    def _settled(self):
        with self._lock:
            if not self.active:
                return
            self.cancel()
            self._on_gone()


def _classify(probe_status, kind):
    if probe_status in (401, 403):
        return 'login_rejected'
    if probe_status in (429, 509, 406):
        return 'connection_limit'
    if probe_status == 404:
        return 'unavailable' if kind == 'm3u' else 'transient'
    return 'transient'


class PlaybackSession(object):
    def __init__(self, snapshot, player, probe, scheduler, clock,
                 persist_learned_form, on_state, logger=None,
                 catchup=None, persist_catchup_form=None, resolver=None,
                 host_offset=None, live_timeshift=False, catchup_inputstream=True,
                 position=None, paused=None):
        self.snapshot = snapshot
        # position: returns the player's position in seconds, or None when
        # unreadable; None disables the stall watchdog. paused: True while
        # the user has playback paused (never a stall). Both are called
        # without the session lock held.
        self.position = position
        self.paused = paused if paused is not None else (lambda: False)
        self.player = player
        self.probe = probe
        self.scheduler = scheduler
        self.clock = clock
        self.resolver = resolver if resolver is not None else resolve_redirect
        self.host_offset = host_offset if host_offset is not None else tz.host_offset_seconds
        self.persist_learned_form = persist_learned_form
        self.on_state = on_state
        self.logger = logger if logger is not None else log_module
        self.catchup = catchup
        # live_timeshift: live Attempts use ffmpegdirect's timeshift mode
        # instead of Kodi's own player. catchup_inputstream: Catch-up
        # Attempts use ffmpegdirect's catchup mode; without it (addon not
        # installed) the Catch-up URL plays natively from its start/offset
        # and seeking inside it is only what Kodi's player can do itself.
        self.live_timeshift = bool(live_timeshift)
        self.catchup_inputstream = bool(catchup_inputstream)
        self.persist_catchup_form = persist_catchup_form
        self._catchup_offset_seconds = int(catchup.get('offset', 0)) if catchup is not None else 0
        self._explicit_catchup_form = (
            catchup is not None and snapshot.get('catchup_url_form') in ('path', 'query')
        )

        self._lock = threading.Lock()
        self._alive = True
        self.state = None
        self.reason = None
        self._phase = None
        self._attempt_number = 0
        self._reconnect_delay_index = 0
        self._form = None
        self._current_url = None
        self._current_headers = None
        self._av_started_at = None
        self._attempt_start_clock = None
        self._start_timer = None
        self._reconnect_timer = None
        self._explicit_format = bool(snapshot.get('stream_format'))
        self._probing = False
        self._stall_token = 0
        self._stall_timer = None
        self._stall_ref_position = None
        self._stall_ref_clock = None
        self._stop_wait = None

    @property
    def uses_inputstream(self):
        """True when this session's Attempts play through
        inputstream.ffmpegdirect: replacing such a stream needs the full
        stop wait (ADR 0007)."""
        return self.live_timeshift if self.catchup is None else self.catchup_inputstream

    # -- entry point ---------------------------------------------------

    def start(self):
        with self._lock:
            if not self._alive:
                return
            form = self._initial_form()
            self._begin_attempt('start', 1, form)

    def abort(self):
        with self._lock:
            if not self._alive:
                return
            self._cancel_start_timer()
            self._cancel_reconnect_timer()
            self._cancel_stall_watchdog()
            self._cancel_stop_wait()
            if self.state in ('connecting', 'reconnecting'):
                self._debug_attempt_outcome('aborted')
            self._alive = False
            self.player.stop()

    # -- player callbacks ------------------------------------------------

    def on_av_started(self):
        with self._lock:
            self.logger.debug('Playback callback: onAVStarted')
            if (not self._alive or self._probing or self._between_attempts()
                    or self.state not in ('connecting', 'reconnecting')):
                return
            self._cancel_start_timer()
            self._av_started_at = self.clock()
            self.state = 'playing'
            self._log_attempt('playing')
            self._arm_stall_watchdog()
            if self._phase == 'start' and self._attempt_number == 2 and self.snapshot['kind'] == 'xtream':
                if self.catchup is not None:
                    if not self._explicit_catchup_form and self.persist_catchup_form is not None:
                        self.persist_catchup_form(self.snapshot['provider_id'], self._form)
                elif not self._explicit_format:
                    self.persist_learned_form(self.snapshot['provider_id'], self._form)
            self.on_state('playing', None)

    def on_error(self):
        with self._lock:
            self.logger.debug('Playback callback: onPlayBackError')
            self._handle_stop_or_error(is_error=True)

    def on_open_failed(self):
        """Kodi's onPlayBackStopped, unrequested, while this session's play()
        was still opening (no onAVStarted yet): the Attempt's stream could
        not be opened. ffmpegdirect reports a failed OpenInputStream as a
        stop, not an error; `KodimatePlayer` tells it from a user Stop by
        Kodi's "Playback failed" dialog. So this is handled as
        onPlayBackError -- a failed Attempt that leads to the next one, or
        to Failed once they are all spent -- and never as an external stop
        (issue #82)."""
        with self._lock:
            self.logger.debug('Playback callback: onPlayBackStopped while opening (open failed)')
            self._handle_stop_or_error(is_error=True)

    def on_stopped(self):
        """Kodi's onPlayBackStopped for a stop Kodimate itself requested
        (`KodimatePlayer` tells the two apart; an unrequested one arrives as
        `on_external_stop`). Its Attempt was already handled when Kodimate
        stopped it, and the callback can land late -- after the next Attempt
        began, or while waiting for a Reconnect Attempt -- so it is never a
        Drop and never a start failure (issue #77)."""
        with self._lock:
            if self._alive and self._stop_wait is not None:
                # The answer the StopWait waits for (ADR 0007).
                self._stop_wait.confirm()
                self.logger.debug('Playback callback: onPlayBackStopped (requested by Kodimate), stop confirmed')
                return
            self.logger.debug('Playback callback: onPlayBackStopped (requested by Kodimate), ignored')

    def on_external_stop(self, cause='stop'):
        """A stop Kodimate did not ask for (`cause='stop'`: Kodi's own Stop,
        JSON-RPC `Player.Stop`) or another add-on starting playback
        (`cause='other_addon'`) ends the Playback Session: no Reconnect Attempts
        (issue #77). The player is left alone -- it is already stopped, or
        now belongs to someone else."""
        with self._lock:
            self.logger.debug('Playback callback: external stop cause={0}'.format(cause))
            if not self._alive:
                return
            wait = self._stop_wait
            if cause == 'stop' and wait is not None and not wait.callback_seen:
                # Kodi sends one onPlayBackStopped per item. While Kodimate
                # waits out a stream it stopped itself (ADR 0007), the first
                # one is that stream's teardown even if it came too late for
                # KodimatePlayer to count it as requested. Any stop after
                # that is a real external stop and ends the session.
                wait.confirm()
                self.logger.debug('Playback external stop during stop wait: taken as stop confirmed')
                return
            self._end_externally(cause)

    def _end_externally(self, cause):
        self._cancel_start_timer()
        self._cancel_reconnect_timer()
        self._cancel_stall_watchdog()
        self._cancel_stop_wait()
        self.logger.log(
            'Playback session ended: {0} channel={1} provider={2} state={3}'.format(
                'another add-on started playback' if cause == 'other_addon' else 'external stop',
                self.snapshot['channel_key'], self.snapshot['provider_id'], self.state,
            )
        )
        self._alive = False
        self._phase = None
        self.state = 'stopped'
        self.reason = None
        self.on_state('stopped', None)

    def on_ended(self):
        with self._lock:
            self.logger.debug('Playback callback: onPlayBackEnded')
            self._handle_stop_or_error(is_error=False)

    # -- internal transitions --------------------------------------------

    def _handle_stop_or_error(self, is_error):
        if not self._alive or self._probing or self.state == 'failed':
            return
        if self._stop_wait is not None:
            # The stream this session stopped itself (stall, start timeout)
            # reporting its own teardown: what the StopWait waits for, not a
            # failure of anything.
            self._stop_wait.confirm()
            self.logger.debug('Playback stop confirmed by callback')
            return
        if self._between_attempts():
            # No stream is open between two Reconnect Attempts; a late
            # callback from the previous one must not burn the next.
            return
        self._cancel_stall_watchdog()
        if is_error:
            is_start_failure = True
        elif self.state in ('connecting', 'reconnecting'):
            is_start_failure = True
        elif self.state == 'playing':
            elapsed = self.clock() - self._av_started_at
            is_start_failure = elapsed < EARLY_DROP_SECONDS
        else:
            return

        if is_start_failure:
            if self._phase == 'reconnect':
                self._reconnect_attempt_failed()
            else:
                self._start_attempt_failed()
        else:
            self._enter_reconnecting()

    def _on_start_timeout(self):
        with self._lock:
            self.logger.debug('Playback timer: start timeout')
            if (not self._alive or self._probing or self._stop_wait is not None
                    or self.state not in ('connecting', 'reconnecting')):
                return
            self._start_timer = None
            # The Attempt is still opening (an ffmpegdirect open can hang):
            # stop it and only fail the Attempt -- which may open the next
            # one -- once it is fully gone (ADR 0007).
            if self._phase == 'reconnect':
                self._stop_then(self._reconnect_attempt_failed)
            else:
                self._stop_then(self._start_attempt_failed)

    def _reconnect_fire(self, attempt_number):
        other_addon = self.player.playing_other_item()  # Kodi call, lock not held
        with self._lock:
            self.logger.debug('Playback timer: reconnect attempt {0}'.format(attempt_number))
            # Only the most recently scheduled Attempt may fire: a timer
            # cancelled after it had already started must not open a
            # second, concurrent stream.
            if (not self._alive or self._phase != 'reconnect'
                    or attempt_number != self._reconnect_delay_index):
                return
            self._reconnect_timer = None
            if other_addon:
                # Another add-on started playback after the Drop: never open
                # a Reconnect Attempt over it.
                self._end_externally('other_addon')
                return
            self._begin_attempt('reconnect', attempt_number, self._form)

    def _start_attempt_failed(self):
        self._cancel_start_timer()
        self.player.stop()
        url = self._current_url
        headers = self._current_headers
        attempt_number = self._attempt_number
        self.logger.debug(
            'Playback probe: attempt {0} form={1}'.format(
                attempt_number, self._form if self._form else '-'
            )
        )
        # Run the network probe with the lock released: it can take up to
        # PROBE_TIMEOUT_SECONDS and must never block abort() (called from
        # the UI thread on Back) or other callbacks.
        self._probing = True
        self._lock.release()
        try:
            probe_status = self.probe(url, headers)
        finally:
            self._lock.acquire()
            self._probing = False

        if not self._alive:
            # Aborted (or otherwise ended) while the probe was in flight;
            # discard the result rather than acting on a dead session.
            return

        self._log_attempt('start-failure', probe_status)

        classification = _classify(probe_status, self.snapshot['kind'])
        if classification in ('login_rejected', 'connection_limit', 'unavailable'):
            self._fail(classification)
            return

        if attempt_number >= MAX_START_ATTEMPTS:
            self._fail('unavailable')
            return

        next_form = self._next_form_for_attempt2()
        if next_form is _NO_FALLBACK:
            self._fail('unavailable')
            return
        self._begin_attempt('start', attempt_number + 1, next_form)

    def _reconnect_attempt_failed(self):
        self._cancel_start_timer()
        self.player.stop()
        self._log_attempt('start-failure')
        if self._reconnect_delay_index < len(RECONNECT_DELAYS):
            self._schedule_next_reconnect()
        else:
            self._fail('unavailable')

    def _enter_reconnecting(self, stalled=False):
        self._cancel_stall_watchdog()
        if not stalled:
            if self.player.playing_other_item():
                # Kodimate's item ended because another add-on's replaced
                # it: an external stop, not a Drop. Leave its playback alone.
                self._end_externally('other_addon')
                return
            # A Drop: the player has already stopped on its own.
            self.player.stop()
        self._debug_attempt_outcome('stalled' if stalled else 'dropped')
        self._phase = 'reconnect'
        self._reconnect_delay_index = 0
        self.state = 'reconnecting'
        self.reason = None
        self.on_state('reconnecting', None)
        if stalled:
            # The stalled stream is still open: stop it and wait until it
            # is fully gone before the first Reconnect Attempt (ADR 0007).
            self._stop_then(self._schedule_next_reconnect)
        else:
            self._schedule_next_reconnect()

    def _schedule_next_reconnect(self):
        # Never leave an earlier Reconnect Attempt timer running alongside
        # the new one: two would mean two Attempts fighting over the player.
        self._cancel_reconnect_timer()
        delay = RECONNECT_DELAYS[self._reconnect_delay_index]
        attempt_number = self._reconnect_delay_index + 1
        self._reconnect_delay_index += 1
        self._reconnect_timer = self.scheduler(
            delay, lambda: self._reconnect_fire(attempt_number)
        )

    def _between_attempts(self):
        """True while no stream of this session is open: a Reconnect
        Attempt is scheduled but not yet started, or a stopped stream is
        still being waited out."""
        return self._reconnect_timer is not None or self._stop_wait is not None

    # -- stall watchdog (issue #79) -----------------------------------------

    def _arm_stall_watchdog(self):
        # Live sessions only: a Catch-up stream legitimately stops moving at
        # its programme's end, which the window routes to Up-next.
        if self.position is None or self.catchup is not None:
            return
        self._cancel_stall_watchdog()
        token = self._stall_token
        self._stall_ref_position = None
        self._stall_ref_clock = self.clock()
        self._stall_timer = self.scheduler(STALL_POLL_SECONDS, lambda: self._stall_poll(token))

    def _cancel_stall_watchdog(self):
        self._stall_token += 1
        if self._stall_timer is not None:
            self._stall_timer.cancel()
            self._stall_timer = None

    def _stall_poll(self, token):
        with self._lock:
            if token != self._stall_token or not self._alive or self.state != 'playing':
                return
        # Ask Kodi outside the lock: player callbacks must never wait on a
        # Kodi call made from this timer thread.
        try:
            paused = bool(self.paused())
            position = self.position()
        except Exception:
            paused, position = False, None
        with self._lock:
            if token != self._stall_token or not self._alive or self.state != 'playing':
                return
            now = self.clock()
            if paused or position is None:
                # User pause, or nothing to measure: no evidence of a stall;
                # resuming gets a full STALL_TIMEOUT_SECONDS.
                self._stall_ref_position = None
                self._stall_ref_clock = now
            elif (self._stall_ref_position is None
                    or abs(position - self._stall_ref_position) >= STALL_PROGRESS_SECONDS):
                # Progress is the position moving, either way: playing
                # Behind live inside the Timeshift buffer, or a seek, counts.
                self._stall_ref_position = position
                self._stall_ref_clock = now
            elif now - self._stall_ref_clock >= STALL_TIMEOUT_SECONDS:
                self._stall_timer = None
                self.logger.log(
                    'Playback stalled channel={0} provider={1} position={2:.1f}s '
                    'no progress for {3:.1f}s; reconnecting'.format(
                        self.snapshot['channel_key'], self.snapshot['provider_id'],
                        position, now - self._stall_ref_clock,
                    )
                )
                self._enter_reconnecting(stalled=True)
                return
            self._stall_timer = self.scheduler(STALL_POLL_SECONDS, lambda: self._stall_poll(token))

    # -- replacing a stream the session stopped itself (ADR 0007) -------------

    def _stop_then(self, then):
        """Stop the player and run `then` (with the lock held) only once the
        stopped stream is fully gone (`StopWait`). Stop-then-immediately-open
        on a stalled or still-opening inputstream.ffmpegdirect stream crashed
        Kodi (#80). Until then every player callback is consumed as that
        stream's own teardown."""
        self._cancel_stop_wait()

        def gone():
            self._stop_wait = None
            then()
        self._stop_wait = StopWait(
            self.player, self.scheduler, self.clock, self._lock,
            on_gone=gone, on_stuck=lambda: self._fail('unavailable'),
            logger=self.logger, label='Playback',
        )
        self.player.stop()
        self._stop_wait.start()

    def _cancel_stop_wait(self):
        if self._stop_wait is not None:
            self._stop_wait.cancel()
            self._stop_wait = None

    def _fail(self, reason):
        self._cancel_start_timer()
        self._cancel_reconnect_timer()
        self._cancel_stall_watchdog()
        self._cancel_stop_wait()
        if self.catchup is not None:
            reason = 'catchup_unavailable'
        self.state = 'failed'
        self.reason = reason
        self._alive = False
        self.logger.log(
            'Playback session failed: reason={0} channel={1} provider={2} '
            'phase={3} attempts={4}'.format(
                reason, self.snapshot['channel_key'], self.snapshot['provider_id'],
                self._phase if self._phase else '-', self._attempt_number,
            )
        )
        self.on_state('failed', reason)

    # -- attempt bookkeeping ----------------------------------------------

    def _begin_attempt(self, phase, attempt_number, form):
        self._phase = phase
        self._attempt_number = attempt_number
        self._form = form
        self._current_url, self._current_headers = self._url_and_headers(form)
        self._av_started_at = None
        self._attempt_start_clock = self.clock()
        self.state = 'reconnecting' if phase == 'reconnect' else 'connecting'
        self.reason = None
        self.logger.debug(
            'Playback attempt {0} phase={1} form={2}'.format(
                attempt_number, phase, form if form else '-'
            )
        )
        if self._current_url is None:
            # Catch-up only: the Channel's mode cannot produce a URL at all
            # (e.g. M3U `default` mode, no catchup-source, non-XC live URL).
            # Not retryable, so fail the Attempt outright without playing.
            self._fail('catchup_unavailable')
            return
        # One decision drives both the properties and the URL, so they can't
        # drift apart (issue #81).
        if not self.uses_inputstream:
            mime_type, properties = _native_mime_and_properties(self._current_url)
            # Kodi's own player: resolve the 302 ourselves so the player's
            # request is the only one that fetches the stream (ba15e73).
            play_url = self.resolver(self._current_url, self._current_headers)
            if play_url != self._current_url:
                self.logger.debug(
                    'Playback redirect resolved for attempt {0}'.format(attempt_number)
                )
        else:
            if self.catchup is None:
                mime_type, properties = _timeshift_mime_and_properties(self._current_url)
            else:
                mime_type, properties = self._catchup_mime_and_properties(self._form)
            # ffmpegdirect re-requests the URL it was given each time the
            # edge closes a chunk; a one-time edge URL then freezes the
            # stream. The original URL redirects to a fresh edge every time
            # (ADR 0006, amended 2026-11-06 for #81).
            play_url = self._current_url
        self.player.play(play_url, self._current_headers, mime_type=mime_type, properties=properties)
        self._arm_start_timer()
        self.on_state(self.state, None)

    def _initial_form(self):
        if self.snapshot['kind'] != 'xtream':
            return None
        if self.catchup is not None:
            configured = self.snapshot.get('catchup_url_form')
            return configured if configured in ('path', 'query') else 'path'
        return urls.live_form(self.snapshot, self.snapshot.get('allowed_output_formats'))

    def _next_form_for_attempt2(self):
        if self.snapshot['kind'] == 'xtream':
            if self.catchup is not None:
                return 'query' if self._form == 'path' else 'path'
            other = 'm3u8' if self._form == 'ts' else 'ts'
            allowed = self.snapshot.get('allowed_output_formats')
            if other == 'm3u8' and allowed is not None and 'm3u8' not in allowed:
                return _NO_FALLBACK
            return other
        if self.catchup is not None:
            return _NO_FALLBACK
        return self._form

    def _catchup_url_and_headers(self, form):
        snapshot = self.snapshot
        start = int(self.catchup['start'] + self._catchup_offset_seconds)
        end = self.catchup['end']
        now = int(self.catchup['now'])
        offset = tz.zone_offset_seconds(snapshot.get('server_timezone'), start)
        if snapshot['kind'] == 'xtream':
            start_local = urls.xtream_local_start(
                start, offset,
                {'catchup_correction_hours': snapshot.get('provider_catchup_correction_hours')},
            )
            duration_seconds = max(0, end - start)
            minutes = max(1, duration_seconds // 60)
            ext = urls.live_form(snapshot, snapshot.get('allowed_output_formats'))
            url = urls.xtream_catchup_url(
                snapshot['xtream_host'], snapshot['xtream_username'],
                snapshot['xtream_password'], snapshot['channel_key'],
                start_local, minutes, form=form, ext=ext,
            )
        else:
            corrected_start = urls.corrected_start(
                start, snapshot,
                {'catchup_correction_hours': snapshot.get('provider_catchup_correction_hours')},
            )
            url = urls.m3u_catchup_url(
                snapshot, corrected_start, end, now, self.catchup.get('catchup_id'),
                local_offset_seconds=offset,
            )
        if url is None:
            return None, None
        headers = dict(snapshot.get('headers') or {})
        if 'User-Agent' not in headers and snapshot.get('user_agent'):
            headers['User-Agent'] = snapshot['user_agent']
        return url, headers

    def _catchup_mime_and_properties(self, form):
        """Catch-up Attempt property set (issue #75 part 2): hands
        ffmpegdirect the catchup-mode format string and programme/buffer
        times so it performs seeking/skipping itself. `spec` is guaranteed
        non-None here -- it is None in exactly the cases
        `_catchup_url_and_headers` already returns None for, which
        `_begin_attempt` has already failed the Attempt on before this is
        called."""
        snapshot = self.snapshot
        spec = urls.catchup_format_spec(snapshot, form)
        headers = dict(snapshot.get('headers') or {})
        if 'User-Agent' not in headers and snapshot.get('user_agent'):
            headers['User-Agent'] = snapshot['user_agent']
        pipe = '|' + urlencode(headers) if headers else ''

        properties = dict(_CATCHUP_PROPERTIES)
        mime_type = _apply_manifest_mime(self._current_url, properties)

        if snapshot['kind'] == 'xtream':
            correction = urls.correction_seconds(None, snapshot.get('provider_catchup_correction_hours'))
            default_url = urls.xtream_live_url(
                snapshot['xtream_host'], snapshot['xtream_username'],
                snapshot['xtream_password'], snapshot['channel_key'],
                urls.live_form(snapshot, snapshot.get('allowed_output_formats')),
            )
        else:
            correction = urls.correction_seconds(
                snapshot.get('catchup_correction_hours'), snapshot.get('provider_catchup_correction_hours'),
            )
            default_url = urls.m3u_live_url(snapshot)

        start = self.catchup['start']
        if spec['wall_clock']:
            shift = (
                self.host_offset(start)
                - tz.zone_offset_seconds(snapshot.get('server_timezone'), start)
                + correction
            )
        else:
            shift = correction

        now = int(self.catchup['now'])
        # A user catchup-source template may already carry its own
        # '|Key=Value' pipe (urls.m3u_catchup_template keeps it verbatim);
        # only append ours when the string doesn't already have one, same
        # rule as urls._finish.
        properties['inputstream.ffmpegdirect.default_url'] = (
            default_url if '|' in default_url else default_url + pipe
        )
        properties['inputstream.ffmpegdirect.playback_as_live'] = (
            'true' if self.catchup['end'] > now else 'false'
        )
        properties['inputstream.ffmpegdirect.programme_start_time'] = str(self.catchup['start'])
        properties['inputstream.ffmpegdirect.programme_end_time'] = str(self.catchup['end'])
        format_string = spec['format_string']
        properties['inputstream.ffmpegdirect.catchup_url_format_string'] = (
            format_string if '|' in format_string else format_string + pipe
        )
        properties['inputstream.ffmpegdirect.catchup_buffer_start_time'] = str(self.catchup['start'])
        properties['inputstream.ffmpegdirect.catchup_buffer_end_time'] = str(self.catchup['end'])
        properties['inputstream.ffmpegdirect.catchup_buffer_offset'] = str(self._catchup_offset_seconds)
        properties['inputstream.ffmpegdirect.catchup_granularity'] = str(spec['granularity'])
        properties['inputstream.ffmpegdirect.catchup_terminates'] = (
            'true' if urls.catchup_terminates(spec['format_string']) else 'false'
        )
        properties['inputstream.ffmpegdirect.timezone_shift'] = str(shift)
        properties['inputstream.ffmpegdirect.default_programme_duration'] = '14400'
        catchup_id = self.catchup.get('catchup_id')
        if catchup_id is not None:
            properties['inputstream.ffmpegdirect.programme_catchup_id'] = str(catchup_id)

        return mime_type, properties

    def _url_and_headers(self, form):
        if self.catchup is not None:
            return self._catchup_url_and_headers(form)
        snapshot = self.snapshot
        if snapshot['kind'] == 'xtream':
            url = urls.xtream_live_url(
                snapshot['xtream_host'], snapshot['xtream_username'],
                snapshot['xtream_password'], snapshot['channel_key'], form,
            )
        else:
            url = urls.m3u_live_url(snapshot)
        headers = dict(snapshot.get('headers') or {})
        if 'User-Agent' not in headers and snapshot.get('user_agent'):
            headers['User-Agent'] = snapshot['user_agent']
        return url, headers

    def _arm_start_timer(self):
        self._cancel_start_timer()
        self._start_timer = self.scheduler(START_TIMEOUT_SECONDS, self._on_start_timeout)

    def _cancel_start_timer(self):
        if self._start_timer is not None:
            self._start_timer.cancel()
            self._start_timer = None

    def _cancel_reconnect_timer(self):
        if self._reconnect_timer is not None:
            self._reconnect_timer.cancel()
            self._reconnect_timer = None

    def _max_attempts_for_phase(self):
        return MAX_START_ATTEMPTS if self._phase == 'start' else len(RECONNECT_DELAYS)

    def _log_attempt(self, outcome, probe_status=None):
        elapsed = self.clock() - self._attempt_start_clock
        self.logger.log(
            'Playback attempt {0}/{1} channel={2} provider={3} form={4} '
            'outcome={5} probe={6} elapsed={7:.1f}s'.format(
                self._attempt_number, self._max_attempts_for_phase(),
                self.snapshot['channel_key'], self.snapshot['provider_id'],
                self._form if self._form else '-', outcome,
                probe_status if probe_status is not None else '-', elapsed,
            )
        )

    def _debug_attempt_outcome(self, outcome):
        """Same shape as _log_attempt but at DEBUG level, for outcomes that
        are not the one-INFO-line-per-Attempt the spec calls for (a Drop
        ends the Playing Attempt outside the Attempt sequence, and an abort
        is a user action, not an Attempt outcome)."""
        elapsed = self.clock() - self._attempt_start_clock
        self.logger.debug(
            'Playback attempt {0}/{1} channel={2} provider={3} form={4} '
            'outcome={5} elapsed={6:.1f}s'.format(
                self._attempt_number, self._max_attempts_for_phase(),
                self.snapshot['channel_key'], self.snapshot['provider_id'],
                self._form if self._form else '-', outcome, elapsed,
            )
        )
