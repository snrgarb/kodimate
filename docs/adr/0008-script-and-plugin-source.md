# One add-on is both the script and a plugin source for Widgets

Skins fill home-screen rows from a content path, almost always a `plugin://` directory, and Kodimate was only an `xbmc.python.script` (ADR 0004 ruled out a `pluginsource` as the client UI). To give skins Widgets (docs/spec/kodimate-widgets.md) we decided that `script.kodimate` itself gains a second extension, `xbmc.python.pluginsource` (library `plugin.py`, provides video), next to the script and the service. The plugin source serves read-only directories of Channels at `plugin://script.kodimate/?widget=...`. Selecting a tile runs the plugin's `action=play` route, which hands off to the script (`RunScript(script.kodimate, play, <id>)`, or the running instance). The plugin never plays a stream; playback stays in Kodimate's own player (ADR 0006).

Why one add-on and not a separate `plugin.video.kodimate`: one add-on id, one database in one profile folder (ADR 0003's WAL database and its single migration helper), one settings set and one strings.po. A second add-on would have to reach into the first one's profile, keep two version numbers in step and be installed separately.

## Considered Options

- A separate plugin add-on: two ids, two installs, a cross-add-on database path and settings, and version skew between reader and schema.
- Skin-only content (a skin variable or a JSON file the skin reads): skin-specific, and AF3/Estuary/Nimbus each read content differently. `plugin://` works in every skin's widget editor.

## Consequences

- ADR 0004 still holds for the client UI: the plugin source is only a content feed for skins, not a directory-list UI for Kodimate.
- `plugin.py` stays tiny; routes live in `kodimate.plugin` and tile content in the pure `kodimate.widgets`, both unit-tested.
- The plugin opens the database read-only (`db.open_db_read_only`: no migration, `PRAGMA query_only`). A widget built before Kodimate ever ran is an empty directory. It never writes and never triggers a Refresh.
- Kodi 22 resolves `plugin://script.kodimate/` for a `script.*` id (checked on the HTPC, kodi-cb1 22.0-RC1). `RunScript(script.kodimate)` and Kodi's add-on type stay the script (the first extension in `addon.xml`).
- `RunAddon(script.kodimate)` now prefers the plugin source: Kodi's RunAddon looks for a plugin first and opens `plugin://script.kodimate/` in the Videos window (seen on the HTPC). Launchers must use `RunScript(script.kodimate)`; the AF3 Home shortcut on the HTPC already does.
- RunAddon and the Video add-ons browser both land in the plugin root, so the root listing's first item is **Open Kodimate** (`?action=open`, non-folder): it runs `RunScript(script.kodimate)`, or brings a running Kodimate to the front, so a user there still reaches the client. The widget folders follow it (W3, #92).
