from kodimate.windows.base import BaseWindow


def test_init_sets_kwargs_as_attributes():
    window = BaseWindow('x', '/addon', 'Main', '1080i', conn='C', provider_id=7)

    assert window.conn == 'C'
    assert window.provider_id == 7


class _Worker(BaseWindow):
    def __init__(self, *args, **kwargs):
        super(_Worker, self).__init__(*args, **kwargs)
        self.stops = 0

    def _stop_window_work(self):
        self.stops += 1


def test_close_marks_closed_unregisters_and_stops_the_window_work(monkeypatch):
    from kodimate import ipc
    unregistered = []
    monkeypatch.setattr(ipc, 'unregister_window', unregistered.append)
    window = _Worker('x', '/addon', 'Main', '1080i')
    window._registered_id = 13004

    window.close()

    assert window._closed is True
    assert unregistered == [13004]
    assert window.stops == 1


def test_the_modal_loop_ending_stops_the_window_work_too():
    window = _Worker('x', '/addon', 'Main', '1080i')

    window._after_modal()
    window._after_modal()

    assert window._closed is True
    assert window._registered_id is None


def test_the_window_work_stops_under_the_window_lock():
    import threading
    held = []

    class _Locked(_Worker):
        def _stop_window_work(self):
            held.append(self._lock._is_owned())

    window = _Locked('x', '/addon', 'Main', '1080i')
    window._lock = threading.RLock()

    window.close()

    assert held == [True]


def test_the_playback_window_shares_the_base_window_lifecycle():
    from kodimate.windows.playback import PlaybackWindow

    assert issubclass(PlaybackWindow, BaseWindow)
    assert PlaybackWindow.open.__func__ is BaseWindow.open.__func__
    assert PlaybackWindow._register_open is BaseWindow._register_open
