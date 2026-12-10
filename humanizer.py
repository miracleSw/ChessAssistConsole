"""Humanizer: calibrated move-selection policy + decision-latency model.

Move policy (per rating-band calibration):
    book check -> forced detection -> eligibility filter -> rank sampling
    (Lomax heavy-tail survival) -> human-preference tiebreak -> error injection.

Timing model: shifted, upper-truncated lognormal with AR(1) momentum and a
per-game pace random effect, compressed under clock pressure.

All statistics are anchored to public human-game corpora (Lichess rapid
accuracy studies) for bands 1200 / 1500 / 1800 / 2100 / 2400, linearly
interpolated between anchors.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Optional

import chess
import numpy as np

try:
    import chess.polyglot
    _HAS_POLYGLOT = True
except ImportError:  # pragma: no cover
    _HAS_POLYGLOT = False

log = logging.getLogger("crawl.humanizer")


# --------------------------------------------------------------------------- #
# eval normalisation
# --------------------------------------------------------------------------- #

def cp_to_winprob(cp: float) -> float:
    """Lichess win-probability curve in [0, 100]."""
    clamped = max(-10000.0, min(10000.0, cp))
    return 50.0 + 50.0 * (2.0 / (1.0 + math.exp(-0.00368208 * clamped)) - 1.0)


def effective_cp_loss(best_cp: float, cand_cp: float) -> float:
    """Win-probability drop mapped back to an equal-position cp equivalent."""
    wp_drop = max(0.0, cp_to_winprob(best_cp) - cp_to_winprob(cand_cp))
    if wp_drop >= 49.9:
        return 1000.0
    return wp_drop / 0.092052


def to_pov(cp_white: float, mate_white: Optional[int], turn: chess.Color):
    """Convert white-perspective eval to side-to-move perspective."""
    cp = cp_white if turn == chess.WHITE else -cp_white
    mate = mate_white if mate_white is not None else None
    if mate is not None:
        mate = mate if turn == chess.WHITE else -mate
    return cp, mate


# --------------------------------------------------------------------------- #
# phase detection
# --------------------------------------------------------------------------- #

_PHASE_WEIGHTS = {chess.KNIGHT: 1, chess.BISHOP: 1, chess.ROOK: 2, chess.QUEEN: 4}


def phase_score(board: chess.Board) -> int:
    total = 0
    for sq in chess.SQUARES:
        piece = board.piece_at(sq)
        if piece and piece.piece_type in _PHASE_WEIGHTS:
            total += _PHASE_WEIGHTS[piece.piece_type]
    return total  # max 24 (kings excluded)


def detect_phase(board: chess.Board) -> str:
    score = phase_score(board)
    if board.fullmove_number <= 12 and score >= 20:
        return "opening"
    if score <= 6:
        return "endgame"
    return "middlegame"


# --------------------------------------------------------------------------- #
# band parameter tables (Lichess rapid corpus anchors)
# --------------------------------------------------------------------------- #

BAND_TABLE: dict[int, dict] = {
    1200: {
        "rank_probs": {
            "opening": [0.34, 0.26, 0.17, 0.13, 0.10],
            "middlegame": [0.30, 0.25, 0.18, 0.14, 0.13],
            "endgame": [0.33, 0.25, 0.17, 0.13, 0.12],
        },
        "eval_shaping": {
            "opening": {"hard_cap_cp": 70, "soft_cap_cp": 45, "tail_scale": 38.0, "tail_beta": 1.4},
            "middlegame": {"hard_cap_cp": 180, "soft_cap_cp": 120, "tail_scale": 54.0, "tail_beta": 1.3},
            "endgame": {"hard_cap_cp": 115, "soft_cap_cp": 72, "tail_scale": 42.0, "tail_beta": 1.5},
        },
        "error_rates_per_move": {"inaccuracy": 0.260, "mistake": 0.125, "blunder": 0.085},
        "book": {"max_move_mean": 4.0, "max_move_std": 1.5, "weight_alpha": 0.45,
                 "min_weight_ratio": 0.10, "max_cp_loss": 85},
        "forced": {"only_move_gap_cp": 200, "near_forced_gap_cp": 115, "recapture_gap_cp": 110},
        "tiebreak_window_cp": 28,
    },
    1500: {
        "rank_probs": {
            "opening": [0.44, 0.25, 0.15, 0.10, 0.06],
            "middlegame": [0.39, 0.24, 0.16, 0.12, 0.09],
            "endgame": [0.43, 0.24, 0.15, 0.10, 0.08],
        },
        "eval_shaping": {
            "opening": {"hard_cap_cp": 55, "soft_cap_cp": 35, "tail_scale": 30.0, "tail_beta": 1.6},
            "middlegame": {"hard_cap_cp": 140, "soft_cap_cp": 95, "tail_scale": 42.0, "tail_beta": 1.5},
            "endgame": {"hard_cap_cp": 85, "soft_cap_cp": 55, "tail_scale": 32.0, "tail_beta": 1.7},
        },
        "error_rates_per_move": {"inaccuracy": 0.220, "mistake": 0.090, "blunder": 0.055},
        "book": {"max_move_mean": 6.0, "max_move_std": 2.0, "weight_alpha": 0.65,
                 "min_weight_ratio": 0.08, "max_cp_loss": 65},
        "forced": {"only_move_gap_cp": 170, "near_forced_gap_cp": 95, "recapture_gap_cp": 90},
        "tiebreak_window_cp": 22,
    },
    1800: {
        "rank_probs": {
            "opening": [0.54, 0.24, 0.12, 0.06, 0.04],
            "middlegame": [0.49, 0.24, 0.14, 0.08, 0.05],
            "endgame": [0.53, 0.23, 0.13, 0.07, 0.04],
        },
        "eval_shaping": {
            "opening": {"hard_cap_cp": 42, "soft_cap_cp": 28, "tail_scale": 22.0, "tail_beta": 1.8},
            "middlegame": {"hard_cap_cp": 105, "soft_cap_cp": 70, "tail_scale": 30.0, "tail_beta": 1.7},
            "endgame": {"hard_cap_cp": 60, "soft_cap_cp": 40, "tail_scale": 24.0, "tail_beta": 1.9},
        },
        "error_rates_per_move": {"inaccuracy": 0.180, "mistake": 0.062, "blunder": 0.031},
        "book": {"max_move_mean": 8.5, "max_move_std": 2.5, "weight_alpha": 0.85,
                 "min_weight_ratio": 0.06, "max_cp_loss": 50},
        "forced": {"only_move_gap_cp": 145, "near_forced_gap_cp": 80, "recapture_gap_cp": 75},
        "tiebreak_window_cp": 18,
    },
    2100: {
        "rank_probs": {
            "opening": [0.64, 0.21, 0.09, 0.04, 0.02],
            "middlegame": [0.60, 0.22, 0.10, 0.05, 0.03],
            "endgame": [0.64, 0.21, 0.09, 0.04, 0.02],
        },
        "eval_shaping": {
            "opening": {"hard_cap_cp": 32, "soft_cap_cp": 20, "tail_scale": 16.0, "tail_beta": 2.0},
            "middlegame": {"hard_cap_cp": 75, "soft_cap_cp": 50, "tail_scale": 22.0, "tail_beta": 1.9},
            "endgame": {"hard_cap_cp": 45, "soft_cap_cp": 28, "tail_scale": 18.0, "tail_beta": 2.1},
        },
        "error_rates_per_move": {"inaccuracy": 0.125, "mistake": 0.038, "blunder": 0.017},
        "book": {"max_move_mean": 11.0, "max_move_std": 2.8, "weight_alpha": 1.00,
                 "min_weight_ratio": 0.05, "max_cp_loss": 38},
        "forced": {"only_move_gap_cp": 120, "near_forced_gap_cp": 65, "recapture_gap_cp": 60},
        "tiebreak_window_cp": 14,
    },
    2400: {
        "rank_probs": {
            "opening": [0.74, 0.17, 0.06, 0.02, 0.01],
            "middlegame": [0.70, 0.18, 0.07, 0.03, 0.02],
            "endgame": [0.75, 0.16, 0.06, 0.02, 0.01],
        },
        "eval_shaping": {
            "opening": {"hard_cap_cp": 22, "soft_cap_cp": 14, "tail_scale": 12.0, "tail_beta": 2.2},
            "middlegame": {"hard_cap_cp": 52, "soft_cap_cp": 35, "tail_scale": 16.0, "tail_beta": 2.1},
            "endgame": {"hard_cap_cp": 32, "soft_cap_cp": 20, "tail_scale": 13.0, "tail_beta": 2.3},
        },
        "error_rates_per_move": {"inaccuracy": 0.075, "mistake": 0.021, "blunder": 0.008},
        "book": {"max_move_mean": 13.5, "max_move_std": 3.0, "weight_alpha": 1.15,
                 "min_weight_ratio": 0.04, "max_cp_loss": 28},
        "forced": {"only_move_gap_cp": 100, "near_forced_gap_cp": 55, "recapture_gap_cp": 50},
        "tiebreak_window_cp": 10,
    },
    2700: {
        "rank_probs": {
            "opening": [0.82, 0.13, 0.035, 0.010, 0.005],
            "middlegame": [0.78, 0.15, 0.045, 0.018, 0.007],
            "endgame": [0.83, 0.12, 0.035, 0.010, 0.005],
        },
        "eval_shaping": {
            "opening": {"hard_cap_cp": 16, "soft_cap_cp": 10, "tail_scale": 9.5, "tail_beta": 2.4},
            "middlegame": {"hard_cap_cp": 36, "soft_cap_cp": 22, "tail_scale": 12.0, "tail_beta": 2.3},
            "endgame": {"hard_cap_cp": 22, "soft_cap_cp": 13, "tail_scale": 10.0, "tail_beta": 2.5},
        },
        "error_rates_per_move": {"inaccuracy": 0.042, "mistake": 0.010, "blunder": 0.003},
        "book": {"max_move_mean": 15.5, "max_move_std": 3.0, "weight_alpha": 1.25,
                 "min_weight_ratio": 0.03, "max_cp_loss": 20},
        "forced": {"only_move_gap_cp": 80, "near_forced_gap_cp": 42, "recapture_gap_cp": 38},
        "tiebreak_window_cp": 12,
    },
}

BAND_ANCHORS = sorted(BAND_TABLE.keys())


def _lerp(a, b, t: float):
    if isinstance(a, dict):
        return {k: _lerp(a[k], b[k], t) for k in a}
    if isinstance(a, list):
        return [_lerp(x, y, t) for x, y in zip(a, b)]
    if isinstance(a, bool) or isinstance(b, bool):
        return b if t >= 0.5 else a
    return a + (b - a) * t


def interpolate_band(rating: float) -> dict:
    """Linearly interpolate band tables at `rating` (clamped to anchors)."""
    r = max(BAND_ANCHORS[0], min(BAND_ANCHORS[-1], rating))
    lo, hi = BAND_ANCHORS[0], BAND_ANCHORS[-1]
    for i in range(len(BAND_ANCHORS) - 1):
        if BAND_ANCHORS[i] <= r <= BAND_ANCHORS[i + 1]:
            lo, hi = BAND_ANCHORS[i], BAND_ANCHORS[i + 1]
            break
    if lo == hi:
        return dict(BAND_TABLE[lo])
    t = (r - lo) / (hi - lo)
    return _lerp(BAND_TABLE[lo], BAND_TABLE[hi], t)


# --------------------------------------------------------------------------- #
# game profile
# --------------------------------------------------------------------------- #

@dataclass
class GameProfile:
    effective_rating: float
    form_multiplier: float
    book_exit_move: int
    heuristic_scale: float
    params: dict
    in_book: bool = True


def make_game_profile(band: int, rng: np.random.Generator) -> GameProfile:
    sigma = 105.0 if band >= 2400 else 135.0
    span = 210.0 if band >= 2400 else 280.0
    rating = float(np.clip(rng.normal(band, sigma), band - span, band + span))
    form = float(np.clip(rng.lognormal(0.0, 0.30 if band >= 2400 else 0.32), 0.45, 2.00))
    base = BAND_TABLE[min(BAND_ANCHORS, key=lambda b: abs(b - band))]
    book_exit = int(round(float(np.clip(
        rng.normal(base["book"]["max_move_mean"], base["book"]["max_move_std"]), 3, 20))))
    heur = float(np.clip(rng.normal(1.10 if band >= 2400 else 1.0, 0.20), 0.65, 1.50))
    return GameProfile(effective_rating=rating, form_multiplier=form,
                       book_exit_move=book_exit, heuristic_scale=heur,
                       params=interpolate_band(rating))


# --------------------------------------------------------------------------- #
# position context & forced detection
# --------------------------------------------------------------------------- #

class ForcedLevel(IntEnum):
    NONE = 0
    NEAR_FORCED = 1
    FORCED = 2


@dataclass
class ForcedState:
    level: ForcedLevel
    suppress: float
    reason: str


@dataclass
class PositionContext:
    board: chess.Board
    last_move: Optional[chess.Move]
    last_move_was_capture: bool
    profile: GameProfile
    book_reader: Optional[object] = None
    rng: Optional[np.random.Generator] = None


def detect_forced(candidates: list, ctx: PositionContext, fcfg: dict) -> ForcedState:
    """`candidates` are (move, pov_cp, pov_mate) tuples sorted best-first."""
    if len(candidates) <= 1:
        return ForcedState(ForcedLevel.FORCED, 1.0, "single_candidate")

    best_move, best_cp, best_mate = candidates[0]
    second_move, second_cp, second_mate = candidates[1]
    gap_1_2 = effective_cp_loss(best_cp, second_cp)
    n_within_30 = sum(1 for _, cp, _ in candidates
                      if effective_cp_loss(best_cp, cp) <= 30.0)

    mate_horizon = 3 if ctx.profile.effective_rating >= 2300 else 2
    if best_mate is not None and 0 < best_mate <= mate_horizon:
        return ForcedState(ForcedLevel.FORCED, 1.0, "forced_short_mate")
    if second_mate is not None and second_mate < 0 and best_mate is None:
        return ForcedState(ForcedLevel.FORCED, 1.0, "only_mate_defense")

    if (ctx.last_move is not None and ctx.last_move_was_capture
            and best_move.to_square == ctx.last_move.to_square
            and gap_1_2 >= fcfg["recapture_gap_cp"]):
        return ForcedState(ForcedLevel.FORCED, 1.0, "recapture_chain")

    if ctx.board.is_check() and n_within_30 == 1 and gap_1_2 >= fcfg["near_forced_gap_cp"]:
        return ForcedState(ForcedLevel.FORCED, 1.0, "forced_check_evasion")

    if n_within_30 == 1 and gap_1_2 >= fcfg["only_move_gap_cp"]:
        return ForcedState(ForcedLevel.FORCED, 1.0, "only_move_gap")

    if n_within_30 == 1 and gap_1_2 >= fcfg["near_forced_gap_cp"]:
        return ForcedState(ForcedLevel.NEAR_FORCED, 0.75, "near_forced_gap")

    return ForcedState(ForcedLevel.NONE, 0.0, "normal")


# --------------------------------------------------------------------------- #
# human-preference heuristics
# --------------------------------------------------------------------------- #

CENTER_SQUARES = {chess.D4, chess.E4, chess.D5, chess.E5}
EXTENDED_CENTER = CENTER_SQUARES | {chess.C4, chess.F4, chess.C5, chess.F5}
PROPHYLACTIC_PAWNS = {chess.A3, chess.H3, chess.A6, chess.H6}


def heuristic_bonus_cp(move: chess.Move, board: chess.Board, phase: str,
                       pov_cp: float = 0.0) -> float:
    """Human positional & practical preference bonus (used among near-equal moves)."""
    bonus = 0.0
    piece = board.piece_at(move.from_square)
    if piece is None:
        return 0.0
    turn = board.turn
    back_rank = 0 if turn == chess.WHITE else 7
    seventh_rank = 6 if turn == chess.WHITE else 1
    from_rank = chess.square_rank(move.from_square)
    to_rank = chess.square_rank(move.to_square)
    from_file = chess.square_file(move.from_square)
    to_file = chess.square_file(move.to_square)
    is_cap = board.is_capture(move)
    gives_chk = board.gives_check(move)
    is_quiet = not is_cap and not gives_chk

    if board.is_castling(move):
        bonus += 16.0

    if phase == "opening":
        if piece.piece_type in (chess.KNIGHT, chess.BISHOP) and from_rank == back_rank:
            bonus += 12.0
        if piece.piece_type == chess.PAWN and move.to_square in EXTENDED_CENTER:
            bonus += 10.0
        if (piece.piece_type == chess.PAWN and move.to_square in PROPHYLACTIC_PAWNS
                and board.fullmove_number <= 10 and not is_cap):
            bonus -= 10.0
        is_retreat = (to_rank < from_rank) if turn == chess.WHITE else (to_rank > from_rank)
        dist = chess.square_distance(move.from_square, move.to_square)
        if is_retreat and dist >= 3 and is_quiet:
            bonus -= 12.0

    # Natural centralizing & active piece placement in middlegame/endgame
    if piece.piece_type in (chess.KNIGHT, chess.BISHOP):
        old_c = abs(from_file - 3.5) + abs(from_rank - 3.5)
        new_c = abs(to_file - 3.5) + abs(to_rank - 3.5)
        if new_c < old_c:
            bonus += 6.0
        elif to_file in (0, 7) and is_quiet:
            bonus -= 6.0

    # Rooks naturally seek open / semi-open files, central d/e files, and the 7th rank
    if piece.piece_type == chess.ROOK:
        file_mask = chess.BB_FILES[to_file]
        own_pawns_on_file = board.pawns & board.occupied_co[turn] & file_mask
        if not own_pawns_on_file:
            bonus += 9.0
        elif to_file in (3, 4):
            bonus += 5.0
        if to_rank == seventh_rank:
            bonus += 10.0
        # Penalize obscure quiet rook shuffles into closed wing files (a/b/g/h)
        if is_quiet and from_rank == back_rank and to_rank == back_rank and own_pawns_on_file and to_file in (0, 1, 6, 7):
            bonus -= 8.0

    # King activation in endgame vs avoiding weird unprovoked quiet king drifts earlier
    if piece.piece_type == chess.KING and not board.is_castling(move):
        if phase == "endgame":
            old_c = abs(from_file - 3.5) + abs(from_rank - 3.5)
            new_c = abs(to_file - 3.5) + abs(to_rank - 3.5)
            if new_c < old_c:
                bonus += 11.0
        elif is_quiet and not board.is_check():
            bonus -= 10.0

    # Passed pawn advance in endgame & capturing toward the center
    if piece.piece_type == chess.PAWN:
        if is_cap and abs(to_file - 3.5) < abs(from_file - 3.5):
            bonus += 8.0
        if phase == "endgame":
            adv = (to_rank - from_rank) if turn == chess.WHITE else (from_rank - to_rank)
            if adv > 0:
                bonus += 6.0

    # Human practical simplification when clearly winning (+250cp+)
    if pov_cp >= 250.0 and is_cap and piece.piece_type != chess.PAWN:
        bonus += 9.0

    # Penalize long quiet backward heavy-piece retreats in middlegame when active lines exist
    if phase == "middlegame" and piece.piece_type in (chess.QUEEN, chess.ROOK) and is_quiet:
        is_retreat = (to_rank < from_rank) if turn == chess.WHITE else (to_rank > from_rank)
        if is_retreat and chess.square_distance(move.from_square, move.to_square) >= 3:
            bonus -= 8.0

    return bonus


def complexity_multiplier(candidates: list, phase: str, board: chess.Board) -> float:
    if len(candidates) < 2:
        return 0.0
    best_cp = candidates[0][1]
    losses = [effective_cp_loss(best_cp, cp) for _, cp, _ in candidates[1:]]
    spread = sum(1 for d in losses if 25.0 <= d <= 220.0)
    spread_factor = 0.65 + 0.30 * spread
    phase_factor = {"opening": 0.65, "middlegame": 1.25, "endgame": 0.95}[phase]
    fatigue = 1.0 + 0.008 * max(0, board.fullmove_number - 28)
    return max(0.30, min(2.40, spread_factor * phase_factor * fatigue * 0.85))


def softmax_sample(items: list, scores: list, temp: float,
                   rng: np.random.Generator) -> object:
    arr = np.asarray(scores, dtype=float) / max(temp, 1e-6)
    arr = arr - arr.max()
    w = np.exp(arr)
    w /= w.sum()
    return items[int(rng.choice(len(items), p=w))]


# --------------------------------------------------------------------------- #
# opening book policy
# --------------------------------------------------------------------------- #

def try_book_move(board: chess.Board, candidates: list, profile: GameProfile,
                  book_reader, rng: np.random.Generator) -> Optional[chess.Move]:
    if book_reader is None or not profile.in_book:
        return None
    move_num = board.fullmove_number
    if move_num > profile.book_exit_move:
        profile.in_book = False
        return None
    remaining = profile.book_exit_move - move_num
    if remaining <= 2 and rng.random() < (0.35 / (remaining + 1)):
        profile.in_book = False
        return None
    try:
        entries = list(book_reader.find_all(board))
    except Exception:  # noqa: BLE001
        log.debug("book lookup failed", exc_info=True)
        return None
    if not entries:
        profile.in_book = False
        return None

    max_w = max(e.weight for e in entries)
    bcfg = profile.params["book"]
    valid = [e for e in entries if e.weight >= max_w * bcfg["min_weight_ratio"]] or entries
    weights = [float(e.weight) ** bcfg["weight_alpha"] for e in valid]
    chosen = rng.choice(len(valid), p=np.asarray(weights) / np.sum(weights))
    move = valid[int(chosen)].move

    if candidates:
        best_cp = candidates[0][1]
        for m, cp, _ in candidates:
            if m == move:
                if effective_cp_loss(best_cp, cp) > bcfg["max_cp_loss"]:
                    profile.in_book = False
                    return None
                break
    return move


# --------------------------------------------------------------------------- #
# move-selection policy
# --------------------------------------------------------------------------- #

def select_move(candidates: list, ctx: PositionContext) -> chess.Move:
    """candidates: list of (move, pov_cp, pov_mate) sorted best-first."""
    profile = ctx.profile
    rng = ctx.rng if ctx.rng is not None else np.random.default_rng()
    board = ctx.board
    phase = detect_phase(board)

    # Stage 1: opening book
    book_move = try_book_move(board, candidates, profile, ctx.book_reader, rng)
    if book_move is not None:
        log.debug("book move: %s", board.san(book_move))
        return book_move

    best_cp = candidates[0][1]
    deltas = [effective_cp_loss(best_cp, cp) for _, cp, _ in candidates]

    # Stage 2: forced / near-forced
    forced = detect_forced(candidates, ctx, profile.params["forced"])
    if forced.level == ForcedLevel.FORCED:
        tied = [c for c, d in zip(candidates, deltas) if d <= 10.0]
        if not tied:
            tied = [candidates[0]]
        best = max(tied, key=lambda c: heuristic_bonus_cp(c[0], board, phase))
        return best[0]

    # Stage 3: eligibility filter
    ecfg = profile.params["eval_shaping"][phase]
    cap = ecfg["hard_cap_cp"] * (0.5 if forced.level == ForcedLevel.NEAR_FORCED else 1.0)
    eligible_idx = [i for i, d in enumerate(deltas) if d <= cap]
    if not eligible_idx:
        eligible_idx = [0]

    # Stage 4: rank sampling with Lomax heavy-tail survival
    base_probs = profile.params["rank_probs"][phase]
    weights = []
    for i in eligible_idx:
        d = deltas[i]
        survival = (1.0 + d / ecfg["tail_scale"]) ** (-ecfg["tail_beta"])
        if d > ecfg["soft_cap_cp"]:
            survival *= 0.35
        weights.append(base_probs[i] * survival)
    weights = np.asarray(weights, dtype=float)
    weights /= weights.sum()
    sampled_idx = eligible_idx[int(rng.choice(len(eligible_idx), p=weights))]
    chosen_cand = candidates[sampled_idx]
    chosen_delta = deltas[sampled_idx]

    # Stage 5: preference heuristics for near-ties
    tie_win = profile.params["tiebreak_window_cp"]
    tie_group = [(c, d) for c, d in zip(candidates, deltas)
                 if abs(d - chosen_delta) <= tie_win and d <= cap]
    if len(tie_group) > 1:
        scores = [heuristic_bonus_cp(c[0], board, phase, pov_cp=best_cp) * profile.heuristic_scale - 0.5 * d
                  for c, d in tie_group]
        chosen_cand = softmax_sample([c for c, _ in tie_group], scores, 10.0, rng)

    # Stage 6: error injection
    if forced.suppress < 1.0 and not (candidates[0][2] == 1):  # not mate-in-1
        c_mult = complexity_multiplier(candidates, phase, board)
        scale = profile.form_multiplier * c_mult * (1.0 - forced.suppress)
        rates = profile.params["error_rates_per_move"]
        u = rng.random()
        p_blun = min(0.35, rates["blunder"] * scale)
        p_mist = min(0.40, rates["mistake"] * scale)
        p_inac = min(0.50, rates["inaccuracy"] * scale)

        target_band = None
        if u < p_blun:
            target_band = (210.0, 480.0)
        elif u < p_blun + p_mist:
            target_band = (100.0, 209.0)
        elif u < p_blun + p_mist + p_inac:
            target_band = (45.0, 99.0)

        if target_band is not None:
            lo, hi = target_band
            avoid_mate_n = 3 if profile.effective_rating >= 2300 else (1 if profile.effective_rating >= 1700 else 0)
            pool = [(i, c, d) for i, (c, d) in enumerate(zip(candidates, deltas))
                    if i >= 1 and lo <= d <= hi
                    and not (c[2] is not None and c[2] < 0 and abs(c[2]) <= avoid_mate_n)]
            if pool:
                err_scores = [heuristic_bonus_cp(c[0], board, phase, pov_cp=best_cp) + (4.0 if i >= 2 else 0.0)
                              for i, c, _ in pool]
                chosen_cand = softmax_sample([c for _, c, _ in pool], err_scores, 12.0, rng)

    return chosen_cand[0]


# --------------------------------------------------------------------------- #
# decision-latency model (shifted lognormal, AR(1), clock-compressed)
# --------------------------------------------------------------------------- #

TIMING_DEFAULTS: dict = {
    "floor": {"normal_min_sec": 0.45, "normal_max_sec": 0.75,
              "panic_min_sec": 0.20, "panic_max_sec": 0.35, "panic_clock_sec": 15.0},
    "mean_weights": {
        "intercept": 2.05,
        "log_time_control": 0.80,
        "eval_spread": -0.22,
        "n_candidates": 0.35,
        "piece_count": 0.18,
        "is_capture": -0.40,
        "is_check": -0.55,
        "gives_check_or_capture": -0.12,
        "phase": {"opening": -0.85, "middlegame": 0.00, "endgame": -0.35},
        "opening_ramp_weight": -0.75,
        "opening_ramp_tau": 4.5,
        "late_move_decay": -0.12,
        "clock_frac": 0.55,
    },
    "dispersion": {
        "sigma_healthy": 0.65, "sigma_min": 0.35,
        "clock_sigmoid_mid": 0.15, "clock_sigmoid_width": 0.06,
        "phase_sigma_delta": {"opening": -0.08, "middlegame": 0.00, "endgame": -0.05},
    },
    "noise": {"game_pace_sd": 0.22, "ar1_phi": 0.25},
    "clock_limits": {"max_clock_fraction": 0.30, "increment_weight": 0.85,
                     "hard_cap_sec": 120.0},
}


@dataclass
class GameTimeState:
    initial_clock: float
    increment: float
    remaining_clock: float
    pace_u: Optional[float] = None
    prev_eta: float = 0.0
    prev_sigma: Optional[float] = None


def _sigmoid(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z))))


def _erfinv(u: float) -> float:
    """Inverse error function by bisection (accurate to ~1e-12 on [-1, 1])."""
    if u <= -1.0:
        return -6.0
    if u >= 1.0:
        return 6.0
    lo, hi = -6.0, 6.0
    for _ in range(64):
        mid = (lo + hi) / 2.0
        if math.erf(mid) < u:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def _phi(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def _trunc_normal_upper(rng: np.random.Generator, mean: float, sd: float,
                        upper: float) -> float:
    """Draw from N(mean, sd) truncated above at `upper` (exact inverse-CDF)."""
    b = (upper - mean) / max(sd, 1e-9)
    if b <= -6.0:
        return upper
    u = rng.uniform(0.0, _phi(b))
    return mean + sd * math.sqrt(2.0) * _erfinv(2.0 * u - 1.0)


def sample_think_time(features: dict, state: GameTimeState,
                      params: Optional[dict] = None,
                      rng: Optional[np.random.Generator] = None) -> float:
    """Sample human think time (seconds) for one move."""
    params = params or TIMING_DEFAULTS
    rng = rng or np.random.default_rng()
    w = params["mean_weights"]
    d = params["dispersion"]
    n_cfg = params["noise"]
    f_cfg = params["floor"]
    lim = params["clock_limits"]

    if state.pace_u is None:
        state.pace_u = float(rng.normal(0.0, n_cfg["game_pace_sd"]))

    spread = min(max(float(features["eval_spread"]), 0.0), 500.0)
    n_cand = max(int(features["n_candidates"]), 1)
    pieces = float(features["piece_count"])
    phase = str(features["phase"])
    move_num = max(int(features["move_number"]), 1)
    c_frac = max(float(features["clock_frac"]), 0.01)

    mu = (
        w["intercept"]
        + w["log_time_control"] * math.log(max(state.initial_clock, 30.0) / 600.0)
        + w["eval_spread"] * (math.log1p(spread / 50.0) - math.log(2.0))
        + w["n_candidates"] * (math.log(n_cand) - math.log(2.0))
        + w["piece_count"] * ((pieces - 24.0) / 10.0)
        + w["is_capture"] * float(bool(features["is_capture"]))
        + w["is_check"] * float(bool(features["is_check"]))
        + w["gives_check_or_capture"] * float(bool(features["gives_check_or_capture"]))
        + w["phase"][phase]
        + w["opening_ramp_weight"] * math.exp(-(move_num - 1) / w["opening_ramp_tau"])
        + w["late_move_decay"] * max(0.0, move_num - 35.0) / 30.0
        + w["clock_frac"] * math.log(c_frac / 0.70)
    )

    gate = _sigmoid((c_frac - d["clock_sigmoid_mid"]) / d["clock_sigmoid_width"])
    sigma = d["sigma_min"] + (d["sigma_healthy"] - d["sigma_min"]) * gate
    sigma = max(0.20, sigma + d["phase_sigma_delta"][phase])

    rem = max(state.remaining_clock, 0.1)
    if rem < f_cfg["panic_clock_sec"]:
        t_min = float(rng.uniform(f_cfg["panic_min_sec"], f_cfg["panic_max_sec"]))
    else:
        t_min = float(rng.uniform(f_cfg["normal_min_sec"], f_cfg["normal_max_sec"]))
    t_min = min(t_min, 0.5 * rem)

    t_cap = min(
        lim["hard_cap_sec"],
        max(t_min + 0.05, lim["max_clock_fraction"] * rem + lim["increment_weight"] * state.increment),
        max(t_min + 0.05, rem - 0.10),
    )
    y_max = math.log(t_cap - t_min)

    phi = n_cfg["ar1_phi"]
    if state.prev_sigma is None:
        cond_mean = mu + state.pace_u
        cond_sd = sigma
    else:
        carry = phi * (sigma / state.prev_sigma) * state.prev_eta
        cond_mean = mu + state.pace_u + carry
        cond_sd = sigma * math.sqrt(1.0 - phi * phi)

    y = _trunc_normal_upper(rng, cond_mean, cond_sd, y_max)

    state.prev_eta = y - (mu + state.pace_u)
    state.prev_sigma = sigma
    return float(t_min + math.exp(y))


def _deep_merge(base: dict, over: dict) -> dict:
    """Recursive dict merge (YAML overrides over TIMING_DEFAULTS)."""
    out = dict(base)
    for k, v in over.items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out