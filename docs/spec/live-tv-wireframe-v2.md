# Live TV view: match the wireframe (v2)

Status: accepted 2026-11-06. Decisions D1–D6 resolved to the recommended defaults (D1a, D2b, D3a, D4a, D5a, D6b).
Date: 2026-11-06. Build reviewed: 0.3.0 (`main` at 1ca9447) on the HTPC (kodi-cb1, Kodi 22, 3840x2160, skin scaled from 1080i).

## Sources

- Wireframe: `~/projects/kodimate-work/ui-review/wireframe.png` (1672x941; multiply by 1.148 for 1080i skin units).
- Current build, captured with `~/build/kodimate-shots/k` on the HTPC, copies in `~/projects/kodimate-work/ui-review/screenshots/`:
  - `ui-00-launch.png`: view on open (Channel column zone)
  - `ui-02-grid.png`, `ui-05-grid-programme.png`: grid zone, cursor on a Programme
  - `ui-06-column-programme.png`: Channel column zone
  - `ui-07-panel.png`: Groups panel zone
  - `ui-08-rail.png`: Icon rail zone
- Skin: `resources/skins/Main/1080i/script-kodimate-guide.xml`; grid geometry and colours: `resources/lib/kodimate/windows/guide.py` (constants at the top); hint slots: `guide.hint_slots`.
- Wireframe colours were sampled from the PNG; geometry was measured from the PNG and converted to 1080i units (±5 px).

The test provider's EPG is sparse ("No information" on many rows). That is a data problem, not a layout problem: every row below is specified as if it had full listings.

## History to be aware of

This wireframe, or one very like it, was built once already (#63: #64 Channel panel, #65 dense Guide, #66 strip). Three parts were then reversed on purpose:

| Reversal | Commit / issue | Reason given then |
|---|---|---|
| Channel panel → Groups panel | #67 / #68 | Changing filter took an extra mode and press; the channel rows repeated the Channel column |
| 66 px rows → 107 px rows, strip 220 → 300 px | 57f2e66 | "Eleven 66 px rows read too small on a 1080 TV" |
| LIVE badge over the preview removed | be1c19d | It doubled the LIVE badge beside the channel name |

The wireframe brings all three back. Each is listed as a decision (D1, D2, D4) with a recommendation, not reversed silently.

## Section-by-section comparison

All values are 1080i skin units.

### 1. Icon rail

| | Current | Wireframe |
|---|---|---|
| Width | 150 | ~119 |
| Background | none (window bg `#101010`); black band 0–60 above it | own column `#131518`, full height |
| Items | Live TV, Catch-up, Settings | Guide, Recent, Search, Favourites, Settings |
| Item pitch | 110 | ~138 (icon ~40, label beneath) |
| Selected item | `#2a4e75` fill | `#11588f` fill, full rail width |
| Focused item | `#3a6ea5` fill: looks the same as selected (`ui-08-rail.png` can't be told apart from `ui-07-panel.png`) | not shown |

### 2. Left panel

| | Current (Groups panel) | Wireframe |
|---|---|---|
| Content | All groups, Favourites, Provider headers, Groups | **Channels** of the active filter: number, logo tile, name |
| Header | static "Groups" + filter glyph | active filter name ("All channels") + filter glyph |
| Rect | x 150–535 (385 w), y 60–1006, flush against the rail | x 133–503 (370 w), y 69–1022, ~14 px gap from the rail |
| Background | `#181818` | `#17191b` |
| Row height | 48 | ~63 |
| Row content | label, font10 | number (x+19), logo tile 67x57 `#2d3134` (x+52), name (x+159), ~font12 |
| Focused row | `#3a6ea5` fill | `#126cb5` fill, full width |
| Hints in zone | OK Select · → Channels | not shown |

### 3. Programme detail strip

| | Current | Wireframe |
|---|---|---|
| Background | `#181818` panel, x 535–1920, y 0–300 | none: same as screen `#0e0e10` |
| Preview | 471x265 at (555,17); falls back to the **channel logo stretched to fill** (`ui-05`: giant beIN logo); grey square when there's no logo (`ui-02`) | 376x214 at (525,69); programme image or live video; LIVE badge top-left over it |
| Row 1 | logo 80x50, then "16 Bein Sports 1" **font10 grey `#aaaaaa`**, then badges | logo tile 80x58 `#2d3134`, then channel name **large, bold, white** (no number), then LIVE (red fill), HD (**outlined**), "1080p" |
| Title | font13 white, regular | ~font13 **bold** white |
| Times row | "14:00 - 15:50 (1h 50m)", 300 px track, "49m remaining" | same pieces; track ~372 px, rounded, fill `#2594e7` on `#33383b` |
| Description | 3 lines, `#8a8a8a` | 2 lines, lighter grey |
| Clock | font12 white, "3:00 PM" (Kodi regional format) | large bold white "17:15"; date beneath in grey |
| Strip text x | 1056 | ~921 |

### 4. Time header row

| | Current | Wireframe |
|---|---|---|
| Rect | y 300–360 | y 311–367 |
| Date cell | "Today, 6 Nov", font10 `#808080`, 60 px tall label with aligny centre: **sits lower than the time labels** (`ui-00`) | "Today, 18 Sep", same baseline as the times, lighter |
| Time labels | at slot start + 8 (fixed on purpose in the last session) | look roughly centred in the slot, but not consistently: keep slot start |
| Now badge | 80x36 `#ff3333` square block, label hidden under it | rounded red pill `#d33133` with the time |

### 5. Guide grid

| | Current | Wireframe |
|---|---|---|
| Channel column | x 535–685 (150 w): number font12 + 48 px logo, **no tile** (grey square when there's no logo) | x 519–695 (176 w): number + logo tile ~76x60 `#2d3134`; column cell bg `#13171a` |
| Rows | 6 × 107 | 9 × ~67 |
| Grid x | 685 → 1920 | 697 → 1912 |
| Cell bg | `#2a2a2a` | `#1d2022` (darker, cooler), 1–2 px separators |
| Cell text | title font12 `#cccccc`, time font10 `#8a8a8a` | title ~font12 white, time ~font10 grey |
| Cursor cell | `#3a6ea5`; the in-cell progress is the same blue, so **it disappears on the cursor cell** | `#116eb9`; progress line `#96dafa` along the bottom |
| Focused row, grid zone | channel cell filled blue **and** cursor cell blue (`ui-05`) | channel cell only gets a 4 px `#1e96e6` left accent and a lighter fill `#1b2125`; only the cursor cell is blue |
| In-cell progress | every airing cell | only visible on the cursor cell |
| Now line | 2 px `#ff3333` | 2 px `#d33133` |
| Filler with next | "No Event Scheduled / Next: Title (Thu 09:00)" | "Next: Title (19 Sep 09:00)" |

### 6. Remote-hint bar

| | Current | Wireframe |
|---|---|---|
| Rect | x 535–1920, y 1006–1080, `#181818` bg | x 519–1912, y 988–1068, no bg |
| Grid zone slots | OK Watch · ←→ Time · Info Details · Long press Favourite | OK Watch · **Back Groups** · ← → Time · Info Details · Long press Favourite |
| Column zone slots | OK Watch · ← Groups · → Time · Info Details · Long press Favourite | (not shown) |
| Pills | rendered PNGs | the same style; `#343436` pills; ←/→ as two joined pills |

The hint bar is already the closest match of all six sections.

### 7. Global palette

The current build is neutral grey (`#101010`/`#181818`/`#2a2a2a`) with a muted blue `#3a6ea5`. The wireframe is near-black with a cool tint and a more saturated blue.

| Token | Current | Target |
|---|---|---|
| screen bg | `ff101010` | `ff0e0e10` |
| rail bg | – | `ff131518` |
| panel bg | `ff181818` | `ff17191b` |
| strip bg | `ff181818` | none (screen bg) |
| channel cell bg | – | `ff13171a` |
| programme cell bg | `ff2a2a2a` | `ff1d2022` |
| logo tile | `ff2a2a2a` | `ff2d3134` |
| focus fill (panel row, cursor cell) | `ff3a6ea5` | `ff126cb5` |
| rail selected | `ff2a4e75` | `ff11588f` |
| accent bar | `ff3a6ea5` | `ff1e96e6` |
| progress fill / track | `ff3a6ea5` / `ff3a3a3a` | `ff2594e7` / `ff33383b` |
| progress on cursor cell | `ff3a6ea5` | `ff96dafa` |
| live red (badge, now line) | `ffff3333` / `ffd32f2f` | `ffd33133` |
| hint pill | (PNG) | `ff343436` |

## Decisions

Resolved 2026-11-06: the user accepted every recommendation. The spec below is written to them; the alternatives are kept for the record.

- **D1. Left panel content** (§2). (a) **Channel panel as drawn**: rows are channels, the header shows the active filter, and Groups open from the header (OK) or with Back from the Channel column, which brings back the #64 model. (b) Keep the Groups panel and restyle it only (bg, row height, header, fill colour).
  *Recommendation: (a)*, because you asked to match the wireframe and its grid hint reads "Back Groups". The #67 objection (an extra press to change filter) is answered by Back reaching Groups from anywhere in the Guide.
- **D2. Row height** (§5). (a) 67 px / 9 rows as drawn, already rejected once as too small. (b) **80 px / 7 rows** with title font12 and time font10. (c) Keep 107 / 6.
  *Recommendation: (b)*. It's denser and closer to the wireframe without going back to the size you rejected. Verify on the TV and tune to 72–88 if needed.
- **D3. Rail destinations** (§1). Recent and Search have no screens yet, and the wireframe drops Catch-up. (a) **Restyle only: Guide (was "Live TV"), Catch-up, Favourites, Settings**, where Favourites opens the Guide with the Favourites filter. (b) Add Recent and Search as separate features (new issues; out of scope here).
  *Recommendation: (a) now, (b) as follow-up issues.*
- **D4. LIVE badge over the preview** (§3). (a) **Bring it back as drawn.** (b) Keep it only beside the name.
  *Recommendation: (a)*. The wireframe has both, and the preview badge reads as "this video is live" once the mini player lands in the slot.
- **D5. "1080p" in the strip** (§3). Kodimate doesn't know a stream's resolution before playing it. (a) **Omit it.** (b) Show it only for the channel that's playing (from `VideoPlayer.VideoResolution`).
  *Recommendation: (a)*; (b) as a follow-up.
- **D6. In-cell progress** (§5). (a) Only on the cursor cell, as drawn. (b) **Keep it on every airing cell**, recoloured, with the light variant on the cursor cell.
  *Recommendation: (b)*. Dropping it loses information at a glance; this is the one deliberate deviation from the wireframe.

## Target layout (1080i)

```
x:  0     119 133           503 519      697                                   1912 1920
y0  ┌─────┐                    ┌──────────┐ ┌────────────── strip text ──────┐ clock
    │rail │                    │ preview  │ │ [tile] Name  LIVE HD          │ date
 69 │     │ ┌── header ──────┐ │ 376x214  │ │ Title (bold)                   │
    │     │ ├── rows 63 ─────┤ │          │ │ times ━━━━━━━━━━ remaining     │
284 │     │ │                │ └──────────┘ │ description (2 lines)          │
311 │     │ │                │ ┌ date ────┬─ time header 56 ───────────────────┐
367 │     │ │                │ │ ch col   │ grid rows (D2: 7 × 80 = 560)       │
    │     │ │                │ │ 176      │                                    │
927 │     │ │                │ └──────────┴────────────────────────────────────┘
935 │     │ │                │   hint bar 80 (y 935–1015)
1022│     │ └────────────────┘
1080└─────┘
```

At D2 = 80 px the grid area is y 367–927. The wireframe's hint bar sits at y 988; with 7 rows that would leave a 60 px hole, so *by default the hint bar sits 8 px under the last row (y 935)*, as it does today.

### Icon rail

- Rect x 0–119, y 0–1080, bg `#131518`. Remove the black band above the rail; the first item starts at y 71.
- Items (D3a): Guide, Catch-up, Favourites, Settings. Each 119x124, pitch 138: icon 40x40 centred at +28, label font10 at +84.
- Selected (current destination): `#11588f` fill. Focused: `#126cb5` fill plus a 2 px white inset border, so focus and selection can be told apart.
- Favourites: OK opens the Guide with the Favourites filter and moves focus to the Channel column. Needs one new rail icon (`favourites.png`, star) and the rail id `604`.
- String change: "Live TV" → "Guide" for the rail label only (CONTEXT.md keeps **Live TV view** as the screen name).

### Channel panel (D1a)

> **Reversed by #104 (GS-01).** The panel now holds the Groups list only, from
> the panel top down (y 69, full height): the filter header (button 521) and
> the channel rows (list 522) are gone, along with their funnel and hint
> textures and the `panel_mode` switch. The Groups list fills the rect, Left
> from the Channel column and Right from the rail open it on the active
> filter's row, OK/Right on a filter row applies the filter and moves to the
> Channel column's first row, and Back on the Groups list closes the view.
> Read the rows, header, navigation and hint bullets below as the D1a record
> only; `CONTEXT.md` and the hint slots describe the current behaviour.

- Rect x 133–503, y 69–1022, bg `#17191b`.
- Header (y 69–134): the active filter's name, font12 white, x+21; filter glyph 32 px at the right, x+333. It is focusable: OK opens the Groups list in place.
- Rows: 63 px tall. Number font12 `#cccccc` at x+19. Logo tile 67x57 `#2d3134` at x+52 with the logo fitted inside at 8 px padding, or initials font10 white when there's no logo. Name font12 `#cccccc` at x+159, truncated.
- Focused row: `#126cb5` fill, white text. Playing row: 4 px `#1e96e6` left accent.
- Groups list (in place, same rect): the current Groups panel rows and behaviour unchanged (All channels, Favourites, Provider headers, Groups). Picking a row applies the filter and returns to channel rows; Back returns without change.
- Navigation: OK/Right on a channel row selects that row in the Channel column. Left from the Channel column focuses the panel on the same channel. Back from the Channel column or grid opens the Groups list with focus in it. Back from the Groups list returns to channel rows; Back from channel rows closes the view.
- CONTEXT.md: rename **Groups panel** → **Channel panel**, add **Groups list** (the in-place list of filters; _Avoid_: Groups picker, Groups drawer), and update **Live TV view** and **Remote-hint bar**.

### Programme detail strip

- No strip background.
- Preview: 376x214 at (525,69). Programme image (`strip_image`) fitted with `keep` on a `#1d2022` backing. When there's no programme image, the channel logo is drawn **centred at most 50% of the slot** on the backing, not stretched. When there's no logo either, show the backing only (no grey square). With `Player.HasVideo`, the video shows through (as today).
- LIVE badge (D4a): red `#d33133` rounded pill, 64x30 at the preview's top-left +12/+12, while the programme is airing.
- Text column x 921 → 1880:
  - Row 1 (y 73–124): logo tile 80x51 `#2d3134` with the logo fitted inside; channel **name** in font13 **bold** white (number dropped); then badges, gap 12: LIVE (red fill, white text), HD (2 px `#cccccc` outline, transparent fill), Catch-up (blue fill, as today).
  - Row 2 (y 136–176): title, font13 bold white, one line.
  - Row 3 (y 176–206): times font10 `#cccccc` "17:00 - 19:30 (2h 30m)"; progress track 372x8 rounded `#33383b`, fill `#2594e7`; "1h 15m remaining" font10 `#aaaaaa`.
  - Row 4 (y 222–282): description, 2 lines, font10 `#aaaaaa`.
- Clock: `System.Time` (keeps Kodi's regional 12/24 h), font **large bold** white, right-aligned at x 1880, y 30. Date `ddd d mmm yyyy` font10 `#aaaaaa` beneath at y 72.

### Time header

- Rect y 311–367; bg `#15181a` across x 519–1912.
- Date cell x 519–697: "Today, 6 Nov" font10 `#cccccc`, left at x+13, using the **same y, height and aligny as the time labels** (fixes the low date label).
- Time labels: unchanged positioning (slot start + padding); font10 `#cccccc`, now-slot font12 white.
- Now badge: rounded pill `#d33133` 64x30 centred on the now-line x, clamped to the timeline, with the time in white font10.

### Guide grid

- Channel column x 519–695 (176 w), cell bg `#13171a`. Number font12 `#cccccc` at x+20. Logo tile 76x(row−16) `#2d3134` at x+92, centred vertically, logo fitted with 6 px padding, initials when there's no logo (replaces the grey 48 px square).
- Grid x 697–1912 (`_GRID_X` and `_GRID_WIDTH` from the new rail/panel/column constants plus the 16 px gap; `_GRID_WIDTH` = 1215).
- Rows (D2b): 80 px, 7 rows; `_VISIBLE_ROWS` still derives from the remaining height.
- Cells: bg `#1d2022`, 2 px separators (screen bg showing through). Title font12 white, x+12, y+10; time font10 `#9a9ea2`, y+44. Past-unplayable dimming unchanged.
- Cursor cell: `#116eb9`, white title and time, progress line `#96dafa` 4 px along the bottom.
- In-cell progress (D6b): airing non-cursor cells `#2594e7`, 4 px at the bottom.
- Focused row in the **grid zone**: the channel cell is **not** filled blue; it gets the `#1b2125` fill and a 4 px `#1e96e6` left accent. In the **Channel column zone** it keeps the full focus fill (`#126cb5`).
- Playing row: 4 px `#1e96e6` left accent in either zone (white accent over the focus fill, as today).
- Now line: 2 px `#d33133`.
- Filler next-hint: "Next: <title> (<d mmm> <HH:MM>)" for any day other than today, "(Today HH:MM)" for today. That changes `guide.next_programme_hint`'s day format.

### Remote-hint bar

- Rect x 519–1912, y = last grid row bottom + 8, height 80; **no background**.
- Grid zone (with D1a): OK Watch · Back Groups · ← → Time · Info Details · Long press Favourite (adds Back, string "Back"/existing "Groups").
- Column zone: OK Watch · Back Groups · ← → Time · Info Details · Long press Favourite (Back replaces the "← Groups" slot; Left now reaches the Channel panel, which is visible beside it).
- Channel panel zone: OK Watch · → Guide · Back Close; Groups list: OK Select · Back Channels.
- Rail zone: OK Open (unchanged).
- Divider and pill style unchanged; pill tint `#343436`; ← → drawn as two joined pills (the existing `hint_lr.png` already is).

## Acceptance criteria

- [ ] Palette constants in `windows/guide.py` and the skin's `colordiffuse` values use the target tokens; no `#3a6ea5`, `#2a2a2a`, `#181818` left in the Live TV view.
- [ ] Rail is 119 px wide on its own background, lists Guide · Catch-up · Favourites · Settings, and focus is visibly different from selection.
- [x] (D1a) ~~The panel lists the filter's channels with number, logo tile and name, under a header that shows the filter name; OK on the header and Back from the Guide open the Groups list~~ — reversed by #104: the panel is the Groups list only; the window tests for the current paths pass.
- [ ] The strip has no background panel; the preview never stretches a channel logo to fill and never shows a bare grey square; the channel name is large and bold with no number; the HD badge is outlined; the title is bold; the description is 2 lines.
- [ ] The date label shares the time labels' baseline; the now badge is a rounded pill centred on the now-line.
- [ ] Channel column 176 px with logo tiles and initials fallback; rows at the D2 height; cells `#1d2022`; the cursor cell's progress is visible.
- [ ] In the grid zone only the cursor cell is blue; the row's channel cell shows the accent bar.
- [ ] Hint slots per zone as listed; `guide.hint_slots` tests updated.
- [ ] `tests/test_guide.py` and `tests/test_guide_window.py` pass.
- [ ] Verified on the HTPC TV (3840x2160): screenshots of each zone (`k ... shot:`) next to the wireframe, with text legible from the couch at the chosen row height.

## Out of scope

- Recent and Search rail destinations (D3b): separate features with their own issues.
- Stream resolution in the strip (D5b).
- EPG data quality (sparse listings, unrendered emoji glyphs in titles such as "Heat 🔴ve" in `ui-05`): data/font issues, not layout.
- Catch-up browser, Programme info dialog and OSD restyles: should follow the same palette in a later pass.

## Suggested slicing

1. Palette + strip + time header (no behaviour change; low risk).
2. Grid geometry: column width, logo tiles, row height (D2), cursor/focus treatment, in-cell progress.
3. Rail restyle + Favourites destination.
4. Channel panel + Groups list + Back-to-Groups + hint slots (D1a: the only behaviour change).
