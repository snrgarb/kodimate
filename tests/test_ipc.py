import pytest

from kodimate import ipc


@pytest.fixture(autouse=True)
def _no_settle_wait(monkeypatch):
    # InstanceLock.acquire() sleeps INSTANCE_SETTLE_SECONDS for real by
    # default; tests that care inject their own sleep.
    monkeypatch.setattr(ipc, 'INSTANCE_SETTLE_SECONDS', 0)


class FakeWindow(object):
    def __init__(self):
        self._props = {}

    def getProperty(self, key):
        return self._props.get(key, '')

    def setProperty(self, key, value):
        self._props[key] = value


def test_request_refresh_single_id_with_ui_suffix():
    window = FakeWindow()
    ipc.request_refresh(5, ui=True, window=window)
    assert window.getProperty('script.kodimate.refresh_request') == '5;ui'


def test_request_refresh_multiple_ids():
    window = FakeWindow()
    ipc.request_refresh([1, 2], ui=True, window=window)
    assert window.getProperty('script.kodimate.refresh_request') == '1,2;ui'


def test_request_refresh_all():
    window = FakeWindow()
    ipc.request_refresh('all', ui=True, window=window)
    assert window.getProperty('script.kodimate.refresh_request') == 'all;ui'


def test_request_refresh_without_ui_suffix():
    window = FakeWindow()
    ipc.request_refresh(5, ui=False, window=window)
    assert window.getProperty('script.kodimate.refresh_request') == '5'


def test_refreshing_ids_empty_when_unset():
    window = FakeWindow()
    assert ipc.refreshing_ids(window=window) == []


def test_refreshing_ids_parses_comma_list():
    window = FakeWindow()
    window.setProperty('script.kodimate.refreshing', '1,2,3')
    assert ipc.refreshing_ids(window=window) == ['1', '2', '3']


def test_db_generation_defaults_to_zero():
    window = FakeWindow()
    assert ipc.db_generation(window=window) == 0


def test_db_generation_parses_int():
    window = FakeWindow()
    window.setProperty('script.kodimate.db_generation', '7')
    assert ipc.db_generation(window=window) == 7


def test_pop_refresh_result_returns_and_clears():
    window = FakeWindow()
    window.setProperty('script.kodimate.refresh_result.5', 'ok')
    result = ipc.pop_refresh_result(5, window=window)
    assert result == 'ok'
    assert window.getProperty('script.kodimate.refresh_result.5') == ''


def test_pop_refresh_result_none_when_absent():
    window = FakeWindow()
    assert ipc.pop_refresh_result(5, window=window) is None


def test_pending_requests_cleared_when_id_appears_in_refreshing_no_toast():
    pending = ipc.PendingRequests(timeout_seconds=10)
    pending.add(5, now=0, generation=0)
    pending.observe(refreshing=['5'], generation=0)
    assert pending.timed_out(now=100) == []


def test_pending_requests_cleared_when_result_popped_without_ever_refreshing():
    pending = ipc.PendingRequests(timeout_seconds=10)
    pending.add(5, now=0, generation=0)
    pending.observe(refreshing=[], generation=0)
    pending.observe_result(5)
    assert pending.timed_out(now=100) == []


def test_pending_requests_times_out_after_window_with_no_signal():
    pending = ipc.PendingRequests(timeout_seconds=10)
    pending.add(5, now=0, generation=0)
    pending.observe(refreshing=[], generation=0)
    assert pending.timed_out(now=5) == []
    assert pending.timed_out(now=11) == ['5']
    # only reported once
    assert pending.timed_out(now=20) == []


def test_pending_requests_all_cleared_when_refreshing_becomes_nonempty():
    pending = ipc.PendingRequests(timeout_seconds=10)
    pending.add('all', now=0, generation=0)
    pending.observe(refreshing=['1', '2'], generation=0)
    assert pending.timed_out(now=100) == []


def test_pending_requests_all_cleared_when_generation_changes():
    pending = ipc.PendingRequests(timeout_seconds=10)
    pending.add('all', now=0, generation=3)
    pending.observe(refreshing=[], generation=4)
    assert pending.timed_out(now=100) == []


def test_pending_requests_all_cleared_by_any_result():
    pending = ipc.PendingRequests(timeout_seconds=10)
    pending.add('all', now=0, generation=0)
    pending.observe_result(7)
    assert pending.timed_out(now=100) == []


def test_generation_watcher_ignores_unchanged_generation():
    window = FakeWindow()
    window.setProperty('script.kodimate.db_generation', '1')
    changes = []
    watcher = ipc.GenerationWatcher(changes.append, window=window)
    watcher.onNotification('script.kodimate', 'Other.refreshed', '{}')
    assert changes == []


def test_generation_watcher_calls_back_once_on_change():
    window = FakeWindow()
    window.setProperty('script.kodimate.db_generation', '1')
    changes = []
    watcher = ipc.GenerationWatcher(changes.append, window=window)
    window.setProperty('script.kodimate.db_generation', '2')
    watcher.onNotification('script.kodimate', 'Other.refreshed', '{}')
    assert changes == [2]
    watcher.onNotification('script.kodimate', 'Other.refreshed', '{}')
    assert changes == [2]


def test_generation_watcher_ignores_other_sender_or_method():
    window = FakeWindow()
    window.setProperty('script.kodimate.db_generation', '1')
    changes = []
    watcher = ipc.GenerationWatcher(changes.append, window=window)
    window.setProperty('script.kodimate.db_generation', '2')
    watcher.onNotification('some.other.addon', 'Other.refreshed', '{}')
    watcher.onNotification('script.kodimate', 'Other.somethingelse', '{}')
    assert changes == []


def test_generation_watcher_stop_ignores_later_notifications():
    window = FakeWindow()
    window.setProperty('script.kodimate.db_generation', '1')
    changes = []
    watcher = ipc.GenerationWatcher(changes.append, window=window)
    watcher.stop()
    window.setProperty('script.kodimate.db_generation', '2')
    watcher.onNotification('script.kodimate', 'Other.refreshed', '{}')
    assert changes == []


# -- issue #77: one running Kodimate script (one Playback Session) at a time --

class _Clock(object):
    def __init__(self, value=1000.0):
        self.value = value

    def __call__(self):
        return self.value


def test_first_instance_acquires_the_lock():
    window = FakeWindow()
    lock = ipc.InstanceLock('a', clock=_Clock(), window=window)

    assert lock.acquire() is True
    assert window.getProperty('script.kodimate.instance').startswith('a;')


def test_second_instance_is_refused_while_the_first_is_alive():
    window, clock = FakeWindow(), _Clock()
    ipc.InstanceLock('a', clock=clock, window=window).acquire()
    clock.value += ipc.INSTANCE_STALE_SECONDS - 1

    second = ipc.InstanceLock('b', clock=clock, window=window)

    assert second.acquire() is False
    assert window.getProperty('script.kodimate.instance').startswith('a;')


def test_a_stale_lock_left_by_a_dead_instance_is_taken_over():
    window, clock = FakeWindow(), _Clock()
    ipc.InstanceLock('a', clock=clock, window=window).acquire()
    clock.value += ipc.INSTANCE_STALE_SECONDS + 1

    assert ipc.InstanceLock('b', clock=clock, window=window).acquire() is True


def test_a_garbled_lock_value_is_taken_over():
    window = FakeWindow()
    window.setProperty('script.kodimate.instance', 'nonsense')

    assert ipc.InstanceLock('b', clock=_Clock(), window=window).acquire() is True


def test_heartbeat_keeps_the_lock_fresh():
    window, clock = FakeWindow(), _Clock()
    first = ipc.InstanceLock('a', clock=clock, window=window)
    first.acquire()
    clock.value += ipc.INSTANCE_STALE_SECONDS - 1
    first.heartbeat()
    clock.value += ipc.INSTANCE_STALE_SECONDS - 1

    assert ipc.InstanceLock('b', clock=clock, window=window).acquire() is False


def test_release_frees_the_lock_and_the_open_windows():
    window, clock = FakeWindow(), _Clock()
    first = ipc.InstanceLock('a', clock=clock, window=window)
    first.acquire()
    ipc.register_window(13002, window=window)

    first.release()

    assert window.getProperty('script.kodimate.instance') == ''
    assert window.getProperty('script.kodimate.front_window') == ''
    assert ipc.open_window_ids(window=window) == []
    assert ipc.InstanceLock('b', clock=clock, window=window).acquire() is True


def test_acquiring_the_lock_forgets_windows_a_dead_instance_left_registered():
    window, clock = FakeWindow(), _Clock()
    ipc.InstanceLock('a', clock=clock, window=window).acquire()
    ipc.register_window(13004, window=window)
    clock.value += ipc.INSTANCE_STALE_SECONDS + 1

    assert ipc.InstanceLock('b', clock=clock, window=window).acquire() is True
    assert ipc.open_window_ids(window=window) == []
    assert window.getProperty('script.kodimate.front_window') == ''


def test_release_never_frees_a_lock_another_instance_now_holds():
    window, clock = FakeWindow(), _Clock()
    first = ipc.InstanceLock('a', clock=clock, window=window)
    first.acquire()
    clock.value += ipc.INSTANCE_STALE_SECONDS + 1
    ipc.InstanceLock('b', clock=clock, window=window).acquire()

    first.heartbeat()
    first.release()

    assert window.getProperty('script.kodimate.instance').startswith('b;')


def test_heartbeat_thread_refreshes_and_is_joined_on_release():
    window, clock = FakeWindow(), _Clock()
    lock = ipc.InstanceLock('a', clock=clock, window=window, heartbeat_seconds=0.01)
    lock.acquire()
    lock.start_heartbeat()
    clock.value += 5
    import time
    deadline = time.time() + 2
    while not window.getProperty('script.kodimate.instance').endswith(';1005') and time.time() < deadline:
        time.sleep(0.01)
    thread = lock._thread

    lock.release()

    assert window.getProperty('script.kodimate.instance') == ''
    assert thread is not None and not thread.is_alive()


# -- open Kodimate windows and bring-to-front (issues #77, #83) ---------------

def test_front_window_names_the_topmost_open_window():
    window = FakeWindow()
    ipc.register_window(13003, window=window)
    assert window.getProperty('script.kodimate.front_window') == '13003'

    ipc.register_window(13004, window=window)

    assert ipc.open_window_ids(window=window) == [13003, 13004]
    assert window.getProperty('script.kodimate.front_window') == '13004'


def test_a_closing_window_hands_the_front_back_to_the_one_below():
    window = FakeWindow()
    ipc.register_window(13003, window=window)
    ipc.register_window(13004, window=window)

    ipc.unregister_window(13004, window=window)

    assert ipc.open_window_ids(window=window) == [13003]
    assert window.getProperty('script.kodimate.front_window') == '13003'


def test_the_last_window_closing_clears_the_front_window():
    window = FakeWindow()
    ipc.register_window(13003, window=window)

    ipc.unregister_window(13003, window=window)

    assert ipc.open_window_ids(window=window) == []
    assert window.getProperty('script.kodimate.front_window') == ''


def test_unregistering_twice_or_an_unknown_window_changes_nothing():
    window = FakeWindow()
    ipc.register_window(13003, window=window)
    ipc.register_window(13004, window=window)
    ipc.unregister_window(13004, window=window)

    ipc.unregister_window(13004, window=window)
    ipc.unregister_window(13009, window=window)

    assert ipc.open_window_ids(window=window) == [13003]
    assert window.getProperty('script.kodimate.front_window') == '13003'


def test_registering_a_window_again_moves_it_to_the_top_once():
    window = FakeWindow()
    ipc.register_window(13003, window=window)
    ipc.register_window(13004, window=window)

    ipc.register_window(13003, window=window)

    assert ipc.open_window_ids(window=window) == [13004, 13003]


def test_register_current_window_uses_the_active_kodi_window(monkeypatch):
    import xbmcgui
    window = FakeWindow()
    monkeypatch.setattr(xbmcgui, '_current_window_id', 13005)

    assert ipc.register_current_window(window=window) == 13005
    assert ipc.open_window_ids(window=window) == [13005]


def test_a_garbled_window_list_reads_as_empty():
    window = FakeWindow()
    window.setProperty('script.kodimate.window_stack', 'x,,13003')

    assert ipc.open_window_ids(window=window) == [13003]


def test_bring_to_front_rebuilds_the_whole_stack_bottom_up():
    # After Home, Kodi's history is just [Home]: activating only Playback
    # would make Back from it go Home (issue #83). Guide first, then
    # Playback puts Playback over the Guide in Kodi's window history.
    window, calls = FakeWindow(), []
    ipc.register_window(13003, window=window)
    ipc.register_window(13004, window=window)

    assert ipc.bring_to_front(window=window, execute=calls.append) is True
    assert calls == ['ActivateWindow(13003)', 'ActivateWindow(13004)']


def test_bring_to_front_after_playback_closed_activates_only_the_guide():
    window, calls = FakeWindow(), []
    ipc.register_window(13003, window=window)
    ipc.register_window(13004, window=window)
    ipc.unregister_window(13004, window=window)

    assert ipc.bring_to_front(window=window, execute=calls.append) is True
    assert calls == ['ActivateWindow(13003)']


def test_bring_to_front_falls_back_to_a_front_window_from_an_older_instance():
    # A 0.3.0 script still running publishes only front_window.
    window, calls = FakeWindow(), []
    window.setProperty('script.kodimate.front_window', '13002')

    assert ipc.bring_to_front(window=window, execute=calls.append) is True
    assert calls == ['ActivateWindow(13002)']


def test_bring_to_front_with_no_open_window_does_nothing():
    calls = []

    assert ipc.bring_to_front(window=FakeWindow(), execute=calls.append) is False
    assert calls == []


def test_acquire_waits_for_a_concurrent_writer_before_claiming_the_lock(monkeypatch):
    monkeypatch.setattr(ipc, 'INSTANCE_SETTLE_SECONDS', 0.4)
    window, slept = FakeWindow(), []
    lock = ipc.InstanceLock('a', clock=_Clock(), window=window, sleep=slept.append)

    assert lock.acquire() is True
    assert slept == [0.4]


def test_a_launch_racing_on_an_empty_lock_backs_off_when_the_other_writes_during_the_settle():
    window = FakeWindow()

    def other_launch_writes(seconds):
        window.setProperty('script.kodimate.instance', 'b;1000')

    lock = ipc.InstanceLock('a', clock=_Clock(), window=window, sleep=other_launch_writes)

    assert lock.acquire() is False
    assert window.getProperty('script.kodimate.instance') == 'b;1000'


def test_the_settle_is_skipped_when_a_live_holder_already_refuses_the_launch():
    window, clock, slept = FakeWindow(), _Clock(), []
    ipc.InstanceLock('a', clock=clock, window=window).acquire()

    assert ipc.InstanceLock('b', clock=clock, window=window, sleep=slept.append).acquire() is False
    assert slept == []


def test_instance_running_reads_a_fresh_lock_only():
    window = FakeWindow()
    assert ipc.instance_running(window, clock=lambda: 1000) is False
    window.setProperty('script.kodimate.instance', 'tok;990')
    assert ipc.instance_running(window, clock=lambda: 1000) is True
    assert ipc.instance_running(window, clock=lambda: 990 + ipc.INSTANCE_STALE_SECONDS) is False
    window.setProperty('script.kodimate.instance', 'garbage')
    assert ipc.instance_running(window, clock=lambda: 1000) is False


# -- issue #91: Play and Guide requests to a running Kodimate -----------------

def _post(window, kind='play', channel_id=7, at=1000.0):
    sent = []
    ipc.post_request(kind, channel_id, window=window, clock=_Clock(at), execute=sent.append)
    return sent


def test_post_request_writes_the_property_and_notifies_the_running_script():
    window = FakeWindow()
    sent = _post(window, 'guide', 42, at=1000.5)
    assert window.getProperty('script.kodimate.play_request') == 'guide;42;1000.500'
    assert sent == ['NotifyAll(script.kodimate,play_request)']


def test_post_request_refuses_an_unknown_kind():
    with pytest.raises(ValueError):
        ipc.post_request('record', 1, window=FakeWindow(), execute=lambda cmd: None)


def test_a_request_is_taken_once():
    window = FakeWindow()
    _post(window, 'play', 7, at=1000.0)
    assert ipc.take_request(window, clock=_Clock(1003.0)) == ('play', 7)
    assert ipc.take_request(window, clock=_Clock(1003.0)) is None
    assert window.getProperty('script.kodimate.play_request') == ''


def test_a_stale_request_is_ignored_and_cleared():
    window = FakeWindow()
    _post(window, at=1000.0)
    assert ipc.take_request(window, clock=_Clock(1000.0 + ipc.REQUEST_STALE_SECONDS + 1)) is None
    assert window.getProperty('script.kodimate.play_request') == ''


def test_a_request_exactly_at_the_stale_limit_is_still_taken():
    window = FakeWindow()
    _post(window, at=1000.0)
    assert ipc.take_request(window, clock=_Clock(1000.0 + ipc.REQUEST_STALE_SECONDS)) == ('play', 7)


@pytest.mark.parametrize('raw', ['garbage', 'record;1;1000', 'play;x;1000', 'play;1'])
def test_a_garbled_request_is_ignored_and_cleared(raw):
    window = FakeWindow()
    window.setProperty('script.kodimate.play_request', raw)
    assert ipc.take_request(window, clock=_Clock(1000.0)) is None
    assert window.getProperty('script.kodimate.play_request') == ''


class _Watcher(object):
    instances = []

    def __init__(self, on_request):
        self.on_request = on_request
        self.stopped = False
        _Watcher.instances.append(self)

    def stop(self):
        self.stopped = True


def _router(window, now=1001.0):
    fronted = []
    router = ipc.RequestRouter(window=window, clock=_Clock(now), front=lambda: fronted.append(1),
                               watcher_cls=_Watcher)
    return router, fronted


def test_router_hands_a_play_request_to_the_topmost_window_that_takes_play():
    window = FakeWindow()
    router, fronted = _router(window)
    got = []
    router.add(('play', 'guide'), lambda kind, cid: got.append(('guide window', kind, cid)))
    router.add(('play',), lambda kind, cid: got.append(('playback window', kind, cid)))
    _post(window, 'play', 7)

    assert router.check() is True
    assert got == [('playback window', 'play', 7)]
    assert router.check() is False  # consumed once
    assert got == [('playback window', 'play', 7)] and fronted == []


def test_router_passes_a_guide_request_down_past_playback():
    window = FakeWindow()
    router, _ = _router(window)
    got = []
    router.add(('play', 'guide'), lambda kind, cid: got.append(('guide window', kind, cid)))
    router.add(('play',), lambda kind, cid: got.append(('playback window', kind, cid)))
    _post(window, 'guide', 9)

    router.check()

    assert got == [('guide window', 'guide', 9)]


def test_router_drops_a_request_no_window_takes_and_only_brings_kodimate_forward():
    # Startup autoplay: Playback is up with no Live TV view under it yet.
    window = FakeWindow()
    router, fronted = _router(window)
    got = []
    router.add(('play',), lambda kind, cid: got.append(cid))
    _post(window, 'guide', 9)

    assert router.check() is False
    assert got == [] and fronted == [1]
    assert window.getProperty('script.kodimate.play_request') == ''


def test_router_ignores_a_stale_request():
    window = FakeWindow()
    router, fronted = _router(window, now=1000.0 + ipc.REQUEST_STALE_SECONDS + 1)
    got = []
    router.add(('play', 'guide'), lambda kind, cid: got.append(cid))
    _post(window, at=1000.0)

    assert router.check() is False
    assert got == [] and fronted == []


def test_router_listens_while_a_window_is_registered_and_stops_after_the_last_leaves():
    window = FakeWindow()
    router, _ = _router(window)
    got = []
    guide_token = router.add(('play', 'guide'), lambda kind, cid: got.append(('guide', cid)))
    playback_token = router.add(('play',), lambda kind, cid: got.append(('playback', cid)))
    watcher = router.watcher
    assert watcher.on_request == router.check

    router.remove(playback_token)
    _post(window, 'play', 3)
    watcher.on_request()
    assert got == [('guide', 3)]

    router.remove(guide_token)
    router.remove(guide_token)  # idempotent
    assert watcher.stopped is True and router.watcher is None


def test_router_with_no_window_leaves_the_request_alone():
    window = FakeWindow()
    router, _ = _router(window)
    _post(window)
    assert router.check() is False
    assert window.getProperty('script.kodimate.play_request') != ''


def test_request_watcher_wakes_only_on_kodimates_play_request():
    calls = []
    watcher = ipc.RequestWatcher(lambda: calls.append(1))
    watcher.onNotification('script.kodimate', 'Other.refreshed', '{}')
    watcher.onNotification('some.other.addon', 'Other.play_request', '{}')
    assert calls == []
    watcher.onNotification('script.kodimate', 'Other.play_request', '{}')
    assert calls == [1]
    watcher.stop()
    watcher.onNotification('script.kodimate', 'Other.play_request', '{}')
    assert calls == [1]


def test_advance_generation_bumps_the_property_and_notifies():
    window = FakeWindow()
    sent = []
    assert ipc.advance_generation(window=window, notify=sent.append) == 1
    assert ipc.advance_generation(window=window, notify=sent.append) == 2
    assert window.getProperty('script.kodimate.db_generation') == '2'
    assert sent == [1, 2]


def test_advance_generation_default_notify_is_the_refreshed_builtin():
    import xbmc
    window = FakeWindow()
    del xbmc.executebuiltin_calls[:]
    assert ipc.advance_generation(window=window) == 1
    assert xbmc.executebuiltin_calls == [
        'NotifyAll(script.kodimate,refreshed,'
        '"{\\"generation\\": 1, \\"providers\\": []}")'
    ]
