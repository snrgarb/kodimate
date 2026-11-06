# -*- coding: utf-8 -*-
"""The Widget freshness token (docs/spec/kodimate-widgets.md, Freshness).

Kodi re-reads a widget directory only when its path changes or the window
reloads. The service publishes `Window(10000).Property(kodimate.widgets)`;
skins append `&reload=$INFO[Window(Home).Property(kodimate.widgets)]` (or
their own reload setting) to a widget path, so a new token makes them
re-read it.

The token changes when the Generation changes (a Refresh landed) and when
what the Favourites, On now or Recent widgets show has moved on: a
Programme boundary passed for one of their Channels, or the Favourites
list, the on-now set or the Recent list changed. That is checked at most once a minute, just after each
wall-clock minute, with a few cheap queries (`snapshot`).

No xbmc imports: the service wires `WidgetToken` to Window(10000).
"""
from datetime import datetime, timedelta, timezone

from . import channels, guide, history, widgets

PROPERTY = 'kodimate.widgets'

CHECK_SECONDS = 60
# Check this long after the wall-clock minute, so a Programme ending on the
# minute (most do) has ended by the time we look.
CHECK_OFFSET_SECONDS = 1


def utc_now(epoch):
    """Naive UTC datetime for an epoch time, as the widgets take it."""
    return datetime.fromtimestamp(epoch, timezone.utc).replace(tzinfo=None, microsecond=0)


def _airing_starts(conn, channel_ids, now):
    """{channel id: start ISO of the Programme airing at `now`} for the ids
    that have one (the later-starting row where rows overlap, as the tiles
    pick)."""
    after_iso = guide.format_iso(now + timedelta(seconds=1))
    now_iso = guide.format_iso(now)
    programmes = channels.list_programmes(conn, channel_ids, now_iso, after_iso)
    starts = {}
    for channel_id, rows in programmes.items():
        airing = [p['start'] for p in rows if p['start'] <= now_iso < p['end']]
        if airing:
            starts[channel_id] = max(airing)
    return starts


def snapshot(conn, now):
    """What the Favourites, On now and Recent widgets show at `now`,
    reduced to Channel ids in order and each one's airing Programme start.
    Equal snapshots mean the same tiles (titles and art only change with
    the Generation)."""
    favourite_ids = [row['id'] for row in channels.list_channels(conn, favourites=True)]
    on_now_ids = [row['id'] for row in widgets.on_now_channels(conn, now)]
    recent_ids = [row['id'] for row in history.recent_channels(conn, widgets.RECENT_LIMIT)]
    starts = _airing_starts(
        conn, sorted(set(favourite_ids) | set(on_now_ids) | set(recent_ids)), now)
    return (
        tuple((cid, starts.get(cid)) for cid in favourite_ids),
        tuple((cid, starts[cid]) for cid in on_now_ids if cid in starts),
        tuple((cid, starts.get(cid)) for cid in recent_ids),
    )


class WidgetToken(object):
    """Publishes a new token whenever the Generation or the widget snapshot
    changes.

    `read_snapshot(now)`: the snapshot at naive-UTC `now` (bound to the
    service's connection). `publish(token)`: sets the property. `clock`:
    epoch seconds. `last_token`: the property's current value, kept from an
    earlier service run in this Kodi session (an add-on update restarts the
    service but not Kodi). Tokens are epoch seconds of the change, strictly
    increasing past `last_token`, so a widget path never returns to a value
    Kodi has already cached."""

    def __init__(self, read_snapshot, publish, clock, last_token=None):
        self._read_snapshot = read_snapshot
        self._publish = publish
        self._clock = clock
        self._generation = None
        self._snapshot = None
        self._next_check = None
        self._failed_generation = None
        try:
            self.token = int(last_token)
        except (TypeError, ValueError):
            self.token = None

    def _schedule(self, now_epoch):
        minute = int(now_epoch) // CHECK_SECONDS * CHECK_SECONDS
        self._next_check = minute + CHECK_SECONDS + CHECK_OFFSET_SECONDS

    def tick(self, generation):
        """Call from the service loop; cheap unless a check is due. Returns
        True when a new token was published."""
        now_epoch = self._clock()
        seen = generation in (self._generation, self._failed_generation)
        if seen and now_epoch < self._next_check:
            return False
        self._schedule(now_epoch)
        try:
            current = self._read_snapshot(utc_now(now_epoch))
        except Exception:
            # Retry at the next minute, not on every service tick.
            self._failed_generation = generation
            raise
        self._failed_generation = None
        if generation == self._generation and current == self._snapshot:
            return False
        self._generation = generation
        self._snapshot = current
        token = int(now_epoch)
        if self.token is not None and token <= self.token:
            token = self.token + 1
        self.token = token
        self._publish(str(token))
        return True
