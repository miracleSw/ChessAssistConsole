Below is the end-to-end architecture, module contracts, algorithms, event model, latency budget, and concrete configuration table for a local Windows 11 screenshot-only chess board-to-FEN pipeline (`Python 3.12`, `OpenCV 5.x`, `mss`, `numpy`, `python-chess`).

---

## 1. End-to-End Architecture & Design Decisions

```text
mss (BGRA ROI)
  │
  ▼
BoardLocator ──(BoardRect, Orientation, GridHealth)──► BoardReader
                                                            │ (64 × 48×48 tiles + dirty_mask + max_mad)
                                                            ▼
                                                      PieceClassifier
                                                            │ (8×8 top-3 class probs + unknown_mask + modal_flag)
                                                            ▼
                                                      MoveDetector / StateMachine
                                                            │
                                                            ▼
                                                BoardEvent (MY_MOVE | OPPONENT_MOVE | ANIMATION_SETTLING | ...)
```

### 1.1 Calibration & Robust Tracking (`BoardLocator`)
- **One-time calibration**: User drags a box or clicks top-left & bottom-right corners on a frozen desktop capture, giving raw `(x0, y0, w, h)`.
  1. Validate squareness (`|w - h| / max(w, h) <= 0.03`).
  2. Snap outer borders to sub-pixel precision using 1D Sobel projections (`|Gx|`, `|Gy|`) within a `±12 px` collar around the user box and align to the 7 internal grid lines (`s = size / 8.0`).
  3. Record baseline empty-square Lab medians (`E_light_lab`, `E_dark_lab`) from the 32 empty starting squares (ranks 3–6).
- **Per-frame tracking (pure screenshot-only, zero Win32 hooks)**:
  1. **Fast path (< 1.5 ms, 99% of frames)**: Capture `calibrated_rect` padded by `±16 px`. Compute 1D edge profiles `Px = mean(|Gx|, axis=0)` and `Py = mean(|Gy|, axis=1)` over the board area. Evaluate:
     $$\text{grid\_lock\_score} = \frac{\text{mean}(P \text{ at } k \cdot s,\; k=1..7)}{\text{mean}(P \text{ at } (k - 0.5) \cdot s,\; k=1..8) + 10^{-6}}$$
     If `grid_lock_score >= 2.2` and 1D phase correlation against the ideal 7-spike comb has shift `max(|dx|, |dy|) <= 1.0 px`, lock holds.
  2. **Small window move (`1 < max(|dx|, |dy|) <= 16 px`)**: Shift `(x0, y0)` by `(dx, dy)` and re-check `grid_lock_score >= 2.2`.
  3. **Large window move, resize, or theme change (`BOARD_LOST` after 3 failed frames)**: Grab full monitor at `0.5×` scale (throttled to `4 Hz` while lost) and run a **7×7 internal saddle-point (X-junction) lattice detector**:
     - Convolve grayscale with a `15×15` checkerboard saddle kernel (`[[+1,-1],[-1,+1]]` quadrants, zero-mean) + non-maximum suppression (`r = 12 px`).
     - Fit an axis-aligned regular 7×7 grid `(x0, y0, s)` via RANSAC over candidate X-junctions (`s ∈ [32, 180]` px at full scale; minimum `25 / 49` inliers with residual `< 2.5 px`).
     - **Why this handles all 3 failure modes**: X-junctions occur at every 4-square corner regardless of piece occupancy (pieces occupy square interiors), color theme (polarity-agnostic via `|response|`), or window scale (`s` is solved by RANSAC).
  4. **Theme change detection**: If `>= 6` known-empty squares simultaneously shift by `ΔE76 > 12.0` from calibrated `E_light_lab / E_dark_lab` while maintaining alternating light/dark checkerboard parity, update `E_light_lab / E_dark_lab` and flag `theme_changed = True` (background-invariant gradient matching keeps working immediately; templates refresh on next game start).
  5. **Board flip detection (Playing Black)**:
     - **At game start**: Compare median foreground luminance `L*` of visual rows `6–7` (bottom) vs rows `0–1` (top). Across standard piece sets, `L*_white - L*_black >= 18.0`; `WHITE_BOTTOM` iff `L_bottom > L_top`, else `BLACK_BOTTOM`.
     - **Mid-game flip**: If `>= 85%` of occupied squares satisfy `curr[7 - r][7 - c] == prev[r][c]` (with `>= 6` pieces on board) across a settled transition, toggle `Orientation` and emit `BOARD_FLIPPED` instead of a move.

### 1.2 Square Mapping (`BoardReader`) — Method Selection
| Method | Verdict | Reason |
|---|---|---|
| **Color-grid sampling** | **Reject** | Breaks on last-move yellow/green tints, check red halos, premove highlights, arrows, and wide pieces covering >60% of a tile. |
| **Per-frame Hough line detection** | **Reject** | ~8–15 ms/frame; false lines from piece strokes (rooks/queens), coordinate text, and UI chrome; ±1–3 px frame-to-frame jitter degrades correlation scores. |
| **Full-board template matching** | **Reject** | Breaks immediately on window resize, theme change, or piece movement. |
| **Recommended: Float-grid affine slicing locked by 7×7 saddle-point verification** | **Use** | Sub-pixel deterministic geometry (`< 1.5 ms`), zero frame-to-frame jitter, completely invariant to highlights and themes. |

**Exact mapping per square `(row, col) ∈ [0..7]²`**:
1. `s = rect.size / 8.0`.
2. Raw bounds: `x1 = rect.x + col * s`, `x2 = rect.x + (col + 1) * s` (same for `y` with `row`).
3. **Inner crop (`10%` per side)**: Slice `[round(y1 + 0.10*s) : round(y2 - 0.10*s), round(x1 + 0.10*s) : round(x2 - 0.10*s)]`. This eliminates square-border anti-aliasing bleed.
4. Resize to canonical **`48×48`** (`cv2.INTER_AREA` if `0.8*s > 48`, else `cv2.INTER_LINEAR`).
5. **Corner coordinate mask**: On edge ranks/files (`row == 7` or `col == 0` or `col == 7`), zero out the four `9×9` corner triangles in matching masks so embedded `a–h` / `1–8` labels never pollute foreground or gradient energy.

---

## 2. Module Contracts (Python 3.12 Type Signatures)

```python
from dataclasses import dataclass
from enum import Enum, auto
from typing import Literal, Optional
import numpy as np
import numpy.typing as npt

BGRImage = npt.NDArray[np.uint8]    # shape (H, W, 3), BGR
TileBatch = npt.NDArray[np.uint8]   # shape (64, 48, 48, 3), row-major visual order 0..63
BoolMask64 = npt.NDArray[np.bool_]  # shape (64,)
PieceSymbol = Literal[
    "P", "N", "B", "R", "Q", "K",
    "p", "n", "b", "r", "q", "k",
    ".", "?"   # "." = EMPTY, "?" = UNKNOWN / OCCLUDED
]

class Orientation(Enum):
    WHITE_BOTTOM = auto()
    BLACK_BOTTOM = auto()

class EventType(Enum):
    NEW_GAME = auto()
    MY_MOVE = auto()
    OPPONENT_MOVE = auto()
    ANIMATION_SETTLING = auto()
    PROMOTION_PENDING = auto()
    BOARD_FLIPPED = auto()
    BOARD_OCCLUDED = auto()
    BOARD_LOST = auto()
    RECOVERED = auto()

@dataclass(frozen=True, slots=True)
class BoardRect:
    x: int
    y: int
    size: int              # enforced square (w == h)
    monitor_idx: int
    grid_lock_score: float

@dataclass(frozen=True, slots=True)
class CalibrationProfile:
    rect: BoardRect
    light_sq_lab: tuple[float, float, float]
    dark_sq_lab: tuple[float, float, float]
    orientation: Orientation

@dataclass(frozen=True, slots=True)
class TileFrame:
    timestamp_ms: float
    tiles_bgr: TileBatch             # (64, 48, 48, 3)
    dirty_mask: BoolMask64           # True where tile MAD vs prev >= 2.0
    tile_mads: npt.NDArray[np.float32]  # (64,)
    max_mad: float
    orientation: Orientation

@dataclass(frozen=True, slots=True)
class SquarePrediction:
    visual_idx: int                  # row * 8 + col
    algebraic: str                   # e.g. "e4"
    best_label: PieceSymbol
    best_score: float                # [0.0, 1.0]
    margin: float                    # best_score - second_score
    top3: tuple[tuple[PieceSymbol, float], ...]
    border_lab: tuple[float, float, float]  # outer 4px ring median Lab
    is_modal_like: bool              # True if abnormal uniform modal background

@dataclass(frozen=True, slots=True)
class BoardObservation:
    timestamp_ms: float
    squares: dict[str, PieceSymbol]          # "a1".."h8" -> best_label
    predictions: dict[str, SquarePrediction] # "a1".."h8" -> full detail
    unknown_squares: frozenset[str]
    promotion_modal_file: Optional[str]      # "a".."h" if popup detected, else None
    max_mad: float
    orientation: Orientation

@dataclass(frozen=True, slots=True)
class DetectedMove:
    uci: str                         # e.g. "e2e4", "e7e8q", "e1g1"
    from_sq: str
    to_sq: str
    promotion: Optional[Literal["q", "r", "b", "n"]]
    moved_color: Literal["w", "b"]
    is_castling: bool
    is_en_passant: bool

@dataclass(frozen=True, slots=True)
class BoardEvent:
    event_type: EventType
    timestamp_ms: float
    fen: Optional[str] = None
    move: Optional[DetectedMove] = None
    orientation: Optional[Orientation] = None
    pipeline_latency_ms: float = 0.0
    reason: str = ""
```

### Interface Contracts

```python
class BoardLocator:
    def calibrate_from_selection(
        self, full_screen_bgr: BGRImage, raw_bbox: tuple[int, int, int, int], monitor_idx: int
    ) -> CalibrationProfile: ...

    def grab_and_locate(self) -> tuple[Optional[BGRImage], Optional[BoardRect], bool]:
        """Captures padded ROI via mss. Returns (board_crop_bgr, rect, theme_changed).
        Returns (None, None, False) if grid lock lost for >= 3 consecutive frames."""

    def relocalize_full_monitor(self, full_screen_bgr: BGRImage) -> Optional[BoardRect]:
        """7x7 saddle-point RANSAC lattice recovery (scale- & theme-invariant)."""

class BoardReader:
    def extract_tiles(
        self, board_bgr: BGRImage, orientation: Orientation, timestamp_ms: float
    ) -> TileFrame:
        """Slices 64 tiles with 10% inner crop, resizes to 48x48, computes dirty_mask & MAD."""

    @staticmethod
    def visual_to_algebraic(row: int, col: int, orientation: Orientation) -> str: ...

class PieceClassifier:
    def bootstrap_from_start_position(
        self, tile_frame: TileFrame
    ) -> Orientation:
        """Detects orientation from top/bottom piece luminance, builds 12 background-invariant
        piece prototypes + empty light/dark references. Zero external sprites required."""

    def classify_frame(self, tile_frame: TileFrame) -> BoardObservation:
        """Classifies only dirty tiles (reuses cached predictions for static tiles),
        detects promotion modal overlays, and outputs BoardObservation."""

    def reset_cache(self) -> None: ...

class MoveDetector:
    def sync_start_position(self, orientation: Orientation) -> BoardEvent:
        """Initializes standard chess starting state and player_color."""

    def sync_midgame_position(self, obs: BoardObservation) -> None:
        """Attaches mid-game; resolves side_to_move on the first observed legal move."""

    def update(self, obs: BoardObservation) -> list[BoardEvent]:
        """Runs settle state machine, temporal voting, legal-move disambiguation,
        castling/EP/promotion diffing, and FEN assembly. May emit 0, 1, or 2 events (premove burst)."""
```

---

## 3. Piece Classification Without External Assets (`PieceClassifier`)

### Why Naive Template Matching Fails & How This Solves It
A piece captured on a **light square** at start (e.g., White Queen on `d1`) later moves to a **dark square** or a **highlighted last-move yellow/green square**. Raw BGR/grayscale template matching over the whole `48×48` tile fails because ~45% of pixels are background.

**Solution**:
1. **Per-tile self-perimeter background estimation**: Estimate every tile's own local background `bg_lab` from the median of its outer `4 px` ring (`[0..3]` and `[44..47]` rows/cols, excluding edge-coordinate corners). This is **100% invariant to square parity, last-move tints, premove tints, and check halos**.
2. **4-component background-invariant scoring**:
   - **`S_grad` (0.45)**: Masked cosine similarity of Sobel `(Gx, Gy)` over the template's 1px-dilated silhouette `M_dil`. Captures shape + internal strokes; invariant to flat background recoloring.
   - **`S_zncc` (0.25)**: Zero-mean normalized cross-correlation of grayscale luminance strictly inside the 1px-eroded interior mask `M_ero` (zero background bleed).
   - **`S_iou` (0.15)**: Silhouette IoU between the tile's self-perimeter foreground mask `M_tile` and `M_p`. Prevents a Pawn from scoring high inside a Queen's mask.
   - **`S_color` (0.15)**: Gaussian similarity of median interior `L*` (`σ = 25.0`), guaranteeing clean White vs. Black separation even for identical-shape silhouettes (`Q` vs `q`).

### Pseudocode: Start-Position Bootstrap & Per-Frame Classification

```python
# === 1. BOOTSTRAP AT GAME START (STANDARD 32-PIECE POSITION) ===
def bootstrap_from_start_position(tile_frame: TileFrame) -> Orientation:
    tiles_lab = [bgr_to_lab(t) for t in tile_frame.tiles_bgr]   # (64, 48, 48, 3) float32
    tiles_gray = [bgr_to_gray(t) for t in tile_frame.tiles_bgr] # (64, 48, 48) float32

    # 1a. Build empty-square pixel-wise median references from rows 2..5 (indices 16..47)
    empty_light = [tiles_lab[r*8 + c] for r in range(2, 6) for c in range(8) if (r + c) % 2 == 0]
    empty_dark  = [tiles_lab[r*8 + c] for r in range(2, 6) for c in range(8) if (r + c) % 2 == 1]
    E_light_lab = np.median(empty_light, axis=0)   # (48, 48, 3)
    E_dark_lab  = np.median(empty_dark,  axis=0)   # (48, 48, 3)

    # 1b. Determine board orientation (WHITE_BOTTOM vs BLACK_BOTTOM)
    def mean_fg_L(rows):
        vals = []
        for r in rows:
            for c in range(8):
                bg = E_light_lab if (r + c) % 2 == 0 else E_dark_lab
                dE = np.linalg.norm(tiles_lab[r*8 + c] - bg, axis=2)
                fg = (dE > 14.0) & CORNER_KEEP_MASK[r, c]
                if fg.sum() > 40:
                    vals.append(np.median(tiles_lab[r*8 + c][fg, 0]))
        return float(np.median(vals))

    orientation = (
        Orientation.WHITE_BOTTOM if mean_fg_L([6, 7]) > mean_fg_L([0, 1])
        else Orientation.BLACK_BOTTOM
    )

    # 1c. Group starting tiles by known piece symbol (12 classes)
    START_MAP = standard_start_squares()  # {"a1": "R", "b1": "N", ..., "h8": "r"}
    buckets = {sym: [] for sym in "PNBRQKpnbrqk"}

    for r in range(8):
        for c in range(8):
            alg = visual_to_algebraic(r, c, orientation)
            if alg not in START_MAP:
                continue
            sym = START_MAP[alg]
            idx = r * 8 + c
            bg = E_light_lab if (r + c) % 2 == 0 else E_dark_lab
            dE = np.linalg.norm(tiles_lab[idx] - bg, axis=2)
            mask = morph_close_and_denoise((dE > 14.0) & CORNER_KEEP_MASK[r, c], min_area=55)
            gx, gy = sobel_xy(tiles_gray[idx], ksize=3)
            buckets[sym].append((tiles_gray[idx], tiles_lab[idx], gx, gy, mask))

    # 1d. Merge multi-instance pieces (P:8, R/N/B:2, Q/K:1) with ±2px sub-alignment
    templates = {}
    for sym, samples in buckets.items():
        ref_gx, ref_gy = samples[0][2], samples[0][3]
        aligned = [samples[0]]
        for s in samples[1:]:
            dx, dy = best_shift_by_grad_corr(s[2], s[3], ref_gx, ref_gy, max_shift=2)
            aligned.append(shift_sample(s, dx, dy))

        mask_union = (np.mean([s[4] for s in aligned], axis=0) >= 0.5)
        mask_ero   = cv2.erode(mask_union.astype(np.uint8), KERNEL_3x3, iterations=1).astype(bool)
        mask_dil   = cv2.dilate(mask_union.astype(np.uint8), KERNEL_3x3, iterations=1).astype(bool)
        if mask_ero.sum() < 40:
            mask_ero = mask_union

        T_gray = np.median([s[0] for s in aligned], axis=0)
        T_gx   = np.median([s[2] for s in aligned], axis=0)
        T_gy   = np.median([s[3] for s in aligned], axis=0)
        T_L50  = float(np.median([np.median(s[1][mask_ero, 0]) for s in aligned]))

        templates[sym] = PieceTemplate(
            gray_norm=zero_mean_unit_var(T_gray, mask_ero),
            gx=T_gx * mask_dil,
            gy=T_gy * mask_dil,
            grad_norm=float(np.sqrt(np.sum((T_gx**2 + T_gy**2)[mask_dil])) + 1e-6),
            mask=mask_union,
            mask_ero=mask_ero,
            mask_dil=mask_dil,
            L50=T_L50,
        )

    return orientation


# === 2. PER-FRAME SQUARE CLASSIFICATION ===
def classify_tile(tile_bgr: BGRImage, r: int, c: int, templates, E_expected_lab) -> SquarePrediction:
    lab  = bgr_to_lab(tile_bgr)
    gray = bgr_to_gray(tile_bgr)
    keep = CORNER_KEEP_MASK[r, c]

    # 2a. Self-perimeter background estimation (highlight- & tint-invariant)
    ring_pixels = lab[PERIMETER_RING_MASK & keep]           # outer 4px ring
    bg_lab = np.median(ring_pixels, axis=0)                 # (3,)
    bg_mad = float(np.median(np.abs(ring_pixels - bg_lab)))

    # Detect promotion modal card: uniform bright/dark card deviating sharply from board theme
    is_modal_like = (np.linalg.norm(bg_lab - E_expected_lab) > 22.0) and (bg_mad < 4.0)

    # 2b. Fast Empty / Legal-Move-Dot Gate
    dE_self = np.linalg.norm(lab - bg_lab, axis=2)
    M_tile  = morph_close_and_denoise((dE_self > 14.0) & keep, min_area=40)
    fg_ratio = float(M_tile.sum()) / float(keep.sum())
    gx, gy = sobel_xy(gray, ksize=3)
    edge_energy = float(np.mean(np.hypot(gx, gy)[INNER_76_MASK]))

    if (fg_ratio < 0.08 and edge_energy < 6.0) or is_centered_move_dot(M_tile, fg_ratio):
        return SquarePrediction(..., best_label=".", best_score=0.99, margin=0.99,
                                top3=((".", 0.99),), border_lab=tuple(bg_lab),
                                is_modal_like=is_modal_like)

    # 2c. Score all 12 piece prototypes across ±1px shift tolerance
    scores = []
    for sym, T in templates.items():
        best_sym_score = -1.0
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                g_s  = shift2d(gray, dx, dy)
                gx_s = shift2d(gx, dx, dy)
                gy_s = shift2d(gy, dx, dy)
                m_s  = shift2d_bool(M_tile, dx, dy)
                L_s  = shift2d(lab[:, :, 0], dx, dy)

                # 1) Masked Gradient Cosine Similarity
                g_norm = np.sqrt(np.sum((gx_s**2 + gy_s**2)[T.mask_dil])) + 1e-6
                S_grad = float(np.sum((gx_s * T.gx + gy_s * T.gy)[T.mask_dil]) / (g_norm * T.grad_norm))

                # 2) Masked Interior ZNCC
                g_vec  = zero_mean_unit_var(g_s, T.mask_ero)
                S_zncc = float(np.sum(g_vec[T.mask_ero] * T.gray_norm[T.mask_ero]) / (T.mask_ero.sum() + 1e-6))

                # 3) Silhouette IoU
                inter = np.logical_and(m_s, T.mask).sum()
                union = np.logical_or(m_s, T.mask).sum() + 1e-6
                S_iou = float(inter / union)

                # 4) Interior Luminance Polarity
                L50_tile = float(np.median(L_s[T.mask_ero]))
                S_color  = float(np.exp(-((L50_tile - T.L50) / 25.0) ** 2))

                composite = 0.45 * max(S_grad, 0.0) + 0.25 * max(S_zncc, 0.0) + 0.15 * S_iou + 0.15 * S_color
                if composite > best_sym_score:
                    best_sym_score = composite

        scores.append((sym, best_sym_score))

    scores.sort(key=lambda x: x[1], reverse=True)
    p1, s1 = scores[0]
    _,  s2 = scores[1]
    margin = s1 - s2

    # 2d. Reject blurry / mid-drag / occluded tiles as "?"
    label = p1 if (s1 >= 0.62 and margin >= 0.05) else "?"
    return SquarePrediction(..., best_label=label, best_score=s1, margin=margin,
                            top3=tuple(scores[:3]), border_lab=tuple(bg_lab),
                            is_modal_like=is_modal_like)
```

### Handling Special Visual Cases
- **Motion blur / animation frames**: Dirty tiles with `max_mad >= 2.5` keep the state machine in `ANIMATING` so smeared frames never trigger classification commits.
- **Captured-piece squares**: Self-perimeter `bg_lab` absorbs capture/last-move square tinting; `from` becomes `"."` and `to` matches the capturing piece directly.
- **Promotion popup overlay**: Detected when a pawn leaves rank 7 (White) or rank 2 (Black) on file `f` **AND** `>= 2` vertically adjacent squares on file `f` starting from rank 8/1 have `is_modal_like == True` or `best_label == "?"`. State machine enters `PROMOTION_PENDING`, suppresses move emission until the modal closes (the 3 covered non-promotion squares return to their prior pieces and the promotion square settles on `{Q,R,B,N}` / `{q,r,b,n}`), and then commits `(from, to, promo)`.
- **Misclassification fallback (2 layers)**:
  1. **Temporal consistency voting**: Maintain a 3-frame ring buffer of settled observations. Fast-commit after `2` consecutive identical frames if every changed square has `best_score >= 0.76` and `margin >= 0.10`; otherwise require `2/3` majority vote over `3` frames.
  2. **Legal-move constrained disambiguation**: If raw top-1 labels fail to match a legal move from `prev_board` (e.g., `B` vs `P` or `Q` vs `K` swap), evaluate every legal move `m` from `prev_board` against `obs.predictions[sq].top3` on all changed squares. Accept the unique legal move where every destination square appears in `top3` with `score >= 0.54` and total score beats the runner-up legal move by `>= 0.08`.

---

## 4. FEN Assembly & Move Detection (`MoveDetector`)

### State Tracked Internally
- `board: chess.Board` (authoritative committed position, tracking turn, castling rights, en passant square, halfmove clock, fullmove number).
- `player_color: Literal["w", "b"]` (`"w"` if `WHITE_BOTTOM`, `"b"` if `BLACK_BOTTOM`).
- `castling_grace_deadline_ms: Optional[float]` (handles clients where King finishes sliding 1–2 frames before Rook).

### Pseudocode: Move Diffing, Special Rules & FEN Assembly

```python
def resolve_move_from_diff(
    prev_board: chess.Board,
    obs: BoardObservation,
    now_ms: float,
) -> tuple[Literal["NONE", "WAIT_ROOK", "AMBIGUOUS", "COMMIT", "FLIP", "NEW_GAME"], list[DetectedMove]]:

    # 0. Check for new game reset (matches standard starting placement)
    if matches_starting_placement(obs.squares):
        return ("NEW_GAME", [])

    # 1. Check for mid-game 180-degree board flip (user clicked flip button)
    if is_180_rotated_match(prev_board, obs.squares, min_pieces=6, min_ratio=0.85):
        return ("FLIP", [])

    # 2. Compute square diffs: list of (sq_name, old_sym, new_sym)
    diffs = [
        (sq, prev_piece_sym(prev_board, sq), obs.squares[sq])
        for sq in ALL_64_SQUARES
        if prev_piece_sym(prev_board, sq) != obs.squares[sq]
    ]
    if not diffs:
        return ("NONE", [])

    # 3. Handle Castling animation split (King arrived 2 squares over, Rook still in transit)
    if len(diffs) == 2 and looks_like_king_two_step_only(diffs, prev_board.turn):
        if now_ms < castling_grace_deadline_ms:
            return ("WAIT_ROOK", [])

    # 4. Exact 1-ply legal move match (covers quiet, capture, promotion, EP [3 diffs], castling [4 diffs])
    #    Uses top-3 disambiguation fallback if any changed square had a close runner-up.
    candidates = []
    for move in prev_board.legal_moves:
        expected_board = prev_board.copy(stack=False)
        expected_board.push(move)

        # Every non-changed square must match; every changed square must appear in top3 >= 0.54
        if not unchanged_squares_match(expected_board, obs, tolerance_unknown=0):
            continue

        score_sum, valid = 0.0, True
        affected = affected_squares_of_move(prev_board, move)  # 2, 3 (EP), or 4 (castling)
        for sq in affected:
            exp_sym = prev_piece_sym(expected_board, sq)
            pred = obs.predictions[sq]
            if exp_sym == ".":
                if pred.best_label != ".":
                    valid = False; break
                score_sum += pred.best_score
            else:
                sc = dict(pred.top3).get(exp_sym, 0.0)
                if sc < 0.54:
                    valid = False; break
                score_sum += sc

        if valid:
            candidates.append((score_sum / len(affected), move))

    if len(candidates) == 1:
        return ("COMMIT", [to_detected_move(prev_board, candidates[0][1])])
    if len(candidates) > 1:
        candidates.sort(key=lambda x: x[0], reverse=True)
        if candidates[0][0] - candidates[1][0] >= 0.08:
            return ("COMMIT", [to_detected_move(prev_board, candidates[0][1])])

    # 5. Fast premove / frame-drop recovery: 2-ply legal move burst (typically 3 or 4 diffs)
    if 2 <= len(diffs) <= 6:
        two_ply = find_unique_two_ply_match(prev_board, obs.squares)
        if two_ply is not None:
            m1, m2 = two_ply
            b_mid = prev_board.copy(stack=False); b_mid.push(m1)
            return ("COMMIT", [to_detected_move(prev_board, m1), to_detected_move(b_mid, m2)])

    return ("AMBIGUOUS", [])


def apply_and_build_fen(board: chess.Board, move: DetectedMove) -> str:
    # Pushing onto python-chess Board automatically updates all 6 FEN fields:
    #   1. Piece placement (ranks 8 -> 1, run-length encoded empties)
    #   2. Side to move ('w' <-> 'b' parity flip)
    #   3. Castling availability (revokes K/Q/k/q on king/rook move or rook capture)
    #   4. En passant target square (set iff pawn moved 2 ranks, else '-')
    #   5. Halfmove clock (0 on pawn move or capture, else +1)
    #   6. Fullmove number (+1 after Black moves)
    board.push(chess.Move.from_uci(move.uci))
    return board.fen()
```

**Mid-game attachment (`side_to_move` without start calibration)**:
If attached mid-game, wait for the first settled 2/3/4-diff transition, read `moved_color = piece_color(src_piece)`, set `board.turn = (moved_color == "w")`, validate the move, push it, and lock parity from then on.

---

## 5. Event Model, Debounce & Latency Budget (`< 400 ms`)

### State Machine & Event Semantics
```text
IDLE_SYNCED (20 Hz / 50 ms)
  ├─ max_mad >= 2.5 ─────────────────────────► ANIMATING (30 Hz / 33 ms) ──► emit ANIMATION_SETTLING (once)
  ├─ promotion_modal_file != None ───────────► PROMOTION_PENDING (30 Hz) ──► emit PROMOTION_PENDING (once)
  ├─ unknown_count >= 5 (no modal) ──────────► OCCLUDED (10 Hz / 100 ms) ──► emit BOARD_OCCLUDED
  └─ locator failed 3 frames ────────────────► BOARD_LOST (4 Hz / 250 ms) ─► emit BOARD_LOST

ANIMATING (30 Hz / 33 ms)
  ├─ max_mad < 2.5 AND unknown_count == 0 for K_stable=2 consecutive frames:
  │    ├─ COMMIT move(s) ──► emit MY_MOVE if move.moved_color == player_color else OPPONENT_MOVE
  │    ├─ WAIT_ROOK      ──► stay in ANIMATING up to 180 ms
  │    ├─ FLIP           ──► update player_color, emit BOARD_FLIPPED
  │    └─ AMBIGUOUS      ──► extend settle window by 1 frame (3-frame vote); if persistent > 450 ms, emit BOARD_OCCLUDED
  └─ promotion_modal_file != None ───────────► PROMOTION_PENDING
```

- **"I moved" vs "Opponent moved"**: Derived deterministically from `move.moved_color == player_color` (where `player_color` is set at start from `Orientation` and kept synced on `BOARD_FLIPPED`).
- **Premove burst**: If you play a move and your opponent's premove resolves within `< 66 ms`, the 2-ply solver emits `[MY_MOVE(fen_mid), OPPONENT_MOVE(fen_final)]` in order.

### End-to-End Latency Budget (Target: `< 400 ms`)

| Pipeline Stage | Typical (ms) | Worst-Case (ms) | Notes |
|---|---:|---:|---|
| Idle poll wait (`20 Hz` = 50 ms period) | 25.0 | 50.0 | Screen change to first capture |
| `mss` ROI grab (`800×800` BGRA) + BGR slice | 3.5 | 6.0 | Region-only BitBlt/DXGI |
| `BoardLocator` fast-path grid-lock check | 1.2 | 2.0 | 1D Sobel profiles + phase corr |
| `BoardReader` tile crop + `48×48` resize + MAD | 1.5 | 2.5 | Vectorized NumPy/OpenCV |
| `PieceClassifier` (dirty tiles only: 2–4 tiles) | 2.8 | 6.0 | ~1.2 ms/tile; 64-tile full scan ≈ 28 ms |
| `MoveDetector` diff + legality + FEN | 0.8 | 1.5 | `python-chess` legal move loop (~35 moves) |
| Settle debounce (`K_stable = 2` @ `30 Hz` burst) | 66.0 | 66.0 | 2 consecutive stable frames (`max_mad < 2.5`) |
| **Subtotal — Instant / No-Animation Move** | **100.8 ms** | **134.0 ms** | **266 ms under budget** |
| + Typical client piece-slide animation (`150 ms`) | +150.0 | +200.0 | `ANIMATING` captures end of slide within 33 ms |
| **Total — Animated Move (screen start → FEN)** | **250.8 ms** | **317.0 ms** | *(Poll wait overlaps slide; `< 400 ms` met with >80 ms headroom)* |

---

## 6. Config Parameter Table (Production Defaults)

| Section | Key | Default | Units | Purpose |
|---|---|---:|---|---|
| **Capture / Timing** | `poll_hz_idle` | `20` | Hz | Polling rate in `IDLE_SYNCED` (`50 ms` period) |
| | `poll_hz_active` | `30` | Hz | Burst polling in `ANIMATING` / `PROMOTION_PENDING` (`33 ms`) |
| | `poll_hz_occluded` | `10` | Hz | Reduced rate while board is covered by another window |
| | `poll_hz_lost` | `4` | Hz | Full-monitor relocalization scan throttle |
| | `roi_pad_px` | `16` | px | Extra capture margin around calibrated board for small-shift tracking |
| **BoardLocator** | `max_aspect_error` | `0.03` | ratio | Max `\|w - h\| / max(w, h)` accepted at calibration |
| | `calib_snap_margin_px` | `12` | px | Sobel edge-snapping collar during calibration |
| | `grid_lock_min_score` | `2.2` | ratio | Min gridline-to-midsquare Sobel energy ratio |
| | `grid_lost_frames` | `3` | frames | Consecutive lock failures before triggering full-screen search |
| | `saddle_kernel_px` | `15` | px | Checkerboard X-junction detector kernel size (on `0.5×` frame) |
| | `ransac_min_inliers` | `25` | points | Min of 49 internal corners required to accept relocalized grid |
| | `ransac_residual_px` | `2.5` | px | Max corner reprojection error at full scale |
| | `min_tile_px` / `max_tile_px` | `32` / `180` | px | Valid square pixel size range (board `256–1440 px`) |
| | `theme_shift_delta_e` | `12.0` | ΔE76 | Simultaneous empty-square Lab shift triggering theme update |
| | `theme_shift_min_squares` | `6` | squares | Min empty squares shifting together to distinguish theme vs highlight |
| **BoardReader** | `tile_inner_crop_ratio` | `0.10` | ratio | Margin trimmed per side (keeps central 80% × 80%) |
| | `tile_size_px` | `48` | px | Canonical resized square resolution (`48×48`) |
| | `corner_mask_px` | `9` | px | Edge-square corner triangle masked to ignore `a–h`/`1–8` labels |
| | `dirty_tile_mad_thresh` | `2.0` | intensity | Per-tile grayscale MAD (`0–255`) to skip unchanged tiles |
| | `motion_mad_thresh` | `2.5` | intensity | Board-wide `max_mad` threshold defining `ANIMATING` |
| **PieceClassifier** | `perimeter_ring_px` | `4` | px | Outer tile ring width for highlight-invariant local `bg_lab` |
| | `fg_delta_e_thresh` | `14.0` | ΔE76 | Lab distance from background to segment piece foreground |
| | `fg_min_area_px` | `40` | px² | Minimum connected component area on `48×48` tile |
| | `empty_max_fg_ratio` | `0.08` | ratio | Max foreground coverage for an empty square |
| | `empty_max_edge_energy` | `6.0` | grad | Max mean Sobel magnitude in central 76% for an empty square |
| | `move_dot_max_circularity` | `0.78` | ratio | Rejects centered legal-move dots (`fg_ratio < 0.08`) as empty |
| | `shift_search_px` | `1` | px | Per-frame alignment jitter search (`dx, dy ∈ {-1, 0, +1}`) |
| | `bootstrap_shift_px` | `2` | px | Alignment search when merging multi-instance start pieces |
| | `score_weights` | `(0.45, 0.25, 0.15, 0.15)` | weights | `(S_grad, S_zncc, S_iou, S_color)` |
| | `color_sigma_L` | `25.0` | L* units | Gaussian width for White/Black interior luminance score |
| | `min_piece_score` | `0.62` | `[0,1]` | Below this, tile outputs `"?"` (UNKNOWN) |
| | `min_score_margin` | `0.05` | `[0,1]` | Min `s1 - s2` for direct top-1 label |
| | `modal_bg_delta_e` | `22.0` | ΔE76 | Border shift threshold flagging promotion popup modal squares |
| | `modal_max_bg_mad` | `4.0` | L*a*b* | Uniformity ceiling for promotion popup card background |
| **MoveDetector** | `settle_stable_frames` | `2` | frames | Consecutive low-MAD frames required to commit (`~66 ms` @ 30 Hz) |
| | `vote_window_frames` | `3` | frames | Fallback majority-vote window when confidence `< 0.76` |
| | `fast_commit_score` | `0.76` | `[0,1]` | Score threshold allowing 2-frame commit without 3rd-frame vote |
| | `legal_fallback_min_score` | `0.54` | `[0,1]` | Min top-3 candidate score for legal-move disambiguation |
| | `legal_fallback_min_margin` | `0.08` | `[0,1]` | Min gap over runner-up legal move in disambiguation |
| | `castling_rook_grace_ms` | `180` | ms | Grace window after 2-square King move awaiting Rook arrival |
| | `occlusion_unknown_count` | `5` | squares | Unknown tiles (without modal) triggering `BOARD_OCCLUDED` |
| | `flip_match_ratio` | `0.85` | ratio | Occupied-square 180° match threshold triggering `BOARD_FLIPPED` |
