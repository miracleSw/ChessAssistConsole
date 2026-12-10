# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Stack

Backend FastAPI + uvicorn (Python 3.12, one local process); frontend **vanilla ES
modules + hand-authored CSS design system, no build step** (node 24 exists but is
unused); the console is served by the same uvicorn process on localhost. User's
answer to the stack question: vanilla ES modules.

## Users

One operator on their own Windows 11 machine: a chess player running a local
assist/telemetry stack (screen capture -> Stockfish -> humanized move selection ->
synthetic HID input) who needs to operate, monitor and tune it live during games
and between games.

## Product Purpose

Operator console for the local chess assist service: live board preview plus tool
state machine at a glance, per-move telemetry, board calibration, and tuning of the
whole model stack (engine, capture, timing, policy, input) through typed controls
instead of hand-edited YAML. Success = the operator can start a game, watch it play,
and retune any behavior with visible effect without leaving the console.

## Positioning

Everything runs on the operator's own machine against their own screen: pixel-level
board capture, HID-level input replay, and a humanization model calibrated to public
human-game statistics. The console is the cockpit for that loop; a neighboring
product with only a web UI could not copy the capture/replay/humanizer chain beneath it.

## Operating Context

- Windows 11 desktop, single monitor, mouse + keyboard.
- The game runs in a normal browser; the console runs in a browser window served by uvicorn.
- Workflow: calibrate board rect -> start a game -> console shows live board, state
  machine, move table -> operator tunes band/timing/policy mid-session through
  hot-apply controls -> JSONL move log for post-game review.
- Headless parity (user constraint): `python main.py run` (CLI), `harness/harness.py`
  (tkinter test board), `peek`, `selftest` keep working alongside the console.

## Capabilities and Constraints

- Live board stream ~8-12 fps JPEG from the mss ROI capture; last-move highlight; FEN readout.
- Tool state machine: bootstrapping / idle / opponent / our-turn(analysis) /
  our-turn(wait) / replaying / verifying / promotion / error / stopped.
- Settings groups: stockfish (threads/hash/multipv/nodes/depth), capture (poll
  rates, settle, aim sigma, monitor, my_color), time_control, policy (band, book),
  input (promotion piece/order/alt prob/verify timeout), and the raw timing-model
  override dict (mean weights, dispersion, noise, clock limits).
- Timing lab (think-time distribution preview), policy lab (band -> rank-probability
  bars), calibration drag over a streamed screenshot, move table + session stats,
  event console.
- Config hot-reload: the UI writes config.yaml (single owner), the service applies
  per section; some sections need engine restart or re-bootstrap (matrix from design).
- Constraints: Python 3.12 + OpenCV 5 + mss + pydirectinput; Stockfish 19 vendored;
  no CDN / runtime internet dependency; localhost only.

## Evidence on Hand

- Verified live loop: harness game, 11+ alternating moves, every move verified
  (crawl.log / harness.log, session 2026-12-10).
- selftest 15/15 (boardstate, timing model, policy bands, trajectories, synthetic CV).
- Design references: docs/design_capture.md, design_timing.md, design_trajectories.md,
  design_move_policy.md, audit_dragbug.md.
- No screenshots or brand assets yet; the console is greenfield.

## Product Principles

1. **The console never blocks the loop**: telemetry and controls observe; the assist
   worker thread owns capture/engine/input; a crashed client or slow WS never stalls a move.
2. **Config is a control surface, not a file**: every knob editable in the UI with
   typed controls and visible effect (labs preview the models); config.yaml stays the
   on-disk source of truth and export.
3. **Live-first hierarchy**: board + state machine are the primary surface;
   everything else is secondary inspection.
4. **Headless parity**: CLI, harness, peek and selftest survive the service refactor.
5. **Every move is auditable**: per-move metrics stream live and persist to JSONL.

## Accessibility & Inclusion

Operator-console density: tabular data in mono, WCAG AA contrast on dark surfaces,
full keyboard operation (start/stop, calibrate, search, pause stream), visible focus.