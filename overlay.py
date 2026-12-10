"""overlay.py: Native Windows click-through, capture-invisible board HUD overlay.

Uses stdlib tkinter + Win32 ctypes:
  - WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
    so mouse clicks and piece drags pass straight through to chess.com with zero focus theft.
  - SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE) so mss screen capture
    sees ONLY the underlying chessboard pixels (zero feedback into PieceClassifier).

If WDA_EXCLUDEFROMCAPTURE is unsupported on the host OS, the overlay refuses to
show so it can never corrupt board capture.
"""
from __future__ import annotations

import ctypes
import logging
import math
import threading
from dataclasses import dataclass, field
from typing import Optional

log = logging.getLogger("crawl.overlay")

CHROMA_BG = "#010203"
HUD_BAR_H = 30

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
WDA_EXCLUDEFROMCAPTURE = 0x00000011


@dataclass
class OverlayState:
    enabled: bool = False
    rect: Optional[tuple[int, int, int]] = None  # (x, y, size) physical screen px
    orientation: str = "w"
    primary_uci: Optional[str] = None
    secondary_uci: Optional[str] = None
    auto_play: bool = False
    status_text: str = ""
    status_tone: str = "ok"  # "ok" | "accent" | "warn" | "err"
    grid_lock: Optional[float] = None
    last_move_uci: Optional[str] = None


def _sq_center(part: str, orient: str, sq: float, y_off: float) -> Optional[tuple[float, float]]:
    if not part or len(part) < 2:
        return None
    f = ord(part[0]) - 97
    try:
        r_num = int(part[1])
    except ValueError:
        return None
    if not (0 <= f <= 7 and 1 <= r_num <= 8):
        return None
    vis = (8 - r_num) * 8 + f
    if orient == "b":
        vis = 63 - vis
    row, col = divmod(vis, 8)
    return (col + 0.5) * sq, y_off + (row + 0.5) * sq


def _arrow_polygon(x0: float, y0: float, x1: float, y1: float,
                   shaft_w: float, head_w: float, head_l: float) -> list[float]:
    dx, dy = x1 - x0, y1 - y0
    dist = math.hypot(dx, dy)
    if dist < 4.0:
        return []
    ux, uy = dx / dist, dy / dist
    px, py = -uy, ux
    # Pull start slightly out of piece center so the piece stays visible
    sx, sy = x0 + ux * (shaft_w * 0.6), y0 + uy * (shaft_w * 0.6)
    base_len = max(2.0, dist - head_l)
    bx, by = x0 + ux * base_len, y0 + uy * base_len
    sw = shaft_w * 0.5
    hw = head_w * 0.5
    return [
        sx + px * sw, sy + py * sw,
        bx + px * sw, by + py * sw,
        bx + px * hw, by + py * hw,
        x1, y1,
        bx - px * hw, by - py * hw,
        bx - px * sw, by - py * sw,
        sx - px * sw, sy - py * sw,
    ]


class BoardOverlay:
    """Thread-safe controller for the native click-through board HUD."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state = OverlayState()
        self._dirty = False
        self._stop_evt = threading.Event()
        self._ready_evt = threading.Event()
        self._supported = True
        self._thread: Optional[threading.Thread] = None

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._state.enabled and self._supported

    @property
    def supported(self) -> bool:
        return self._supported

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_evt.clear()
        self._ready_evt.clear()
        self._thread = threading.Thread(target=self._tk_main, name="board-overlay", daemon=True)
        self._thread.start()
        self._ready_evt.wait(timeout=3.0)

    def stop(self) -> None:
        self._stop_evt.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def set_enabled(self, enabled: bool) -> bool:
        with self._lock:
            self._state.enabled = bool(enabled) and self._supported
            self._dirty = True
            return self._state.enabled

    def update(self, **kwargs) -> None:
        with self._lock:
            changed = False
            for k, v in kwargs.items():
                if hasattr(self._state, k) and getattr(self._state, k) != v:
                    setattr(self._state, k, v)
                    changed = True
            if changed:
                self._dirty = True

    def _tk_main(self) -> None:
        try:
            import tkinter as tk
        except Exception as exc:  # noqa: BLE001
            log.warning("overlay disabled (tkinter unavailable): %r", exc)
            self._supported = False
            self._ready_evt.set()
            return

        root = tk.Tk()
        root.title("Crawl Board HUD")
        root.overrideredirect(True)
        root.configure(bg=CHROMA_BG)
        root.attributes("-topmost", True)
        root.attributes("-transparentcolor", CHROMA_BG)
        root.geometry("200x200+-2000+-2000")

        canvas = tk.Canvas(root, bg=CHROMA_BG, highlightthickness=0, bd=0)
        canvas.pack(fill="both", expand=True)
        root.update_idletasks()
        root.update()

        hwnd = ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id()
        ex = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        ctypes.windll.user32.SetWindowLongW(
            hwnd, GWL_EXSTYLE,
            ex | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST
               | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW,
        )
        ok_aff = ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
        if not ok_aff:
            log.warning("WDA_EXCLUDEFROMCAPTURE failed; disabling overlay to protect capture")
            self._supported = False
            root.destroy()
            self._ready_evt.set()
            return

        root.withdraw()
        self._ready_evt.set()
        visible = False
        last_geom = ""

        def _redraw(st: OverlayState) -> None:
            nonlocal visible, last_geom
            if not st.enabled or not st.rect:
                if visible:
                    root.withdraw()
                    visible = False
                return

            bx, by, size = st.rect
            bar_h = HUD_BAR_H if by >= HUD_BAR_H else 0
            wy = by - bar_h
            wh = size + bar_h
            geom = f"{size}x{wh}+{bx}+{wy}"
            if geom != last_geom:
                root.geometry(geom)
                canvas.config(width=size, height=wh)
                last_geom = geom
            if not visible:
                root.deiconify()
                root.attributes("-topmost", True)
                visible = True

            canvas.delete("all")
            sq = size / 8.0
            y0 = float(bar_h)

            # 1. Subtle alignment corner brackets
            c_col = "#22C55E" if (st.grid_lock is None or st.grid_lock >= 1.8) else "#F59E0B"
            tick = max(12, int(sq * 0.20))
            for cx, cy, dx, dy in (
                (1, y0 + 1, tick, tick),
                (size - 2, y0 + 1, -tick, tick),
                (1, y0 + size - 2, tick, -tick),
                (size - 2, y0 + size - 2, -tick, -tick),
            ):
                canvas.create_line(cx, cy, cx + dx, cy, fill=c_col, width=2)
                canvas.create_line(cx, cy, cx, cy + dy, fill=c_col, width=2)

            # 2. Secondary candidate arrow (#2) — subtle slate highlight
            if st.secondary_uci and len(st.secondary_uci) >= 4 and st.secondary_uci != st.primary_uci:
                p0 = _sq_center(st.secondary_uci[:2], st.orientation, sq, y0)
                p1 = _sq_center(st.secondary_uci[2:4], st.orientation, sq, y0)
                if p0 and p1:
                    poly = _arrow_polygon(p0[0], p0[1], p1[0], p1[1],
                                          max(5.0, sq * 0.08), max(14.0, sq * 0.22), max(16.0, sq * 0.26))
                    if poly:
                        canvas.create_polygon(poly, fill="#94A3B8", outline="#0F172A", width=1.5)

            # 3. Primary recommended / planned move arrow
            if st.primary_uci and len(st.primary_uci) >= 4:
                p0 = _sq_center(st.primary_uci[:2], st.orientation, sq, y0)
                p1 = _sq_center(st.primary_uci[2:4], st.orientation, sq, y0)
                if p0 and p1:
                    fill_col = "#3B82F6" if st.auto_play else "#10B981"
                    ring_r = sq * 0.42
                    canvas.create_oval(
                        p0[0] - ring_r, p0[1] - ring_r, p0[0] + ring_r, p0[1] + ring_r,
                        outline=fill_col, width=3,
                    )
                    poly = _arrow_polygon(p0[0], p0[1], p1[0], p1[1],
                                          max(9.0, sq * 0.14), max(24.0, sq * 0.34), max(24.0, sq * 0.34))
                    if poly:
                        canvas.create_polygon(poly, fill=fill_col, outline="#0B1117", width=2)

            # 4. Compact floating HUD status pill directly above the board
            if bar_h > 0 and st.status_text:
                tone_dot = {
                    "ok": "#22C55E",
                    "accent": "#60A5FA",
                    "warn": "#FBBF24",
                    "err": "#F87171",
                }.get(st.status_tone, "#22C55E")
                txt = f"  CRAWL  ·  {st.status_text}  "
                pill_w = min(size, max(190, len(txt) * 7 + 22))
                px0 = size - pill_w
                canvas.create_rectangle(px0, 2, size - 1, bar_h - 3,
                                        fill="#111318", outline="#2E3440", width=1)
                canvas.create_oval(px0 + 9, bar_h / 2 - 4, px0 + 17, bar_h / 2 + 4,
                                   fill=tone_dot, outline="")
                canvas.create_text(px0 + 23, bar_h / 2, text=st.status_text,
                                   anchor="w", fill="#F1F5F9",
                                   font=("Segoe UI Semibold", 9))

        def _poll() -> None:
            if self._stop_evt.is_set():
                try:
                    root.quit()
                except Exception:  # noqa: BLE001
                    pass
                return
            snap = None
            with self._lock:
                if self._dirty:
                    self._dirty = False
                    snap = OverlayState(**self._state.__dict__)
            if snap is not None:
                try:
                    _redraw(snap)
                except Exception:  # noqa: BLE001
                    log.debug("overlay redraw error", exc_info=True)
            root.after(45, _poll)

        root.after(45, _poll)
        try:
            root.mainloop()
        except Exception:  # noqa: BLE001
            log.debug("overlay loop ended", exc_info=True)
        finally:
            try:
                canvas.destroy()
                root.destroy()
            except Exception:  # noqa: BLE001
                pass
            # Break closure references to Tk objects on the Tk thread itself
            canvas = None
            root = None
