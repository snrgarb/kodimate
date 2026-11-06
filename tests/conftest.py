import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Fakes first so `import xbmc` etc. resolve to the hand-written stubs.
sys.path.insert(0, os.path.join(_ROOT, 'tests', 'fakes'))
sys.path.insert(0, os.path.join(_ROOT, 'resources', 'lib'))


@pytest.fixture
def strings_missing(monkeypatch):
    """Kodi has not loaded Kodimate's strings.po (issue #78): every
    getLocalizedString() returns ''."""
    import xbmcaddon
    monkeypatch.setattr(xbmcaddon, '_strings_loaded', False)


@pytest.fixture(autouse=True)
def _no_open_kodimate_windows():
    """Each test starts with no Kodimate window registered in Window(10000)
    (issue #83: windows register there on onInit)."""
    import xbmcgui
    home = xbmcgui._window_properties.setdefault(10000, {})
    for key in ('script.kodimate.window_stack', 'script.kodimate.front_window'):
        home.pop(key, None)
    yield
