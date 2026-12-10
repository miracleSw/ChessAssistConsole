"""Wire protocol: envelopes, service modes, config patch models, move records.

Single source of truth for the WS/REST contract between the AssistService
worker thread and the FastAPI console (see docs/design_console_backend.md).
"""
from __future__ import annotations

import time
from enum import Enum
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ServiceMode(str, Enum):
    UNCONFIGURED = "unconfigured"   # no valid calibration.json
    IDLE = "idle"                   # calibrated, engine ready, capture stopped
    BOOTSTRAP = "bootstrap"         # capturing, waiting for the start position
    RUNNING = "running"             # live game polling
    THINKING = "thinking"           # analysing or in interruptible think-wait
    PLAYING = "playing"             # HID drag + verification in progress
    PAUSED = "paused"               # input inhibited, preview optional
    CALIBRATING = "calibrating"     # operator picks the board rect
    ERROR = "error"                 # fatal worker fault; manual recovery


class RestartNeeded(str, Enum):
    NONE = "none"
    ENGINE_RESTART = "engine_restart"
    REBOOTSTRAP = "rebootstrap"
    RECALIBRATE = "recalibrate"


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
    chosen_rank: Optional[int] = None    # 1..MultiPV; 0 = book; None = opponent
    selection_source: Optional[str] = None
    best_cp: Optional[float] = None      # side-to-move POV
    eval_delta_cp: Optional[float] = None
    eval_spread_cp: Optional[float] = None
    phase: str = ""
    clock_frac: float = 1.0
    verified: Optional[bool] = None
    retries: int = 0


# --------------------------------------------------------------------------- #
# config patches (strict; extra="forbid" rejects typos from the console)
# --------------------------------------------------------------------------- #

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
    my_color: Optional[Literal["auto", "w", "b"]] = None
    auto_play: Optional[bool] = None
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
    book: Optional[str] = None  # explicit "" clears to None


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
    timing: Optional[dict[str, Any]] = None
    policy: Optional[PolicyPatch] = None
    input: Optional[InputPatch] = None
    log_level: Optional[Literal["DEBUG", "INFO", "WARNING", "ERROR"]] = None
    log_file: Optional[str] = None


class CalibrationRectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    x: int
    y: int
    w: int = Field(ge=160, le=4096)
    h: int = Field(ge=160, le=4096)
    monitor: int = Field(ge=1, le=8)


class ApplyConfigResult(BaseModel):
    applied: bool
    actions: list[RestartNeeded] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    config: dict[str, Any] = Field(default_factory=dict)


class ClockSyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    remaining_sec: float = Field(ge=0.0, le=86400.0)


class AttachMidgameRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    turn: Literal["w", "b"]


class ResyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    turn: Optional[Literal["w", "b"]] = None


class OverlayToggleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


class WindowPinRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pinned: bool


class WindowCompactRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    compact: bool


class TimingPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    features: dict[str, Any]
    params: Optional[dict[str, Any]] = None
    draws: int = Field(1500, ge=100, le=20000)
    seed: int = 12345


# --------------------------------------------------------------------------- #
# envelopes
# --------------------------------------------------------------------------- #

def make_message(msg_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {"type": msg_type, "ts": time.time(), "payload": payload}