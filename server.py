"""server.py: FastAPI console host + lightweight TelemetryHub fan-out.

Thread bridge: AssistService worker and FrameEncoder emit telemetry from worker
threads via `loop.call_soon_threadsafe` into asyncio. Each connected WS client
has a bounded control queue (state/stats/event/log) plus a 1-slot conflating
frame mailbox. Live board frames are sent as binary WS packets:
    [4-byte uint32 big-endian meta_len][UTF-8 JSON meta][raw JPEG bytes]
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import struct
import time
from collections import deque
from contextlib import asynccontextmanager
from typing import Optional
from urllib.parse import urlparse

import cv2
import mss
import numpy as np
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from capture import auto_locate_board, grid_lock_rect
from config import Config, config_to_dict, save_config_atomic
from humanizer import BAND_TABLE, TIMING_DEFAULTS, GameTimeState, _deep_merge, sample_think_time
from protocol import (
    ApplyConfigResult, AttachMidgameRequest, CalibrationRectRequest,
    ClockSyncRequest, ConfigPatchRequest, OverlayToggleRequest,
    RestartNeeded, ResyncRequest, ServiceMode, TimingPreviewRequest,
    WindowCompactRequest, WindowPinRequest, make_message,
)
from service import AssistService, merge_config_patch
import window_ctrl

log = logging.getLogger("crawl.server")

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
UI_DIR = os.path.join(PROJECT_ROOT, "ui")


def _is_local_origin(origin: Optional[str]) -> bool:
    if origin is None:
        return True
    parsed = urlparse(origin)
    return parsed.scheme in ("http", "https") and parsed.hostname in ("127.0.0.1", "localhost")


# --------------------------------------------------------------------------- #
# hub
# --------------------------------------------------------------------------- #

class _Client:
    __slots__ = ("ws", "ctrl_q", "pending_frame", "frame_ready")

    def __init__(self, ws: WebSocket) -> None:
        self.ws = ws
        self.ctrl_q: asyncio.Queue[str] = asyncio.Queue(maxsize=256)
        self.pending_frame: Optional[tuple[bytes, dict]] = None
        self.frame_ready = asyncio.Event()


class TelemetryHub:
    """Thread-safe EventSink fanning out telemetry and binary frames over WS."""

    def __init__(self, loop: asyncio.AbstractEventLoop, log_ring_size: int = 200,
                 on_all_closed=None, close_grace_sec: float = 3.5) -> None:
        self.loop = loop
        self._log_ring: deque[dict] = deque(maxlen=log_ring_size)
        self._clients: dict[int, _Client] = {}
        self._last_frame: Optional[tuple[bytes, dict]] = None
        self._closed = False
        self._state_fn = None
        self._stats_fn = None
        self._had_client = False
        self._on_all_closed = on_all_closed
        self._close_grace_sec = close_grace_sec
        self._close_handle: Optional[asyncio.TimerHandle] = None

    # -- EventSink API (any thread) -------------------------------------------

    def emit_event(self, kind: str, payload: dict) -> None:
        self._dispatch_json("event", {"kind": kind, "data": payload})

    def emit_state(self, snapshot: dict) -> None:
        self._dispatch_json("state", snapshot)

    def emit_stats(self, payload: dict) -> None:
        self._dispatch_json("stats", payload)

    def emit_log(self, record: dict) -> None:
        self._log_ring.append(record)
        self._dispatch_json("log", record)

    def emit_frame(self, jpeg_bytes: bytes, meta: dict) -> None:
        if self._closed or not self._clients:
            return
        try:
            self.loop.call_soon_threadsafe(self._broadcast_frame, jpeg_bytes, meta)
        except RuntimeError:
            pass

    @property
    def wants_frames(self) -> bool:
        return bool(self._clients)

    def _dispatch_json(self, msg_type: str, payload: dict) -> None:
        if self._closed:
            return
        try:
            self.loop.call_soon_threadsafe(self._broadcast_json, msg_type, payload)
        except RuntimeError:
            pass

    def _broadcast_json(self, msg_type: str, payload: dict) -> None:
        if not self._clients:
            return
        raw = json.dumps(make_message(msg_type, payload), separators=(",", ":"))
        for client in list(self._clients.values()):
            if msg_type == "log" and client.ctrl_q.qsize() >= 192:
                continue
            if client.ctrl_q.full():
                try:
                    client.ctrl_q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                client.ctrl_q.put_nowait(raw)
                client.frame_ready.set()
            except asyncio.QueueFull:
                pass

    def _broadcast_frame(self, jpeg_bytes: bytes, meta: dict) -> None:
        self._last_frame = (jpeg_bytes, meta)
        for client in self._clients.values():
            client.pending_frame = (jpeg_bytes, meta)
            client.frame_ready.set()

    # -- asyncio side ---------------------------------------------------------

    async def _watch_disconnect(self, ws: WebSocket) -> None:
        """Detect client disconnect immediately even while idle (no outgoing frames)."""
        while True:
            msg = await ws.receive()
            if msg.get("type") == "websocket.disconnect":
                return

    def _trigger_all_closed(self) -> None:
        self._close_handle = None
        if not self._clients and not self._closed and self._on_all_closed:
            log.info("all console windows closed — shutting down server cleanly")
            self._on_all_closed()

    async def attach(self, ws: WebSocket) -> None:
        await ws.accept()
        client = _Client(ws)
        self._clients[id(client)] = client
        self._had_client = True
        if self._close_handle is not None:
            self._close_handle.cancel()
            self._close_handle = None
        pump_task = None
        recv_task = None
        try:
            if self._state_fn:
                client.ctrl_q.put_nowait(json.dumps(
                    make_message("state", self._state_fn()), separators=(",", ":")))
            if self._stats_fn:
                client.ctrl_q.put_nowait(json.dumps(
                    make_message("stats", self._stats_fn()), separators=(",", ":")))
            for rec in list(self._log_ring)[-100:]:
                client.ctrl_q.put_nowait(json.dumps(
                    make_message("log", rec), separators=(",", ":")))
            if self._last_frame:
                client.pending_frame = self._last_frame
            client.frame_ready.set()
            pump_task = asyncio.create_task(self._pump(client))
            recv_task = asyncio.create_task(self._watch_disconnect(ws))
            done, pending = await asyncio.wait(
                {pump_task, recv_task}, return_when=asyncio.FIRST_COMPLETED,
            )
            for t in pending:
                t.cancel()
            for t in done:
                t.exception() if not t.cancelled() else None
        except (WebSocketDisconnect, ConnectionResetError, asyncio.TimeoutError, asyncio.CancelledError):
            pass
        finally:
            for t in (pump_task, recv_task):
                if t and not t.done():
                    t.cancel()
            self._clients.pop(id(client), None)
            if (not self._clients and self._had_client and not self._closed
                    and self._on_all_closed is not None):
                self._close_handle = self.loop.call_later(
                    self._close_grace_sec, self._trigger_all_closed,
                )

    async def _pump(self, client: _Client) -> None:
        ws = client.ws
        while True:
            if not client.ctrl_q.empty():
                raw = await client.ctrl_q.get()
                await asyncio.wait_for(ws.send_text(raw), timeout=2.0)
                continue
            if client.pending_frame is not None:
                jpeg, meta = client.pending_frame
                client.pending_frame = None
                meta_bytes = json.dumps(meta, separators=(",", ":")).encode("utf-8")
                packet = struct.pack(">I", len(meta_bytes)) + meta_bytes + jpeg
                await asyncio.wait_for(ws.send_bytes(packet), timeout=2.0)
                continue
            client.frame_ready.clear()
            if not client.ctrl_q.empty() or client.pending_frame is not None:
                continue
            await client.frame_ready.wait()

    async def close_all(self) -> None:
        self._closed = True
        if self._close_handle is not None:
            self._close_handle.cancel()
            self._close_handle = None
        for client in list(self._clients.values()):
            try:
                await client.ws.close(code=1001)
            except Exception:  # noqa: BLE001
                pass
        self._clients.clear()


class LogBridge(logging.Handler):
    """logging.Handler -> hub.emit_log (rate-limited burst guard)."""

    def __init__(self, hub: TelemetryHub) -> None:
        super().__init__()
        self.hub = hub
        self._last = 0.0
        self._burst = 0

    def emit(self, record: logging.LogRecord) -> None:
        now = time.time()
        if now - self._last > 1.0:
            self._burst = 0
        self._burst += 1
        self._last = now
        if self._burst > 50:
            return
        try:
            self.hub.emit_log({
                "level": record.levelname,
                "logger": record.name,
                "msg": record.getMessage(),
                "ts_ms": int(record.created * 1000),
            })
        except Exception:  # noqa: BLE001
            pass


# --------------------------------------------------------------------------- #
# app factory
# --------------------------------------------------------------------------- #

def create_app(cfg: Config, config_path: str, calib_path: str,
               auto_run: bool = False,
               exit_on_close: bool = False,
               on_shutdown_request=None,
               close_grace_sec: float = 3.5) -> FastAPI:

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        loop = asyncio.get_running_loop()
        hub = TelemetryHub(
            loop,
            on_all_closed=(on_shutdown_request if exit_on_close else None),
            close_grace_sec=close_grace_sec,
        )
        hub._state_fn = lambda: service.get_state_snapshot()
        hub._stats_fn = lambda: service.get_stats_snapshot()
        os.makedirs(os.path.join(PROJECT_ROOT, "logs"), exist_ok=True)
        service = AssistService(cfg, config_path, calib_path, hub,
                                stats_path=os.path.join(PROJECT_ROOT, "logs", "stats.jsonl"),
                                enable_overlay=True)
        bridge = LogBridge(hub)
        root_logger = logging.getLogger("crawl")
        root_logger.addHandler(bridge)
        app.state.hub = hub
        app.state.service = service
        app.state.cfg = cfg
        app.state.config_lock = asyncio.Lock()
        service.start_worker(auto_run=auto_run and os.path.exists(calib_path))
        try:
            yield
        finally:
            root_logger.removeHandler(bridge)
            service.stop(timeout=5.0)
            await hub.close_all()

    app = FastAPI(title="crawl console", lifespan=lifespan)

    @app.middleware("http")
    async def origin_guard(request, call_next):
        origin = request.headers.get("origin")
        if request.method != "GET" and not _is_local_origin(origin):
            return JSONResponse({"error": "origin not allowed"}, status_code=403)
        return await call_next(request)

    def svc() -> AssistService:
        return app.state.service

    def hub() -> TelemetryHub:
        return app.state.hub

    # -- state / stats / meta -------------------------------------------------

    @app.get("/api/state")
    def get_state():
        return svc().get_state_snapshot()

    @app.get("/api/stats")
    def get_stats():
        return svc().get_stats_snapshot()

    @app.get("/api/stats/history")
    def get_history(limit: int = 100):
        snap = svc().get_stats_snapshot()
        snap["moves"] = snap["moves"][:limit]
        return snap

    @app.get("/api/meta")
    def get_meta():
        return {
            "timing_defaults": TIMING_DEFAULTS,
            "anchors": {str(k): v for k, v in BAND_TABLE.items()},
            "band_range": [min(BAND_TABLE), max(BAND_TABLE)],
        }

    # -- control --------------------------------------------------------------

    @app.post("/api/control/clock")
    async def control_clock(req: ClockSyncRequest):
        return await asyncio.wrap_future(svc().cmd_sync_clock(req.remaining_sec))

    @app.post("/api/control/attach_midgame")
    async def control_attach_midgame(req: AttachMidgameRequest):
        try:
            return await asyncio.wrap_future(svc().cmd_attach_midgame(req.turn))
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/control/set_turn")
    async def control_set_turn(req: AttachMidgameRequest):
        try:
            return await asyncio.wrap_future(svc().cmd_set_turn(req.turn))
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/control/resync")
    async def control_resync(req: Optional[ResyncRequest] = None):
        try:
            turn = req.turn if req else None
            return await asyncio.wrap_future(svc().cmd_resync(turn))
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/control/shutdown")
    async def control_shutdown():
        log.info("shutdown requested via console")
        if on_shutdown_request is not None:
            asyncio.get_running_loop().call_later(0.15, on_shutdown_request)
            return {"shutting_down": True}
        return {"shutting_down": False}

    @app.post("/api/overlay/toggle")
    async def overlay_toggle(req: OverlayToggleRequest):
        return await asyncio.wrap_future(svc().cmd_set_overlay(req.enabled))

    @app.get("/api/window/status")
    def window_status():
        return window_ctrl.get_window_status()

    @app.post("/api/window/pin")
    def window_pin(req: WindowPinRequest):
        return window_ctrl.set_window_pinned(req.pinned)

    @app.post("/api/window/compact")
    def window_compact(req: WindowCompactRequest):
        return window_ctrl.set_window_compact(req.compact)

    @app.post("/api/control/{name}")
    async def control(name: str):
        s = svc()
        fut = {
            "start": s.cmd_start,
            "pause": s.cmd_pause,
            "resume": s.cmd_resume,
            "stop": s.cmd_stop_game,
            "abort_turn": s.cmd_abort_turn,
            "play_now": s.cmd_play_now,
            "rebootstrap": s.cmd_rebootstrap,
            "enter_calibration": s.cmd_enter_calibration,
        }.get(name)
        if fut is None:
            return JSONResponse({"error": f"unknown control {name}"}, status_code=404)
        return await asyncio.wrap_future(fut())

    # -- config ---------------------------------------------------------------

    @app.get("/api/config")
    def get_config():
        return svc().get_config_dict()

    @app.patch("/api/config")
    async def patch_config(req: dict):
        async with app.state.config_lock:
            old_cfg = app.state.cfg
            try:
                patch = ConfigPatchRequest.model_validate(req)
            except Exception as exc:  # noqa: BLE001
                return JSONResponse({"error": str(exc)}, status_code=422)
            new_cfg = merge_config_patch(old_cfg, patch)
            save_config_atomic(config_path, new_cfg)
            try:
                actions = await asyncio.wrap_future(svc().cmd_apply_config(new_cfg))
            except Exception as exc:  # noqa: BLE001
                save_config_atomic(config_path, old_cfg)
                await asyncio.wrap_future(svc().cmd_apply_config(old_cfg))
                return JSONResponse({"error": repr(exc)}, status_code=422)
            app.state.cfg = new_cfg
            return ApplyConfigResult(applied=True, actions=actions,
                                     config=config_to_dict(new_cfg)).model_dump()

    # -- calibration ----------------------------------------------------------

    @app.get("/api/calibration/monitors")
    def get_monitors():
        with mss.mss() as sct:
            return [{"index": i, **{k: m[k] for k in ("left", "top", "width", "height")}}
                    for i, m in enumerate(sct.monitors) if i > 0]

    @app.get("/api/calibration/screenshot")
    async def calibration_screenshot(monitor: int = 1, max_dim: int = 1920):
        def grab():
            with mss.mss() as sct:
                idx = monitor if 1 <= monitor < len(sct.monitors) else 1
                mon = sct.monitors[idx]
                shot = np.asarray(sct.grab(mon))[:, :, :3]
            scale = min(1.0, max_dim / max(mon["width"], mon["height"]))
            if scale < 1.0:
                shot = cv2.resize(shot, (int(mon["width"] * scale), int(mon["height"] * scale)),
                                  interpolation=cv2.INTER_AREA)
            ok, buf = cv2.imencode(".jpg", shot, [cv2.IMWRITE_JPEG_QUALITY, 85])
            if not ok:
                raise RuntimeError("failed to encode calibration screenshot")
            return buf.tobytes(), mon, scale, idx

        jpeg, mon, scale, idx = await asyncio.to_thread(grab)
        return Response(content=jpeg, media_type="image/jpeg", headers={
            "X-Monitor-Index": str(idx),
            "X-Monitor-Left": str(mon["left"]),
            "X-Monitor-Top": str(mon["top"]),
            "X-Monitor-Width": str(mon["width"]),
            "X-Monitor-Height": str(mon["height"]),
            "X-Image-Scale": f"{scale:.6f}",
            "Cache-Control": "no-store",
        })

    @app.post("/api/calibration/auto")
    async def calibration_auto(monitor: int = 1):
        def detect():
            with mss.mss() as sct:
                idx = monitor if 1 <= monitor < len(sct.monitors) else 1
                mon = sct.monitors[idx]
                shot = np.asarray(sct.grab(mon))[:, :, :3]
            res = auto_locate_board(shot, (mon["left"], mon["top"]))
            rect = None
            if res.ok and res.rect:
                x, y, size = res.rect
                rect = {"x": int(x), "y": int(y), "w": int(size), "h": int(size), "monitor": idx}
            return {
                "ok": res.ok,
                "rect": rect,
                "grid_lock": res.grid_lock,
                "inliers": res.inliers,
                "parity_de": res.parity_de,
                "reason": res.reason,
            }

        return await asyncio.to_thread(detect)

    @app.post("/api/calibration/auto_apply")
    async def calibration_auto_apply(monitor: Optional[int] = None):
        return await asyncio.wrap_future(svc().cmd_auto_align(monitor))

    @app.post("/api/calibration/score")
    async def calibration_score(req: CalibrationRectRequest):
        def score_rect():
            size = min(req.w, req.h)
            with mss.mss() as sct:
                idx = req.monitor if 1 <= req.monitor < len(sct.monitors) else 1
                mon = sct.monitors[idx]
                left = max(mon["left"], req.x)
                top = max(mon["top"], req.y)
                right = min(mon["left"] + mon["width"], req.x + size)
                bottom = min(mon["top"] + mon["height"], req.y + size)
                if right - left < 64 or bottom - top < 64:
                    return 0.0
                shot = np.asarray(sct.grab({
                    "left": left, "top": top,
                    "width": right - left, "height": bottom - top,
                }))[:, :, :3]
            gray = cv2.cvtColor(shot, cv2.COLOR_BGR2GRAY).astype(np.float32)
            return round(float(grid_lock_rect(gray, 0, 0, min(gray.shape[0], gray.shape[1]))), 2)

        return {"grid_lock_score": await asyncio.to_thread(score_rect)}

    @app.post("/api/calibration")
    async def post_calibration(rect: CalibrationRectRequest):
        size = min(rect.w, rect.h)
        norm = CalibrationRectRequest(x=rect.x, y=rect.y, w=size, h=size, monitor=rect.monitor)
        return await asyncio.wrap_future(svc().cmd_apply_calibration(norm))

    # -- labs -----------------------------------------------------------------

    @app.post("/api/timing/preview")
    def timing_preview(req: TimingPreviewRequest):
        rng = np.random.default_rng(req.seed)
        clock_frac = max(float(req.features.get("clock_frac", 0.7)), 0.02)
        state = GameTimeState(initial_clock=600.0, increment=0.0,
                              remaining_clock=600.0 * clock_frac)
        params = _deep_merge(TIMING_DEFAULTS, req.params or {})
        samples = sorted(sample_think_time(req.features, state, params=params, rng=rng)
                         for _ in range(req.draws))
        n = len(samples)
        return {
            "draws": n,
            "samples": samples,
            "p10": samples[int(n * 0.10)],
            "p50": samples[int(n * 0.50)],
            "p90": samples[int(n * 0.90)],
            "min": samples[0],
            "max": samples[-1],
        }

    @app.get("/api/policy/anchors")
    def policy_anchors():
        return {"anchors": {str(k): v for k, v in BAND_TABLE.items()}}

    # -- websocket ------------------------------------------------------------

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket):
        if not _is_local_origin(ws.headers.get("origin")):
            await ws.close(code=4403)
            return
        await hub().attach(ws)

    # -- static console -------------------------------------------------------

    app.mount("/", StaticFiles(directory=UI_DIR, html=True), name="ui")
    return app
