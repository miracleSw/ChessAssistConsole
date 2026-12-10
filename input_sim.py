"""HID-level replay of generated pointer trajectories via pydirectinput.

Windows' default timer tick is 15.6 ms, so raw time.sleep() would quantize a
125 Hz event stream badly. We raise the system timer resolution with
winmm.timeBeginPeriod(1) and use a hybrid sleep + spin-wait loop for the
final millisecond before each event.

Failsafe: pydirectinput's FAILSAFE is kept on - slamming the physical mouse
into the screen corner aborts the replay (FailSafeException).
"""
from __future__ import annotations

import ctypes
import logging
import time
from typing import List, Optional, Tuple

import pydirectinput

from trajectories import PointEvent

log = logging.getLogger("crawl.input")

_user32 = ctypes.windll.user32
_winmm = ctypes.windll.winmm


def set_dpi_awareness() -> None:
    """Make this process Per-Monitor-V2 DPI aware so mss / pydirectinput /
    tkinter / SetWindowPos all share the same physical-pixel coordinate space."""
    try:
        if _user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except (AttributeError, OSError):
        pass
    try:
        shcore = ctypes.windll.shcore
        if shcore.SetProcessDpiAwareness(2) == 0:  # PER_MONITOR_AWARE_V2
            return
    except (AttributeError, OSError):
        pass
    _user32.SetProcessDPIAware()  # system-DPI fallback


def _timer_begin() -> None:
    _winmm.timeBeginPeriod(1)


def _timer_end() -> None:
    _winmm.timeEndPeriod(1)


def virtual_screen_size() -> Tuple[int, int]:
    """(width, height) of the virtual screen in physical pixels."""
    x0 = _user32.GetSystemMetrics(76)  # SM_XVIRTUALSCREEN
    y0 = _user32.GetSystemMetrics(77)
    w = _user32.GetSystemMetrics(78)
    h = _user32.GetSystemMetrics(79)
    return w, h


def _sleep_until(target: float) -> None:
    """Hybrid sleep+spin until perf_counter() >= target."""
    rem = target - time.perf_counter()
    if rem <= 0:
        return
    if rem > 0.004:
        time.sleep(rem - 0.002)
    while time.perf_counter() < target:
        pass  # spin the last ~2 ms


def replay(events: List[PointEvent], base_t: Optional[float] = None,
           start_move: bool = True) -> float:
    """Replay (x, y, t, button) events as real OS-level mouse input.

    Coordinates are absolute screen pixels. Returns the wall-clock time the
    replay finished at (perf_counter basis).
    """
    if not events:
        return time.perf_counter()
    t_start = base_t if base_t is not None else time.perf_counter() + 0.02

    prev_btn = 0
    prev_pos: Optional[Tuple[int, int]] = None

    try:
        for x, y, t, btn in events:
            _sleep_until(t_start + t)
            if prev_pos is None or (x, y) != prev_pos:
                pydirectinput.moveTo(x, y, _pause=False)
                prev_pos = (x, y)
            if btn != prev_btn:
                if btn == 1:
                    pydirectinput.mouseDown(button="left", _pause=False)
                else:
                    pydirectinput.mouseUp(button="left", _pause=False)
                prev_btn = btn
    finally:
        # safety: never leave the button held if the stream aborts mid-drag
        # (failsafe / KeyboardInterrupt)
        if prev_btn == 1:
            try:
                pydirectinput.mouseUp(button="left", _pause=False)
            except Exception:  # noqa: BLE001
                pass
    return time.perf_counter()


class InputReplayer:
    """Context manager handling winmm timer resolution around a session."""

    def __init__(self) -> None:
        self._active = False

    def __enter__(self) -> "InputReplayer":
        _timer_begin()
        pydirectinput.FAILSAFE = True
        self._active = True
        return self

    def __exit__(self, *exc) -> None:
        if self._active:
            _timer_end()
            self._active = False

    def drag(self, events: List[PointEvent]) -> float:
        return replay(events)