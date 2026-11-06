# -*- coding: utf-8 -*-
import xbmc

from kodimate import player


def test_play_sets_mime_type_and_content_lookup_when_given():
    xbmc.play_calls[:] = []
    p = player.KodimatePlayer()

    p.play('http://edge.example/1.ts', mime_type='video/mp2t')

    listitem = xbmc.play_calls[-1][1]
    assert listitem._mime_type == 'video/mp2t'
    assert listitem._content_lookup is False


def test_play_does_not_set_mime_type_when_not_given():
    xbmc.play_calls[:] = []
    p = player.KodimatePlayer()

    p.play('http://edge.example/1.ts')

    listitem = xbmc.play_calls[-1][1]
    assert not hasattr(listitem, '_mime_type')
    assert not hasattr(listitem, '_content_lookup')


def test_play_is_windowed_so_kodi_does_not_switch_to_fullscreenvideo():
    xbmc.play_calls[:] = []
    p = player.KodimatePlayer()

    p.play('http://edge.example/1.ts')

    assert xbmc.play_calls[-1][2] is True


def test_play_sets_properties_on_the_listitem_when_given():
    xbmc.play_calls[:] = []
    p = player.KodimatePlayer()

    p.play('http://edge.example/1.ts', properties={
        'inputstream': 'inputstream.ffmpegdirect',
        'inputstream.ffmpegdirect.stream_mode': 'timeshift',
    })

    listitem = xbmc.play_calls[-1][1]
    assert listitem.getProperty('inputstream') == 'inputstream.ffmpegdirect'
    assert listitem.getProperty('inputstream.ffmpegdirect.stream_mode') == 'timeshift'


# -- issue #77: Kodimate's own stop vs an external stop / another add-on's playback ----

class _Clock(object):
    def __init__(self):
        self.value = 100.0

    def __call__(self):
        return self.value


class _Target(object):
    def __init__(self):
        self.events = []

    def on_av_started(self):
        self.events.append('av_started')

    def on_error(self):
        self.events.append('error')

    def on_stopped(self):
        self.events.append('stopped')

    def on_ended(self):
        self.events.append('ended')

    def on_external_stop(self, cause='stop'):
        self.events.append('external:' + cause)

    def on_open_failed(self):
        self.events.append('open_failed')


def _attached_player(playing_file=''):
    # The #77 tests below are about which stop callback answers which stop:
    # they stop right after play(), so the #80 deferral is off for them (the
    # #80 tests turn it back on in _deferring_player).
    p = player.KodimatePlayer()
    p.clock = _Clock()
    p.min_play_to_stop_seconds = 0
    p.min_replace_to_stop_seconds = 0
    p.getPlayingFile = lambda: playing_file
    # Kodi's getPlayingFile raises while nothing plays; isPlaying says so.
    p.isPlaying = lambda: bool(p.getPlayingFile())
    target = _Target()
    p.attach(target)
    return p, target


def test_stop_kodi_reports_after_kodimate_stopped_an_open_item_is_its_own():
    p, target = _attached_player()
    p.play('http://edge.example/1.ts')

    p.stop()
    p.onPlayBackStopped()

    assert target.events == ['stopped']


def test_stop_nobody_in_kodimate_requested_is_external():
    p, target = _attached_player()
    p.play('http://edge.example/1.ts')
    p.onPlayBackStarted()
    p.onAVStarted()

    p.onPlayBackStopped()  # JSON-RPC Player.Stop

    assert target.events == ['av_started', 'external:stop']


def test_kodimate_stop_of_an_already_ended_item_does_not_swallow_a_later_external_stop():
    # After onPlayBackError the item is gone: Kodimate's stop() is a no-op
    # for Kodi and no onPlayBackStopped will ever answer it.
    p, target = _attached_player()
    p.play('http://edge.example/1.ts')
    p.onPlayBackError()
    p.stop()
    p.play('http://edge.example/1.ts')
    p.onPlayBackStarted()
    p.onAVStarted()

    p.onPlayBackStopped()

    assert target.events == ['error', 'av_started', 'external:stop']


def test_a_requested_stop_kodi_never_answered_expires():
    p, target = _attached_player()
    p.play('http://edge.example/1.ts')
    p.stop()  # Kodi never answers this one
    p.play('http://edge.example/1.ts')
    p.onPlayBackStarted()
    p.onAVStarted()
    p.clock.value += player.REQUESTED_STOP_GRACE_SECONDS + 1

    p.onPlayBackStopped()

    assert target.events == ['av_started', 'external:stop']


def test_each_requested_stop_answers_only_one_stop_callback():
    p, target = _attached_player()
    p.play('http://edge.example/1.ts')
    p.stop()
    p.onPlayBackStopped()
    p.play('http://edge.example/1.ts')
    p.onPlayBackStarted()
    p.onAVStarted()

    p.onPlayBackStopped()

    assert target.events == ['stopped', 'av_started', 'external:stop']


def test_playback_started_for_kodimates_own_play_is_not_another_addons():
    p, target = _attached_player(playing_file='http://other.example/x.mp4')
    p.play('http://edge.example/1.ts', headers={'User-Agent': 'UA'})

    p.onPlayBackStarted()

    assert target.events == []


def test_playback_started_kodimate_did_not_ask_for_is_another_addons():
    p, target = _attached_player(playing_file='plugin://plugin.video.other/play/1')
    p.play('http://edge.example/1.ts')
    p.onPlayBackStarted()

    p.onPlayBackStarted()  # another add-on started playback

    assert target.events == ['external:other_addon']


def test_repeated_playback_started_for_the_same_kodimate_item_is_not_another_addons():
    p, target = _attached_player(playing_file='http://edge.example/1.ts|User-Agent=UA')
    p.play('http://edge.example/1.ts', headers={'User-Agent': 'UA'})
    p.onPlayBackStarted()

    p.onPlayBackStarted()

    assert target.events == []


def test_callbacks_with_nothing_attached_are_ignored():
    p = player.KodimatePlayer()
    p.onPlayBackStarted()
    p.onPlayBackStopped()


def test_a_late_stop_answer_for_the_previous_item_leaves_the_new_item_tracked():
    # Kodi can answer Kodimate's stop() after the next play() already began.
    p, target = _attached_player(playing_file='plugin://plugin.video.other/play/1')
    p.play('http://edge.example/1.ts')
    p.stop()
    p.play('http://edge.example/2.ts')
    p.onPlayBackStopped()  # answers the stop of 1.ts

    p.onPlayBackStarted()  # 2.ts starting: still expected, not another add-on's
    p.stop()  # e.g. 2.ts hit its start timeout
    p.onPlayBackStopped()

    assert target.events == ['stopped', 'stopped']


def test_two_kodimate_stops_in_quick_succession_are_both_its_own():
    # e.g. a zap away from a channel whose start-timeout stop is still
    # unanswered: each requested stop answers exactly one stop callback.
    p, target = _attached_player()
    p.play('http://edge.example/1.ts')
    p.stop()
    p.play('http://edge.example/2.ts')
    p.stop()

    p.onPlayBackStopped()
    p.onPlayBackStopped()

    assert target.events == ['stopped', 'stopped']


def test_a_third_stop_callback_after_two_requested_stops_is_external():
    p, target = _attached_player()
    p.play('http://edge.example/1.ts')
    p.stop()
    p.play('http://edge.example/2.ts')
    p.stop()
    p.onPlayBackStopped()
    p.onPlayBackStopped()
    p.play('http://edge.example/3.ts')
    p.onPlayBackStarted()
    p.onAVStarted()

    p.onPlayBackStopped()

    assert target.events == ['stopped', 'stopped', 'av_started', 'external:stop']


def test_each_requested_stop_expires_on_its_own():
    p, target = _attached_player()
    p.play('http://edge.example/1.ts')
    p.stop()  # never answered
    p.clock.value += player.REQUESTED_STOP_GRACE_SECONDS - 2
    p.play('http://edge.example/2.ts')
    p.stop()
    p.clock.value += 4  # the first has expired, the second has not

    p.onPlayBackStopped()
    p.play('http://edge.example/3.ts')
    p.onPlayBackStarted()
    p.onAVStarted()
    p.onPlayBackStopped()

    assert target.events == ['stopped', 'av_started', 'external:stop']


def test_callbacks_are_forwarded_without_the_player_lock_held():
    # The session calls player.stop() from inside its callbacks (and holds
    # its own lock while doing so); forwarding under the player's lock would
    # deadlock that thread or invert the lock order.
    import threading
    p, target = _attached_player()
    p.play('http://edge.example/1.ts')
    p.onPlayBackStarted()
    target.on_external_stop = lambda cause='stop': p.stop()

    worker = threading.Thread(target=p.onPlayBackStopped)
    worker.daemon = True
    worker.start()
    worker.join(2.0)

    assert not worker.is_alive()



# -- issue #82: a stop while Kodimate's play() is still opening is a failed open --
#
# When an Attempt's stream cannot be opened (ffmpegdirect: OpenInputStream
# error), Kodi reports onPlayBackStopped, not onPlayBackError. Until the item
# has started (onAVStarted) such a stop is the Attempt failing, never an
# external stop; only another add-on's item still ends the session.

def test_a_stop_nobody_requested_while_the_play_is_still_opening_is_an_open_failure():
    p, target = _attached_player()
    p.play('http://edge.example/1.ts')
    p.onPlayBackStarted()

    p.onPlayBackStopped()  # CVideoPlayer::OpenInputStream - error opening

    assert target.events == ['open_failed']


def test_an_open_failure_resolves_the_play_and_closes_the_item():
    p, target = _attached_player()
    p.play('http://edge.example/1.ts')
    p.onPlayBackStopped()

    p.onPlayBackStopped()  # a second unrequested stop: nothing is opening now

    assert target.events == ['open_failed', 'external:stop']


def test_a_stop_after_av_started_is_still_an_external_stop():
    p, target = _attached_player()
    p.play('http://edge.example/1.ts')
    p.onPlayBackStarted()
    p.onAVStarted()

    p.onPlayBackStopped()

    assert target.events == ['av_started', 'external:stop']


def test_a_stop_while_opening_with_another_addons_item_playing_is_external():
    p, target = _attached_player(playing_file='plugin://plugin.video.other/play/1')
    p.play('http://edge.example/1.ts')

    p.onPlayBackStopped()

    assert target.events == ['external:other_addon']


def test_a_stop_while_opening_after_another_addon_started_is_external():
    p, target = _attached_player()
    p.play('http://edge.example/1.ts')
    p.onPlayBackStarted()
    p.getPlayingFile = lambda: 'plugin://plugin.video.other/play/1'
    p.onPlayBackStarted()  # another add-on's item takes the player
    p.getPlayingFile = lambda: ''
    target.events[:] = []

    p.onPlayBackStopped()

    assert target.events == ['external:stop']


def test_an_open_failure_drops_a_deferred_stop(monkeypatch):
    p, target, kodi_stops = _deferring_player(monkeypatch)
    p.play('http://edge.example/1.ts')
    p.stop()  # deferred: still opening

    p.onPlayBackStopped()  # the open failed on its own
    p.scheduler.advance(player.MIN_PLAY_TO_STOP_SECONDS)

    assert kodi_stops == []
    assert target.events == ['open_failed']


def test_playing_other_item_does_not_ask_kodi_for_the_file_when_nothing_plays():
    # Kodi logs "EXCEPTION: Kodi is not playing any file" for every
    # getPlayingFile() made while idle, even when the caller catches it.
    p, target = _attached_player()
    p.play('http://edge.example/1.ts')
    calls = []

    def get_playing_file():
        calls.append(1)
        raise RuntimeError('Kodi is not playing any file')
    p.getPlayingFile = get_playing_file
    p.isPlaying = lambda: False

    assert p.playing_other_item() is False
    p.onPlayBackStarted()
    p.onPlayBackStarted()
    p.onPlayBackEnded()

    assert calls == []


# -- another add-on's item replacing Kodimate's --------------------------------

def test_an_end_for_our_item_while_another_addons_item_plays_is_an_external_stop():
    p, target = _attached_player(playing_file='plugin://plugin.video.other/play/1')
    p.play('http://edge.example/1.ts')
    p.onPlayBackStarted()

    p.onPlayBackEnded()

    assert target.events == ['external:other_addon']


def test_an_end_with_nothing_else_playing_is_still_an_end():
    p, target = _attached_player(playing_file='')
    p.play('http://edge.example/1.ts')
    p.onPlayBackStarted()

    p.onPlayBackEnded()

    assert target.events == ['ended']


def test_an_end_while_kodi_still_reports_our_own_item_is_still_an_end():
    p, target = _attached_player(playing_file='http://edge.example/1.ts|User-Agent=UA')
    p.play('http://edge.example/1.ts', headers={'User-Agent': 'UA'})
    p.onPlayBackStarted()

    p.onPlayBackEnded()

    assert target.events == ['ended']


def test_playing_other_item_after_another_addon_started_until_kodimate_plays_again():
    p, target = _attached_player()
    p.play('http://edge.example/1.ts')
    p.onPlayBackStarted()
    assert p.playing_other_item() is False

    p.getPlayingFile = lambda: 'plugin://plugin.video.other/play/1'
    p.onPlayBackStarted()  # another add-on's item
    p.getPlayingFile = lambda: ''  # e.g. between its items
    assert p.playing_other_item() is True

    p.play('http://edge.example/1.ts')
    assert p.playing_other_item() is False


def test_kodimate_never_stops_another_addons_playback(monkeypatch):
    import xbmc
    kodi_stops = []
    monkeypatch.setattr(xbmc.Player, 'stop', lambda self: kodi_stops.append(1))
    p, target = _attached_player(playing_file='plugin://plugin.video.other/play/1')
    p.play('http://edge.example/1.ts')
    p.onPlayBackStarted()
    p.onPlayBackStarted()  # another add-on's item

    p.stop()

    assert kodi_stops == []


# -- issue #80: never a Stop right after a play (unpatched CB1 Dolby Vision builds) ----
#
# A Stop that Kodi's main thread handles while the VideoPlayer thread is still
# opening the input stream deadlocks unpatched CB1 builds for good. So
# Kodimate sends no stop until the play() has resolved (onAVStarted,
# onPlayBackError, onPlayBackStopped/Ended) or MIN_PLAY_TO_STOP_SECONDS have
# passed, and none within MIN_REPLACE_TO_STOP_SECONDS of a replace.

class _Scheduler(object):
    def __init__(self, clock):
        self.clock = clock
        self.pending = []

    def __call__(self, delay, fn):
        entry = {'due': self.clock.value + delay, 'fn': fn, 'cancelled': False}
        self.pending.append(entry)
        return _SchedulerHandle(entry)

    def advance(self, seconds):
        self.clock.value += seconds
        due = [e for e in self.pending if not e['cancelled'] and e['due'] <= self.clock.value + 1e-9]
        self.pending = [e for e in self.pending if e not in due and not e['cancelled']]
        for entry in due:
            entry['fn']()

    def live(self):
        return [e for e in self.pending if not e['cancelled']]


class _SchedulerHandle(object):
    def __init__(self, entry):
        self._entry = entry

    def cancel(self):
        self._entry['cancelled'] = True


def _deferring_player(monkeypatch, playing_file=''):
    import xbmc
    kodi_stops = []
    monkeypatch.setattr(xbmc.Player, 'stop', lambda self: kodi_stops.append(round(p.clock.value, 6)))
    p, target = _attached_player(playing_file=playing_file)
    p.min_play_to_stop_seconds = player.MIN_PLAY_TO_STOP_SECONDS
    p.min_replace_to_stop_seconds = player.MIN_REPLACE_TO_STOP_SECONDS
    p.scheduler = _Scheduler(p.clock)
    p.sleep = lambda seconds: p.scheduler.advance(seconds)
    return p, target, kodi_stops


def test_a_stop_right_after_play_waits_until_min_play_to_stop_seconds(monkeypatch):
    p, target, kodi_stops = _deferring_player(monkeypatch)
    p.play('http://edge.example/1.ts')
    p.clock.value += 0.3

    p.stop()

    assert kodi_stops == []
    p.scheduler.advance(player.MIN_PLAY_TO_STOP_SECONDS - 0.3 - 0.01)
    assert kodi_stops == []
    p.scheduler.advance(0.01)
    assert kodi_stops == [100.0 + player.MIN_PLAY_TO_STOP_SECONDS]


def test_a_deferred_stop_goes_out_as_soon_as_av_starts(monkeypatch):
    p, target, kodi_stops = _deferring_player(monkeypatch)
    p.play('http://edge.example/1.ts')
    p.stop()
    p.clock.value += 1.5

    p.onAVStarted()

    assert kodi_stops == [101.5]
    assert p.scheduler.live() == []


def test_a_deferred_stop_still_gets_its_stop_confirmation(monkeypatch):
    p, target, kodi_stops = _deferring_player(monkeypatch)
    p.play('http://edge.example/1.ts')
    p.stop()
    p.scheduler.advance(player.MIN_PLAY_TO_STOP_SECONDS)

    p.onPlayBackStopped()

    assert kodi_stops
    assert target.events == ['stopped']


def test_a_deferred_stop_answered_late_still_counts_from_when_it_was_sent(monkeypatch):
    p, target, kodi_stops = _deferring_player(monkeypatch)
    p.play('http://edge.example/1.ts')
    p.stop()
    p.scheduler.advance(player.MIN_PLAY_TO_STOP_SECONDS)
    p.clock.value += player.REQUESTED_STOP_GRACE_SECONDS - 1

    p.onPlayBackStopped()

    assert target.events == ['stopped']


def test_no_stop_is_sent_once_the_opening_item_failed_on_its_own(monkeypatch):
    p, target, kodi_stops = _deferring_player(monkeypatch)
    p.play('http://edge.example/1.ts')
    p.stop()

    p.onPlayBackError()
    p.scheduler.advance(player.MIN_PLAY_TO_STOP_SECONDS)

    assert kodi_stops == []
    assert target.events == ['error']


def test_a_deferred_stop_superseded_by_a_new_play_is_dropped(monkeypatch):
    p, target, kodi_stops = _deferring_player(monkeypatch)
    p.play('http://edge.example/1.ts')
    p.stop()
    p.clock.value += 1

    p.play('http://edge.example/2.ts')  # replaces the opening item
    p.scheduler.advance(10)

    assert kodi_stops == []


def test_a_stop_within_min_replace_seconds_of_a_replace_waits(monkeypatch):
    p, target, kodi_stops = _deferring_player(monkeypatch)
    p.play('http://edge.example/1.ts')
    p.onAVStarted()
    p.clock.value += 20
    p.play('http://edge.example/2.ts')  # play over a running item: a replace
    p.onAVStarted()  # resolved quickly, but the replace window still holds
    p.clock.value += 0.2

    p.stop()

    assert kodi_stops == []
    p.scheduler.advance(player.MIN_REPLACE_TO_STOP_SECONDS - 0.2)
    assert kodi_stops == [120.0 + player.MIN_REPLACE_TO_STOP_SECONDS]


def test_a_stop_after_the_play_resolved_goes_out_at_once(monkeypatch):
    p, target, kodi_stops = _deferring_player(monkeypatch)
    p.play('http://edge.example/1.ts')
    p.clock.value += 0.5
    p.onAVStarted()

    p.stop()

    assert kodi_stops == [100.5]


def test_a_stop_long_after_play_goes_out_at_once(monkeypatch):
    # e.g. the session's start timeout (30 s) on an open that never resolves
    p, target, kodi_stops = _deferring_player(monkeypatch)
    p.play('http://edge.example/1.ts')
    p.clock.value += player.MIN_PLAY_TO_STOP_SECONDS

    p.stop()

    assert kodi_stops == [100.0 + player.MIN_PLAY_TO_STOP_SECONDS]


def test_a_second_stop_while_one_is_deferred_sends_only_one(monkeypatch):
    p, target, kodi_stops = _deferring_player(monkeypatch)
    p.play('http://edge.example/1.ts')
    p.stop()
    p.stop()

    p.scheduler.advance(player.MIN_PLAY_TO_STOP_SECONDS)
    p.onPlayBackStopped()

    assert len(kodi_stops) == 1
    assert target.events == ['stopped']


def test_a_stopped_callback_answering_an_earlier_stop_does_not_resolve_the_new_play(monkeypatch):
    p, target, kodi_stops = _deferring_player(monkeypatch)
    p.play('http://edge.example/1.ts')
    p.onAVStarted()
    p.clock.value += 10
    p.stop()  # sent at once
    p.play('http://edge.example/2.ts')
    p.stop()  # 2.ts still opening: deferred

    p.onPlayBackStopped()  # the answer to 1.ts's stop

    assert len(kodi_stops) == 1


def test_flush_waits_out_a_deferred_stop_and_sends_it(monkeypatch):
    # Script exit: the deferred stop must still go out, from the script's
    # own thread, before Kodimate ends (no Kodi call from a leftover timer).
    p, target, kodi_stops = _deferring_player(monkeypatch)
    p.play('http://edge.example/1.ts')
    p.clock.value += 1
    p.stop()

    p.flush_deferred_stop()

    assert kodi_stops == [100.0 + player.MIN_PLAY_TO_STOP_SECONDS]
    assert p.scheduler.live() == []


def test_flush_with_nothing_deferred_does_nothing(monkeypatch):
    p, target, kodi_stops = _deferring_player(monkeypatch)
    slept = []
    p.sleep = slept.append

    p.flush_deferred_stop()

    assert kodi_stops == [] and slept == []


def test_module_flush_without_a_player_creates_none(monkeypatch):
    monkeypatch.setattr(player, '_player', None)

    player.flush_deferred_stop()

    assert player._player is None


def test_kodimate_never_stops_another_addons_playback_after_a_deferral(monkeypatch):
    p, target, kodi_stops = _deferring_player(monkeypatch, playing_file='plugin://plugin.video.other/play/1')
    p.play('http://edge.example/1.ts')
    p.onPlayBackStarted()
    p.stop()  # deferred: still opening

    p.onPlayBackStarted()  # another add-on's item
    p.scheduler.advance(player.MIN_PLAY_TO_STOP_SECONDS)

    assert kodi_stops == []


# -- the deferral seen from a Playback Session (every session stop goes
# through KodimatePlayer.stop) ------------------------------------------------

def _session_on_real_player(monkeypatch, probe_results=()):
    from kodimate import playback
    p, target, kodi_stops = _deferring_player(monkeypatch)
    playing = {'value': True}
    p.isPlaying = lambda: playing['value']
    probes = list(probe_results)
    states = []
    snapshot = {
        'channel_key': 'a', 'name': 'Alpha', 'stream_url': 'http://cdn.example/a.ts',
        'headers': {}, 'number': 1, 'provider_id': 5, 'kind': 'm3u',
        'stream_format': None, 'allowed_output_formats': None, 'max_connections': None,
    }

    class _Logger(object):
        def log(self, msg, level=None):
            pass

        def debug(self, msg):
            pass

    session = playback.PlaybackSession(
        snapshot, p, lambda url, headers: probes.pop(0), p.scheduler, p.clock,
        lambda *a: None, lambda state, reason: states.append(state),
        logger=_Logger(), resolver=lambda url, headers: url,
    )
    p.attach(session)
    return session, p, kodi_stops, playing, states


def test_aborting_a_session_right_after_its_play_defers_the_kodi_stop(monkeypatch):
    session, p, kodi_stops, playing, states = _session_on_real_player(monkeypatch)
    session.start()
    p.clock.value += 0.3

    session.abort()  # Back / zap 0.3 s after the play

    assert kodi_stops == []
    p.scheduler.advance(player.MIN_PLAY_TO_STOP_SECONDS - 0.3)
    assert kodi_stops == [100.0 + player.MIN_PLAY_TO_STOP_SECONDS]


def test_a_new_play_right_after_an_abort_replaces_instead_of_stopping(monkeypatch):
    import xbmc
    xbmc.play_calls[:] = []
    session, p, kodi_stops, playing, states = _session_on_real_player(monkeypatch)
    session.start()
    p.clock.value += 0.5
    session.abort()
    p.clock.value += 1

    p.play('http://cdn.example/b.ts')  # e.g. Number-entry Zapping's next session
    p.scheduler.advance(10)

    assert kodi_stops == []
    assert len(xbmc.play_calls) == 2


def test_start_timeout_stop_goes_out_at_once_and_its_confirmation_opens_the_next_attempt(monkeypatch):
    from kodimate import playback
    import xbmc
    xbmc.play_calls[:] = []
    session, p, kodi_stops, playing, states = _session_on_real_player(monkeypatch, probe_results=[503])
    session.start()

    p.scheduler.advance(playback.START_TIMEOUT_SECONDS)

    assert kodi_stops == [100.0 + playback.START_TIMEOUT_SECONDS]
    playing['value'] = False
    p.onPlayBackStopped()  # Kodi's answer to that stop
    for _ in range(playback.STOP_POLL_SECONDS + playback.STOP_SETTLE_SECONDS):
        p.scheduler.advance(1)
    assert len(xbmc.play_calls) == 2  # Attempt 2 opened after the full stop
    assert states[-1] == 'connecting'


def test_a_reconnect_attempt_that_fails_to_open_makes_the_next_attempt(monkeypatch):
    # Issue #82: a Reconnect Attempt's open failing (Kodi: onPlayBackStopped)
    # is a failed Attempt, never the end of the session.
    from kodimate import playback
    import xbmc
    xbmc.play_calls[:] = []
    session, p, kodi_stops, playing, states = _session_on_real_player(monkeypatch)
    session.start()
    p.onPlayBackStarted()
    p.onAVStarted()
    p.clock.value += 60
    playing['value'] = False
    p.onPlayBackEnded()  # Drop
    p.scheduler.advance(0)  # Reconnect Attempt 1 opens
    assert len(xbmc.play_calls) == 2
    p.onPlayBackStarted()
    p.clock.value += 20

    p.onPlayBackStopped()  # its open failed

    assert session.state == 'reconnecting'
    p.scheduler.advance(playback.RECONNECT_DELAYS[1])
    assert len(xbmc.play_calls) == 3
    p.onPlayBackStarted()
    p.onAVStarted()
    assert states[-1] == 'playing'


def test_a_start_attempt_that_fails_to_open_makes_the_next_attempt(monkeypatch):
    import xbmc
    xbmc.play_calls[:] = []
    session, p, kodi_stops, playing, states = _session_on_real_player(monkeypatch, probe_results=[503])
    session.start()
    p.onPlayBackStarted()
    p.clock.value += 5

    p.onPlayBackStopped()  # the first Attempt's open failed

    assert len(xbmc.play_calls) == 2
    assert session.state == 'connecting'
    assert 'stopped' not in states


def test_every_reconnect_attempt_failing_to_open_ends_in_failed(monkeypatch):
    from kodimate import playback
    session, p, kodi_stops, playing, states = _session_on_real_player(monkeypatch)
    session.start()
    p.onAVStarted()
    p.clock.value += 60
    playing['value'] = False
    p.onPlayBackEnded()  # Drop

    for delay in playback.RECONNECT_DELAYS:
        p.scheduler.advance(delay)
        p.onPlayBackStarted()
        p.clock.value += 10
        p.onPlayBackStopped()

    assert session.state == 'failed'
    assert session.reason == 'unavailable'
    assert 'stopped' not in states


def test_an_external_stop_after_the_reconnect_attempt_started_still_ends_the_session(monkeypatch):
    session, p, kodi_stops, playing, states = _session_on_real_player(monkeypatch)
    session.start()
    p.onAVStarted()
    p.clock.value += 60
    playing['value'] = False
    p.onPlayBackEnded()
    p.scheduler.advance(0)
    p.onPlayBackStarted()
    p.onAVStarted()
    p.clock.value += 30

    p.onPlayBackStopped()  # JSON-RPC Player.Stop

    assert session.state == 'stopped'


# -- issue #82 follow-up: Kodi's own "Playback failed" dialog ---------------------
#
# Kodi raises its "Playback failed" OK dialog (strings 16026/16027) for every
# item whose open fails, before Python hears the stop. Kodimate closes it only
# for an open failure it is handling itself, only in the moments right after
# that failure, and only when the heading is Kodi's "Playback failed".

_OKDIALOG_ACTIVE = 'Window.IsActive(okdialog)'
_OKDIALOG_TOPMOST = 'Window.IsDialogTopmost(okdialog)'


def _failure_dialog_up(monkeypatch, heading='Playback failed'):
    import xbmc
    monkeypatch.setitem(xbmc._conditions, _OKDIALOG_ACTIVE, True)
    monkeypatch.setitem(xbmc._conditions, _OKDIALOG_TOPMOST, True)
    monkeypatch.setitem(xbmc._info_labels, 'Control.GetLabel(1)', heading)


def _failure_dialog_gone(monkeypatch):
    import xbmc
    monkeypatch.setitem(xbmc._conditions, _OKDIALOG_ACTIVE, False)
    monkeypatch.setitem(xbmc._conditions, _OKDIALOG_TOPMOST, False)
    monkeypatch.setitem(xbmc._info_labels, 'Control.GetLabel(1)', '')


def _builtins():
    import xbmc
    return [c for c in xbmc.executebuiltin_calls if c.startswith('Dialog.Close')]


def _clear_builtins():
    import xbmc
    xbmc.executebuiltin_calls[:] = []


def test_kodis_failure_dialog_is_closed_after_an_open_failure_kodimate_handles(monkeypatch):
    _clear_builtins()
    p, target, kodi_stops = _deferring_player(monkeypatch)
    p.play('http://edge.example/1.ts')
    _failure_dialog_up(monkeypatch)

    p.onPlayBackStopped()  # OpenInputStream - error opening

    assert target.events == ['open_failed']
    assert _builtins() == ['Dialog.Close(okdialog)']


def test_kodis_failure_dialog_raised_just_after_the_open_failure_is_closed_too(monkeypatch):
    _clear_builtins()
    p, target, kodi_stops = _deferring_player(monkeypatch)
    p.play('http://edge.example/1.ts')
    _failure_dialog_gone(monkeypatch)

    p.onPlayBackStopped()
    assert _builtins() == []
    _failure_dialog_up(monkeypatch)
    p.scheduler.advance(player.FAILURE_DIALOG_POLL_SECONDS)

    assert _builtins() == ['Dialog.Close(okdialog)']


def test_the_failure_dialog_is_closed_once_and_the_watch_ends(monkeypatch):
    _clear_builtins()
    p, target, kodi_stops = _deferring_player(monkeypatch)
    p.play('http://edge.example/1.ts')
    _failure_dialog_up(monkeypatch)

    p.onPlayBackStopped()
    p.scheduler.advance(player.FAILURE_DIALOG_WATCH_SECONDS)

    assert _builtins() == ['Dialog.Close(okdialog)']
    assert p.scheduler.live() == []


def test_an_ok_dialog_raised_after_the_watch_window_is_left_alone(monkeypatch):
    _clear_builtins()
    p, target, kodi_stops = _deferring_player(monkeypatch)
    p.play('http://edge.example/1.ts')
    _failure_dialog_gone(monkeypatch)
    p.onPlayBackStopped()

    for _ in range(int(player.FAILURE_DIALOG_WATCH_SECONDS / player.FAILURE_DIALOG_POLL_SECONDS) + 2):
        p.scheduler.advance(player.FAILURE_DIALOG_POLL_SECONDS)
    _failure_dialog_up(monkeypatch)  # e.g. another add-on's, later
    p.scheduler.advance(10)

    assert _builtins() == []


def test_an_ok_dialog_with_another_heading_is_never_closed(monkeypatch):
    _clear_builtins()
    p, target, kodi_stops = _deferring_player(monkeypatch)
    p.play('http://edge.example/1.ts')
    _failure_dialog_up(monkeypatch, heading='Some add-on: please confirm')

    p.onPlayBackStopped()
    p.scheduler.advance(player.FAILURE_DIALOG_WATCH_SECONDS)

    assert _builtins() == []


def test_an_ok_dialog_under_another_dialog_is_never_closed(monkeypatch):
    import xbmc
    _clear_builtins()
    p, target, kodi_stops = _deferring_player(monkeypatch)
    p.play('http://edge.example/1.ts')
    _failure_dialog_up(monkeypatch)
    monkeypatch.setitem(xbmc._conditions, _OKDIALOG_TOPMOST, False)

    p.onPlayBackStopped()
    p.scheduler.advance(player.FAILURE_DIALOG_WATCH_SECONDS)

    assert _builtins() == []


def test_the_failure_dialog_is_left_alone_after_an_external_stop(monkeypatch):
    _clear_builtins()
    p, target, kodi_stops = _deferring_player(monkeypatch)
    p.play('http://edge.example/1.ts')
    p.onPlayBackStarted()
    p.onAVStarted()
    _failure_dialog_up(monkeypatch)

    p.onPlayBackStopped()  # JSON-RPC Player.Stop
    p.scheduler.advance(player.FAILURE_DIALOG_WATCH_SECONDS)

    assert target.events == ['av_started', 'external:stop']
    assert _builtins() == []


def test_the_failure_dialog_is_left_alone_with_no_session_attached(monkeypatch):
    _clear_builtins()
    p, target, kodi_stops = _deferring_player(monkeypatch)
    p.detach(target)
    p.play('http://edge.example/1.ts')
    _failure_dialog_up(monkeypatch)

    p.onPlayBackStopped()
    p.scheduler.advance(player.FAILURE_DIALOG_WATCH_SECONDS)

    assert _builtins() == []


def test_the_failure_dialog_is_left_alone_when_another_addons_item_took_over(monkeypatch):
    _clear_builtins()
    p, target, kodi_stops = _deferring_player(monkeypatch, playing_file='plugin://plugin.video.other/play/1')
    p.play('http://edge.example/1.ts')
    _failure_dialog_up(monkeypatch)

    p.onPlayBackStopped()
    p.scheduler.advance(player.FAILURE_DIALOG_WATCH_SECONDS)

    assert target.events == ['external:other_addon']
    assert _builtins() == []


def test_every_failed_reconnect_attempt_has_its_failure_dialog_closed(monkeypatch):
    from kodimate import playback
    _clear_builtins()
    session, p, kodi_stops, playing, states = _session_on_real_player(monkeypatch)
    session.start()
    p.onAVStarted()
    p.clock.value += 60
    playing['value'] = False
    p.onPlayBackEnded()  # Drop

    for delay in playback.RECONNECT_DELAYS:
        p.scheduler.advance(delay)
        p.onPlayBackStarted()
        p.clock.value += 10
        _failure_dialog_up(monkeypatch)
        p.onPlayBackStopped()
        _failure_dialog_gone(monkeypatch)

    assert session.state == 'failed'
    assert _builtins() == ['Dialog.Close(okdialog)'] * len(playback.RECONNECT_DELAYS)
