# `crawl` Operator Console — UI/UX Specification

Grounded in the existing FastAPI target architecture and the workspace codebase ([main.py](file:///D:/Workspace/Projects/Temp/crawl/main.py), [config.py](file:///D:/Workspace/Projects/Temp/crawl/config.py), [capture.py](file:///D:/Workspace/Projects/Temp/crawl/capture.py), [humanizer.py](file:///D:/Workspace/Projects/Temp/crawl/humanizer.py)). Designed in **Operate** mode for a single-monitor `1920×1080` Windows 11 workstation (mouse + keyboard, local HID ownership).

---

## 1. Information Architecture

### 1.1 Desktop Grid Specification (`1920 × 1080` nominal, `100vh` locked shell)

Zero page-level scroll. Panels tile on a `1px` hairline structural grid (`background: var(--border-subtle)`) inside a viewport-locked CSS Grid (`grid-template-rows: 44px 1fr`; `grid-template-columns: 416px minmax(560px, 1fr) 624px`).

```text
+----------------------------------------------------------------------------------------------------------+
| TOP COMMAND & TELEMETRY STRIP (1920px × 44px, fixed)                                                     |
| [■ STOP / ▶ START] | [● THINK 4.2s] | BOOT─WAIT─OPP─ANLYS─[THINK ██░]─DRAG─(PRO)─VRFY | B · 1500 · 10+0  |
|                    |                |                         WS:10fps · Lock:2.14 | [Calib] [☀/☾] [?]   |
+----------------------------+--------------------------------------------+--------------------------------+
| LEFT: GLANCE RAIL          | CENTER: LIVE OPERATIONS                    | RIGHT: WORKBENCH (Tabbed)      |
| 416px fixed (21.7%)        | minmax(560px, 1fr) → 880px (45.8%)         | 624px (32.5%) · [⤢ Expand]     |
|                            |                                            | [Settings*] [Timing] [Policy]  |
| +------------------------+ | +----------------------------------------+ | +----------------------------+ |
| | LIVE BOARD PREVIEW     | | | MOVE LOG & SESSION STATS               | | | ACTIVE TAB PANEL           | |
| | Header: [LM][Grid][PV] | | | KPI Bar: ACPL | Top-1% | p50 | [Hist▾] | | |                            | |
| |        [Pause] 10 fps  | | | Toolbar: [All|Us|Non#1|Err] [JSONL ↓]  | | | Settings:                  | |
| |                        | | |----------------------------------------| | |  Sub-nav: [Controls|YAML]  | |
| |   384 × 384 px Canvas  | | | Ply|SAN |By |Thk |Wt  |Pipe|Rk|ΔEv|Ph  | | |  5 Groups + Timing Dict    | |
| |   (exact 8 × 48px tile | | |  1 |e4  |OPP| —  | —  | —  |— | — |OPN | | |  (scrolls internally)      | |
| |    match to capture.py)| | |  2 |c5  |US |1.4s|1.2s|182m|BK| 0 |OPN | | |                            | |
| |   + SVG move/PV layer  | | |  3 |Nf3 |OPP| —  | —  | —  |— | — |OPN | | | Timing Lab:                | |
| |                        | | |  4 |d6  |US |3.8s|3.6s|204m|#1| 0 |OPN | | |  Presets + Feature Sliders | |
| | [W/B] [09:42 +0] [FEN] | | |  5 |d4  |OPP| —  | —  | —  |— | — |OPN | | |  [A vs B] Histogram + KPIs | |
| +------------------------+ | |  6 |cxd4|US |0.9s|0.7s|190m|FR| 0 |OPN | | |  20-ply AR(1) Sample Table | |
|                            | | |  ... (scrollable, ~68% height)       | | |                            | |
| +------------------------+ | +========================================+ | | Policy Lab:                | |
| | ACTIVE TURN PIPELINE   | | | === 6px draggable horizontal split === | | |  Band Slider (1500..2400)  | |
| | Profile: eff 1538 1.04×| | +----------------------------------------+ | |  3-Phase Rank Prob Bars    | |
| | Think: [██████░░] 4.2s | | | EVENT CONSOLE (220px default, 32px min)| | |  Error-Rate & Caps Table   | |
| | MultiPV: #1 e5 +18 ... | | | [ALL][INF][WRN 1][ERR 0] [/Search][Pin]| | |  Opening Book Path         | |
| +------------------------+ | | 10:42:11.042 INF crawl move=cxd4 ...   | | |----------------------------| |
|                            | | 10:42:14.881 INF crawl verified: cxd4  | | | Sticky Footer (Settings):  | |
| +------------------------+ | | 10:42:22.104 WRN capture grid_lock 1.3 | | | 2 dirty · [Discard][Apply] | |
| | SESSION SUMMARY (88px) | | +----------------------------------------+ | +----------------------------+ |
| | Moves|ACPL|Top-1|MedThk| |                                            |                                |
+----------------------------+--------------------------------------------+--------------------------------+
```

### 1.2 Visual Hierarchy: Focal Order & Primary vs Secondary Surfaces

1. **First fixation (0–300ms) — Top Command Strip**: Run/Stop state, active state-machine phase, and whether `replaying drag` currently owns the physical cursor.
2. **Second fixation (300–800ms) — Left Glance Rail**: Live `384×384` board feed (verifying the tool sees the real position) and the active think countdown bar immediately beneath it.
3. **Inspect surfaces (Center)**: `Move Log + Session Stats` and `Event Console` answer *"what did the tool just do, how long did it take, and why?"* without obscuring the live board.
4. **Configure & Experiment surfaces (Right Workbench)**: `Settings`, `Timing Lab`, and `Policy Lab` stay parked in a dedicated tabbed rail; an **`Expand (Alt+E)`** toggle widens the Workbench to `1504px` (covering Center while keeping the Left Glance Rail pinned) when comparing timing sets or viewing Settings + YAML side-by-side.

### 1.3 Responsive Collapse Tiers (Single-Monitor Windows 11)

| Viewport Width | Typical Operator Window | Layout Behavior |
|---|---|---|
| **`>= 1600px`** | Maximized `1920×1080` | Full 3-column grid (`416px` \| `1fr` \| `624px`). Event Console docked under Move Log. |
| **`1280–1599px`** | Slightly narrower window / 125% Windows DPI scaling (`1536` logical px) | 2-column grid (`384px` Glance Rail \| `1fr` Main). Right Workbench tabs merge into Main (`Moves` \| `Settings` \| `Timing` \| `Policy`); Event Console remains a resizable bottom dock under Main. |
| **`768–1279px`** | **Win+Right half-screen snap (`960px`)** alongside chess.com | 2-column compact (`312px` Glance Rail with `288×288` board \| `1fr` Main). Event Console joins Main's top tab bar (`Moves` \| `Console` \| `Settings` \| `Timing` \| `Policy`) to preserve vertical height; Top Strip collapses the 6-stage pipeline rail and relies on the primary State Pill. |
| **`< 768px`** | Narrow sidecar strip next to large board | Single-column stack: Top Strip (compact) → Live Board (`256×256`) + Turn Bar → Tabbed `Moves \| Console \| Settings \| Labs`. |

### 1.4 Where Calibration Lives: Full-Viewport Modal Overlay

Calibration lives in a **native `<dialog>` full-viewport modal (`calc(100vw - 32px) × calc(100vh - 32px)`)**, opened from the Top Strip (`Calibrate` / `Ctrl+Shift+C`), the empty-board prompt, or the degraded `grid_lock_score` alert banner.

> **Why this layout for an operator:**
> Putting Live Board + Active Turn on the left anchors the operator's gaze to a fixed coordinate regardless of which tab or drawer is open, and sizing the default canvas to `384×384` maps cleanly 1:1 to `BoardReader`'s `8 × 48px` canonical tiles ([capture.py](file:///D:/Workspace/Projects/Temp/crawl/capture.py#L27)). Keeping `Settings` and both `Labs` in an expandable right rail lets you watch live moves while tuning parameters at `1920px`, yet collapses cleanly into a `960px` Win+Right sidecar when sharing the single monitor with chess.com. Calibration *must* be a full-viewport modal rather than an inline panel: shrinking a `1920×1080` screen capture into a `624px` rail reduces scale to `0.32×` (1 mouse px = 3.1 screen px), which guarantees sloppy board borders and `grid_lock_score < 1.4`.

---

## 2. State Communication

### 2.1 Visualizing the 10-State Tool Machine

The 10 states split naturally into **3 lifecycle/exception states** (`stopped`, `bootstrapping`, `error`) and a **6-stage cyclic turn pipeline** (`idle-waiting` → `opponent-thinking` → `our-turn(analysis)` → `our-turn(waiting think time)` → `replaying drag` → `verifying`) with 1 **conditional branch** (`promotion`).

**Visualization pattern: Primary State Pill + Cyclic 6-Stage Turn Rail (both in Top Strip, echoed in Left Turn Card).**

```text
State Pill (always visible):         Cyclic Pipeline Rail (>= 1280px):
[⚡ DRAG · 0.4s · HANDS OFF]         BOOT ── WAIT ── OPP ── ANLYS ── THINK ── [⚡DRAG] ──(PRO)── VRFY
```

| State | Rail Node | Pill Label & Glyph | Semantic Token | Live Detail / Telemetry | Special UI Cue |
|---|---|---|---|---|---|
| `stopped` | All muted | `■ STOPPED` | `--status-idle` | `Ready` | Board preview dims (`opacity: 0.55`) unless passive preview enabled |
| `bootstrapping` | `BOOT` active | `◎ BOOTSTRAP` | `--status-info` | `Scanning start pos (W/B)` | Subtle progress sweep on `BOOT`; tile overlay helper available |
| `idle-waiting` | `WAIT` active | `● IDLE` | `--status-ok` | `Waiting for game/move` | Calm steady dot |
| `opponent-thinking` | `OPP` active | `● OPP TURN` | `--status-idle` | `Elapsed 12.4s` | Neutral cool tone; low visual urgency |
| `our-turn(analysis)` | `ANLYS` active | `◆ ANALYSING` | `--status-info` | `SF MultiPV=5 · 250k nodes` | Indeterminate thin sweep (`120ms`–`300ms` typical) |
| `our-turn(waiting think time)` | `THINK` active | `◷ THINK 4.2/6.8s` | `--status-accent` | `Move e5 · wait 2.6s` | Deterministic progress bar inside rail node + Turn Card |
| `replaying drag` | `DRAG` active | `⚡ DRAG · HANDS OFF` | `--status-input` | `e7 → e5` | **High-contrast signal-orange border** around Top Strip & Live Board (`Corner = failsafe`) |
| `promotion` | `PRO` branch lit | `♛ PROMOTING` | `--status-input` | `Slot: q (modal scan)` | Highlights conditional `PRO` branch between `DRAG` & `VRFY`; keeps hands-off border |
| `verifying` | `VRFY` active | `↻ VERIFYING` | `--status-warn` | `0.4s / 2.5s timeout` | Countdown tick against `verify_timeout`; flashes amber on retry |
| `error` | Dimmed | `✕ ERROR` | `--status-err` | Reason code (e.g. `VERIFY_FAIL`) | Persistent red strip with concrete recovery button (`Retry` / `Reset` / `Recalibrate`) |

> **Why this state visualization for an operator:**
> A badge alone tells you *what* is happening now, not *what happens next*. Pairing the exact State Pill with the spatial turn rail lets the operator anticipate the `THINK → DRAG` transition half a second before `pydirectinput` grabs the Windows cursor—preventing accidental mouse fights on a single workstation. Giving `replaying drag` / `promotion` its own dedicated signal-orange (`--status-input`) token and frame border cleanly separates *"tool owns your HID mouse right now"* from ordinary warnings (`--status-warn`) or fatal faults (`--status-err`).

### 2.2 Per-Panel Empty / Loading / Error Matrix

| Condition | Top Strip | Live Board & Turn Card | Move Log & Stats | Settings | Timing & Policy Labs | Event Console |
|---|---|---|---|---|---|---|
| **Initial Loading** | Neutral `CONNECTING` pill; buttons disabled | Matte charcoal `384×384` skeleton box (no spinner); `Connecting to FastAPI…` | 6 static `28px` skeleton rows + blank KPI dashes `—` | Form skeleton matching group heights | Sliders disabled until `/api/config` hydrates | `Connecting log stream…` |
| **No Calibration Yet** (`calibration.json` absent) | `Start` disabled (tooltip: *Calibrate first*); amber **`Calibrate Board`** CTA highlighted | Dashed 8×8 wireframe guide: `1. Open board · 2. Confirm my_color · 3. Calibrate (Ctrl+Shift+C)` + CTA | Empty state: *No moves recorded. Calibrate and start a game.* | Fully editable; `capture.my_color` highlighted with pre-calibration hint | **100% interactive offline** (tune before first game) | Shows startup `WARN no calibration.json found` |
| **Tool Stopped** (`stopped`) | `■ STOPPED`; primary `▶ Start` button enabled | Last frame frozen at `55%` opacity (`PAUSED`) + optional `1 fps passive preview` toggle | Retains last session rows + aggregates + `Export JSONL` | Fully editable; `Apply & Save` writes immediately without restart warning | Fully interactive | Retains log buffer; shows `INFO session stopped` |
| **WS Disconnected** | High-contrast banner: `WS OFFLINE · Reconnecting in 2s` + `Retry Now`; Start/Stop disabled | Last frame frozen + `STALE +14s` amber corner chip (never masquerades as live) | Preserves buffered rows; dims live KPI dot | **Preserves unsaved draft edits locally**; `Apply & Save` disabled (`Offline`) | Policy Lab stays live (client lerp); Timing Lab shows cached curve + `Server offline` badge | Appends `— WS disconnected HH:MM:SS —` divider; retains buffer |
| **Engine Missing** (bad `stockfish.path` or crash) | Red `✕ ENGINE MISSING` badge; `Start` blocked | Board stream remains inspectable if calibrated; inline red alert strip with `Fix Path →` link | Retains prior session | Auto-expands `Stockfish` group, red error border on `stockfish.path` + resolved path + `Test UCI` button | Policy Lab unaffected; Timing Lab unaffected | Auto-scrolls/highlights `ERROR` with exact resolved path & OS exception |

---

## 3. Design Tokens

### 3.1 Color Palette (Dark Instrument Default + Semantic Light Swap)

Cool-graphite neutral dark ramp (no pure `#000000` black or `#FFFFFF` glare) calibrated for WCAG AA+ at dense `11–13px` typography.

| Token | Role | Dark Instrument (`[data-theme="dark"]`) | Light Mode (`[data-theme="light"]`) | Contrast Target / Notes |
|---|---|---|---|---|
| **Surfaces (5 tiers)** | | | | |
| `--surface-0` | App canvas / recessed wells / log viewport | `#0B0E13` | `#E9EDF3` | Deepest backdrop |
| `--surface-1` | Primary panels (Board rail, Move Log, Workbench) | `#11161E` | `#F6F8FA` | Base panel chrome |
| `--surface-2` | Top strip, panel headers, sticky footers, table headers | `#171D27` | `#FFFFFF` | Secondary elevation |
| `--surface-3` | Interactive controls, inputs, selected row, tabs | `#1E2633` | `#EEF2F7` | Control fill / active surface |
| `--surface-4` | Floating popovers, tooltips, modal frame, hover lift | `#263041` | `#FFFFFF` | Floating layer (+ subtle shadow in light) |
| `--board-bezel` | Matte surround behind JPEG live board | `#14171D` | `#181C23` | **Darkroom bezel stays dark in both themes** |
| **Borders (3 tiers)** | | | | |
| `--border-subtle` | `1px` panel grid seams, table row hairlines | `#1F2735` | `#DCE2EB` | Structural separation |
| `--border-default` | Input strokes, button borders, card outlines | `#2D384B` | `#C2CBD8` | `>= 3:1` on control edges in light |
| `--border-strong` | Hover borders, active splitter, dirty field outline | `#43536E` | `#8C9BB0` | Interactive affordance |
| `--border-focus` | Keyboard `:focus-visible` ring (`2px solid`) | `#38BDF8` | `#0284C7` | Unmistakable keyboard focus |
| **Text (4 tiers)** | | | | |
| `--text-primary` | Primary readouts, SAN, KPIs, active labels | `#E6EDF7` | `#111827` | `> 12:1` on `--surface-1` |
| `--text-secondary` | Form labels, opponent rows, metadata | `#9AA8BD` | `#475569` | `>= 6.5:1` on `--surface-1` |
| `--text-muted` | Timestamps, units, axis ticks, inactive tabs | `#6E7E96` | `#64748B` | `>= 4.5:1` on `--surface-1` |
| `--text-disabled` | Disabled controls, placeholder hints | `#4B586E` | `#94A3B8` | Intentionally subordinate |
| **Accent & Semantic Status** | | | | |
| `--accent` / `-bg` | Primary actions, active tab, slider fill, Rank `#1`, `THINK` | `#38BDF8` / `rgba(56,189,248,.14)` | `#0284C7` / `rgba(2,132,199,.10)` | Single restrained instrument cyan |
| `--status-ok` / `-bg` | Connected, verified, grid-lock OK, `IDLE`, `Start` | `#34D399` / `rgba(52,211,153,.14)` | `#047857` / `rgba(4,120,87,.10)` | Emerald |
| `--status-warn` / `-bg` | Dirty state, `VERIFYING`, grid-lock `< 1.4`, `WARN`, inaccuracy | `#FBBF24` / `rgba(251,191,36,.15)` | `#B45309` / `rgba(180,83,9,.11)` | Amber |
| `--status-input` / `-bg` | **`replaying drag` & `promotion` (HID active — hands off)** | `#FB923C` / `rgba(251,146,60,.18)` | `#C2410C` / `rgba(194,65,12,.12)` | Signal orange (distinct from amber & red) |
| `--status-err` / `-bg` | `ERROR`, engine missing, invalid input, blunder, `Stop` danger | `#F87171` / `rgba(248,113,113,.15)` | `#DC2626` / `rgba(220,38,38,.10)` | Signal red |
| `--status-info` / `-bg` | `BOOTSTRAPPING`, `ANALYSING`, `INFO` chip | `#60A5FA` / `rgba(96,165,250,.14)` | `#2563EB` / `rgba(37,99,235,.10)` | Steel blue |
| `--status-idle` / `-bg` | `STOPPED`, `OPP TURN` | `#8B9AB0` / `rgba(139,154,176,.14)` | `#64748B` / `rgba(100,116,139,.12)` | Neutral slate |
| **Chess / Lab Data** | | | | |
| `--chess-last-move` | Last-move square highlight overlay | `rgba(251,191,36,.32)` | `rgba(245,158,11,.34)` | Crisp over green/brown/blue board themes |
| `--chess-pv-arrow` | Engine candidate / chosen move vector | `rgba(56,189,248,.82)` | `rgba(56,189,248,.82)` | Drawn over board canvas |
| `--lab-series-a` | Timing Lab Set A (active) | `#38BDF8` | `#0284C7` | Solid fill + 1.5px stroke |
| `--lab-series-b` | Timing Lab Set B (comparison draft) | `#F59E0B` | `#D97706` | Dashed/stepped outline + `20%` fill |

### 3.2 Typography, Spacing, Radii & Weights

| Category | Token | Value | Usage |
|---|---|---|---|
| **Font Families** | `--font-sans` | `'Inter', 'Segoe UI Variable', 'Segoe UI', system-ui, sans-serif` | All UI labels, tabs, buttons, headings |
| | `--font-mono` | `'JetBrains Mono', 'Cascadia Mono', 'Consolas', ui-monospace, monospace` | **All numeric readouts, timers, FEN, SAN, Move Table, Event Console, YAML** |
| **Numeric Feature** | `.tabular` | `font-variant-numeric: tabular-nums slashed-zero;` | Mandatory on every ticking counter, clock, table column, and slider value |
| **Type Scale** *(fixed px, no `clamp()`)* | `--text-2xs` | `10px / 14px` (track `+0.06em` uppercase) | Panel eyebrows, axis labels, keycap hints, scope tags |
| | `--text-xs` | `11px / 16px` | Event Console lines, dense badges, field errors, slider bounds |
| | `--text-sm` | `12px / 16px` | Form labels, table cells, secondary buttons, tabs |
| | `--text-base` | `13px / 18px` | Inputs, SAN moves, primary buttons, panel headers |
| | `--text-md` | `14px / 20px` | Modal titles, section group headings |
| | `--text-lg` | `18px / 22px` | Session KPI figures (`ACPL`, `Top-1%`, `p50`) |
| | `--text-xl` | `22px / 26px` | Active turn think countdown / estimated clock |
| **Font Weights** | `--fw-regular` / `--fw-med` / `--fw-semi` | `400` / `500` / `600` | `400` logs/body, `500` controls/tabs, `600` SAN/KPIs/active pill (avoid `700+` halation on dark) |
| **Spacing Grid** | `4px` base | `2, 4, 8, 12, 16, 20, 24px` | `1px` panel seam; `12px` panel padding; `8px` control gap; `28px` dense table row height |
| **Radii** | `--r-none` / `--r-xs` / `--r-sm` / `--r-md` / `--r-full` | `0px` / `2px` / `4px` / `6px` / `9999px` | `0px` tiled panels; `2px` bars/tags; `4px` buttons/inputs/chips; `6px` modals/popovers; `9999px` status dots & slider thumbs |
| **Motion** | `--t-fast` / `--t-base` | `120ms ease-out` / `180ms ease-out` | State transitions only; disabled under `prefers-reduced-motion: reduce` |

### 3.3 Light-Mode Strategy: Single-Sheet Semantic Token Swap

Use a **semantic CSS custom-property token swap via `<html data-theme="dark | light">`** in a single stylesheet (plus `color-scheme: dark light` so native Windows scrollbars and range tracks match), NOT a separate stylesheet.

- **Why token swap**: Zero selector duplication, instant `0ms` toggle persisted in `localStorage`, impossible for dark and light layouts to drift.
- **Non-naive adaptations encoded in the table above**:
  1. Elevation model flips cleanly: dark uses progressively lighter fills (`#0B0E13 → #263041`); light uses crisp `#FFFFFF` elevated bars over a `#E9EDF3` / `#F6F8FA` cool-slate canvas with `1px` `#C2CBD8` borders and a subtle `0 4px 16px rgba(15,23,42,.10)` shadow on `--surface-4` overlays.
  2. Foreground status hues drop 20–30 lightness points (`#34D399 → #047857`, `#FBBF24 → #B45309`) to preserve `>= 4.5:1` contrast.
  3. `--board-bezel` stays matte dark (`#181C23`) in light mode so bright surrounding UI never washes out chess board square contrast.

---

## 4. Component & Interaction Spec Per Panel

### 4.1 Live Board Preview & Active Turn Card (Left Glance Rail)

- **Stream Renderer**: Binary JPEG frames over WebSocket (~10 fps) drawn to a DPR-aware `<canvas>` (`384×384` CSS px at `1920px`) to eliminate `<img>` decode flicker and lock vector overlays pixel-for-pixel.
- **Header Controls**:
  - Overlay toggle chips (`24px` height): `Last Move` (default ON), `PV Arrow` (default ON during `our-turn`), `8×8 Grid` (default OFF; auto-pulses amber if `grid_lock_score < 1.4`), `Pause` (`P`, freezes local preview only; shows `PREVIEW PAUSED` badge).
  - Live frame-rate readout (`9.8 fps`, muted mono).
- **Board Meta Bar** (compact 2-row strip directly beneath canvas):
  - Row 1: `Side to move` chip (`White` / `Black`), `Playing: Black` (`my_color`), estimated clock (`09:42 +0s`, updates after each turn per [main.py](file:///D:/Workspace/Projects/Temp/crawl/main.py#L284-L285)), `Grid Lock` badge (`2.14` green; `< 1.40` amber button opening Calibration).
  - Row 2: Single-line readonly `FEN` readout (`truncate` with tooltip) + 1-click `Copy` icon (`Copied` 1.2s swap).
- **Active Turn Card**:
  - Top line: active `GameProfile` telemetry (`Band 1500 · Eff 1542 · Form 1.08× · Book ≤7`).
  - During `our-turn(waiting think time)`: full-width deterministic progress bar (`elapsed / sampled_think_s`), chosen SAN + engine rank chip, `pipeline_ms`, `wait_s` remaining.
  - MultiPV mini-strip (collapsible, 3–5 compact chips): `#1 e5 +18`, `#2 c5 +12`, `#3 d5 -4` with chosen move outlined in `--accent`.

---

### 4.2 Settings Panel (`Settings` tab in Right Workbench)

Maps 1:1 to [config.py](file:///D:/Workspace/Projects/Temp/crawl/config.py) and `humanizer.TIMING_DEFAULTS` ([humanizer.py](file:///D:/Workspace/Projects/Temp/crawl/humanizer.py#L477-L503)).

#### Field-to-Control Specification

| Group (Apply Scope Tag) | Field | Control Type | Range / Options / Validation |
|---|---|---|---|
| **Stockfish** `[Restarts Engine]` | `stockfish.path` | Mono text input + `Browse…` + `Test UCI` button | Must exist & answer `uciok`; shows resolved path + engine name |
| | `stockfish.threads` | Stepper + Number input | `1..logical_cores` (soft warning if `> physical_cores - 2`) |
| | `stockfish.hash_mb` | Slider (pow-2 snaps) + Number (`MB`) | `64, 128, 256, 512, 1024, 2048` |
| | `stockfish.multipv` | Segmented control (`1\|2\|3\|4\|5\|6\|8`) | Soft warning if `< 5` (`BAND_TABLE` uses 5 rank slots) |
| | `stockfish.nodes` | Log-scale Slider + Number + `Depth-only (0)` chip | `0..2,000,000`; when `> 0`, visually dims `depth` as `(fallback)` |
| | `stockfish.depth` | Slider + Number | `6..30`, step `1` |
| **Capture** `[Hot / Next Game]` | `capture.monitor` `[Restarts Capture]` | Select (enumerated via `mss.monitors`) | `Monitor 1 — 1920×1080 (Primary)`, etc. |
| | `capture.my_color` `[Next Game]` | 2-way Segmented toggle (`White (w)` \| `Black (b)`) | Inline note: *Applies on next bootstrap/game* |
| | `capture.poll_idle_hz` `[Hot]` | Slider + Number (`Hz`) | `5..60`, step `1` |
| | `capture.poll_active_hz` `[Hot]` | Slider + Number (`Hz`) | `10..60`, step `1`; **error if `< poll_idle_hz`** |
| | `capture.settle_frames` `[Hot]` | Stepper + Number | `1..10`; live derived helper (`≈ 200ms @ 15Hz`) |
| | `capture.aim_sigma_px` `[Hot]` | Slider + Number (`px`) | `0.0..12.0`, step `0.5` |
| **Time Control** `[Next Game]` | *(Preset bar)* | Preset chips | `3+0`, `3+2`, `5+0`, `10+0`, `10+5`, `15+10` |
| | `time_control.initial_sec` | Slider + Number (`s`) + `mm:ss` badge | `30..3600`, step `30` |
| | `time_control.increment_sec` | Stepper + Number (`s`) | `0..60`, step `1` |
| **Policy** `[Hot]` | `policy.band` | Slider (anchor ticks `1500/1800/2100/2400`) + Number | `1500..2400`, step `25` + `Open Policy Lab ↗` link |
| | `policy.book` | Text input + `Browse .bin…` + `Clear` | Nullable; validates polyglot header when non-empty |
| **Input** `[Hot]` | `input.promotion_piece` | 4-way Segmented control (`Q \| R \| B \| N`) | Default `q` |
| | `input.promo_order` | 4-chip drag-reorderable strip (+ `←`/`→` keyboard swap) | Must be permutation of `[q, r, b, n]` |
| | `input.promo_alt_prob` | Slider + Number (`%` helper) | `0.00..1.00`, step `0.01` |
| | `input.verify_timeout` | Slider + Number (`s`) | `0.5..10.0`, step `0.1` |
| | `input.retry_on_mismatch` | Stepper | `0..3` |
| **System / Log** `[Hot]` | `log_level` / `log_file` | Select (`DEBUG\|INFO\|WARN\|ERROR`) / Text input | Collapsed by default unless dirty |
| **Timing Overrides** `[Hot]` | `timing.*` (`floor`, `mean_weights`, `dispersion`, `noise`, `clock_limits`) | Sub-toggle: **`Structured Sliders` \| `Raw Dict`** | All 27 keys from `TIMING_DEFAULTS` rendered as Slider+Number combos with ghost tick at default; only modified keys serialized into sparse `timing:` dict. Validates `min <= max`, `sigma_min <= sigma_healthy`, `0 <= ar1_phi < 0.95`. Includes `Send to Timing Lab (Set B) ↗`. |

#### Dirty-State, Apply Semantics, Reset & YAML Mirror

- **Dirty State**: Modified controls gain a `2px` left `--status-warn` bar + hoverable `↺` per-field revert icon. Each group header shows a dirty count dot (`• 2`).
- **Apply Semantics — Explicit `Apply & Save` with Scope Classification (no blind live-apply)**:
  - Sticky bottom bar activates when `dirtyCount > 0`: shows count + impact summary (`3 changes · 2 Hot, 1 Restarts Engine`), **`Discard`**, **`Reset…`** (`Reset current group` / `Reset all to defaults`), and **`Apply & Save` (`Ctrl+S`)**.
  - Clicking `Apply & Save` persists `config.yaml` and hot-reloads `[Hot]` settings on the next turn. If the tool is running and a `[Restarts Engine]` field changed, an inline confirm strip in the footer offers **`Apply & Restart Engine (after current turn)`** vs **`Save for Next Run`**.
- **Validation Feedback**: Debounced `150ms` + on-blur validation. Invalid fields show `--status-err` outline, an `11px` inline message directly beneath the control, a red error count on the group header, and disable `Apply & Save` until resolved.
- **YAML Export View**: Sub-tab toggle in Settings header (`Controls | YAML Preview`, or automatic side-by-side split when Right Workbench is expanded). Renders a read-only syntax-highlighted mirror of the exact YAML that `Apply & Save` will write, marking modified lines with an amber `~` gutter bar, plus `Copy YAML` and `Download config.yaml`.

> **Why explicit Apply + scope tags for an operator:**
> Blind live-apply breaks live games: nudging `stockfish.hash_mb` mid-search drops the engine, flipping `my_color` mid-game corrupts move detection, and editing `timing.mean_weights` mid-keystroke injects half-typed floats. Grouping knobs by `Hot` / `Next Game` / `Restarts Engine` with an explicit `Apply & Save` footer and exact YAML diff mirror gives the operator surgical confidence that what they see is *exactly* what hits `config.yaml`.

---

### 4.3 Timing Lab Panel (`Timing` tab in Right Workbench)

- **Preset Chips** (1-click feature sets):
  - `Opening` (`move=5, pcs=32, spread=20cp, cands=3, clock=0.95, opening`)
  - `Middlegame` (`move=22, pcs=22, spread=15cp, cands=4, clock=0.65, middlegame`)
  - `Endgame` (`move=48, pcs=8, spread=35cp, cands=2, clock=0.30, endgame`)
  - `Panic Clock` (`move=42, pcs=12, spread=25cp, cands=3, clock=0.02, middlegame`)
  - `Forced Recapture` (`move=18, pcs=26, spread=220cp, cands=1, is_capture=true, clock=0.72`)
- **Feature Controls** (compact 2-column grid):
  - Sliders + Number: `eval_spread` (`0..500 cp`), `n_candidates` (`1..5`), `piece_count` (`2..32`), `clock_frac` (`0.02..1.00`, shows derived remaining `mm:ss`), `move_number` (`1..80`).
  - Segmented toggle: `phase` (`Opening | Middlegame | Endgame`).
  - Compact checkbox chips: `is_capture`, `is_check`, `gives_check_or_capture`.
- **Interaction & Compute Architecture**:
  - **Slider → `60ms` debounce → Localhost Server Recompute (`POST /api/timing/preview`, `N = 1500` draws, `AbortController` cancels in-flight requests, fixed deterministic RNG seed with manual `Reseed` button).**
  - *Why server-side over client-side JS*: FastAPI runs on local loopback (`< 1ms` RTT) and executing 1,500 draws of `humanizer.sample_think_time` takes `< 12ms` in Python—well within interactive feel—while guaranteeing **zero math drift** against `_trunc_normal_upper`, `_erfinv`, and AR(1) carry in [humanizer.py](file:///D:/Workspace/Projects/Temp/crawl/humanizer.py#L540-L618). Fixed seeding eliminates distracting Monte-Carlo bar jitter when nudging a slider by one step.
- **Visualizations**:
  - **KPI Row**: `Median (p50)`, `p90`, `p10`, `Floor t_min`, `Cap t_cap` (highlights `PANIC FLOOR` or `CLOCK CAP` badge when active).
  - **Distribution Histogram** (`Canvas/SVG`, 28 bins, toggle `Linear | Log X-axis`, vertical dashed markers for `p50` and `p90`, hover bin tooltip with exact `s` interval and `%`).
  - **Sequential Sample Table** (collapsible bottom section, 20 simulated consecutive plies showing `Ply`, `Think (s)`, `AR(1) carry`, `Clock After` so operator inspects momentum, not just i.i.d. draws).
- **Dual-Compare Mode (`Compare A vs B` toggle)**:
  - **Set A** (`--lab-series-a`, cyan): current saved `config.yaml` timing params.
  - **Set B** (`--lab-series-b`, amber stepped outline + 20% overlay): initialized from Settings draft (or tweaked inline via a quick 5-knob override drawer: `intercept`, `clock_frac`, `sigma_healthy`, `ar1_phi`, `normal_min/max`).
  - KPI tiles gain inline delta chips (`p50: 4.8s → 6.1s (+27%)`); sample table shows `A | B | Δ` columns; one-click **`Copy Set B → Settings Draft`** closes the tuning loop.

---

### 4.4 Policy Lab Panel (`Policy` tab in Right Workbench)

- **Band Slider**: `1500..2400` (step `10`, anchor tick-marks + clickable snap labels at **`1500` | `1800` | `2100` | `2400`** matching `BAND_TABLE` in [humanizer.py](file:///D:/Workspace/Projects/Temp/crawl/humanizer.py#L90-L159)).
  - Displays interpolation pill (e.g., `1950 · 50% lerp 1800→2100`), optional toggle **`Show ±1σ Game Variance`** (draws `±135` Elo range whiskers illustrating `make_game_profile` per-game rating jitter), and **`Apply Band to Settings`** button when diverged from `policy.band`.
  - Computed **instantaneously client-side** (piecewise linear `_lerp` across the 4 anchor tables received once from `/api/policy/anchors`) for true 60fps scrubbing.
- **Interpolated Rank-Probability Bars per Phase**:
  - 3 horizontal 100%-stacked bars (`Opening`, `Middlegame`, `Endgame`) segmented by engine rank `#1` through `#5` using a monotonic luminance ramp (bright `--accent` for `#1` stepping down to muted slate for `#5`), with inline tabular `%` labels on segments `>= 9%` and a unified hover tooltip revealing that phase's `eval_shaping` (`soft_cap_cp`, `hard_cap_cp`, `tail_scale`, `tail_beta`).
- **Error-Rate & Policy Threshold Readout Table**:
  - Compact 2-column dense readout table:
    - **Error Injection / Move**: `Inaccuracy`, `Mistake`, `Blunder` (percentage + inline micro-bar).
    - **Forced & Tiebreak Thresholds**: `Only-move gap (cp)`, `Near-forced gap (cp)`, `Recapture gap (cp)`, `Tiebreak window (cp)`.
    - **Book Profile**: `Exit move (mean ± std)`, `Max book CP loss`, `Weight alpha`.
- **Opening Book Path Control**:
  - Mirrors `policy.book`: monospace input + `Browse .bin…` + `Clear` + status chip (`Loaded · polyglot valid` or `None — engine from move 1`) + `Apply` trigger if modified inside the lab.

---

### 4.5 Calibration Modal (Full-Viewport `<dialog>`)

- **Capture Mode — One-Shot + 3s Delay Default (Optional 2 fps Live Stream)**:
  - Header controls: `Monitor` select (`Monitor 1 — 1920×1080`), **`Capture Now`**, **`Capture in 3s`** *(default primary trigger on single monitor: counts down 3-2-1 so operator can `Alt+Tab` to chess.com and avoid capturing an infinity-mirror of the console)*, and optional `Live 2 fps` toggle (for multi-monitor or side-by-side layouts).
- **Drag Rect UX**:
  - Canvas fills modal body (`~1560×880` usable) with `crosshair` cursor.
  - **`Lock 1:1 Square` ON by default** (matches `BoardLocator`'s square enforcement in [capture.py](file:///D:/Workspace/Projects/Temp/crawl/capture.py#L204-L206); unlocking warns in amber if `|w-h| > 3%`).
  - Live **8×8 internal alignment grid** rendered inside the dragged rectangle so operator lines up inner square seams directly on top of chess.com's squares.
  - **4× Corner Magnifier Loupe** (`112×112px` inset opposite the drag corner) showing exact pixel edges while dragging.
  - Fine-tuning after release: 8 resize handles + keyboard nudge (`Arrow` = 1px move, `Shift+Arrow` = 8px, `Alt+Arrow` = 1px resize).
- **Right Modal Inspector (`280px`)**:
  - **Snap Preview (`240×240`)**: live cropped board preview divided by faint 8×8 lines + **`Auto-Snap (±8px)`** button (optional backend local search maximizing `grid_lock_score`).
  - **Live Readouts (tabular mono)**: `X, Y`, `W × H`, **`Square: 79.9 px`** (warns amber if `< 36px`), Aspect `Δ%`, and backend-computed **`Grid Lock Score`** (`>= 1.8` green, `1.4–1.79` amber, `< 1.4` red).
  - **Confirm / Cancel**: **`Confirm & Save`** (`Enter`, writes `calibration.json` `{x, y, w, h, monitor}`, disabled if `size < 128px`) and **`Cancel`** (`Esc`).
- **Degraded Grid-Lock Warning (Runtime)**:
  - When `main.py`'s periodic 200-frame check reports `grid_lock_score < 1.4` ([main.py](file:///D:/Workspace/Projects/Temp/crawl/main.py#L165-L168)):
    1. Board Meta Bar `Lock` chip turns amber (`< 1.4`) or red (`< 1.1`).
    2. Non-modal amber alert bar docks cleanly atop the Live Board Preview: `Grid lock degraded (1.24 < 1.40) — board window may have moved` + **`Recalibrate`** button.
    3. Rate-limited `WARN` line emitted to Event Console (not spammed every cycle).

---

### 4.6 Move Table & Session Stats (Center-Upper Panel)

- **Session Stats Header Strip**:
  - Always-visible single-row KPI bar (`40px`): `ACPL-ish` (mean effective cp loss across our non-book moves), `Top-1%`, `Moves (Us/Total)`, `Think p50 / p90`, `Mean Pipe ms`, inline mini think-time spark-histogram (`140×26px`), toggle **`Stats ▾`** (expands a `128px` full binned session think-time histogram with `p50`/`p90` markers and phase breakdown), plus **`Export JSONL`** button and `Clear` button (enabled when stopped).
- **Table Toolbar**: Quick filter chips (`All` | `Us only` | `Non-#1` | `Errors ≥100cp`) + sort direction toggle (`Chronological ↓` / `Newest First ↑`).
- **Columns** (`28px` row height, sticky header, `tabular-nums` right-aligned numerics, clickable 3-state sort on every column):

| Column | Width | Align | Format & Visual Treatment |
|---|---|---|---|
| `Ply` | `44px` | Right | `1`, `2`, `3`… (`--text-muted` mono) |
| `SAN` | `76px` | Left | `Nf3`, `exd5+`, `e8=Q#` (`600` weight mono; warning icon if retry/unverified) |
| `By` | `52px` | Center | `US` (`--accent-bg`) / `OPP` (`--status-idle-bg`) |
| `Think` | `68px` | Right | `4.3s` (`—` for opponent) |
| `Wait` | `64px` | Right | `4.1s` (actual wait after pipeline) |
| `Pipe` | `68px` | Right | `184ms` (amber `> 600ms`, red `> 1500ms`) |
| `Rank` | `64px` | Center | `#1` (emerald/accent), `#2`–`#5` (neutral/amber), `BOOK` (steel), `FORC` (muted) |
| `ΔEval` | `74px` | Right | `0cp`, `-24cp`, `-145cp` (effective cp loss) |
| `Phase` | `64px` | Center | `OPN` / `MID` / `END` (muted `10px` tag) |

- **Row State Coloring**:
  - `OPP` rows use `--text-secondary` so `US` decisions pop on vertical scan.
  - `US` rows get a `2px` left accent border; `ΔEval 50–99cp` tints `ΔEval` amber; `100–249cp` adds `6%` amber row wash; `>= 250cp` (blunder) adds `9%` red row wash + red `ΔEval`.
  - Verification retry / mismatch gets a left amber/red marker + tooltip with retry count.

---

### 4.7 Event Console (Center-Bottom Resizable Dock)

- **Sizing & Collapse**: Default `220px` height, `6px` horizontal drag-splitter (`120px`..`55%` viewport), double-click or `Alt+L` collapses to a `32px` status bar displaying the newest log line + `WARN`/`ERR` badge counts.
- **Toolbar**:
  - Severity filter chips: `ALL` | `DBG` (off by default unless `log_level=DEBUG`) | `INF` | `WRN` *(amber badge when > 0)* | `ERR` *(red badge when > 0)*.
  - Search input (`/` or `Ctrl+Shift+F`): instant substring filter + `.*` Regex toggle + match counter (`3/18`) + `Enter`/`Shift+Enter` next/prev match.
  - **`Follow` / `Paused`** pin button, `Copy`, `Clear View` (clears client ring buffer only, never disk `crawl.log`).
- **Smart-Unpin Autoscroll & Performance**:
  - Virtualized monospace log list (`20px` line height, `11px` mono, ring buffer capped at `2,000` lines).
  - Follows bottom automatically when pinned. Scrolling upward `> 24px` **immediately unpins** (never fights the scroll wheel) and floats a bottom-right pill: **`↓ 12 new lines · Resume Follow`**.

> **Why this console behavior for an operator:**
> When a verification timeout or `grid_lock` warning fires mid-game, you scroll up to read the 5 lines preceding it while live ticks keep arriving at `15–25 Hz`. Auto-unpinning on upward scroll with a floating resume counter prevents the classic terminal bug where incoming logs yank your viewport away from the error you are reading.

---

## 5. Keyboard Shortcuts & Accessibility

### 5.1 Shortcut Map

Global shortcuts use `Ctrl+Shift+...` or `Alt+...` so they never collide with browser defaults or form typing. Single-key shortcuts fire **only** when focus is outside `<input>`, `<textarea>`, `<select>`, and code editors.

| Shortcut | Scope | Action |
|---|---|---|
| **`Mouse → (0, 0)` top-left corner** | **OS-wide (HID failsafe)** | **Immediate abort of in-flight `pydirectinput` drag replay** (works unfocused) |
| `Ctrl+Shift+S` | Global | **Start / Stop tool** *(Stop is always instant, zero confirmation)* |
| `Ctrl+Shift+C` | Global | Open **Calibration** modal |
| `Ctrl+Shift+F` / `/` | Global / Non-input | Focus **Event Console** search input |
| `Ctrl+Shift+P` / `P` | Global / Non-input | **Pause / Resume** local Live Board preview stream |
| `Ctrl+S` | Global (when dirty) | **Apply & Save** valid Settings changes |
| `Alt+1` / `Alt+2` / `Alt+3` | Global | Switch Right Workbench tab (`Settings` / `Timing Lab` / `Policy Lab`) |
| `Alt+E` | Global | Expand / restore Right Workbench width |
| `Alt+L` | Global | Collapse / expand Event Console dock |
| `Esc` | Context | Close modal / clear active search / blur input |
| `?` | Non-input | Toggle Keyboard Shortcut cheat-sheet popover |
| `Arrow` / `Shift+Arrow` / `Alt+Arrow` | Calibration Modal | Nudge rect `1px` / `8px` / resize `1px`; `Space` captures; `Enter` confirms |

### 5.2 Focus Order, Contrast & Instrument Density Accessibility

- **Focus Order**: Matches visual scan order via DOM structure — Skip link → Top Strip (`Start/Stop` → `Calibrate` → `Theme` → `?`) → Left Glance Rail (overlay toggles → `FEN Copy` → `Recalibrate`) → Center (`Move filters/Export` → `Move Table` → `Event Console filters/search`) → Right Workbench (`Tablist` → active tabpanel → `Sticky Apply Bar`). Calibration uses `<dialog>.showModal()` for native focus trapping and restores focus on close.
- **Focus Visibility**: Every interactive element retains a `2px solid var(--border-focus)` (`outline-offset: 2px`) `:focus-visible` indicator; never suppressed.
- **Contrast at Density**: All `11–13px` labels and table text meet WCAG 2.1 AA (`>= 4.5:1`), and primary telemetry values exceed `12:1`. Border hairlines on controls meet `>= 3:1` in light mode.
- **No Color-Only Status Encoding**: Every status state, rank badge, and error level pairs color with a distinct glyph (`■` `◎` `●` `◆` `◷` `⚡` `♛` `↻` `✕`) and concise uppercase text token so color-vision deficiency never obscures `replaying drag`, blunders, or engine faults.
- **Hit Targets & Reduced Motion**: Dense toolbar controls maintain `>= 28px` height (`>= 32px` for primary actions and sliders, scaling to `36px` at `< 1280px`). Under `prefers-reduced-motion: reduce`, pulsing sweeps on `BOOT` / `ANLYS` / `DRAG` become static high-contrast borders.
- **ARIA Live Regions**: Tool state transitions announce on `aria-live="polite"`, while `error` and `replaying drag` use `aria-live="assertive"`. High-frequency JPEG frames and streaming log lines remain `aria-live="off"`.
