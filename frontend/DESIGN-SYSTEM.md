# CORSIA Design System

**Canonical reference for every UI surface in CORSIA.** Read this *before*
touching anything visual. Visual ground truth lives at `/_design`
(`frontend/src/routes/_design/+page.svelte`).

**Last standards refresh:** 2026-07-01. The current native-feel baseline is
the June 11, 2026 Liquid Glass polish pass (`9d1795d4`) plus its reviewer
follow-up (`8a7a7d4e`): Apple-HIG-aligned glass hierarchy, 44pt touch
targets, one-frame press/tap response, haptics, tokenized motion, safe-area
and keyboard contracts, reduced-motion / reduced-transparency / contrast
support, and the live token split in `app-tokens.css` + `app.css`.

---

## TL;DR

- **The chat view is the reference screen (§0).** Each role (row, label,
  status, action, card, accent) has one treatment taken from it. New and
  converted screens match it and never use a treatment §0.2 lists as out. On
  a screen not yet converted, no §0.2 treatment appears in the area a change
  touches, controls the change keeps there included; the rest of that screen
  keeps its own look until its pass. No addition anywhere may use §0.2
  items 7 and 9 (§0).
- **Use the live primitives** in `frontend/src/lib/components/ui/`: `Button`,
  `Field`, `IconButton`, `Message`, `Modal`, `Section`, `Toggle`.
  Don't roll your own. (`StatePill` still exists; on new and converted
  screens, and in any area a change touches, status is a dot or coloured
  text, never a pill: §0.2.)
- **All design values are tokens** in `frontend/src/app-tokens.css` (imported
  by `app.css`). Never hardcode colors, spacing, type, blurs, radii, motion,
  press behavior, elevations, or scrim alphas.
- **Glass is for chrome, not content.** Sidebars, headers, modals, drawers,
  input chips, popovers — yes. Message bubbles, code blocks, project cards,
  timeline rows — never.
- **Four glass materials** (`--glass-thin / regular / regular-thick / thick`),
  picked by the surface's persistence + focus role. Pair with `--glass-blur`
  and `--glass-rim` (every glass surface needs the rim).
- **Two-repo split:** platform changes commit in the CORSIA code repository,
  not the workspace-document repository.
- If this markdown disagrees with live source, the live source wins and this
  doc must be updated in the same change.
- If a needed primitive variant doesn't exist, **propose adding it** — don't
  build a one-off.

---

## 0. The reference screen: the chat view

**Status:** approved look, 2026-10-15. Every other screen is brought into line
with it, one screen at a time. Until a screen is, anything added to it matches
that screen's own current look, element by element, and moves to §0 only when
the whole screen does, with one limit: no §0.2 treatment appears anywhere in
the area a change touches, including controls the change keeps there
(2026-11-15). That area is the bar, row group, panel or dialog holding what
the change adds or alters. Outside it the screen keeps its look until its
pass. No addition on any screen may use §0.2 items 7 and 9, outside a changed
area included. Where the screen already uses both looks for the
same role (an error as coloured text in one place and a banner in another),
the addition uses §0's. Where an older section below disagrees, it
carries a **Superseded by §0** note at that point, and this section wins.

**Converted screens:** the chat view. A screen counts as converted only once
it is on this list; the PR that adds a new screen, or brings a whole screen
into line, adds it here. Every screen not listed is unconverted.

**What this section is.** For each role on the screen, it gives the treatment the approved chat view
actually draws, with its tokens and the component that draws it. It describes
the approved view and nothing more. A new role is added here when a screen
first needs it, from what that screen gets approved with.

**Two rules decide what's left over:**

- **Frosted is where you act; plain is what you read.** Surfaces that float
  over content and take input (the composer, the Needs-you card) are frosted
  cards. Content you read sits flat on its pane's own surface, with no box.
- **One treatment per role, and one token per meaning.** If two elements do
  the same job, they look the same, whichever component draws them.

### 0.1 Roles

| Role | Treatment | Drawn by |
|---|---|---|
| Pane header | Height `--header-height`. Title `--text-body`, `--fw-semibold`, `--text-primary`. 12px side inset. No bottom line. The chat header is the one glass header over scrolling content: `--header-gradient-top` into `--glass-thin`, `--glass-blur`, `--glass-rim`. | `Header.svelte` `.shell-header`, `.h-title` |
| Page title | Top of a full-page view's content column (Settings sections). `--text-title2`, `--fw-semibold`, `--text-primary`, the row's `--space-2` side inset, `--space-5` below. Hidden on a phone, where the app header names the page. | `SettingsView.svelte` `.page-title` |
| Section label | `--text-footnote`, `--fw-semibold`, `--text-tertiary`, sentence case. No fill, border or rule. | `Pane.svelte` cap label; `SidebarThreadList.svelte` group label |
| List row | Flat on the pane surface: no border or fill at rest. Min height `--list-row-min-height` (38px). Radius `--radius-sm`. Hover `--bg-hover`; selected `--accent-wash`. Label `--text-primary`. | `SidebarThreadRow.svelte`, `PlanTree.svelte` row; `SettingsRow.svelte` |
| Second line | `--text-caption`, `--text-tertiary`. When the line states a status, it takes that status's text colour (Needs you `--amber-text`). | `SidebarThreadRow.svelte` update line; `PlanRowFace.svelte` subline |
| Comment anchor | Text a comment is attached to: 13% --amber wash, 2px 42% --amber underline. While it is being written: 20% wash, dashed 2px --amber. Focused: 26% wash, solid --amber underline. A whole block takes the same amber as an outline. Amber on text means a comment; amber as a dot or text colour stays Needs you. | commentAnchors.css (moved from cm/theme.ts:92-106) |
| Trailing detail and row action | `--text-caption`, `--text-tertiary`. An action is text that turns `--text-primary` on hover, with no button chrome at rest. | `PlanHeadControls.svelte`, `PlanChildControls.svelte`, `AttentionDock.svelte` Answer |
| Status | A dot or coloured text, never a filled badge. Needs you: `--amber` mark, `--amber-text` text. Working: `--status-in-progress`. Done: `--green`. Failed: `--red` mark, `--red-text` text. | `PlanRowFace.svelte`, `SidebarThreadRow.svelte` |
| App-wide status notice | At most one active compact capsule floats over the content, centred under the header. With a document or item open beside the chat or list, it is centred over the chat or list instead: the pane beside it (`data-notice-clear`) takes no room for it, nothing in that pane moves, and the header band over it keeps the header's own height. Where the right panel lies over the column (`--pane-overlay-inset`), the capsule is centred in the part that still shows, so its action stays in reach. Restart takes precedence, followed by connection, then documents that didn't save, then security, which stays until it is dismissed and so would hide the others. A notice that needs the server (a document that didn't save, security's Dismiss) hides while the connection or restart line shows and comes back when it clears. Open and Dismiss can't be pressed for one second after another notice, or another unsaved document, has held their place, their room kept, so a press repeated on the action before doesn't land on them. Several conditions of one kind fold into one line that names the count. Copy: connection "Not connected. Reconnecting…" with Retry from socket loss through authentication on the replacement socket (a first handshake stays quiet until a signed-in user's connection fails); restart "Restarting in 7 seconds", "Restart waits for “<task title>”" (the title shortens in the middle inside its quotes), "Restart waits for 3 things to finish" (every kind of running work in one count, never called tasks, which are plan items) or "Restart waits for running work to finish"; a document that didn't save "Couldn’t save plan.md" (the name shortens in the middle, on one row) or "Couldn’t save 2 documents", with Open, which shows the longest-waiting one in its chat. It stays until the text is saved or changed or its tab closes, and it steps aside at once when that document comes on screen, where the document's own save bar says it (`unsavedDocuments.ts`). It comes, and counts a document, only after the document has been off screen for half a second, so going from a chat to Activity with the same document open doesn't flash it unless the switch takes longer than that. Open takes the line and its room away in one step, before the document is drawn, so the document doesn't move after it appears. The line doesn't come back after the page is reloaded; a failed save shows no toast; security "Security audit found 3 problems" (vulnerabilities and errors counted together) with Dismiss. When the audit can't be read, the headline is “Security audit found problems” and there is no detail row. An expired session is not a notice: the app returns to sign-in, which says the session ended. The strip has `--notice-gap` above and below the capsule (`--space-1` on a wide window; `--space-2` on a phone) and publishes its whole height as `--status-notices-height` (0 with no notice). The header's band (`Header.svelte`, in the header's own material at that width) reaches down by that height once the view has made room, so nothing in the view shows between the header and a notice, at rest or scrolled; on a wide window its mask ramps to fully opaque across the `--notice-gap` under the header and stays opaque behind the notice (the header itself keeps its 0.95), so no faint glyph shows beside a notice. Views use a separate reading inset. It stays fixed while anything in the view scrolls, while a finger or mouse button is down on the view, and while focus is in a floating card (`ui/Popover`) over a document that has the whole view, where the card would otherwise move with what lies under it. A view with its own controls under the header (`data-notice-controls`, the image viewer's bar) doesn't wait for the card, because the notice would cover those controls for as long as the card is in use. The view counts as at rest in the first frame after 150 ms with none of these. Until then only the capsule floats over the top of the view, the band stays at the header so the controls beside the capsule can be seen, and an open card can cover part of the notice. The shell then changes the inset and compensates the current scroll offset in one step to keep the reading line steady. A person can scroll up to reveal content covered when a notice arrives. If a notice that clears or gets shorter by itself would move the reading line at the top, the reading inset stays until scrolling can absorb it or the person changes views. When a notice leaves, its header band goes with it and the reading inset closes only after every capsule still fading has gone, including one that gave way to another, so text never moves through the fading words. At the top, Dismiss then closes the space in one step once the view is at rest. A failed Dismiss keeps the notice and shows an error toast below it. The toast closes when the security notice goes unless keyboard focus is in the toast. A Dismiss that fails after the notice has gone shows nothing. An image zoomed taller than its pane keeps the detail on screen where it is, through its own vertical pan. Any other image has no vertical pan to use: it stays centred from top to bottom in the room that is left, so it moves by half the inset (up to all of it when the image no longer fits that room), and a fitted image limited by height gets smaller. The document editor keeps its own reading position. At the start, while nobody is in the text, its title moves with the notice and the scroll offset stays at zero. With the cursor or a selection in the text, the text stays still instead and the title goes under the header, but never the line the person is in; a document that fits its pane gets just enough room to scroll for this (`documentReadingPlace.ts`), given back when the notice goes. Width up to `--notice-max-width` (480px) less `--space-4` each side; on a phone the column less `--space-3` each side. `--bg-elevated`, a `--hairline` `--border`, `--radius-pill`, `--glass-elevation-1`; never a tinted or full-width bar. The capsule's minimum height is `--notice-action-height` + 2 × `--space-1` + its border, with or without an action. Left to right: a 14px mark (spinner in `--amber` while reconnecting, spinner in `--accent` while restarting, warning triangle in `--red-text` for security and for a document that didn't save), the `--text-subhead` `--text-primary` headline (wraps when the full headline needs more room), then its action as `--accent-text` text, `--notice-action-height` tall (a small button's 28px on a wide window, `--touch-target` on a phone; on a wide window where touch is present its pressable area is still `--touch-target` tall, inside the strip), `press-tint` feedback and a 2px `--accent` focus outline. A drawer covering the main column takes its notice actions out of the tab order. When a notice leaves, or turns to another unsaved document, with keyboard focus on its action, focus rests on the notice strip, where no key acts, so a repeated Enter can't press another notice's action or send a draft. A readable audit adds a detail line in `--text-caption` `--text-secondary` with its day, “Report:” and the path. `MiddleName` keeps the full file name while shortening the path. The detail takes the room under the action when it needs more space for the file name. The capsule enters with `dropIn` and fades up on exit. Both use `--dur-tight` and `--ease-entrance` to match the strip, with Reduce Motion respected (§2.7.5). Security and a document that didn't save are `role="alert"`; connection is a polite `role="status"`; restart's live region holds only "Restarting" while counting down, so the countdown is not announced every second. The notice wrapper registers `use:toastTopSurface` using its laid-out box, so toasts sit below the notice's settled position throughout its entrance. | `StatusNotices.svelte`, `statusNoticeLines.ts` |
| Accent | One accent. The default is project blue (`--accent`). A project's own colour replaces it through `accentRoles`, which steps text to 4.5:1 and picks the ink. Use the role tokens (§2.1): `--accent` for focus and selection marks, `--accent-text` for text, `--accent-fill` with `--accent-on-fill` ink for a solid fill, `--accent-line` for a border, `--accent-wash` for a wash. Never a hex. | `app-tokens.css`; `+layout.svelte`; `utils/projectColors.ts` `accentRoles` |
| Lines | Only at pane edges: 1px `--border-subtle`. A floating card's edge is 1px `--border`. No line between items inside a pane. | `Sidebar.svelte`, `PaneShell.svelte`, `ArtifactTabStrip.svelte` `.strip` |
| Frosted card (where you act) | `--glass-thin`, 1px `--border`, `--radius-xl`, shadow `--glass-rim, --shadow-chip`. The composer adds `--glass-blur`. | `InputBar.css` composer; `AttentionDock.svelte` `.dock-bar` |
| Buttons | The `Button` and `IconButton` primitives. A text action wherever one will do. A solid accent `Button` only for a surface's one committing action (for example, Answer). Icon buttons are `sm` 24px or `md` 32px. | `ui/Button.svelte`, `ui/IconButton.svelte` |
| Composer chips | No fill and no border. Padding 4px 6px, `--radius-sm`. The model label is the accent colour, never grey; when no model is ready it turns `--amber` (`--amber-bg` on hover or open), the one state that departs from the accent. Effort is a caption in the accent. Context is `--text-secondary`, then amber, then red. | `InputBar.css` chip rules |
| Text field | One shape for every free-text control, select and code box: 1px `--border`, `--radius-sm` (the buttons' corners, so a field and its Cancel and Save match), transparent fill, `--text-input` font, `--space-7` tall, 44px (`--touch-target`) on a touch screen (a textarea grows to about six lines, then scrolls; the radius stays `--radius-sm` at every height). Never a capsule. An inline rename inside a list row is the one exception: `--radius-2xs`, by the concentricity rule (§2.3). Focus: `--accent` border and a 3px `--accent-wash` ring. Error: `--red-text` border. Disabled: 50% opacity. On a pane the field takes the composer chip's glass fill (`chip`); inside a card or sheet it has none (`nested`). | `ui/text-field.css`; `ui/Field.svelte` `variant`; `DecisionChip.svelte` (`.text-field` class) |
| Row menu | Opens on right-click, long-press or Shift+F10 through the shared row menu. A row never draws a `⋯` button. The same item has the same menu wherever its row appears: set aside, then the moves only that place has, then finish, with the action that gives it up last. A line separates the groups, and an empty group isn't drawn. From the moment its menu is asked for until it closes, the row takes the pressed colour, `--bg-active`, unless it already has the selected colour. Activity and plan rows draw this today; file, settings, account and model rows carry the same `data-menu-open` attribute but don't draw it yet. | `ui/rowMenu.svelte.ts` `createRowMenu` (used by `ArtifactRow.svelte`, `plans/taskMenu.svelte.ts`); `Sidebar.svelte`; groups in `activity/askMenu.ts`, `plans/PlanTaskMenu.svelte` |
| Project mark | A `--project-mark-size` (9px) dot in the project's colour with the `--project-mark-ring` (8% `--text-primary`) ring, and no text. An avatar's ink comes from `inkOn`. | `Pane.svelte`; `SettingsRow.svelte`, `SettingsGroup.svelte`; `ui/Avatar.svelte` with `utils/contrast.ts` `inkOn` |
| Artifact tab | A `--radius-pill` chip, `--text-footnote`, medium weight, `--text-tertiary`. Hover `--bg-hover`; active `--bg-active` with `--text-primary`. No border. | `ArtifactTabStrip.svelte` |
| Time | Formatted only by `lib/time.ts` (`relLabel` for recency, `formatMoment` for plan times). Never formatted inside a component. | `time.ts` |
| Spacing | `--space-*` tokens. A raw px value is allowed only where this table names one. | `app-tokens.css` |

### 0.2 Treatments that are out

These are the old treatments the chat view removed. Review refuses them on
new and converted screens, and on an unconverted screen anywhere in the area
a change touches, controls the change keeps there included. Outside a changed
area, an unconverted screen keeps them until its pass. No addition on any
screen may use items 7 and 9.

CI's design-token ratchet (`scripts/design_token_ratchet.py`) detects only
part of this, and only stops a file's count from rising: borders of 2px or
more and `box-shadow` values that aren't tokens (item 7), and buttons
whose label is an ellipsis or whose `aria-label` or `title` says "more
actions" or "more options" (item 9). Every other item, and any
instance the scan can't see, is caught in review:

1. A box around content (a border, tint or shadow) that isn't a pane, an input or a frosted card.
2. A tinted alert banner.
3. A divider between items inside a pane.
4. A filled badge or pill holding a count or a status.
5. A filled or outlined button where a text action would do.
6. A decorative icon in front of a label.
7. A heavy border or a drop shadow.
8. Two or more colours for one meaning.
9. A `⋯` button on a row.

### 0.3 Known gaps inside the reference screen

The approved view still has members that differ from their role. They're
recorded here so no one copies them; they're not a reason to change the
approved look on its own. **Owner:** Product Experience. **Trigger:** each gap
is fixed in the coherence pass of the screen that draws it (Settings is
first), or sooner in any change that touches its component; the fix removes
its line here.

- Row insets: sidebar row `7px 10px`, plan row `6px 8px`. The artifact and document rows have no minimum height, and the document row has a 24px left inset and a 2px accent edge when selected.
- Section labels: the artifact lane uses raw weight `600`. The document source label is caption, bold and uppercase. Every label's padding differs.
- Second line: the artifact and document rows use `--text-footnote`.
- Status: the child-plan dot shows working in `--blue`, not `--status-in-progress`. `--status-done` and `--status-failed` aren't used for row status.
- Pane headers: the right pane's side inset is 18px. The leaf tab strip pads `0 6px 0 10px`.
- Local icon button sizes: 28px (tab collapse) and 36px.
- The Needs-you card has no `--glass-blur`; the composer does.
- Raw spacing values off the 4px scale: 1, 2, 3, 5, 6, 7, 9, 10, 11, 13, 14 and 18px.

---

## 1. Philosophy

1. **Apple-HIG-aligned, content-first.** Liquid Glass is *the navigation /
   control layer*. Content sits below it on solid surfaces and the glass
   layer recedes when the user is reading or creating.
2. **Tokens → primitives → consumers.** One-way dependency. Tokens live in
   `app-tokens.css`; global mechanics live in `app.css`; primitives live in
   `ui/`; consumers compose them. Never invert the chain (consumer-defined
   tokens, consumer-overridden primitive styles, etc.).
3. **If it's not in `/_design`, it shouldn't exist in code.** The
   kitchen-sink route is the visual contract. New variants land there first.
4. **Tweaks ripple.** Every consumer of a primitive picks up the change.
   This is the whole point. Don't duplicate the primitive's styles.
5. **Loud failure over silent fallback.** If a token is missing, fail
   visibly; don't add a hex fallback inside `var()`. Color/theme fallbacks
   inside `var()` are forbidden (numeric fallbacks like `var(--radius-xs, 4px)`
   are fine).
6. **Era prefixes are retired.** `v7-`, `v054-` were two short-lived
   conventions during the consolidation. They are gone:
   `grep -r "v7-\|v054-" frontend/src/` should stay empty.

---

## 2. Tokens

Tokens are defined in `frontend/src/app-tokens.css` and imported by
`frontend/src/app.css`. Two themes: dark (default, `:root`) and light
(`[data-theme="light"]`). `app.css` owns global element resets, markdown,
accessibility media queries, press behavior, and app-wide mechanics.

### 2.1 Color — semantic palette

The accent is a family of **role tokens**: CORSIA blue by default, and under a
project scope every role is derived from the project's colour
(`accentRoles()` in `src/lib/utils/projectColors.ts`). The categorical hues are
**purple / teal / sky / amber**, each with `--{name}`, `--{name}-bg` (tint) and
`--{name}-line` (border).

| Token | Role | Dark | Light | Notes |
|---|---|---|---|---|
| `--accent` | Accent: selection, focus, links, active state | `#60a5fa` | `#2563eb` | |
| `--accent-hover` | Hover/emphasis | `#93c5fd` | `#1d4ed8` | |
| `--accent-text` | Accent text | `var(--accent)` | `#1d4ed8` | Reaches 4.5:1 on every pane. |
| `--accent-wash` | Subtle fill | `rgba(96,165,250,0.08)` | `rgba(37,99,235,0.10)` | Buttons, pills, hover, focus rings. |
| `--accent-line` | Border tint | `rgba(96,165,250,0.28)` | `rgba(37,99,235,0.32)` | Pill / button borders. |
| `--accent-fill` / `--accent-on-fill` | Solid fill and the ink on it | `var(--accent)` / `#0a0a0b` | `var(--accent)` / `#ffffff` | Send button, user bubble, swipe action. |
| `--purple` | Categorical violet: identity and kind colours | `#8b5cf6` | `#7c5cf6` | Never the accent. `--purple-2`, `--purple-text`, `--purple-bg`, `--purple-line` alongside. |
| `--teal` | Local-source accent | `#2dd4bf` | `#0d9488` | Used for local model surfaces. |
| `--teal-bg` | | `rgba(45,212,191,0.10)` | `rgba(13,148,136,0.08)` | |
| `--teal-line` | | `rgba(45,212,191,0.28)` | `rgba(13,148,136,0.32)` | |
| `--sky` | Info / cloud-source accent | aliased to `--blue` `#60a5fa` | `#2563eb` | Do not reach for `--blue` directly. |
| `--sky-bg` | | `rgba(96,165,250,0.10)` | `rgba(37,99,235,0.08)` | |
| `--sky-line` | | `rgba(96,165,250,0.28)` | `rgba(37,99,235,0.32)` | |
| `--amber` | Attention / warning | `#f59e0b` | `#d97706` | Hue differs across themes (intentional — improves light-mode readability). |
| `--amber-bg` | | `rgba(245,158,11,0.10)` | `rgba(217,119,6,0.08)` | |
| `--amber-line` | | `rgba(245,158,11,0.28)` | `rgba(217,119,6,0.32)` | |
| `--green` | Positive / success | `#34d399` | `#34d399` | |
| `--green-bg` | | `rgba(52,211,153,0.08)` | `#f0fdf4` *(solid!)* | Light-mode value is solid hex, not rgba — known wart, do not "fix" without a sweep. |
| `--green-border` | | `rgba(52,211,153,0.25)` | `rgba(34,197,94,0.3)` | |
| `--green-text` | | `#34d399` | `#16a34a` | Use this for green-on-green-bg text. |
| `--red` | Destructive / error | `#f87171` | `#f87171` | `--red` is for fills, borders and icons; red text uses `--red-text`. |
| `--red-bg` | | `rgba(248,113,113,0.08)` | `#fef2f2` *(solid)* | |
| `--red-bg-hover` | | `rgba(248,113,113,0.14)` | `#fee2e2` *(solid)* | |
| `--red-text` | Red text | `var(--red)` | `#b91c1c` | Readable on `--red-bg` and the plain surface in both themes. |

**Anti-patterns:**
- ❌ Reaching for `--blue` directly, or `--purple` for the accent. Use the
  `--accent*` roles for the accent and `--sky` for info.
- ❌ Inline `rgba(...)` because you "need a custom accent opacity". Use
  `--accent-wash` / `--accent-line` or `color-mix(in srgb, var(--accent) X%,
  transparent)`.
- ❌ Defining a per-component fallback like `var(--bg, #fff)` — define the
  token in `app-tokens.css` instead. Color/theme fallbacks inside `var()` are
  forbidden by the "CSS Variable Convention" rule in `FRONTEND.md`.
- ❌ `--orange` (`#fb923c`) — defined but currently used only as a fallback
  in `MessageList`. Don't reach for it; use one of the canonical hues.

### 2.2 Surfaces

| Token | Role | Dark | Light |
|---|---|---|---|
| `--bg-primary` | Page bg, chat content | `#0a0a0b` | `#ffffff` |
| `--bg-secondary` | Elevated panels, sidebars, headers (solid form) | `#141416` | `#f8f8fa` |
| `--bg-tertiary` | Inputs, code blocks, secondary cards | `#1c1c1f` | `#f0f0f2` |
| `--bg-surface` | Cards (alias to secondary) | `#141416` | `#ffffff` |
| `--bg-elevated` | Cards (alias to tertiary) | `#1c1c1f` | `#ffffff` |
| `--bg-hover` | Hover states for clickable rows | `#242428` | `#e8e8ec` |
| `--bg-active` | Pressed / selected states | `#2a2a2f` | `#e0e0e5` |
| `--border` | Default borders | `#2a2a2f` | `#d8d8de` |
| `--border-subtle` | Hairlines, less-prominent dividers | `#1f1f24` | `#ececf0` |
| `--text-primary` | Body, headings | `#e8e8ed` | `#1a1a1e` |
| `--text-secondary` | Labels, secondary copy | `#8e8e93` | `#6e6e73` |
| `--text-muted` | Alias to secondary | `#8e8e93` | `#6e6e73` |
| `--text-tertiary` | Hints, captions, ghost-button color | `#636366` | `#9e9ea3` |

### 2.3 Borders & radii

| Token | Value | Use |
|---|---|---|
| `--radius` | `12px` | Modals, major containers, drawers |
| `--radius-sm` | `8px` | Buttons, every text field, select and code box (§0.1 Text field), code-block wrappers, cards |
| `--radius-xs` | `6px` | IconButton, StatePill, Message banner |
| `--radius-2xs` | `4px` | Micro chips, badges, kbd hints |
| `--radius-lg` | `16px` | Large cards (pairs with `--lg-card-radius: 14px`) |
| `--radius-xl` | `24px` | Floating input chip |
| `--radius-pill` | `999px` | Capsule pills |
| `--radius-circle` | `50%` | True circles (dots, FAB, avatar) |

Raw radius px is retired (native-feel pass): single-value radii reference
the ladder. Asymmetric corner sets (`18px 18px 4px 18px` bubbles,
directional rails) are geometric shapes, not ladder values — they stay
literal.

**Concentricity rule.** Inner radius = outer radius − inner padding. Modal
(12) with 18px padding hosts inputs at 6 (Field) — that lands the inputs
visually centered inside the panel curve. Sidebar has no outer radius (full
height); items inside it use 6.

### 2.4 Spacing

CORSIA has a formal spacing scale. New layout uses `--space-1..8`; raw
numbers are only acceptable for one-off geometric shapes that do not express
layout rhythm.

| Stop | px | Where used |
|---|---|---|
| 1 | 4 | icon gaps, micro-spacing |
| 2 | 8 | tight gaps, list gaps, card stack-spacing |
| 3 | 12 | standard internal spacing, message bottom-margin |
| 4 | 16 | section padding, drawer body padding, gap between cards |
| 5 | 20 | settings-card horizontal padding (legacy: 20 24) |
| 6 | 24 | settings-card horizontal padding (target), section header bottom margin |
| 7 | 32 | empty-state padding, page-level breathing room |
| 8 | 48 | hero padding, page top margin |

**Do** stick to this scale when adding new layout. **Don't** mix 5/10/14
into the rhythm. If a touched surface still has off-scale padding from older
work, clean that surface while you are there or document why the value is a
geometric exception.

### 2.5 Glass materials

Apple's HIG defines four material levels by opacity. CORSIA mirrors them:

| Token | Dark opacity | Light opacity | Use |
|---|---|---|---|
| `--glass-thin` | 60% | 78% | **Fleeting / floating overlays.** Title bars, app headers, input chip, ephemeral popovers. Content scrolls under cleanly; blur dominates over fill. |
| `--glass-regular` | 68% | 84% | **Drawers, slide-outs, panels.** Surfaces that overlay content with their own dense info. (TimelinePanel, WorkingMemoryPanel.) |
| `--glass-regular-thick` | 72% | 88% | **Modals, dropdowns, popovers.** Focus surfaces — readability matters. (Modal.) |
| `--glass-thick` | 80% | 90% | **Sidebars, persistent navigation.** Always-visible surfaces with high readability demands. (Sidebar.) |

All four are computed via `color-mix(in srgb, var(--bg-secondary) X%,
transparent)`. They tint with whatever the secondary background is — single
source of truth for dark vs. light.

**Pick by persistence + focus.** Persistent and readability-critical →
thick. Focus surface (user is *inside* it) → regular-thick. Drawer over
content → regular. Floating, fleeting, content-scrolls-under → thin.

**Solid (no glass)** is not optional for *content* surfaces. Message
bubbles, code blocks, project cards, timeline rows must stay solid
(`--bg-primary` or `--bg-secondary`) — never become glass.

### 2.6 Glass mechanics

```css
/* Dark mode */
--glass-blur: blur(40px) saturate(180%);
--glass-rim:  inset 0 1px 0 rgba(255, 255, 255, 0.05);

/* Light mode */
--glass-blur: blur(40px) saturate(118%);
--glass-rim:  inset 0 1px 0 rgba(255, 255, 255, 0.6);
```

Every glass surface gets all three: a `--glass-*` background, the
`--glass-blur` filter, and the `--glass-rim` highlight as a `box-shadow`.
The rim is the 1px light-catching edge that sells the material — do not skip it.

**Native-feel pass additions** (all per-theme tuned in `app.css`):

| Token | Use |
|---|---|
| `--glass-blur-soft` | `blur(8px) saturate(120%)` — close-to-content overlays (drag-drop, dialog scrims, lightbox) |
| `--glass-scrim` | The one backdrop dim behind focus surfaces (modals 0.28 dark / 0.22 light); drawers reuse it |
| `--glass-elevation-{1,2,3}` | Specular top edge + depth shadow, one `box-shadow` per level: 1 floating chips/popovers · 2 drawers/panels · 3 modals |

```css
/* canonical recipe */
.surface {
  background: var(--glass-thin);
  backdrop-filter: var(--glass-blur);
  -webkit-backdrop-filter: var(--glass-blur);
  box-shadow: var(--glass-rim);
  border: 1px solid color-mix(in srgb, var(--border) 60%, transparent);
}
```

**Why saturate is `180%` dark and `118%` light.** Saturating a near-white
surface over a colorful or dark wallpaper pulls the bg toward whatever's
behind, producing a "darkish hue" effect. Dropping saturate sharply in
light mode preserves the light-glass read.

**Why the rim flips opacity (0.05 → 0.6).** The dark-mode rim is barely-
visible white; in light mode the rim has to be much stronger to show on a
near-white surface. Apple's glass sells its refractive edge with this
highlight.

**Performance budget.** Apple HIG: ≤ 4 compositing layers per screen, blur
≤ 40px on phone surfaces (≤ 60px desktop). CORSIA's `40px` is at the
iPhone ceiling. Don't go higher. *Do* go lower (8–20px) for close-to-
content overlays — but introduce a token for it (current hardcoded 2px /
8px overlays are flagged in §8.1).

### 2.7 Motion & transitions

Named easing curves, a duration scale, and a small library of named
transition patterns choreographed across surfaces. `--ease-*` and
`--dur-*` are REAL TOKENS as of the native-feel pass — consumers
reference them; inline `cubic-bezier(...)` or raw durations are a
review failure. The ladder: `--ease-snap / -material / -ios-sheet /
-entrance / -spring` and `--dur-tight 120ms / -standard 220ms /
-drawer 320ms / -spring 380ms / -hero 460ms / -hero-plus 600ms`.
`--ease-spring` defaults to a back-out cubic-bezier and upgrades to a
CSS `linear()` spring (≈6% overshoot) under `@supports`; for JS-driven
Svelte transitions use `backOut` at the matching duration. The rule
covers transitions and entrance motion — **ambient loop periods**
(spinners, pulses, shimmer ≥800ms) are rhythm, not motion classes, and
stay literal.

**Transitions are part of the design system.** When you add a new
surface or a new state change, pick a *named pattern* from §2.7.3. If
no pattern fits, propose one — don't invent a curve / duration / shape
in-line.

#### 2.7.1 Easing curves

| Token | Curve | Where used |
|---|---|---|
| `--ease-snap` | `cubic-bezier(0.2, 0, 0, 1)` | Button + IconButton state changes (100ms); tight UI feedback. Source: `ui/Button.svelte:59`, `ui/IconButton.svelte:46`. |
| `--ease-material` | `cubic-bezier(0.4, 0, 0.2, 1)` | Sidebar collapse width transition (250ms). Source: `Sidebar.svelte:189`. |
| `--ease-ios-sheet` | `cubic-bezier(0.32, 0.72, 0, 1)` | Mobile drawer transform (320ms); swipe-row snap. The iOS sheet curve. Source: `Sidebar.svelte:259`. |
| `--ease-entrance` | `cubic-bezier(0.22, 1, 0.36, 1)` | Login fade-rise (380ms); phone `main` slide when the rail or pane opens and closes (`--dur-spring`). Pronounced ease-out with no overshoot. Source: `LoginScreen.svelte`, `HomeShell.svelte:339, 374`. |
| `--ease-cubic-out` (Svelte built-in) | `cubicOut` ≈ `cubic-bezier(0.33, 1, 0.68, 1)` | Auth gate ↔ app cross-fade (320 / 460ms). Source: `+page.svelte:39, 347–354`. |

**Note on auth-fade curve drift.** `Sidebar.svelte:255` comment claims
the auth fade uses the iOS sheet curve. The auth fade actually uses
Svelte's `cubicOut`. The two are visually similar (both ease-out tails)
but not identical. Either align the auth fade to `--ease-ios-sheet` or
fix the comment — flagged in §8.7.

#### 2.7.2 Duration scale

| Class | Range | Use |
|---|---|---|
| Tight | 100–160ms | Button / IconButton hover; hover bg; modal backdrop fade |
| Standard | 200–250ms | Modal fly-in (200ms); sidebar collapse width (250ms) |
| Drawer | 320ms | Mobile drawer present / dismiss; swipe snap; auth-gate exit |
| Hero | 380–460ms | Auth gate enter (460ms / 200ms delay); login fade-rise (380ms / 220ms delay) |

Avoid mid-band oddballs (270, 420ms etc.) — pick the class that matches
the surface's role in the user's attention.

#### 2.7.3 Named transition patterns

Reusable choreography. Currently inlined at call sites; a future round
can extract these as Svelte transition factories or
`useTransition()` helpers. Each entry is a contract — when you add a
new instance of the same surface type, **match the pattern**.

**Modal entrance / exit.** Backdrop `fade` 160ms; content `fly` y:8px /
duration 200ms. Both use Svelte's default ease. Source:
`ui/Modal.svelte:50–53`.

**Drawer slide (mobile sidebar, swipe sheets).** Transform-only, 320ms,
`--ease-ios-sheet`, with `will-change: transform`. Mobile drawers
should *only* animate transform — never width / opacity / margin.
Source: `Sidebar.svelte:259`.

**Sidebar collapse (desktop).** Width transition 250ms
`--ease-material`. Note: the only place Material curve is used. Drawer
transforms use `--ease-ios-sheet` instead. Width transitions are
intentionally separated from drawer slides because they animate
*layout* rather than *position*.

**Auth gate ↔ app cross-fade (sign-in).** Auth gate `out:fade
duration: 320, easing: cubicOut`; app `in:fade duration: 460, delay:
200, easing: cubicOut`. The 200ms delay overlaps the gate's exit so the
transition feels like a hand-off rather than a flicker. Source:
`+page.svelte:347–354`.

**Picker → login mark.** The login logo is the living mark (`LivingMark.svelte`,
`entry="none"`): it is drawn at rest, with no grow-in, and moves only through its
ambient flow and pulse. The login screen background still matches the picker's
translucency (`color-mix(--bg-primary 55%, transparent)` + `--glass-blur`) when in
the Tauri shell. Source: `LoginScreen.svelte`.

**Picker → login fade-rise (form).** Card content (h1 / p / input /
button / error) all share a single `fade-rise` keyframe: 380ms
`--ease-entrance` with 220ms delay; opacity 0 + translateY(6px) →
final. The 220ms delay lets the logo settle before the form appears.
Source: `LoginScreen.svelte`.

**Login → home (the new-chat reveal).** Same auth-gate cross-fade
above, terminating in the chat view's `bg-primary` solid surface. No
extra entrance choreography on the chat content — the cross-fade IS the
entrance. The view delivers the user to a clean new-chat empty state;
the InputBar's floating chip and ChatHeader's glass material are the
visual reward. Don't add additional micro-animations on top.

**Button / IconButton state.** `transition: all 100ms --ease-snap`.
Source: `ui/Button.svelte:59`, `ui/IconButton.svelte:46`.

**Disclosure / chevron expand.** Chevron `transform: rotate(180deg)`
0.15s; body uses `fadeIn 0.15s ease` keyframe from `app.css:339`.
Currently four hand-rolled instances (AssistantMessage,
LiveToolActivity, InputBar action sheet, ProjectList) — pending
Disclosure primitive (§4.2) is the intended single source of truth.

**Streaming cursor blink.** `.streaming-cursor` (`app.css:343–351`):
2px wide / 16px tall / `var(--accent)` bg / `animation: blink 1s
infinite`.

**Pulse (thinking / loading indicators).** `pulse` keyframe
(`app.css:340`): opacity 1 ↔ 0.4. LiveToolActivity uses
`pulse 1.4s infinite`; the 3-dot loader uses the same keyframe with
staggered `animation-delay` (0.0 / 0.2 / 0.4s).

**Hover tint (links / list rows / pills).** `transition: background
150ms` (typical). Pure background swap — no transform, no scale. Use
`--bg-hover` for neutral rows; `--accent-wash` + `--accent-line` for
primary pills.

**Page-level navigation.** No global page-transition framework today;
view switches inside `+page.svelte` are flat (no animation). The
auth-gate cross-fade is the lone exception. **Don't add page-transition
libraries** — the flat default is intentional.

**Fold wave (plan tree).** When finished plan rows fold into their
level's "N completed" row, every folding row plays the same three beats:
a check beat (`--dur-tight`), a slide to the bottom of its level
(`--dur-drawer`, `--ease-ios-sheet`), a fold into the count
(`--dur-standard`, scaleY + fade). Rows overlap in one wave: the start
stagger is at most 90ms and tightens so the whole wave ends within
1.8s however many rows fold; rows are never skipped or snapped to save
time. Surviving rows glide from their old place (FLIP). Only a fold the
user watches plays (never a first render); reduced motion shows the
settled state. Source: `plans/foldWave.ts`.

**Swipe gesture commit / cancel** (mobile sidebar rows): rubber-band
0.35× past zone widths, dominance check 1.4× horizontal vs. vertical
to avoid tripping vertical scroll, haptic blip on threshold cross +
commit. Snap on release uses `--ease-ios-sheet` at 320ms.

#### 2.7.4 Animation primitives

Defined in `app.css`. Reuse, don't redefine.

| Keyframe | Path | Use |
|---|---|---|
| `fadeIn` | opacity 0 → 1, translateY(4 → 0) | Disclosure body, dropdown menus, generic in |
| `dropIn` | opacity 0 → 1, translateY(-8 → 0) | Something that comes down from under the header (status notice) |
| `pulse` | opacity 1 ↔ 0.4 | Thinking indicators, loading dots |
| `blink` | opacity 1 ↔ 0 | Streaming cursor |
| `spin` (component-local) | rotate 0 → 360 | Loading spinners (`ui/Button.svelte:125`) |

If a new keyframe is genuinely needed, add it once to `app.css` and
reach for it from any component.

#### 2.7.5 Reduced motion

`@media (prefers-reduced-motion: reduce)` should:
- Disable `fade-rise` (replace with instant opacity-only). The living mark
  draws as a still frame.
- Drop `fly` from modal entrance (keep fade).
- Replace drawer transform-slide with instant.
- Hold ambient `pulse` and `blink` at a static frame (not jarring).

**Implemented globally** in `app.css` (native-feel pass): a
`prefers-reduced-motion` block zeroes animation/transition durations
app-wide (ambient pulse/blink land on a static frame), and
`prefers-reduced-transparency` collapses every `--glass-*` material to
solid `--bg-secondary` with blur off. `prefers-contrast: more`
strengthens both border tokens.

### 2.8 Z-index ladder

| Layer | z-index | Examples |
|---|---|---|
| Content | 0 | Chat panel, drawers' parent shells |
| Sticky chrome | 10 | ChatHeader, AppShellBar, InputBar (`.input-floater`) |
| Drawers | 20–30 | TimelinePanel, WorkingMemoryPanel |
| Drag overlay (chat) | 50 | Drag-drop drop zone |
| Modal backdrop | 100 | Modal `.bg` |
| Cmd palette | 200 (legacy `.dialog-overlay`) | Searchable command surface |
| Lightbox | 1000+ (legacy) | Image viewer |
| Toast / haptic feedback | 9999 | Top-of-stack ephemera |

**Every overlay (scrim, dialog, popover, drawer, menu) mounts through
`use:portal` (`lib/actions/portal.ts`) so it is a child of `document.body`.**
A `position: fixed` layer left inside the chat column or the open document is
clipped to that box in the desktop app's WebKit, and a z-index cannot undo it.
`lib/__tests__/overlay-portal.test.ts` fails on a new fixed layer that neither
portals nor is listed there as not an overlay.

Several legacy values in `app.css` (`.dialog-overlay { z-index: 200 }`)
need an audit for collision with newer modal stack. Out of scope this
round; flagged in §8.

### 2.9 Typography

Font stack: `-apple-system, BlinkMacSystemFont, 'SF Pro Text', 'Inter',
system-ui, sans-serif`. **Platform-correct type ramp** (native-feel
pass) — desktop matches macOS density, mobile (≤768px) tracks iOS
text-style metrics. Raw `font-size` px is retired; components reference
the ramp:

| Token | Desktop | Mobile | iOS style |
|---|---|---|---|
| `--text-caption` | 10.5px | 11px | Caption |
| `--text-footnote` | 11.5px | 13px | Footnote |
| `--text-subhead` | 13px | 15px | Subheadline |
| `--text-callout` | 14px | 16px | Callout |
| `--text-body` | 15px | 17px | Body |
| `--text-title3` | 17px | 20px | Title 3 |
| `--text-title2` | 20px | 22px | Title 2 |
| `--text-title1` | 28px | 28px | Title 1 |
| `--text-input` | 16px | 16px | iOS zoom guard — a mobile media rule floor-lifts every focusable control to ≥16px |

Weight/line-height/tracking ladders (`--fw-*`, `--lh-*`, `--ls-*`)
unchanged. Markdown content uses `--text-callout` and scales down inside
`.live-reasoning-text` / `.reasoning-content` (subhead / 1.5).

**Superseded by §0:** a section label is sentence case, `--text-footnote`,
`--fw-semibold`, `--text-tertiary` (§0.1). The uppercase caps below are the
old treatment, kept until each screen's pass removes them; don't use them on a
new or converted screen.

**Section caps** (PROJECTS, PINNED, CONVERSATIONS, etc. — used by
`Section.svelte` and ad-hoc sidebar headers):
- 9.5–10.5px / weight 700 / 0.10–0.12em letter-spacing / uppercase
- Color: `var(--text-tertiary)` for `Section`; sidebar variants tint
  with `color-mix(in srgb, var(--accent) 55%, var(--text-tertiary))`

**Numeric / monospace:** `'SF Mono', 'Fira Code', monospace` for code,
tool-call names, and IDs.

**Markdown rendering rules** are global in `app.css:235–330`. Apply
`.md-content` to any container holding renderer output; the outer wrapper
handles its own chrome (background, border, max-height). Reasoning chips
override font-size to 13px / line-height 1.5 / `--text-tertiary` color.

### 2.10 Theme overrides — known divergences

| Token | Dark | Light | Status |
|---|---|---|---|
| `--green-bg` | rgba 0.08 | `#f0fdf4` (solid hex) | Known wart. Do not "fix" without a sweep — light-mode solid was a deliberate readability choice. |
| `--red-bg` | rgba 0.08 | `#fef2f2` (solid) | Same pattern. |
| `--amber` hue | `#f59e0b` | `#d97706` | Different hue, not just opacity. Intentional for light-mode contrast. |
| `--blue` (sky base) | `#60a5fa` | `#3b82f6` | Different hue. Intentional. |
| `--accent` | `#60a5fa` | `#2563eb` | Darker blue for light-mode contrast. |
| `--glass-rim` opacity | 0.05 | 0.60 | Flip rationale in §2.6. |
| `--glass-blur` saturate | 180% | 115% | Flip rationale in §2.6. |

### 2.11 Accessibility hooks

The following media queries should be honored in any glass surface:

```css
@media (prefers-reduced-transparency) {
  /* Replace the glass with a solid surface. Apple HIG: Reduce
     Transparency makes Liquid Glass frostier and obscures the
     backdrop. */
  .surface { background: var(--bg-secondary); backdrop-filter: none; }
}
@media (prefers-reduced-motion) {
  /* Disable shimmer / parallax / specular highlights. Static glass
     is still glass. */
  .specular, .shimmer { animation: none; }
}
@media (prefers-contrast: more) {
  /* Solid bg + stronger borders. */
  .surface { background: var(--bg-secondary); border-color: var(--text-primary); }
}
```

**4.5:1 minimum contrast** for body text *over* glass. Test with a busy
backdrop (open Safari behind the Tauri shell, or scroll a colorful chat),
not a blank one. The rule that matters is "after blur" — blurred but
saturated content can pull the text toward unreadable.

### 2.12 Tauri-specific tokens & contracts

Tauri shell (`desktop/src-tauri/`) coordinates with the frontend through
two mechanisms:

1. **Vibrancy.** `tauri.conf.json` sets `windowEffects: { effects:
   ["sidebar"], state: "active" }`. This applies macOS NSVisualEffectView
   *only* to the surface tagged with the `sidebar` material. The window
   itself is `transparent: true`.
2. **`html[data-shell="tauri"]` flag** set synchronously in `app.html`
   *before first paint* (Rust `on_page_load` was too late and produced a
   visible flash). When the flag is present:
   - `--header-height: 44px` (down from 56) so icon-button centers
     (y≈22) align with macOS traffic-light centers.
   - `body { background: transparent }` so vibrancy bleeds through any
     surface using a glass token.
   - `.shell-inset` rule (when sidebar collapsed) pads the chat header /
     `AppShellBar` 88px from window-left to clear the traffic lights.
3. **Chat panel solid bg.** The chat panel renders solid `--bg-primary` on
   top of the transparent body. Vibrancy therefore shows *only* through
   the sidebar — it does not bleed into the chat content area. **This
   coordination is the reason CORSIA's chat content stays readable** even
   though the body is transparent.
4. **Traffic-lights position.** `tauri.conf.json` sets
   `trafficLightsPosition: { x: 12, y: 15 }` to align with our 44px header
   icon centers. Changes here require a Tauri rebuild + new DMG; pure
   config changes don't propagate via web reload.
5. **Drag region.** `data-tauri-drag-region` attribute marks elements
   draggable; the WKWebView custom handler in `lib.rs` listens for this
   attribute and invokes `start_window_drag`. Children that should *not*
   trigger drag (icon buttons, model selector) need `app-region: no-drag`
   in CSS or to swallow `pointerdown`.
6. **Window-controls-overlay (PWA).** The same `data-tauri-drag-region`
   attribute also satisfies the macOS PWA WCO contract — single attribute
   handles both shells.

### 2.13 PWA / mobile contracts

Mobile (iOS PWA) has *no* NSVisualEffectView — nothing behind the page.
Two compensating patterns:

1. **Body pinned to `--bg-primary` on mobile** (`app.css:218–220`). The
   transparent-body trick that lets desktop vibrancy through becomes a
   non-matching color behind the iOS status bar; pinning to primary keeps
   the status-bar bg (driven by theme-color meta) seamless. The installed
   iOS app uses `apple-mobile-web-app-status-bar-style=default`, so the
   system draws the status bar above the page and the page starts below
   it; in that standalone mode `100vh` is the full screen height while
   the layout viewport is shorter, so the shell sizes to `100dvh` under
   `@media (display-mode: standalone)` (`app.css`, `HomeShell.svelte`).
2. **Even frosted bar on the phone header** (`Header.svelte`
   `.shell-header::before` at `max-width: 768px`): `--glass-blur` with one
   flat tint and no gradient or mask:
   ```css
   background-image: none;
   background-color: color-mix(in srgb, var(--header-top-base) 72%, transparent);
   mask-image: none;
   ```
   No mask: WebKit masks the blurred backdrop too, so a fading mask shows
   the unblurred content through the lower header and ends in a hard line.
   Under `prefers-reduced-transparency` the bar is solid
   `--header-top-base`. Replaces the inset rim on mobile (which read as a
   hairline seam between iOS status bar and our chrome).

**Safe-area insets:** `--safe-bottom: env(safe-area-inset-bottom, 0px)`
and `--safe-top: env(safe-area-inset-top, 0px)`. Use these for any
chrome that touches notch / home-indicator zones. ChatHeader grows by
`safe-top`; InputBar bottom padding includes `safe-bottom`.

**Touch targets:** 44×44 minimum on every interactive control on mobile.
14px gaps between adjacent IconButtons (was 6/8px and produced mis-taps).

**iOS sheet curve** for mobile drawers: `cubic-bezier(0.32, 0.72, 0, 1)`
at 0.32s with `will-change: transform`.

**Pressed states (touch response).** Every tappable acknowledges
touch-down within one frame. `app.css` gives all `button`s
the standalone `scale: var(--press-scale)` on `:active` (composes with
positioning transforms); row-shaped buttons opt out by carrying
`class="press-tint"` in markup — ONE central rule whose `!important`
background deterministically beats scoped `:hover`/state backgrounds.
Never hand-roll a scoped `:active` tint; the class is the mechanism
(scaling a full-width row reads as wobble). A row that holds its button beside
other parts, such as a chevron, carries `class="pressable-row"` and takes the
same tint while that button is pressed. `app.html` registers an empty passive `touchstart`
listener (iOS only activates `:active` when a touch listener exists).
The iOS gray tap flash is disabled app-wide; pressed states replace it.

**Keyboard contract.** The composer declares `enterkeyhint="send"`
(return key reads **Send**), explicit `autocapitalize`/`autocorrect`,
and the layout viewport uses `interactive-widget=resizes-content` so
bottom chrome rides the keyboard.

**Overscroll.** `html, body { overscroll-behavior: none }` — the app
shell never rubber-bands as a page; inner scrollers keep their own
momentum.

**Hit-target extension.** Sub-44pt primitives (`IconButton` sm/md,
`Button` sm/md) extend their TAP AREA via an invisible `::after` inset
on touch viewports — visual size unchanged, HIG target met.

**Drawer gesture physics** (`$lib/drawerDrag`, unit-tested): canvas
tracks the finger 1:1; the open edge rubber-bands (×0.15 — small so the
canvas never exposes a seam); release is velocity-aware (a ≥0.5 px/ms
flick commits by direction, else the 40% positional snap); settle uses
`--ease-entrance` at `--dur-spring`. Never an overshooting curve such as
`--ease-spring` on a full-width transform: the overshoot carries `main`
past x=0, so content briefly sits off the left edge and the page scrolls
sideways.

**P3 accents.** Behind `@supports`, the four accent hues upgrade to
`color(display-p3 …)` (same component values, wider gamut — vivid on
OLED). Project-scoped accent reassignment (inline `setProperty` from
`+layout`) wins over the `@supports` block by design.

**Swipe gestures** (sidebar session rows):
- Rubber-band 0.35× past zone widths.
- Horizontal-vs-vertical dominance check 1.4× (so vertical scroll doesn't
  trip the swipe).
- Action zones translate3d outside the wrapper at rest, clipped by
  `overflow: hidden`, so the row stays glass-transparent.
- Haptic blip on threshold cross + commit.

---

## 3. Existing primitives

All in `frontend/src/lib/components/ui/`. Re-exported from
`ui/index.ts`. Demonstrated in every variant at `/_design`.

### 3.1 Modal

`ui/Modal.svelte`. Centered dialog with backdrop, head/body/foot slots.
**Glass material:** `--glass-regular-thick` + `--glass-blur` + 1px
soft border + drop shadow.

```ts
interface Props {
  title?: string;
  size?: 'sm' | 'md' | 'lg';            // 480 / 640 / 800
  role?: 'dialog' | 'alertdialog';       // default 'dialog'
  closeOnEscape?: boolean;               // default true
  closeOnBackdrop?: boolean;             // default true
  ariaLabel?: string;
  ariaLabelledBy?: string;
  onClose: () => void;
  head?: Snippet;                        // override default title + close X
  foot?: Snippet;                        // optional footer (action buttons)
  children: Snippet;                     // body
}
```

**Behavior:** Escape closes (when enabled), backdrop click closes (when
enabled), inner click does NOT propagate to backdrop. Body has
`overflow-y: auto`; modal max-height 86vh on desktop, and on a phone only
the room inside the safe-area padding, so the footer clears the home
indicator. Fade backdrop 160ms, fly content (y: 8px) 200ms.

**Header and footer have no dividers** (§0.2 rule 3); space separates them
from the body. The footer puts every action together at the trailing edge, by
proximity: a choice pair sits side by side where every other modal puts its
commit, so the eye finds the commit in the same place each time. One solid
`primary` `Button` (or `danger` for a destructive commit) is the commit, and
every secondary (Cancel, Back, Close) is a `ghost` `Button`, never an
outlined or secondary-filled one. No `flex: 1` spacer pins Cancel to the
left, in `foot` or in a body action row. A destructive confirm carries no
icon tile: its title says what happens.

**Backdrop is light dim only** — `rgba(0, 0, 0, 0.28)` solid. The modal
panel does the glass; the backdrop just de-emphasizes content. Liquid
Glass principle: the surface IS the focus, not a black scrim over it.

**Every dialog has a name** for screen readers. `title` is the name unless
`ariaLabel` or `ariaLabelledBy` is passed, and the props require one of the
three. A dialog that draws its own `head` passes the text of its heading.

**Do:** Use this for any dialog. Pass `head` only if you need to render a
custom header (icons, multi-line, status). Otherwise pass `title`.

**Don't:** Nest a Modal inside a Modal for confirm-delete (ProjectSettingsView
does this today; works but odd UX). Use a Message inline + Button
variant=danger instead.

### 3.2 Button

`ui/Button.svelte`. Page-level and modal action button.

```ts
interface Props {
  variant?: 'primary' | 'secondary' | 'danger' | 'ghost'; // default 'secondary'
  size?: 'sm' | 'md';                                      // default 'md'
  type?: 'button' | 'submit';                              // default 'button'
  disabled?: boolean;
  loading?: boolean;          // shows spinner, disables click
  ariaLabel?: string;
  title?: string;
  onclick?: (e: MouseEvent) => void;
  children: Snippet;          // text + optional icon Snippet
}
```

**Sizes:** md = 32px h / 13px h-padding / 12.5px font; sm = 28px h /
10px h-padding / 11.5px font.

**Variants:**
- `primary` — locked-on accent tint (`--accent-wash` + line + text). Most
  prominent action on a page or modal foot.
- `secondary` — neutral default (`--bg-secondary` + `--border` +
  `--text-secondary`). Hovers to violet tint.
- `danger` — red tint, `--red-text` label (readable on the tint in both themes). Destructive or override-with-caution.
- `ghost` — transparent, low-attention. Hovers to `--bg-tertiary`.

**Loading state** shows a 12px circular spinner inside the button and
sets cursor:wait.

**Don't:** Roll your own `.btn`/`.btn.sm`/`.btn.danger-sm` (SettingsSystem
still does — flagged in §8.3). Don't add gradient fills or saturated
backgrounds; the system reserves heavy fill for state indicators.

### 3.3 IconButton

`ui/IconButton.svelte`. Icon-only button. **`ariaLabel` is required.**

```ts
interface Props {
  ariaLabel: string;          // required for a11y
  variant?: 'default' | 'ghost' | 'danger' | 'shell';
  size?: 'sm' | 'md' | 'lg'; // 24×24 / 32×32 / 36×36 (44×44 on mobile)
  disabled?: boolean;
  title?: string;
  type?: 'button' | 'submit';
  class?: string;             // forwarded to button (e.g. mobile-hidden)
  style?: string;             // forwarded to button (e.g. dynamic color)
  onclick?: (e: MouseEvent) => void;
  children: Snippet;          // SVG icon — pre-sized to size hint
}
```

**Sizes:**
- `sm` — 24×24.
- `md` — 32×32 (default). Use for close X in modals, drawers, settings.
- `lg` — 36×36 desktop / 44×44 mobile (Apple HIG minimum touch target).
  Use for all **header chrome** controls: ChatHeader toggle/new-chat/
  Working Memory/Timeline; AppShellBar toggle/new-chat.

**Variants:**
- `default` — text-tertiary, hovers to `--bg-hover` + text-primary.
- `ghost` — text-tertiary, hovers color only (no bg).
- `danger` — text-tertiary, hovers to `--red-bg` + red text.
- `shell` — **Frosted glass pill for header chrome.** `border-radius: 50%`,
  `--bg-tertiary @ 60%` fill + full `--border` + `--glass-rim` shadow.
  Sits on a glass backdrop and reads as a control, not a floating SVG.
  Always pair with `size="lg"` in header surfaces.

The icon child must be pre-sized (e.g., 18×18 SVG inside a 36×36 `lg`
button); IconButton doesn't pad.

**Don't:** Build a custom `.icon-btn` class. All five legacy hand-rolled
`.icon-btn` blocks have been migrated to this primitive (ChatHeader,
AppShellBar, TimelinePanel, WorkingMemoryPanel, SettingsView). Don't omit
`ariaLabel`.

### 3.4 Field

`ui/Field.svelte`. Label + slotted control + optional hint / error /
trailing.

```ts
interface Props {
  label: string;
  hint?: string;              // muted helper line below
  error?: string;             // red text below (suppresses hint)
  required?: boolean;         // shows asterisk
  layout?: 'row' | 'stacked'; // default 'row'; auto-collapses on mobile
  variant?: 'default' | 'chip' | 'nested'; // see Variants
  hideLabel?: boolean;        // label stays the accessible name, not drawn
  trailing?: Snippet;         // right-of-control inline annotation
  children: Snippet;          // the control (input/select/textarea)
}
```

**Desktop layout (row):** 140px label col / 1fr control col / auto
trailing col. Mobile (≤720px) collapses to single column.

**Native control styling** (provided via `:global()` selectors): in the
`default` variant, inputs/selects/textareas get `--bg-tertiary` bg,
`--border` border, `--radius-sm` (8px, the Text field corners of §0.1), 32px height, 12.5px font. Focus ring
is 3px `--accent-wash` box-shadow.

**Variants.** `chip` and `nested` draw the Text field role of §0.1 from
`ui/text-field.css`, the one home of its border, radius, focus, error and
disabled rules. `chip` is for a pane (glass fill); `nested` is for a card or
sheet (no fill). Use `hideLabel` where the surrounding UI already names the
field (a comment composer). A control whose own wrapper is a `<label>` (the
decision drawer's Other and Note fields) cannot nest in Field: give it
`class="text-field"` and import `text-field.css`. Those two have no row of their
own: the field spans the option width, a hidden label names it, and a chosen
Other takes the selected-option border (`--accent`) on the field itself, with no
fill, so its background stays the chat composer's; the pick-any Note never does. Multi-line fields use the
`autosize` action.

Native chrome stripped from selects (custom chevron data-URI inside
`Field`) and number inputs (spinners hidden). If a real number-stepper UI
is ever needed, build a `NumberInput` primitive — don't unhide native.

**Don't:** Style inputs outside Field — the `:global()` rules in Field
own that styling. If a use-case needs a non-Field input, document why and
match the visual contract.

### 3.5 StatePill

**Superseded by §0:** show a status as a dot or coloured text (§0.1 Status);
a filled pill holding a status is out (§0.2 item 4). Don't add StatePill to a
new or converted screen; existing ones go in each screen's pass.

`ui/StatePill.svelte`. Small uppercase pill that visualizes a state.

```ts
type State = 'loaded' | 'loading' | 'idle' | 'error' | 'available'
           | 'default' | 'active' | 'success' | 'warning';

interface Props {
  state: State;
  label?: string;             // override the auto-humanized label
  size?: 'sm' | 'md';         // 9px / 10px font
}
```

**State → color mapping:**
- `loaded`, `active` → violet
- `loading`, `warning` → amber
- `error` → red
- `available` → sky
- `success` → green
- `idle`, `default` → neutral (`--bg-tertiary` + `--text-tertiary`)

**Don't:** Build a per-component badge with hardcoded `rgba(...)` (Timeline
does this for active badges — flagged in §8.2). Show the state as a dot or
coloured text (§0.1 Status).

### 3.6 Section

`ui/Section.svelte`. Small-caps header + slotted body. The "card-with-
label" pattern.

```ts
interface Props {
  title: string;
  action?: Snippet;           // right-aligned (e.g., "Edit", a button)
  children: Snippet;
}
```

Title styling: 9.5px / 700 / 0.12em / uppercase / `--text-tertiary`.
**Superseded by §0:** titles on new and converted screens use the §0.1 Section label.
Body uses `display: contents` (no wrapper div).

Use this for a logical grouping inside a modal body or panel. **Not** for
sidebar section caps (PROJECTS, CONVERSATIONS) — those have a slightly
different aesthetic; see §5.2.

### 3.7 Message

**Superseded by §0:** a tinted banner is out (§0.2 items 1 and 2). New and
converted screens state a result as coloured text in the §0.1 Status colours,
with no fill or border. The banner below is the existing primitive, kept until
each screen's pass replaces it.

`ui/Message.svelte`. Inline status banner — pairs with form actions and
modal bodies.

```ts
interface Props {
  variant: 'ok' | 'err' | 'info';
  children: Snippet;
}
```

8px v / 12px h padding, `--radius-xs`, 12.5px font, 12px bottom margin.
`role="alert"` for err, `role="status"` for ok/info. Colors map to
red/green/violet `*-bg` + `*-line`/border + `*-text`.

---

### 3.8 Toggle

For Settings feature flags and other single boolean controls.
`ui/Toggle.svelte`.

```ts
interface Props {
  checked: boolean;
  disabled?: boolean;
  /** Rule-held: muted, focusable, and click-inert with aria-disabled. */
  held?: boolean;
  /** In-flight: full colour and click-inert with aria-disabled. */
  locked?: boolean;
  size?: 'sm' | 'md';
  ariaLabel: string;
  onchange: (next: boolean) => void;
}
```

---

## 4. Pending primitives

Patterns currently rolled-own across the codebase. Each entry below is a
contract a future primitive should satisfy. **Do not add new local variants**
for these jobs. Either add the shared primitive and demonstrate it in
`/_design`, or keep the touched surface on the smallest temporary native
pattern and record why the primitive was not part of that slice.

### 4.1 SegmentedControl

For a choice of two or three options that should read as one control, not
separate buttons. Used today as the `.segmented` class in `app.css`
(Settings › Theme, Sort models in `AddLocalModelSheet.svelte`).

**When it fits, and what to use when it doesn't.** A segmented control
takes 2 or 3 options, each label a word or a short number, and every label
stays on one line at 393px. With four or more options, a set that can grow
(an asked-for value added to the list), or any label that would wrap at
393px, use a select inside `Field` (§3.4; the Text field role in §0.1): one
line at every width, 44px on touch, the native picker on a phone, the
current value shown. A wrapped label inside a segment is never the fix.

```ts
interface Props<T extends string> {
  value: T;
  options: Array<{ value: T; label: string; icon?: Snippet }>;
  size?: 'sm' | 'md';
  fullWidth?: boolean;        // mobile use
  ariaLabel: string;
  onchange: (next: T) => void;
}
```

### 4.2 Disclosure

Replaces four hand-rolled chevron-rotation impls (AssistantMessage,
LiveToolActivity, InputBar action sheet, ProjectList). Drives advanced-
section accordions (ProjectSettingsView) and tool/reasoning expansion.

```ts
interface Props {
  open: boolean;
  label?: string;             // when omitted, header is fully slotted
  size?: 'sm' | 'md';
  onToggle: (next: boolean) => void;
  header?: Snippet;
  children: Snippet;          // body
}
```

Internals: shared 0.15s chevron rotation + fadeIn animation. Single
source of truth for the expand/collapse motion.

### 4.3 EmptyState

Used by both drawer empties (Timeline, WorkingMemory) and list empties
(ProjectList "No projects yet").

```ts
interface Props {
  icon?: Snippet;
  title: string;
  description?: string;
  action?: Snippet;
  size?: 'sm' | 'md';
}
```

Locks padding (32 16 sm / 40 20 md), icon opacity 0.5, text scale.

### 4.4 PanelHeader

The shared "icon + h2 + close X" header used by Timeline, WorkingMemory,
SettingsView, and (somewhat) Modal. Currently three different impls.

```ts
interface Props {
  icon?: Snippet;
  title: string;
  trailing?: Snippet;         // action(s) / IconButton(s)
  onClose?: () => void;       // shows close X if provided
}
```

Locks h2 size, padding 0 16, height `var(--header-height)`,
border-bottom.

### 4.5 Badge

**Superseded by §0** for counts and statuses (§0.2 item 4): on a new or
converted screen, never put either in a badge.

Smaller / less-formal than StatePill — a colored pill that semantically
labels (e.g., "local", "tailscale", "active") rather than visualizing a
state. Today: `entry-badge` (Timeline, hardcoded rgba), `ep-kind` (v7),
`badge` (Settings, color-mix).

```ts
interface Props {
  tone: 'violet' | 'teal' | 'sky' | 'amber' | 'green' | 'red' | 'neutral';
  size?: 'xs' | 'sm';
  label: string;
  icon?: Snippet;
}
```

May be merged with StatePill later if the prop space converges. For now,
spec keeps them distinct: StatePill = state machine; Badge = label.

### 4.6 Tabs

Used by SettingsView (vertical, left-rail nav) and v7 ProviderSettings-
Modal (horizontal, top tabs). Two orientations.

```ts
interface Props<T extends string> {
  value: T;
  tabs: Array<{ value: T; label: string; icon?: Snippet; count?: number }>;
  orientation?: 'horizontal' | 'vertical';
  onchange: (next: T) => void;
}
```

Vertical variant should support a glass background (Settings nav is solid
today — see §8.3).

---

## 5. Surface composition rules

- What the person is looking at never moves, closes or swaps without their action. New data may fill an empty pane, change a count or add a quiet line, but the open item, the scroll position and the row in view stay where they are. One exception: a chat already scrolled to its newest message stays pinned to the bottom as messages arrive.

### 5.1 App shell — Tauri vibrancy contract

The app's outer shell coordinates four moving parts:

1. **Tauri window** is `transparent: true` with `windowEffects: { effects:
   ["sidebar"] }`. macOS NSVisualEffectView paints behind the window.
2. **`body`** is `background: transparent` so vibrancy reaches surfaces.
3. **Sidebar** is `--glass-thick` + `--glass-blur` + `--glass-rim` →
   wallpaper bleed-through.
4. **Chat panel** is solid `--bg-primary` → blocks vibrancy in the content
   area (chat must stay readable over any wallpaper).

**On mobile / PWA:** body pins to `--bg-primary` (no vibrancy behind);
sidebar still uses thick glass but blurs `--bg-secondary` rather than the
desktop. The phone header is an even frosted bar with a flat tint (§2.13).

**`AppShellBar`** is a slim chrome strip used on non-chat views (Settings,
Project) — same drag region + traffic-light inset as ChatHeader, but
hosting persistent shell controls (sidebar toggle, new-chat) so users can
navigate sessions from anywhere.

### 5.2 Sidebars

Material: `--glass-thick`. **Must include `box-shadow: var(--glass-rim)`.**

**Superseded by §0:** sidebar group labels use the §0.1 Section label
(sentence case, `--text-tertiary`, as `SidebarThreadList.svelte` draws it).
The caps below are the older treatment.

Section caps inside the sidebar (PROJECTS, PINNED, CONVERSATIONS) are
unified at 10.5px / weight 700 / 0.1em letter-spacing /
`color-mix(in srgb, var(--accent) 55%, var(--text-tertiary))`. PROJECTS
hover goes full accent. Use these directly; they do *not* compose into
the `Section` primitive (different aesthetic — see §3.6 note).

### 5.3 Headers

`ChatHeader` and `AppShellBar` use `--glass-thin` + `--glass-blur` +
`--glass-rim`. Height = `var(--header-height)` (60 desktop / 64 mobile; 44 Tauri shell — set via `[data-shell="tauri"]`).

**Mobile:** rim suppressed; the bar is an even frosted bar with a flat tint (§2.13).

**Tauri shell:** `:global(html[data-shell="tauri"]) .header.shell-inset`
adds `padding-left: 88px` when sidebar collapsed (clears traffic lights).

**Drag region:** the header container should carry `data-tauri-drag-region`
so users can drag the window from any non-control space. Children that
must NOT initiate drag (model selector, IconButtons) need
`-webkit-app-region: no-drag` (or `app-region: no-drag` standard).

### 5.4 Drawers (right side: Timeline, WorkingMemory)

Both drawers share a layout contract:

- 440px wide desktop, 100vw mobile.
- Header height matches `--header-height` with `padding: 0 16px` + mobile
  `safe-area-inset-top` reservation. Drawer-top edge lines up with main
  header's bottom — no double-stacked-chrome feel.
- Material: `--glass-regular` + `--glass-blur` + `--glass-rim`.
- Backdrop: 25% scrim (compare to Modal's 28%; see §8.1 — pick one).
- Body padding: **16px** (`var(--space-4)`). WorkingMemory currently
  delegates to children (audit §8.2); fix in Phase B.
- Empty state: padding `32px 16px`, icon opacity `0.5`. WorkingMemory
  currently `48px 24px` / `0.4` (audit §8.2); fix in Phase B.

### 5.5 Modals

Material: `--glass-regular-thick` + `--glass-blur` + `--glass-rim`.
Backdrop: 28% black scrim — light dim only, not heavy. Sizes 480/640/800.

**Focus:** Escape closes (default), backdrop click closes (default),
inner click does NOT propagate. `aria-modal="true"`. Modals trap focus
implicitly via the role + structure.

**Foot pattern** for action modals:
```svelte
{#snippet foot()}
  <Button variant="ghost" onclick={...}>Cancel</Button>
  <span style="flex: 1"></span>
  <Button variant="primary" onclick={...}>Save</Button>
{/snippet}
```
Optional `<Button variant="secondary">Test</Button>` between Cancel and
Save when the action benefits from a try-before-commit.

### 5.6 Floating chips (input chip)

`InputBar.svelte`'s outer `.input-floater` is `position: absolute` with
`pointer-events: none` — taps pass through the gap to chat content. The
inner `.input-chip` has `pointer-events: auto` and uses `--glass-thin` +
`--glass-blur` + `--glass-rim` + 24px border-radius + subtle drop shadow.

Two-row layout inside the chip: textarea full-width on top, action row
below (plus / inline effort label / spacer / send). Auto-expanding
textarea height drives a `--input-bar-height` CSS variable via
`ResizeObserver`; FAB and MessageList padding use this var as their
single source of truth.

**Do not** nest a glass surface inside the chip when you can avoid it.
The action sheet that currently expands above the chip uses `--glass-thin`
on a `--glass-thin` floater — works but is borderline glass-on-glass.
Consider solid-elevated for nested layers (§7).

**Pinned unread chip.** One chip above the composer, in the standard chip style, for unread activity the person can't see from where they are (first use: replies to their document comments; next, answers to their chat comments further up the chat). Tapping it lands on the first unread item, marked New, and each tap lands on the next until none are left. It carries the blue New dot (`.ct-new-dot`, `--accent`), the same mark the item carries where it lands; amber stays for needs-you, warnings and loading. It clears by itself once every counted item has been fully on screen for about 1.5 s, has no dismiss, and sits above Needs you, never inside it.

### 5.7 Overlays

| Surface | Current | Recommended | Notes |
|---|---|---|---|
| Drag-drop overlay (chat) | `--glass-scrim` + `--glass-blur-soft` | close-to-content frost |
| Cmd palette | `--glass-scrim` + `--glass-blur-soft` | close-to-content frost |
| Lightbox | `--glass-blur-soft` | close-to-content frost |

Use `--glass-blur-soft` for close-to-content overlays where the full 40px
blur is too aggressive.

---

## 6. Mobile

### 6.1 Touch targets
- Minimum 44×44 on every interactive control.
- 14px gap between adjacent IconButtons (was 6/8 → mis-tap mitigation).
- InputBar send button: 40×40 desktop, 44×44 mobile. Plus button: 32/44.
- ChatHeader/AppShellBar shell buttons: **36×36 desktop, 44×44 mobile**
  via `<IconButton variant="shell" size="lg">`. ✅ Now compliant.

### 6.2 Safe-area insets
Use `--safe-bottom` and `--safe-top`. Examples:
- ChatHeader `height: calc(var(--header-height) + env(safe-area-inset-top))`.
- InputBar bottom padding includes `var(--safe-bottom)`.

### 6.3 Mobile glass header
An even frosted bar replaces the inset rim on the phone header. See §2.13 for the recipe.

### 6.4 Swipe gestures
Sidebar session rows: rubber-band 0.35×, dominance 1.4×, haptic blip on
threshold cross + commit. Action zones translate3d outside the wrapper
at rest (clipped by `overflow: hidden`) so the row stays glass-trans.

### 6.5 iOS sheet curve
Mobile drawers use `cubic-bezier(0.32, 0.72, 0, 1)` at 0.32s (was Material
`(0.4, 0, 0.2, 1)` — felt wrong on iOS).

---

## 7. Anti-patterns

The following are *don'ts*. Violations should be caught in review.

1. **Glass over content.** Message bubbles, code blocks, project cards,
   timeline rows must stay solid.
2. **Glass-in-glass nesting.** A glass dropdown inside a glass modal, a
   glass action sheet inside a glass input chip — at minimum re-evaluate;
   prefer solid-elevated for nested layers.
3. **Hardcoded blur radii.** No `backdrop-filter: blur(2px)` literals.
   Use `--glass-blur` or `--glass-blur-soft`.
4. **Custom buttons / fields / pills.** Use the primitives. If a needed
   variant doesn't exist, propose adding it.
5. **Hand-rolled chevron / disclosure animations.** Disclosure is a pending
   primitive (§4.2). Do not add another local disclosure variant; add the
   shared primitive or use the smallest temporary native `<details>` pattern
   with visible focus treatment.
6. **Mixed gap/margin rhythm.** Don't pair `padding: 12px` with
   `margin-bottom: 16px` on the same axis — pick a rhythm and stick.
7. **Reaching for `--blue`, or `--purple` for the accent.** Use the `--accent*` roles / `--sky`.
8. **Era prefixes (`v7-`, `v054-`).** Retired. Grep should stay empty.
9. **`var(--bg, #fff)` color fallbacks.** Forbidden by FRONTEND.md's CSS
   Variable Convention rule. Numeric fallbacks (`var(--radius-xs, 4px)`)
   are fine.
10. **Defining tokens inside components.** Tokens belong in `app-tokens.css`.
11. **Nesting Modal inside Modal** for confirm-deletes. Use an inline
    confirm line (coloured text, §0.1 Status) + danger button instead.
12. **Skipping the rim** on a glass surface.
13. **Inlining new easing curves and durations.** New transitions pick a
    curve from §2.7.1 and a duration from §2.7.2, or propose adding to
    the table. No one-off `cubic-bezier(...)` literals.
14. **Mid-band durations.** Don't pick 270 or 420ms because they "feel
    right". Pick the duration class that matches the surface's role.
15. **Inventing a new transition pattern when one fits.** Re-read §2.7.3
    before adding a slide / fade / scale / rotate. Match an existing
    pattern; keep muscle memory consistent.
16. **Page-level animation frameworks.** Flat view switches are
    intentional. Don't bring in a global page-transition library or wrap
    `+page.svelte` in animated route transitions.
17. **Animations that ignore `prefers-reduced-motion`.** Every keyframe /
    `transition:` should reduce gracefully. See §2.7.5.

---

## 8. Current Cleanup Backlog

This backlog is current as of 2026-07-01. It is not the source of truth for
the CTX/ownership cutover; it is the design-system hygiene list that prevents
future UI work from rediscovering the same standards gaps.

### 8.1 Already Landed In The Native-Feel Baseline

- `--space-1..8`, `--ease-*`, `--dur-*`, `--press-*`, `--glass-scrim`,
  `--glass-blur-soft`, and `--glass-elevation-{1,2,3}` are live tokens.
- Global tap behavior is live: transparent tap highlight, touch-action
  manipulation, no callout/user-select on controls, and the iOS `touchstart`
  enabler for `:active`.
- Reduced motion, reduced transparency, and increased contrast are handled in
  `app.css`.
- Sidebar, headers, modals, command palette, lightbox, and chat drop overlays
  use the current glass token family.
- `Toggle` is a live primitive.

### 8.2 Still Open

- **Disclosure primitive.** Repeated expand/collapse rows still exist. New work
  must not add another local chevron implementation; add the primitive or keep
  a minimal temporary native `<details>` pattern with focus-visible treatment.
- **SegmentedControl, EmptyState, PanelHeader, Badge, Tabs.** These remain
  pending primitives. Add them only when a real surface needs them, then show
  every variant in `/_design`.
- **Legacy globals.** Global status badges, dialog classes, and settings-card
  classes still predate the primitive system. Migrate only when touching those
  surfaces for product work.
- **Settings density and primitive adoption.** Some Settings surfaces still use
  older local buttons, cards, and dense padding. Bring touched areas onto
  primitives and `--space-*` tokens.
- **Model/provider selector UX.** The selector still needs a product pass for
  truthful provider/model state, token window, readiness, cost/speed where
  available, and mobile/desktop parity.
- **Message/tool/reasoning disclosure.** Tool and reasoning expansion needs one
  shared disclosure treatment and a calmer hierarchy.

### 8.3 CTX Sheet-Specific Gate

The CTX composer sheet is a high-risk transparency surface. It must follow the
same standard:

- categories collapsed by default;
- one clean line per file or dynamic context row;
- no preview bodies, repeated prefixes, raw ids, raw continuity modes, or
  internal provider/preflight rows in the primary sheet;
- rows grouped by user-recognizable source category;
- row actions are either the whole row or an existing/shared primitive, not a
  custom inline button;
- all spacing uses `--space-*`;
- keyboard focus is visible on summaries and row actions;
- delivery/provenance proof belongs in the message/event inspector, not the
  next-turn preview sheet.

---

## 9. References

- **Visual ground truth:** `frontend/src/routes/_design/+page.svelte`
  (live at `/_design`).
- **Token source of truth:** `frontend/src/app-tokens.css` imported by
  `frontend/src/app.css`.
- **Primitive source:** `frontend/src/lib/components/ui/`.
- **Standards gates:** root `PRODUCT-STANDARDS.md`,
  `PRD-UX-IA-STANDARDS.md`, `PRD-ENGINEERING-ARCHITECTURE-STANDARDS.md`,
  and `UX-REVIEW-GATE-TEMPLATE.md`.
- **Native-feel implementation baseline:** commits `9d1795d4` and
  `8a7a7d4e`.
- **Execution history and design rationale:** git history, and the workspace
  under `shared/`. Current UI requirements come from the approved PRD/AC and the
  standards gates above.

### Apple Liquid Glass external sources

- HIG Materials — https://developer.apple.com/design/human-interface-guidelines/materials
- Liquid Glass overview — https://developer.apple.com/documentation/TechnologyOverviews/liquid-glass
- WWDC25: Meet Liquid Glass — https://developer.apple.com/videos/play/wwdc2025/219/
- WWDC25: Get to know the new design system — https://developer.apple.com/videos/play/wwdc2025/356/
- Practical guidance + accessibility — https://designedforhumans.tech/blog/liquid-glass-smart-or-bad-for-accessibility
- SwiftUI Liquid Glass overview — https://medium.com/@madebyluddy/overview-37b3685227aa

---

## 10. Design Review Rule

Before any user-visible UI change is called ready, review the composed surface
against:

1. the live `/_design` page and UI primitive exports;
2. `PRODUCT-STANDARDS.md`, `PRD-UX-IA-STANDARDS.md`, and
   `PRD-ENGINEERING-ARCHITECTURE-STANDARDS.md`;
3. this design system's token/material/motion/touch rules;
4. a browser proof of the actual shell, not only an isolated component;
5. the user-perspective verdict: less cognitive burden, less noise, no raw
   internals, no duplicate concepts, and no hidden loss of capability.

---

*End of spec. Live at `/_design`. Tweaks to any primitive ripple to every
consumer — that's the point.*
