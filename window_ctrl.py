"""window_ctrl.py: Win32 always-on-top pinning and compact-dock sizing for the Console window.

Locates the browser / app-mode window hosting "Crawl — Chess Assist Console" via
EnumWindows and toggles HWND_TOPMOST cleanly so the console can float above a
fullscreen chess.com browser without Alt-Tabbing.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from typing import Optional

user32 = ctypes.windll.user32

HWND_TOPMOST = -1
HWND_NOTOPMOST = -2
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008

_saved_rect: Optional[tuple[int, int, int, int]] = None
_compact_state: bool = False


def find_console_hwnd(title_match: str = "Crawl") -> tuple[Optional[int], str]:
    """Find the visible browser/app window hosting the Crawl web console."""
    found: list[tuple[int, int, str]] = []  # (priority, hwnd, title)

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value
        if title_match.lower() not in title.lower():
            return True
        cls_buf = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW(hwnd, cls_buf, 128)
        cls = cls_buf.value
        # Only match real browser/app windows — never File Explorer, terminals, or Tk overlay
        is_browser = any(k in cls for k in ("Chrome_WidgetWin", "MozillaWindowClass"))
        if not is_browser:
            return True
        if "chess assist" not in title.lower() and "127.0.0.1:8765" not in title.lower():
            return True
        prio = 0 if "chess assist" in title.lower() else 1
        found.append((prio, int(hwnd), title))
        return True

    user32.EnumWindows(_cb, 0)
    if not found:
        return None, ""
    found.sort(key=lambda t: t[0])
    return found[0][1], found[0][2]


def is_pinned(hwnd: int) -> bool:
    ex = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    return bool(ex & WS_EX_TOPMOST)


def get_window_status() -> dict:
    hwnd, title = find_console_hwnd()
    if not hwnd:
        return {"found": False, "pinned": False, "compact": _compact_state, "title": ""}
    return {
        "found": True,
        "pinned": is_pinned(hwnd),
        "compact": _compact_state,
        "title": title,
    }


def set_window_pinned(pinned: bool) -> dict:
    hwnd, title = find_console_hwnd()
    if not hwnd:
        return {"ok": False, "pinned": False, "error": "Console browser window not found"}
    insert_after = HWND_TOPMOST if pinned else HWND_NOTOPMOST
    ok = bool(user32.SetWindowPos(
        hwnd, insert_after, 0, 0, 0, 0,
        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
    ))
    return {"ok": ok, "pinned": is_pinned(hwnd), "title": title}


def set_window_compact(compact: bool) -> dict:
    """Toggle between compact floating cockpit (470x780 docked right) and restored size."""
    global _saved_rect, _compact_state
    hwnd, title = find_console_hwnd()
    if not hwnd:
        return {"ok": False, "compact": _compact_state, "error": "Console browser window not found"}

    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    cur = (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)

    if compact:
        if not _compact_state:
            _saved_rect = cur
        sw = user32.GetSystemMetrics(0)
        sh = user32.GetSystemMetrics(1)
        w = min(470, max(400, sw // 4))
        h = min(820, max(620, sh - 80))
        x = max(0, sw - w - 16)
        y = max(0, (sh - h) // 2)
        ok = bool(user32.SetWindowPos(hwnd, HWND_TOPMOST, x, y, w, h, SWP_NOACTIVATE))
        _compact_state = True
        return {"ok": ok, "compact": True, "pinned": is_pinned(hwnd), "title": title}

    _compact_state = False
    if _saved_rect:
        x, y, w, h = _saved_rect
        ok = bool(user32.SetWindowPos(hwnd, 0, x, y, w, h, SWP_NOACTIVATE | 0x0004))
    else:
        ok = True
    return {"ok": ok, "compact": False, "pinned": is_pinned(hwnd), "title": title}
