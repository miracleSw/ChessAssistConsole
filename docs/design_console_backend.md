Below is the backend/service architecture grounded in the existing codebase ([main.py](file:///D:/Workspace/Projects/Temp/crawl/main.py), [config.py](file:///D:/Workspace/Projects/Temp/crawl/config.py), [capture.py](file:///D:/Workspace/Projects/Temp/crawl/capture.py), [boardstate.py](file:///D:/Workspace/Projects/Temp/crawl/boardstate.py), [engine.py](file:///D:/Workspace/Projects/Temp/crawl/engine.py), [humanizer.py](file:///D:/Workspace/Projects/Temp/crawl/humanizer.py), [input_sim.py](file:///D:/Workspace/Projects/Temp/crawl/input_sim.py)).

---

## 1. Service Refactor & Thread / Ownership Model

### What Moves Out of [main.py](file:///D:/Workspace/Projects/Temp/crawl/main.py)

| Target Module | Responsibility | Migrated / New |
| :--- | :--- | :--- |
| `protocol.py` | Wire envelopes, Pydantic v2 config/control/calibration request models, `ServiceState` enum, `RestartNeeded` enum, `MoveRecord` / `SessionStats` schemas | New |
| `service.py` | `AssistService` (lifecycle state machine + worker thread + command queue), `AssistEngine` (refactored `AssistApp` with tick/turn hooks & interruptible think-wait), `FrameEncoder` (single-slot conflating JPEG encoder), `StatsCollector` (ring buffer + JSONL writer), atomic `calibration.json` & `config.yaml` stores | Moves `AssistApp`, `load_calibration`, `save_calibration` out of [main.py](file:///D:/Workspace/Projects/Temp/crawl/main.py) |
| `server.py` | FastAPI app factory, `TelemetryHub` (asyncio fan-out + replay ring + slow-client eviction), REST control/config/calibration/stats routes, `/ws` endpoint, `logging.Handler` bridge | New |
| [main.py](file:///D:/Workspace/Projects/Temp/crawl/main.py) | Thin CLI dispatcher only: `run`, `serve`, `peek`, `calibrate`, `selftest`. Both `run` and `serve` call `set_dpi_awareness()` once at process entry before any `mss`/uvicorn work. | Stripped to CLI + offline tests |
| Minimal surgical hooks in existing modules | Add `BoardLocator.close()` in [capture.py](file:///D:/Workspace/Projects/Temp/crawl/capture.py); add `StockfishEngine.set_multipv()` + bounded `shutdown(timeout)` in [engine.py](file:///D:/Workspace/Projects/Temp/crawl/engine.py); add `save_config_atomic()` in [config.py](file:///D:/Workspace/Projects/Temp/crawl/config.py); replace pure-Python `pass` spin in [input_sim.py](file:///D:/Workspace/Projects/Temp/crawl/input_sim.py#L70-L71) with `time.sleep(0)` / yield or pause encoder during HID drag. | Small additive methods |

### Critical Behavioral Refactor Inside `AssistApp` -> `AssistService`

Current [main.py](file:///D:/Workspace/Projects/Temp/crawl/main.py#L153-L286) has four blockers for a live console:
1. **Uninterruptible sleeps**: `time.sleep(wait)` ([main.py](file:///D:/Workspace/Projects/Temp/crawl/main.py#L277)) can block up to 120s and `time.sleep(1.0)` ([main.py](file:///D:/Workspace/Projects/Temp/crawl/main.py#L191)) blocks unbootstrapped polling — freezing the live video stream and delaying Stop/Pause/Abort. **Fix**: Replace with an interruptible wait sub-loop that keeps grabbing/emitting frames at `poll_idle_hz`, draining control commands, and aborting immediately on `pause`/`stop`/`abort_turn`/`recalibrate` or board reset.
2. **Cached `idle_period`**: [main.py](file:///D:/Workspace/Projects/Temp/crawl/main.py#L153) caches `1.0 / cap.poll_idle_hz` once before `while True`. **Fix**: Compute per tick so live config edits take effect immediately.
3. **Discarded `board_bgr`**: [main.py](file:///D:/Workspace/Projects/Temp/crawl/main.py#L174) drops the raw BGR crop immediately after `reader.extract(...)`. **Fix**: Pass the same `board_bgr` + `BoardObservation` to the frame tap — **zero extra `mss.grab()` calls**.
4. **Hard `sys.exit(2)` on missing calibration** ([main.py](file:///D:/Workspace/Projects/Temp/crawl/main.py#L143)): **Fix**: `AssistService` starts cleanly in `UNCONFIGURED` / `IDLE` state even without `calibration.json` so the operator can calibrate directly in the browser console.

### Thread & Ownership Diagram

```text
+======================================================================================+
| Process (Windows 11, Python 3.12) - set_dpi_awareness() called once at process entry |
+======================================================================================+
|                                                                                      |
| [Thread 1: Main / Uvicorn Asyncio Loop]  (127.0.0.1:8765, single worker, no reload)  |
|   Owns: FastAPI routes, TelemetryHub, per-client asyncio.Queues, WS sockets,         |
|         config.yaml + calibration.json file writes (single writer lock)              |
|     |                                      ^                                         |
|     | Thread-safe CommandQueue (put +      | loop.call_soon_threadsafe(hub.publish)  |
|     | Future/Event reply)                  |                                         |
|     v                                      |                                         |
| [Thread 2: AssistWorker]  (15 Hz idle / 25 Hz verify, daemon=False, joined on stop)  |
|   Exclusively owns:                                                                  |
|     - BoardLocator + mss.mss() (Windows thread-local GDI HDC/HBITMAP handles)        |
|     - BoardReader, PieceClassifier, MoveDetector, GameProfile, GameTimeState         |
|     - MemoryMappedReader (polyglot book)                                             |
|     - InputReplayer (winmm timeBeginPeriod(1) + pydirectinput HID replay)            |
|     - StatsCollector (in-memory deque + append-only JSONL file handle)               |
|     - StockfishEngine handle (calls .analyse() synchronously between ticks)          |
|     |                                      |                                         |
|     | Single-slot conflating handoff       | UCI pipe / future.result()              |
|     | (skipped when subscriber_count == 0) v                                         |
|     v                                [Thread 4: python-chess SimpleEngine Loop]      |
| [Thread 3: FrameEncoder]               (internal non-daemon asyncio thread)          |
|   Owns: cv2.resize + cv2.imencode        | stdin/stdout pipes                        |
|   (GIL released in C++ libjpeg-turbo)    v                                           |
|   Publishes JPEG frames to Hub via   [Child OS Process: stockfish-*.exe]             |
|   loop.call_soon_threadsafe()          (Threads=N worker threads, Hash=M MB)         |
|                                                                                      |
| [Ephemeral asyncio.to_thread() call] (ONLY on GET /api/calibration/screenshot)       |
|   Opens short-lived `with mss.mss() as sct:` -> grabs full monitor -> closes GDI DC  |
|   in the same thread before returning (zero shared MSS instances).                   |
+======================================================================================+
```

### Shared Code Path: Headless CLI vs Console Server

Both `python main.py run` and `python main.py serve` run the exact same `AssistService` + `AssistWorker` thread (identical `mss` thread affinity, `InputReplayer` scoping, JSONL stats recording, and clean engine teardown):

- **`python main.py run`**: Constructs `AssistService(cfg, sink=NullEventSink())`, calls `service.start(auto_run=True)` (requires calibration or fails fast with exit code 2), blocks the main thread on `stop_evt.wait()` catching `SIGINT`/`SIGTERM`, then calls `service.stop(timeout=5.0)`.
- **`python main.py serve`**: Constructs `TelemetryHub(loop)` + `AssistService(cfg, sink=hub)` in FastAPI `lifespan`, starts uvicorn on `127.0.0.1:8765` (`auto_run=False` by default, or `--autostart` flag). `lifespan` exit triggers `service.stop(timeout=5.0)` and `hub.close_all()`.

### WS Client Connect / Disconnect Semantics

- **Decoupled lifecycle**: Worker state (`IDLE`, `RUNNING`, `PAUSED`, `THINKING`, `PLAYING`, `CALIBRATING`, `ERROR`) is strictly independent of WebSocket connections. Closing the browser tab or refreshing **never** stops or pauses an active game.
- **On connect**: `TelemetryHub.register(ws, after_seq)` registers a bounded client queue, immediately sends a **hydration burst** (`state` snapshot -> `stats` snapshot + recent moves -> missed events/logs or last 100 log lines -> latest cached `frame` if fresh), and flips `frame_subscribers > 0` to wake `FrameEncoder`.
- **On disconnect**: Unregisters the client queue; when `frame_subscribers` drops to `0`, `FrameEncoder` skips resize + JPEG encoding completely (0% encoding CPU overhead).

---

## 2. Module Contracts (Type Signatures)

### `protocol.py`

```python
from __future__ import annotations
from enum import Enum
from typing import Any, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field, model_validator

class ServiceMode(str, Enum):
    UNCONFIGURED = "unconfigured"   # no valid calibration.json
    IDLE         = "idle"           # calibrated, engine ready, capture stopped
    BOOTSTRAP    = "bootstrap"      # capturing, waiting for start position
    RUNNING      = "running"        # live game polling
    THINKING     = "thinking"       # analyzing or in interruptible think-wait
    PLAYING      = "playing"        # HID drag + verification in progress
    PAUSED       = "paused"         # capture/preview optional, input inhibited
    CALIBRATING  = "calibrating"    # input inhibited while operator picks rect
    ERROR        = "error"          # fatal worker fault; manual restart/reset

class RestartNeeded(str, Enum):
    NONE            = "none"
    ENGINE_RESTART  = "engine_restart"   # handled automatically by worker between turns
    REBOOTSTRAP     = "rebootstrap"      # game/templates reset required
    RECALIBRATE     = "recalibrate"      # monitor changed; new board rect required

class Envelope(BaseModel):
    v: Literal[1] = 1
    type: Literal["frame", "event", "stats", "state", "log"]
    session_id: str
    seq: int                         # monotonic per-session (0 for unsequenced frames optional; see §3)
    ts: float                        # time.time() unix epoch seconds
    resync: bool = False             # True when after_seq fell behind replay buffer
    payload: dict[str, Any]

# --- Config validation models (strict, mirroring config.py) ---

class StockfishPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: Optional[str] = None
    threads: Optional[int] = Field(None, ge=1, le=32)
    hash_mb: Optional[int] = Field(None, ge=16, le=4096)
    multipv: Optional[int] = Field(None, ge=1, le=10)
    depth: Optional[int] = Field(None, ge=1, le=40)
    nodes: Optional[int] = Field(None, ge=0, le=50_000_000)

class CapturePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    monitor: Optional[int] = Field(None, ge=1, le=8)
    my_color: Optional[Literal["w", "b"]] = None
    poll_idle_hz: Optional[float] = Field(None, ge=2.0, le=30.0)
    poll_active_hz: Optional[float] = Field(None, ge=5.0, le=60.0)
    settle_frames: Optional[int] = Field(None, ge=1, le=10)
    aim_sigma_px: Optional[float] = Field(None, ge=0.0, le=20.0)

class TimeControlPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    initial_sec: Optional[float] = Field(None, ge=10.0, le=10800.0)
    increment_sec: Optional[float] = Field(None, ge=0.0, le=120.0)

class PolicyPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    band: Optional[int] = Field(None, ge=800, le=2800)
    book: Optional[str] = None       # explicit "" clears to None

class InputPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    promotion_piece: Optional[Literal["q", "r", "b", "n"]] = None
    promo_order: Optional[list[Literal["q", "r", "b", "n"]]] = None
    promo_alt_prob: Optional[float] = Field(None, ge=0.0, le=1.0)
    verify_timeout: Optional[float] = Field(None, ge=0.5, le=10.0)
    retry_on_mismatch: Optional[int] = Field(None, ge=0, le=3)

    @model_validator(mode="after")
    def _check_promo_order(self) -> "InputPatch":
        if self.promo_order is not None and sorted(self.promo_order) != ["b", "n", "q", "r"]:
            raise ValueError("promo_order must be a permutation of ['q','r','b','n']")
        return self

class ConfigPatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stockfish: Optional[StockfishPatch] = None
    capture: Optional[CapturePatch] = None
    time_control: Optional[TimeControlPatch] = None
    timing: Optional[dict[str, Any]] = None  # validated against TIMING_DEFAULTS schema
    policy: Optional[PolicyPatch] = None
    input: Optional[InputPatch] = None
    log_level: Optional[Literal["DEBUG", "INFO", "WARNING", "ERROR"]] = None
    log_file: Optional[str] = None

class CalibrationRectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    x: int                           # virtual-screen physical px (may be negative on left monitors)
    y: int
    w: int = Field(ge=160, le=4096)
    h: int = Field(ge=160, le=4096)
    monitor: int = Field(ge=1, le=8)

class ApplyConfigResult(BaseModel):
    applied: bool
    actions: list[RestartNeeded]
    warnings: list[str] = Field(default_factory=list)
    config: dict[str, Any]

class MoveRecord(BaseModel):
    game_id: str
    ts: float
    ply: int
    san: str
    uci: str
    by_me: bool
    think_sec: Optional[float] = None
    wait_sec: Optional[float] = None
    pipeline_ms: Optional[float] = None
    engine_ms: Optional[float] = None
    chosen_rank: Optional[int] = None   # 1..MultiPV, 0 = opening book, None = opp move
    selection_source: Optional[str] = None
    best_cp: Optional[float] = None     # side-to-move POV
    eval_delta_cp: Optional[float] = None
    eval_spread_cp: Optional[float] = None
    phase: str
    clock_frac: float
    verified: Optional[bool] = None
    retries: int = 0
```

### `service.py`

```python
from __future__ import annotations
from concurrent.futures import Future
from typing import Any, Callable, Optional, Protocol
import numpy as np
from config import Config
from protocol import ApplyConfigResult, CalibrationRectRequest, MoveRecord, RestartNeeded, ServiceMode

class EventSink(Protocol):
    """Thread-safe sink implemented by TelemetryHub (or NullEventSink for CLI)."""
    def emit_event(self, kind: str, payload: dict[str, Any]) -> None: ...
    def emit_state(self, snapshot: dict[str, Any]) -> None: ...
    def emit_stats(self, payload: dict[str, Any]) -> None: ...
    def emit_log(self, record: dict[str, Any]) -> None: ...
    def emit_frame(self, jpeg_bytes: bytes, meta: dict[str, Any]) -> None: ...
    @property
    def wants_frames(self) -> bool: ...

class FrameEncoder:
    """Single-slot conflating JPEG encoder running on its own daemon thread."""
    def __init__(self, sink: EventSink, max_dim: int = 640, quality: int = 72, max_fps: float = 10.0) -> None: ...
    def start(self) -> None: ...
    def stop(self) -> None: ...
    def submit(self, board_bgr: np.ndarray, meta: dict[str, Any]) -> None: ...  # non-blocking overwrite

class StatsCollector:
    """In-memory ring buffer + append-only JSONL telemetry store."""
    def __init__(self, jsonl_path: str, max_moves: int = 500, max_games: int = 50) -> None: ...
    def start_game(self, game_id: str, band: int, effective_rating: float, form: float, initial_clock: float) -> None: ...
    def record_move(self, rec: MoveRecord) -> dict[str, Any]: ...   # appends ring + JSONL, returns aggregate delta
    def end_game(self, reason: str) -> Optional[dict[str, Any]]: ...
    def snapshot(self) -> dict[str, Any]: ...
    def close(self) -> None: ...

class AssistService:
    """Owns the AssistWorker thread, command queue, config lifecycle, and shutdown."""
    def __init__(self, cfg: Config, config_path: str, calib_path: str, sink: EventSink,
                 stats_path: str = "logs/stats.jsonl") -> None: ...
    # Lifecycle (safe to call from main / uvicorn asyncio thread)
    def start_worker(self, auto_run: bool = False) -> None: ...
    def stop(self, timeout: float = 5.0) -> None: ...
    # Control commands (dispatched to worker thread via CommandQueue)
    def cmd_start(self) -> Future[dict[str, Any]]: ...
    def cmd_pause(self) -> Future[dict[str, Any]]: ...
    def cmd_resume(self) -> Future[dict[str, Any]]: ...
    def cmd_stop_game(self) -> Future[dict[str, Any]]: ...
    def cmd_abort_turn(self) -> Future[dict[str, Any]]: ...
    def cmd_rebootstrap(self) -> Future[dict[str, Any]]: ...
    def cmd_enter_calibration(self) -> Future[dict[str, Any]]: ...
    def cmd_sync_clock(self, remaining_sec: float) -> Future[dict[str, Any]]: ...
    def apply_config(self, new_cfg: Config) -> Future[list[RestartNeeded]]: ...
    def apply_calibration(self, rect: CalibrationRectRequest) -> Future[dict[str, Any]]: ...
    # Read-only thread-safe snapshots
    def get_state_snapshot(self) -> dict[str, Any]: ...
    def get_stats_snapshot(self) -> dict[str, Any]: ...
    def get_config_dict(self) -> dict[str, Any]: ...
```

### `server.py`

```python
from __future__ import annotations
import asyncio
from fastapi import FastAPI, WebSocket
from config import Config
from protocol import ApplyConfigResult, CalibrationRectRequest, ConfigPatchRequest

class TelemetryHub:
    """Asyncio fan-out hub implementing EventSink; safe to call from any thread."""
    def __init__(self, loop: asyncio.AbstractEventLoop, replay_size: int = 256, log_ring_size: int = 200) -> None: ...
    async def attach(self, ws: WebSocket, after_seq: int | None, state_fn, stats_fn, binary_frames: bool = False) -> None: ...
    async def close_all(self) -> None: ...
    # EventSink methods (thread-safe via loop.call_soon_threadsafe)
    def emit_event(self, kind: str, payload: dict) -> None: ...
    def emit_state(self, snapshot: dict) -> None: ...
    def emit_stats(self, payload: dict) -> None: ...
    def emit_log(self, record: dict) -> None: ...
    def emit_frame(self, jpeg_bytes: bytes, meta: dict) -> None: ...
    @property
    def wants_frames(self) -> bool: ...

def create_app(cfg: Config, config_path: str, calib_path: str, auto_run: bool = False) -> FastAPI: ...
```

**REST Endpoints on `server.py` (bound to `127.0.0.1` only, `Origin` check on WS + mutating routes)**:
- `GET  /api/state` — current `ServiceMode`, board FEN, orientation, clock, active game profile, calibration rect, grid lock score
- `POST /api/control/{start|pause|resume|stop|abort_turn|rebootstrap}` — worker state transitions
- `POST /api/control/clock` — `{remaining_sec}` manual clock resync
- `GET  /api/config` / `PATCH /api/config` -> `ApplyConfigResult` (validates, atomic YAML save, calls `service.apply_config()`)
- `GET  /api/calibration/monitors` — list monitors (`index`, `left`, `top`, `width`, `height`)
- `GET  /api/calibration/screenshot?monitor=1&max_dim=1920` — on-demand JPEG + `X-Monitor-Left/Top/Width/Height/Scale` headers
- `POST /api/calibration` (`CalibrationRectRequest`) — validates, snaps square, atomic `calibration.json` write, hot-swaps `BoardLocator` + re-bootstraps
- `GET  /api/stats` / `GET /api/stats/history?limit=100` — session aggregates + ring buffer moves
- `WS   /ws?after_seq=<int>&binary_frames=<0|1>` — live telemetry stream

---

## 3. Event Bus & WebSocket Protocol

### Thread-Safe Fan-Out Architecture

- Worker thread / `FrameEncoder` / `logging.Handler` never touch `WebSocket` directly.
- Each `emit_*` call invokes `self._loop.call_soon_threadsafe(self._dispatch, ...)`.
- Inside the asyncio loop, each connected client owns **two queues** (clean separation of control/telemetry vs high-rate video):
  1. `ctrl_q: asyncio.Queue[str]` (`maxsize=128`) — carries sequenced `state`, `event`, `stats`, `log` envelopes.
  2. `latest_frame: Optional[tuple[int, bytes, dict]]` + `frame_ready: asyncio.Event` — a **1-slot conflating mailbox** (newest frame overwrites any unsent frame; never piles up).
- A single writer coroutine per WS client drains `ctrl_q` with strict priority over `latest_frame`, then awaits `ws.send_text(...)` / `ws.send_bytes(...)` under a per-send timeout (`2.0s`).

### WS Protocol Message Table

All JSON messages share the common envelope: `{v: 1, type, session_id, seq, ts, resync, payload}`.

| `type` | Canonical `payload` JSON Shape | Cadence | Backpressure / Drop Policy |
| :--- | :--- | :--- | :--- |
| **`state`** | `{mode, fen, orientation, my_color, bootstrapped, game_id, ply, clock_rem_sec, clock_init_sec, grid_lock_score, calibration: {x,y,w,h,monitor}\|null, profile: {band, effective_rating, form, in_book}\|null, pending_wait_sec\|null, last_error\|null}` | On connect + every mode/turn/config/calib transition + 1 Hz heartbeat while `THINKING` | Priority; queued in `ctrl_q`. If `ctrl_q` full -> **evict slow client** (close `1008` / client reconnects and resyncs). |
| **`frame`** | `{w, h, src_w, src_h, quality, orientation, labels_visual: str[64], unknown_count, max_mad, modal_files: int[], dirty_count, last_move_uci\|null, jpeg_b64: str}` *(or binary mode: 4-byte uint32 BE JSON-meta length + UTF-8 JSON meta without `jpeg_b64` + raw JPEG bytes)* | 8–10 fps capped (100–125 ms interval) while `wants_frames`; **0 fps** when no WS client connected or during active HID drag | **Latest-wins 1-slot conflation**: overwrite `latest_frame` in place, increment per-client `dropped_frames` counter. Never stalls `ctrl_q` or worker. |
| **`event`** | `{kind: "move_detected"\|"analysis_done"\|"think_started"\|"move_played"\|"move_verified"\|"move_retry"\|"move_failed"\|"board_flipped"\|"new_game"\|"config_applied"\|"calibrated"\|"grid_lock_low"\|"failsafe_abort", data: {...}}` *(e.g. `analysis_done` includes top-5 MultiPV `[{rank, san, uci, cp, mate, depth}]`)* | Event-driven (~0.1–2 Hz) | Reliable within `ctrl_q` (`maxsize=128`) + stored in `replay_ring` (`maxlen=256`). Full queue -> drop client to force clean resync. |
| **`stats`** | `{aggregate: {games, our_moves, opp_moves, avg_think_sec, p95_think_sec, avg_pipeline_ms, rank1_rate, top3_rate, mean_eval_delta_cp, retry_rate, uptime_sec}, latest_move: MoveRecord\|null}` | Once per move + game end + hydration snapshot | Same as `event` (`ctrl_q` + `replay_ring`). |
| **`log`** | `{level: "INFO"\|"WARNING"\|"ERROR"\|"DEBUG", logger: str, msg: str, exc: str\|null}` | On Python `logging` record (rate-limited to 50/sec burst) | **Drop-oldest** if `ctrl_q` > 75% full (logs must never evict a healthy client or delay `state`/`event`). |

### Frame Encoding & Bandwidth Budget

For board crops of **640×640 to 1200×1200 px**:
- **Resize cap**: Downscale with `cv2.INTER_AREA` only if `size > 640` (keeps stream resolution at `<= 640×640`).
- **Quality**: `cv2.IMWRITE_JPEG_QUALITY = 72` (chess pieces have sharp high-contrast edges; Q=70–75 avoids ringing while keeping frames small).
- **Size & CPU budget**:
  - 640×640 BGR -> JPEG Q=72: **25–50 KB/frame** (`~33–67 KB` base64 JSON; **330–670 KB/s** at 10 fps over `127.0.0.1`).
  - `cv2.resize` (~1.0 ms for 1200->640) + `cv2.imencode` (~1.5–2.5 ms) = **2.5–3.5 ms/frame** (2.5–3.5% of 1 CPU core at 10 fps), **with GIL released inside OpenCV C++**.
  - **Binary mode (`?binary_frames=1`)**: Eliminates 33% base64 wire bloat and browser `atob()` allocation (`createImageBitmap(new Blob([jpegSlice]))`).
  - Overlay telemetry (`labels_visual`, dirty count, last-move squares) travels in JSON metadata rather than being drawn onto the BGR pixels, keeping the JPEG reusable and crisp.

### Sequencing & Reconnect Semantics

- `TelemetryHub` mints a UUID `session_id` at server startup and assigns a strictly monotonic `seq: int` (`1, 2, 3...`) to every sequenced message (`state`, `event`, `stats`, `log`) pushed into `replay_ring` (`deque(maxlen=256)`).
- `frame` messages carry `seq: 0` (ephemeral, never stored in `replay_ring` — only a single `last_frame` cache is kept for instant paint on connect).
- On reconnect, client connects to `/ws?after_seq=N&session_id=S`:
  - If `S == current_session_id` and `N` is still inside `[replay_ring[0].seq - 1, current_seq]`: hub replays missed `(seq > N)` messages in order, then sends `last_frame`, then enters live loop.
  - Otherwise (server restarted, or client fell >256 sequenced messages behind): hub emits a fresh `state` (`resync: true`), full `stats` snapshot (`resync: true`), last 100 `log` entries, and `last_frame`.

---

## 4. Config Hot-Reload Matrix & Validation Path

### Hot-Reload Classification Matrix

Grounded in exact fields of [config.py](file:///D:/Workspace/Projects/Temp/crawl/config.py) and runtime reads in [main.py](file:///D:/Workspace/Projects/Temp/crawl/main.py) / [engine.py](file:///D:/Workspace/Projects/Temp/crawl/engine.py) / [humanizer.py](file:///D:/Workspace/Projects/Temp/crawl/humanizer.py):

| Section | Field(s) | Reload Class | Exact Worker Action on `apply_config()` |
| :--- | :--- | :--- | :--- |
| **`stockfish`** | `multipv`, `nodes`, `depth` | **Live** | Update `engine.set_multipv(cfg.stockfish.multipv)` + `self.cfg.stockfish`; active on next `analyse()`. |
| **`stockfish`** | `path`, `threads`, `hash_mb` | **Engine Restart** *(auto between turns)* | Validate `os.path.isfile(path)` before commit. At next tick boundary (never mid-`analyse`), `engine.shutdown()` and spawn fresh `StockfishEngine(...)`. Guarantees OS RAM release when lowering `hash_mb`. |
| **`capture`** | `poll_idle_hz`, `poll_active_hz`, `settle_frames`, `aim_sigma_px` | **Live** | Read dynamically every tick / move; zero interruption. |
| **`capture`** | `my_color` | **Live (Idle) / Re-bootstrap (Mid-game)** | Update `detector.my_color`. If currently in a live game (`RUNNING`/`THINKING`), return `REBOOTSTRAP` warning & reset game state (or invalidate turn tracking) because whose moves trigger `_take_turn()` changed. |
| **`capture`** | `monitor` | **Re-calibrate** | Existing `calibration.json` coords belong to the old monitor. Persist config, pause capture (`UNCONFIGURED`), return `RECALIBRATE` so UI opens calibration flow. |
| **`time_control`** | `increment_sec` | **Live** | Update `time_state.increment` immediately if a game is active. |
| **`time_control`** | `initial_sec` | **Live (Next Game)** | Takes effect on next `_start_game()`; does **not** silently overwrite mid-game `remaining_clock` (operator can explicitly call `POST /api/control/clock` to resync mid-game). |
| **`timing`** | `mean_weights.*`, `dispersion.*`, `floor.*`, `clock_limits.*`, `noise.ar1_phi` | **Live** | Atomically rebuild `self._timing_params = _deep_merge(TIMING_DEFAULTS, cfg.timing)`. Active on next `sample_think_time()`. *(Note: `noise.game_pace_sd` governs `state.pace_u`, sampled once per game -> next game.)* |
| **`policy`** | `band` | **Live** | Re-create `self.profile = make_game_profile(cfg.policy.band, self.rng)` (preserving `in_book` flag if mid-game) so rating slider takes effect on the very next move. |
| **`policy`** | `book` | **Live (Resource Swap)** | Validate polyglot file opens before commit; on worker thread close old `MemoryMappedReader.close()` and swap to new reader (or `None`). |
| **`input`** | `promotion_piece`, `promo_order`, `promo_alt_prob`, `verify_timeout`, `retry_on_mismatch` | **Live** | Every field is read dynamically in `_play_move()` / `_handle_promotion()`. |
| **Top-level** | `log_level` | **Live** | `logging.getLogger("crawl").setLevel(...)` immediately. |
| **Top-level** | `log_file` | **Live (Handler Swap)** | Swap `FileHandler` on `"crawl"` logger (close old fd, open new path). |

### Validation, Ownership & Atomic Write Strategy

- **Single writer ownership**: `server.py` (under an `asyncio.Lock` `_config_lock`) is the **sole writer** of `config.yaml` and `calibration.json`. Manual external edits while running are not watched (avoids partial-write / double-reload races); CLI `run` reads once at startup.
- **Validation pipeline**:
  1. Parse `PATCH /api/config` into strict Pydantic v2 `ConfigPatchRequest` (`extra="forbid"` rejects typos).
  2. Validate `timing` override keys recursively against `TIMING_DEFAULTS` structure (reject unknown nested keys, NaN/Inf, negative bounds like `normal_min_sec > normal_max_sec` or `sigma_min > sigma_healthy`).
  3. Merge patch into current `Config` dataclasses (`config.py`), resolve relative paths (`stockfish.path`, `policy.book`), run semantic pre-flight checks (`stockfish.path` exists & is executable; `policy.book` opens cleanly as `MemoryMappedReader` if non-null).
  4. **Atomic YAML write**: Serialize to `config.yaml.tmp.<pid>`, `flush()` + `os.fsync(fd)`, then `os.replace(tmp, config_path)` (atomic on NTFS within the same directory). Keep a `config.yaml.bak` of last known-good config.
  5. **Worker handoff**: `actions = await asyncio.wrap_future(service.apply_config(new_cfg))`. If worker raises during engine respawn (e.g., broken Stockfish binary), roll back `config.yaml` from previous `Config`, return HTTP `422` with error detail, and keep the previous healthy engine running.

---

## 5. Calibration Flow in the Console

### `mss` Contention & Thread-Safety Design

On Windows, `mss.windows.MSS` stores GDI device contexts (`srcdc`, `memdc`, `bmp`) in `threading.local()`. Sharing one `mss.mss()` instance across threads leaks GDI handles or crashes.

- **Worker thread** exclusively creates, grabs, and closes `BoardLocator._sct`.
- **On-demand full-screen calibration capture** (`GET /api/calibration/screenshot?monitor=N`) runs in `asyncio.to_thread()` using a **fresh, self-contained** `with mss.mss() as sct:` block that acquires and releases its own thread-local GDI handles in ~15–30 ms.
- **HID & capture coordination**: Before opening the calibration modal, the UI calls `POST /api/control/enter_calibration` (transitions worker to `CALIBRATING`, aborting any pending think-wait and inhibiting `pydirectinput` so the bot cannot hijack the operator's cursor while dragging the rectangle). Even if the operator skips that step and hits `GET /api/calibration/screenshot` while `RUNNING`, separate `mss.mss()` instances do not contend on GDI handles (DWM handles concurrent `BitBlt` cleanly).

### Rect-Selection & Coordinate Mapping Protocol

1. **Discover monitors**: UI calls `GET /api/calibration/monitors` -> `[{index: 1, left: 0, top: 0, width: 2560, height: 1440}, ...]` (physical pixels, guaranteed by `set_dpi_awareness()`).
2. **Fetch screenshot**: UI calls `GET /api/calibration/screenshot?monitor=1&max_dim=1920`. Backend grabs `sct.monitors[monitor]`, optionally downscales by uniform factor `scale = min(1.0, max_dim / max(w, h))`, JPEG-encodes (Q=85), and returns binary image with headers:
   `X-Monitor-Index`, `X-Monitor-Left`, `X-Monitor-Top`, `X-Monitor-Width`, `X-Monitor-Height`, `X-Image-Scale`.
3. **UI drag -> physical pixels**: Operator draws `(cx0, cy0, cx1, cy1)` on the browser `<img>/<canvas>`. Client maps back to virtual-screen physical coordinates:
   ```text
   x = mon_left + round(min(cx0, cx1) / image_scale)
   y = mon_top  + round(min(cy0, cy1) / image_scale)
   w = round(abs(cx1 - cx0) / image_scale)
   h = round(abs(cy1 - cy0) / image_scale)
   ```
   *(Handles multi-monitor negative `mon_left`/`mon_top` offsets and 125%/150%/200% Windows DPI scaling transparently.)*
4. **Commit (`POST /api/calibration`)**:
   - Validates `w >= 160, h >= 160`, snaps to square `size = min(w, h)`, clamps within monitor bounds.
   - Atomically writes `calibration.json` (`tmp` + `os.replace`).
   - Sends `CMD_APPLY_CALIBRATION` to `AssistWorker`.
5. **Worker hot-swap & orientation/bootstrap interaction**:
   - Worker calls `self.locator.close()` (frees old GDI handles on the worker thread!) and constructs new `BoardLocator(x, y, size, size, monitor=monitor)`.
   - Computes immediate `grid_lock_score = locator.grid_lock_score(locator.grab())` and returns it in the POST response (warns UI if `< 1.4`, letting operator nudge/re-drag immediately!).
   - Clears `classifier.templates = {}`, `classifier.reset_cache()`, `reader._prev_gray = None`, `detector.invalidate()`, `self._prev_labels = None`, sets `self.bootstrapped = False`.
   - Transitions state to `BOOTSTRAP` (if previously running) or `IDLE` (if previously stopped): on the next tick in `BOOTSTRAP`, `classifier.bootstrap(tf)` auto-detects `"w"`/`"b"` orientation from start-position foreground luminance and verifies via `is_start_position(fen_pl)` — identical to [main.py](file:///D:/Workspace/Projects/Temp/crawl/main.py#L178-L192).

---

## 6. Stats Collection Hooks & Storage

### Per-Move Instrumentation Points

Hooked directly inside `AssistWorker._tick()` and `_take_turn()` (around [main.py](file:///D:/Workspace/Projects/Temp/crawl/main.py#L215-L333)):

| Metric | Source (Our Move) | Source (Opponent Move) |
| :--- | :--- | :--- |
| `ply`, `san`, `uci`, `by_me` | `board.ply()`, `san`, `move.uci()`, `True` | `event.ply`, `event.san`, `event.move.uci()`, `False` |
| `engine_ms` | `(t_after_analyse - turn_start) * 1000` | `None` |
| `pipeline_ms` | `(t_after_select - turn_start) * 1000` | `None` |
| `think_sec`, `wait_sec` | `sample_think_time(...)` output & actual wait before `_play_move()` | `opp_elapsed` (optional delta since our last move verified) |
| `chosen_rank`, `selection_source` | 1-based lookup of `move` in `pov` (`0` if book move not in top-K; expose optional `SelectResult` or lookup) | `None` |
| `best_cp`, `eval_delta_cp`, `eval_spread_cp` | `pov[0][1]`, `effective_cp_loss(best_cp, chosen_cp)`, `feats["eval_spread"]` | `None` (or next turn's initial `best_cp`) |
| `phase`, `clock_frac` | `feats["phase"]`, `feats["clock_frac"]` | `detect_phase(event.board_after)`, current `remaining_clock / initial_sec` |
| `verified`, `retries` | Return `(verified: bool, retries: int)` from `_play_move()` | `None`, `0` |

### Aggregates & Storage

- **In-memory ring buffer**: `StatsCollector` keeps `moves: deque[MoveRecord](maxlen=500)` and `games: deque[dict](maxlen=50)` plus running O(1) accumulators (`our_moves`, `opp_moves`, `rank1_hits`, `top3_hits`, `eval_delta_sum`, `think_samples`, `pipeline_ms_sum`, `retries_total`, `verify_failures`). Protected by a lightweight `threading.Lock` for instant `GET /api/stats` and WS hydration snapshots.
- **Persistent JSONL (`logs/stats_YYYYMMDD.jsonl`)**: Append-only UTF-8 file owned exclusively by the worker thread; one compact JSON line per `session_start`, `game_start`, `move`, and `game_end`, flushed after each write (~300 B/move, negligible I/O, crash-safe for post-game Python/DuckDB analysis).

---

## 7. Pseudocode: Service Skeleton, Asyncio Bridge & `apply_config`

### Worker Loop + Interruptible Think-Wait + Asyncio Bridge (`service.py` / `server.py`)

```python
class AssistService:
    def _worker_main(self) -> None:
        """Runs on Thread 2 (AssistWorker). Sole owner of mss, Stockfish, HID."""
        self._init_resources_on_worker()  # BoardLocator (if calib exists), StockfishEngine, book
        try:
            with InputReplayer():         # winmm timeBeginPeriod(1), FAILSAFE=True
                while not self._stop_evt.is_set():
                    t0 = time.perf_counter()
                    self._drain_commands()  # process config/calib/control at clean tick boundary

                    if self.mode in (ServiceMode.BOOTSTRAP, ServiceMode.RUNNING):
                        try:
                            self._tick()
                        except pydirectinput.FailSafeException:
                            self._transition(ServiceMode.PAUSED, reason="failsafe_corner_abort")
                            self.sink.emit_event("failsafe_abort", {})
                        except Exception as exc:
                            self._handle_worker_exception(exc)

                    elif self.mode == ServiceMode.PAUSED and self.locator and self.sink.wants_frames:
                        # Optional live preview while paused (read-only, no MoveDetector / HID)
                        bgr = self.locator.grab()
                        self._submit_frame(bgr, obs=None)

                    period = 1.0 / max(self.cfg.capture.poll_idle_hz, 1.0)
                    # Wait on cmd_wakeup so control commands execute in <1ms instead of waiting 66ms
                    self._cmd_wakeup.wait(timeout=max(0.0, period - (time.perf_counter() - t0)))
                    self._cmd_wakeup.clear()
        finally:
            self._teardown_resources_on_worker()  # close BoardLocator._sct, book_reader, engine, stats

    def _take_turn(self, event: MoveEvent) -> None:
        self._transition(ServiceMode.THINKING)
        turn_start = time.perf_counter()
        board = self.detector.board

        # 1. Analyse (Stockfish runs in subprocess; GIL released while waiting on pipe)
        sf = self.cfg.stockfish
        cands = self.engine.analyse(board, nodes=sf.nodes or None, depth=sf.depth)
        t_eng = time.perf_counter()
        pov = [(c.move, *to_pov(c.cp, c.mate, board.turn)) for c in cands] or [(next(iter(board.legal_moves)), 0.0, None)]
        self.sink.emit_event("analysis_done", {
            "ply": event.ply,
            "candidates": [{"rank": c.multipv, "san": c.san, "uci": c.move.uci(), "cp": c.cp, "mate": c.mate, "depth": c.depth} for c in cands],
        })

        # 2. Select move + sample think time
        move = select_move(pov, PositionContext(board, event.move, event.board_before.is_capture(event.move),
                                                self.profile, self.book_reader, self.rng))
        san = board.san(move)
        feats = self._timing_features(board, pov, move, event.board_before.is_capture(event.move))
        think = sample_think_time(feats, self.time_state, params=self._timing_params, rng=self.rng)
        pipeline_ms = (time.perf_counter() - turn_start) * 1000.0
        wait = max(0.10, think - (time.perf_counter() - turn_start))
        deadline = time.perf_counter() + wait
        self.sink.emit_event("think_started", {"san": san, "uci": move.uci(), "think_sec": round(think, 2), "wait_sec": round(wait, 2)})

        # 3. Interruptible think-wait: keeps live video + clock + abort/pause responsive!
        while time.perf_counter() < deadline:
            self._drain_commands()
            if self._stop_evt.is_set() or self.mode != ServiceMode.THINKING or self._abort_turn_evt.is_set():
                self._abort_turn_evt.clear()
                return
            bgr = self.locator.grab()
            obs = self.classifier.classify(self.reader.extract(bgr))
            self._submit_frame(bgr, obs)
            if is_start_position(self.obs_fen_placement(obs)):
                self._start_game()
                return
            rem = deadline - time.perf_counter()
            self._cmd_wakeup.wait(timeout=min(rem, 1.0 / self.cfg.capture.poll_idle_hz))
            self._cmd_wakeup.clear()

        # 4. HID Replay + Verify (briefly mute FrameEncoder during drag to avoid GIL jitter)
        self._transition(ServiceMode.PLAYING)
        self._encoder.set_muted(True)
        try:
            verified, retries = self._play_move(move, san)  # verification loop also calls _submit_frame
        finally:
            self._encoder.set_muted(False)

        # 5. Clock update + Stats hook + emit
        used = time.perf_counter() - turn_start
        self.time_state.remaining_clock = max(1.0, self.time_state.remaining_clock - used + self.cfg.time_control.increment_sec)
        rec = self._build_move_record(event.ply + 1, san, move, pov, feats, think, wait, pipeline_ms,
                                      (t_eng - turn_start) * 1000.0, verified, retries)
        self.sink.emit_stats(self.stats.record_move(rec))
        self._transition(ServiceMode.RUNNING)

# --- Asyncio Bridge (server.py: TelemetryHub) ---

class TelemetryHub:
    def emit_event(self, kind: str, payload: dict) -> None:
        if self._loop.is_closed():
            return
        self._loop.call_soon_threadsafe(self._broadcast_sequenced, "event", {"kind": kind, "data": payload})

    def emit_frame(self, jpeg_bytes: bytes, meta: dict) -> None:
        if self._loop.is_closed() or not self._clients:
            return
        self._loop.call_soon_threadsafe(self._broadcast_frame, jpeg_bytes, meta)

    def _broadcast_sequenced(self, msg_type: str, payload: dict) -> None:
        self._seq += 1
        env = {"v": 1, "type": msg_type, "session_id": self.session_id, "seq": self._seq,
               "ts": time.time(), "resync": False, "payload": payload}
        raw = json.dumps(env, separators=(",", ":"))
        self._replay.append((self._seq, raw))
        for client in list(self._clients.values()):
            if msg_type == "log" and client.ctrl_q.qsize() >= int(client.ctrl_q.maxsize * 0.75):
                client.dropped_logs += 1
                continue
            try:
                client.ctrl_q.put_nowait(raw)
            except asyncio.QueueFull:
                client.evict("slow_consumer")  # closes WS 1008; client reconnects & resyncs

    def _broadcast_frame(self, jpeg_bytes: bytes, meta: dict) -> None:
        self._last_frame = (jpeg_bytes, meta)
        for client in list(self._clients.values()):
            if client.pending_frame is not None:
                client.dropped_frames += 1
            client.pending_frame = (jpeg_bytes, meta)  # latest-wins overwrite
            client.frame_ready.set()
```

### `apply_config(cfg) -> list[RestartNeeded]` Path

```python
# Called on uvicorn asyncio thread inside PATCH /api/config (under _config_lock):
async def patch_config(req: ConfigPatchRequest) -> ApplyConfigResult:
    async with config_lock:
        old_cfg = service.get_config_copy()
        new_cfg = merge_and_validate_config(old_cfg, req)  # validates timing tree + file existence
        save_config_atomic(config_path, new_cfg)           # tmp + fsync + os.replace
        try:
            actions = await asyncio.wrap_future(service.apply_config(new_cfg))
        except Exception as exc:
            save_config_atomic(config_path, old_cfg)       # rollback YAML on worker apply failure
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return ApplyConfigResult(applied=True, actions=actions, config=asdict(new_cfg))

# Executed synchronously on AssistWorker thread inside _drain_commands():
def _apply_config_on_worker(self, new_cfg: Config) -> list[RestartNeeded]:
    old = self.cfg
    actions: list[RestartNeeded] = []

    # 1. Engine (restart only if path/threads/hash changed; else live multipv/nodes/depth)
    if (new_cfg.stockfish.path != old.stockfish.path or
        new_cfg.stockfish.threads != old.stockfish.threads or
        new_cfg.stockfish.hash_mb != old.stockfish.hash_mb):
        new_eng = StockfishEngine(new_cfg.stockfish.path, threads=new_cfg.stockfish.threads,
                                  hash_mb=new_cfg.stockfish.hash_mb, multipv=new_cfg.stockfish.multipv)
        old_eng, self.engine = self.engine, new_eng
        old_eng.shutdown(timeout=2.0)  # swap-after-ready: failed spawn preserves old engine!
        actions.append(RestartNeeded.ENGINE_RESTART)
    elif new_cfg.stockfish.multipv != old.stockfish.multipv:
        self.engine.set_multipv(new_cfg.stockfish.multipv)

    # 2. Policy book + band (live swap)
    if new_cfg.policy.book != old.policy.book:
        new_book = chess.polyglot.MemoryMappedReader(new_cfg.policy.book) if new_cfg.policy.book else None
        if self.book_reader is not None:
            self.book_reader.close()
        self.book_reader = new_book
    if new_cfg.policy.band != old.policy.band and self.profile is not None:
        in_book = self.profile.in_book
        self.profile = make_game_profile(new_cfg.policy.band, self.rng)
        self.profile.in_book = in_book

    # 3. Timing + TimeControl + Input + Logging (live)
    self._timing_params = _deep_merge(TIMING_DEFAULTS, new_cfg.timing)
    if self.time_state is not None:
        self.time_state.increment = new_cfg.time_control.increment_sec
    if new_cfg.log_level != old.log_level:
        logging.getLogger("crawl").setLevel(new_cfg.log_level.upper())

    # 4. Capture structural changes
    if new_cfg.capture.monitor != old.capture.monitor:
        self._close_locator()
        self.bootstrapped = False
        self._transition(ServiceMode.UNCONFIGURED)
        actions.append(RestartNeeded.RECALIBRATE)
    elif new_cfg.capture.my_color != old.capture.my_color:
        self.detector.my_color = chess.WHITE if new_cfg.capture.my_color == "w" else chess.BLACK
        if self.mode in (ServiceMode.RUNNING, ServiceMode.THINKING):
            self.bootstrapped = False
            self.detector.invalidate()
            self._transition(ServiceMode.BOOTSTRAP)
            actions.append(RestartNeeded.REBOOTSTRAP)

    self.cfg = new_cfg
    self.sink.emit_event("config_applied", {"actions": [a.value for a in actions]})
    self.sink.emit_state(self.get_state_snapshot())
    return actions or [RestartNeeded.NONE]
```

---

## 8. Ranked Failure Modes, Mitigations & Restart Policy

| Rank | Failure Mode | Root Cause in Codebase | Mitigation | Restart / Recovery Policy |
| :--- | :--- | :--- | :--- | :--- |
| **1** | **Engine pipe deadlock / hanging shutdown** | `SimpleEngine.popen_uci()` ([engine.py](file:///D:/Workspace/Projects/Temp/crawl/engine.py#L72)) runs a **non-daemon** asyncio thread. Calling `quit()` while `analyse()` is mid-search or Stockfish has crashed blocks indefinitely, hanging `Ctrl+C` / uvicorn exit. | Add `StockfishEngine.shutdown(timeout=2.0)`: signal worker `stop_evt`, let in-flight node-capped search finish (~200–400 ms); if still alive, send `stop` -> `close()` -> `proc.terminate()` -> `proc.kill()`. Never call `quit()` cross-thread while `analyse()` runs. | On mid-game `EngineTerminatedError` / `TimeoutError`: worker automatically respawns `StockfishEngine` (up to 3x with 1s backoff); after 3 consecutive crashes, transition to `ERROR` + emit alert. |
| **2** | **`pydirectinput` coexistence & HID cursor/GIL conflict** | (a) [input_sim.py](file:///D:/Workspace/Projects/Temp/crawl/input_sim.py#L70-L71) spins `while perf_counter() < target: pass` for ~2 ms every 8 ms (holds GIL); (b) OS cursor moves fight operator clicking console UI; (c) slamming mouse corner raises `FailSafeException`; (d) `timeBeginPeriod(1)` leaks if exit skipped. | (a) Mute `FrameEncoder` during the ~400 ms `PLAYING` phase & use `time.sleep(0)` in spin tail when >0.4 ms remains; (b) `CALIBRATING`/`PAUSED` inhibits all HID replay; (c) catch `FailSafeException` explicitly (transition to `PAUSED`, never auto-resume!); (d) keep `with InputReplayer():` wrapping the worker loop `finally`. | `FailSafeException` -> **hard pause** (`PAUSED`, manual operator `Resume` required). Never auto-restart HID after a failsafe abort. |
| **3** | **Windows `mss` thread-affinity & GDI handle leaks** | `BoardLocator.__init__` ([capture.py](file:///D:/Workspace/Projects/Temp/crawl/capture.py#L210)) creates `mss.mss()` with thread-local GDI `HDC`/`HBITMAP` and lacks `.close()`. Creating on uvicorn thread + grabbing on worker thread leaks GDI handles until Windows hits the 10,000 GDI object limit (`ScreenShotError`). | Construct, call `.grab()`, and `.close()` `BoardLocator` **exclusively on `AssistWorker`**. On-demand calibration uses a self-contained `with mss.mss() as sct:` inside `asyncio.to_thread()`. Add `BoardLocator.close()`. | On transient `ScreenShotError` (e.g. UAC prompt / lock screen / RDP switch): close & recreate `BoardLocator._sct` on worker thread with 0.5s backoff; pause after 10 consecutive failures (`ERROR`). |
| **4** | **Worker thread crash (unhandled OpenCV / detector / OS error)** | Any uncaught exception escaping `_worker_main()` silently kills automation while uvicorn keeps serving stale HTTP `200`. | Wrap `_tick()` in structured error handling: count consecutive tick failures (`max_consecutive=5` -> backoff -> `ERROR` state with traceback in `last_error` + `log` + `state` push). Expose `POST /api/control/restart_worker` for manual recovery if thread exits unexpectedly. | Transient tick errors (<5 consecutive): log + continue next tick. Persistent fault (>=5) or fatal thread exit: transition to `ERROR`, stop HID, notify console; never infinite-tight-loop crash-restart. |
| **5** | **WS client disconnect mid-frame / slow browser tab** | Background browser tab throttles JS timers -> TCP send buffer fills -> `await ws.send_text()` hangs -> stalls hub or balloons RAM with queued 50 KB JPEGs. | Per-client 1-slot conflating frame mailbox + bounded `ctrl_q(128)` + `asyncio.wait_for(ws.send_*, timeout=2.0)`. Catch `WebSocketDisconnect`/`ConnectionResetError`/`TimeoutError` in the client writer task and clean up immediately; worker is never touched. | Slow/dead client evicted (`1008`) without impacting other clients or worker; frontend reconnects with exponential backoff + `?after_seq=N` resync. |
| **6** | **GIL & CPU budget under 10 fps JPEG + 15–25 Hz OpenCV + Stockfish** | Uncapped 1200×1200 JPEG encoding or encoding on the worker/asyncio thread causes tick jitter and WS latency spikes; Stockfish using too many threads starves capture + browser. | Offload encoding to dedicated `FrameEncoder` thread (skips when `wants_frames == False`), cap output at `640px` Q=72 (`cv2.resize`/`imencode` release GIL, ~3 ms/frame = ~3% of 1 core), enforce `stockfish.threads <= max(1, os.cpu_count() - 2)` warning in validator. | Automatic adaptive frame skipping via 1-slot conflation: if encoder takes >100 ms under load, intermediate frames drop silently with zero latency buildup. |
| **7** | **Config / calibration mutation race or torn `config.yaml`** | Concurrent `PATCH /api/config` requests or crash mid-write corrupts `config.yaml`; mutating `self.cfg` from uvicorn thread tears state mid-turn. | Serialize writes under `server._config_lock`; write `tmp` + `fsync` + `os.replace`; treat `Config` as an immutable snapshot swapped only inside `_drain_commands()` on `AssistWorker`. | Swap-after-ready pattern (spawn new Stockfish / open new book before closing old) + YAML rollback guarantees failed reloads leave the running service intact. |
| **8** | **Localhost control-plane exposure (HID injection risk)** | Binding uvicorn to `0.0.0.0` or accepting cross-origin WS from arbitrary web pages lets a malicious site trigger `pydirectinput` mouse moves or read screenshots. | Hard-default bind to `127.0.0.1:8765`, enforce strict `Origin` header allowlist (`http://127.0.0.1:8765`, `http://localhost:8765`) on WS + mutating REST endpoints, optional `--token` bearer header. | Reject non-local `Origin` with HTTP `403` / WS `4403` before accepting socket. |
