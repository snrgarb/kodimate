"""Localized-string helpers that survive Kodi not having loaded strings.po.

Kodi loads an add-on's strings.po into its process only at startup (or on a
UI-language change) and at the end of an install job (install from zip or
repository, and add-on updates). An add-on copied into the addons folder and
picked up with UpdateLocalAddons() never gets its strings loaded until Kodi
restarts: every getLocalizedString() and $ADDON[...] label is then ''
(issue #78). Nothing in the add-on can make Kodi load them, so default.py
checks strings_loaded() before opening any window and tells the user to
restart Kodi instead of showing a blank UI.

The same applies to an add-on *updated* by copying files: Kodi keeps the
previous version's strings, so strings added in the new version are ''.
Checking the newest string ID in the shipped strings.po catches that too.
"""

import re

_MSGCTXT_RE = re.compile(r'^msgctxt\s+"#(\d+)"', re.MULTILINE)

# "Kodimate": present in every strings.po this add-on ships, never empty.
SENTINEL_STRING_ID = 32000

# Hard-coded on purpose: these are shown exactly when strings.po is missing.
RESTART_HEADING = 'Kodimate'
RESTART_MESSAGE = (
    "Kodimate was installed or updated while Kodi was running, and Kodi "
    "has not loaded its text yet. Please restart Kodi, then open Kodimate "
    "again."
)


def newest_string_id(po_path):
    """Highest `msgctxt "#NNNNN"` ID in a strings.po, or None if unreadable."""
    try:
        with open(po_path, encoding='utf-8') as f:
            ids = [int(m) for m in _MSGCTXT_RE.findall(f.read())]
    except (OSError, ValueError):
        return None
    return max(ids) if ids else None


def strings_loaded(addon, po_path=None):
    """True when Kodi has this version's strings.po loaded: the sentinel
    string and (given the shipped strings.po) the newest string resolve."""
    if not addon.getLocalizedString(SENTINEL_STRING_ID):
        return False
    newest = newest_string_id(po_path) if po_path else None
    if newest is not None and not addon.getLocalizedString(newest):
        return False
    return True


def format_localized(template, args):
    """`template % args`, falling back to the bare value(s) when the
    localized template is empty, stale (no placeholder) or malformed, so a
    missing or out-of-date strings.po can't raise and abort a window."""
    try:
        return template % args
    except (TypeError, ValueError, KeyError):
        if isinstance(args, tuple):
            return ' '.join(str(a) for a in args)
        return str(args)
