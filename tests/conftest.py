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
