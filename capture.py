"""Screen-capture pipeline: BoardLocator, BoardReader, PieceClassifier.

Design (per architecture review):
- One-time calibration of the board rectangle (calibrate.py).
- Per frame: mss ROI grab -> 64 tiles (visual order, 48x48) -> dirty mask ->
  background-invariant piece classification. Piece templates are bootstrapped
  from the standard starting position (no external sprite assets needed).
- Orientation (WHITE_BOTTOM / BLACK_BOTTOM) is detected at bootstrap from
  foreground luminance of the top vs bottom visual rows, then verified by
  self-classifying the starting position.
- Classification is invariant to square-theme recoloring, last-move tints and
  check halos: each tile estimates its own background from its outer 4px ring.
"""
from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, field
from typing import Optional

import cv2
import mss
import numpy as np

log = logging.getLogger("crawl.capture")

TILE = 48                 # canonical tile resolution
RING_PX = 4               # perimeter ring used for background estimation
CORNER_PX = 9             # corner triangles masked on edge squares (a-h/1-8 labels)
FG_DELTA_E = 14.0         # Lab distance from local background => foreground
FG_MIN_AREA = 40          # min foreground component area on a 48x48 tile
EMPTY_MAX_FG = 0.08       # foreground ratio below which a tile is "empty"
EMPTY_MAX_EDGE = 6.0      # mean Sobel magnitude cap for "empty"
DIRTY_MAD = 2.0           # per-tile MAD threshold to mark a tile dirty
MOTION_MAD = 2.5          # board-wide max MAD => animation in progress
MIN_SCORE = 0.62          # composite score floor for a piece label
MIN_MARGIN = 0.05         # top1-top2 margin floor
MODAL_DE = 22.0           # background shift flagging a promotion-popup tile
MODAL_MAD = 4.0           # popup background uniformity ceiling
W_GRAD, W_ZNCC, W_IOU, W_COLOR = 0.45, 0.25, 0.15, 0.15
COLOR_SIGMA_L = 25.0

START_SYMBOLS = {  # keyed by visual index with white at bottom (== FEN order)
    0: "r", 1: "n", 2: "b", 3: "q", 4: "k", 5: "b", 6: "n", 7: "r",
    8: "p", 9: "p", 10: "p", 11: "p", 12: "p", 13: "p", 14: "p", 15: "p",
    48: "P", 49: "P", 50: "P", 51: "P", 52: "P", 53: "P", 54: "P", 55: "P",
    56: "R", 57: "N", 58: "B", 59: "Q", 60: "K", 61: "B", 62: "N", 63: "R",
}


# --------------------------------------------------------------------------- #
# masks & small helpers
# --------------------------------------------------------------------------- #

def _corner_keep_masks() -> np.ndarray:
    """(64, 48, 48) bool: True where corner label triangles are kept out.

    All four 9x9 corner triangles are zeroed for every visual edge square,
    so a-h / 1-8 labels never pollute foreground or gradient energy.
    """
    keep = np.ones((64, TILE, TILE), dtype=bool)
    for idx in range(64):
        r, c = divmod(idx, 8)
        if r in (0, 7) or c in (0, 7):
            for cy, cx in ((0, 0), (0, TILE - 1), (TILE - 1, 0), (TILE - 1, TILE - 1)):
                ys = slice(0, CORNER_PX) if cy == 0 else slice(TILE - CORNER_PX, TILE)
                xs = slice(0, CORNER_PX) if cx == 0 else slice(TILE - CORNER_PX, TILE)
                for yy in range(CORNER_PX):
                    for xx in range(CORNER_PX):
                        py = (0 + yy) if cy == 0 else (TILE - 1 - yy)
                        px = (0 + xx) if cx == 0 else (TILE - 1 - xx)
                        if (yy + xx) < CORNER_PX:  # triangular mask
                            keep[idx, py, px] = False
    return keep


CORNER_KEEP = _corner_keep_masks()
INNER = np.zeros((TILE, TILE), dtype=bool)
INNER[6:-6, 6:-6] = True  # central 76% for edge-energy measurement


def _bgr_to_lab(img: np.ndarray) -> np.ndarray:
    return cv2.cvtColor(img, cv2.COLOR_BGR2LAB).astype(np.float32)


def _bgr_to_gray(img: np.ndarray) -> np.ndarray:
    return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.float32)


def _sobel(gray: np.ndarray):
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    return gx, gy


def _shift2d(arr: np.ndarray, dx: int, dy: int) -> np.ndarray:
    """Shift with edge padding (no wrap)."""
    out = np.empty_like(arr)
    h, w = arr.shape[:2]
    ys_src, ys_dst = [], []
    for y in range(h):
        sy = min(max(y + dy, 0), h - 1)
        ys_src.append(sy)
        ys_dst.append(y)
    out[:, :] = arr[np.ix_(ys_src, np.clip(np.arange(w) + dx, 0, w - 1))]
    return out


def _shift2d_bool(arr: np.ndarray, dx: int, dy: int) -> np.ndarray:
    out = np.empty_like(arr)
    h, w = arr.shape[:2]
    ys = [min(max(y + dy, 0), h - 1) for y in range(h)]
    out[:, :] = arr[np.ix_(ys, np.clip(np.arange(w) + dx, 0, w - 1))]
    return out


def _fg_mask(tile_lab: np.ndarray, bg_lab: np.ndarray, keep: np.ndarray,
             min_area: int = FG_MIN_AREA) -> np.ndarray:
    dE = np.linalg.norm(tile_lab - bg_lab, axis=2)
    mask = ((dE > FG_DELTA_E) & keep).astype(np.uint8)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    clean = np.zeros_like(mask)
    for i in range(1, n):
        if stats[i, cv2.CC_STAT_AREA] >= min_area:
            clean[labels == i] = 1
    return clean.astype(bool)


def _ring_pixels(tile_lab: np.ndarray, keep: np.ndarray) -> np.ndarray:
    ring = np.zeros((TILE, TILE), dtype=bool)
    ring[:RING_PX, :] = ring[-RING_PX:, :] = True
    ring[:, :RING_PX] = ring[:, -RING_PX:] = True
    ring &= keep
    return tile_lab[ring]


def _zero_mean_unit_var(arr: np.ndarray, mask: np.ndarray) -> np.ndarray:
    vals = arr[mask]
    if vals.size == 0:
        return arr.copy()
    m = float(vals.mean())
    s = float(vals.std()) + 1e-6
    out = (arr - m) / s
    return np.where(mask, out, 0.0).astype(np.float32)


# --------------------------------------------------------------------------- #
# data contracts
# --------------------------------------------------------------------------- #

@dataclass
class TileFrame:
    ts: float
    tiles_visual: np.ndarray      # (64, 48, 48, 3) BGR, visual order
    dirty: np.ndarray             # (64,) bool
    mads: np.ndarray              # (64,) float
    max_mad: float


@dataclass
class SquarePrediction:
    label: str                    # piece symbol, "." empty, "?" unknown
    score: float
    margin: float
    top3: tuple = ()
    modal_like: bool = False


@dataclass
class BoardObservation:
    ts: float
    labels_visual: list           # 64 symbols in visual order
    predictions: list             # 64 SquarePrediction
    orientation: str              # "w" (white bottom) | "b"
    max_mad: float
    modal_files: set = field(default_factory=set)   # visual columns w/ popup tiles
    unknown_count: int = 0


@dataclass
class PieceTemplate:
    sym: str
    gray_norm: np.ndarray
    gx: np.ndarray
    gy: np.ndarray
    grad_norm: float
    mask: np.ndarray
    mask_ero: np.ndarray
    mask_dil: np.ndarray
    L50: float


# --------------------------------------------------------------------------- #
# BoardLocator
# --------------------------------------------------------------------------- #

class BoardLocator:
    """Grabs the calibrated board region via mss (padded ROI)."""

    def __init__(self, x: int, y: int, w: int, h: int, pad: int = 16, monitor: int = 1) -> None:
        if abs(w - h) > 0.03 * max(w, h):
            log.warning("board rect not square (%dx%d); forcing square", w, h)
        self.size = min(w, h)
        self.x, self.y = x, y
        self.pad = pad
        self.monitor = monitor
        self._sct = mss.mss()
        mon = self._sct.monitors[monitor]
        self.region = {
            "left": max(mon["left"], x - pad),
            "top": max(mon["top"], y - pad),
            "width": min(mon["left"] + mon["width"], x + w + pad) - max(mon["left"], x - pad),
            "height": min(mon["top"] + mon["height"], y + h + pad) - max(mon["top"], y - pad),
        }

    def grab(self) -> np.ndarray:
        """Returns the board crop (size x size, BGR) in visual order."""
        shot = np.asarray(self._sct.grab(self.region))[:, :, :3]  # drop alpha
        ox = self.x - self.region["left"]
        oy = self.y - self.region["top"]
        crop = shot[oy:oy + self.size, ox:ox + self.size]
        return np.ascontiguousarray(crop)

    def grid_lock_score(self, board_bgr: np.ndarray) -> float:
        """2D sanity check: min of x/y Sobel grid-line vs mid-line ratios."""
        return grid_lock_rect(_bgr_to_gray(board_bgr), 0, 0,
                              board_bgr.shape[0])

    def relocalize_small_shift(self, max_shift: int = 16):
        """1D comb cross-correlation over the padded ROI.

        Returns (dx, dy, score) when the board sits shifted by up to max_shift
        px inside an unchanged window (ad banners, zoom nudges), else None.
        """
        shot = np.asarray(self._sct.grab(self.region))[:, :, :3]
        ox = self.x - self.region["left"]
        oy = self.y - self.region["top"]
        gray = _bgr_to_gray(shot)
        best = (0, 0, self.grid_lock_score(shot[oy:oy + self.size,
                                             ox:ox + self.size]))
        for dy in range(-max_shift, max_shift + 1):
            for dx in range(-max_shift, max_shift + 1):
                if dx == 0 and dy == 0:
                    continue
                x, y = ox + dx, oy + dy
                if x < 0 or y < 0 or x + self.size > gray.shape[1] \
                        or y + self.size > gray.shape[0]:
                    continue
                sc = grid_lock_rect(gray, x, y, self.size)
                if sc > best[2]:
                    best = (dx, dy, sc)
        if best[2] >= 1.8 and (best[0] or best[1]):
            return best
        return None

    def close(self) -> None:
        """Free the thread-local GDI handles (Windows mss). Call on the
        owning (worker) thread before hot-swapping the locator."""
        try:
            self._sct.close()
        except Exception:  # noqa: BLE001
            log.debug("mss close error", exc_info=True)


# --------------------------------------------------------------------------- #
# BoardReader
# --------------------------------------------------------------------------- #

class BoardReader:
    """Slices the board crop into 64 canonical tiles (visual order)."""

    def __init__(self, prev_tiles: Optional[np.ndarray] = None) -> None:
        self._prev_gray: Optional[np.ndarray] = None

    def extract(self, board_bgr: np.ndarray, ts: Optional[float] = None) -> TileFrame:
        size = board_bgr.shape[0]
        s = size / 8.0
        tiles = np.empty((64, TILE, TILE, 3), dtype=np.uint8)
        crop_ratio = 0.10
        for idx in range(64):
            r, c = divmod(idx, 8)
            y1 = int(round(r * s + crop_ratio * s))
            y2 = int(round((r + 1) * s - crop_ratio * s))
            x1 = int(round(c * s + crop_ratio * s))
            x2 = int(round((c + 1) * s - crop_ratio * s))
            tile = board_bgr[y1:y2, x1:x2]
            interp = cv2.INTER_AREA if tile.shape[0] > TILE else cv2.INTER_LINEAR
            tiles[idx] = cv2.resize(tile, (TILE, TILE), interpolation=interp)

        gray_batch = np.stack([_bgr_to_gray(tiles[i]) for i in range(64)])
        if self._prev_gray is None:
            mads = np.zeros(64, dtype=np.float32)
            dirty = np.ones(64, dtype=bool)
        else:
            mads = np.abs(gray_batch - self._prev_gray).mean(axis=(1, 2)).astype(np.float32)
            dirty = mads >= DIRTY_MAD
        self._prev_gray = gray_batch
        return TileFrame(ts=ts if ts is not None else time.perf_counter(),
                         tiles_visual=tiles, dirty=dirty, mads=mads,
                         max_mad=float(mads.max()) if mads.size else 0.0)


# --------------------------------------------------------------------------- #
# PieceClassifier
# --------------------------------------------------------------------------- #

class PieceClassifier:
    """Background-invariant piece classification with start-position bootstrap."""

    def __init__(self) -> None:
        self.templates: dict[str, PieceTemplate] = {}
        self.e_light: Optional[np.ndarray] = None   # (48,48,3) median Lab
        self.e_dark: Optional[np.ndarray] = None
        self.orientation: str = "w"
        self._cache: dict[int, SquarePrediction] = {}
        self._cache_tiles: Optional[np.ndarray] = None

    def reset_cache(self) -> None:
        self._cache = {}
        self._cache_tiles = None

    def save_templates(self, path: str) -> None:
        if not self.templates or self.e_light is None or self.e_dark is None:
            return
        arrays: dict[str, np.ndarray] = {
            "e_light": self.e_light,
            "e_dark": self.e_dark,
            "orientation": np.array(self.orientation),
            "syms": np.array(list(self.templates.keys())),
        }
        for sym, t in self.templates.items():
            tag = f"{'w' if sym.isupper() else 'b'}_{sym.lower()}"
            arrays[f"{tag}_gray"] = t.gray_norm
            arrays[f"{tag}_gx"] = t.gx
            arrays[f"{tag}_gy"] = t.gy
            arrays[f"{tag}_gnorm"] = np.array(t.grad_norm, dtype=np.float32)
            arrays[f"{tag}_mask"] = t.mask
            arrays[f"{tag}_ero"] = t.mask_ero
            arrays[f"{tag}_dil"] = t.mask_dil
            arrays[f"{tag}_l50"] = np.array(t.L50, dtype=np.float32)
        np.savez_compressed(path, **arrays)

    def load_templates(self, path: str) -> bool:
        try:
            with np.load(path, allow_pickle=False) as data:
                self.e_light = data["e_light"]
                self.e_dark = data["e_dark"]
                self.orientation = str(data["orientation"].item())
                syms = [str(s) for s in data["syms"]]
                loaded: dict[str, PieceTemplate] = {}
                for sym in syms:
                    tag = f"{'w' if sym.isupper() else 'b'}_{sym.lower()}"
                    loaded[sym] = PieceTemplate(
                        sym=sym,
                        gray_norm=data[f"{tag}_gray"],
                        gx=data[f"{tag}_gx"],
                        gy=data[f"{tag}_gy"],
                        grad_norm=float(data[f"{tag}_gnorm"].item()),
                        mask=data[f"{tag}_mask"].astype(bool),
                        mask_ero=data[f"{tag}_ero"].astype(bool),
                        mask_dil=data[f"{tag}_dil"].astype(bool),
                        L50=float(data[f"{tag}_l50"].item()),
                    )
                self.templates = loaded
                self.reset_cache()
                return len(self.templates) == 12
        except Exception:  # noqa: BLE001
            log.debug("failed to load cached templates from %s", path, exc_info=True)
            return False

    # -- bootstrap -------------------------------------------------------------

    def bootstrap(self, frame: TileFrame) -> str:
        """Build templates + background refs from the starting position.

        Returns the detected orientation ("w" = white at bottom).
        """
        tiles = frame.tiles_visual
        labs = np.stack([_bgr_to_lab(t) for t in tiles])
        grays = np.stack([_bgr_to_gray(t) for t in tiles])

        # 1. Empty-square background references from middle ranks (visual rows 2..5)
        light_pixels, dark_pixels = [], []
        for idx in range(16, 48):
            r, c = divmod(idx, 8)
            (light_pixels if (r + c) % 2 == 0 else dark_pixels).append(labs[idx])
        self.e_light = np.median(np.stack(light_pixels), axis=0)
        self.e_dark = np.median(np.stack(dark_pixels), axis=0)

        # 2. Orientation from foreground luminance (bottom rows vs top rows)
        orientation = self._detect_orientation(labs, grays)

        # 3. Build templates per symbol; verify by self-classification, flip if bad
        for attempt in range(2):
            self.orientation = orientation
            self.templates = self._build_templates(labs, grays, orientation)
            bad = self._self_check(labs, grays, orientation)
            if bad <= 0.25 or attempt == 1:
                break
            log.warning("bootstrap self-check %.0f%% mismatch; flipping orientation", bad * 100)
            orientation = "b" if orientation == "w" else "w"

        self.reset_cache()
        log.info("classifier bootstrapped: orientation=%s (%d templates)",
                 self.orientation, len(self.templates))
        return self.orientation

    def _detect_orientation(self, labs: np.ndarray, grays: np.ndarray) -> str:
        def mean_fg_l(rows) -> float:
            vals = []
            for r in rows:
                for c in range(8):
                    idx = r * 8 + c
                    bg = self.e_light if (r + c) % 2 == 0 else self.e_dark
                    dE = np.linalg.norm(labs[idx] - bg, axis=2)
                    fg = (dE > FG_DELTA_E) & CORNER_KEEP[idx]
                    if fg.sum() > 40:
                        vals.append(float(np.median(labs[idx][fg, 0])))
            return float(np.median(vals)) if vals else 0.0

        bottom = mean_fg_l([6, 7])
        top = mean_fg_l([0, 1])
        log.debug("orientation luminance: bottom=%.1f top=%.1f", bottom, top)
        return "w" if bottom > top else "b"

    def _build_templates(self, labs: np.ndarray, grays: np.ndarray,
                         orientation: str) -> dict[str, PieceTemplate]:
        # Map visual tiles -> FEN indices via orientation.
        buckets: dict[str, list[int]] = {s: [] for s in START_SYMBOLS.values()}
        for vis in range(64):
            r, c = divmod(vis, 8)
            fen = vis if orientation == "w" else 63 - vis
            sym = START_SYMBOLS.get(fen)
            if sym:
                buckets[sym].append(vis)

        templates: dict[str, PieceTemplate] = {}
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
        for sym, vis_list in buckets.items():
            if not vis_list:
                continue
            # Align every instance of this symbol to the first one (+/-2px,
            # gradient dot product), then merge by per-pixel median.
            ref_gx, ref_gy = _sobel(grays[vis_list[0]])
            aligned_gray, aligned_gx, aligned_gy, aligned_lab = [], [], [], []
            masks = []
            for vis in vis_list:
                gx, gy = _sobel(grays[vis])
                dx, dy = _best_shift(gx, gy, ref_gx, ref_gy, max_shift=2)
                r, c = divmod(vis, 8)  # square parity is orientation invariant
                bg = self.e_light if (r + c) % 2 == 0 else self.e_dark
                aligned_gray.append(_shift2d(grays[vis], dx, dy))
                aligned_gx.append(_shift2d(gx, dx, dy))
                aligned_gy.append(_shift2d(gy, dx, dy))
                aligned_lab.append(_shift2d(labs[vis], dx, dy))
                masks.append(_fg_mask(labs[vis], bg, CORNER_KEEP[vis], min_area=55).astype(np.float32))

            mask_union = np.mean(masks, axis=0) >= 0.5
            mask_ero = cv2.erode(mask_union.astype(np.uint8), kernel).astype(bool)
            mask_dil = cv2.dilate(mask_union.astype(np.uint8), kernel).astype(bool)
            if mask_ero.sum() < 40:
                mask_ero = mask_union

            T_gray = np.median(np.stack(aligned_gray), axis=0)
            T_gx = np.median(np.stack(aligned_gx), axis=0) * mask_dil
            T_gy = np.median(np.stack(aligned_gy), axis=0) * mask_dil
            L50 = float(np.median([float(np.median(lab[mask_ero, 0])) for lab in aligned_lab]))
            templates[sym] = PieceTemplate(
                sym=sym,
                gray_norm=_zero_mean_unit_var(T_gray, mask_ero),
                gx=T_gx, gy=T_gy,
                grad_norm=float(np.sqrt(np.sum((T_gx ** 2 + T_gy ** 2)[mask_dil])) + 1e-6),
                mask=mask_union, mask_ero=mask_ero, mask_dil=mask_dil,
                L50=L50,
            )
        return templates

    def _self_check(self, labs, grays, orientation) -> float:
        """Classify every start tile with the fresh templates; mismatch rate."""
        bad = 0
        total = 0
        for vis in range(64):
            fen = vis if orientation == "w" else 63 - vis
            expected = START_SYMBOLS.get(fen)
            if expected is None:
                continue
            total += 1
            pred = self._score_tile(labs[vis], grays[vis], vis)
            if pred.label != expected:
                bad += 1
        return bad / max(total, 1)

    # -- per-frame classification ------------------------------------------------

    def classify(self, frame: TileFrame) -> BoardObservation:
        """Classify dirty tiles; reuse cached predictions for clean ones."""
        if self._cache_tiles is None:
            self._cache_tiles = frame.tiles_visual.copy()
            self._cache = {}
        tiles = frame.tiles_visual

        predictions: list[Optional[SquarePrediction]] = [None] * 64
        modal_files: set[int] = set()
        for idx in range(64):
            if not frame.dirty[idx] and idx in self._cache:
                predictions[idx] = self._cache[idx]
                continue
            tile = tiles[idx]
            r, c = divmod(idx, 8)
            parity_bg = self.e_light if (r + c) % 2 == 0 else self.e_dark
            pred = self._score_tile(
                _bgr_to_lab(tile), _bgr_to_gray(tile), idx, parity_bg=parity_bg)
            if pred.modal_like:
                modal_files.add(c)
            predictions[idx] = pred
            self._cache[idx] = pred
        self._cache_tiles = tiles.copy()

        labels = [p.label for p in predictions]
        unknown = sum(1 for p in predictions if p.label == "?")
        return BoardObservation(
            ts=frame.ts, labels_visual=labels, predictions=predictions,
            orientation=self.orientation, max_mad=frame.max_mad,
            modal_files=modal_files, unknown_count=unknown,
        )

    def infer_turn_from_highlight(self, frame: TileFrame,
                                  obs: BoardObservation) -> Optional[str]:
        """Infer whose turn it is from chess.com / Lichess last-move square tint.

        Compares each tile's 4px perimeter ring Lab color against cached empty
        light/dark references. When 1-2 occupied squares of a single color plus
        at least 1 empty square share a strong highlight delta-E, that color just
        moved — so the opposite color is to move. Returns 'w', 'b', or None.
        """
        if self.e_light is None or self.e_dark is None or obs.modal_files:
            return None
        ref_l = np.median(self.e_light.reshape(-1, 3), axis=0)
        ref_d = np.median(self.e_dark.reshape(-1, 3), axis=0)
        edge2 = np.zeros((TILE, TILE), dtype=bool)
        edge2[:2, :] = edge2[-2:, :] = edge2[:, :2] = edge2[:, -2:] = True
        des = np.empty(64, dtype=np.float32)
        a_vals = np.empty(64, dtype=np.float32)
        for idx in range(64):
            r, c = divmod(idx, 8)
            lab = _bgr_to_lab(frame.tiles_visual[idx])
            ring = lab[edge2 & CORNER_KEEP[idx]]
            if not ring.size:
                des[idx] = 0.0
                a_vals[idx] = 128.0
                continue
            med = np.median(ring, axis=0)
            ref = ref_l if (r + c) % 2 == 0 else ref_d
            des[idx] = float(np.linalg.norm(med - ref))
            a_vals[idx] = float(med[1])

        base_de = float(np.median(des))
        thr = max(14.0, base_de + 10.0)
        # Exclude bright crimson red check halos (Lab a* > 160) from move-highlight candidates
        hi = [i for i in range(64) if des[i] >= thr and a_vals[i] < 160.0]
        if not (2 <= len(hi) <= 4):
            return None
        hi.sort(key=lambda i: float(des[i]), reverse=True)
        top_hi = hi[:4]
        occ = [i for i in top_hi if obs.labels_visual[i] not in (".", "?")]
        empty = [i for i in top_hi if obs.labels_visual[i] == "."]
        if not (1 <= len(occ) <= 2) or len(empty) < 1:
            return None
        colors = {"w" if obs.labels_visual[i].isupper() else "b" for i in occ}
        if len(colors) != 1:
            return None
        mover = next(iter(colors))
        return "b" if mover == "w" else "w"

    def _score_tile(self, lab: np.ndarray, gray: np.ndarray, idx: int,
                    parity_bg: Optional[np.ndarray] = None) -> SquarePrediction:
        if not self.templates:
            return SquarePrediction("?", 0.0, 0.0, ())
        keep = CORNER_KEEP[idx]

        # 1. Self-perimeter background (theme/tint invariant)
        ring = _ring_pixels(lab, keep)
        bg_lab = np.median(ring, axis=0) if ring.size else np.array([128.0, 128.0, 128.0])
        bg_mad = float(np.median(np.abs(ring - bg_lab))) if ring.size else 0.0

        # 2. Promotion-popup modal detection (neutral bright white popup card only —
        #    never chess.com yellow/green/blue last-move highlights)
        is_modal = False
        if parity_bg is not None:
            ref = np.median(parity_bg.reshape(-1, 3), axis=0)
            is_neutral_white = (
                bg_lab[0] > 232.0
                and abs(bg_lab[1] - 128.0) < 12.0
                and abs(bg_lab[2] - 128.0) < 12.0
            )
            if is_neutral_white and np.linalg.norm(bg_lab - ref) > MODAL_DE and bg_mad < MODAL_MAD:
                is_modal = True

        # 3. Foreground mask + empty gate
        fg = _fg_mask(lab, bg_lab, keep)
        fg_ratio = float(fg.sum()) / float(keep.sum())
        gx, gy = _sobel(gray)
        edge_energy = float(np.mean(np.sqrt(gx * gx + gy * gy)[INNER]))

        if is_modal and fg_ratio < EMPTY_MAX_FG:
            # promotion-popup card covers this tile: nothing readable yet
            return SquarePrediction("?", 0.0, 0.0, (), modal_like=True)
        if fg_ratio < EMPTY_MAX_FG and edge_energy < EMPTY_MAX_EDGE:
            return SquarePrediction(".", 0.99, 0.99, ((".", 0.99),), modal_like=is_modal)

        # 4. Score all templates over +/-1px shifts
        scores = self._score_templates(gray, gx, gy, lab, fg, bg_lab)
        scores.sort(key=lambda t: t[1], reverse=True)
        (p1, s1), (_, s2) = scores[0], scores[1]
        margin = s1 - s2
        # Empty squares with chess.com legal-move dots have fg ~0.13, edge ~12, s1 ~0.19
        # whereas even the smallest real piece (pawn) has fg >= 0.30, edge >= 55, s1 >= 0.70.
        if not is_modal and s1 < 0.35 and fg_ratio < 0.22 and edge_energy < 32.0:
            return SquarePrediction(".", 0.95, 0.95, ((".", 0.95),), modal_like=False)
        label = p1 if (s1 >= MIN_SCORE and margin >= MIN_MARGIN) else "?"
        top3 = tuple((sym, round(sc, 3)) for sym, sc in scores[:3])
        return SquarePrediction(label, s1, margin, top3, modal_like=is_modal)

    def _score_templates(self, gray, gx, gy, lab, fg, bg_lab) -> list[tuple[str, float]]:
        L_plane = lab[:, :, 0]
        best: dict[str, float] = {}

        def eval_shift(dx: int, dy: int) -> None:
            g_s = gray if dx == 0 and dy == 0 else _shift2d(gray, dx, dy)
            gx_s = gx if dx == 0 and dy == 0 else _shift2d(gx, dx, dy)
            gy_s = gy if dx == 0 and dy == 0 else _shift2d(gy, dx, dy)
            m_s = fg if dx == 0 and dy == 0 else _shift2d_bool(fg, dx, dy)
            L_s = L_plane if dx == 0 and dy == 0 else _shift2d(L_plane, dx, dy)
            grad_sq = gx_s * gx_s + gy_s * gy_s
            L_mean_tile = float(L_s.mean())
            for sym, T in self.templates.items():
                md = T.mask_dil
                me = T.mask_ero
                g_norm = float(math.sqrt(float(grad_sq[md].sum())) + 1e-6)
                s_grad = float((gx_s[md] * T.gx[md] + gy_s[md] * T.gy[md]).sum() /
                               (g_norm * T.grad_norm))
                vals = g_s[me]
                if vals.size:
                    s_zncc = float(np.dot((vals - float(vals.mean())) / (float(vals.std()) + 1e-6),
                                          T.gray_norm[me]) / (vals.size + 1e-6))
                    L50_t = float(L_s[me].mean())
                else:
                    s_zncc = 0.0
                    L50_t = L_mean_tile
                inter = int(np.logical_and(m_s, T.mask).sum())
                union = int(np.logical_or(m_s, T.mask).sum()) + 1
                s_iou = inter / union
                s_color = math.exp(-((L50_t - T.L50) / COLOR_SIGMA_L) ** 2)
                composite = (W_GRAD * max(s_grad, 0.0) + W_ZNCC * max(s_zncc, 0.0) +
                             W_IOU * s_iou + W_COLOR * s_color)
                if composite > best.get(sym, -1.0):
                    best[sym] = composite

        eval_shift(0, 0)
        if len(best) >= 2:
            top2 = sorted(best.values(), reverse=True)[:2]
            if top2[0] >= 0.72 and (top2[0] - top2[1]) >= 0.08:
                return list(best.items())

        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                if dx == 0 and dy == 0:
                    continue
                eval_shift(dx, dy)
        return list(best.items())


def _best_shift(gx, gy, ref_gx, ref_gy, max_shift: int = 2) -> tuple[int, int]:
    """Find (dx, dy) aligning (gx, gy) to the reference by masked dot product."""
    best, best_d = (0, 0), -1.0
    ref_norm = float(np.sqrt(np.sum(ref_gx ** 2 + ref_gy ** 2)) + 1e-6)
    for dy in range(-max_shift, max_shift + 1):
        for dx in range(-max_shift, max_shift + 1):
            gxs = _shift2d(gx, dx, dy)
            gys = _shift2d(gy, dx, dy)
            n = float(np.sqrt(np.sum(gxs ** 2 + gys ** 2)) + 1e-6)
            dot = float(np.sum(gxs * ref_gx + gys * ref_gy) / (n * ref_norm))
            if dot > best_d:
                best, best_d = (dx, dy), dot
    return best


# --------------------------------------------------------------------------- #
# board auto-location (zero-step calibration inside a window client rect)
# --------------------------------------------------------------------------- #

def grid_lock_rect(gray: np.ndarray, x: int, y: int, size: int) -> float:
    """2D directional grid-lock: min over axes of (internal-line / mid-line gradient).

    Uses |gx| for vertical grid lines and |gy| for horizontal grid lines so
    pieces sitting inside squares pollute the score far less than isotropic mag.
    """
    h, w = gray.shape
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(w, x + size), min(h, y + size)
    if x1 - x0 < 32 or y1 - y0 < 32:
        return 0.0
    sub = gray[y0:y1, x0:x1]
    gx, gy = _sobel(sub)
    ax = np.abs(gx)
    ay = np.abs(gy)
    sx = sy = 0.0
    px = ax.mean(axis=0)
    sw = (x1 - x0) / 8.0
    lines_x = [int(round(k * sw)) for k in range(1, 8)]
    mids_x = [int(round((k + 0.5) * sw)) for k in range(8)]
    if len(px) > max(mids_x):
        sx = float(px[lines_x].mean()) / (float(px[mids_x].mean()) + 1e-6)
    py = ay.mean(axis=1)
    sh = (y1 - y0) / 8.0
    lines_y = [int(round(k * sh)) for k in range(1, 8)]
    mids_y = [int(round((k + 0.5) * sh)) for k in range(8)]
    if len(py) > max(mids_y):
        sy = float(py[lines_y].mean()) / (float(py[mids_y].mean()) + 1e-6)
    return min(sx, sy)


@dataclass
class AutoLocateResult:
    ok: bool
    rect: Optional[tuple]      # (screen_x, screen_y, size)
    grid_lock: float
    inliers: int
    parity_de: float
    reason: str

def _saddle_response(gray: np.ndarray) -> np.ndarray:
    """Checkerboard saddle response S = Q_TL + Q_BR - Q_TR - Q_BL per radius,
    computed with integral-image quadrant sums (O(1) per pixel)."""
    ii = cv2.integral(gray)
    h, w = gray.shape
    Y, X = np.meshgrid(np.arange(h), np.arange(w), indexing="ij")

    def q(dx0: int, dy0: int, dx1: int, dy1: int) -> np.ndarray:
        Xa = np.clip(X + dx0, 0, w); Xb = np.clip(X + dx1, 0, w)
        Ya = np.clip(Y + dy0, 0, h); Yb = np.clip(Y + dy1, 0, h)
        return (ii[Yb, Xb] - ii[Ya, Xb] - ii[Yb, Xa] + ii[Ya, Xa]).astype(np.float32)

    resp = np.zeros(gray.shape, dtype=np.float32)
    for r in (4, 7):
        tl = q(-r, -r, 0, 0)
        tr = q(0, -r, r, 0)
        bl = q(-r, 0, 0, r)
        br = q(0, 0, r, r)
        resp = np.maximum(resp, np.abs(tl + br - tr - bl) / float(r * r))
    return resp


def count_lattice_inliers(peaks: np.ndarray, gx: np.ndarray, gy: np.ndarray,
                          tol: float = 3.0) -> int:
    """Count the 7x7 lattice vertices that have a saddle peak within tol."""
    n = 0
    for x in gx:
        for y in gy:
            if np.any((np.abs(peaks[:, 0] - x) <= tol) & (np.abs(peaks[:, 1] - y) <= tol)):
                n += 1
    return n


def check_checkerboard_parity_lab(bgr: np.ndarray) -> tuple[float, float]:
    """(delta-E between even/odd square rings, intra-parity L* IQR)."""
    h, w = bgr.shape[:2]
    sq = min(h, w) // 8
    if sq < 8:
        return 0.0, 999.0
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    evens: list = []
    odds: list = []
    ring = np.zeros((sq, sq), bool)
    ring[:4, :] = ring[-4:, :] = ring[:, :4] = ring[:, -4:] = True
    for r in range(8):
        for c in range(8):
            y0, x0 = r * sq, c * sq
            tile = lab[y0:y0 + sq, x0:x0 + sq]
            med = np.median(tile[ring], axis=0)
            (evens if (r + c) % 2 == 0 else odds).append(med)
    if not evens or not odds:
        return 0.0, 999.0
    de = float(np.linalg.norm(np.mean(evens, axis=0) - np.mean(odds, axis=0)))
    iqr = max(
        float(np.percentile([m[0] for m in evens], 75) - np.percentile([m[0] for m in evens], 25)),
        float(np.percentile([m[0] for m in odds], 75) - np.percentile([m[0] for m in odds], 25)),
    )
    return de, iqr


def refine_rect_sobel(gray: np.ndarray, x0: int, y0: int, size: int,
                      pad: int = 8) -> tuple[int, int, int, float]:
    H, W = gray.shape
    max_dsize = 14
    margin = pad + 2
    rx0 = max(0, x0 - margin)
    ry0 = max(0, y0 - margin)
    rx1 = min(W, x0 + size + margin + max_dsize + 2)
    ry1 = min(H, y0 + size + margin + max_dsize + 2)
    if rx1 - rx0 < 320 or ry1 - ry0 < 320:
        return x0, y0, size, grid_lock_rect(gray, x0, y0, size)
    gx, gy = _sobel(gray[ry0:ry1, rx0:rx1])
    ax = np.abs(gx)
    ay = np.abs(gy)
    col_ps = np.vstack([np.zeros((1, ax.shape[1]), dtype=np.float32),
                        np.cumsum(ax, axis=0, dtype=np.float32)])
    row_ps = np.hstack([np.zeros((ay.shape[0], 1), dtype=np.float32),
                        np.cumsum(ay, axis=1, dtype=np.float32)])

    def _search(cx0: int, cy0: int, dxs, dys, sizes) -> tuple[int, int, int, float]:
        best_local = (cx0, cy0, size, -1.0)
        for ns in sizes:
            if ns < 320:
                continue
            s = ns / 8.0
            lines = [int(round(k * s)) for k in range(1, 8)]
            mids = [int(round((k + 0.5) * s)) for k in range(8)]
            if max(mids) >= ns:
                continue
            for dy in dys:
                cy = cy0 + dy
                if cy < 0 or cy + ns > H:
                    continue
                ly = cy - ry0
                if ly < 0 or ly + ns > ax.shape[0]:
                    continue
                for dx in dxs:
                    cx = cx0 + dx
                    if cx < 0 or cx + ns > W:
                        continue
                    lx = cx - rx0
                    if lx < 0 or lx + ns > ax.shape[1]:
                        continue
                    px = col_ps[ly + ns, lx:lx + ns] - col_ps[ly, lx:lx + ns]
                    py = row_ps[ly:ly + ns, lx + ns] - row_ps[ly:ly + ns, lx]
                    sx = float(px[lines].mean()) / (float(px[mids].mean()) + 1e-6)
                    sy = float(py[lines].mean()) / (float(py[mids].mean()) + 1e-6)
                    sc = min(sx, sy)
                    if sc > best_local[3]:
                        best_local = (cx, cy, ns, sc)
        return best_local

    # Coarse pass across ±14px board size bridges 16px full-res quantization from half-scale locator
    coarse_steps = range(-pad, pad + 1, 2)
    coarse_sizes = [size + ds for ds in range(-max_dsize, max_dsize + 1, 2)]
    bx, by, bsize, bscore = _search(x0, y0, coarse_steps, coarse_steps, coarse_sizes)
    if bscore < 0:
        return x0, y0, size, grid_lock_rect(gray, x0, y0, size)

    # Fine 1px pass around the coarse winner to lock exact outer border
    fine_steps = range(-2, 3)
    fine_sizes = [bsize + ds for ds in range(-2, 3)]
    fx, fy, fsize, fscore = _search(bx, by, fine_steps, fine_steps, fine_sizes)
    if fscore >= bscore:
        bx, by, bsize = fx, fy, fsize
    return bx, by, bsize, grid_lock_rect(gray, bx, by, bsize)


def auto_locate_board(client_bgr: np.ndarray,
                      client_origin: tuple) -> AutoLocateResult:
    """Find the 8x8 board inside a window client rect (physical px).

    Half-scale saddle-point comb search -> 49-junction inlier check ->
    full-res Sobel refinement -> checkerboard Lab parity gate.
    """
    H, W = client_bgr.shape[:2]
    if min(H, W) < 340:
        return AutoLocateResult(False, None, 0.0, 0, 0.0, "cropped")

    scale = 0.5 if max(H, W) > 700 else 1.0
    gray_full = cv2.cvtColor(client_bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
    gray = (cv2.resize(gray_full, None, fx=scale, fy=scale,
                       interpolation=cv2.INTER_AREA)
            if scale != 1.0 else gray_full)
    h, w = gray.shape

    resp = _saddle_response(gray)
    dil = cv2.dilate(resp, np.ones((9, 9), np.uint8))
    thr = max(12.0, 0.20 * float(resp.max()))
    peaks_mask = (resp == dil) & (resp >= thr)
    ys, xs = np.nonzero(peaks_mask)
    if len(xs) < 25:
        return AutoLocateResult(False, None, 0.0, int(len(xs)), 0.0, "no_board")

    weights = resp[ys, xs]
    Hx = cv2.blur(np.bincount(xs, weights=weights, minlength=w).astype(np.float32)[None, :], (3, 1))[0]
    Hy = cv2.blur(np.bincount(ys, weights=weights, minlength=h).astype(np.float32)[None, :], (3, 1))[0]

    s_min = max(int(36 * scale), int(0.24 * min(w, h) / 8))
    s_max = int(0.98 * min(w, h) / 8)
    candidates = []
    for s in range(s_min, s_max + 1):
        span = 6 * s
        if span >= w - 2 * s or span >= h - 2 * s:
            continue
        cx = np.add.reduce([Hx[k * s: w - span + k * s] for k in range(7)])
        cy = np.add.reduce([Hy[k * s: h - span + k * s] for k in range(7)])
        ix, iy = int(np.argmax(cx)), int(np.argmax(cy))
        candidates.append((float(cx[ix] * cy[iy]), ix, iy, s))
    candidates.sort(key=lambda t: -t[0])

    peak_pts = np.stack([xs, ys], axis=1)
    best = None
    last_reason = "no_board"
    for _score, ix, iy, s in candidates[:16]:
        x0_s, y0_s = ix - s, iy - s
        if x0_s < -2 or y0_s < -2 or x0_s + 8 * s > w + 2 or y0_s + 8 * s > h + 2:
            continue
        gx = ix + np.arange(7) * s
        gy = iy + np.arange(7) * s
        inliers = count_lattice_inliers(peak_pts, gx, gy)
        if inliers < 20:
            last_reason = "low_inliers"
            continue
        x0 = int(round(x0_s / scale))
        y0 = int(round(y0_s / scale))
        size = int(round(8 * s / scale))
        if size < 320 or x0 + size > W or y0 + size > H:
            last_reason = "cropped"
            continue
        rx, ry, rsize, glock = refine_rect_sobel(gray_full, x0, y0, size)
        min_glock = 1.8 if inliers >= 28 else 2.6
        if glock < min_glock:
            last_reason = "low_lock"
            continue
        parity_de, iqr = check_checkerboard_parity_lab(
            client_bgr[ry:ry + rsize, rx:rx + rsize])
        min_de = 8.0 if inliers >= 38 else (10.0 if inliers >= 28 else 16.0)
        if parity_de < min_de or iqr > 26.0:
            last_reason = "low_contrast"
            continue
        rank_score = inliers * glock * math.sqrt(rsize)
        if best is None or rank_score > best[0]:
            best = (rank_score, rx, ry, rsize, glock, inliers, parity_de)

    if best is None:
        return AutoLocateResult(False, None, 0.0, int(len(xs)), 0.0, last_reason)
    _rs, rx, ry, rsize, glock, inliers, parity_de = best
    ox, oy = client_origin
    return AutoLocateResult(True, (ox + rx, oy + ry, rsize),
                            round(glock, 2), inliers, round(parity_de, 1), "ok")
