# -*- coding: utf-8 -*-
"""GuideWindow: read-only EPG grid, channels down the side, D-pad cursor
over programme cells (issue #26). OK on a cell opens the shared Programme
info dialog and dispatches to Watch live / Start Over / Play Catch-up
playback (issue #28)."""
import calendar
import functools
import threading
import time
import traceback
from datetime import datetime, timedelta

import xbmc
import xbmcaddon
import xbmcgui

from .. import autoplay, catchup, channels, guide, ipc, l10n, last_list, log, osd, playback, providers
from .base import BaseWindow
from .catchup_browser import CatchupBrowserWindow
from .playback import PlaybackWindow
from .programme_info import ProgrammeInfoDialog
from .rail import (  # noqa: F401 (re-exported)
    RAIL_LIVETV_ID, RAIL_CATCHUP_ID, RAIL_SETTINGS_ID, RAIL_FAVOURITES_ID, DESTINATION_FAVOURITES,
)

CHANNEL_LIST_ID = 500
# Channel panel (issue #88): the header button, the channel rows, and the
# Groups list shown in their place. PANEL_LIST_ID is the Groups list.
PANEL_LIST_ID = 520
PANEL_HEADER_ID = 521
PANEL_CHANNELS_ID = 522

_STR_NO_INFO = 32083
_STR_NO_EVENT = 32139
_STR_NEXT = 32140
_STR_FAVOURITES = 32039
_STR_REMAINING = 32129
_STR_TODAY = 32130
_STR_ALL_CHANNELS = 32038

# Live TV view geometry, 1080i skin units (docs/spec/live-tv-wireframe-v2.md,
# "Target layout"). The skin's static rects (rail, Channel panel, list 500,
# hint bar) mirror these numbers; keep the two in step.
_SCREEN_WIDTH = 1920
_SCREEN_HEIGHT = 1080
_RAIL_WIDTH = 119                                    # x 0-119
_PANEL_X = 133                                       # Channel panel x 133-503
_PANEL_WIDTH = 370
_ZONE_GAP = 16                                       # panel -> Channel column
_COLUMN_X = _PANEL_X + _PANEL_WIDTH + _ZONE_GAP      # 519
_COLUMN_WIDTH = 176                                  # Channel column x 519-695
_COLUMN_SEPARATOR = 2                                # column -> grid
_GRID_X = _COLUMN_X + _COLUMN_WIDTH + _COLUMN_SEPARATOR  # 697
_GRID_RIGHT = _SCREEN_WIDTH - 8                      # 1912
_GRID_WIDTH = _GRID_RIGHT - _GRID_X                  # 1215
_HEADER_Y = 311                                      # time header y 311-367
_HEADER_HEIGHT = 56
_GRID_Y = _HEADER_Y + _HEADER_HEIGHT                 # first row's top, 367
_ROW_HEIGHT = 80                                     # D2b
_HINT_BAR_GAP = 8                                    # last row -> hint bar
_HINT_BAR_HEIGHT = 80
_HINT_SLOT_COUNT = 5
_POOL_COLS = 28  # real EPG data can pack ~24 short programmes into a 3h window

# Visible row count derives from the height left over below the time
# header, the gap and the remote-hint bar (7 rows at 80 px), replacing
# guide.VISIBLE_ROWS's fixed constant.
_VISIBLE_ROWS = guide.visible_rows(
    _SCREEN_HEIGHT - _GRID_Y - _HINT_BAR_GAP - _HINT_BAR_HEIGHT, _ROW_HEIGHT)
_HINT_BAR_Y = _GRID_Y + _VISIBLE_ROWS * _ROW_HEIGHT + _HINT_BAR_GAP  # 935

_STRIP_PROGRESS_FILL_ID = 531
_STRIP_PROGRESS_WIDTH = 372  # matches the skin's row-3 progress track width

# Rows loaded either side of the screen per programme query (see
# GuideWindow._ensure_programmes): two screens, so a held Down key queries
# about once every two screens, and a 40k-channel list loads like a short one.
_PROGRAMME_BLOCK_PAD = 2 * _VISIBLE_ROWS

_HEADER_SLOTS = 6  # 3 hours in 30-minute slots
_SLOT_MINUTES = 30
# Each slot has a grey label and a white "now slot" twin (skin XML); both
# are positioned from Python with guide.header_label_xs.
_HEADER_LABEL_IDS = (510, 511, 512, 513, 514, 515)
_HEADER_NOW_LABEL_IDS = (540, 541, 542, 543, 544, 545)
_HEADER_LABEL_PADDING = 8  # matches the programme cells' title padding
# Where an "HH:MM" header label's ink sits, for the badge-overlap rule:
# measured on the TV (3840x2160, in 1080 skin coordinates) a grey label's
# starts 5 px after the label's x and is 71 px wide (the digits are
# tabular). The white now-slot label is font12, smaller: its ink is about
# 54-60 px wide; 60 keeps the badge from ever half-covering it. Its inset
# was not measured separately and stays 5 px.
_HEADER_LABEL_TEXT_INSET = 5
_HEADER_LABEL_TEXT_WIDTH = 71
_HEADER_NOW_LABEL_TEXT_WIDTH = 60
# The time header's band and day label span the Channel column and the
# timeline; their x comes from the grid geometry, set from Python.
_HEADER_BAND_ID = 518
_HEADER_DATE_LABEL_ID = 519
_HEADER_DATE_INSET = 13

_NOW_BADGE_IMAGE_ID = 516
_NOW_BADGE_LABEL_ID = 517
_NOW_BADGE_WIDTH = 64
_NOW_BADGE_HEIGHT = 30
# Vertically centred in the time header row.
_NOW_BADGE_Y = _HEADER_Y + (_HEADER_HEIGHT - _NOW_BADGE_HEIGHT) // 2
_NOW_LINE_COLOR = 'FFD33133'  # live red, shared with the skin's now badge
_NOW_TICK_SECONDS = 60

_NOW_LINE_RELPATH = 'resources/skins/Main/media/white.png'

_CELL_COLOR = 'FF1D2022'
_CURSOR_CELL_COLOR = 'FF116EB9'
# In-cell progress on every airing cell (D6b), a light variant on the
# cursor cell so it stays visible on the blue.
_PROGRESS_COLOR = 'FF2594E7'
_CURSOR_PROGRESS_COLOR = 'FF96DAFA'
_PROGRESS_HEIGHT = 4
_CELL_GAP = 2  # separator between cells and rows: the screen bg shows through

_TEXT_COLOR = 'FFFFFFFF'
_CURSOR_TEXT_COLOR = 'FFFFFFFF'
_PAST_TEXT_COLOR = 'FF808080'

_DESC_TEXT_COLOR = 'FF9A9EA2'
_DESC_CURSOR_TEXT_COLOR = 'FFFFFFFF'
_DESC_PAST_TEXT_COLOR = 'FF606060'

# Cell text: title font12 at (x+12, y+10), time font10 at y+44.
_CELL_TEXT_X = 12
_TITLE_Y = 10
_TITLE_HEIGHT = 34
_TIME_Y = 44
_TIME_HEIGHT = _ROW_HEIGHT - _TIME_Y - _CELL_GAP - _PROGRESS_HEIGHT

# Real Kodi's xbmcgui module does not export these action-id constants (only
# xbmcgui.ACTION_MOVE_LEFT/RIGHT/UP/DOWN, ACTION_NAV_BACK, ACTION_PREVIOUS_MENU
# and a handful of others genuinely exist there); defined here directly from
# Kodi's ActionIDs.h numeric values instead.
_ACTION_PAGE_UP = 5
_ACTION_PAGE_DOWN = 6
_ACTION_NEXT_ITEM = 14
_ACTION_PREV_ITEM = 15
_ACTION_REMOTE_0 = 58
_ACTION_SHOW_INFO = 11

# Kodi's default keymaps deliver a held OK as ACTION_CONTEXT_MENU (there is
# no dedicated long-press-select action id); the context-menu action from
# #48 remains the fallback on remotes without long press.
_ACTION_LONG_PRESS_OK = xbmcgui.ACTION_CONTEXT_MENU


def _colored(title, color):
    return '[COLOR %s]%s[/COLOR]' % (color, title)


def _locked(method):
    """Run a UI-thread handler under the window's lock: the Monitor thread
    (_on_generation_change) swaps _channel_rows/_programmes_by_channel/
    _row_cells under the same lock. Never use on a method that blocks in a
    modal open()."""
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return wrapper


class GuideWindow(BaseWindow):
    xmlFile = 'script-kodimate-guide.xml'
    _tz = None  # override in tests/subclasses to fix the local zone
    dialog_cls = ProgrammeInfoDialog
    playback_cls = PlaybackWindow
    catchup_cls = CatchupBrowserWindow
    group_id = None
    favourites = False
    focus_channel_id = None
    provider_id = None
    # Open on the last-opened list (kodimate.last_list) instead of the
    # group_id/favourites/provider_id given here.
    restore_last_list = False
    # With restore_last_list: if focus_channel_id is not in that list, show
    # the channel's own group instead (a "show this channel" request).
    focus_must_show = False
    # Open with the Groups list showing and focused (the main entry point).
    start_in_groups = False
    scheduler = None
    request_router = None  # ipc.request_router unless a test injects one

    def onInit(self):
        if getattr(self, '_initialised', False):
            with self._lock:
                if self._render_pending:
                    self._render_pending = False
                    self._refresh_in_place()
                else:
                    self._relayout()
            self._apply_zone()
            if not self._closed:
                self._arm_now_tick()
            return

        # The window a second Kodimate launch brings forward (issue #77).
        self._register_open()
        # Guards _modal_depth/_render_pending/_closed and every render below:
        # GenerationWatcher.onNotification runs on Kodi's Monitor thread
        # while the UI thread may be inside onAction/onClick.
        self._lock = threading.RLock()
        self._closed = False
        try:
            self._first_init()
        except Exception:
            # Kodi only logs an exception raised in onInit and leaves the
            # window up, half-built, holding the single-instance lock
            # until Back. Close it so the script can exit.
            log.log("guide: onInit failed, closing the Guide\n%s" % traceback.format_exc(),
                    xbmc.LOGERROR)
            self.close()

    def _first_init(self):
        started = time.monotonic()
        addon = xbmcaddon.Addon()
        addon_path = addon.getAddonInfo('path')
        self._no_info_title = addon.getLocalizedString(_STR_NO_INFO)
        self._no_event_title = addon.getLocalizedString(_STR_NO_EVENT)
        self._next_template = addon.getLocalizedString(_STR_NEXT)
        self._today_label = addon.getLocalizedString(_STR_TODAY)
        self._tex_cell = _abs_path(addon_path, _NOW_LINE_RELPATH)

        self._group_id = self.group_id
        self._favourites = self.favourites
        self._provider_id = self.provider_id
        if self.restore_last_list:
            self._set_filter_state(last_list.initial(self.conn))
        self._zone = 'column'
        self._collapsed = set()
        self._panel_rows = []
        # The Channel panel's channel rows are built on their first show
        # (issue #103): nothing to build yet.
        self._panel_channels_dirty = True
        # The playing channel the panel's rows were built with, so a show
        # after the playing channel changed re-marks it (issue #103).
        self._panel_playing_key = None
        self._set_panel_mode(guide.PANEL_CHANNELS)
        self._rail_focus_id = RAIL_LIVETV_ID

        self._channel_rows = self._query_rows()
        if self.restore_last_list and self.focus_must_show and self.focus_channel_id is not None \
                and not any(row['id'] == self.focus_channel_id for row in self._channel_rows):
            own = last_list.channel_group(self.conn, self.focus_channel_id)
            if own is not None:
                self._set_filter_state(own)
                self._channel_rows = self._query_rows()
        self._top_row = 0
        self._viewport_start = guide.round_down_30_local(datetime.utcnow(), self._tz)
        self._cursor_time = self._viewport_start
        self._row_cells = []
        self._last_selected = 0

        self._modal_depth = 0
        self._render_pending = False
        self._watcher = None
        self._now_tick_timer = None
        self._pending_request = None
        self._request_token = None

        self._populate_channel_list()
        index = guide.initial_cursor_index(self._channel_rows, self.focus_channel_id)
        if self._channel_rows:
            self.getControl(CHANNEL_LIST_ID).selectItem(index)
        self._top_row = guide.compute_top_row(0, index, visible_rows=_VISIBLE_ROWS)
        self._last_selected = index
        # One query each, shared by the filter header and the Groups list
        # (issue #103).
        groups = channels.list_groups(self.conn)
        provider_rows = providers.list_providers(self.conn)
        self._update_filter_header(groups=groups, provider_rows=provider_rows)
        self._render_panel(groups=groups, provider_rows=provider_rows)
        if self.start_in_groups:
            # The Groups list shows from now on: the Channel panel's rows
            # wait for their first show (issue #103).
            self._set_panel_mode(guide.PANEL_GROUPS)
        self._refresh_channel_panel(keep_index=index)
        self._build_pool()
        self._load_programmes()
        # Created last (after the pool) so draw order -- which follows
        # control creation order for Python-created controls -- puts it
        # above every cell, including the cursor cell.
        self._create_now_line()
        if self.start_in_groups:
            self._zone = 'panel'
        self._relayout()
        self._apply_zone()
        self._watcher = ipc.GenerationWatcher(self._on_generation_change)
        if self.scheduler is None:
            self.scheduler = playback.timer_scheduler
        self._arm_now_tick()
        self._initialised = True
        if self.request_router is None:
            self.request_router = ipc.request_router
        # Below any Playback window opened over this view, which zaps on a
        # Play request instead (issue #91).
        self._request_token = self.request_router.add(('play', 'guide'), self._on_request)
        # "List items" counts the rows in the three lists this open filled:
        # the Channel column, the Channel panel and the Groups list.
        items = sum(
            self.getControl(control_id).size()
            for control_id in (CHANNEL_LIST_ID, PANEL_CHANNELS_ID, PANEL_LIST_ID)
        )
        log.log("Kodimate: Live TV view ready in %d ms (%d channels, %d list items); "
                "timed from _first_init"
                % (int((time.monotonic() - started) * 1000), len(self._channel_rows), items))

    def _apply_zone(self):
        if self._zone == 'rail':
            self.setFocusId(self._rail_focus_id)
        elif self._zone == 'panel':
            self.setFocusId(PANEL_LIST_ID if self._panel_mode == guide.PANEL_GROUPS else PANEL_CHANNELS_ID)
        else:
            self.setFocusId(CHANNEL_LIST_ID)
        # The skin draws the focused row's channel cell per zone: full
        # focus fill in the column zone, accent bar in the grid zone.
        self.setProperty('guide_zone', self._zone)
        self._update_hints()

    def _panel_focus(self):
        """What has focus inside the Channel panel, for its hints."""
        if self._panel_mode == guide.PANEL_GROUPS:
            return guide.PANEL_GROUPS
        if self.getFocusId() == PANEL_HEADER_ID:
            return guide.PANEL_HEADER
        return guide.PANEL_CHANNELS

    def _update_hints(self):
        addon = xbmcaddon.Addon()
        get_string = addon.getLocalizedString
        panel_focus = self._panel_focus()
        self.setProperty('hint_bar', guide.hint_text(self._zone, get_string, panel_focus))
        slots = guide.hint_slots(self._zone, get_string, panel_focus)
        for i in range(_HINT_SLOT_COUNT):
            slot = slots[i] if i < len(slots) else {'icon': '', 'key': '', 'verb': '', 'texture': ''}
            n = i + 1
            self.setProperty('hint%d_icon' % n, slot['icon'])
            self.setProperty('hint%d_key' % n, slot['key'])
            self.setProperty('hint%d_verb' % n, slot['verb'])
            self.setProperty('hint%d_texture' % n, slot.get('texture', ''))

    def _on_generation_change(self, generation):
        with self._lock:
            if self._modal_depth > 0 or self._closed:
                self._render_pending = True
                return
            self._refresh_in_place()

    def _enter_modal(self):
        with self._lock:
            self._modal_depth += 1
        self.setProperty('hint_bar', '')

    def _exit_modal(self):
        # Never called with the lock held across a modal open() -- callers
        # take it only to bump/drop _modal_depth, not while doModal() blocks.
        refreshed = False
        request = None
        with self._lock:
            self._modal_depth -= 1
            if self._modal_depth <= 0:
                self._arm_now_tick()
                if self._render_pending:
                    self._render_pending = False
                    self._refresh_in_place()
                    refreshed = True
                request, self._pending_request = self._pending_request, None
        if request is not None and not self._closed:
            # A Play request may open the Playback window: never under the lock.
            self._apply_request(*request)
        return refreshed

    # -- Play and Guide requests (issue #91) ---------------------------------

    def _on_request(self, kind, channel_id):
        """A Widget tile's Play or Guide request, routed here by
        ipc.request_router (no Playback window is open over this view for a
        Play request). Under a modal of this view (a dialog, Settings, the
        Catch-up browser, a Playback window for a Guide request) it waits,
        like a Refresh, and runs when the modal closes; Kodimate still comes
        to the front at once."""
        with self._lock:
            if self._closed:
                return
            if self._modal_depth > 0:
                log.log("guide: {0} request for channel {1} deferred until the open "
                        "dialog closes".format(kind, channel_id))
                self._pending_request = (kind, channel_id)
                deferred = True
            else:
                deferred = False
        if deferred:
            ipc.bring_to_front()
            return
        self._apply_request(kind, channel_id)

    def _apply_request(self, kind, channel_id):
        if kind == 'guide':
            self._focus_channel(channel_id, any_filter=True)
            ipc.bring_to_front()
            return
        key = channels.available_channel_key(self.conn, channel_id)
        snapshot = playback.load_snapshot(self.conn, *key) if key is not None else None
        if snapshot is None:
            log.log("guide: play request for channel {0}: not available".format(channel_id))
            ipc.bring_to_front()
            return
        self._focus_channel(channel_id, any_filter=False)
        # The Live TV view goes to the front first: the Playback window then
        # opens over it, and its Back returns here, not Home (issue #83).
        ipc.bring_to_front()
        self._play_snapshot(snapshot)

    def _focus_channel(self, channel_id, any_filter):
        """Select the Channel with table id `channel_id` in the Channel
        column (and the panel's rows), focus in the column. With
        `any_filter`, a Channel the active filter hides switches the Guide
        to the Channel's own group first (not All channels, which can be tens
        of thousands of rows). A Channel no list shows (Hidden) leaves the
        selection as it is."""
        index = self._row_index_of_id(channel_id)
        if index is None and any_filter and (
                self._favourites or self._group_id is not None or self._provider_id is not None):
            own = last_list.channel_group(self.conn, channel_id)
            self._apply_filter(own if own is not None else last_list.ALL)
            index = self._row_index_of_id(channel_id)
        with self._lock:
            if self._closed:
                return
            self._zone = 'column'
            if index is not None:
                self.getControl(CHANNEL_LIST_ID).selectItem(index)
                self._top_row = guide.compute_top_row(self._top_row, index, visible_rows=_VISIBLE_ROWS)
                self._last_selected = index
            self._show_channel_rows()
            self._relayout()
        self._apply_zone()

    def _row_index_of_id(self, channel_id):
        for index, row in enumerate(self._channel_rows):
            if row['id'] == channel_id:
                return index
        return None

    def _filter_still_valid(self):
        if self._group_id is not None:
            groups = channels.list_groups(self.conn)
            return any(group['id'] == self._group_id for group in groups)
        if self._provider_id is not None:
            provider_rows = providers.list_providers(self.conn)
            return any(
                provider['id'] == self._provider_id and provider.get('enabled', True)
                for provider in provider_rows
            )
        return True

    def _refresh_in_place(self):
        control = self.getControl(CHANNEL_LIST_ID)
        selected = control.getSelectedPosition()
        old_offset = selected - self._top_row
        old_row = self._channel_row_at(selected)
        old_key = (old_row['provider_id'], old_row['channel_key']) if old_row else None
        panel_row = self._channel_row_at(self.getControl(PANEL_CHANNELS_ID).getSelectedPosition())
        panel_key = (panel_row['provider_id'], panel_row['channel_key']) if panel_row else None

        fell_back = not self._filter_still_valid()
        if fell_back:
            # Not All channels: with a large Provider that is tens of
            # thousands of rows. Favourites, else the first group.
            self._set_filter_state(last_list.default(self.conn))

        self._channel_rows = self._query_rows()
        self._populate_channel_list()

        if fell_back:
            new_index = 0
            self._top_row = 0
        else:
            new_index = 0
            if old_key is not None:
                for index, row in enumerate(self._channel_rows):
                    if (row['provider_id'], row['channel_key']) == old_key:
                        new_index = index
                        break
                else:
                    new_index = max(0, min(selected, len(self._channel_rows) - 1))

            top_row = new_index - old_offset
            max_top = max(0, len(self._channel_rows) - _VISIBLE_ROWS)
            self._top_row = max(0, min(top_row, max_top))

        if self._channel_rows:
            control.selectItem(new_index)
        self._last_selected = new_index

        self._update_filter_header()
        self._load_programmes()
        self._relayout()
        self._render_panel()
        # The panel's rows follow the column's channel, unless the panel has
        # focus: then the row the user is on stays selected.
        panel_index = self._channel_index_of(panel_key, new_index) if self._zone == 'panel' else new_index
        self._refresh_channel_panel(keep_index=panel_index)

    def _channel_index_of(self, key, fallback):
        """Index in _channel_rows of the (provider_id, channel_key) `key`,
        else `fallback`."""
        if key is not None:
            for index, row in enumerate(self._channel_rows):
                if (row['provider_id'], row['channel_key']) == key:
                    return index
        return fallback

    def _stop_window_work(self):
        """BaseWindow hook, under _lock: a tick or notification already
        waiting on the lock sees _closed and touches no control."""
        if getattr(self, '_watcher', None) is not None:
            self._watcher.stop()
        if getattr(self, '_request_token', None) is not None:
            self.request_router.remove(self._request_token)
            self._request_token = None
        if getattr(self, '_now_tick_timer', None) is not None:
            self._now_tick_timer.cancel()
            self._now_tick_timer = None

    def onAction(self, action):
        action_id = action.getId()
        if action_id in (xbmcgui.ACTION_NAV_BACK, xbmcgui.ACTION_PREVIOUS_MENU):
            self._handle_back()
            return
        if action_id == xbmcgui.ACTION_MOVE_LEFT:
            self._handle_left()
            return
        if action_id == xbmcgui.ACTION_MOVE_RIGHT:
            self._handle_right()
            return
        if action_id in (xbmcgui.ACTION_MOVE_UP, xbmcgui.ACTION_MOVE_DOWN):
            if self._zone == 'panel':
                # The skin moves focus between the header and the rows;
                # the hints follow it.
                self._update_hints()
            elif self._zone != 'rail':
                self._handle_vertical_move()
            return
        if action_id in (_ACTION_PAGE_UP, _ACTION_PAGE_DOWN):
            if self._zone not in ('rail', 'panel'):
                self._handle_vertical_move()
            return
        if action_id == _ACTION_NEXT_ITEM:
            self._skip_viewport(guide.SKIP_HOURS)
            return
        if action_id == _ACTION_PREV_ITEM:
            self._skip_viewport(-guide.SKIP_HOURS)
            return
        if action_id == _ACTION_REMOTE_0:
            self._jump_to_now()
            return
        if action_id == _ACTION_SHOW_INFO:
            self._handle_info()
            return
        if action_id == _ACTION_LONG_PRESS_OK:
            self._toggle_favourite()
            return

    def _handle_left(self):
        if self._zone == 'grid':
            self._move_cursor_horizontal(-1)
            return
        next_zone = guide.zone_transition(self._zone, 'left')
        if next_zone == self._zone:
            return
        with self._lock:
            if next_zone == 'panel':
                self._show_channel_rows()
            self._zone = next_zone
        self._apply_zone()

    def _handle_back(self):
        target = guide.back_target(self._zone, self._panel_mode)
        if target == 'groups':
            self._open_groups_list()
            return
        if target == 'channels':
            with self._lock:
                self._show_channel_rows()
            self._apply_zone()
            return
        self.close()

    def _handle_right(self):
        if self._zone == 'grid':
            self._move_cursor_horizontal(1)
            return
        if self._zone == 'rail':
            self._rail_focus_id = self.getFocusId()
        if self._zone == 'panel':
            if self._panel_mode == guide.PANEL_GROUPS:
                self._pick_groups_row()
            elif self.getFocusId() == PANEL_HEADER_ID:
                self._zone = 'column'
                self._apply_zone()
            else:
                self._select_channel_from_panel()
            return
        next_zone = guide.zone_transition(self._zone, 'right')
        with self._lock:
            self._zone = next_zone
            self._apply_zone()
            if next_zone == 'grid':
                self._relayout()

    def _play_selected_channel(self):
        channel_row = self._channel_row_at(self.getControl(CHANNEL_LIST_ID).getSelectedPosition())
        if channel_row is None:
            return
        snapshot = playback.load_snapshot(self.conn, channel_row['provider_id'], channel_row['channel_key'])
        if snapshot is None:
            return
        self._play_snapshot(snapshot)

    def _play_snapshot(self, snapshot):
        """Guide's OK: watch `snapshot`'s Channel in the Playback window
        over this view, until Back."""
        self._enter_modal()
        try:
            self.playback_cls.open(conn=self.conn, snapshot=snapshot)
        finally:
            refreshed = self._exit_modal()
        if not refreshed:
            self._relayout()
        self._apply_zone()

    def _open_catchup(self):
        self._enter_modal()
        try:
            browser = self.catchup_cls.open(conn=self.conn)
        finally:
            self._exit_modal()
        if getattr(browser, 'destination', None) == DESTINATION_FAVOURITES:
            self._show_from_rail(RAIL_FAVOURITES_ID, favourites=True)
            return
        self._apply_zone()

    def _show_from_rail(self, rail_id, favourites):
        """Rail OK on Guide or Favourites: focus moves to the Channel
        column; Favourites applies the Favourites filter, and Guide goes
        from Favourites back to the last list that was not Favourites (else
        the first group); any other filter is kept."""
        self._rail_focus_id = rail_id
        self._zone = 'column'
        if favourites == self._favourites:
            self._apply_zone()
            return
        self._apply_filter(last_list.FAVOURITES if favourites else last_list.browse(self.conn))

    def _open_settings(self):
        self._enter_modal()
        try:
            xbmcaddon.Addon().openSettings()
        finally:
            refreshed = self._exit_modal()
        if not refreshed:
            self._relayout()
        self._apply_zone()

    def onClick(self, control_id):
        if control_id in (RAIL_LIVETV_ID, RAIL_FAVOURITES_ID):
            self._show_from_rail(control_id, favourites=control_id == RAIL_FAVOURITES_ID)
            return
        if control_id == RAIL_CATCHUP_ID:
            self._rail_focus_id = control_id
            self._open_catchup()
            return
        if control_id == RAIL_SETTINGS_ID:
            self._rail_focus_id = control_id
            self._open_settings()
            return
        if control_id == PANEL_HEADER_ID:
            self._open_groups_list()
            return
        if control_id == PANEL_CHANNELS_ID:
            if self._select_channel_from_panel():
                self._play_selected_channel()
            return
        if control_id == PANEL_LIST_ID:
            row = self._selected_panel_row()
            if row is None:
                return
            if row['kind'] == 'provider':
                with self._lock:
                    selected = self.getControl(PANEL_LIST_ID).getSelectedPosition()
                    if row['provider_id'] in self._collapsed:
                        self._collapsed.discard(row['provider_id'])
                    else:
                        self._collapsed.add(row['provider_id'])
                    self._render_panel(keep_index=selected)
                self.setFocusId(PANEL_LIST_ID)
                return
            self._pick_groups_row()
            return
        if control_id != CHANNEL_LIST_ID:
            return
        if self._zone == 'column':
            self._play_selected_channel()
            return
        with self._lock:
            found = self._focused_grid_cell()
            live_filler = found is None and self._focused_filler_covers_now()
        if live_filler:
            # TiviMate starts the channel from a "No information" cell that
            # covers now (channels with no EPG have nothing else to press in
            # the grid). A past or future one has nothing to play: no-op.
            self._play_selected_channel()
            return
        if found is None:
            return
        channel_index, cell = found
        self._open_programme_info(channel_index, cell)

    def _focused_filler_covers_now(self):
        """True when the focused grid row's cursor cell is a "No information"
        filler whose span includes now. Caller holds _lock."""
        cell = self._find_cell(self._focused_row_index(), self._cursor_time)
        if cell is None or not cell.get('filler'):
            return False
        return cell['start'] <= datetime.utcnow() < cell['end']

    def _open_programme_info(self, channel_index, programme):
        """Open the shared Programme info dialog for `programme` (a cell or
        a plain channel-programme dict, both carrying start/end/title/
        description) and dispatch to playback per the dialog's result."""
        channel_row = self._channel_row_at(channel_index)
        if channel_row is None:
            return
        window_days = self._window_days_for_channel(channel_index)
        now = datetime.utcnow()
        state = catchup.cell_state(programme['start'], programme['end'], window_days, now)
        self._enter_modal()
        try:
            dialog = self.dialog_cls.open(
                title=programme['title'],
                times=osd.format_times(programme['start'], programme['end'], self._tz),
                description=programme.get('description') or '',
                actions=catchup.actions_for(state, start_over_ok=bool(window_days)),
            )
            result = dialog.result
            if result in ('watch_live', 'start_over', 'play_catchup'):
                snapshot = playback.load_snapshot(
                    self.conn, channel_row['provider_id'], channel_row['channel_key']
                )
                if snapshot is not None:
                    if result == 'watch_live':
                        self.playback_cls.open(conn=self.conn, snapshot=snapshot)
                    else:
                        self.playback_cls.open(
                            conn=self.conn, snapshot=snapshot,
                            catchup={
                                'start': _epoch(programme['start']),
                                'end': _epoch(programme['end']),
                                'now': _epoch(now),
                                'catchup_id': self._catchup_id_for_cell(channel_index, programme),
                                'title': programme['title'],
                                'start_dt': programme['start'],
                                'end_dt': programme['end'],
                            },
                        )
        finally:
            refreshed = self._exit_modal()
        if not refreshed:
            self._relayout()
        self._apply_zone()

    def _handle_info(self):
        if self._zone == 'column':
            channel_index = self.getControl(CHANNEL_LIST_ID).getSelectedPosition()
            now = datetime.utcnow()
            programme = next(
                (p for p in self._channel_programmes(channel_index) if p['start'] <= now < p['end']), None
            )
            if programme is None:
                return
            self._open_programme_info(channel_index, programme)
            return
        if self._zone == 'grid':
            with self._lock:
                found = self._focused_grid_cell()
            if found is None:
                return
            channel_index, cell = found
            self._open_programme_info(channel_index, cell)

    def _focused_grid_cell(self):
        """(channel_index, cell) for the focused grid row's cursor cell, or
        None when there is no row, no cell, or the cell is a filler."""
        focused_row = self._focused_row_index()
        cell = self._find_cell(focused_row, self._cursor_time)
        if cell is None or cell.get('filler'):
            return None
        return self._top_row + focused_row, cell

    def _toggle_favourite(self):
        if self._zone not in ('column', 'grid'):
            return
        with self._lock:
            selected = self.getControl(CHANNEL_LIST_ID).getSelectedPosition()
            row = self._channel_row_at(selected)
            if row is None:
                return
            channels.set_favourite(self.conn, row['provider_id'], row['channel_key'], not row['favourite'])
            self._channel_rows = self._query_rows()
            self._populate_channel_list()
            new_index = min(selected, len(self._channel_rows) - 1) if self._channel_rows else 0
            if self._channel_rows:
                self.getControl(CHANNEL_LIST_ID).selectItem(new_index)
            self._last_selected = new_index
            max_top = max(0, len(self._channel_rows) - _VISIBLE_ROWS)
            self._top_row = max(0, min(self._top_row, max_top))
            self._load_programmes()
            self._relayout()
            self._refresh_channel_panel(keep_index=new_index)
        self._apply_zone()

    def _channel_row_at(self, index):
        """The Channel row at `index`, or None when out of range (Kodi gives
        -1 for an empty list). Reads _channel_rows once, so a list swapped
        by the Monitor thread mid-call cannot raise IndexError."""
        rows = self._channel_rows
        if 0 <= index < len(rows):
            return rows[index]
        return None

    def _window_days_for_channel(self, channel_index):
        row = self._channel_row_at(channel_index)
        if row is not None:
            days = row.get('catchup_days')
            if not days:
                # No Effective Catch-up Window whatever the URL says: don't
                # read catchup_supported (issue #103).
                return None
            return catchup.effective_window_days(
                days, None, url_supported=row.get('catchup_supported', True),
            )
        return None

    def _catchup_id_for_cell(self, channel_index, cell):
        for programme in self._channel_programmes(channel_index):
            if programme['start'] == cell['start'] and programme['end'] == cell['end']:
                return programme.get('catchup_id')
        return None

    # -- setup -----------------------------------------------------------

    def _set_filter_state(self, state):
        self._group_id = state['group_id']
        self._favourites = state['favourites']
        self._provider_id = state['provider_id']

    def _query_rows(self):
        return channels.list_channels(
            self.conn, group_id=self._group_id, favourites=self._favourites,
            provider_id=self._provider_id,
        )

    def _update_filter_header(self, groups=None, provider_rows=None):
        """`groups`/`provider_rows` are optional: _first_init passes the ones
        it already fetched, every other caller queries them (issue #103)."""
        addon = xbmcaddon.Addon()
        if groups is None:
            groups = channels.list_groups(self.conn)
        if provider_rows is None:
            provider_rows = providers.list_providers(self.conn)
        label = guide.filter_label(
            self._group_id, self._favourites, groups,
            addon.getLocalizedString(_STR_ALL_CHANNELS), addon.getLocalizedString(_STR_FAVOURITES),
            provider_id=self._provider_id, providers=provider_rows,
        )
        self.setProperty('guide_filter', label)
        self.setProperty('rail_selected', 'favourites' if self._favourites else 'livetv')

    def _selected_panel_row(self):
        position = self.getControl(PANEL_LIST_ID).getSelectedPosition()
        if 0 <= position < len(self._panel_rows):
            return self._panel_rows[position]
        return None

    def _render_panel(self, keep_index=None, groups=None, provider_rows=None):
        """`groups`/`provider_rows` are optional: _first_init passes the ones
        it already fetched, every other caller queries them (issue #103)."""
        addon = xbmcaddon.Addon()
        if provider_rows is None:
            provider_rows = providers.list_providers(self.conn)
        if groups is None:
            groups = channels.list_groups(self.conn)
        self._panel_rows = guide.panel_rows(
            provider_rows, groups, self._collapsed,
            addon.getLocalizedString(_STR_ALL_CHANNELS), addon.getLocalizedString(_STR_FAVOURITES),
        )
        selected_index = guide.panel_selected_index(
            self._panel_rows, self._provider_id, self._group_id, self._favourites,
        )
        control = self.getControl(PANEL_LIST_ID)
        control.reset()
        items = []
        for row in self._panel_rows:
            item = xbmcgui.ListItem(label=row['label'])
            item.setProperty('kind', row['kind'])
            item.setProperty('collapsed', '1' if row['collapsed'] else '0')
            item.setProperty('active', '1' if guide.picked_filter(row) == {
                'provider_id': self._provider_id, 'group_id': self._group_id, 'favourites': self._favourites,
            } else '0')
            items.append(item)
        control.addItems(items)
        if items:
            index = selected_index if keep_index is None else max(0, min(keep_index, len(items) - 1))
            control.selectItem(index)

    def _render_channel_panel(self, keep_index=None):
        """Fill the Channel panel's channel rows from _channel_rows (the
        Channel column's rows, same order) and select `keep_index`."""
        playing_key = autoplay.last_channel_key_pair(self.conn)
        rows = guide.channel_panel_rows(self._channel_rows, playing_key)
        control = self.getControl(PANEL_CHANNELS_ID)
        control.reset()
        items = []
        for row in rows:
            # offscreen + one setProperties call: about half the cost per
            # item, which matters with tens of thousands of channels.
            item = xbmcgui.ListItem(label=row['name'], offscreen=True)
            item.setProperties({
                'number': str(row['number']),
                'logo': row['logo'],
                'initials': row['initials'],
                'playing': '1' if row['playing'] else '0',
            })
            items.append(item)
        control.addItems(items)
        if items:
            index = 0 if keep_index is None else max(0, min(keep_index, len(items) - 1))
            control.selectItem(index)
        self._panel_channels_dirty = False
        self._panel_playing_key = playing_key

    def _refresh_channel_panel(self, keep_index=None):
        """_channel_rows changed: the panel's copies are stale, so rebuild
        them now if they are showing, else on the next show (issue #103)."""
        self._panel_channels_dirty = True
        if self._panel_mode == guide.PANEL_CHANNELS:
            self._ensure_channel_panel(keep_index=keep_index)

    def _ensure_channel_panel(self, keep_index=None):
        """Build the panel's rows if they are stale (their first show,
        _channel_rows changed since, or the playing channel changed since
        they were built), else just select `keep_index`."""
        if self._panel_channels_dirty or \
                autoplay.last_channel_key_pair(self.conn) != self._panel_playing_key:
            self._render_channel_panel(keep_index=keep_index)
            return
        control = self.getControl(PANEL_CHANNELS_ID)
        if keep_index is not None and control.size():
            control.selectItem(max(0, min(keep_index, control.size() - 1)))

    def _set_panel_mode(self, mode):
        self._panel_mode = mode
        self.setProperty('panel_mode', mode)

    def _show_channel_rows(self):
        """Switch the panel to its channel rows, built if stale, with the
        Channel column's selected channel selected. Caller holds _lock."""
        self._set_panel_mode(guide.PANEL_CHANNELS)
        self._ensure_channel_panel(self.getControl(CHANNEL_LIST_ID).getSelectedPosition())

    def _open_groups_list(self):
        """Show the Groups list in the panel, the active filter's row
        selected, and focus it: OK on the header, or Back from the Channel
        column or the grid."""
        with self._lock:
            was_grid = self._zone == 'grid'
            self._zone = 'panel'
            self._set_panel_mode(guide.PANEL_GROUPS)
            self._render_panel()
            if was_grid:
                self._relayout()  # drop the cursor cell
        self._apply_zone()

    def _pick_groups_row(self):
        """OK or Right on a Groups list row: a filter row applies its filter;
        both a filter row and a Provider header return to the channel rows."""
        row = self._selected_panel_row()
        if row is None:
            return
        if row['kind'] == 'provider':
            with self._lock:
                self._show_channel_rows()
            self._apply_zone()
            return
        self._apply_filter(guide.picked_filter(row))

    def _select_channel_from_panel(self):
        """Move the Channel column to the panel's selected channel and focus
        the column. False when the panel has no channel rows."""
        with self._lock:
            index = self.getControl(PANEL_CHANNELS_ID).getSelectedPosition()
            found = self._channel_row_at(index) is not None
            self._zone = 'column'
            if found:
                self.getControl(CHANNEL_LIST_ID).selectItem(index)
                self._handle_vertical_move()
        self._apply_zone()
        return found

    def _apply_filter(self, filter_state, zone=None):
        """Apply filter state X: the one path for changing what the Guide
        shows. `filter_state` is {'provider_id', 'group_id', 'favourites'}
        (as guide.picked_filter returns). Requeries the Channel column,
        resets it to its first row, reloads programmes, updates the header
        and the strip, re-lists the Groups list's active marker and leaves
        the Channel panel on its channel rows. Focus goes to `zone` when
        given ('column', 'panel', ...), else stays in the current zone."""
        with self._lock:
            self._set_filter_state(filter_state)
            last_list.save(self.conn, filter_state)
            self._channel_rows = self._query_rows()
            self._populate_channel_list()
            self._top_row = 0
            self._last_selected = 0
            self._update_filter_header()
            self._load_programmes()
            self._relayout()
            selected_panel = self.getControl(PANEL_LIST_ID).getSelectedPosition()
            self._render_panel(keep_index=selected_panel)
            self._set_panel_mode(guide.PANEL_CHANNELS)
            self._refresh_channel_panel(keep_index=0)
            if zone is not None:
                self._zone = zone
        self._apply_zone()

    def _populate_channel_list(self):
        control = self.getControl(CHANNEL_LIST_ID)
        control.reset()
        playing_key = autoplay.last_channel_key_pair(self.conn)
        items = []
        for index, row in enumerate(self._channel_rows):
            item = xbmcgui.ListItem(label=row['name'], offscreen=True)
            window_days = self._window_days_for_channel(index)
            # Kept on the row so the Channel panel reuses it, not recomputes
            # it (issue #103).
            initials = guide.channel_initials(row['name'])
            row['initials'] = initials
            item.setProperties({
                'number': str(row['number']),
                'logo': row.get('logo_url') or '',
                'initials': initials,
                'catchup': '1' if window_days else '0',
                'playing': '1' if (row['provider_id'], row['channel_key']) == playing_key else '0',
                'favourite': '1' if row['favourite'] else '0',
            })
            items.append(item)
        control.addItems(items)
        if items:
            control.selectItem(0)
        self._last_selected = control.getSelectedPosition()

    def _build_pool(self):
        self._pool = []
        self._progress_pool = []
        added = []
        for _row in range(_VISIBLE_ROWS):
            row_pool = []
            row_progress = []
            for _col in range(_POOL_COLS):
                image = xbmcgui.ControlImage(0, 0, 1, _ROW_HEIGHT - _CELL_GAP, self._tex_cell)
                image.setColorDiffuse(_CELL_COLOR)
                progress = xbmcgui.ControlImage(0, 0, 1, _PROGRESS_HEIGHT, self._tex_cell)
                progress.setColorDiffuse(_PROGRESS_COLOR)
                label = xbmcgui.ControlLabel(0, 0, 1, _TITLE_HEIGHT, '', font='font12')
                desc_label = xbmcgui.ControlLabel(0, 0, 1, _TIME_HEIGHT, '', font='font10')
                added.append(image)
                added.append(progress)
                added.append(label)
                added.append(desc_label)
                row_pool.append((image, label, desc_label))
                row_progress.append(progress)
            self._pool.append(row_pool)
            self._progress_pool.append(row_progress)
        self.addControls(added)
        for row_pool, row_progress in zip(self._pool, self._progress_pool):
            for image, label, desc_label in row_pool:
                image.setVisible(False)
                label.setVisible(False)
                desc_label.setVisible(False)
            for progress in row_progress:
                progress.setVisible(False)

    def _create_now_line(self):
        # Created last so draw order (which follows control creation
        # order for Python-created controls) puts it above every cell.
        addon_path = xbmcaddon.Addon().getAddonInfo('path')
        self.now_line = xbmcgui.ControlImage(
            0, _GRID_Y, 2, _VISIBLE_ROWS * _ROW_HEIGHT,
            _abs_path(addon_path, _NOW_LINE_RELPATH))
        self.addControl(self.now_line)
        self.now_line.setColorDiffuse(_NOW_LINE_COLOR)
        self._update_now_line()

    def _now_line_x(self, now):
        """Screen x of the now-line, or None when now is outside the
        viewport. Same time->x mapping as the cells and header labels."""
        if not (self._viewport_start <= now <= guide.viewport_end(self._viewport_start)):
            return None
        return _GRID_X + int(round(guide.time_x(now, self._viewport_start, _GRID_WIDTH)))

    @staticmethod
    def _now_badge_x(line_x):
        # Kept inside the timeline so it never covers the day label in the
        # column left of it.
        return guide.now_badge_x(line_x, _GRID_X, _GRID_X + _GRID_WIDTH, _NOW_BADGE_WIDTH)

    def _update_now_line(self):
        x = self._now_line_x(datetime.utcnow())
        visible = x is not None
        self.now_line.setVisible(visible)
        if visible:
            self.now_line.setPosition(x, _GRID_Y)
            badge_x = self._now_badge_x(x)
            self.getControl(_NOW_BADGE_IMAGE_ID).setPosition(badge_x, _NOW_BADGE_Y)
            self.getControl(_NOW_BADGE_LABEL_ID).setPosition(badge_x, _NOW_BADGE_Y)

    def _update_header(self):
        now = datetime.utcnow()
        slot = guide.header_now_slot(self._viewport_start, now)
        badge_x = self._now_badge_x(self._now_line_x(now)) if slot is not None else None
        header_x = _COLUMN_X
        band = self.getControl(_HEADER_BAND_ID)
        band.setPosition(header_x, _HEADER_Y)
        band.setWidth(_GRID_X + _GRID_WIDTH - header_x)
        date_label = self.getControl(_HEADER_DATE_LABEL_ID)
        date_label.setPosition(header_x + _HEADER_DATE_INSET, _HEADER_Y)
        date_label.setWidth(_GRID_X - header_x - _HEADER_DATE_INSET)
        label_xs = guide.header_label_xs(
            self._viewport_start, _GRID_X, _GRID_WIDTH,
            slots=_HEADER_SLOTS, slot_minutes=_SLOT_MINUTES, padding=_HEADER_LABEL_PADDING)
        for i in range(_HEADER_SLOTS):
            t = self._viewport_start + timedelta(minutes=i * _SLOT_MINUTES)
            local_t = guide.utc_to_local(t, self._tz)
            self.setProperty('guide_header%d' % i, local_t.strftime('%H:%M'))
            for control_id in (_HEADER_LABEL_IDS[i], _HEADER_NOW_LABEL_IDS[i]):
                self.getControl(control_id).setPosition(label_xs[i], _HEADER_Y)
            # TiviMate hides the time label the now badge sits on rather
            # than leaving it half-covered. The slot holding now shows the
            # white (font12) label, the others the grey one.
            text_width = _HEADER_NOW_LABEL_TEXT_WIDTH if i == slot else _HEADER_LABEL_TEXT_WIDTH
            hidden = badge_x is not None and guide.badge_covers_label(
                label_xs[i] + _HEADER_LABEL_TEXT_INSET, text_width,
                badge_x, _NOW_BADGE_WIDTH)
            self.setProperty('guide_header%d_hidden' % i, 'true' if hidden else '')
        self.setProperty('guide_header_now', str(slot) if slot is not None else '')
        self.setProperty(
            'guide_now_label', guide.utc_to_local(now, self._tz).strftime('%H:%M') if slot is not None else ''
        )

    def _arm_now_tick(self):
        if self._now_tick_timer is not None:
            self._now_tick_timer.cancel()
        if not self._closed:
            self._now_tick_timer = self.scheduler(_NOW_TICK_SECONDS, self._on_now_tick)

    def _on_now_tick(self):
        with self._lock:
            if self._closed:
                return
            if self._modal_depth > 0:
                return
            self._refresh_now_marker()
            self._arm_now_tick()

    def _refresh_now_marker(self):
        self._update_now_line()
        self._update_header()
        now = datetime.utcnow()
        for row, cells in enumerate(self._row_cells):
            row_progress = self._progress_pool[row]
            y = _GRID_Y + row * _ROW_HEIGHT
            for cell in cells:
                progress_image = row_progress[cell['pool_index']]
                fraction = guide.cell_progress(cell, now, self._viewport_start,
                                                guide.viewport_end(self._viewport_start))
                if fraction is None:
                    progress_image.setVisible(False)
                else:
                    self._set_cell_progress(progress_image, dict(cell, progress=fraction), y)
                    progress_image.setVisible(True)

    def _update_strip(self):
        addon = xbmcaddon.Addon()
        now = datetime.utcnow()
        selected = self.getControl(CHANNEL_LIST_ID).getSelectedPosition()
        row = self._channel_row_at(selected)

        if row is not None:
            if self._zone == 'grid':
                at_time = self._cursor_time
            elif self._viewport_start <= now < guide.viewport_end(self._viewport_start):
                at_time = now
            else:
                at_time = self._cursor_time
            programmes = self._channel_programmes(selected)
            window_days = self._window_days_for_channel(selected)
            hd = guide.is_hd_name(row['name'])
        else:
            at_time = now
            programmes = []
            window_days = None
            hd = False

        values = guide.strip_values(programmes, at_time, now, self._no_info_title, tz=self._tz)

        # LIVE and Catch-up are mutually exclusive, driven by the
        # programme's own state (not just the channel's entitlement).
        programme = next(
            (p for p in programmes if p['start'] <= at_time < p['end']), None
        )
        if programme is not None:
            state = catchup.cell_state(programme['start'], programme['end'], window_days, now)
        else:
            state = None

        channel_logo = (row.get('logo_url') or '') if row else ''
        self.setProperty('strip_channel_logo', channel_logo)
        # Programme image only: the skin draws the channel logo itself,
        # centred and never stretched, when there is none.
        self.setProperty('strip_image', values['icon'])
        self.setProperty('strip_channel_name', row['name'] if row else '')
        self.setProperty('strip_channel_number', str(row['number']) if row else '')
        self.setProperty('strip_title', values['title'])
        self.setProperty('strip_times', values['times'])
        self.setProperty('strip_progress', str(values['progress']))
        remaining = _format_remaining(addon, values['remaining']) if values['remaining'] else ''
        self.setProperty('strip_remaining', remaining)
        self.setProperty('strip_description', values['description'])
        has_programme = values['has_programme']
        self.setProperty('strip_live', '1' if state == 'live' else '')
        self.setProperty('strip_hd', '1' if has_programme and hd else '')
        self.setProperty('strip_catchup', '1' if state == 'past_playable' else '')
        self.setProperty(
            'strip_date',
            guide.date_label(at_time, now, addon.getLocalizedString(_STR_TODAY), tz=self._tz),
        )
        self.getControl(_STRIP_PROGRESS_FILL_ID).setWidth(
            int(_STRIP_PROGRESS_WIDTH * values['progress'] / 100.0)
        )

    # -- data --------------------------------------------------------------

    def _load_programmes(self):
        """Drop cached programmes and (re)load them for the rows around the
        screen. Only a block of rows is loaded at a time (_ensure_programmes),
        so opening or re-filtering the Guide costs the same for 50 or 50,000
        channels; rows further away load when the column scrolls to them."""
        # Load a wider window than the visible viewport (one extra
        # viewport-width either side) so Left/Right can find the adjacent
        # programme that triggers a viewport jump even when it starts
        # before, or ends after, what's currently on screen.
        buffer = timedelta(hours=guide.VISIBLE_HOURS)
        self._programme_window = (
            guide.format_iso(self._viewport_start - buffer),
            guide.format_iso(guide.viewport_end(self._viewport_start) + buffer),
            guide.format_iso(guide.viewport_end(self._viewport_start)),
        )
        self._programmes_by_channel = {}
        self._next_by_channel = {}
        self._ensure_programmes(self._top_row)

    def _ensure_programmes(self, channel_index):
        """Load programmes for the block of rows around `channel_index`
        (and the rows on screen) whose channels are not cached yet."""
        if not hasattr(self, '_programme_window'):
            return
        first = max(0, min(channel_index, self._top_row) - _PROGRAMME_BLOCK_PAD)
        last = max(channel_index, self._top_row + _VISIBLE_ROWS) + _PROGRAMME_BLOCK_PAD
        channel_ids = [
            row['id'] for row in self._channel_rows[first:last]
            if row['id'] not in self._programmes_by_channel
        ]
        if not channel_ids:
            return
        window_start, window_end, viewport_end = self._programme_window
        raw = channels.list_programmes(self.conn, channel_ids, window_start, window_end)
        for channel_id, rows in raw.items():
            self._programmes_by_channel[channel_id] = [
                {
                    'start': guide.parse_iso(row['start']),
                    'end': guide.parse_iso(row['end']),
                    'title': row['title'] or '',
                    'description': row['description'],
                    'catchup_id': row.get('catchup_id'),
                    'icon': row.get('icon'),
                }
                for row in rows
            ]

        next_starts = channels.next_programme_starts(self.conn, channel_ids, viewport_end)
        for channel_id, entry in next_starts.items():
            self._next_by_channel[channel_id] = (
                {'start': guide.parse_iso(entry['start']), 'title': entry['title']}
                if entry is not None else None
            )

    def _channel_programmes(self, channel_index):
        row = self._channel_row_at(channel_index)
        if row is None:
            return []
        if row['id'] not in self._programmes_by_channel:
            self._ensure_programmes(channel_index)
        return self._programmes_by_channel.get(row['id'], [])

    def _next_programme(self, channel_index):
        row = self._channel_row_at(channel_index)
        if row is None:
            return None
        if row['id'] not in self._next_by_channel:
            self._ensure_programmes(channel_index)
        return self._next_by_channel.get(row['id'])

    # -- layout ------------------------------------------------------------

    def _focused_row_index(self):
        return self.getControl(CHANNEL_LIST_ID).getSelectedPosition() - self._top_row

    def _relayout(self):
        """Hide -> update -> show: rebuild every visible row's cells from
        the pool so no frame exposes stale text. Always instant -- no
        animation is attached (the native channel list at id 500 handles
        its own scroll)."""
        with self._lock:
            for row_pool, row_progress in zip(self._pool, self._progress_pool):
                for image, label, desc_label in row_pool:
                    image.setVisible(False)
                    label.setVisible(False)
                    desc_label.setVisible(False)
                for progress in row_progress:
                    progress.setVisible(False)

            selected = self.getControl(CHANNEL_LIST_ID).getSelectedPosition()
            self._top_row = guide.compute_top_row(self._top_row, selected, visible_rows=_VISIBLE_ROWS)
            focused_row = selected - self._top_row
            now = datetime.utcnow()

            self._update_header()
            self._row_cells = []
            to_show = []
            to_show_progress = []

            for row in range(_VISIBLE_ROWS):
                channel_index = self._top_row + row
                cells = []
                # An empty list's selected position is -1, so the
                # index must be range-checked on both sides (rows[-1] on []
                # raised IndexError here).
                channel_row = self._channel_row_at(channel_index)
                if channel_row is not None:
                    programmes = self._channel_programmes(channel_index)
                    layout_cells = guide.cell_layout(
                        programmes, self._viewport_start, _GRID_WIDTH, self._no_info_title, now=now,
                    )
                    if len(layout_cells) == 1 and layout_cells[0]['filler']:
                        next_programme = self._next_programme(channel_index)
                        if next_programme is not None:
                            hint = guide.next_programme_hint(
                                [next_programme], guide.viewport_end(self._viewport_start), now,
                                self._today_label, tz=self._tz,
                            )
                            if hint is not None:
                                layout_cells[0]['title'] = self._no_event_title
                                layout_cells[0]['secondary'] = l10n.format_localized(self._next_template, hint)
                    window_days = self._window_days_for_channel(channel_index)
                    y = _GRID_Y + row * _ROW_HEIGHT
                    row_pool = self._pool[row]
                    row_progress = self._progress_pool[row]
                    cursor_cell = guide.resolve_cursor(layout_cells, self._cursor_time) \
                        if row == focused_row and self._zone == 'grid' else None
                    for col, cell in enumerate(layout_cells):
                        if col >= _POOL_COLS:
                            log.log(
                                "guide: pool exhausted for row %d (>%d programmes visible)"
                                % (row, _POOL_COLS), xbmc.LOGWARNING,
                            )
                            break
                        is_cursor = cell is cursor_cell
                        state = self._state_for_cell(cell, window_days, now)
                        image, label, desc_label = row_pool[col]
                        cell_visible = self._set_cell((image, label, desc_label), cell, y, is_cursor, state)
                        if cell_visible:
                            to_show.append((image, label, desc_label))
                        progress_image = row_progress[col]
                        # Coloured even while hidden: the now tick may show
                        # it later without a relayout.
                        progress_image.setColorDiffuse(_CURSOR_PROGRESS_COLOR if is_cursor else _PROGRESS_COLOR)
                        if cell['progress'] is not None:
                            progress_visible = self._set_cell_progress(progress_image, cell, y)
                            if cell_visible and progress_visible:
                                to_show_progress.append(progress_image)
                        cells.append(dict(cell, pool_index=col))
                self._row_cells.append(cells)

            for image, label, desc_label in to_show:
                image.setVisible(True)
                label.setVisible(True)
                desc_label.setVisible(True)
            for progress_image in to_show_progress:
                progress_image.setVisible(True)
            self._update_now_line()
            self._update_strip()

    def _cell_secondary(self, cell):
        return cell.get('secondary') or guide.cell_time_range(cell, self._tz)

    def _state_for_cell(self, cell, window_days, now):
        if cell['filler']:
            return 'filler'
        return catchup.cell_state(cell['start'], cell['end'], window_days, now)

    def _cell_title(self, cell, state):
        return cell['title']

    def _label_color_for(self, cell, state, is_cursor):
        if is_cursor:
            return _CURSOR_TEXT_COLOR
        if state == 'past_unplayable':
            return _PAST_TEXT_COLOR
        return _TEXT_COLOR

    def _desc_color_for(self, cell, state, is_cursor):
        if is_cursor:
            return _DESC_CURSOR_TEXT_COLOR
        if state == 'past_unplayable':
            return _DESC_PAST_TEXT_COLOR
        return _DESC_TEXT_COLOR

    def _set_cell(self, pool_entry, cell, y, is_cursor, state):
        image, label, desc_label = pool_entry
        text_color = self._label_color_for(cell, state, is_cursor)
        desc_color = self._desc_color_for(cell, state, is_cursor)
        cell_color = _CURSOR_CELL_COLOR if is_cursor else _CELL_COLOR
        x = cell['x'] + _GRID_X
        width = max(1, cell['width'] - _CELL_GAP)
        image.setPosition(x, y)
        image.setWidth(width)
        image.setHeight(_ROW_HEIGHT - _CELL_GAP)
        image.setColorDiffuse(cell_color)
        label_x = x + _CELL_TEXT_X
        label_width = max(1, width - 2 * _CELL_TEXT_X)
        label.setPosition(label_x, y + _TITLE_Y)
        label.setWidth(label_width)
        label.setHeight(_TITLE_HEIGHT)
        label.setLabel(_colored(self._cell_title(cell, state), text_color))
        desc_label.setPosition(label_x, y + _TIME_Y)
        desc_label.setWidth(label_width)
        desc_label.setHeight(_TIME_HEIGHT)
        time_range = self._cell_secondary(cell)
        desc_label.setLabel(_colored(time_range, desc_color) if time_range else '')
        return True

    def _set_cell_progress(self, progress_image, cell, y):
        width = max(1, int((cell['width'] - _CELL_GAP) * cell['progress']))
        x = cell['x'] + _GRID_X
        progress_image.setPosition(x, y + _ROW_HEIGHT - _CELL_GAP - _PROGRESS_HEIGHT)
        progress_image.setWidth(width)
        return True

    # -- cursor --------------------------------------------------------

    def _find_cell(self, row, t):
        if row < 0 or row >= len(self._row_cells):
            return None
        for cell in self._row_cells[row]:
            if cell['start'] <= t < cell['end']:
                return cell
        return None

    def _clamp_bounds(self, now):
        floor = guide.round_down_30_local(now - timedelta(days=guide.RETENTION_DAYS), self._tz)
        ceiling = guide.round_down_30_local(now + timedelta(days=guide.HORIZON_DAYS), self._tz) \
            - timedelta(hours=guide.VISIBLE_HOURS)
        return floor, ceiling

    @_locked
    def _move_cursor_horizontal(self, direction):
        focused_row = self._focused_row_index()
        row_cells = self._row_cells[focused_row] if 0 <= focused_row < len(self._row_cells) else []
        current_cell = self._find_cell(focused_row, self._cursor_time)
        if current_cell is None:
            self._relayout()
            return
        neighbour_index = row_cells.index(current_cell) + direction
        if 0 <= neighbour_index < len(row_cells):
            neighbour = row_cells[neighbour_index]
            old_time = self._cursor_time
            new_time = max(neighbour['start'], self._viewport_start)
            self._cursor_time = new_time
            if not self._swap_cursor_cell(focused_row, old_time, new_time):
                self._relayout()
            else:
                self._update_strip()
            return

        # The cursor cell touches the viewport's edge in this direction:
        # scroll by one 30-minute slot instead (a clamped no-op at the
        # floor/ceiling returns without touching data or relaying out).
        floor, ceiling = self._clamp_bounds(datetime.utcnow())
        new_viewport_start = guide.scroll_viewport(self._viewport_start, direction, floor, ceiling)
        if new_viewport_start == self._viewport_start:
            return
        old_viewport_end = guide.viewport_end(self._viewport_start)
        self._viewport_start = new_viewport_start
        self._load_programmes()
        channel_index = self._top_row + focused_row
        row_programmes = self._channel_programmes(channel_index)
        new_cells = guide.cell_layout(row_programmes, new_viewport_start, _GRID_WIDTH, self._no_info_title)
        probe = old_viewport_end if direction > 0 else new_viewport_start
        self._cursor_time = max(guide.resolve_cursor(new_cells, probe)['start'], new_viewport_start)
        self._relayout()

    @_locked
    def _skip_viewport(self, hours):
        offset = self._cursor_time - self._viewport_start
        now = datetime.utcnow()
        new_start = guide.clamp_viewport(self._viewport_start + timedelta(hours=hours), now, self._tz)
        self._viewport_start = new_start
        self._cursor_time = new_start + offset
        self._load_programmes()
        self._relayout()

    @_locked
    def _jump_to_now(self):
        now = datetime.utcnow()
        new_start = guide.round_down_30_local(now, self._tz)
        self._viewport_start = new_start
        self._cursor_time = now
        self._load_programmes()
        self._relayout()

    def _swap_cursor_cell(self, row, old_time, new_time):
        if self._zone != 'grid':
            return False
        old_cell = self._find_cell(row, old_time)
        new_cell = self._find_cell(row, new_time)
        if old_cell is None or new_cell is None:
            return False
        now = datetime.utcnow()
        window_days = self._window_days_for_channel(self._top_row + row)
        old_state = self._state_for_cell(old_cell, window_days, now)
        new_state = self._state_for_cell(new_cell, window_days, now)
        old_pool = self._pool[row][old_cell['pool_index']]
        old_pool[0].setColorDiffuse(_CELL_COLOR)
        self._progress_pool[row][old_cell['pool_index']].setColorDiffuse(_PROGRESS_COLOR)
        old_pool[1].setLabel(_colored(
            self._cell_title(old_cell, old_state), self._label_color_for(old_cell, old_state, False)
        ))
        old_desc_color = self._desc_color_for(old_cell, old_state, False)
        old_time_range = self._cell_secondary(old_cell)
        old_pool[2].setLabel(_colored(old_time_range, old_desc_color) if old_time_range else '')
        new_pool = self._pool[row][new_cell['pool_index']]
        new_pool[0].setColorDiffuse(_CURSOR_CELL_COLOR)
        self._progress_pool[row][new_cell['pool_index']].setColorDiffuse(_CURSOR_PROGRESS_COLOR)
        new_pool[1].setLabel(_colored(self._cell_title(new_cell, new_state), _CURSOR_TEXT_COLOR))
        new_time_range = self._cell_secondary(new_cell)
        new_pool[2].setLabel(
            _colored(new_time_range, _DESC_CURSOR_TEXT_COLOR) if new_time_range else ''
        )
        return True

    @_locked
    def _handle_vertical_move(self):
        # The native list already moved focus before Python's onAction is
        # invoked, so "the previous selection" has to be state saved from
        # the last time a move finished (self._last_selected), not
        # anything read fresh here.
        selected = self.getControl(CHANNEL_LIST_ID).getSelectedPosition()
        prev_selected = self._last_selected
        if selected == prev_selected:
            return
        # The Channel panel's selected row tracks the column's channel (its
        # rows are the column's, same order). selectItem only: no focus
        # change, no re-render.
        self.getControl(PANEL_CHANNELS_ID).selectItem(selected)

        prev_top = self._top_row
        new_top = guide.compute_top_row(self._top_row, selected, visible_rows=_VISIBLE_ROWS)
        if new_top != prev_top:
            self._relayout()
            self._last_selected = selected
            return

        old_row = prev_selected - prev_top
        new_row = selected - prev_top
        if not self._swap_cursor_row(old_row, new_row):
            self._relayout()
        else:
            self._update_strip()
        self._last_selected = selected

    def _swap_cursor_row(self, old_row, new_row):
        # Rule B: the travel axis (self._cursor_time) is never changed by
        # Up/Down; only the target row's cell is resolved against it.
        if self._zone != 'grid':
            return False
        new_cells = self._row_cells[new_row] if 0 <= new_row < len(self._row_cells) else []
        new_cell = guide.move_cursor_vertical(new_cells, self._cursor_time)
        if new_cell is None:
            return False
        now = datetime.utcnow()
        new_window_days = self._window_days_for_channel(self._top_row + new_row)
        new_state = self._state_for_cell(new_cell, new_window_days, now)
        old_cell = self._find_cell(old_row, self._cursor_time)
        if old_cell is not None:
            old_window_days = self._window_days_for_channel(self._top_row + old_row)
            old_state = self._state_for_cell(old_cell, old_window_days, now)
            old_pool = self._pool[old_row][old_cell['pool_index']]
            old_pool[0].setColorDiffuse(_CELL_COLOR)
            self._progress_pool[old_row][old_cell['pool_index']].setColorDiffuse(_PROGRESS_COLOR)
            old_pool[1].setLabel(_colored(
                self._cell_title(old_cell, old_state), self._label_color_for(old_cell, old_state, False)
            ))
            old_desc_color = self._desc_color_for(old_cell, old_state, False)
            old_time_range = self._cell_secondary(old_cell)
            old_pool[2].setLabel(
                _colored(old_time_range, old_desc_color) if old_time_range else ''
            )
        new_pool = self._pool[new_row][new_cell['pool_index']]
        new_pool[0].setColorDiffuse(_CURSOR_CELL_COLOR)
        self._progress_pool[new_row][new_cell['pool_index']].setColorDiffuse(_CURSOR_PROGRESS_COLOR)
        new_pool[1].setLabel(_colored(self._cell_title(new_cell, new_state), _CURSOR_TEXT_COLOR))
        new_time_range = self._cell_secondary(new_cell)
        new_pool[2].setLabel(
            _colored(new_time_range, _DESC_CURSOR_TEXT_COLOR) if new_time_range else ''
        )
        return True


def _abs_path(addon_path, relpath):
    # Python-created controls need absolute texture paths -- bare skin
    # texture names stop resolving for them after any layout mutation.
    return addon_path.rstrip('/') + '/' + relpath


def _epoch(dt):
    return calendar.timegm(dt.utctimetuple())


def _format_remaining(addon, duration):
    return l10n.format_localized(addon.getLocalizedString(_STR_REMAINING), duration)
