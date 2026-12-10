# crawl — local chess.com assist

Screen-capture → Stockfish → **humanized move selection** → human-like pointer
input. Everything runs locally on your own machine; the only thing chess.com
sees is a browser window, a mouse, and a clock.

```
mss ROI grab ──► BoardReader (64×48px tiles, dirty-mask)
                      │
                      ▼
               PieceClassifier ──── templates bootstrapped from the standard
                      │              starting position (no sprite assets)
                      ▼
               MoveDetector ─────── legality-constrained diff matching
                      │              (captures / castling / EP / promotion)
                      ▼
               Stockfish 19 (MultiPV=5, depth 16)
                      │
                      ▼
               Humanizer ────────── opening book → forced detection → eval-drop
                      │              eligibility → rank sampling (Lomax tail)
                      │              → human-preference tiebreak → error injection
                      ▼
               Think-time model ─── shifted lognormal, AR(1), clock-compressed
                      │
                      ▼
               Trajectory gen ───── cubic Bézier + Fitts + min-jerk + OU jitter
                      │              + Meyer overshoot-and-correct
                      ▼
               pydirectinput replay (125 Hz, winmm 1 ms timer)
                      │
                      ▼
               verification (board re-read must match the played move)
```

## Modules

| File | Role |
|---|---|
| `main.py` | CLI dispatcher (`serve` / `run` / `calibrate` / `peek` / `selftest`) |
| `service.py` | `AssistService` worker loop, `FrameEncoder`, auto-relock, instant mid-game attach & auto-resync |
| `server.py` | FastAPI + Binary WebSocket telemetry hub (`--exit-on-close` lifecycle) |
| `overlay.py` | Native Win32 click-through, capture-invisible (`WDA_EXCLUDEFROMCAPTURE`) board HUD overlay |
| `window_ctrl.py` | Win32 Always-on-Top window pinning and compact floating dock control |
| `capture.py` | `BoardLocator`, `BoardReader`, `PieceClassifier` (directional Sobel lock, template cache, highlight turn detection) |
| `boardstate.py` | `MoveDetector`: 1-ply + O(1)-bitboard 2-ply catch-up, flip & new-game detection |
| `engine.py` | Stockfish UCI wrapper (MultiPV analysis) |
| `humanizer.py` | Rating bands (`1200–2700` Casual → IM/GM), positional heuristics, error shaping & AR(1) think-time model |
| `trajectories.py` | Pointer drag/click path generator (HCI motor model) |
| `input_sim.py` | HID replay via `pydirectinput` + `timeBeginPeriod(1)` hybrid sleep/spin |
| `config.py` / `config.yaml` | Typed configuration & atomic persistence |
| `ui/` | Vanilla ES modules + CSS Chess Studio console (zero build step) |
| `start_console.bat` | One-click Windows launcher (App Mode + auto-exit on window close) |
| `docs/design_*.md` | Design references (architecture, CV pipeline, timing model, trajectories, move policy) |

## Setup & Quick Start

Requires: Windows 11, Python 3.11+, and a browser with chess.com open.

**One-click on any fresh PC**: double-click `start_console.bat`.
- Automatically installs missing Python packages from `requirements.txt`.
- Automatically downloads & extracts the official Stockfish 19 Windows x86-64 binary (`python main.py setup`) into `vendor\stockfish\stockfish-windows-x86-64-universal.exe` if missing.
- Launches Crawl in clean Desktop App Mode (`--app`, auto-exits server + Stockfish + HUD when you close the window).

Or install manually from CLI:
```powershell
python -m pip install -r requirements.txt
python main.py setup
python main.py serve --exit-on-close
```

- Click **Auto-Align** to lock onto the visible chessboard.
- Choose **Guide** (arrows only) or **Auto-Play**, set **Play as** (`Auto`), pick **Skill Band** (`1200–2700`), and click **Start**.
- Playing fullscreen? Enable **HUD** for click-through arrows directly over chess.com, or **Pin** + **Mini** to dock the console on top.

## Usage

### 1. Configure (`config.yaml`)
- `capture.my_color` — the colour **you** play.
- `time_control.initial_sec` / `increment_sec` — your clock (e.g. 15+10 → `900` / `10`).
- `policy.band` — target rating band (1500/1800/2100/2400 anchors, interpolated).
- `policy.book` — optional polyglot `.bin` opening book of master games.

### 2. Calibrate
```powershell
python main.py calibrate
```
A full-screen overlay appears — **drag a rectangle around the board squares
only** (no coordinates bar, no player cards). Saved to `calibration.json`.

### 3. Verify (optional)
```powershell
python main.py peek              # read board + analysis (needs templates)
python main.py peek --force-bootstrap
```

### 4. Run
```powershell
python main.py run
```
Start a game on chess.com (the tool bootstraps its piece templates when it
sees the standard starting position). It then plays your turns autonomously:
opponent moves → capture → engine → humanized move + think time → drag →
verify. `Ctrl+C` to stop. **Failsafe:** shove the physical mouse into the
screen's top-left corner to abort an in-flight replay.

### 5. Selftest (no screen needed)
```powershell
python main.py selftest
```
Validates: engine MultiPV, move detection (random 80-ply game + crafted
EP/castling/promotion/flip), think-time distribution + clock compression,
band calibration (top-1 rate on non-trivial positions), trajectory
statistics, and the full CV pipeline (BoardReader → PieceClassifier bootstrap
→ MoveDetector) against a PIL-rendered board. Current status: **15/15 pass**.

### 6. Live end-to-end test (the harness)
`harness/harness.py` is a borderless tkinter window (640×640 at screen
(100,100)) that mimics a chess.com board: PIL-rendered squares/glyphs, real
OS-level mouse drags accepted on its canvas, random-legal replies as the
"opponent". Use it to test the whole loop without touching chess.com:

```powershell
python harness\harness.py            # terminal 1 (window stays topmost)
python main.py run                   # terminal 2
New-Item harness_go.txt              # start the game once the tool bootstrapped
```

The tool bootstraps from the starting position, the harness opens with a
random white move, and the loop alternates until you stop it. `harness.log`
records every raw press/release and every applied move; `crawl.log` records
turns, think times and per-move verification. Verified live: 11+ alternating
moves, all verified, pipeline 0.2s/turn with node-capped analysis.

### Console (operator UI)

```powershell
python main.py serve              # http://127.0.0.1:8765
python main.py serve --autostart
```

FastAPI hosts the AssistService worker plus a vanilla-ES-module console in the
**Labanotation** world: the duration score is the primary surface (block length
= think time; solid ink = us, hatch = opponent, crosshatch = verifying; time
flows up), live board canvas over WS frames with last-move highlight, move log
+ session KPIs, event console, and a workbench - Settings with dirty-state and
atomic YAML apply, Timing lab with server-side distribution preview + A/B
compare, Policy lab with band interpolation. config.yaml stays the source of
truth; the console is its editor.

- Shortcuts: `Ctrl+Shift+S` start/stop · `Ctrl+Shift+C` calibrate · `Ctrl+S`
  apply · `Alt+1/2/3` bench tabs · `/` search · mouse to the top-left corner =
  HID failsafe.
- Tiers: ≥1600 three columns · 1280–1599 rail+main with bench drawer ·
  768–1279 compact rail · <768 single-column stack.
- Endpoints: `/api/state` `/api/stats` `/api/config` (PATCH) `/api/control/*`
  `/api/calibration/*` `/api/timing/preview` `/api/policy/anchors` `/ws`.

### Square conventions
- `boardstate.Placement` lists are **python-chess order** (A1=0 .. H8=63).
- Capture frames are **visual order** (row 0 = screen top).
- Convert with `vis_to_chess` / `chess_to_vis` / `to_chess_order` /
  `to_visual_order`; FEN strings via `placement_to_fen` (rank 8 first).

### Opening book (optional but recommended)
Any Polyglot `.bin` book of master/human games (e.g. a Lichess opening book
export or a curated master-games book). Without a book the policy still works
— opening moves just come from the engine+humanizer instead.

## How the humanization works

**Move choice** (`docs/design_move_policy.md`): per game, a `GameProfile`
draws an effective rating (band ± 135) and a form multiplier. Per move:
book check → forced/near-forced detection (recapture chains, check evasions,
single-plausible-move cliffs suppress degradation) → eval-drop eligibility
(per-phase hard caps) → rank-1..5 sampling with Lomax heavy-tail survival →
human-preference tiebreaks (development, castling, centre pawns; penalties for
early a3/h3 prophylaxis and long quiet retreats) → complexity-triggered error
injection (inaccuracy/mistake/blunder bands by rating, anchored to Lichess
rapid corpus stats). Eval drops are measured in **win-probability-equivalent
cp**, so a 100cp "loss" in a winning position doesn't count as a mistake.

**Pace** (`docs/design_timing.md`): `T = t_min + exp(μ + u_game + η_AR1)`,
μ linear in log-eval-spread (−), candidate count (+), piece count (+),
capture/check (−), phase, opening ramp, clock fraction (+, compresses below
20% clock). Upper-truncated at the remaining clock; reaction floor 0.45–0.75s
(0.20–0.35s under 15s panic). Pipeline latency (capture + engine) is subtracted
from the sampled think time so the *observed* move time is the human one.

**Pointer** (`docs/design_trajectories.md`): cubic Bézier with randomized
asymmetric control points, Fitts's-Law duration, minimum-jerk speed warped
forward (peak velocity ~40%), OU-process tremor (band-limited 3–12 Hz),
12–32% overshoot-and-correct submovements, hover dwell, grip latency,
micro-slip, post-release drift, Gaussian aim error inside squares.

## Detection-risk checklist (operational)

Ranked by risk for this architecture:

1. **IPR / engine agreement on critical positions** — mitigated by the band
   policy: ~50% top-1 on non-trivial positions at band 1800, heavy-tailed
   ACPL, error injection, per-game rating/form draws, forced-move suppression.
   *Pick a band at or slightly below your real rating.*
2. **Timing flatness** — mitigated by the lognormal model + clock compression
   + AR(1) momentum. Keep `band` pace honest; don't play bullet with the tool.
3. **Mouse telemetry** — curved/jittery/overshooting paths with dwell and
   drift; aim error inside squares.
4. **Accuracy-vs-difficulty curve staying flat** — the eval-drop caps + error
   schedule degrade *more* in complex positions (complexity multiplier),
   inverting the cheat signature.
5. **Step-change in your own history** — per-game `GameProfile` variance +
   form multiplier; ramp the band up/down over weeks rather than flipping.
6. **Environment fingerprints** — use a normal browser profile (not headless),
   no DevTools open during games, keep the window focused while the tool runs
   (the tool never steals focus; it only synthesizes input), don't resize the
   board mid-game (re-calibrate instead), avoid exotic extensions on that
   profile.
7. **Interface interaction** — the tool reads pixels and writes OS-level
   mouse events; no DOM/CDP/WebSocket touching, so no client-side traces.

## Known limitations (v1)

- **No clock OCR** — remaining time is estimated from your own move durations;
  set `initial_sec`/`increment_sec` to match your control.
- **Board-lost recovery** = re-run `calibrate` (no full-screen saddle-point
  relocalization yet); don't move/resize the window mid-game.
- **Bootstrap requires a fresh starting position** — start a new game (or
  refresh) after the tool starts; mid-game attach isn't supported yet.
- **Promotion popup slot order** assumed `[q, r, b, n]` left→right; if wrong,
  the tool retries the other slots automatically.
- **Single monitor**, `monitor: 1` default.
- **No premoves** — low-clock play is fast, not queued.
- Reaction floor: end-to-end latency ≈ capture (≤70ms) + engine (~150–300ms)
  is subtracted from think time, so observed times stay human even on fast
  positions.

## Tuning cheatsheet

| Symptom | Knob |
|---|---|
| Playing too strong for your rating | lower `policy.band`; add an opening book for human opening moves |
| Too many/sudden blunders | raise band, or lower `form` clip in `make_game_profile` |
| Moves feel too fast | raise `timing.mean_weights.intercept` (+0.1 ≈ ×1.1 pace) |
| Moves feel too slow | lower intercept |
| Piece misreads | raise `capture.settle_frames`, check calibration rect snugness |
| Drag misses squares | raise `capture.aim_sigma_px`, verify rect alignment with `peek` |
| Pipeline eats the think time | lower `stockfish.nodes` (e.g. 150000); node cap keeps analysis ~0.2s |