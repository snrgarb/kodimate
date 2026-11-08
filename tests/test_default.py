import importlib.util
import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_default():
    spec = importlib.util.spec_from_file_location('kodimate_default', os.path.join(_ROOT, 'default.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _stub(monkeypatch, default, name):
    calls = []

    class _Stub(object):
        @classmethod
        def open(cls, **kwargs):
            calls.append(kwargs)

    monkeypatch.setattr(default, name, _Stub)
    return calls


@pytest.fixture
def default_module(tmp_path, monkeypatch):
    import xbmcgui
    xbmcgui._window_properties.pop(10000, None)
    default = _load_default()
    monkeypatch.setattr(default.ipc, 'INSTANCE_SETTLE_SECONDS', 0)
    monkeypatch.setattr(default.xbmcvfs, 'translatePath', lambda path: str(tmp_path))
    monkeypatch.setattr(default.xbmcaddon.Addon, 'getSettingBool', lambda self, key: False)
    return default


def test_providers_arg_opens_only_providers(default_module, monkeypatch):
    providers_calls = _stub(monkeypatch, default_module, 'ProvidersWindow')
    guide_calls = _stub(monkeypatch, default_module, 'GuideWindow')
    monkeypatch.setattr(sys, 'argv', ['default.py', 'providers'])

    default_module.run()

    assert len(providers_calls) == 1
    assert guide_calls == []


def test_zero_enabled_then_back_from_providers_exits_without_a_guide(default_module, monkeypatch):
    # An empty Guide is useless with no Providers; Back on the
    # first-run Providers screen leaves Kodimate.
    providers_calls = _stub(monkeypatch, default_module, 'ProvidersWindow')
    guide_calls = _stub(monkeypatch, default_module, 'GuideWindow')
    monkeypatch.setattr(sys, 'argv', ['default.py'])

    default_module.run()

    assert len(providers_calls) == 1
    assert guide_calls == []
    assert default_module.ipc.InstanceLock('probe').acquire()


def test_zero_enabled_then_provider_added_opens_providers_then_guide(default_module, monkeypatch):
    calls = []

    class _AddingProviders(object):
        @classmethod
        def open(cls, conn, **kwargs):
            calls.append('providers')
            conn.execute(
                "INSERT INTO provider (kind, name, enabled, sort_order) VALUES ('m3u', 'P', 1, 0)")
            conn.commit()

    monkeypatch.setattr(default_module, 'ProvidersWindow', _AddingProviders)
    guide_calls = _stub(monkeypatch, default_module, 'GuideWindow')
    monkeypatch.setattr(sys, 'argv', ['default.py'])

    default_module.run()

    assert calls == ['providers']
    assert len(guide_calls) == 1


def test_enabled_provider_autoplay_off_opens_guide_only(default_module, monkeypatch, tmp_path):
    from kodimate import db
    conn = db.open_db(str(tmp_path / 'kodimate.db'))
    conn.execute("INSERT INTO provider (kind, name, enabled, sort_order) VALUES ('m3u', 'P', 1, 0)")
    conn.commit()
    conn.close()
    providers_calls = _stub(monkeypatch, default_module, 'ProvidersWindow')
    guide_calls = _stub(monkeypatch, default_module, 'GuideWindow')
    monkeypatch.setattr(sys, 'argv', ['default.py'])

    default_module.run()

    assert providers_calls == []
    assert len(guide_calls) == 1
    # Opens on the last-opened list with the Groups list showing, not All channels.
    assert guide_calls[0]['restore_last_list'] is True
    assert guide_calls[0]['start_in_groups'] is True


# -- issue #77: one running Kodimate script, so one Playback Session ---------

def _home():
    import xbmcgui
    return xbmcgui.Window(10000)


def _enabled_provider(tmp_path):
    from kodimate import db
    conn = db.open_db(str(tmp_path / 'kodimate.db'))
    conn.execute("INSERT INTO provider (kind, name, enabled, sort_order) VALUES ('m3u', 'P', 1, 0)")
    conn.commit()
    conn.close()


def test_second_launch_while_running_opens_nothing_and_brings_the_running_one_forward(
        default_module, monkeypatch, tmp_path):
    import time
    import xbmc
    _enabled_provider(tmp_path)
    _home().setProperty('script.kodimate.instance', 'other;{0}'.format(int(time.time())))
    _home().setProperty('script.kodimate.front_window', '13005')
    xbmc.executebuiltin_calls[:] = []
    playback_calls = _stub(monkeypatch, default_module, 'PlaybackWindow')
    guide_calls = _stub(monkeypatch, default_module, 'GuideWindow')
    providers_calls = _stub(monkeypatch, default_module, 'ProvidersWindow')
    monkeypatch.setattr(default_module.xbmcaddon.Addon, 'getSettingBool', lambda self, key: True)
    monkeypatch.setattr(sys, 'argv', ['default.py'])

    default_module.run()

    assert playback_calls == [] and guide_calls == [] and providers_calls == []
    assert xbmc.executebuiltin_calls == ['ActivateWindow(13005)']
    assert _home().getProperty('script.kodimate.instance').startswith('other;')


def test_second_launch_after_home_restores_guide_then_playback(
        default_module, monkeypatch, tmp_path):
    # issue #83: activating only Playback after Home left Back going Home.
    import time
    import xbmc
    _enabled_provider(tmp_path)
    _home().setProperty('script.kodimate.instance', 'other;{0}'.format(int(time.time())))
    default_module.ipc.register_window(13003)
    default_module.ipc.register_window(13004)
    xbmc.executebuiltin_calls[:] = []
    _stub(monkeypatch, default_module, 'GuideWindow')
    monkeypatch.setattr(sys, 'argv', ['default.py'])

    default_module.run()

    assert xbmc.executebuiltin_calls == ['ActivateWindow(13003)', 'ActivateWindow(13004)']


def test_launch_holds_the_lock_while_running_and_releases_it_on_exit(default_module, monkeypatch, tmp_path):
    _enabled_provider(tmp_path)
    seen = []

    class _Guide(object):
        @classmethod
        def open(cls, **kwargs):
            seen.append(_home().getProperty('script.kodimate.instance'))

    monkeypatch.setattr(default_module, 'GuideWindow', _Guide)
    _stub(monkeypatch, default_module, 'ProvidersWindow')
    monkeypatch.setattr(sys, 'argv', ['default.py'])

    default_module.run()

    assert seen and seen[0]
    assert _home().getProperty('script.kodimate.instance') == ''


def test_exit_shuts_the_player_down(default_module, monkeypatch):
    # Issue #80 / ADR 0007: a stop held back after a play must still go out
    # before the script ends, from the script's thread, and no player timer
    # (the #82 dialog wait) may call into Kodi afterwards.
    order = []
    monkeypatch.setattr(default_module.player, 'shutdown', lambda: order.append('flush'))
    _stub(monkeypatch, default_module, 'GuideWindow')
    _stub(monkeypatch, default_module, 'ProvidersWindow')
    monkeypatch.setattr(sys, 'argv', ['default.py'])

    default_module.run()

    assert order == ['flush']


def test_lock_is_released_when_a_window_raises(default_module, monkeypatch, tmp_path):
    _enabled_provider(tmp_path)
    class _Boom(object):
        @classmethod
        def open(cls, **kwargs):
            raise RuntimeError('boom')

    monkeypatch.setattr(default_module, 'GuideWindow', _Boom)
    _stub(monkeypatch, default_module, 'ProvidersWindow')
    monkeypatch.setattr(sys, 'argv', ['default.py'])

    with pytest.raises(RuntimeError):
        default_module.run()

    assert _home().getProperty('script.kodimate.instance') == ''


def test_a_stale_lock_from_a_dead_script_does_not_block_a_launch(default_module, monkeypatch, tmp_path):
    _enabled_provider(tmp_path)
    _home().setProperty('script.kodimate.instance', 'dead;1')
    guide_calls = _stub(monkeypatch, default_module, 'GuideWindow')
    _stub(monkeypatch, default_module, 'ProvidersWindow')
    monkeypatch.setattr(sys, 'argv', ['default.py'])

    default_module.run()

    assert len(guide_calls) == 1


def test_providers_arg_from_settings_still_opens_while_kodimate_runs(default_module, monkeypatch):
    # Settings > Manage providers is RunScript(script.kodimate,providers),
    # usually launched from inside the running Kodimate (Icon rail Settings).
    import time
    _home().setProperty('script.kodimate.instance', 'other;{0}'.format(int(time.time())))
    providers_calls = _stub(monkeypatch, default_module, 'ProvidersWindow')
    monkeypatch.setattr(sys, 'argv', ['default.py', 'providers'])

    default_module.run()

    assert len(providers_calls) == 1
    assert _home().getProperty('script.kodimate.instance').startswith('other;')


def test_missing_strings_shows_restart_dialog_and_opens_no_window(default_module, monkeypatch, strings_missing):
    # Issue #78: Kodi has not loaded strings.po (add-on copied in while Kodi
    # ran); a hard-coded "restart Kodi" dialog replaces the blank UI.
    providers_calls = _stub(monkeypatch, default_module, 'ProvidersWindow')
    guide_calls = _stub(monkeypatch, default_module, 'GuideWindow')
    playback_calls = _stub(monkeypatch, default_module, 'PlaybackWindow')
    oks = []
    monkeypatch.setattr(default_module.xbmcgui.Dialog, 'ok', lambda self, h, m: oks.append((h, m)) or True)
    monkeypatch.setattr(sys, 'argv', ['default.py'])

    default_module.run()

    assert oks == [('Kodimate', default_module.l10n.RESTART_MESSAGE)]
    assert 'restart Kodi' in oks[0][1]
    assert providers_calls == [] and guide_calls == [] and playback_calls == []


def test_missing_strings_providers_arg_also_shows_restart_dialog(default_module, monkeypatch, strings_missing):
    providers_calls = _stub(monkeypatch, default_module, 'ProvidersWindow')
    oks = []
    monkeypatch.setattr(default_module.xbmcgui.Dialog, 'ok', lambda self, h, m: oks.append((h, m)) or True)
    monkeypatch.setattr(sys, 'argv', ['default.py', 'providers'])

    default_module.run()

    assert len(oks) == 1
    assert providers_calls == []


def test_loaded_strings_show_no_restart_dialog(default_module, monkeypatch):
    _stub(monkeypatch, default_module, 'ProvidersWindow')
    _stub(monkeypatch, default_module, 'GuideWindow')
    oks = []
    monkeypatch.setattr(default_module.xbmcgui.Dialog, 'ok', lambda self, h, m: oks.append((h, m)) or True)
    monkeypatch.setattr(sys, 'argv', ['default.py'])

    default_module.run()

    assert oks == []


def test_stale_strings_after_copy_update_show_restart_dialog(default_module, monkeypatch):
    # Add-on updated by copying files while Kodi ran: Kodi still has the old
    # version's strings, so the newest string in the shipped strings.po is ''.
    from kodimate import l10n
    newest = l10n.newest_string_id(default_module._STRINGS_PO)
    original = default_module.xbmcaddon.Addon.getLocalizedString
    monkeypatch.setattr(default_module.xbmcaddon.Addon, 'getLocalizedString',
                        lambda self, i: '' if i == newest else original(self, i))
    guide_calls = _stub(monkeypatch, default_module, 'GuideWindow')
    _stub(monkeypatch, default_module, 'ProvidersWindow')
    oks = []
    monkeypatch.setattr(default_module.xbmcgui.Dialog, 'ok', lambda self, h, m: oks.append((h, m)) or True)
    monkeypatch.setattr(sys, 'argv', ['default.py'])

    default_module.run()

    assert len(oks) == 1
    assert guide_calls == []


def test_second_launch_with_no_window_to_bring_forward_says_kodimate_is_running(
        default_module, monkeypatch):
    # e.g. the running script shows only the providers screen: nothing is
    # published to activate, so the second launch must not be silent.
    import time
    _home().setProperty('script.kodimate.instance', 'other;{0}'.format(int(time.time())))
    guide_calls = _stub(monkeypatch, default_module, 'GuideWindow')
    _stub(monkeypatch, default_module, 'ProvidersWindow')
    toasts = []
    monkeypatch.setattr(default_module.xbmcgui.Dialog, 'notification',
                        lambda self, heading, message, *a, **k: toasts.append((heading, message)))
    monkeypatch.setattr(sys, 'argv', ['default.py'])

    default_module.run()

    assert toasts == [('Kodimate', default_module.xbmcaddon.Addon().getLocalizedString(32145))]
    assert guide_calls == []


def test_second_launch_that_brings_a_window_forward_shows_no_toast(default_module, monkeypatch):
    import time
    _home().setProperty('script.kodimate.instance', 'other;{0}'.format(int(time.time())))
    _home().setProperty('script.kodimate.front_window', '13005')
    _stub(monkeypatch, default_module, 'GuideWindow')
    toasts = []
    monkeypatch.setattr(default_module.xbmcgui.Dialog, 'notification',
                        lambda self, heading, message, *a, **k: toasts.append((heading, message)))
    monkeypatch.setattr(sys, 'argv', ['default.py'])

    default_module.run()

    assert toasts == []


def test_already_running_string_is_shipped():
    from kodimate import l10n
    po = os.path.join(_ROOT, 'resources', 'language', 'resource.language.en_gb', 'strings.po')
    with open(po, encoding='utf-8') as f:
        text = f.read()
    assert 'msgctxt "#32145"\nmsgid "Kodimate is already running"\n' in text
    assert l10n.newest_string_id(po) >= 32145


# -- Widgets: `play <id>` / `guide <id>` from a tile (issue #90) ---------------

def _channel(tmp_path, stale_since=None):
    from kodimate import db
    conn = db.open_db(str(tmp_path / 'kodimate.db'))
    pid = conn.execute(
        "INSERT INTO provider (kind, name, enabled, sort_order) VALUES ('m3u', 'P', 1, 0)").lastrowid
    cid = conn.execute(
        "INSERT INTO channel (provider_id, channel_key, name, normalised_name, stream_url, position, "
        "stale_since) VALUES (?, 'k', 'Fox Sports 501', 'fox', 'http://x', 1, ?)",
        (pid, stale_since)).lastrowid
    conn.close()
    return cid


@pytest.mark.parametrize('argv, expected', [
    (['default.py'], None),
    (['default.py', 'providers'], None),
    (['default.py', 'play', '12'], ('play', 12)),
    (['default.py', 'guide', '12'], ('guide', 12)),
    (['default.py', 'play'], ('play', None)),
    (['default.py', 'play', 'x'], ('play', None)),
])
def test_parse_request(default_module, argv, expected):
    assert default_module.parse_request(argv) == expected


def test_play_arg_opens_playback_for_that_channel_then_the_live_tv_view(
        default_module, monkeypatch, tmp_path):
    cid = _channel(tmp_path)
    order = []

    class _Playback(object):
        @classmethod
        def open(cls, **kwargs):
            order.append(('playback', kwargs['snapshot']['id'], kwargs['open_list_on_init']))

    class _Guide(object):
        @classmethod
        def open(cls, **kwargs):
            order.append(('guide', kwargs['focus_channel_id']))
            # The last-opened list, or the channel's own group if it hides it.
            assert kwargs['restore_last_list'] is True and kwargs['focus_must_show'] is True

    monkeypatch.setattr(default_module, 'PlaybackWindow', _Playback)
    monkeypatch.setattr(default_module, 'GuideWindow', _Guide)
    providers_calls = _stub(monkeypatch, default_module, 'ProvidersWindow')
    monkeypatch.setattr(sys, 'argv', ['default.py', 'play', str(cid)])

    default_module.run()

    assert order == [('playback', cid, False), ('guide', cid)]
    assert providers_calls == []
    assert _home().getProperty('script.kodimate.instance') == ''


def test_play_arg_ignores_the_autoplay_setting(default_module, monkeypatch, tmp_path):
    cid = _channel(tmp_path)
    playback_calls = _stub(monkeypatch, default_module, 'PlaybackWindow')
    _stub(monkeypatch, default_module, 'GuideWindow')
    monkeypatch.setattr(default_module.xbmcaddon.Addon, 'getSettingBool', lambda self, key: True)
    monkeypatch.setattr(sys, 'argv', ['default.py', 'play', str(cid)])

    default_module.run()

    assert [c['snapshot']['id'] for c in playback_calls] == [cid]
    assert playback_calls[0]['open_list_on_init'] is False


def test_guide_arg_opens_the_live_tv_view_on_that_channel_without_playing(
        default_module, monkeypatch, tmp_path):
    cid = _channel(tmp_path)
    playback_calls = _stub(monkeypatch, default_module, 'PlaybackWindow')
    guide_calls = _stub(monkeypatch, default_module, 'GuideWindow')
    monkeypatch.setattr(default_module.xbmcaddon.Addon, 'getSettingBool', lambda self, key: True)
    monkeypatch.setattr(sys, 'argv', ['default.py', 'guide', str(cid)])

    default_module.run()

    assert playback_calls == []
    assert [c['focus_channel_id'] for c in guide_calls] == [cid]


@pytest.mark.parametrize('channel', ['stale', 'unknown', 'garbage'])
def test_play_arg_for_an_unavailable_channel_only_notifies(
        default_module, monkeypatch, tmp_path, channel):
    cid = _channel(tmp_path, stale_since='2026-11-01T00:00:00Z' if channel == 'stale' else None)
    arg = {'stale': str(cid), 'unknown': '999', 'garbage': 'x'}[channel]
    playback_calls = _stub(monkeypatch, default_module, 'PlaybackWindow')
    guide_calls = _stub(monkeypatch, default_module, 'GuideWindow')
    providers_calls = _stub(monkeypatch, default_module, 'ProvidersWindow')
    toasts = []
    monkeypatch.setattr(default_module.xbmcgui.Dialog, 'notification',
                        lambda self, heading, message, *a, **k: toasts.append((heading, message)))
    monkeypatch.setattr(sys, 'argv', ['default.py', 'play', arg])

    default_module.run()

    assert toasts == [('Kodimate', 'String 32148')]
    assert playback_calls == [] and guide_calls == [] and providers_calls == []


def test_play_arg_while_kodimate_runs_brings_it_forward_and_plays_nothing(
        default_module, monkeypatch, tmp_path):
    import time
    import xbmc
    cid = _channel(tmp_path)
    _home().setProperty('script.kodimate.instance', 'other;{0}'.format(int(time.time())))
    _home().setProperty('script.kodimate.front_window', '13005')
    xbmc.executebuiltin_calls[:] = []
    playback_calls = _stub(monkeypatch, default_module, 'PlaybackWindow')
    monkeypatch.setattr(sys, 'argv', ['default.py', 'play', str(cid)])

    default_module.run()

    assert playback_calls == []
    assert xbmc.executebuiltin_calls == ['ActivateWindow(13005)']
