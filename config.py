"""Configuration loader: YAML -> typed dataclasses.

The board rectangle lives in calibration.json (written by `main.py calibrate`);
everything else is configurable here. `timing:` is a raw dict merged over
humanizer.TIMING_DEFAULTS (see humanizer._deep_merge).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field, fields, is_dataclass
from typing import Any, Optional

import yaml

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))


def resolve_project_path(path: str) -> str:
    return path if os.path.isabs(path) else os.path.join(PROJECT_ROOT, path)


def compact_project_path(path: str) -> str:
    """Keep paths inside PROJECT_ROOT relative so config.yaml stays portable."""
    if not path:
        return path
    try:
        rel = os.path.relpath(path, PROJECT_ROOT)
        if not rel.startswith("..") and not os.path.isabs(rel):
            return rel
    except ValueError:
        pass
    return path


@dataclass
class StockfishConfig:
    path: str = r"vendor\stockfish\stockfish-windows-x86-64-universal.exe"
    threads: int = 2
    hash_mb: int = 512
    multipv: int = 5
    depth: int = 16          # analysis depth (fallback when nodes == 0)
    nodes: int = 250000      # node cap: consistent latency + eval stability


@dataclass
class CaptureConfig:
    monitor: int = 1
    my_color: str = "auto"     # "auto" = bottom side at bootstrap, else w/b
    auto_play: bool = True     # True = drag moves via HID, False = guide/suggest only
    poll_idle_hz: float = 15.0
    poll_active_hz: float = 25.0
    settle_frames: int = 3     # consecutive stable readings before a move commits
    aim_sigma_px: float = 4.0  # gaussian aim error on square centres


@dataclass
class TimeControlConfig:
    """Our clock estimate (no OCR): initial seconds + increment per move."""
    initial_sec: float = 600.0
    increment_sec: float = 0.0


@dataclass
class MovePolicyConfig:
    band: int = 1800                  # target human rating band
    book: Optional[str] = None        # polyglot .bin path (master-games book)


@dataclass
class InputConfig:
    promotion_piece: str = "q"        # default promotion choice
    promo_order: list = field(default_factory=lambda: ["q", "r", "b", "n"])
    promo_alt_prob: float = 0.18      # occasionally pick a non-queen promotion
    verify_timeout: float = 2.5       # wait for board to reflect our move
    retry_on_mismatch: int = 1


@dataclass
class Config:
    stockfish: StockfishConfig = field(default_factory=StockfishConfig)
    capture: CaptureConfig = field(default_factory=CaptureConfig)
    time_control: TimeControlConfig = field(default_factory=TimeControlConfig)
    timing: dict = field(default_factory=dict)   # overrides over TIMING_DEFAULTS
    policy: MovePolicyConfig = field(default_factory=MovePolicyConfig)
    input: InputConfig = field(default_factory=InputConfig)
    log_level: str = "INFO"
    log_file: str = "crawl.log"


def _build(dc_cls, data: dict):
    kwargs = {}
    for f in fields(dc_cls):
        if f.name not in data:
            continue
        val = data[f.name]
        ftype = f.type
        if isinstance(ftype, str):  # postponed annotation - resolve by name
            ftype = {"StockfishConfig": StockfishConfig, "CaptureConfig": CaptureConfig,
                     "TimeControlConfig": TimeControlConfig,
                     "MovePolicyConfig": MovePolicyConfig,
                     "InputConfig": InputConfig}.get(ftype)
        if is_dataclass(ftype) and isinstance(val, dict):
            kwargs[f.name] = _build(ftype, val)
        else:
            kwargs[f.name] = val
    return dc_cls(**kwargs)


def load_config(path: Optional[str] = None) -> Config:
    path = path or os.path.join(PROJECT_ROOT, "config.yaml")
    data: dict[str, Any] = {}
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
    cfg = Config()
    for section in ("stockfish", "capture", "time_control", "policy", "input"):
        if section in data and isinstance(data[section], dict):
            setattr(cfg, section, _build(getattr(cfg, section).__class__, data[section]))
    cfg.timing = data.get("timing") or {}
    cfg.log_level = data.get("log_level", cfg.log_level)
    cfg.log_file = data.get("log_file", cfg.log_file)
    cfg.stockfish.path = compact_project_path(cfg.stockfish.path)
    if cfg.policy.book:
        cfg.policy.book = compact_project_path(cfg.policy.book)
    return cfg


def config_to_dict(cfg: Config) -> dict[str, Any]:
    """Flat YAML-ready dict of the whole config (timing stays a raw dict)."""
    return {
        "log_level": cfg.log_level,
        "log_file": cfg.log_file,
        "stockfish": {
            "path": compact_project_path(cfg.stockfish.path),
            "threads": cfg.stockfish.threads,
            "hash_mb": cfg.stockfish.hash_mb, "multipv": cfg.stockfish.multipv,
            "nodes": cfg.stockfish.nodes, "depth": cfg.stockfish.depth,
        },
        "capture": {
            "monitor": cfg.capture.monitor, "my_color": cfg.capture.my_color,
            "auto_play": cfg.capture.auto_play,
            "poll_idle_hz": cfg.capture.poll_idle_hz,
            "poll_active_hz": cfg.capture.poll_active_hz,
            "settle_frames": cfg.capture.settle_frames,
            "aim_sigma_px": cfg.capture.aim_sigma_px,
        },
        "time_control": {
            "initial_sec": cfg.time_control.initial_sec,
            "increment_sec": cfg.time_control.increment_sec,
        },
        "policy": {"band": cfg.policy.band, "book": compact_project_path(cfg.policy.book) if cfg.policy.book else None},
        "input": {
            "promotion_piece": cfg.input.promotion_piece,
            "promo_order": cfg.input.promo_order,
            "promo_alt_prob": cfg.input.promo_alt_prob,
            "verify_timeout": cfg.input.verify_timeout,
            "retry_on_mismatch": cfg.input.retry_on_mismatch,
        },
        "timing": cfg.timing,
    }


def save_config_atomic(path: str, cfg: Config) -> None:
    """tmp + fsync + os.replace: torn writes never reach the disk."""
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        yaml.safe_dump(config_to_dict(cfg), fh, sort_keys=False,
                       default_flow_style=False, allow_unicode=True)
        fh.flush()
        os.fsync(fh.fileno())
    if os.path.exists(path):
        bak = path + ".bak"
        try:
            os.replace(path, bak)
        except OSError:
            pass
    os.replace(tmp, path)