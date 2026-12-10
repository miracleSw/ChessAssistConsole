"""AssistService: the assist loop as a worker-thread service.

Migrates the blocking `AssistApp` run loop out of main.py so both the headless
CLI (`main.py run`) and the console server (`main.py serve`) drive the exact
same code. Thread ownership (docs/design_console_backend.md):

  Thread 1  uvicorn asyncio   - routes, TelemetryHub, config/calib file writes
  Thread 2  AssistWorker      - mss, classifier, detector, engine, HID, stats
  Thread 3  FrameEncoder      - conflating 1-slot JPEG encode (skipped at 0 fps)
  child     stockfish         - UCI pipes

Commands cross into the worker through a queue + Future; telemetry crosses
out through an EventSink (TelemetryHub or NullEventSink) via the sink's own
thread-safe bridge.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import queue
import threading
import time
from collections import deque
from concurrent.futures import Future
from typing import Any, Optional

import chess
import mss
import numpy as np
import pydirectinput

from boardstate import (
    MoveDetector, chess_to_vis, is_180_flip, is_start_position,
    placement_to_fen, to_chess_order,
)
from capture import BoardLocator, BoardReader, PieceClassifier, auto_locate_board
from overlay import BoardOverlay
from config import (
    Config, compact_project_path, config_to_dict, resolve_project_path,
    save_config_atomic,
)
from engine import StockfishEngine
from humanizer import (
    TIMING_DEFAULTS, GameTimeState, PositionContext, _deep_merge, detect_phase,
    effective_cp_loss, make_game_profile, sample_think_time, select_move, to_pov,
)
from input_sim import InputReplayer, replay
from protocol import (
    CalibrationRectRequest, ConfigPatchRequest, MoveRecord, RestartNeeded,
    ServiceMode,
)
from trajectories import generate_click_path, generate_drag_path

log = logging.getLogger("crawl.service")

TICK_ERROR_LIMIT = 5


# --------------------------------------------------------------------------- #
# sinks
# --------------------------------------------------------------------------- #

class NullEventSink:
    """Headless CLI sink: frames/logs/stats accepted and dropped."""

    def emit_event(self, kind: str, payload: dict) -> None: ...
    def emit_state(self, snapshot: dict) -> None: ...
    def emit_stats(self, payload: dict) -> None: ...
    def emit_log(self, record: dict) -> None: ...
    def emit_frame(self, jpeg_bytes: bytes, meta: dict) -> None: ...

    @property
    def wants_frames(self) -> bool:
        return False


class FrameEncoder(threading.Thread):
    """Single-slot conflating JPEG encoder; 0% CPU when nobody watches."""

    def __init__(self, sink, max_dim: int = 768, quality: int = 82,
                 max_fps: float = 15.0) -> None:
        super().__init__(name="frame-encoder", daemon=True)
        self._sink = sink
        self._max_dim = max_dim
        self._quality = quality
        self._interval = 1.0 / max_fps
        self._slot: Optional[tuple[np.ndarray, dict]] = None
        self._lock = threading.Lock()
        self._wakeup = threading.Event()
        self._stop_evt = threading.Event()
        self._muted = False

    def submit(self, bgr: np.ndarray, meta: dict) -> None:
        with self._lock:
            self._slot = (bgr, meta)
        self._wakeup.set()

    def set_muted(self, muted: bool) -> None:
        self._muted = muted

    def stop(self) -> None:
        self._stop_evt.set()
        self._wakeup.set()

    def run(self) -> None:
        import cv2
        last = 0.0
        while not self._stop_evt.is_set():
            with self._lock:
                item, self._slot = self._slot, None
            if item is None:
                self._wakeup.wait(self._interval)
                self._wakeup.clear()
                continue
            if self._muted:
                continue  # dropped during HID drag; newer frame replaces it
            wait = self._interval - (time.perf_counter() - last)
            if wait > 0:
                self._wakeup.wait(wait)
                self._wakeup.clear()
                with self._lock:  # take the newest frame after the wait
                    item, self._slot = self._slot, None
                    if item is None:
                        continue
            bgr, meta = item
            h, w = bgr.shape[:2]
            if max(h, w) > self._max_dim:
                scale = self._max_dim / max(h, w)
                bgr = cv2.resize(bgr, (int(w * scale), int(h * scale)),
                                 interpolation=cv2.INTER_AREA)
            ok, buf = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, self._quality])
            last = time.perf_counter()
            if ok:
                try:
                    self._sink.emit_frame(buf.tobytes(), meta)
                except Exception:  # noqa: BLE001
                    log.debug("frame emit error", exc_info=True)


# --------------------------------------------------------------------------- #
# stats
# --------------------------------------------------------------------------- #

class StatsCollector:
    """Ring buffer + O(1) accumulators + append-only JSONL (worker-owned)."""

    def __init__(self, jsonl_path: Optional[str] = None, max_moves: int = 500,
                 max_games: int = 50) -> None:
        self._moves: deque[MoveRecord] = deque(maxlen=max_moves)
        self._games: deque[dict] = deque(maxlen=max_games)
        self._think: list[float] = []
        self._lock = threading.Lock()
        self._fh = open(jsonl_path, "a", encoding="utf-8") if jsonl_path else None
        self._acc = {
            "games": 0, "our_moves": 0, "opp_moves": 0, "rank1_hits": 0,
            "top3_hits": 0, "eval_delta_sum": 0.0, "eval_delta_n": 0,
            "pipeline_ms_sum": 0.0, "retries_total": 0, "verify_failures": 0,
        }
        self._started = time.time()
        self._game_id: Optional[str] = None

    def start_game(self, game_id: str, band: int, effective_rating: float,
                   form: float, initial_clock: float) -> None:
        with self._lock:
            self._game_id = game_id
            self._games.append({"game_id": game_id, "band": band,
                                "effective_rating": effective_rating, "form": form,
                                "initial_clock": initial_clock, "ts": time.time(),
                                "moves": 0})
            self._acc["games"] += 1

    def record_move(self, rec: MoveRecord) -> dict:
        with self._lock:
            self._moves.append(rec)
            if self._games:
                self._games[-1]["moves"] += 1
            a = self._acc
            if rec.by_me:
                a["our_moves"] += 1
                if rec.think_sec:
                    self._think.append(rec.think_sec)
                    if len(self._think) > 4000:
                        del self._think[:1000]
                if rec.chosen_rank == 1:
                    a["rank1_hits"] += 1
                if rec.chosen_rank in (1, 2, 3):
                    a["top3_hits"] += 1
                if rec.eval_delta_cp is not None:
                    a["eval_delta_sum"] += rec.eval_delta_cp
                    a["eval_delta_n"] += 1
                if rec.pipeline_ms:
                    a["pipeline_ms_sum"] += rec.pipeline_ms
                a["retries_total"] += rec.retries
                if rec.verified is False:
                    a["verify_failures"] += 1
            else:
                a["opp_moves"] += 1
            snap = self.snapshot()
        if self._fh:
            try:
                self._fh.write(json.dumps(rec.model_dump(), separators=(",", ":")) + "\n")
                self._fh.flush()
            except Exception:  # noqa: BLE001
                log.debug("jsonl write error", exc_info=True)
        return snap

    def end_game(self, reason: str) -> Optional[dict]:
        with self._lock:
            if self._games:
                self._games[-1]["end_reason"] = reason
            return self.snapshot()

    def snapshot(self) -> dict:
        a = self._acc
        our = max(a["our_moves"], 1)
        think = sorted(self._think)

        def pct(p: float) -> Optional[float]:
            if not think:
                return None
            return round(think[min(len(think) - 1, int(len(think) * p))], 2)

        return {
            "aggregate": {
                "games": a["games"], "our_moves": a["our_moves"],
                "opp_moves": a["opp_moves"],
                "avg_think_sec": round(sum(think) / len(think), 2) if think else None,
                "p50_think_sec": pct(0.50), "p95_think_sec": pct(0.95),
                "avg_pipeline_ms": round(a["pipeline_ms_sum"] / our, 1) if a["our_moves"] else None,
                "rank1_rate": round(a["rank1_hits"] / our, 3) if a["our_moves"] else None,
                "top3_rate": round(a["top3_hits"] / our, 3) if a["our_moves"] else None,
                "mean_eval_delta_cp": round(a["eval_delta_sum"] / a["eval_delta_n"], 1)
                if a["eval_delta_n"] else None,
                "retry_rate": round(a["retries_total"] / our, 3) if a["our_moves"] else None,
                "uptime_sec": round(time.time() - self._started, 1),
            },
            "latest_move": self._moves[-1].model_dump() if self._moves else None,
            "moves": [m.model_dump() for m in reversed(self._moves)],
            "games": list(self._games),
        }

    def close(self) -> None:
        if self._fh:
            try:
                self._fh.close()
            except Exception:  # noqa: BLE001
                pass


# --------------------------------------------------------------------------- #
# config merge
# --------------------------------------------------------------------------- #

def merge_config_patch(cfg: Config, patch: ConfigPatchRequest) -> Config:
    new = copy.deepcopy(cfg)
    if patch.stockfish:
        for f in ("path", "threads", "hash_mb", "multipv", "depth", "nodes"):
            v = getattr(patch.stockfish, f)
            if v is not None:
                setattr(new.stockfish, f, v)
    if patch.capture:
        for f in ("monitor", "my_color", "auto_play", "poll_idle_hz",
                  "poll_active_hz", "settle_frames", "aim_sigma_px"):
            v = getattr(patch.capture, f)
            if v is not None:
                setattr(new.capture, f, v)
    if patch.time_control:
        for f in ("initial_sec", "increment_sec"):
            v = getattr(patch.time_control, f)
            if v is not None:
                setattr(new.time_control, f, v)
    if patch.policy:
        if patch.policy.band is not None:
            new.policy.band = patch.policy.band
        if patch.policy.book is not None:
            new.policy.book = patch.policy.book or None
    if patch.input:
        for f in ("promotion_piece", "promo_order", "promo_alt_prob",
                  "verify_timeout", "retry_on_mismatch"):
            v = getattr(patch.input, f)
            if v is not None:
                setattr(new.input, f, v)
    if patch.timing is not None:
        if patch.timing == {}:
            new.timing = {}
        else:
            new.timing = _deep_merge(new.timing, patch.timing)
    if patch.log_level:
        new.log_level = patch.log_level
    if patch.log_file:
        new.log_file = patch.log_file
    if new.stockfish.path:
        new.stockfish.path = compact_project_path(new.stockfish.path)
    if new.policy.book:
        new.policy.book = compact_project_path(new.policy.book)
    return new


# --------------------------------------------------------------------------- #
# service
# --------------------------------------------------------------------------- #

class AssistService:
    def __init__(self, cfg: Config, config_path: str, calib_path: str,
                 sink, stats_path: Optional[str] = "logs/stats.jsonl",
                 enable_overlay: bool = False) -> None:
        self.cfg = cfg
        self.config_path = config_path
        self.calib_path = calib_path
        self.sink = sink
        self.rng = np.random.default_rng()

        self.mode = ServiceMode.UNCONFIGURED
        self.last_error: Optional[str] = None
        self.grid_lock_score: Optional[float] = None
        self.pending_wait_sec: Optional[float] = None
        self._pending_move: Optional[dict] = None
        self._advised_move: Optional[dict] = None
        self._advised_fen: Optional[str] = None
        self._last_candidates: list[dict] = []
        self._last_eval: Optional[dict] = None
        self.game_id: Optional[str] = None
        self._last_relock_ts: float = 0.0
        self._low_lock_streak: int = 0
        self._desync_ticks: int = 0

        self.overlay: Optional[BoardOverlay] = BoardOverlay() if enable_overlay else None

        self.reader = BoardReader()
        self.classifier = PieceClassifier()
        init_color = "w" if cfg.capture.my_color == "auto" else cfg.capture.my_color
        self.detector = MoveDetector(init_color)
        self.engine: Optional[StockfishEngine] = None
        self.book_reader = None
        self.locator: Optional[BoardLocator] = None
        self.profile = None
        self.time_state: Optional[GameTimeState] = None
        self._timing_params = _deep_merge(TIMING_DEFAULTS, cfg.timing)
        self.bootstrapped = False
        self._bootstrap_attempts = 0
        self._bootstrap_reason: Optional[str] = None
        self._midgame_stable_pl: Optional[list] = None
        self._midgame_cand_pl: Optional[list] = None
        self._midgame_settle: int = 0
        self._templates_path = (os.path.join(os.path.dirname(os.path.abspath(stats_path)),
                                             "templates_cache.npz")
                                if stats_path else None)
        self._prev_labels: Optional[list] = None
        self._frame_count = 0
        self._tick_errors = 0

        self.stats = StatsCollector(stats_path)
        self.encoder = FrameEncoder(sink)

        self._cmds: queue.Queue = queue.Queue()
        self._stop_evt = threading.Event()
        self._wakeup = threading.Event()
        self._abort_turn = threading.Event()
        self._play_now = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._seq = 0
        self._seq_lock = threading.Lock()

        self._load_calibration_file()

    # -- lifecycle ------------------------------------------------------------

    def start_worker(self, auto_run: bool = False) -> None:
        self._auto_run = auto_run
        self._thread = threading.Thread(target=self._worker_main,
                                        name="assist-worker", daemon=False)
        self._thread.start()
        self.encoder.start()
        if self.overlay:
            self.overlay.start()
        if auto_run:
            if self.locator is None:
                raise RuntimeError("no calibration - calibrate first")
            self.cmd_start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop_evt.set()
        self._wakeup.set()
        if self._thread:
            self._thread.join(timeout=timeout)
        self.encoder.stop()
        self.encoder.join(timeout=2.0)
        if self.overlay:
            self.overlay.stop()
        self.stats.close()

    def request_stop(self) -> None:
        """Signal the worker loop from any thread (CLI Ctrl+C bridge)."""
        self._stop_evt.set()
        self._wakeup.set()

    def wait(self) -> None:
        while not self._stop_evt.is_set():
            time.sleep(0.25)

    # -- commands (asyncio thread -> worker) -------------------------------------

    def _send(self, cmd: str, **kwargs) -> Future:
        fut: Future = Future()
        self._cmds.put((cmd, kwargs, fut))
        self._wakeup.set()
        return fut

    def cmd_start(self) -> Future: return self._send("start")
    def cmd_pause(self) -> Future: return self._send("pause")
    def cmd_resume(self) -> Future: return self._send("resume")
    def cmd_stop_game(self) -> Future: return self._send("stop_game")
    def cmd_abort_turn(self) -> Future: return self._send("abort_turn")
    def cmd_play_now(self) -> Future: return self._send("play_now")
    def cmd_rebootstrap(self) -> Future: return self._send("rebootstrap")
    def cmd_attach_midgame(self, turn: str) -> Future:
        return self._send("attach_midgame", turn=turn)
    def cmd_set_turn(self, turn: str) -> Future:
        return self._send("set_turn", turn=turn)
    def cmd_resync(self, turn: Optional[str] = None) -> Future:
        return self._send("resync", turn=turn)
    def cmd_auto_align(self, monitor: Optional[int] = None) -> Future:
        return self._send("auto_align", monitor=monitor)
    def cmd_set_overlay(self, enabled: bool) -> Future:
        return self._send("set_overlay", enabled=enabled)
    def cmd_enter_calibration(self) -> Future: return self._send("enter_calibration")
    def cmd_sync_clock(self, remaining_sec: float) -> Future:
        return self._send("sync_clock", remaining_sec=remaining_sec)
    def cmd_apply_config(self, new_cfg: Config) -> Future:
        return self._send("apply_config", cfg=new_cfg)
    def cmd_apply_calibration(self, rect: CalibrationRectRequest) -> Future:
        return self._send("apply_calibration", rect=rect)

    # -- read-only snapshots ------------------------------------------------------

    def get_state_snapshot(self) -> dict:
        det = self.detector
        return {
            "mode": self.mode.value,
            "fen": det.board.fen() if det else None,
            "orientation": self.classifier.orientation if self.bootstrapped else None,
            "my_color": self.cfg.capture.my_color,
            "auto_play": self.cfg.capture.auto_play,
            "effective_my_color": ("w" if self.detector.my_color == chess.WHITE else "b")
            if det else None,
            "bootstrapped": self.bootstrapped,
            "bootstrap_attempts": self._bootstrap_attempts,
            "bootstrap_reason": self._bootstrap_reason,
            "has_cached_templates": bool(self._templates_path and os.path.isfile(self._templates_path)),
            "game_id": self.game_id,
            "ply": len(det.history) if det else 0,
            "clock_rem_sec": round(self.time_state.remaining_clock, 1) if self.time_state else None,
            "clock_init_sec": self.cfg.time_control.initial_sec,
            "grid_lock_score": self.grid_lock_score,
            "calibration": self._calib_dict(),
            "profile": ({"band": self.cfg.policy.band,
                         "effective_rating": round(self.profile.effective_rating),
                         "form": round(self.profile.form_multiplier, 2),
                         "in_book": self.profile.in_book}
                        if self.profile else None),
            "pending_wait_sec": self.pending_wait_sec,
            "pending_move": self._pending_move,
            "advised_move": self._advised_move,
            "last_candidates": list(self._last_candidates),
            "last_eval": dict(self._last_eval) if self._last_eval else None,
            "overlay_enabled": self.overlay.enabled if self.overlay else False,
            "overlay_supported": self.overlay.supported if self.overlay else False,
            "desynced": self._desync_ticks >= 8,
            "last_error": self.last_error,
        }

    def get_stats_snapshot(self) -> dict:
        return self.stats.snapshot()

    def get_config_dict(self) -> dict:
        return config_to_dict(self.cfg)

    def _calib_dict(self) -> Optional[dict]:
        if self.locator:
            return {"x": self.locator.x, "y": self.locator.y,
                    "w": self.locator.size, "h": self.locator.size,
                    "monitor": self.locator.monitor}
        calib = load_calibration(self.calib_path)
        if calib:
            return calib
        return None

    # -- worker ---------------------------------------------------------------------

    def _worker_main(self) -> None:
        log.info("assist worker starting (mode=%s)", self.mode.value)
        self._init_resources()
        if self._auto_run and self.locator:
            self._transition(ServiceMode.BOOTSTRAP if not self.bootstrapped
                             else ServiceMode.RUNNING)
        try:
            with InputReplayer():
                while not self._stop_evt.is_set():
                    t0 = time.perf_counter()
                    self._drain_commands()
                    mode = self.mode
                    if mode in (ServiceMode.BOOTSTRAP, ServiceMode.RUNNING):
                        try:
                            self._tick()
                            self._tick_errors = 0
                        except pydirectinput.FailSafeException:
                            self._transition(ServiceMode.PAUSED,
                                             reason="failsafe_corner_abort")
                            self.sink.emit_event("failsafe_abort", {})
                        except Exception as exc:  # noqa: BLE001
                            self._tick_errors += 1
                            log.exception("tick error")
                            if self._tick_errors >= TICK_ERROR_LIMIT:
                                self.last_error = repr(exc)
                                self._transition(ServiceMode.ERROR, reason="tick_errors")
                    elif mode == ServiceMode.PAUSED and self.locator and self.sink.wants_frames:
                        bgr = self.locator.grab()
                        self.encoder.submit(bgr, {"kind": "preview"})
                    period = 1.0 / max(self.cfg.capture.poll_idle_hz, 1.0)
                    elapsed = time.perf_counter() - t0
                    self._wakeup.wait(timeout=max(0.0, period - elapsed))
                    self._wakeup.clear()
        finally:
            self._teardown_resources()
            log.info("assist worker stopped")

    def _init_resources(self) -> None:
        if self._calib:
            self.locator = BoardLocator(self._calib["x"], self._calib["y"],
                                        self._calib["w"], self._calib["h"],
                                        monitor=self._calib.get("monitor", 1))
        self.engine = StockfishEngine(resolve_project_path(self.cfg.stockfish.path),
                                      threads=self.cfg.stockfish.threads,
                                      hash_mb=self.cfg.stockfish.hash_mb,
                                      multipv=self.cfg.stockfish.multipv)
        self._open_book()

    def _teardown_resources(self) -> None:
        self.encoder.set_muted(True)
        if self.locator:
            self.locator.close()
            self.locator = None
        if self.engine:
            self.engine.shutdown(timeout=2.0)
            self.engine = None
        if self.book_reader:
            try:
                self.book_reader.close()
            except Exception:  # noqa: BLE001
                pass

    def _open_book(self) -> None:
        path = resolve_project_path(self.cfg.policy.book) if self.cfg.policy.book else None
        old, self.book_reader = self.book_reader, None
        if path:
            try:
                import chess.polyglot
                self.book_reader = chess.polyglot.MemoryMappedReader(path)
            except Exception:  # noqa: BLE001
                log.warning("book load failed: %s", path, exc_info=True)
        if old:
            try:
                old.close()
            except Exception:  # noqa: BLE001
                pass

    def _sync_overlay(self) -> None:
        if not self.overlay:
            return
        rect = (self.locator.x, self.locator.y, self.locator.size) if self.locator else None
        orient = self.classifier.orientation or "w"
        active_move = self._pending_move or self._advised_move
        primary_uci = active_move.get("uci") if active_move else None
        secondary_uci = None
        if not self.cfg.capture.auto_play and len(self._last_candidates) >= 2 and primary_uci:
            c2 = self._last_candidates[1]
            if c2.get("uci") and c2["uci"] != primary_uci:
                secondary_uci = c2["uci"]

        status = ""
        tone = "ok"
        if self.mode == ServiceMode.THINKING and self._pending_move:
            rem = self.pending_wait_sec or self._pending_move.get("wait_sec") or 0.0
            status = f"Thinking {rem:.1f}s · {self._pending_move.get('san', '')}"
            tone = "accent"
        elif self.mode == ServiceMode.PLAYING:
            status = "Moving piece · Hands off"
            tone = "accent"
        elif self.mode == ServiceMode.RUNNING:
            if not self.cfg.capture.auto_play and self._advised_move:
                ev = self._last_eval
                ev_str = ""
                if ev:
                    ev_str = f" (M{ev['mate']})" if ev.get("mate") is not None else f" ({ev['cp']/100:+.2f})"
                status = f"Guide: {self._advised_move['san']}{ev_str}"
                tone = "ok"
            else:
                status = "Live · Watching" if not self.cfg.capture.auto_play else "Auto-Play · Watching"
                tone = "ok"
        elif self.mode == ServiceMode.BOOTSTRAP:
            if self._bootstrap_reason == "midgame":
                status = "Mid-game · Make/wait 1 move or click Attach"
            elif self._bootstrap_reason == "covered":
                status = "Board hidden — searching…"
            else:
                status = "Scanning chessboard…"
            tone = "warn"
        elif self.mode == ServiceMode.PAUSED:
            status = "Paused"
            tone = "warn"
        elif self.mode == ServiceMode.ERROR:
            status = "Error — check console"
            tone = "err"
        else:
            status = "Ready"
            tone = "ok"

        self.overlay.update(
            rect=rect,
            orientation=orient,
            primary_uci=primary_uci,
            secondary_uci=secondary_uci,
            auto_play=self.cfg.capture.auto_play,
            status_text=status,
            status_tone=tone,
            grid_lock=self.grid_lock_score,
        )

    def _transition(self, mode: ServiceMode, reason: str = "") -> None:
        if self.mode != mode:
            log.info("mode %s -> %s%s", self.mode.value, mode.value,
                     f" ({reason})" if reason else "")
            self.mode = mode
        self._sync_overlay()
        self.sink.emit_state(self.get_state_snapshot())

    def _drain_commands(self) -> None:
        while True:
            try:
                cmd, kwargs, fut = self._cmds.get_nowait()
            except queue.Empty:
                break
            try:
                result = self._exec_command(cmd, **kwargs)
                fut.set_result(result)
            except Exception as exc:  # noqa: BLE001
                fut.set_exception(exc)

    def _exec_command(self, cmd: str, **kw) -> Any:
        if cmd == "start":
            if self.locator is None:
                raise RuntimeError("no calibration - calibrate first")
            if self.bootstrapped:
                # Verify live board didn't move ahead while stopped; resync seamlessly if changed
                try:
                    bgr = self.locator.grab()
                    tf = self.reader.extract(bgr)
                    obs = self.classifier.classify(tf)
                    if obs.unknown_count <= 2:
                        pl = self.obs_fen_placement(obs)
                        det_pl = [self.detector.board.piece_at(sq).symbol()
                                  if self.detector.board.piece_at(sq) else None
                                  for sq in range(64)]
                        if pl != det_pl:
                            if is_start_position(pl):
                                self._start_game()
                            elif pl.count("K") == 1 and pl.count("k") == 1:
                                self._resync_from_frame(bgr, obs, tf, reason="resynced_on_start")
                                return {"mode": self.mode.value}
                except Exception:  # noqa: BLE001
                    log.debug("start sync check skipped", exc_info=True)
            self._transition(ServiceMode.BOOTSTRAP if not self.bootstrapped
                             else ServiceMode.RUNNING, reason="cmd_start")
            return {"mode": self.mode.value}
        if cmd == "pause":
            self._transition(ServiceMode.PAUSED, reason="cmd_pause")
            return {"mode": self.mode.value}
        if cmd == "resume":
            self._transition(ServiceMode.RUNNING if self.bootstrapped
                             else ServiceMode.BOOTSTRAP, reason="cmd_resume")
            return {"mode": self.mode.value}
        if cmd == "stop_game":
            self.stats.end_game("stopped")
            self._transition(ServiceMode.IDLE, reason="cmd_stop_game")
            return {"mode": self.mode.value}
        if cmd == "abort_turn":
            self._abort_turn.set()
            return {"aborted": True}
        if cmd == "play_now":
            self._play_now.set()
            return {"play_now": True}
        if cmd == "rebootstrap":
            self.bootstrapped = False
            self._bootstrap_attempts = 0
            self._bootstrap_reason = None
            self._advised_move = None
            self._advised_fen = None
            self._clear_midgame_watch()
            self.classifier.templates = {}
            self.classifier.reset_cache()
            self.detector.invalidate()
            self._transition(ServiceMode.BOOTSTRAP, reason="cmd_rebootstrap")
            return {"mode": self.mode.value}
        if cmd == "attach_midgame":
            return self._attach_midgame_on_worker(kw["turn"])
        if cmd == "set_turn":
            return self._set_turn_on_worker(kw["turn"])
        if cmd == "resync":
            return self._resync_on_worker(kw.get("turn"))
        if cmd == "auto_align":
            return self._auto_align_on_worker(kw.get("monitor"))
        if cmd == "set_overlay":
            if not self.overlay:
                return {"enabled": False, "supported": False}
            enabled = self.overlay.set_enabled(bool(kw["enabled"]))
            self._sync_overlay()
            self.sink.emit_state(self.get_state_snapshot())
            return {"enabled": enabled, "supported": self.overlay.supported}
        if cmd == "enter_calibration":
            self._transition(ServiceMode.CALIBRATING, reason="cmd_enter_calibration")
            return {"mode": self.mode.value}
        if cmd == "sync_clock":
            if self.time_state:
                self.time_state.remaining_clock = float(kw["remaining_sec"])
            return {"remaining": self.time_state.remaining_clock if self.time_state else None}
        if cmd == "apply_config":
            return self._apply_config_on_worker(kw["cfg"])
        if cmd == "apply_calibration":
            return self._apply_calibration_on_worker(kw["rect"])
        raise ValueError(f"unknown command {cmd}")

    def _apply_config_on_worker(self, new_cfg: Config) -> list[RestartNeeded]:
        old = self.cfg
        actions: list[RestartNeeded] = []
        sf_new, sf_old = new_cfg.stockfish, old.stockfish
        if (sf_new.path != sf_old.path or sf_new.threads != sf_old.threads
                or sf_new.hash_mb != sf_old.hash_mb):
            sf_resolved = resolve_project_path(sf_new.path)
            if not os.path.isfile(sf_resolved):
                raise FileNotFoundError(sf_resolved)
            new_eng = StockfishEngine(sf_resolved, threads=sf_new.threads,
                                      hash_mb=sf_new.hash_mb, multipv=sf_new.multipv)
            old_eng, self.engine = self.engine, new_eng
            if old_eng:
                old_eng.shutdown(timeout=2.0)
            actions.append(RestartNeeded.ENGINE_RESTART)
        elif sf_new.multipv != sf_old.multipv and self.engine:
            self.engine.set_multipv(sf_new.multipv)

        if new_cfg.policy.book != old.policy.book:
            self.book_reader = None
            self._open_book()
        if new_cfg.policy.band != old.policy.band and self.profile is not None:
            in_book = self.profile.in_book
            self.profile = make_game_profile(new_cfg.policy.band, self.rng)
            self.profile.in_book = in_book

        self._timing_params = _deep_merge(TIMING_DEFAULTS, new_cfg.timing)
        if self.time_state:
            self.time_state.increment = new_cfg.time_control.increment_sec
        if new_cfg.log_level != old.log_level:
            logging.getLogger("crawl").setLevel(new_cfg.log_level.upper())

        cap_new, cap_old = new_cfg.capture, old.capture
        if cap_new.monitor != cap_old.monitor:
            if self.locator:
                self.locator.close()
                self.locator = None
            self.bootstrapped = False
            self._transition(ServiceMode.UNCONFIGURED, reason="monitor_changed")
            actions.append(RestartNeeded.RECALIBRATE)
        elif cap_new.my_color != cap_old.my_color:
            if cap_new.my_color == "auto":
                orient = self.classifier.orientation if self.bootstrapped else "w"
                self.detector.my_color = chess.WHITE if orient == "w" else chess.BLACK
            else:
                self.detector.my_color = chess.WHITE if cap_new.my_color == "w" else chess.BLACK
            self._advised_move = None
            self._advised_fen = None
        if cap_new.auto_play != cap_old.auto_play:
            self._advised_move = None
            self._advised_fen = None

        self.cfg = new_cfg
        self.sink.emit_event("config_applied",
                             {"actions": [a.value for a in actions]})
        self.sink.emit_state(self.get_state_snapshot())
        return actions or [RestartNeeded.NONE]

    def _apply_calibration_on_worker(self, rect: CalibrationRectRequest) -> dict:
        if self.locator:
            self.locator.close()
        self.locator = BoardLocator(rect.x, rect.y, rect.w, rect.h,
                                    monitor=rect.monitor)
        data = {"x": rect.x, "y": rect.y, "w": rect.w, "h": rect.h,
                "monitor": rect.monitor}
        save_json_atomic(self.calib_path, data)
        self.bootstrapped = False
        self._bootstrap_attempts = 0
        self._bootstrap_reason = None
        self._advised_move = None
        self._advised_fen = None
        self._clear_midgame_watch()
        self.classifier.templates = {}
        self.classifier.reset_cache()
        self.reader = BoardReader()
        self.detector.invalidate()
        self._prev_labels = None
        score = None
        try:
            score = round(float(self.locator.grid_lock_score(self.locator.grab())), 2)
            self.grid_lock_score = score
        except Exception:  # noqa: BLE001
            log.debug("grid score after calib failed", exc_info=True)
        self._transition(ServiceMode.BOOTSTRAP, reason="calibrated")
        return {"grid_lock_score": score, "calibration": data}

    @staticmethod
    def _infer_midgame_orientation(labels_visual: list) -> str:
        w_bot = sum(1 for v in range(32, 64) if labels_visual[v].isupper())
        w_top = sum(1 for v in range(0, 32) if labels_visual[v].isupper())
        return "w" if w_bot >= w_top else "b"

    @staticmethod
    def _infer_castling(fen_pl: list) -> str:
        castling = ""
        if fen_pl[chess.E1] == "K":
            if fen_pl[chess.H1] == "R": castling += "K"
            if fen_pl[chess.A1] == "R": castling += "Q"
        if fen_pl[chess.E8] == "k":
            if fen_pl[chess.H8] == "r": castling += "k"
            if fen_pl[chess.A8] == "r": castling += "q"
        return castling or "-"

    def _clear_midgame_watch(self) -> None:
        self._midgame_stable_pl = None
        self._midgame_cand_pl = None
        self._midgame_settle = 0

    def _complete_midgame_attach(self, orient: str, turn: str, fen_pl: list,
                                 bgr: np.ndarray, obs,
                                 last_move: Optional[chess.Move] = None,
                                 reason: str = "attached_midgame") -> dict:
        fen = f"{placement_to_fen(fen_pl)} {turn} {self._infer_castling(fen_pl)} - 0 1"
        if not chess.Board(fen).is_valid():
            raise RuntimeError("Detected board is not a valid chess position.")
        self._start_game()
        self.detector.set_orientation(orient)
        self.detector.seed(fen=fen)
        if last_move is not None:
            self.detector.history.append(last_move)
        eff_color = orient if self.cfg.capture.my_color == "auto" else self.cfg.capture.my_color
        self.detector.my_color = chess.WHITE if eff_color == "w" else chess.BLACK
        self.bootstrapped = True
        self._bootstrap_reason = None
        self._bootstrap_attempts = 0
        self._advised_move = None
        self._advised_fen = None
        self._clear_midgame_watch()
        self.grid_lock_score = round(float(self.locator.grid_lock_score(bgr)), 2)
        self.detector.update(obs.labels_visual, settle_frames=self.cfg.capture.settle_frames)
        self._prev_labels = list(obs.labels_visual)
        self._transition(ServiceMode.RUNNING, reason=reason)
        log.info("%s (orient=%s turn=%s my_color=%s)", reason, orient, turn, eff_color)
        return {"mode": self.mode.value, "fen": fen, "orientation": orient}

    def _attach_midgame_on_worker(self, turn: str) -> dict:
        if self.locator is None:
            raise RuntimeError("No board region calibrated yet.")
        if not self.classifier.templates:
            if not self._templates_path or not self.classifier.load_templates(self._templates_path):
                raise RuntimeError("No cached piece templates — play from move 1 once first.")
        bgr = self.locator.grab()
        obs = self.classifier.classify(self.reader.extract(bgr))
        if obs.unknown_count > 3:
            raise RuntimeError(f"Could not read {obs.unknown_count} squares clearly — check alignment.")

        orient = self._infer_midgame_orientation(obs.labels_visual)
        self.classifier.orientation = orient
        obs.orientation = orient
        fen_pl = self.obs_fen_placement(obs)
        if fen_pl.count("K") != 1 or fen_pl.count("k") != 1:
            raise RuntimeError("Could not find both kings on board — check alignment.")
        return self._complete_midgame_attach(orient, turn, fen_pl, bgr, obs)

    def _set_turn_on_worker(self, turn: str) -> dict:
        """Flip active side-to-move cleanly on the live board without re-scanning."""
        if not self.bootstrapped:
            return self._attach_midgame_on_worker(turn)
        parts = self.detector.board.fen().split(" ")
        parts[1] = turn
        parts[3] = "-"
        new_fen = " ".join(parts)
        if not chess.Board(new_fen).is_valid():
            raise RuntimeError(f"Cannot set turn to {'White' if turn == 'w' else 'Black'} (king in check).")
        self.detector.seed(fen=new_fen)
        self.detector.settled_idle = True
        self._desync_ticks = 0
        self._advised_move = None
        self._advised_fen = None
        self._pending_move = None
        self._last_candidates = []
        self._sync_overlay()
        self.sink.emit_state(self.get_state_snapshot())
        log.info("turn manually set to %s (fen=%s)", turn, new_fen)
        return {"fen": new_fen, "turn": turn}

    def _resync_from_frame(self, bgr: np.ndarray, obs, tf,
                           explicit_turn: Optional[str] = None,
                           reason: str = "resynced") -> dict:
        """Re-seed MoveDetector directly from the live screen position without losing session."""
        orient = self._infer_midgame_orientation(obs.labels_visual)
        self.classifier.orientation = orient
        obs.orientation = orient
        fen_pl = self.obs_fen_placement(obs)
        if fen_pl.count("K") != 1 or fen_pl.count("k") != 1:
            raise RuntimeError("Cannot sync — both kings must be clearly visible.")

        fen_base = placement_to_fen(fen_pl)
        castling = self._infer_castling(fen_pl)
        w_ok = chess.Board(f"{fen_base} w {castling} - 0 1").is_valid()
        b_ok = chess.Board(f"{fen_base} b {castling} - 0 1").is_valid()

        turn = explicit_turn
        if turn is None:
            if w_ok and not b_ok:
                turn = "w"
            elif b_ok and not w_ok:
                turn = "b"
            else:
                hi = self.classifier.infer_turn_from_highlight(tf, obs) if tf is not None else None
                if hi in ("w", "b") and (w_ok if hi == "w" else b_ok):
                    turn = hi
                else:
                    # Default to our color (most common case: user moved + opponent replied while out of sync)
                    pref = "w" if self.detector.my_color == chess.WHITE else "b"
                    turn = pref if (w_ok if pref == "w" else b_ok) else ("w" if w_ok else "b")

        fen = f"{fen_base} {turn} {castling} - 0 1"
        if not chess.Board(fen).is_valid():
            raise RuntimeError("Detected board position is not valid for selected turn.")

        eff_color = orient if self.cfg.capture.my_color == "auto" else self.cfg.capture.my_color
        self.detector.my_color = chess.WHITE if eff_color == "w" else chess.BLACK
        self.detector.set_orientation(orient)
        self.detector.seed(fen=fen)
        self.detector.settled_idle = True
        self.bootstrapped = True
        self._bootstrap_reason = None
        self._bootstrap_attempts = 0
        self._desync_ticks = 0
        self._advised_move = None
        self._advised_fen = None
        self._pending_move = None
        self._last_candidates = []
        self._prev_labels = list(obs.labels_visual)
        self.grid_lock_score = round(float(self.locator.grid_lock_score(bgr)), 2)
        self._submit_frame(bgr, obs)
        self.sink.emit_event("board_resynced", {"fen": fen, "turn": turn, "reason": reason})
        self._transition(ServiceMode.RUNNING, reason=reason)
        log.info("board %s (orient=%s turn=%s fen=%s)", reason, orient, turn, fen)
        return {"mode": self.mode.value, "fen": fen, "turn": turn, "orientation": orient}

    def _resync_on_worker(self, turn: Optional[str] = None) -> dict:
        if self.locator is None:
            raise RuntimeError("No board region calibrated yet.")
        if not self.classifier.templates:
            if not self._templates_path or not self.classifier.load_templates(self._templates_path):
                raise RuntimeError("No piece templates cached — open Move 1 once first.")
        self.classifier.reset_cache()
        self.reader = BoardReader()
        bgr = self.locator.grab()
        tf = self.reader.extract(bgr)
        obs = self.classifier.classify(tf)
        if obs.unknown_count > 3:
            raise RuntimeError(f"Could not read {obs.unknown_count} squares clearly — check if board is covered.")
        return self._resync_from_frame(bgr, obs, tf, explicit_turn=turn, reason="manual_resync")

    def _auto_align_on_worker(self, monitor: Optional[int] = None,
                              preserve_game: bool = True) -> dict:
        """Detect the chessboard on screen and hot-swap BoardLocator seamlessly."""
        mon_idx = monitor or (self.locator.monitor if self.locator else self.cfg.capture.monitor)
        with mss.mss() as sct:
            idx = mon_idx if 1 <= mon_idx < len(sct.monitors) else 1
            mon = sct.monitors[idx]
            shot = np.asarray(sct.grab(mon))[:, :, :3]
        res = auto_locate_board(shot, (mon["left"], mon["top"]))
        if not res.ok or not res.rect:
            return {"ok": False, "reason": res.reason, "inliers": res.inliers, "grid_lock": res.grid_lock}
        rx, ry, rsize = (int(res.rect[0]), int(res.rect[1]), int(res.rect[2]))
        data = {"x": rx, "y": ry, "w": rsize, "h": rsize, "monitor": idx}
        if self.locator:
            self.locator.close()
        self.locator = BoardLocator(rx, ry, rsize, rsize, monitor=idx)
        save_json_atomic(self.calib_path, data)
        self.grid_lock_score = res.grid_lock
        self._low_lock_streak = 0
        self.reader = BoardReader()
        self.classifier.reset_cache()
        self.detector.invalidate()
        self._prev_labels = None

        if not preserve_game or not self.bootstrapped:
            self.bootstrapped = False
            self._bootstrap_attempts = 0
            self._bootstrap_reason = None
            self._clear_midgame_watch()
            if self.mode in (ServiceMode.UNCONFIGURED, ServiceMode.IDLE, ServiceMode.CALIBRATING):
                self._transition(ServiceMode.BOOTSTRAP, reason="auto_aligned")
            else:
                self._sync_overlay()
                self.sink.emit_state(self.get_state_snapshot())
        else:
            self._sync_overlay()
            self.sink.emit_event("auto_relocked", {"rect": data, "grid_lock": res.grid_lock})
            self.sink.emit_state(self.get_state_snapshot())
        log.info("auto-aligned board -> (%d,%d %dpx, lock=%.2f, inliers=%d)",
                 rx, ry, rsize, res.grid_lock, res.inliers)
        return {"ok": True, "rect": data, "grid_lock": res.grid_lock,
                "inliers": res.inliers, "parity_de": res.parity_de, "reason": "ok"}

    def _maybe_auto_relock(self) -> bool:
        """Throttle automatic full-screen re-detection when chess.com moves/resizes."""
        now = time.perf_counter()
        if now - self._last_relock_ts < 3.0:
            return False
        self._last_relock_ts = now
        try:
            res = self._auto_align_on_worker(preserve_game=self.bootstrapped)
            return bool(res.get("ok"))
        except Exception:  # noqa: BLE001
            log.debug("auto-relock attempt failed", exc_info=True)
            return False

    # -- board helpers -------------------------------------------------------------

    def _load_calibration_file(self) -> None:
        self._calib = load_calibration(self.calib_path)
        if self._calib:
            self.mode = ServiceMode.IDLE  # upgraded in _init_resources

    def square_size(self) -> float:
        return self.locator.size / 8.0 if self.locator else 80.0

    def square_center(self, sq: int, aim: bool = True) -> tuple[float, float]:
        vis = chess_to_vis(sq, self.classifier.orientation)
        r, c = divmod(vis, 8)
        s = self.square_size()
        sig = self.cfg.capture.aim_sigma_px if aim else 0.0
        x = self.locator.x + (c + 0.5) * s + (self.rng.normal(0.0, sig) if sig else 0.0)
        y = self.locator.y + (r + 0.5) * s + (self.rng.normal(0.0, sig) if sig else 0.0)
        return x, y

    def obs_fen_placement(self, obs) -> list:
        labels = [None if lab in (".", "?") else lab for lab in obs.labels_visual]
        return to_chess_order(labels, obs.orientation)

    def _submit_frame(self, bgr: np.ndarray, obs) -> None:
        if not self.sink.wants_frames:
            return
        meta = {"kind": "board", "w": bgr.shape[1], "h": bgr.shape[0]}
        if obs is not None:
            meta.update({
                "labels_visual": obs.labels_visual,
                "unknown_count": obs.unknown_count,
                "max_mad": round(obs.max_mad, 2),
                "modal_files": sorted(obs.modal_files),
                "orientation": obs.orientation,
            })
        last = self.detector.history[-1] if self.detector.history else None
        if last:
            meta["last_move_uci"] = last.uci()
        self.encoder.submit(bgr, meta)

    def _start_game(self) -> None:
        tc = self.cfg.time_control
        game_id = time.strftime("%Y%m%d-%H%M%S")
        self.game_id = game_id
        self.detector.seed()
        self.classifier.reset_cache()
        self.profile = make_game_profile(self.cfg.policy.band, self.rng)
        self.time_state = GameTimeState(initial_clock=tc.initial_sec,
                                        increment=tc.increment_sec,
                                        remaining_clock=tc.initial_sec)
        self._prev_labels = None
        self._last_candidates = []
        self._last_eval = None
        self._advised_move = None
        self._advised_fen = None
        self.stats.start_game(game_id, self.cfg.policy.band,
                              self.profile.effective_rating,
                              self.profile.form_multiplier, tc.initial_sec)
        self.sink.emit_event("new_game", {"game_id": game_id,
                                          "band": self.cfg.policy.band,
                                          "effective_rating": round(self.profile.effective_rating),
                                          "form": round(self.profile.form_multiplier, 2)})
        log.info("=== new game %s === band=%d eff=%.0f form=%.2f",
                 game_id, self.cfg.policy.band, self.profile.effective_rating,
                 self.profile.form_multiplier)

    def _finish_startpos_bootstrap(self, orient: str, grid_lock: float, obs) -> None:
        self._bootstrap_attempts = 0
        self._bootstrap_reason = None
        self._clear_midgame_watch()
        if self._templates_path:
            try:
                self.classifier.save_templates(self._templates_path)
            except Exception:  # noqa: BLE001
                log.debug("template cache save failed", exc_info=True)
        eff_color = orient if self.cfg.capture.my_color == "auto" else self.cfg.capture.my_color
        self.detector.my_color = chess.WHITE if eff_color == "w" else chess.BLACK
        self.detector.set_orientation(orient)
        self.detector.seed()
        self._start_game()
        self.detector.update(obs.labels_visual, settle_frames=self.cfg.capture.settle_frames)
        self.bootstrapped = True
        self._transition(ServiceMode.RUNNING, reason="bootstrapped")
        log.info("board bootstrapped (orientation=%s my_color=%s lock=%.2f)",
                 orient, eff_color, grid_lock)

    def _probe_unbootstrapped_frame(self, tf) -> tuple[Any, str, list, bool]:
        has_cache = len(self.classifier.templates) == 12 or (
            bool(self._templates_path) and os.path.exists(self._templates_path)
            and self.classifier.load_templates(self._templates_path)
        )
        if has_cache:
            obs = self.classifier.classify(tf)
            orient = self._infer_midgame_orientation(obs.labels_visual)
            self.classifier.orientation = orient
            obs.orientation = orient
            fen_pl = self.obs_fen_placement(obs)
            cached_valid = (obs.unknown_count <= 2
                            and fen_pl.count("K") == 1
                            and fen_pl.count("k") == 1)
            if is_start_position(fen_pl) or cached_valid:
                return obs, orient, fen_pl, True
        orient = self.classifier.bootstrap(tf)
        obs = self.classifier.classify(tf)
        return obs, orient, self.obs_fen_placement(obs), False

    def _infer_midgame_turn_from_transition(self, prev_pl: list,
                                            new_pl: list) -> Optional[tuple[str, chess.Move]]:
        """Identify which side moved (prev_pl -> new_pl) and return (next_turn, move)."""
        prev_fen_pl = placement_to_fen(prev_pl)
        castling = self._infer_castling(prev_pl)
        hits_by_mover: dict[str, list[chess.Move]] = {}
        for mover in ("w", "b"):
            try:
                board = chess.Board(f"{prev_fen_pl} {mover} {castling} - 0 1")
            except ValueError:
                continue
            if not board.is_valid():
                continue
            hits: list[chess.Move] = []
            for move in board.legal_moves:
                board.push(move)
                after = [board.piece_at(sq).symbol() if board.piece_at(sq) else None
                         for sq in range(64)]
                board.pop()
                if after == new_pl:
                    hits.append(move)
                    if len(hits) > 1:
                        break
            hits_by_mover[mover] = hits
        w_hits = hits_by_mover.get("w", [])
        b_hits = hits_by_mover.get("b", [])
        if len(w_hits) == 1 and not b_hits:
            return ("b", w_hits[0])
        if len(b_hits) == 1 and not w_hits:
            return ("w", b_hits[0])
        return None

    def _try_auto_attach_midgame(self, orient: str, fen_pl: list, bgr: np.ndarray,
                                 obs, tf=None) -> bool:
        """Attach mid-game cleanly via check-rule, last-move highlight, or 1-move transition."""
        if obs.unknown_count > 0:
            self._midgame_settle = 0
            return False
        if self._midgame_cand_pl == fen_pl:
            self._midgame_settle += 1
        else:
            self._midgame_cand_pl = list(fen_pl)
            self._midgame_settle = 1
        if self._midgame_settle < max(2, self.cfg.capture.settle_frames):
            return False

        # Priority 1: Deterministic check legality (only one side can validly be to move)
        fen_base = placement_to_fen(fen_pl)
        castling = self._infer_castling(fen_pl)
        w_ok = chess.Board(f"{fen_base} w {castling} - 0 1").is_valid()
        b_ok = chess.Board(f"{fen_base} b {castling} - 0 1").is_valid()
        if w_ok != b_ok:
            det_turn = "w" if w_ok else "b"
            self._complete_midgame_attach(orient, det_turn, fen_pl, bgr, obs,
                                          reason="auto_attached_check")
            return True

        # Priority 2: Instant chess.com / Lichess last-move highlight square inference
        if tf is not None:
            hi_turn = self.classifier.infer_turn_from_highlight(tf, obs)
            if hi_turn in ("w", "b") and chess.Board(f"{fen_base} {hi_turn} {castling} - 0 1").is_valid():
                self._complete_midgame_attach(orient, hi_turn, fen_pl, bgr, obs,
                                              reason="auto_attached_highlight")
                return True

        # Priority 3: 1-move legal transition fallback (when highlights are disabled)
        if self._midgame_stable_pl is None:
            self._midgame_stable_pl = list(fen_pl)
            return False
        if fen_pl == self._midgame_stable_pl:
            return False

        inferred = self._infer_midgame_turn_from_transition(self._midgame_stable_pl, fen_pl)
        if inferred is None:
            self._midgame_stable_pl = list(fen_pl)
            return False
        next_turn, move = inferred
        try:
            self._complete_midgame_attach(
                orient, next_turn, fen_pl, bgr, obs,
                last_move=move, reason="auto_attached_midgame",
            )
            return True
        except Exception:  # noqa: BLE001
            log.debug("auto midgame attach skipped", exc_info=True)
            self._midgame_stable_pl = list(fen_pl)
            return False

    # -- tick ------------------------------------------------------------------------

    def _tick(self) -> None:
        cap = self.cfg.capture
        bgr = self.locator.grab()
        tf = self.reader.extract(bgr)

        if not self.bootstrapped:
            grid_lock = round(float(self.locator.grid_lock_score(bgr)), 2)
            self.grid_lock_score = grid_lock
            if grid_lock < 1.4:
                self._clear_midgame_watch()
                self._bootstrap_attempts += 1
                self._bootstrap_reason = "covered"
                self._submit_frame(bgr, None)
                if self._bootstrap_attempts >= 3 and self._maybe_auto_relock():
                    return
                if self._bootstrap_attempts in (1, 5, 15) or self._bootstrap_attempts % 30 == 0:
                    self._sync_overlay()
                    self.sink.emit_state(self.get_state_snapshot())
                return
            obs, orient, fen_pl, cached_valid = self._probe_unbootstrapped_frame(tf)
            self._submit_frame(bgr, obs)
            if is_start_position(fen_pl):
                # Re-learn piece templates on a genuine move-1 board to keep them crisp across themes
                if cached_valid:
                    orient = self.classifier.bootstrap(tf)
                    obs = self.classifier.classify(tf)
                    fen_pl = self.obs_fen_placement(obs)
                if is_start_position(fen_pl):
                    self._finish_startpos_bootstrap(orient, grid_lock, obs)
                    return

            self._bootstrap_attempts += 1
            if cached_valid:
                self._bootstrap_reason = "midgame"
                if self._try_auto_attach_midgame(orient, fen_pl, bgr, obs, tf=tf):
                    return
                if self._bootstrap_attempts in (1, 5, 15) or self._bootstrap_attempts % 20 == 0:
                    self._sync_overlay()
                    self.sink.emit_state(self.get_state_snapshot())
                return

            self._clear_midgame_watch()
            mid_occupied = sum(1 for i in range(16, 48) if obs.labels_visual[i] != ".")
            self._bootstrap_reason = ("misaligned" if (obs.unknown_count >= 2 and mid_occupied <= 2)
                                      else "midgame")
            # Preserve cached templates on disk instead of wiping them with midgame probes
            if self._templates_path and os.path.exists(self._templates_path):
                self.classifier.load_templates(self._templates_path)
            else:
                self.classifier.templates = {}
            self.classifier.reset_cache()
            if self._bootstrap_attempts in (1, 5, 15) or self._bootstrap_attempts % 20 == 0:
                self.sink.emit_state(self.get_state_snapshot())
            return

        obs = self.classifier.classify(tf)
        self._submit_frame(bgr, obs)

        if self._prev_labels is not None and is_180_flip(self._prev_labels, obs.labels_visual):
            new_orient = "b" if obs.orientation == "w" else "w"
            log.info("board flipped -> orientation %s", new_orient)
            self.classifier.orientation = new_orient
            self.classifier.reset_cache()
            self.detector.set_orientation(new_orient)
            self.detector.invalidate()
            self._prev_labels = None
            self.sink.emit_event("board_flipped", {"orientation": new_orient})
            return

        fen_pl = self.obs_fen_placement(obs)
        if self.detector.history or self.detector.board.board_fen() != chess.STARTING_BOARD_FEN:
            alt_orient = "b" if obs.orientation == "w" else "w"
            alt_labels = [None if lab in (".", "?") else lab for lab in obs.labels_visual]
            if is_start_position(fen_pl):
                log.info("new game detected")
                self._start_game()
                return
            if is_start_position(to_chess_order(alt_labels, alt_orient)):
                log.info("new game detected with flipped orientation -> %s", alt_orient)
                self.classifier.orientation = alt_orient
                self.classifier.reset_cache()
                self.detector.set_orientation(alt_orient)
                if cap.my_color == "auto":
                    self.detector.my_color = chess.WHITE if alt_orient == "w" else chess.BLACK
                self._start_game()
                return

        events = self.detector.update_many(obs.labels_visual, settle_frames=cap.settle_frames)
        self._prev_labels = list(obs.labels_visual)

        self._frame_count += 1
        if self._frame_count % 25 == 0 and self.locator:
            score = round(float(self.locator.grid_lock_score(bgr)), 2)
            self.grid_lock_score = score
            if score < 1.5:
                self._low_lock_streak += 1
                self.sink.emit_event("grid_lock_low", {"score": score})
                if self._low_lock_streak >= 2:
                    self._maybe_auto_relock()
            else:
                self._low_lock_streak = 0

        if not events:
            if self.detector.settled_idle:
                if self._desync_ticks:
                    self._desync_ticks = 0
                    self.sink.emit_state(self.get_state_snapshot())
                if self.detector.board.turn == self.detector.my_color:
                    if self.cfg.capture.auto_play:
                        if not self.detector.history or self.detector.last_event is None:
                            self._take_turn(self.detector.last_event)
                    else:
                        if self._advised_fen != self.detector.board.fen():
                            self._take_turn(self.detector.last_event)
                return

            # Self-healing auto-resync if screen is clearly readable but diverged by 3+ plies / takeback
            if obs.unknown_count == 0 and fen_pl.count("K") == 1 and fen_pl.count("k") == 1:
                self._desync_ticks += 1
                if self._desync_ticks == 8:
                    self.sink.emit_state(self.get_state_snapshot())
                elif self._desync_ticks >= 20:
                    try:
                        self._resync_from_frame(bgr, obs, tf, reason="auto_resynced")
                    except Exception:  # noqa: BLE001
                        log.debug("auto-resync skipped", exc_info=True)
                        self._desync_ticks = 8
            else:
                self._desync_ticks = 0
            return

        self._desync_ticks = 0
        self._advised_move = None
        self._advised_fen = None
        self._sync_overlay()
        for ev in events:
            self.sink.emit_event("move_detected", {
                "ply": ev.ply, "san": ev.san, "uci": ev.move.uci(),
                "by_me": ev.by_me,
            })
            if ev.by_me:
                log.info("verified our move: %s", ev.san)
                if not self.cfg.capture.auto_play:
                    rec = MoveRecord(
                        game_id=self.game_id or "", ts=time.time(), ply=ev.ply,
                        san=ev.san, uci=ev.move.uci(), by_me=True,
                        selection_source="manual",
                        phase=detect_phase(ev.board_after),
                        verified=True,
                    )
                    self.sink.emit_stats(self.stats.record_move(rec))
            else:
                opp_rec = MoveRecord(
                    game_id=self.game_id or "", ts=time.time(), ply=ev.ply,
                    san=ev.san, uci=ev.move.uci(), by_me=False,
                    phase=detect_phase(ev.board_after),
                    clock_frac=round(self.time_state.remaining_clock
                                     / self.cfg.time_control.initial_sec, 3)
                    if self.time_state else 1.0,
                )
                self.sink.emit_stats(self.stats.record_move(opp_rec))
        if not events[-1].by_me:
            self._take_turn(events[-1])

    # -- turn -------------------------------------------------------------------------

    def _timing_features(self, board: chess.Board, pov: list, move: chess.Move,
                         last_was_capture: bool) -> dict:
        best_cp = pov[0][1]
        second_cp = pov[1][1] if len(pov) > 1 else best_cp
        spread = effective_cp_loss(best_cp, second_cp)
        n_cand = sum(1 for _, cp, _ in pov if effective_cp_loss(best_cp, cp) <= 50.0)
        pieces = sum(1 for sq in chess.SQUARES if board.piece_at(sq))
        tc = self.cfg.time_control
        return {
            "eval_spread": spread,
            "n_candidates": max(n_cand, 1),
            "piece_count": pieces,
            "is_capture": last_was_capture,
            "is_check": board.is_check(),
            "gives_check_or_capture": board.is_capture(move) or board.gives_check(move),
            "phase": detect_phase(board),
            "move_number": board.fullmove_number,
            "clock_frac": self.time_state.remaining_clock / tc.initial_sec,
        }

    def _take_turn(self, event=None) -> None:
        board = self.detector.board
        turn_start = time.perf_counter()
        self._transition(ServiceMode.THINKING)
        self.pending_wait_sec = None
        opp_ply = event.ply if event is not None else 0
        if event is not None:
            log.info("--- our turn (ply %d, opp %s) ---", event.ply + 1, event.san)
        else:
            log.info("--- our turn (ply 1, opening move) ---")

        sf = self.cfg.stockfish
        cands = self.engine.analyse(board, nodes=sf.nodes or None, depth=sf.depth)
        t_eng = time.perf_counter()
        if cands:
            pov = [(c.move, *to_pov(c.cp, c.mate, board.turn)) for c in cands]
        else:
            best = next(iter(board.legal_moves))
            pov = [(best, 0.0, None)]
        cands_wire = [{"rank": c.multipv, "san": c.san, "uci": c.move.uci(),
                       "cp": round(c.cp, 1), "mate": c.mate} for c in cands]
        self._last_candidates = cands_wire
        self._last_eval = ({"cp": round(cands[0].cp, 1), "mate": cands[0].mate}
                           if cands else None)
        self.sink.emit_event("analysis_done", {
            "ply": opp_ply,
            "candidates": cands_wire,
        })

        last_was_capture = event.board_before.is_capture(event.move) if event is not None else False
        ctx = PositionContext(board=board,
                              last_move=event.move if event is not None else None,
                              last_move_was_capture=last_was_capture,
                              profile=self.profile, book_reader=self.book_reader,
                              rng=self.rng)
        move = select_move(pov, ctx)
        san = board.san(move)
        rank = next((c.multipv for c in cands if c.move == move), 0)
        chosen_cp = next((cp for m, cp, _ in pov if m == move), pov[0][1])
        eval_delta = effective_cp_loss(pov[0][1], chosen_cp)

        if not self.cfg.capture.auto_play:
            self._advised_move = {
                "san": san, "uci": move.uci(), "rank": rank,
                "cp": round(chosen_cp, 1),
            }
            self._advised_fen = board.fen()
            self.sink.emit_event("think_started", {
                "san": san, "uci": move.uci(), "think_sec": 0.0,
                "wait_sec": 0.0, "rank": rank, "guide_only": True,
            })
            log.info("guide advice: %s (rank #%d, %.1fcp)", san, rank, chosen_cp)
            self._transition(ServiceMode.RUNNING, reason="guide_ready")
            return

        feats = self._timing_features(board, pov, move, last_was_capture)
        think = sample_think_time(feats, self.time_state, params=self._timing_params)
        pipeline_ms = (time.perf_counter() - turn_start) * 1000.0
        wait = max(0.10, think - (time.perf_counter() - turn_start))
        self._play_now.clear()
        self._abort_turn.clear()
        self.pending_wait_sec = round(wait, 2)
        self._pending_move = {
            "san": san, "uci": move.uci(), "think_sec": round(think, 2),
            "wait_sec": round(wait, 2), "rank": rank,
        }
        self.sink.emit_event("think_started", dict(self._pending_move))
        self._sync_overlay()
        log.info("move=%s think=%.1fs pipeline=%.2fs wait=%.1fs (phase=%s spread=%.0fcp)",
                 san, think, pipeline_ms / 1000.0, wait, feats["phase"], feats["eval_spread"])

        deadline = time.perf_counter() + wait
        last_beat = 0.0
        while time.perf_counter() < deadline:
            self._drain_commands()
            if self._stop_evt.is_set() or self.mode != ServiceMode.THINKING \
                    or self._abort_turn.is_set():
                self._abort_turn.clear()
                self.pending_wait_sec = None
                self._pending_move = None
                if self.mode == ServiceMode.THINKING and not self._stop_evt.is_set():
                    self._transition(ServiceMode.PAUSED, reason="turn_aborted")
                return
            if self._play_now.is_set():
                self._play_now.clear()
                log.info("play_now triggered for %s", san)
                break
            bgr = self.locator.grab()
            o = self.classifier.classify(self.reader.extract(bgr))
            self._submit_frame(bgr, o)
            if time.perf_counter() - last_beat >= 0.5:
                self.pending_wait_sec = max(0.0, round(deadline - time.perf_counter(), 1))
                self._sync_overlay()
                self.sink.emit_state(self.get_state_snapshot())
                last_beat = time.perf_counter()
            if self.detector.history and is_start_position(self.obs_fen_placement(o)):
                self._pending_move = None
                self.pending_wait_sec = None
                self._start_game()
                self._transition(ServiceMode.RUNNING, reason="new_game_reset")
                return
            rem = deadline - time.perf_counter()
            self._wakeup.wait(timeout=min(rem, 1.0 / max(self.cfg.capture.poll_idle_hz, 1)))
            self._wakeup.clear()
        self.pending_wait_sec = None
        self._pending_move = None

        self._transition(ServiceMode.PLAYING)
        self.encoder.set_muted(True)
        try:
            verified, retries = self._play_move(move, san)
        finally:
            self.encoder.set_muted(False)

        used = time.perf_counter() - turn_start
        self.time_state.remaining_clock = max(
            1.0, self.time_state.remaining_clock - used
            + self.cfg.time_control.increment_sec)
        rec = MoveRecord(
            game_id=self.game_id or "", ts=time.time(), ply=opp_ply + 1,
            san=san, uci=move.uci(), by_me=True, think_sec=round(think, 2),
            wait_sec=round(wait, 2), pipeline_ms=round(pipeline_ms, 1),
            engine_ms=round((t_eng - turn_start) * 1000.0, 1),
            chosen_rank=rank, selection_source="policy",
            best_cp=pov[0][1], eval_delta_cp=round(eval_delta, 1),
            eval_spread_cp=round(feats["eval_spread"], 1), phase=feats["phase"],
            clock_frac=round(feats["clock_frac"], 3),
            verified=verified, retries=retries,
        )
        self.sink.emit_stats(self.stats.record_move(rec))
        self.sink.emit_event("move_verified" if verified else "move_failed",
                             {"san": san, "uci": move.uci(), "retries": retries})
        self._transition(ServiceMode.RUNNING)

    def _play_move(self, move: chess.Move, san: str) -> tuple[bool, int]:
        cap = self.cfg.input
        s = self.square_size()
        p_from = self.square_center(move.from_square, aim=False)
        p_to = self.square_center(move.to_square, aim=False)
        cursor = pydirectinput.position()
        events = generate_drag_path(p_from, p_to, self.rng, square_width=s,
                                    start_pos=cursor, cfg=self._traj_cfg())
        replay(events)

        if move.promotion and self._handle_promotion(move):
            return True, 0

        verified, retries = self._verify(move, san, attempts=1 + cap.retry_on_mismatch)
        return verified, retries

    def _verify(self, move: chess.Move, san: str, attempts: int) -> tuple[bool, int]:
        cap = self.cfg.input
        active = 1.0 / self.cfg.capture.poll_active_hz
        s = self.square_size()
        for attempt in range(attempts):
            deadline = time.perf_counter() + cap.verify_timeout
            while time.perf_counter() < deadline:
                self._drain_commands()
                bgr = self.locator.grab()
                obs = self.classifier.classify(self.reader.extract(bgr))
                self._submit_frame(bgr, obs)
                ev = self.detector.update(obs.labels_visual, settle_frames=2)
                if ev and ev.by_me and ev.move.from_square == move.from_square \
                        and ev.move.to_square == move.to_square:
                    self._prev_labels = list(obs.labels_visual)
                    return True, attempt
                time.sleep(active)
            if attempt + 1 < attempts:
                self.sink.emit_event("move_retry", {"san": san, "attempt": attempt + 1})
                log.warning("verification timed out for %s - retrying once", san)
                p_from = self.square_center(move.from_square, aim=False)
                p_to = self.square_center(move.to_square, aim=False)
                events = generate_drag_path(p_from, p_to, self.rng, square_width=s,
                                            start_pos=pydirectinput.position(),
                                            cfg=self._traj_cfg())
                replay(events)
                if move.promotion and self._handle_promotion(move):
                    return True, attempt + 1
        log.error("move %s could not be verified - check manually", san)
        return False, attempts - 1

    def _handle_promotion(self, move: chess.Move) -> bool:
        cap = self.cfg.input
        s = self.square_size()
        active = 1.0 / self.cfg.capture.poll_active_hz

        deadline = time.perf_counter() + 3.0
        modal_seen = False
        while time.perf_counter() < deadline:
            _, obs = self._grab_obs()
            if obs.modal_files:
                modal_seen = True
                break
            time.sleep(active)
        if not modal_seen:
            log.warning("promotion popup not seen for %s", move.uci())

        order = list(cap.promo_order)
        piece = cap.promotion_piece
        if self.rng.random() < cap.promo_alt_prob:
            piece = str(self.rng.choice(["r", "b", "n"]))
        primary = order.index(piece) if piece in order else 0
        slot_order = [primary] + [i for i in range(len(order)) if i != primary]

        dst = self.square_center(move.to_square, aim=False)
        vis_row = chess_to_vis(move.to_square, self.classifier.orientation) // 8
        vdir = 1.0 if vis_row == 0 else -1.0
        attempts = []
        for axis in ("h", "v"):
            for slot in slot_order:
                off = (slot - 1.5) * s
                attempts.append((off, 0.0) if axis == "h" else (0.0, vdir * off))

        lo_x = self.locator.x + 0.2 * s
        hi_x = self.locator.x + self.locator.size - 0.2 * s
        lo_y = self.locator.y + 0.2 * s
        hi_y = self.locator.y + self.locator.size - 0.2 * s
        for dx, dy in attempts:
            target = (min(max(dst[0] + dx, lo_x), hi_x),
                      min(max(dst[1] + dy, lo_y), hi_y))
            events = generate_click_path(pydirectinput.position(), target, self.rng,
                                         cfg=self._traj_cfg())
            replay(events)
            deadline = time.perf_counter() + 1.4
            while time.perf_counter() < deadline:
                _, obs = self._grab_obs()
                ev = self.detector.update(obs.labels_visual, settle_frames=2)
                if ev and ev.by_me and ev.move.from_square == move.from_square \
                        and ev.move.to_square == move.to_square:
                    log.info("promotion landed: %s (offset %.0f,%.0f)", ev.san, dx, dy)
                    self._prev_labels = list(obs.labels_visual)
                    return True
                if modal_seen and not obs.modal_files:
                    break
                time.sleep(active)
        log.warning("promotion handling incomplete for %s", move.uci())
        return False

    def _grab_obs(self):
        bgr = self.locator.grab()
        obs = self.classifier.classify(self.reader.extract(bgr))
        self._submit_frame(bgr, obs)
        return bgr, obs

    def _traj_cfg(self) -> Optional[dict]:
        from trajectories import DEFAULT_CFG
        cfg = dict(DEFAULT_CFG)
        cfg["grab_sigma_ratio"] = self.cfg.capture.aim_sigma_px / max(self.square_size(), 1)
        cfg["drop_sigma_ratio"] = cfg["grab_sigma_ratio"] * 1.2
        return cfg


# --------------------------------------------------------------------------- #
# small helpers
# --------------------------------------------------------------------------- #

def load_calibration(path: str) -> Optional[dict]:
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    return None


def save_json_atomic(path: str, data: dict) -> None:
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)