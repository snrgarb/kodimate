# -*- coding: utf-8 -*-
"""ManageGroupsWindow: show or hide each Provider's Groups (issue #105).

One list covering every enabled Provider, opened from the Providers screen.
Each OK saves immediately and re-renders the rows in place; Back closes the
screen and, if anything changed, advances the Generation so an open Live TV
view re-renders (docs/design/refresh-ipc.md)."""
import xbmcaddon
import xbmcgui

from .. import channels, ipc, manage_groups, providers
from .base import BaseWindow

LIST_ID = 200


class ManageGroupsWindow(BaseWindow):
    xmlFile = 'script-kodimate-manage-groups.xml'

    def onInit(self):
        self._addon = xbmcaddon.Addon()
        self._changed = False
        self._render()
        self.setFocusId(LIST_ID)
        self._select_focus_row()

    def onAction(self, action):
        if action.getId() in (xbmcgui.ACTION_NAV_BACK, xbmcgui.ACTION_PREVIOUS_MENU):
            self.close()

    def onClick(self, control_id):
        if control_id != LIST_ID:
            return
        control = self.getControl(LIST_ID)
        index = control.getSelectedPosition()
        if index < 0 or index >= len(self._rows):
            return
        if manage_groups.apply_row(self.conn, self._rows[index], self._rows):
            self._changed = True
        # Show all / Hide all / a Provider header keep their row: the row
        # count does not change, only the ticks and the header's detail.
        self._render(keep_index=index)

    def close(self):
        if getattr(self, '_changed', False):
            self._changed = False
            ipc.advance_generation()
        super(ManageGroupsWindow, self).close()

    def _query_rows(self):
        provider_rows = providers.list_providers(self.conn)
        group_rows = channels.list_groups(self.conn, include_hidden=True)
        return manage_groups.build_rows(
            provider_rows, group_rows, self._addon.getLocalizedString,
        )

    def _render(self, keep_index=None):
        self._rows = self._query_rows()
        control = self.getControl(LIST_ID)
        if keep_index is None:
            keep_index = control.getSelectedPosition()
        control.reset()
        items = []
        for row in self._rows:
            item = xbmcgui.ListItem(label=row['label'])
            item.setProperty('kind', row['kind'])
            if row['kind'] == 'provider':
                item.setProperty('provider_id', str(row['provider_id']))
                item.setProperty('detail', row['detail'])
            elif row['kind'] == 'group':
                item.setProperty('provider_id', str(row['provider_id']))
                item.setProperty('group_id', str(row['group_id']))
                item.setProperty('checked', '0' if row['hidden'] else '1')
                item.setProperty('count', str(row['channel_count']))
            items.append(item)
        if items:
            control.addItems(items)
            control.selectItem(max(0, min(keep_index, len(items) - 1)))

    def _select_focus_row(self):
        provider_id = getattr(self, 'focus_provider_id', None)
        if provider_id is None:
            return
        self.getControl(LIST_ID).selectItem(
            manage_groups.provider_row_index(self._rows, provider_id))
