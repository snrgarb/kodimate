# -*- coding: utf-8 -*-
from kodimate import playback
from kodimate import db
from kodimate import providers


class FakePlayer(object):
    def __init__(self):
        self.plays = []
        self.mime_types = []
        self.properties = []
        self.stop_calls = 0
        # What isPlaying() reports; the stall tests flip it to model Kodi
        # still tearing the old stream down after stop().
        self.playing = False
        # What playing_other_item() reports: another add-on's item now has
        # the player (KodimatePlayer.playing_other_item).
        self.other_playing = False

    def play(self, url, headers, mime_type=None, properties=None):
        self.plays.append((url, headers))
        self.mime_types.append(mime_type)
        self.properties.append(properties)

    def stop(self):
        self.stop_calls += 1

    def isPlaying(self):
        return self.playing

    def playing_other_item(self):
        return self.other_playing


class FakeScheduler(object):
    """Manual scheduler: advance(seconds) fires due handles in schedule order."""

    def __init__(self):
        self._pending = []  # [handle_id, due_at, fn, cancelled]
        self._now = 0
        self._next_id = 0

    def __call__(self, delay_seconds, fn):
        self._next_id += 1
        entry = {'id': self._next_id, 'due': self._now + delay_seconds, 'fn': fn, 'cancelled': False}
        self._pending.append(entry)
        return _Handle(entry)

    def advance(self, seconds):
        self._now += seconds
        due = [e for e in self._pending if not e['cancelled'] and e['due'] <= self._now]
        self._pending = [e for e in self._pending if e not in due]
        for entry in due:
            entry['fn']()


class _Handle(object):
    def __init__(self, entry):
        self._entry = entry

    def cancel(self):
        self._entry['cancelled'] = True


class FakeClock(object):
    def __init__(self):
        self.value = 0.0

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


class ScriptedProbe(object):
    def __init__(self, results):
        self._results = list(results)
        self.calls = []

    def __call__(self, url, headers):
        self.calls.append((url, headers))
        return self._results.pop(0)


class FakeLogger(object):
    def __init__(self):
        self.info_lines = []
        self.debug_lines = []

    def log(self, msg, level=None):
        self.info_lines.append(msg)

    def debug(self, msg):
        self.debug_lines.append(msg)


class RecordingPersist(object):
    def __init__(self):
        self.calls = []

    def __call__(self, provider_id, form):
        self.calls.append((provider_id, form))


class StateRecorder(object):
    def __init__(self):
        self.calls = []

    def __call__(self, state, reason):
        self.calls.append((state, reason))


def _xtream_snapshot(**overrides):
    snapshot = {
        'channel_key': '123',
        'name': 'Alpha',
        'stream_url': None,
        'headers': {},
        'number': 1,
        'provider_id': 7,
        'kind': 'xtream',
        'xtream_host': 'http://panel.example',
        'xtream_username': 'user',
        'xtream_password': 'pass',
        'user_agent': None,
        'stream_format': None,
        'learned_stream_format': None,
        'allowed_output_formats': None,
        'max_connections': 1,
    }
    snapshot.update(overrides)
    return snapshot


def _m3u_snapshot(**overrides):
    snapshot = {
        'channel_key': 'a',
        'name': 'Alpha',
        'stream_url': 'http://cdn.example/a.m3u8',
        'headers': {},
        'number': 1,
        'provider_id': 5,
        'kind': 'm3u',
        'xtream_host': None,
        'xtream_username': None,
        'xtream_password': None,
        'user_agent': None,
        'stream_format': None,
        'learned_stream_format': None,
        'allowed_output_formats': None,
        'max_connections': None,
    }
    snapshot.update(overrides)
    return snapshot


class RecordingResolver(object):
    def __init__(self, results=None):
        self._results = list(results) if results is not None else None
        self.calls = []

    def __call__(self, url, headers):
        self.calls.append((url, headers))
        if self._results is not None:
            return self._results.pop(0)
        return url


def _session(snapshot, probe_results=None, persist=None, resolver=None, **session_kwargs):
    player = FakePlayer()
    scheduler = FakeScheduler()
    clock = FakeClock()
    probe = ScriptedProbe(probe_results or [])
    logger = FakeLogger()
    state = StateRecorder()
    persist = persist if persist is not None else RecordingPersist()
    kwargs = dict(session_kwargs)
    if resolver is not None:
        kwargs['resolver'] = resolver
    session = playback.PlaybackSession(
        snapshot, player, probe, scheduler, clock, persist, state, logger=logger, **kwargs
    )
    return session, player, scheduler, clock, probe, logger, state, persist


def _catchup_xtream_snapshot(**overrides):
    overrides.setdefault('catchup_url_form', 'auto')
    overrides.setdefault('provider_catchup_correction_hours', 0)
    overrides.setdefault('catchup_correction_hours', 0)
    return _xtream_snapshot(**overrides)


def _catchup_m3u_snapshot(**overrides):
    overrides.setdefault('catchup_mode', 'default')
    overrides.setdefault('catchup_source', None)
    overrides.setdefault('provider_catchup_correction_hours', 0)
    overrides.setdefault('catchup_correction_hours', 0)
    return _m3u_snapshot(**overrides)


def _catchup_session(snapshot, catchup, probe_results=None, persist_catchup=None, resolver=None,
                     **session_kwargs):
    player = FakePlayer()
    scheduler = FakeScheduler()
    clock = FakeClock()
    probe = ScriptedProbe(probe_results or [])
    logger = FakeLogger()
    state = StateRecorder()
    persist_learned = RecordingPersist()
    persist_catchup = persist_catchup if persist_catchup is not None else RecordingPersist()
    kwargs = dict(session_kwargs)
    if resolver is not None:
        kwargs['resolver'] = resolver
    session = playback.PlaybackSession(
        snapshot, player, probe, scheduler, clock, persist_learned, state, logger=logger,
        catchup=catchup, persist_catchup_form=persist_catchup, **kwargs
    )
    return session, player, scheduler, clock, probe, logger, state, persist_learned, persist_catchup


def test_catchup_offset_initialises_offset_seconds_and_shifts_start():
    catchup = {'start': 1000, 'end': 4600, 'now': 5000, 'offset': 300}
    session, player, scheduler, clock, probe, logger, state, persist_learned, persist_catchup = \
        _catchup_session(_catchup_xtream_snapshot(), catchup)

    session.start()

    url = player.plays[0][0]
    # duration = min(end, now) - (start + offset) = 4600 - 1300 = 3300s = 55 minutes
    assert '/55/' in url


def test_catchup_xtream_attempt1_uses_path_form_and_minutes_from_window():
    catchup = {'start': 1000, 'end': 4600, 'now': 5000}  # 1h programme, all past
    session, player, scheduler, clock, probe, logger, state, persist_learned, persist_catchup = \
        _catchup_session(_catchup_xtream_snapshot(), catchup)

    session.start()

    assert len(player.plays) == 1
    url = player.plays[0][0]
    assert '/timeshift/' in url
    assert url.endswith('.ts')
    # duration = min(end, now) - start = 4600 - 1000 = 3600s = 60 minutes
    assert '/60/' in url


def test_catchup_xtream_alternate_form_retry_after_transient_probe():
    catchup = {'start': 1000, 'end': 4600, 'now': 5000}
    session, player, scheduler, clock, probe, logger, state, persist_learned, persist_catchup = \
        _catchup_session(_catchup_xtream_snapshot(), catchup, probe_results=[404])

    session.start()
    assert '/timeshift/' in player.plays[0][0]

    session.on_error()

    assert len(player.plays) == 2
    assert 'streaming/timeshift.php' in player.plays[1][0]
    assert state.calls[-1] == ('connecting', None)

    session.on_av_started()

    assert state.calls[-1] == ('playing', None)
    assert persist_catchup.calls == [(7, 'query')]
    assert persist_learned.calls == []  # never the live-form learner


def test_catchup_pinned_form_never_persisted():
    catchup = {'start': 1000, 'end': 4600, 'now': 5000}
    session, player, scheduler, clock, probe, logger, state, persist_learned, persist_catchup = \
        _catchup_session(_catchup_xtream_snapshot(catchup_url_form='path'), catchup, probe_results=[404])

    session.start()
    session.on_error()
    session.on_av_started()

    assert persist_catchup.calls == []


def test_catchup_m3u_no_retry_fails_catchup_unavailable():
    catchup = {'start': 1000, 'end': 4600, 'now': 5000}
    session, player, scheduler, clock, probe, logger, state, persist_learned, persist_catchup = \
        _catchup_session(
            _catchup_m3u_snapshot(stream_url='http://host/live/u/p/42.ts'),
            catchup, probe_results=['timeout'],
        )

    session.start()
    session.on_error()

    assert len(player.plays) == 1
    assert state.calls[-1] == ('failed', 'catchup_unavailable')


def test_catchup_m3u_unbuildable_url_fails_immediately_with_no_play():
    # default mode, no catchup-source, non-XC-shaped live URL: no URL can be
    # built at all, so the Attempt must fail without ever calling player.play.
    catchup = {'start': 1000, 'end': 4600, 'now': 5000}
    session, player, scheduler, clock, probe, logger, state, persist_learned, persist_catchup = \
        _catchup_session(_catchup_m3u_snapshot(), catchup)

    session.start()

    assert len(player.plays) == 0
    assert state.calls[-1] == ('failed', 'catchup_unavailable')


def test_catchup_login_rejected_still_classifies_but_fails_catchup_unavailable():
    catchup = {'start': 1000, 'end': 4600, 'now': 5000}
    session, player, scheduler, clock, probe, logger, state, persist_learned, persist_catchup = \
        _catchup_session(_catchup_xtream_snapshot(), catchup, probe_results=[401])

    session.start()
    session.on_error()

    assert len(player.plays) == 1  # no second attempt after login_rejected
    assert state.calls[-1] == ('failed', 'catchup_unavailable')


def test_catchup_exhausted_alternate_form_fails_catchup_unavailable():
    catchup = {'start': 1000, 'end': 4600, 'now': 5000}
    session, player, scheduler, clock, probe, logger, state, persist_learned, persist_catchup = \
        _catchup_session(_catchup_xtream_snapshot(), catchup, probe_results=[404, 404])

    session.start()
    session.on_error()
    session.on_error()

    assert len(player.plays) == 2
    assert state.calls[-1] == ('failed', 'catchup_unavailable')


def test_catchup_drop_reconnects_with_same_offset_as_attempt1():
    catchup = {'start': 1000, 'end': 100000, 'now': 5000}
    session, player, scheduler, clock, probe, logger, state, persist_learned, persist_catchup = \
        _catchup_session(_catchup_xtream_snapshot(), catchup)

    session.start()
    session.on_av_started()
    clock.advance(30)  # elapsed time while playing must not shift the offset

    session.on_ended()  # drop past 5s -> reconnecting

    assert state.calls[-1] == ('reconnecting', None)
    plays_before = len(player.plays)
    scheduler.advance(0)

    assert len(player.plays) == plays_before + 1
    new_url = player.plays[-1][0]
    # The reconnect Attempt reuses the session's initial offset verbatim.
    assert new_url == player.plays[0][0]


def test_catchup_reconnect_exhaustion_fails_catchup_unavailable():
    catchup = {'start': 1000, 'end': 100000, 'now': 5000}
    session, player, scheduler, clock, probe, logger, state, persist_learned, persist_catchup = \
        _catchup_session(
            _catchup_m3u_snapshot(stream_url='http://host/live/u/p/42.ts'), catchup,
        )

    session.start()
    session.on_av_started()
    clock.advance(10)
    session.on_ended()
    scheduler.advance(0)
    session.on_ended()
    scheduler.advance(3)
    session.on_ended()
    scheduler.advance(6)
    session.on_ended()

    assert state.calls[-1] == ('failed', 'catchup_unavailable')


def test_catchup_xtream_uses_provider_correction_not_channel_correction():
    # programme starts at epoch 3600 = 1970-01-01:01-00; a +1h provider
    # correction should shift the timeshift stamp back an hour, to :00-00.
    # A non-zero channel-level correction must be ignored for this call.
    catchup = {'start': 3600, 'end': 7200, 'now': 8000}
    session, player, scheduler, clock, probe, logger, state, persist_learned, persist_catchup = \
        _catchup_session(
            _catchup_xtream_snapshot(provider_catchup_correction_hours=1,
                                      catchup_correction_hours=5),
            catchup,
        )

    session.start()

    url = player.plays[0][0]
    assert '1970-01-01:00-00' in url


def test_catchup_xtream_stamp_uses_server_timezone_september_dst():
    # 2026-09-17T12:00:00Z -> America/Toronto is EDT (-4h) in September.
    epoch = 1789646400
    catchup = {'start': epoch, 'end': epoch + 3600, 'now': epoch + 4000}
    session, player, scheduler, clock, probe, logger, state, persist_learned, persist_catchup = \
        _catchup_session(
            _catchup_xtream_snapshot(server_timezone='America/Toronto'), catchup,
        )

    session.start()

    from datetime import datetime
    expected_stamp = datetime.utcfromtimestamp(epoch - 14400).strftime('%Y-%m-%d:%H-%M')
    assert expected_stamp in player.plays[0][0]


def test_catchup_xtream_stamp_uses_server_timezone_january_no_dst():
    # 2026-01-17T12:00:00Z -> America/Toronto is EST (-5h) in January.
    epoch = 1768651200
    catchup = {'start': epoch, 'end': epoch + 3600, 'now': epoch + 4000}
    session, player, scheduler, clock, probe, logger, state, persist_learned, persist_catchup = \
        _catchup_session(
            _catchup_xtream_snapshot(server_timezone='America/Toronto'), catchup,
        )

    session.start()

    from datetime import datetime
    expected_stamp = datetime.utcfromtimestamp(epoch - 18000).strftime('%Y-%m-%d:%H-%M')
    assert expected_stamp in player.plays[0][0]


def test_catchup_m3u_default_no_source_xc_shaped_uses_server_timezone():
    epoch = 1789646400  # September -> Toronto -4h
    catchup = {'start': epoch, 'end': epoch + 3600, 'now': epoch + 4000}
    snapshot = _catchup_m3u_snapshot(
        stream_url='https://xc.example/live/u/p/1.ts',
        server_timezone='America/Toronto',
    )
    session, player, scheduler, clock, probe, logger, state, persist_learned, persist_catchup = \
        _catchup_session(snapshot, catchup)

    session.start()

    from datetime import datetime
    expected_stamp = datetime.utcfromtimestamp(epoch - 14400).strftime('%Y-%m-%d:%H-%M')
    url = player.plays[0][0]
    assert '/timeshift/' in url
    assert expected_stamp in url


def test_live_catchup_none_behaviour_unchanged():
    session, player, scheduler, clock, probe, logger, state, persist = _session(_xtream_snapshot())
    session.start()
    session.on_av_started()
    assert state.calls[-1] == ('playing', None)
    assert session.catchup is None


def test_connecting_then_playing_on_av_started():
    session, player, scheduler, clock, probe, logger, state, persist = _session(_xtream_snapshot())

    session.start()
    assert state.calls == [('connecting', None)]
    assert len(player.plays) == 1
    assert player.plays[0][0] == 'http://panel.example/live/user/pass/123.ts'

    session.on_av_started()

    assert state.calls[-1] == ('playing', None)
    assert session.state == 'playing'
    assert logger.info_lines[-1].startswith('Playback attempt 1/2')
    assert 'outcome=playing' in logger.info_lines[-1]


def test_error_then_401_fails_login_rejected_after_one_attempt():
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _xtream_snapshot(), probe_results=[401],
    )
    session.start()

    session.on_error()

    assert state.calls[-1] == ('failed', 'login_rejected')
    assert len(player.plays) == 1
    assert 'outcome=start-failure' in logger.info_lines[-2]
    assert 'probe=401' in logger.info_lines[-2]


def test_429_fails_connection_limit():
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _xtream_snapshot(), probe_results=[429],
    )
    session.start()

    session.on_error()

    assert state.calls[-1] == ('failed', 'connection_limit')


def test_m3u_404_fails_unavailable_with_no_second_attempt():
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _m3u_snapshot(), probe_results=[404],
    )
    session.start()

    session.on_error()

    assert state.calls[-1] == ('failed', 'unavailable')
    assert len(player.plays) == 1


def test_xtream_404_ts_falls_back_to_m3u8_and_persists_learned_form():
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _xtream_snapshot(), probe_results=[404],
    )
    session.start()
    assert player.plays[0][0].endswith('.ts')

    session.on_error()

    assert len(player.plays) == 2
    assert player.plays[1][0].endswith('.m3u8')
    assert state.calls[-1] == ('connecting', None)

    session.on_av_started()

    assert state.calls[-1] == ('playing', None)
    assert persist.calls == [(7, 'm3u8')]


def test_m3u8_not_allowed_skips_fallback_and_fails_unavailable():
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _xtream_snapshot(allowed_output_formats=['ts']), probe_results=[404],
    )
    session.start()

    session.on_error()

    assert state.calls[-1] == ('failed', 'unavailable')
    assert len(player.plays) == 1


def test_explicit_stream_format_fallback_success_does_not_persist():
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _xtream_snapshot(stream_format='ts'), probe_results=[404],
    )
    session.start()
    session.on_error()
    session.on_av_started()

    assert state.calls[-1] == ('playing', None)
    assert persist.calls == []


def test_m3u_timeout_retries_same_url_once_then_fails():
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _m3u_snapshot(), probe_results=['timeout', 'timeout'],
    )
    session.start()

    session.on_error()
    assert len(player.plays) == 2
    assert player.plays[0][0] == player.plays[1][0]
    assert state.calls[-1] == ('connecting', None)

    session.on_error()

    assert state.calls[-1] == ('failed', 'unavailable')
    assert len(player.plays) == 2


def test_30s_no_av_timer_is_a_start_failure():
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _m3u_snapshot(), probe_results=[200, 'timeout'],
    )
    session.start()

    clock.advance(30)
    scheduler.advance(30)
    # The timed-out stream is stopped; its stop callback confirms it is gone,
    # and Attempt 2 opens only after the settle (issues #79, #80).
    assert player.stop_calls == 1
    assert len(player.plays) == 1
    session.on_stopped()
    _run(scheduler, clock, playback.STOP_POLL_SECONDS + playback.STOP_SETTLE_SECONDS)

    assert len(player.plays) == 2
    assert state.calls[-1] == ('connecting', None)


def test_drop_under_5s_after_av_start_is_start_failure_with_probe():
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _m3u_snapshot(), probe_results=[200, 200],
    )
    session.start()
    session.on_av_started()
    clock.advance(2)

    session.on_ended()

    assert probe.calls  # probe ran
    assert state.calls[-1] == ('connecting', None)
    assert len(player.plays) == 2


def test_drop_after_5s_enters_reconnecting_with_backoff_and_no_probe():
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _m3u_snapshot(),
    )
    session.start()
    session.on_av_started()
    clock.advance(10)

    session.on_ended()

    assert state.calls[-1] == ('reconnecting', None)
    assert probe.calls == []
    # Attempt at 0s already fired synchronously via scheduler.advance(0)? No:
    # first reconnect attempt is scheduled at delay 0 but only fires on advance.
    plays_before = len(player.plays)
    scheduler.advance(0)
    assert len(player.plays) == plays_before + 1

    # That reconnect attempt also fails to start -> scheduled at +3s
    session.on_ended()
    scheduler.advance(3)
    assert len(player.plays) == plays_before + 2

    # Third attempt at +6s also fails -> Failed unavailable
    session.on_ended()
    scheduler.advance(6)
    assert len(player.plays) == plays_before + 3

    session.on_ended()

    assert state.calls[-1] == ('failed', 'unavailable')
    assert probe.calls == []


def test_reconnect_success_returns_to_playing():
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _m3u_snapshot(),
    )
    session.start()
    session.on_av_started()
    clock.advance(10)
    session.on_ended()
    scheduler.advance(0)

    session.on_av_started()

    assert state.calls[-1] == ('playing', None)
    assert session.state == 'playing'


def test_abort_cancels_timers_and_ignores_late_callbacks():
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _m3u_snapshot(),
    )
    session.start()

    session.abort()

    assert player.stop_calls == 1
    assert state.calls == [('connecting', None)]  # no 'failed' emitted by abort

    # Late callback after abort is ignored.
    session.on_av_started()
    assert state.calls == [('connecting', None)]

    # The 30s timer that would have fired is cancelled: advancing does nothing.
    plays_before = len(player.plays)
    clock.advance(30)
    scheduler.advance(30)
    assert len(player.plays) == plays_before


def test_one_info_log_line_per_attempt_with_no_credentials():
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _xtream_snapshot(), probe_results=[401],
    )
    session.start()
    session.on_error()

    # One line for the Attempt, one for the session entering Failed.
    attempt_lines = [line for line in logger.info_lines if 'Playback attempt' in line]
    assert len(attempt_lines) == 1
    assert len(logger.info_lines) == 2
    for line in logger.info_lines:
        assert 'user' not in line
        assert 'pass' not in line
        assert '***' not in line  # URL is not included in the INFO line at all
        assert 'panel.example' not in line


def test_debug_lines_emitted_for_callbacks():
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _xtream_snapshot(),
    )
    session.start()
    session.on_av_started()

    assert any('onAVStarted' in line for line in logger.debug_lines)


def test_abort_during_probe_is_non_blocking_and_probe_result_is_discarded():
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _xtream_snapshot(),
    )
    events = []

    def slow_probe(url, headers):
        events.append('probe-start')
        # Simulates the UI thread pressing Back while the probe is in
        # flight: abort() must not block waiting for the probe.
        session.abort()
        events.append('probe-end')
        return 404

    session.probe = slow_probe
    session.start()
    plays_before = len(player.plays)

    session.on_error()

    assert events == ['probe-start', 'probe-end']
    assert len(player.plays) == plays_before  # no Attempt 2 started
    assert state.calls == [('connecting', None)]  # no on_state('failed', ...)
    assert player.stop_calls == 2  # attempt-failure stop() + abort() stop()


def test_load_snapshot_reads_channel_and_provider(tmp_path):
    conn = db.open_db(str(tmp_path / "kodimate.db"))
    try:
        provider_id = providers.create_xtream_provider(
            conn, "P1", "http://panel.example", "u", "p",
        )
        conn.execute(
            "INSERT INTO channel (provider_id, channel_key, name, normalised_name, "
            "stream_url, position, headers_json) VALUES (?, '10', 'Ch', 'ch', "
            "'http://x/10.ts', 0, ?)",
            (provider_id, '{"User-Agent": "UA"}'),
        )

        snapshot = playback.load_snapshot(conn, provider_id, '10')

        assert snapshot['channel_key'] == '10'
        assert snapshot['kind'] == 'xtream'
        assert snapshot['headers'] == {'User-Agent': 'UA'}
        assert snapshot['xtream_host'] == 'http://panel.example'
        assert snapshot['provider_name'] == 'P1'
        assert snapshot['catchup_url_form'] == 'path'
        assert snapshot['server_timezone'] is None
    finally:
        conn.close()


def test_load_snapshot_returns_none_when_missing(tmp_path):
    conn = db.open_db(str(tmp_path / "kodimate.db"))
    try:
        assert playback.load_snapshot(conn, 1, 'missing') is None
    finally:
        conn.close()


def test_begin_attempt_plays_resolver_result_but_probes_original_url():
    resolver = RecordingResolver(results=['http://edge.example/live/play/tok/42.ts'])
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _m3u_snapshot(stream_url='http://host/live/u/p/42.ts'), probe_results=[404],
        resolver=resolver,
    )

    session.start()

    original_url = 'http://host/live/u/p/42.ts'
    assert resolver.calls[0][0] == original_url
    assert player.plays[0][0] == 'http://edge.example/live/play/tok/42.ts'

    session.on_error()

    assert probe.calls[0][0] == original_url


def test_begin_attempt_plays_original_url_when_resolver_returns_unchanged():
    resolver = RecordingResolver()  # default: returns url unchanged
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _m3u_snapshot(stream_url='http://host/live/u/p/42.ts'), resolver=resolver,
    )

    session.start()

    assert player.plays[0][0] == 'http://host/live/u/p/42.ts'


def test_mime_type_ts_passed_to_player():
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _m3u_snapshot(stream_url='http://host/live/u/p/42.ts'),
    )

    session.start()

    assert player.mime_types[0] == 'video/mp2t'


def test_mime_type_m3u8_passed_to_player():
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _m3u_snapshot(stream_url='http://host/live/u/p/42.m3u8'),
    )

    session.start()

    assert player.mime_types[0] == 'application/x-mpegURL'


def test_mime_type_ts_ignores_query_string():
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _m3u_snapshot(stream_url='http://host/live/u/p/42.ts?token=x'),
    )

    session.start()

    assert player.mime_types[0] == 'video/mp2t'


def test_mime_type_none_for_unrecognised_extension():
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _m3u_snapshot(stream_url='http://host/live/u/p/42'),
    )

    session.start()

    assert player.mime_types[0] is None


_TIMESHIFT_PROPERTIES = {
    'inputstream': 'inputstream.ffmpegdirect',
    'inputstream.ffmpegdirect.stream_mode': 'timeshift',
    'inputstream.ffmpegdirect.is_realtime_stream': 'true',
    'inputstream.ffmpegdirect.open_mode': 'ffmpeg',
}


def test_live_xtream_ts_attempt_sets_timeshift_properties_and_mime():
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _xtream_snapshot(allowed_output_formats=['ts']), live_timeshift=True,
    )

    session.start()

    assert player.mime_types[0] == 'video/mp2t'
    assert player.properties[0] == _TIMESHIFT_PROPERTIES


def test_live_xtream_m3u8_attempt_sets_timeshift_properties_and_hls_mime():
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _xtream_snapshot(stream_format='m3u8'), live_timeshift=True,
    )

    session.start()

    assert player.mime_types[0] == 'application/x-mpegURL'
    expected = dict(_TIMESHIFT_PROPERTIES)
    expected['inputstream.ffmpegdirect.manifest_type'] = 'hls'
    assert player.properties[0] == expected


def test_live_xtream_attempt2_fallback_also_carries_timeshift_properties():
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _xtream_snapshot(), probe_results=[404], live_timeshift=True,
    )
    session.start()

    session.on_error()

    assert len(player.plays) == 2
    assert player.plays[1][0].endswith('.m3u8')
    expected = dict(_TIMESHIFT_PROPERTIES)
    expected['inputstream.ffmpegdirect.manifest_type'] = 'hls'
    assert player.properties[1] == expected


def test_live_m3u_attempt_sets_timeshift_properties():
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _m3u_snapshot(stream_url='http://host/live/u/p/42.ts'), live_timeshift=True,
    )

    session.start()

    assert player.mime_types[0] == 'video/mp2t'
    assert player.properties[0] == _TIMESHIFT_PROPERTIES


def test_live_reconnect_attempt_carries_timeshift_properties():
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _m3u_snapshot(stream_url='http://host/live/u/p/42.ts'), live_timeshift=True,
    )
    session.start()
    session.on_av_started()
    clock.advance(10)

    session.on_ended()
    scheduler.advance(0)

    assert len(player.plays) == 2
    assert player.properties[1] == _TIMESHIFT_PROPERTIES


def test_live_attempt_plays_natively_by_default():
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _xtream_snapshot(allowed_output_formats=['ts']),
    )

    session.start()

    assert player.mime_types[0] == 'video/mp2t'
    assert player.properties[0] == {}


def test_live_native_m3u8_attempt_has_hls_mime_and_no_inputstream_properties():
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _xtream_snapshot(stream_format='m3u8'),
    )

    session.start()

    assert player.mime_types[0] == 'application/x-mpegURL'
    assert player.properties[0] == {}


def test_live_native_reconnect_attempt_stays_native():
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _m3u_snapshot(stream_url='http://host/live/u/p/42.ts'),
    )
    session.start()
    session.on_av_started()
    clock.advance(10)

    session.on_ended()
    scheduler.advance(0)

    assert len(player.plays) == 2
    assert player.properties[1] == {}


_CATCHUP_PROPERTIES = {
    'inputstream': 'inputstream.ffmpegdirect',
    'inputstream.ffmpegdirect.stream_mode': 'catchup',
    'inputstream.ffmpegdirect.is_realtime_stream': 'true',
    'inputstream.ffmpegdirect.open_mode': 'ffmpeg',
}


def test_catchup_attempt_carries_no_timeshift_properties():
    catchup = {'start': 1000, 'end': 4600, 'now': 1500, 'offset': 0}
    session, player, scheduler, clock, probe, logger, state, persist_learned, persist_catchup = \
        _catchup_session(_catchup_xtream_snapshot(), catchup)

    session.start()

    properties = player.properties[0]
    for key, value in _CATCHUP_PROPERTIES.items():
        assert properties[key] == value
    assert 'inputstream.ffmpegdirect.stream_mode' in properties
    assert properties['inputstream.ffmpegdirect.stream_mode'] != 'timeshift'


def test_catchup_attempt_xtream_path_and_query_format_strings_differ():
    catchup = {'start': 1000, 'end': 4600, 'now': 1500, 'offset': 0}
    session, player, scheduler, clock, probe, logger, state, persist_learned, persist_catchup = \
        _catchup_session(
            _catchup_xtream_snapshot(catchup_url_form='path'), catchup, probe_results=[404],
        )

    session.start()
    session.on_error()

    assert len(player.plays) == 2
    format1 = player.properties[0]['inputstream.ffmpegdirect.catchup_url_format_string']
    format2 = player.properties[1]['inputstream.ffmpegdirect.catchup_url_format_string']
    assert format1 != format2
    assert '/timeshift/' in format1
    assert '/streaming/timeshift.php' in format2
    for properties in (player.properties[0], player.properties[1]):
        for key, value in _CATCHUP_PROPERTIES.items():
            assert properties[key] == value


def test_catchup_attempt_m3u_shift_mode_carries_catchup_properties():
    catchup = {'start': 1000, 'end': 4600, 'now': 1500, 'offset': 0}
    session, player, scheduler, clock, probe, logger, state, persist_learned, persist_catchup = \
        _catchup_session(
            _catchup_m3u_snapshot(
                stream_url='http://host/live/u/p/42.ts', catchup_mode='shift',
            ),
            catchup,
        )

    session.start()

    properties = player.properties[0]
    for key, value in _CATCHUP_PROPERTIES.items():
        assert properties[key] == value
    assert 'utc={utc}' in properties['inputstream.ffmpegdirect.catchup_url_format_string']


def test_catchup_timezone_shift_wall_clock_xtream():
    september_start = 1789473600  # 2026-09-15 12:00 UTC -- America/Toronto is EDT (-14400)
    catchup = {
        'start': september_start, 'end': september_start + 3600, 'now': september_start + 500,
        'offset': 0,
    }
    session, player, scheduler, clock, probe, logger, state, persist_learned, persist_catchup = \
        _catchup_session(
            _catchup_xtream_snapshot(
                server_timezone='America/Toronto', provider_catchup_correction_hours=1.0,
            ),
            catchup,
        )
    session.host_offset = lambda epoch: 3600

    session.start()

    properties = player.properties[0]
    # host_offset(3600) - zone_offset(-14400, EDT) + correction(3600) = 3600+14400+3600
    assert properties['inputstream.ffmpegdirect.timezone_shift'] == str(3600 + 14400 + 3600)


def test_catchup_timezone_shift_epoch_only_m3u_is_correction_only():
    catchup = {'start': 1000, 'end': 4600, 'now': 1500, 'offset': 0}
    session, player, scheduler, clock, probe, logger, state, persist_learned, persist_catchup = \
        _catchup_session(
            _catchup_m3u_snapshot(
                stream_url='http://host/live/u/p/42.ts', catchup_mode='shift',
                provider_catchup_correction_hours=2.0,
            ),
            catchup,
        )
    session.host_offset = lambda epoch: 9999  # must be ignored (epoch-only template)

    session.start()

    properties = player.properties[0]
    assert properties['inputstream.ffmpegdirect.timezone_shift'] == str(2 * 3600)


def test_catchup_playback_as_live_true_for_airing_programme():
    catchup = {'start': 1000, 'end': 4600, 'now': 1500, 'offset': 0}
    session, player, scheduler, clock, probe, logger, state, persist_learned, persist_catchup = \
        _catchup_session(_catchup_xtream_snapshot(), catchup)

    session.start()

    assert player.properties[0]['inputstream.ffmpegdirect.playback_as_live'] == 'true'


def test_catchup_playback_as_live_false_for_past_programme():
    catchup = {'start': 1000, 'end': 1200, 'now': 5000, 'offset': 0}
    session, player, scheduler, clock, probe, logger, state, persist_learned, persist_catchup = \
        _catchup_session(_catchup_xtream_snapshot(), catchup)

    session.start()

    assert player.properties[0]['inputstream.ffmpegdirect.playback_as_live'] == 'false'


def test_catchup_programme_catchup_id_present_only_when_set():
    catchup = {'start': 1000, 'end': 4600, 'now': 1500, 'offset': 0, 'catchup_id': 'abc123'}
    session, player, scheduler, clock, probe, logger, state, persist_learned, persist_catchup = \
        _catchup_session(_catchup_xtream_snapshot(), catchup)

    session.start()

    assert player.properties[0]['inputstream.ffmpegdirect.programme_catchup_id'] == 'abc123'


def test_catchup_programme_catchup_id_absent_when_not_set():
    catchup = {'start': 1000, 'end': 4600, 'now': 1500, 'offset': 0}
    session, player, scheduler, clock, probe, logger, state, persist_learned, persist_catchup = \
        _catchup_session(_catchup_xtream_snapshot(), catchup)

    session.start()

    assert 'inputstream.ffmpegdirect.programme_catchup_id' not in player.properties[0]


def test_catchup_header_pipe_appended_to_format_string_and_default_url():
    catchup = {'start': 1000, 'end': 4600, 'now': 1500, 'offset': 0}
    session, player, scheduler, clock, probe, logger, state, persist_learned, persist_catchup = \
        _catchup_session(
            _catchup_xtream_snapshot(user_agent='Kodimate/1.0'), catchup,
        )

    session.start()

    properties = player.properties[0]
    assert '|User-Agent=Kodimate%2F1.0' in properties['inputstream.ffmpegdirect.catchup_url_format_string']
    assert '|User-Agent=Kodimate%2F1.0' in properties['inputstream.ffmpegdirect.default_url']


def test_catchup_source_own_pipe_is_not_doubled_by_headers_pipe():
    catchup = {'start': 1000, 'end': 4600, 'now': 1500, 'offset': 0}
    session, player, scheduler, clock, probe, logger, state, persist_learned, persist_catchup = \
        _catchup_session(
            _catchup_m3u_snapshot(
                stream_url='http://host/live/u/p/42.ts',
                catchup_mode='default',
                catchup_source='http://foo/x?u={utc}|Referer=x',
                user_agent='Kodimate/1.0',
            ),
            catchup,
        )

    session.start()

    format_string = player.properties[0]['inputstream.ffmpegdirect.catchup_url_format_string']
    assert format_string.endswith('|Referer=x')
    assert format_string.count('|') == 1


def test_catchup_m3u8_template_gets_manifest_type_hls():
    catchup = {'start': 1000, 'end': 4600, 'now': 1500, 'offset': 0}
    session, player, scheduler, clock, probe, logger, state, persist_learned, persist_catchup = \
        _catchup_session(
            _catchup_xtream_snapshot(stream_format='m3u8'), catchup,
        )

    session.start()

    assert player.properties[0]['inputstream.ffmpegdirect.manifest_type'] == 'hls'
    assert player.mime_types[0] == 'application/x-mpegURL'


def test_reconnect_attempt_calls_resolver_again():
    resolver = RecordingResolver(results=[
        'http://host/live/u/p/42.ts',  # attempt 1 (start)
        'http://edge.example/tok2',    # reconnect attempt 1
    ])
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _m3u_snapshot(stream_url='http://host/live/u/p/42.ts'), resolver=resolver,
    )

    session.start()
    session.on_av_started()
    clock.advance(10)
    session.on_ended()  # drop past 5s -> reconnecting
    scheduler.advance(0)

    assert len(resolver.calls) == 2
    assert player.plays[-1][0] == 'http://edge.example/tok2'


def test_retry_attempt_after_start_failure_calls_resolver_again():
    resolver = RecordingResolver()
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _xtream_snapshot(), probe_results=[404], resolver=resolver,
    )

    session.start()
    session.on_error()

    assert len(resolver.calls) == 2
    assert len(player.plays) == 2


def test_ffmpegdirect_live_timeshift_plays_original_url_without_resolving():
    # Issue #81: the edge closes each chunk and ffmpegdirect re-requests the
    # URL it was given, so it must get the redirecting URL, not a one-time edge.
    resolver = RecordingResolver(results=['http://edge.example/tok1'])
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _m3u_snapshot(stream_url='http://host/live/u/p/42.ts', headers={'User-Agent': 'UA'}),
        resolver=resolver, live_timeshift=True,
    )

    session.start()

    assert resolver.calls == []
    assert player.plays[0][0] == 'http://host/live/u/p/42.ts'
    assert player.plays[0][1] == {'User-Agent': 'UA'}
    assert player.properties[0]['inputstream'] == 'inputstream.ffmpegdirect'


def test_ffmpegdirect_live_timeshift_reconnect_plays_original_url():
    resolver = RecordingResolver(results=['http://edge.example/tok1', 'http://edge.example/tok2'])
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _m3u_snapshot(stream_url='http://host/live/u/p/42.ts'), resolver=resolver,
        live_timeshift=True,
    )

    session.start()
    session.on_av_started()
    clock.advance(10)
    session.on_ended()  # drop past 5s -> reconnecting
    scheduler.advance(0)

    assert len(player.plays) == 2
    assert resolver.calls == []
    assert player.plays[-1][0] == 'http://host/live/u/p/42.ts'


def test_native_live_plays_resolved_url():
    resolver = RecordingResolver(results=['http://edge.example/tok1'])
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _m3u_snapshot(stream_url='http://host/live/u/p/42.ts', headers={'User-Agent': 'UA'}),
        resolver=resolver, live_timeshift=False,
    )

    session.start()

    assert resolver.calls == [('http://host/live/u/p/42.ts', {'User-Agent': 'UA'})]
    assert player.plays[0][0] == 'http://edge.example/tok1'
    assert player.plays[0][1] == {'User-Agent': 'UA'}
    assert 'inputstream' not in player.properties[0]


def test_ffmpegdirect_catchup_plays_original_url_without_resolving():
    resolver = RecordingResolver(results=['http://edge.example/tok1'])
    catchup = {'start': 1000, 'end': 4600, 'now': 5000}
    session, player, scheduler, clock, probe, logger, state, persist_learned, persist_catchup = \
        _catchup_session(_catchup_xtream_snapshot(), catchup, resolver=resolver,
                         catchup_inputstream=True)

    session.start()

    assert resolver.calls == []
    assert player.plays[0][0] != 'http://edge.example/tok1'
    assert player.plays[0][0].startswith('http://')
    assert player.properties[0]['inputstream'] == 'inputstream.ffmpegdirect'


def test_native_catchup_plays_resolved_url():
    resolver = RecordingResolver(results=['http://edge.example/tok1'])
    catchup = {'start': 1000, 'end': 4600, 'now': 5000}
    session, player, scheduler, clock, probe, logger, state, persist_learned, persist_catchup = \
        _catchup_session(_catchup_xtream_snapshot(), catchup, resolver=resolver,
                         catchup_inputstream=False)

    session.start()

    assert len(resolver.calls) == 1
    assert player.plays[0][0] == 'http://edge.example/tok1'
    assert 'inputstream' not in player.properties[0]


def test_ffmpegdirect_catchup_reconnect_plays_original_url():
    resolver = RecordingResolver(results=['http://edge.example/tok1', 'http://edge.example/tok2'])
    catchup = {'start': 1000, 'end': 100000, 'now': 5000}
    session, player, scheduler, clock, probe, logger, state, persist_learned, persist_catchup = \
        _catchup_session(_catchup_xtream_snapshot(), catchup, resolver=resolver)

    session.start()
    session.on_av_started()
    clock.advance(30)
    session.on_ended()  # drop past 5s -> reconnecting
    scheduler.advance(0)

    assert len(player.plays) == 2
    assert resolver.calls == []
    assert player.plays[-1][0] == player.plays[0][0]
    assert 'edge.example' not in player.plays[-1][0]


def test_native_catchup_reconnect_plays_resolved_url():
    resolver = RecordingResolver(results=['http://edge.example/tok1', 'http://edge.example/tok2'])
    catchup = {'start': 1000, 'end': 100000, 'now': 5000}
    session, player, scheduler, clock, probe, logger, state, persist_learned, persist_catchup = \
        _catchup_session(_catchup_xtream_snapshot(), catchup, resolver=resolver,
                         catchup_inputstream=False)

    session.start()
    session.on_av_started()
    clock.advance(30)
    session.on_ended()  # drop past 5s -> reconnecting
    scheduler.advance(0)

    assert len(resolver.calls) == 2
    assert player.plays[-1][0] == 'http://edge.example/tok2'


def test_catchup_without_inputstream_plays_catchup_url_natively():
    catchup = {'start': 1000, 'end': 4600, 'now': 1500, 'offset': 0}
    session, player, scheduler, clock, probe, logger, state, persist_learned, persist_catchup = \
        _catchup_session(_catchup_xtream_snapshot(), catchup, catchup_inputstream=False)

    session.start()

    assert '/timeshift/' in player.plays[0][0]
    assert player.properties[0] == {}


# -- issue #77: an external stop ends the Playback Session; a Drop reconnects --

def _playing_session(**kwargs):
    parts = _session(_m3u_snapshot(), **kwargs)
    session, player, scheduler, clock = parts[0], parts[1], parts[2], parts[3]
    session.start()
    session.on_av_started()
    clock.advance(10)
    return parts


def test_external_stop_while_playing_ends_session_without_reconnect_attempts():
    session, player, scheduler, clock, probe, logger, state, persist = _playing_session()
    plays_before = len(player.plays)

    session.on_external_stop()

    assert state.calls[-1] == ('stopped', None)
    assert session.state == 'stopped'
    for _ in range(10):
        clock.advance(10)
        scheduler.advance(10)
    assert len(player.plays) == plays_before
    assert probe.calls == []
    assert player.stop_calls == 0  # it is already stopped; nothing of ours to stop
    assert any('external stop' in line for line in logger.info_lines)


def test_external_stop_while_connecting_cancels_the_start_timer():
    session, player, scheduler, clock, probe, logger, state, persist = _session(_m3u_snapshot())
    session.start()

    session.on_external_stop()
    clock.advance(30)
    scheduler.advance(30)

    assert state.calls[-1] == ('stopped', None)
    assert len(player.plays) == 1
    assert probe.calls == []


def test_external_stop_while_waiting_for_a_reconnect_attempt_cancels_it():
    session, player, scheduler, clock, probe, logger, state, persist = _playing_session()
    session.on_ended()  # Drop -> reconnecting, attempt 1 scheduled at +0s
    assert state.calls[-1] == ('reconnecting', None)
    plays_before = len(player.plays)

    session.on_external_stop()
    scheduler.advance(0)
    scheduler.advance(30)

    assert state.calls[-1] == ('stopped', None)
    assert len(player.plays) == plays_before


def test_callbacks_after_an_external_stop_are_ignored():
    session, player, scheduler, clock, probe, logger, state, persist = _playing_session()
    session.on_external_stop()
    calls_before = list(state.calls)

    session.on_ended()
    session.on_error()
    session.on_av_started()
    session.on_external_stop()
    scheduler.advance(30)

    assert state.calls == calls_before
    assert len(player.plays) == 1


def test_other_addon_playback_ends_session_and_leaves_the_other_playback_alone():
    session, player, scheduler, clock, probe, logger, state, persist = _playing_session()
    session.on_ended()  # Drop -> waiting for reconnect attempt 1
    plays_before = len(player.plays)
    stops_before = player.stop_calls

    session.on_external_stop('other_addon')
    scheduler.advance(30)

    assert state.calls[-1] == ('stopped', None)
    assert len(player.plays) == plays_before
    assert player.stop_calls == stops_before
    assert any('another add-on started playback' in line for line in logger.info_lines)


def test_drop_by_stream_end_still_reconnects():
    session, player, scheduler, clock, probe, logger, state, persist = _playing_session()

    session.on_ended()
    scheduler.advance(0)

    assert state.calls[-1] == ('reconnecting', None)
    assert len(player.plays) == 2


def test_drop_by_error_still_retries():
    session, player, scheduler, clock, probe, logger, state, persist = _playing_session(
        probe_results=[200],
    )

    session.on_error()

    assert len(player.plays) == 2
    assert state.calls[-1] == ('connecting', None)


def test_late_stop_callback_of_a_timed_out_start_attempt_does_not_fail_the_next_one():
    # Kodimate stops attempt 1 on the 30s start timeout; Kodi's
    # onPlayBackStopped for that stop arrives after attempt 2 already began.
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _m3u_snapshot(), probe_results=[200],
    )
    session.start()
    clock.advance(30)
    scheduler.advance(30)
    # No callback within the stop wait: attempt 2 opens once the player is
    # idle (issue #79, ADR 0007).
    _run(scheduler, clock, playback.STOP_CALLBACK_WAIT_SECONDS + playback.STOP_SETTLE_SECONDS + 1)
    assert len(player.plays) == 2

    session.on_stopped()

    assert state.calls[-1] == ('connecting', None)
    session.on_av_started()
    assert state.calls[-1] == ('playing', None)


def test_late_stop_callback_while_waiting_to_reconnect_does_not_schedule_a_second_attempt():
    session, player, scheduler, clock, probe, logger, state, persist = _playing_session()
    session.on_ended()  # Drop
    scheduler.advance(0)  # reconnect attempt 1 plays
    assert len(player.plays) == 2
    clock.advance(30)
    scheduler.advance(30)  # its start timeout: Kodimate stops it and waits (ADR 0007)
    _run(scheduler, clock, playback.STOP_CALLBACK_WAIT_SECONDS + playback.STOP_SETTLE_SECONDS + 1)
    # attempt 2 is now due at +3s

    session.on_stopped()  # Kodi's callback for that stop, arriving late
    scheduler.advance(3)
    assert len(player.plays) == 3
    session.on_av_started()
    scheduler.advance(60)

    assert len(player.plays) == 3
    assert session.state == 'playing'


# -- stall detection (issue #79) ----------------------------------------------

class FakeProgress(object):
    """The player's position (Player.Time) and pause state as the stall
    watchdog reads them."""

    def __init__(self):
        self.position = 0.0
        self.paused = False

    def read_position(self):
        return self.position

    def read_paused(self):
        return self.paused


def _run(scheduler, clock, seconds, progress=None, rate=0.0):
    """Advance clock and scheduler together, one second at a time; `rate`
    is how far the player position moves per second (0 = frozen). Timers
    scheduled at 0s fire straight away, as threading.Timer(0) would."""
    for _ in range(int(seconds)):
        clock.advance(1)
        if progress is not None and progress.position is not None:
            progress.position += rate
        scheduler.advance(1)
        scheduler.advance(0)


def _live_session(**session_kwargs):
    progress = FakeProgress()
    session_kwargs.setdefault('live_timeshift', True)
    parts = _session(
        _m3u_snapshot(stream_url='http://host/live/u/p/42.ts'),
        position=progress.read_position, paused=progress.read_paused, **session_kwargs
    )
    return parts + (progress,)


def _playing_live_session(**kwargs):
    parts = _live_session(**kwargs)
    session, player = parts[0], parts[1]
    session.start()
    player.playing = True
    session.on_av_started()
    return parts


def _past_stall(scheduler, clock, progress):
    _run(scheduler, clock, playback.STALL_TIMEOUT_SECONDS + 2 * playback.STALL_POLL_SECONDS, progress)


def test_stall_while_playing_is_a_drop_and_reconnects_once_the_stream_is_stopped():
    session, player, scheduler, clock, probe, logger, state, persist, progress = _playing_live_session()

    _past_stall(scheduler, clock, progress)

    assert state.calls[-1] == ('reconnecting', None)
    assert player.stop_calls == 1
    assert len(player.plays) == 1  # no new stream while the stalled one may still be up
    assert probe.calls == []
    assert any('stalled' in line for line in logger.info_lines)

    # Kodi tears the stalled stream down and reports it.
    player.playing = False
    session.on_stopped()
    assert session.state == 'reconnecting'  # consumed: not a failed Attempt
    _run(scheduler, clock, playback.STOP_POLL_SECONDS + playback.STOP_SETTLE_SECONDS - 1)
    assert len(player.plays) == 1  # still settling

    _run(scheduler, clock, 1)

    assert len(player.plays) == 2
    assert player.plays[1][0] == player.plays[0][0]
    assert player.properties[1]['inputstream.ffmpegdirect.stream_mode'] == 'timeshift'

    session.on_av_started()
    assert state.calls[-1] == ('playing', None)


def test_stall_recovery_waits_while_the_player_still_reports_playing():
    session, player, scheduler, clock, probe, logger, state, persist, progress = _playing_live_session()
    _past_stall(scheduler, clock, progress)
    session.on_stopped()  # callback arrived, but Kodi still says it is playing

    _run(scheduler, clock, 10)
    assert len(player.plays) == 1

    player.playing = False
    _run(scheduler, clock, playback.STOP_POLL_SECONDS + playback.STOP_SETTLE_SECONDS)

    assert len(player.plays) == 2


def test_stall_recovery_proceeds_without_a_stop_callback_once_the_player_is_idle():
    session, player, scheduler, clock, probe, logger, state, persist, progress = _playing_live_session()
    _past_stall(scheduler, clock, progress)
    player.playing = False

    _run(scheduler, clock, playback.STOP_CALLBACK_WAIT_SECONDS - 1)
    assert len(player.plays) == 1

    _run(scheduler, clock, playback.STOP_POLL_SECONDS + playback.STOP_SETTLE_SECONDS + 1)

    assert len(player.plays) == 2


def test_stall_recovery_fails_rather_than_open_over_a_stream_that_never_stops():
    session, player, scheduler, clock, probe, logger, state, persist, progress = _playing_live_session()
    _past_stall(scheduler, clock, progress)

    _run(scheduler, clock, playback.STOP_WAIT_LIMIT_SECONDS + playback.STOP_POLL_SECONDS)

    assert state.calls[-1] == ('failed', 'unavailable')
    assert len(player.plays) == 1


def test_user_pause_is_never_a_stall():
    session, player, scheduler, clock, probe, logger, state, persist, progress = _playing_live_session()
    progress.paused = True

    _run(scheduler, clock, 10 * playback.STALL_TIMEOUT_SECONDS, progress)

    assert session.state == 'playing'
    assert player.stop_calls == 0


def test_resume_after_pause_gets_a_full_stall_timeout():
    session, player, scheduler, clock, probe, logger, state, persist, progress = _playing_live_session()
    progress.paused = True
    _run(scheduler, clock, 5 * playback.STALL_TIMEOUT_SECONDS, progress)
    progress.paused = False

    _run(scheduler, clock, playback.STALL_TIMEOUT_SECONDS - 1, progress)
    assert session.state == 'playing'

    _run(scheduler, clock, 2 * playback.STALL_POLL_SECONDS + 1, progress)
    assert session.state == 'reconnecting'


def test_progress_resets_the_stall_timer():
    session, player, scheduler, clock, probe, logger, state, persist, progress = _playing_live_session()

    # Steady playback for a long time.
    _run(scheduler, clock, 10 * playback.STALL_TIMEOUT_SECONDS, progress, rate=1.0)
    assert session.state == 'playing'

    # Frozen for most of the timeout, a few seconds of progress, frozen again.
    _run(scheduler, clock, playback.STALL_TIMEOUT_SECONDS - 4, progress)
    _run(scheduler, clock, 4, progress, rate=1.0)
    _run(scheduler, clock, playback.STALL_TIMEOUT_SECONDS - 4, progress)

    assert session.state == 'playing'
    assert player.stop_calls == 0


def test_behind_live_seek_back_in_the_timeshift_buffer_counts_as_progress():
    session, player, scheduler, clock, probe, logger, state, persist, progress = _playing_live_session()
    progress.position = 600.0
    _run(scheduler, clock, playback.STALL_TIMEOUT_SECONDS - 4, progress, rate=1.0)

    # The user seeks back five minutes; playback carries on Behind live.
    progress.position -= 300.0
    _run(scheduler, clock, 3 * playback.STALL_TIMEOUT_SECONDS, progress, rate=1.0)

    assert session.state == 'playing'


def test_unreadable_position_is_not_a_stall():
    session, player, scheduler, clock, probe, logger, state, persist, progress = _playing_live_session()
    progress.position = None

    _run(scheduler, clock, 5 * playback.STALL_TIMEOUT_SECONDS)

    assert session.state == 'playing'


def test_no_stall_watchdog_while_connecting():
    session, player, scheduler, clock, probe, logger, state, persist, progress = _live_session()
    session.start()

    # Opening with a frozen position: only the start timeout governs this.
    _run(scheduler, clock, playback.START_TIMEOUT_SECONDS - 1, progress)

    assert session.state == 'connecting'
    assert player.stop_calls == 0


def test_no_stall_watchdog_after_abort():
    session, player, scheduler, clock, probe, logger, state, persist, progress = _playing_live_session()
    _run(scheduler, clock, 5, progress)
    session.abort()
    calls_before = list(state.calls)

    _run(scheduler, clock, 5 * playback.STALL_TIMEOUT_SECONDS, progress)

    assert state.calls == calls_before
    assert player.stop_calls == 1
    assert len(player.plays) == 1


def test_no_stall_watchdog_for_catchup_sessions():
    progress = FakeProgress()
    catchup = {'start': 1000, 'end': 4600, 'now': 5000}
    session, player, scheduler, clock, probe, logger, state, persist_learned, persist_catchup = \
        _catchup_session(_catchup_xtream_snapshot(), catchup,
                         position=progress.read_position, paused=progress.read_paused)
    session.start()
    session.on_av_started()

    _run(scheduler, clock, 5 * playback.STALL_TIMEOUT_SECONDS, progress)

    assert session.state == 'playing'


def test_no_stall_watchdog_without_a_position_source():
    session, player, scheduler, clock, probe, logger, state, persist = _session(_m3u_snapshot())
    session.start()
    session.on_av_started()

    _run(scheduler, clock, 5 * playback.STALL_TIMEOUT_SECONDS)

    assert session.state == 'playing'


def test_stall_and_late_stop_callbacks_reconnect_only_once():
    session, player, scheduler, clock, probe, logger, state, persist, progress = _playing_live_session()
    _past_stall(scheduler, clock, progress)
    player.playing = False

    # The stalled stream's teardown reports more than once.
    session.on_stopped()
    session.on_error()
    session.on_ended()
    _run(scheduler, clock, 3 * (playback.STOP_POLL_SECONDS + playback.STOP_SETTLE_SECONDS), progress)

    assert len(player.plays) == 2
    assert state.calls.count(('reconnecting', None)) == 2  # Drop, then Attempt 1
    assert session.state == 'reconnecting'


def test_drop_then_stale_watchdog_tick_does_not_reconnect_twice():
    session, player, scheduler, clock, probe, logger, state, persist, progress = _playing_live_session()
    _run(scheduler, clock, playback.STALL_TIMEOUT_SECONDS - 2, progress)  # frozen, nearly a stall
    player.playing = False

    session.on_ended()  # a real Drop arrives first
    scheduler.advance(0)
    assert len(player.plays) == 2

    _run(scheduler, clock, playback.START_TIMEOUT_SECONDS - 1, progress)

    assert len(player.plays) == 2
    assert player.stop_calls == 1


def test_watchdog_tick_already_in_flight_when_a_drop_arrives_does_nothing():
    session, player, scheduler, clock, probe, logger, state, persist, progress = _playing_live_session()
    _run(scheduler, clock, playback.STALL_TIMEOUT_SECONDS, progress)  # frozen
    # A real threading.Timer can already be running (blocked on the session
    # lock) when it is cancelled; capture the pending tick as such a timer.
    in_flight = [e['fn'] for e in scheduler._pending if not e['cancelled']]
    player.playing = False
    session.on_ended()  # Drop
    scheduler.advance(0)
    assert len(player.plays) == 2
    clock.advance(10)

    for fn in in_flight:
        fn()
    _run(scheduler, clock, playback.START_TIMEOUT_SECONDS - 12, progress)

    assert len(player.plays) == 2
    assert player.stop_calls == 1
    assert state.calls.count(('reconnecting', None)) == 2


def test_stray_callback_between_reconnect_attempts_does_not_burn_an_attempt():
    session, player, scheduler, clock, probe, logger, state, persist, progress = _playing_live_session()
    clock.advance(10)
    player.playing = False
    session.on_ended()  # Drop
    scheduler.advance(0)
    assert len(player.plays) == 2
    session.on_ended()  # Attempt 1 fails; Attempt 2 due in 3s

    session.on_ended()  # stray callbacks while waiting
    session.on_error()
    scheduler.advance(3)

    assert len(player.plays) == 3
    assert session.state == 'reconnecting'
    scheduler.advance(10)
    assert len(player.plays) == 3  # no duplicate Attempt from a second timer


def test_reconnect_attempt_timeout_waits_for_the_stream_to_stop_before_the_next():
    session, player, scheduler, clock, probe, logger, state, persist, progress = _playing_live_session()
    clock.advance(10)
    player.playing = False
    session.on_ended()  # Drop
    scheduler.advance(0)
    assert len(player.plays) == 2

    player.playing = True  # Attempt 1 hangs while opening
    _run(scheduler, clock, playback.START_TIMEOUT_SECONDS)
    assert player.stop_calls == 2
    _run(scheduler, clock, 10)
    assert len(player.plays) == 2  # never opened over the hung stream

    player.playing = False
    session.on_stopped()  # the hung open's own stop callback: consumed
    _run(scheduler, clock,
         playback.STOP_POLL_SECONDS + playback.STOP_SETTLE_SECONDS + playback.RECONNECT_DELAYS[1] + 1)

    assert len(player.plays) == 3
    assert session.state == 'reconnecting'


# -- stall recovery vs external stop (issues #77, #79) ------------------------

def test_external_stop_while_playing_ends_session_and_the_stall_watchdog():
    session, player, scheduler, clock, probe, logger, state, persist, progress = _playing_live_session()
    _run(scheduler, clock, 5, progress)

    session.on_external_stop('stop')
    assert state.calls[-1] == ('stopped', None)
    _run(scheduler, clock, 5 * playback.STALL_TIMEOUT_SECONDS, progress)

    assert state.calls[-1] == ('stopped', None)
    assert player.stop_calls == 0
    assert len(player.plays) == 1
    assert session._stall_timer is None


def test_own_stop_answered_late_during_stall_wait_is_not_an_external_stop():
    # KodimatePlayer's requested-stop grace ran out, so Kodi's answer to
    # Kodimate's own stop arrives as on_external_stop: still the stalled
    # stream's teardown, and recovery goes on.
    session, player, scheduler, clock, probe, logger, state, persist, progress = _playing_live_session()
    _past_stall(scheduler, clock, progress)
    player.playing = False

    session.on_external_stop('stop')
    _run(scheduler, clock, playback.STOP_POLL_SECONDS + playback.STOP_SETTLE_SECONDS)

    assert session.state == 'reconnecting'
    assert len(player.plays) == 2


def test_external_stop_after_the_stalled_stream_is_gone_ends_the_session():
    session, player, scheduler, clock, probe, logger, state, persist, progress = _playing_live_session()
    _past_stall(scheduler, clock, progress)
    player.playing = False
    session.on_stopped()  # the stalled stream's own teardown

    session.on_external_stop('stop')  # then the user presses Stop
    _run(scheduler, clock, 3 * (playback.STOP_POLL_SECONDS + playback.STOP_SETTLE_SECONDS))

    assert state.calls[-1] == ('stopped', None)
    assert len(player.plays) == 1


def test_other_addon_playback_during_stall_wait_ends_the_session():
    session, player, scheduler, clock, probe, logger, state, persist, progress = _playing_live_session()
    _past_stall(scheduler, clock, progress)

    session.on_external_stop('other_addon')
    player.playing = False
    _run(scheduler, clock, 3 * (playback.STOP_POLL_SECONDS + playback.STOP_SETTLE_SECONDS))

    assert state.calls[-1] == ('stopped', None)
    assert len(player.plays) == 1


# -- StopWait: the one shared "wait until a stopped stream is fully gone"
# helper (ADR 0007), used by the session and the window ------------------------

def _stop_wait(busy=False):
    import threading
    player = FakePlayer()
    player.playing = busy
    scheduler, clock, logger = FakeScheduler(), FakeClock(), FakeLogger()
    events = []
    wait = playback.StopWait(
        player, scheduler, clock, threading.RLock(),
        on_gone=lambda: events.append('gone'),
        on_stuck=lambda: events.append('stuck'),
        logger=logger, label='Test',
    )
    return wait, player, scheduler, clock, events


def _tick(scheduler, clock, seconds):
    for _ in range(int(seconds)):
        clock.advance(1)
        scheduler.advance(1)


def test_stop_wait_runs_on_gone_after_idle_callback_and_settle():
    wait, player, scheduler, clock, events = _stop_wait()
    wait.start()
    wait.confirm()

    _tick(scheduler, clock, playback.STOP_POLL_SECONDS)
    assert events == []  # settling
    _tick(scheduler, clock, playback.STOP_SETTLE_SECONDS)

    assert events == ['gone']
    assert not wait.active


def test_stop_wait_without_a_callback_carries_on_after_the_callback_wait():
    wait, player, scheduler, clock, events = _stop_wait()
    wait.start()

    _tick(scheduler, clock, playback.STOP_CALLBACK_WAIT_SECONDS - 1)
    assert events == []
    _tick(scheduler, clock, 1 + playback.STOP_POLL_SECONDS + playback.STOP_SETTLE_SECONDS)

    assert events == ['gone']


def test_stop_wait_never_opens_while_the_player_is_busy_and_reports_stuck_at_the_limit():
    wait, player, scheduler, clock, events = _stop_wait(busy=True)
    wait.start()
    wait.confirm()

    _tick(scheduler, clock, playback.STOP_WAIT_LIMIT_SECONDS + playback.STOP_POLL_SECONDS)

    assert events == ['stuck']
    assert not wait.active


def test_cancelled_stop_wait_never_calls_back():
    wait, player, scheduler, clock, events = _stop_wait()
    wait.start()
    wait.confirm()
    _tick(scheduler, clock, playback.STOP_POLL_SECONDS)

    wait.cancel()
    _tick(scheduler, clock, 2 * playback.STOP_SETTLE_SECONDS)

    assert events == []
    assert not wait.active


def test_stop_wait_reports_whether_the_callback_arrived():
    wait, player, scheduler, clock, events = _stop_wait()
    wait.start()
    assert wait.active and not wait.callback_seen

    wait.confirm()

    assert wait.callback_seen


# -- another add-on's item replacing ours (Kodi may report onPlayBackEnded,
# not Stopped, for the replaced item) -------------------------------------------

def test_an_end_while_another_addons_item_has_the_player_is_not_a_drop():
    session, player, scheduler, clock, probe, logger, state, persist = _playing_session()
    player.other_playing = True
    stops_before = player.stop_calls

    session.on_ended()
    scheduler.advance(0)
    scheduler.advance(30)

    assert state.calls[-1] == ('stopped', None)
    assert ('reconnecting', None) not in state.calls
    assert player.stop_calls == stops_before
    assert len(player.plays) == 1


def test_a_reconnect_attempt_due_after_another_addon_took_the_player_opens_nothing():
    session, player, scheduler, clock, probe, logger, state, persist = _playing_session()
    session.on_ended()  # a real Drop; Reconnect Attempt 1 scheduled
    player.other_playing = True  # another add-on starts before it fires

    scheduler.advance(0)
    scheduler.advance(30)

    assert state.calls[-1] == ('stopped', None)
    assert len(player.plays) == 1


# -- issue #82: an Attempt whose open fails (Kodi: onPlayBackStopped while
# Kodimate's play() was still opening; KodimatePlayer forwards it as
# on_open_failed) is a failed Attempt, never an external stop -----------------

def test_open_failure_of_a_start_attempt_probes_and_makes_attempt_2():
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _m3u_snapshot(), probe_results=[503]
    )
    session.start()
    clock.advance(5)

    session.on_open_failed()

    assert len(probe.calls) == 1
    assert len(player.plays) == 2
    assert session.state == 'connecting'
    assert ('stopped', None) not in state.calls


def test_open_failure_of_the_last_start_attempt_ends_in_failed():
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _m3u_snapshot(), probe_results=[503, 503]
    )
    session.start()
    session.on_open_failed()

    session.on_open_failed()

    assert state.calls[-1] == ('failed', 'unavailable')


def test_open_failure_of_a_reconnect_attempt_schedules_the_next_one():
    session, player, scheduler, clock, probe, logger, state, persist = _playing_session()
    session.on_ended()  # Drop
    scheduler.advance(0)  # Reconnect Attempt 1
    assert len(player.plays) == 2
    clock.advance(20)

    session.on_open_failed()

    assert session.state == 'reconnecting'
    assert ('stopped', None) not in state.calls
    scheduler.advance(playback.RECONNECT_DELAYS[1])
    assert len(player.plays) == 3


def test_open_failure_of_every_reconnect_attempt_ends_in_failed():
    session, player, scheduler, clock, probe, logger, state, persist = _playing_session()
    session.on_ended()

    for delay in playback.RECONNECT_DELAYS:
        scheduler.advance(delay)
        clock.advance(10)
        session.on_open_failed()

    assert len(player.plays) == 1 + len(playback.RECONNECT_DELAYS)
    assert state.calls[-1] == ('failed', 'unavailable')
    assert ('stopped', None) not in state.calls


def test_entering_failed_logs_one_info_line_with_the_reason():
    session, player, scheduler, clock, probe, logger, state, persist = _playing_session()
    session.on_ended()
    for delay in playback.RECONNECT_DELAYS:
        scheduler.advance(delay)
        clock.advance(10)
        session.on_open_failed()

    failed = [line for line in logger.info_lines if 'session failed' in line]
    assert failed == [logger.info_lines[-1]]
    assert 'reason=unavailable' in failed[0]
    assert 'channel=' + session.snapshot['channel_key'] in failed[0]
    assert 'provider={0}'.format(session.snapshot['provider_id']) in failed[0]


def test_failed_line_carries_a_probe_classified_reason():
    session, player, scheduler, clock, probe, logger, state, persist = _session(
        _xtream_snapshot(), probe_results=[401],
    )
    session.start()

    session.on_error()

    assert 'session failed' in logger.info_lines[-1]
    assert 'reason=login_rejected' in logger.info_lines[-1]


def test_open_failure_while_waiting_out_a_stopped_stream_is_its_teardown():
    session, player, scheduler, clock, probe, logger, state, persist, progress = _playing_live_session()
    _past_stall(scheduler, clock, progress)
    assert session.state == 'reconnecting'
    plays_before = len(player.plays)

    session.on_open_failed()

    assert session._stop_wait is not None and session._stop_wait.callback_seen
    assert len(player.plays) == plays_before


def test_open_failure_after_the_session_ended_is_ignored():
    session, player, scheduler, clock, probe, logger, state, persist = _playing_session()
    session.on_external_stop()
    calls_before = list(state.calls)

    session.on_open_failed()

    assert state.calls == calls_before
