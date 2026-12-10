# Design system

The interface should feel like a scientific instrument: dark, calm, precise. Colour carries meaning, never
decoration. Everything shown is real data: no invented numbers, no placeholder activity, no controls that do
nothing.

The tokens live in `web/src/styles.css` (`:root`). Contrast ratios are measured against `--bg`.

## Colour

| Token | Value | Use |
|---|---|---|
| `--bg` | `#060a12` | Page background (near-black navy) |
| `--surface` / `--raised` / `--overlay` | `#0c1322` / `#121b2e` / `#18233a` | Cards, raised panels, menus and dialogs |
| `--canvas` | `#05080f` | Graph background |
| `--line` / `--line-2` | light blue at 12% / 22% | Dividers, borders |
| `--text` | `#e6eef8` (15.9:1) | Body text |
| `--text-2` | `#9fb0c6` (8.4:1) | Secondary text |
| `--text-3` | `#7c8aa0` (5.3:1) | Tertiary text, still AA for normal text |
| `--cyan` | `#4fd1e8` (10.3:1) | Primary accent: links, focus, the user's actions |
| `--teal` | `#2dd4bf` | Secondary accent |
| `--violet` | `#a78bfa` | **AI-generated content.** Anything a model wrote is marked in violet, so synthesis is never mistaken for evidence. |
| `--good` / `--warning` / `--serious` / `--critical` | `#0aac23` / `#fbb315` / `#f18a59` / `#dc3c3d` | Status only, always with an icon and a word, never colour alone |

**Disciplines** have their own colours in the graph and badges. They come from the server
(`knowledge/taxonomy.py`, one colour per domain group). The group colours were checked with a palette validator
for colour-vision deficiency separation against the dark canvas. The graph legend doubles as a filter, so a
colour is never the only way to tell groups apart.

## Type

- **Text:** Inter, falling back to Segoe UI Variable on Windows and SF Pro on iPhone. Nothing is downloaded, so
  the system font is used when Inter is absent.
- **Headings:** Segoe UI Variable Display or SF Pro Display.
- **Code, paths and identifiers:** Cascadia Code, JetBrains Mono, or the system monospace font.
- **Numbers in tables and statistics** use tabular figures.

## Shape and depth

- Corner radius is 14 px for cards and 9 px for controls.
- There is one soft shadow for floating surfaces.
- Borders are thin and low-contrast. Depth comes from the surface steps, not from heavy shadows.

## Components (`web/src/components`)

| Component | Purpose |
|---|---|
| `Card`, `Modal`, `Empty`, `ErrorBox`, `Spinner`, `Status`, `Toggle`, `TypeBadge`, toasts | `ui.tsx`: base pieces |
| `StatTile`, `Sparkline`, `LineChart`, `RankedBars` | `Charts.tsx`. Single-series charts with a hover tooltip and a table view; thin marks; one axis. |
| `Markdown` | Renders notes: wikilinks become links, callouts become boxes, relationship lines become chips, `[1]`/`[N2]` become citation links, and everything is sanitised with DOMPurify. |
| `Palette` | Command palette, Ctrl/Cmd+K |
| `Icon`, `Logo` | Inline SVG icons; no icon font |

## Layout

- **Desktop:** a 236 px sidebar and a content area. Chat and graph fill the window height.
- **Phone (820 px wide or less):** a bottom tab bar, respecting the iPhone safe areas, and full-height views
  above it.
- **Dashboard:** its modules can be hidden and reordered, and the choice is stored per device.

## Motion and accessibility

- **Motion:** "Reduced motion" in Settings (also on automatically when the operating system asks for it) turns
  off animated transitions and graph easing.
- **Focus:** every control is reachable by keyboard, focus is always visible (cyan ring), and dialogs move focus
  inside when they open, close with Escape and return focus when they close.
- **Labels:** icon-only buttons have `aria-label`s. Charts have a table view.
- **Shortcuts** are listed in Settings:
  - Ctrl/⌘+K opens the command palette.
  - `g` then `h`, `c`, `n`, `g`, `d`, `u` or `s` jumps to a screen.
  - Enter sends a question and Shift+Enter starts a new line.

## Writing

- Plain words, sentence case, no exclamation marks.
- Say what happened and what to do next: "That pairing code is not valid (it may have expired or been used
  already)."
- Provider, cost and privacy are always stated where they apply, for example "No language model (extractive
  mode) · on your computer · no charge".
