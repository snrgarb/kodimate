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


def _attached_player(playing_file=''):
    p = player.KodimatePlayer()
    p.clock = _Clock()
    p.getPlayingFile = lambda: playing_file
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

    p.onPlayBackStopped()

    assert target.events == ['error', 'external:stop']


def test_a_requested_stop_kodi_never_answered_expires():
    p, target = _attached_player()
    p.play('http://edge.example/1.ts')
    p.stop()  # Kodi never answers this one
    p.play('http://edge.example/1.ts')
    p.onPlayBackStarted()
    p.clock.value += player.REQUESTED_STOP_GRACE_SECONDS + 1

    p.onPlayBackStopped()

    assert target.events == ['external:stop']


def test_each_requested_stop_answers_only_one_stop_callback():
    p, target = _attached_player()
    p.play('http://edge.example/1.ts')
    p.stop()
    p.onPlayBackStopped()
    p.play('http://edge.example/1.ts')
    p.onPlayBackStarted()

    p.onPlayBackStopped()

    assert target.events == ['stopped', 'external:stop']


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

    p.onPlayBackStopped()

    assert target.events == ['stopped', 'stopped', 'external:stop']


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
    p.onPlayBackStopped()

    assert target.events == ['stopped', 'external:stop']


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
