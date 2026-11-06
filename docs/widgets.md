# Kodimate widgets: skin setup

Kodimate serves home-screen rows (Widgets) as a plugin source. A skin shows
them like any other `plugin://` widget. Spec: `docs/spec/kodimate-widgets.md`;
ADR 0008.

## Paths

| Row | Path |
|---|---|
| Favourites | `plugin://script.kodimate/?widget=favourites&reload=$INFO[Window(Home).Property(kodimate.widgets)]` |
| On now | `plugin://script.kodimate/?widget=on_now&reload=$INFO[Window(Home).Property(kodimate.widgets)]` |
| Recent | `plugin://script.kodimate/?widget=recent&reload=$INFO[Window(Home).Property(kodimate.widgets)]` |

Without the `&reload=...` part the rows still work but only refresh when the
skin reloads the window. `plugin://script.kodimate/` on its own lists
"Open Kodimate" and the three rows, for skins that browse for a widget.

Selecting a tile plays that Channel in Kodimate (starting Kodimate if needed,
zapping if it is already playing). The context menu has "Open in Guide".

## How the rows stay fresh

Kodi re-reads a widget only when its path changes. The Kodimate service sets
`Window(Home).Property(kodimate.widgets)` to a new number when:

- a Refresh finishes (the Generation changes): at once;
- a Programme starts or ends on a Channel in Favourites, On now or Recent, the
  Favourites list or its order changes, a Channel is hidden, or a Channel is
  played (Recent): checked once a minute, about one second after the minute.

The `$INFO[...]` in the path is filled in by the skin, so a new number is a new
path and the skin reloads the row. The progress shown on a tile is the
airing Programme's elapsed time when the row was last read; it does not
creep between reloads.

Launchers must use `RunScript(script.kodimate)`, not `RunAddon(script.kodimate)`:
RunAddon now opens the plugin root (ADR 0008).

## Arctic Fuse 3

AF3 (with script.skinvariables) puts a home item's rows in a widget list per
menu item or hub. It keeps `$INFO[...]` in a widget path and evaluates it at
display time (its own TMDb Helper presets use the same
`&reload=$INFO[Window(Home).Property(...)]` pattern), so no AF3 reload setting
is needed.

### Using the skin's UI

Menu labels vary between AF3 versions; the steps are:

1. Open AF3's shortcut editor for the item that should show the rows (context
   menu on the item, or the skin settings for the home menu / hubs).
2. Choose its widgets, then Add.
3. Pick "Add-ons" > Video add-ons > Kodimate > Favourites (or On now, Recent).
4. Edit the new widget's path and append
   `&reload=$INFO[Window(Home).Property(kodimate.widgets)]`.
5. Optional: set the widget style. Landscape suits channel logos.
6. Leave the editor; AF3 rebuilds its includes and reloads.

### Hub shortcut (top-right icon) on the HTPC

The HTPC's "Kodimate" icon top-right on Home is an AF3 **hub** (slot 08,
window 1108, hub type Custom, action `RunScript(script.kodimate)`). Moving to the
icon and pressing OK opens the hub window, which shows the hub's widget rows;
OK on the icon again runs the action and opens Kodimate.

A hub's rows are the menu node `1108widgets`, stored like every AF3 menu in
`~/.kodi/userdata/addon_data/script.skinvariables/nodes/skin.arctic.fuse.3/skinvariables-shortcut-1108widgets.json`,
in the same format the widget editor writes:

```json
[
    {
        "label": "Favourites",
        "icon": "",
        "path": "plugin://script.kodimate/?widget=favourites&reload=$INFO[Window(Home).Property(kodimate.widgets)]",
        "target": "videos",
        "widget_style": "Landscape",
        "guid": "guid-km4fav01"
    }
]
```

(and the same for `on_now` and `recent`). After writing the file by hand, with
Kodi closed or open, rebuild the includes the way AF3's editor does and reload
the skin:

```
RunScript(script.skinvariables,action=buildtemplate,force)
ReloadSkin()
```

Hand-editing is only worth it when driving the editor with a remote is
impractical; it writes the same file. Back up
`addon_data/script.skinvariables` first. If Kodi is running, skinvariables may
hold the menu in a window property; editing in the UI afterwards is fine, but
restart Kodi if the editor shows the old rows.

## Estuary

Estuary's home rows are fixed by the skin; it has no widget editor, so it
cannot show Kodimate rows without editing the skin's XML. What works without
skin edits:

- Home > Videos (or Add-ons) shows Kodimate among video add-ons; opening it
  lands in the plugin root (Open Kodimate, Favourites, On now, Recent).
- In the plugin root, long-press Favourites (or On now) > "Add to favourites":
  it then appears in Kodi's Favourites on Estuary's home.

Skins with a widget editor (Arctic Fuse 2/3, Arctic Horizon 2, Nimbus,
Aeon Nox: SiLVO, Titan Bingie) take the paths above directly.

## Known issue (2026-11-06, HTPC)

A tile whose Channel has an airing Programme carries a resume point (that is
how skins draw progress), so Kodi answers OK on it with its "Resume from ... /
Play from beginning" menu. Either choice runs the play route, but Kodi then
also tries to play the plugin path, logs "is not playable" and may show
"Playback failed"; while that dialog is up a running Kodimate cannot come to
the front. Tiles without a Programme (no resume point) play directly.
