# -*- coding: utf-8 -*-
"""ProvidersWindow: list, add, edit, refresh Providers (issue #18 tracer bullet)."""
import threading
import time
from datetime import datetime, timezone

import xbmc
import xbmcaddon
import xbmcgui

from .. import ipc, l10n, log, manage_groups, providers
from .base import BaseWindow
from .manage_groups import ManageGroupsWindow
from .provider_form import ProviderFormWindow

_POLL_JOIN_TIMEOUT_SECONDS = 2

LIST_ID = 200
ADD_BUTTON_ID = 300
REFRESH_ALL_BUTTON_ID = 301
MANAGE_GROUPS_BUTTON_ID = 302

_POLL_INTERVAL_SECONDS = 1
_SERVICE_TIMEOUT_SECONDS = 10

_STR_REFRESHING = 32020
_STR_NEVER_REFRESHED = 32021
_STR_CHANNELS_COUNT = 32022
_STR_MIN_AGO = 32023
_STR_HOURS_AGO = 32024
_STR_DAYS_AGO = 32025
_STR_JUST_NOW = 32026
_STR_SERVICE_NOT_RUNNING = 32027
_STR_SELECT_KIND = 32028
_STR_KIND_M3U = 32029
_STR_KIND_XTREAM = 32030
_STR_REFRESH_NOW = 32033
_STR_ENABLE = 32034
_STR_DISABLE = 32035
_STR_EXPIRES = 32051
_STR_MOVE = 32078
_STR_DELETE = 32079
_STR_DELETE_HEADING = 32080
_STR_DELETE_MESSAGE = 32081


def _format_relative_time(addon, rel):
    if rel is None:
        return addon.getLocalizedString(_STR_NEVER_REFRESHED)
    kind, n = rel
    if kind == 'just_now':
        return addon.getLocalizedString(_STR_JUST_NOW)
    if kind == 'minutes_ago':
        return l10n.format_localized(addon.getLocalizedString(_STR_MIN_AGO), n)
    if kind == 'hours_ago':
        return l10n.format_localized(addon.getLocalizedString(_STR_HOURS_AGO), n)
    return l10n.format_localized(addon.getLocalizedString(_STR_DAYS_AGO), n)


class ProvidersWindow(BaseWindow):
    xmlFile = 'script-kodimate-providers.xml'

    def onInit(self):
        self._addon = xbmcaddon.Addon()
        self._pending = ipc.PendingRequests(timeout_seconds=_SERVICE_TIMEOUT_SECONDS)
        self._stop = threading.Event()
        self._move_provider_id = None
        self._move_order = None
        self._move_original_order = None
        self._render_lock = threading.Lock()
        self._render()
        if not providers.list_providers(self.conn):
            self.setFocusId(ADD_BUTTON_ID)
        else:
            self.setFocusId(LIST_ID)
        self._poll_thread = threading.Thread(target=self._poll_loop)
        self._poll_thread.daemon = True
        self._poll_thread.start()

    def onAction(self, action):
        action_id = action.getId()
        if self._move_provider_id is not None:
            if action_id in (xbmcgui.ACTION_NAV_BACK, xbmcgui.ACTION_PREVIOUS_MENU):
                self._cancel_move()
                return
            if action_id == xbmcgui.ACTION_MOVE_UP:
                self._shift_move(-1)
                return
            if action_id == xbmcgui.ACTION_MOVE_DOWN:
                self._shift_move(1)
                return
        if action_id in (xbmcgui.ACTION_NAV_BACK, xbmcgui.ACTION_PREVIOUS_MENU):
            self.close()
            return
        if action_id == xbmcgui.ACTION_CONTEXT_MENU and self.getFocusId() == LIST_ID:
            self._context_menu()

    def onClick(self, control_id):
        if control_id == ADD_BUTTON_ID:
            self._add_provider()
        elif control_id == REFRESH_ALL_BUTTON_ID:
            self._refresh_all()
        elif control_id == MANAGE_GROUPS_BUTTON_ID:
            self._manage_groups()
        elif control_id == LIST_ID:
            if self._move_provider_id is not None:
                self._drop_move()
            else:
                self._edit_selected()

    def close(self):
        self._stop_poll()
        super(ProvidersWindow, self).close()

    def _after_modal(self):
        self._stop_poll()

    def _stop_poll(self):
        if not hasattr(self, '_stop'):
            return
        self._stop.set()
        if hasattr(self, '_poll_thread') and self._poll_thread is not threading.current_thread():
            self._poll_thread.join(_POLL_JOIN_TIMEOUT_SECONDS)

    def _render(self, order=None):
        self.getControl(MANAGE_GROUPS_BUTTON_ID).setVisible(
            providers.count_enabled(self.conn) > 0)
        rows = providers.list_providers(self.conn)
        if order is not None:
            by_id = {row['id']: row for row in rows}
            rows = [by_id[i] for i in order if i in by_id]
        control = self.getControl(LIST_ID)
        had_focus = self.getFocusId() == LIST_ID
        selected_position = control.getSelectedPosition()
        control.reset()
        refreshing = set(ipc.refreshing_ids())
        for row in rows:
            item = xbmcgui.ListItem(label=row['name'])
            item.setLabel2(self._status_text(row, refreshing))
            item.setProperty('kind', row['kind'])
            item.setProperty('enabled', '1' if row['enabled'] else '0')
            item.setProperty('refreshing', '1' if str(row['id']) in refreshing else '0')
            item.setProperty('provider_id', str(row['id']))
            expiry = providers.expiry_state(row.get('account_expires_at'), datetime.now(timezone.utc))
            if expiry:
                state, date_text = expiry
                item.setProperty('expiry_state', state)
                item.setProperty('expiry', l10n.format_localized(
                    self._addon.getLocalizedString(_STR_EXPIRES), date_text))
            control.addItem(item)
        if had_focus and rows:
            self.setFocusId(LIST_ID)
            control.selectItem(min(selected_position, len(rows) - 1))

    def _status_text(self, row, refreshing):
        if str(row['id']) in refreshing:
            return self._addon.getLocalizedString(_STR_REFRESHING)
        if row['last_error']:
            return providers.error_snippet(row['last_error'])
        if row['last_refresh_at']:
            rel = providers.relative_time(row['last_refresh_at'], datetime.now(timezone.utc))
            return l10n.format_localized(self._addon.getLocalizedString(_STR_CHANNELS_COUNT), (
                row['listable_count'], _format_relative_time(self._addon, rel)
            ))
        return self._addon.getLocalizedString(_STR_NEVER_REFRESHED)

    def _selected_provider_id(self):
        item = self.getControl(LIST_ID).getSelectedItem()
        if item is None:
            return None
        return int(item.getProperty('provider_id'))

    def _add_provider(self):
        options = [
            self._addon.getLocalizedString(_STR_KIND_M3U),
            self._addon.getLocalizedString(_STR_KIND_XTREAM),
        ]
        choice = xbmcgui.Dialog().select(
            self._addon.getLocalizedString(_STR_SELECT_KIND), options
        )
        if choice not in (0, 1):
            return
        kind = 'm3u' if choice == 0 else 'xtream'
        form = ProviderFormWindow.open(conn=self.conn, provider_id=None, kind=kind)
        if getattr(form, 'result', None) is not None:
            self._after_save(form.result, form.needs_refresh)

    def _edit_selected(self):
        provider_id = self._selected_provider_id()
        if provider_id is None:
            return
        form = ProviderFormWindow.open(conn=self.conn, provider_id=provider_id)
        if getattr(form, 'result', None) is not None:
            self._after_save(form.result, form.needs_refresh)

    def _after_save(self, provider_id, needs_refresh):
        self._render()
        if needs_refresh:
            self._request_refresh([provider_id])

    def _refresh_all(self):
        self._request_refresh('all')

    def _manage_groups(self, provider_id=None):
        ManageGroupsWindow.open(conn=self.conn, focus_provider_id=provider_id)

    def _request_refresh(self, ids_or_all):
        ipc.request_refresh(ids_or_all, ui=True)
        now = time.time()
        generation = ipc.db_generation()
        if ids_or_all == 'all':
            self._pending.add('all', now, generation)
        else:
            for provider_id in ids_or_all:
                self._pending.add(provider_id, now, generation)
        self._render()

    def _context_menu(self):
        provider_id = self._selected_provider_id()
        if provider_id is None:
            return
        row = providers.get_provider(self.conn, provider_id)
        if row is None:
            return
        refreshing = set(ipc.refreshing_ids())
        options = []
        actions = []
        if providers.count_enabled(self.conn):
            options.append(self._addon.getLocalizedString(manage_groups.STR_GROUPS_MENU))
            actions.append('groups')
        if str(provider_id) not in refreshing:
            options.append(self._addon.getLocalizedString(_STR_REFRESH_NOW))
            actions.append('refresh')
        if row['enabled']:
            options.append(self._addon.getLocalizedString(_STR_DISABLE))
            actions.append('disable')
        else:
            options.append(self._addon.getLocalizedString(_STR_ENABLE))
            actions.append('enable')
        options.append(self._addon.getLocalizedString(_STR_MOVE))
        actions.append('move')
        options.append(self._addon.getLocalizedString(_STR_DELETE))
        actions.append('delete')
        choice = xbmcgui.Dialog().contextmenu(options)
        if choice is None or choice < 0:
            return
        action = actions[choice]
        if action == 'groups':
            self._manage_groups(provider_id)
        elif action == 'refresh':
            self._request_refresh([provider_id])
        elif action in ('enable', 'disable'):
            needs_refresh = providers.set_enabled(self.conn, provider_id, action == 'enable')
            self._render()
            if needs_refresh:
                self._request_refresh([provider_id])
        elif action == 'move':
            self._start_move(provider_id)
        elif action == 'delete':
            self._delete_provider(provider_id, row)

    def _start_move(self, provider_id):
        with self._render_lock:
            order = [row['id'] for row in providers.list_providers(self.conn)]
            self._move_order = order
            self._move_original_order = list(order)
            self._move_provider_id = provider_id

    def _shift_move(self, delta):
        with self._render_lock:
            index = self._move_order.index(self._move_provider_id)
            new_index = index + delta
            if new_index < 0 or new_index >= len(self._move_order):
                return
            self._move_order[index], self._move_order[new_index] = \
                self._move_order[new_index], self._move_order[index]
            self._render(order=self._move_order)
            self.setFocusId(LIST_ID)
            self.getControl(LIST_ID).selectItem(new_index)

    def _drop_move(self):
        with self._render_lock:
            moved_id = self._move_provider_id
            providers.set_sort_order(self.conn, self._move_order)
            order = self._move_order
            self._move_provider_id = None
            self._move_order = None
            self._move_original_order = None
            self._render()
            self.setFocusId(LIST_ID)
            self.getControl(LIST_ID).selectItem(order.index(moved_id))

    def _cancel_move(self):
        with self._render_lock:
            moved_id = self._move_provider_id
            order = self._move_original_order
            self._move_provider_id = None
            self._move_order = None
            self._move_original_order = None
            self._render(order=order)
            self.setFocusId(LIST_ID)
            self.getControl(LIST_ID).selectItem(order.index(moved_id))

    def _delete_provider(self, provider_id, row):
        heading = self._addon.getLocalizedString(_STR_DELETE_HEADING)
        message = l10n.format_localized(
            self._addon.getLocalizedString(_STR_DELETE_MESSAGE), row['name'])
        if not xbmcgui.Dialog().yesno(heading, message):
            return
        providers.soft_delete_provider(self.conn, provider_id)
        self._render()
        if not providers.list_providers(self.conn):
            self.setFocusId(ADD_BUTTON_ID)
        self._request_refresh([provider_id])

    def _poll_loop(self):
        last_refreshing = None
        last_generation = None
        render_pending = False
        while not self._stop.is_set():
            time.sleep(_POLL_INTERVAL_SECONDS)
            if self._stop.is_set():
                return
            try:
                refreshing = ipc.refreshing_ids()
                generation = ipc.db_generation()
                self._pending.observe(refreshing, generation)
                with self._render_lock:
                    if self._stop.is_set():
                        return
                    if self._move_provider_id is not None:
                        render_pending = True
                    else:
                        changed = refreshing != last_refreshing or generation != last_generation
                        if changed or render_pending:
                            last_refreshing = refreshing
                            last_generation = generation
                            self._render()
                            render_pending = False
                self._check_timeouts()
                self._check_results()
            except Exception:
                log.log("ProvidersWindow poll iteration failed", xbmc.LOGERROR)

    def _check_timeouts(self):
        for _ in self._pending.timed_out(time.time()):
            xbmcgui.Dialog().notification(
                self._addon.getLocalizedString(32000),
                self._addon.getLocalizedString(_STR_SERVICE_NOT_RUNNING),
            )

    def _check_results(self):
        rows = providers.list_providers(self.conn)
        for row in rows:
            result = ipc.pop_refresh_result(row['id'])
            if result:
                self._pending.observe_result(row['id'])
            if result and result.startswith('error:'):
                xbmcgui.Dialog().notification(
                    self._addon.getLocalizedString(32000), result[len('error:'):]
                )
