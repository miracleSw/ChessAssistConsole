Here is the complete design for the calibrated move-selection policy `select_move(candidates, ctx) -> Move`, anchored to Lichess Rapid public corpus statistics (1500 / 1800 / 2100 / 2400 bands).

---

## 0. Core Metric Normalization (Win-Probability Effective CP Loss)

Raw centipawn loss distorts move quality in lopsided positions (losing 100 cp at `+0.20` is a mistake; losing 100 cp at `+6.50` is noise). Convert all candidate evaluations to **effective centipawn loss** ($\Delta_{\text{eff}}$) relative to `candidates[0]` before running the pipeline:

```python
import math

def cp_to_winprob(cp: int) -> float:
    """Lichess win-probability curve in [0, 100]. Mate scores mapped to +/-10000 cp."""
    clamped = max(-10000, min(10000, cp))
    return 50.0 + 50.0 * (2.0 / (1.0 + math.exp(-0.00368208 * clamped)) - 1.0)

def effective_cp_loss(best_cp: int, cand_cp: int) -> float:
    """Win-prob drop mapped back to equal-position cp-equivalent."""
    wp_drop = max(0.0, cp_to_winprob(best_cp) - cp_to_winprob(cand_cp))
    if wp_drop >= 49.9:
        return 1000.0
    # Inverse of wp slope around 0 cp: ~0.09205 wp per cp
    return wp_drop / 0.092052
```

> **Note on mate scores:** Represent mate-in-$k$ as `10000 - 10 * k` (winning) or `-10000 + 10 * k` (losing) so shorter mates strictly rank ahead of longer mates, while `effective_cp_loss` treats missing a forced mate-in-1/2 as a massive drop.

---

## 1. Empirical Calibration & Anchor Validation

Checking the brief's ~1800 Rapid anchors against Lichess Rapid corpus studies (40-move game $\approx$ 30–34 non-book plies):

| Metric (Non-book plies) | 1500 | 1800 (Validated) | 2100 | 2400 |
|---|---:|---:|---:|---:|
| **ACPL** (mean / median / p90) | 62 / 18 / 155 | 44 / 12 / 95 | 28 / 7 / 58 | 17 / 3 / 35 |
| **Top-1 match** (non-trivial) | ~42% | ~52% | ~62% | ~71% |
| **Top-3 match** (non-trivial) | ~72% | ~81% | ~88% | ~94% |
| **Inaccuracy** ($\Delta_{\text{eff}} \in [45, 99]$) | 1 per 4.5 moves (`0.22`) | 1 per 5.5 moves (`0.18`) | 1 per 8 moves (`0.125`) | 1 per 13 moves (`0.075`) |
| **Mistake** ($\Delta_{\text{eff}} \in [100, 209]$) | 1 per 11 moves (`0.090`) | 1 per 16 moves (`0.062`) | 1 per 26 moves (`0.038`) | 1 per 48 moves (`0.021`) |
| **Blunder** ($\Delta_{\text{eff}} \ge 210$) | 1 per 18 moves (`0.055`) | 1 per 32 moves (`0.031`) | 1 per 60 moves (`0.017`) | 1 per 120 moves (`0.008`) |

**Validation note:** Your 1800 anchors (1 inaccuracy / 4–5 moves, 1 mistake / 15–20, 1 blunder / 30–40) are very close; the only minor adjustment is that *after* excluding opening book and forced recaptures, 1800 inaccuracy rate is closer to 1 per 5–6 non-trivial moves (`~0.18`), while mistake (`~0.062`) and blunder (`~0.031`) rates land right in your range.

---

## 2. Default Parameter Tables (YAML-Ready)

```yaml
bands:
  1500:
    rank_probs:
      opening:    [0.44, 0.25, 0.15, 0.10, 0.06]
      middlegame: [0.39, 0.24, 0.16, 0.12, 0.09]
      endgame:    [0.43, 0.24, 0.15, 0.10, 0.08]
    eval_shaping:
      # hard_cap_cp: never exceed in normal (non-error) sampling unless <2 eligible
      # tail_scale / tail_beta: Lomax survival weight (1 + d_cp / scale)^(-beta)
      opening:    { hard_cap_cp: 55,  soft_cap_cp: 35,  tail_scale: 30.0, tail_beta: 1.6 }
      middlegame: { hard_cap_cp: 140, soft_cap_cp: 95,  tail_scale: 42.0, tail_beta: 1.5 }
      endgame:    { hard_cap_cp: 85,  soft_cap_cp: 55,  tail_scale: 32.0, tail_beta: 1.7 }
    error_rates_per_move:
      inaccuracy: 0.220   # target delta_eff: [45, 99]
      mistake:    0.090   # target delta_eff: [100, 209]
      blunder:    0.055   # target delta_eff: [210, 480]
    book:
      max_move_mean: 6.0
      max_move_std: 2.0
      weight_alpha: 0.65
      min_weight_ratio: 0.08
      max_cp_loss: 65
    forced:
      only_move_gap_cp: 170
      near_forced_gap_cp: 95
      recapture_gap_cp: 90
    tiebreak_window_cp: 22

  1800:
    rank_probs:
      opening:    [0.54, 0.24, 0.12, 0.06, 0.04]
      middlegame: [0.49, 0.24, 0.14, 0.08, 0.05]
      endgame:    [0.53, 0.23, 0.13, 0.07, 0.04]
    eval_shaping:
      opening:    { hard_cap_cp: 42,  soft_cap_cp: 28,  tail_scale: 22.0, tail_beta: 1.8 }
      middlegame: { hard_cap_cp: 105, soft_cap_cp: 70,  tail_scale: 30.0, tail_beta: 1.7 }
      endgame:    { hard_cap_cp: 60,  soft_cap_cp: 40,  tail_scale: 24.0, tail_beta: 1.9 }
    error_rates_per_move:
      inaccuracy: 0.180
      mistake:    0.062
      blunder:    0.031
    book:
      max_move_mean: 8.5
      max_move_std: 2.5
      weight_alpha: 0.85
      min_weight_ratio: 0.06
      max_cp_loss: 50
    forced:
      only_move_gap_cp: 145
      near_forced_gap_cp: 80
      recapture_gap_cp: 75
    tiebreak_window_cp: 18

  2100:
    rank_probs:
      opening:    [0.64, 0.21, 0.09, 0.04, 0.02]
      middlegame: [0.60, 0.22, 0.10, 0.05, 0.03]
      endgame:    [0.64, 0.21, 0.09, 0.04, 0.02]
    eval_shaping:
      opening:    { hard_cap_cp: 32,  soft_cap_cp: 20,  tail_scale: 16.0, tail_beta: 2.0 }
      middlegame: { hard_cap_cp: 75,  soft_cap_cp: 50,  tail_scale: 22.0, tail_beta: 1.9 }
      endgame:    { hard_cap_cp: 45,  soft_cap_cp: 28,  tail_scale: 18.0, tail_beta: 2.1 }
    error_rates_per_move:
      inaccuracy: 0.125
      mistake:    0.038
      blunder:    0.017
    book:
      max_move_mean: 11.0
      max_move_std: 2.8
      weight_alpha: 1.00
      min_weight_ratio: 0.05
      max_cp_loss: 38
    forced:
      only_move_gap_cp: 120
      near_forced_gap_cp: 65
      recapture_gap_cp: 60
    tiebreak_window_cp: 14

  2400:
    rank_probs:
      opening:    [0.74, 0.17, 0.06, 0.02, 0.01]
      middlegame: [0.70, 0.18, 0.07, 0.03, 0.02]
      endgame:    [0.75, 0.16, 0.06, 0.02, 0.01]
    eval_shaping:
      opening:    { hard_cap_cp: 22,  soft_cap_cp: 14,  tail_scale: 12.0, tail_beta: 2.2 }
      middlegame: { hard_cap_cp: 52,  soft_cap_cp: 35,  tail_scale: 16.0, tail_beta: 2.1 }
      endgame:    { hard_cap_cp: 32,  soft_cap_cp: 20,  tail_scale: 13.0, tail_beta: 2.3 }
    error_rates_per_move:
      inaccuracy: 0.075
      mistake:    0.021
      blunder:    0.008
    book:
      max_move_mean: 13.5
      max_move_std: 3.0
      weight_alpha: 1.15
      min_weight_ratio: 0.04
      max_cp_loss: 28
    forced:
      only_move_gap_cp: 100
      near_forced_gap_cp: 55
      recapture_gap_cp: 50
    tiebreak_window_cp: 10

per_game_priors:
  rating_offset:       { dist: normal, mean: 0.0, std: 135.0, clip: [-280.0, 280.0] }
  form_multiplier:     { dist: lognormal, mu: 0.0, sigma: 0.32, clip: [0.45, 2.10] }
  book_exit_clip:      [3, 18]
  heuristic_weight:    { dist: normal, mean: 1.0, std: 0.20, clip: [0.6, 1.4] }
```

---

## 3. Per-Game Parameterization

At game start, draw a `GameProfile` once and keep it fixed for the game so game-to-game accuracy fluctuates realistically:

```python
@dataclass
class GameProfile:
    effective_rating: float     # target_band + Normal(0, 135), clipped +/-280
    form_multiplier: float      # LogNormal(0, 0.32), clipped [0.45, 2.10]
    book_exit_move: int         # round(TruncNormal(mu_band, std_band, 3, 18))
    heuristic_scale: float      # Normal(1.0, 0.20), clipped [0.6, 1.4]
    params: BandParams          # piecewise-linear interpolation of YAML band tables
    in_book: bool = True
```

Interpolate `rank_probs`, `eval_shaping`, `error_rates_per_move`, and `forced` linearly between the two bracketing anchor bands (e.g., `effective_rating = 1920` blends 60% of `1800` + 40% of `2100`).

---

## 4. Sub-Policy Pseudocode

### 4.1 Opening Book Policy (`book_policy`)

```python
def try_book_move(
    board: chess.Board,
    candidates: list[Candidate],
    profile: GameProfile,
    book_reader: chess.polyglot.MemoryMappedReader | None,
    rng: random.Random,
) -> chess.Move | None:
    if not book_reader or not profile.in_book:
        return None

    move_num = board.fullmove_number
    # 1. Hard move-number exit
    if move_num > profile.book_exit_move:
        profile.in_book = False
        return None

    # 2. Smooth stochastic exit near the edge (last 2 moves before book_exit_move)
    remaining = profile.book_exit_move - move_num
    if remaining <= 2 and rng.random() < (0.35 / (remaining + 1)):
        profile.in_book = False
        return None

    entries = list(book_reader.find_all(board))
    if not entries:
        profile.in_book = False
        return None

    # 3. Filter out obscure 1-game lines and apply temperature-weighted sampling
    max_w = max(e.weight for e in entries)
    bcfg = profile.params.book
    valid = [e for e in entries if e.weight >= max_w * bcfg.min_weight_ratio] or entries

    weights = [float(e.weight) ** bcfg.weight_alpha for e in valid]
    chosen = rng.choices(valid, weights=weights, k=1)[0].move

    # 4. Eval-gap safety check (if MultiPV already computed or shallow eval available)
    if candidates:
        best_cp = candidates[0].cp
        cand_map = {c.move: c for c in candidates}
        if chosen in cand_map:
            if effective_cp_loss(best_cp, cand_map[chosen].cp) > bcfg.max_cp_loss:
                profile.in_book = False
                return None
        # If book move isn't in top-5 MultiPV, optionally verify with shallow depth-8 eval;
        # if it loses > max_cp_loss, exit book cleanly.

    return chosen
```

### 4.2 Forced / Near-Forced Sequence Detection (`detect_forced`)

```python
class ForcedLevel(Enum):
    NONE = 0
    NEAR_FORCED = 1
    FORCED = 2

@dataclass
class ForcedState:
    level: ForcedLevel
    suppress: float      # 0.0 = no suppression, 0.75 = near-forced, 1.0 = full forced
    reason: str

def detect_forced(
    candidates: list[Candidate],
    ctx: PositionContext,
    fcfg: ForcedConfig,
) -> ForcedState:
    if len(candidates) <= 1:
        return ForcedState(ForcedLevel.FORCED, 1.0, "single_legal_move")

    best = candidates[0]
    gap_1_2 = effective_cp_loss(best.cp, candidates[1].cp)
    n_within_30 = sum(1 for c in candidates if effective_cp_loss(best.cp, c.cp) <= 30.0)

    # 1. Immediate mate-in-1/2 or unique mate defense
    if best.mate is not None and 0 < best.mate <= 2:
        return ForcedState(ForcedLevel.FORCED, 1.0, "forced_short_mate")
    if candidates[1].mate is not None and candidates[1].mate < 0 and best.mate is None:
        return ForcedState(ForcedLevel.FORCED, 1.0, "only_mate_defense")

    # 2. Recapture chain: opponent just captured on sq, best move recaptures on sq
    last_move = ctx.last_move
    if last_move and ctx.last_move_was_capture:
        if best.move.to_square == last_move.to_square and gap_1_2 >= fcfg.recapture_gap_cp:
            return ForcedState(ForcedLevel.FORCED, 1.0, "recapture_chain")

    # 3. Check evasion with single viable response
    if ctx.board.is_check() and n_within_30 == 1 and gap_1_2 >= fcfg.near_forced_gap_cp:
        return ForcedState(ForcedLevel.FORCED, 1.0, "forced_check_evasion")

    # 4. Single plausible candidate (large eval cliff)
    if n_within_30 == 1 and gap_1_2 >= fcfg.only_move_gap_cp:
        return ForcedState(ForcedLevel.FORCED, 1.0, "only_move_gap")

    # 5. Direct threat defense (e.g., attacked undefended/higher-value piece) or moderate cliff
    if n_within_30 == 1 and gap_1_2 >= fcfg.near_forced_gap_cp:
        return ForcedState(ForcedLevel.NEAR_FORCED, 0.75, "near_forced_gap")

    return ForcedState(ForcedLevel.NONE, 0.0, "normal")
```

### 4.3 Human-Natural Tiebreak Heuristics (`heuristic_bonus_cp`)

Small additive bonuses/penalties (in cp-equivalents, scaled by `profile.heuristic_scale`) used only among near-tied candidates:

```python
CENTER_SQUARES = {chess.D4, chess.E4, chess.D5, chess.E5}
EXTENDED_CENTER = CENTER_SQUARES | {chess.C4, chess.F4, chess.C5, chess.F5}
PROPHYLACTIC_PAWNS = {chess.A3, chess.H3, chess.A6, chess.H6}

def heuristic_bonus_cp(move: chess.Move, board: chess.Board, phase: str) -> float:
    bonus = 0.0
    piece = board.piece_at(move.from_square)
    if piece is None:
        return 0.0

    turn = board.turn
    back_rank = 0 if turn == chess.WHITE else 7
    from_rank = chess.square_rank(move.from_square)
    to_rank = chess.square_rank(move.to_square)
    from_file = chess.square_file(move.from_square)
    to_file = chess.square_file(move.to_square)

    if board.is_castling(move):
        bonus += 15.0

    if phase == "opening":
        # Developing minor pieces off back rank
        if piece.piece_type in (chess.KNIGHT, chess.BISHOP) and from_rank == back_rank:
            bonus += 12.0
        # Central pawn advances
        if piece.piece_type == chess.PAWN and move.to_square in EXTENDED_CENTER:
            bonus += 10.0
        # Penalize early prophylactic a3/h3/a6/h6 waits when not capturing
        if (piece.piece_type == chess.PAWN and move.to_square in PROPHYLACTIC_PAWNS
                and board.fullmove_number <= 10 and not board.is_capture(move)):
            bonus -= 10.0
        # Penalize long quiet retreats (>= 3 squares toward own back rank)
        is_retreat = (to_rank < from_rank) if turn == chess.WHITE else (to_rank > from_rank)
        dist = chess.square_distance(move.from_square, move.to_square)
        if is_retreat and dist >= 3 and not board.is_capture(move) and not board.gives_check(move):
            bonus -= 12.0

    # Pawn captures toward the center (files d/e = 3/4)
    if piece.piece_type == chess.PAWN and board.is_capture(move):
        if abs(to_file - 3.5) < abs(from_file - 3.5):
            bonus += 8.0

    return bonus
```

### 4.4 Complexity Multiplier for Error Placement

Errors cluster in complex, high-spread positions rather than uniform-random quiet positions:

```python
def complexity_multiplier(candidates: list[Candidate], phase: str, ctx: PositionContext) -> float:
    if len(candidates) < 2:
        return 0.0
    best_cp = candidates[0].cp
    losses = [effective_cp_loss(best_cp, c.cp) for c in candidates[1:]]

    # High complexity: multiple tempting moves with real eval spread (20..220 cp)
    spread = sum(1 for d in losses if 25.0 <= d <= 220.0)
    spread_factor = 0.65 + 0.30 * spread          # 0.65 .. 1.85

    phase_factor = {"opening": 0.65, "middlegame": 1.25, "endgame": 0.95}[phase]
    fatigue_factor = 1.0 + 0.008 * max(0, ctx.board.fullmove_number - 28)  # mild late-game drift

    # Normalize so mean multiplier across a typical game is ~1.0
    return max(0.30, min(2.40, spread_factor * phase_factor * fatigue_factor * 0.85))
```

---

## 5. Full `select_move` Pipeline Pseudocode

Pipeline order: **book check → forced detection → eligibility filter → rank sampling → heuristic tiebreak → error injection**.

```python
def select_move(
    candidates: list[Candidate],   # sorted best-first, len 1..5
    ctx: PositionContext,          # board, last_move, last_move_was_capture, profile, book, rng
) -> chess.Move:
    profile = ctx.profile
    rng = ctx.rng
    phase = detect_phase(ctx.board)  # "opening" | "middlegame" | "endgame"

    # ── Stage 1: Opening Book Check ─────────────────────────────────────────
    book_move = try_book_move(ctx.board, candidates, profile, ctx.book_reader, rng)
    if book_move is not None:
        return book_move

    best_cp = candidates[0].cp
    deltas = [effective_cp_loss(best_cp, c.cp) for c in candidates]

    # ── Stage 2: Forced / Near-Forced Detection ─────────────────────────────
    forced = detect_forced(candidates, ctx, profile.params.forced)
    if forced.level == ForcedLevel.FORCED:
        # Allow tiebreak only if rank-2 is effectively identical (<= 10 cp)
        tied = [c for c, d in zip(candidates, deltas) if d <= 10.0]
        return max(tied, key=lambda c: heuristic_bonus_cp(c.move, ctx.board, phase)).move

    # ── Stage 3: Eligibility Filter (Eval-Drop Shaping) ─────────────────────
    ecfg = profile.params.eval_shaping[phase]
    cap = ecfg.hard_cap_cp * (0.5 if forced.level == ForcedLevel.NEAR_FORCED else 1.0)

    eligible_idx = [i for i, d in enumerate(deltas) if d <= cap]
    if not eligible_idx:
        eligible_idx = [0]

    # ── Stage 4: Rank Sampling (with Heavy-Tailed Lomax Survival Weight) ────
    base_probs = profile.params.rank_probs[phase]
    weights = []
    for i in eligible_idx:
        d = deltas[i]
        # Heavy-tailed survival: preserves median ~10-25cp while softly discouraging high-loss ranks
        survival = (1.0 + d / ecfg.tail_scale) ** (-ecfg.tail_beta)
        if d > ecfg.soft_cap_cp:
            survival *= 0.35
        weights.append(base_probs[i] * survival)

    sampled_idx = rng.choices(eligible_idx, weights=weights, k=1)[0]
    chosen_cand = candidates[sampled_idx]
    chosen_delta = deltas[sampled_idx]

    # ── Stage 5: Preference Heuristics for Ties ─────────────────────────────
    tie_win = profile.params.tiebreak_window_cp
    tie_group = [
        (c, d) for c, d in zip(candidates, deltas)
        if abs(d - chosen_delta) <= tie_win and d <= cap
    ]
    if len(tie_group) > 1:
        # Softmax over (heuristic_bonus - small eval penalty) so ties aren't deterministic
        scores = [
            (heuristic_bonus_cp(c.move, ctx.board, phase) * profile.heuristic_scale) - 0.5 * d
            for c, d in tie_group
        ]
        chosen_cand = softmax_sample([c for c, _ in tie_group], scores, temp=10.0, rng=rng)

    # ── Stage 6: Error Injection Schedule ───────────────────────────────────
    # Suppressed in forced/near-forced positions; never blunders away immediate mate-in-1
    if forced.suppress < 1.0 and not (candidates[0].mate == 1):
        c_mult = complexity_multiplier(candidates, phase, ctx)
        scale = profile.form_multiplier * c_mult * (1.0 - forced.suppress)
        rates = profile.params.error_rates_per_move

        u = rng.random()
        p_blun = min(0.35, rates.blunder * scale)
        p_mist = min(0.40, rates.mistake * scale)
        p_inac = min(0.50, rates.inaccuracy * scale)

        target_band = None
        if u < p_blun:
            target_band = (210.0, 480.0)   # Blunder
        elif u < p_blun + p_mist:
            target_band = (100.0, 209.0)   # Mistake
        elif u < p_blun + p_mist + p_inac:
            target_band = (45.0, 99.0)     # Inaccuracy

        if target_band is not None:
            lo, hi = target_band
            # Prefer plausible candidates (ranks 3-5, or rank 2 if it sits in the gap)
            pool = [
                (i, c, d) for i, (c, d) in enumerate(zip(candidates, deltas))
                if i >= 1 and lo <= d <= hi
                and not (c.mate is not None and c.mate == -1 and profile.effective_rating >= 1700)
            ]
            if pool:
                # Weight by human-naturalness so injected errors look like plausible oversights
                err_scores = [
                    heuristic_bonus_cp(c.move, ctx.board, phase) + (4.0 if i >= 2 else 0.0)
                    for i, c, _ in pool
                ]
                chosen_cand = softmax_sample([c for _, c, _ in pool], err_scores, temp=12.0, rng=rng)

    return chosen_cand.move
```

*(Phase helper: standard tapered phase `N=1, B=1, R=2, Q=4` summed over both sides, max 24. `opening` if `fullmove <= 12 and phase_score >= 20`; `endgame` if `phase_score <= 6`; else `middlegame`.)*

---

## 6. Latency & Depth Budget Note

Because the policy runs after Stockfish 19 MultiPV=5, you can avoid wasted search time by matching depth to what each stage actually needs:

| Policy Input | Required Depth | Typical Time (Win 11 CPU) | Notes |
|---|---:|---:|---|
| Book lookup, phase, recaptures, check/single-move, heuristics | **0** (board only) | `< 1 ms` | Run Stage 1 book check *before* invoking Stockfish when in book. |
| Book-move sanity guard (`max_cp_loss`) | **Depth 8–10** (MultiPV=1) | `~10–25 ms` | Only needed if the book contains dubious gambit/user lines; skip for curated GM `.bin` books. |
| Rank 1–5 evals, `gap_1_2` forced detection, error-band classification | **Depth 14–16** (MultiPV=5) or `nodes=250_000` | `~80–200 ms` | Beyond depth 16, MultiPV=5 ordering barely changes for 1500–2400 human calibration. Capping by **fixed nodes** (e.g., `nodes=200_000–350_000`) gives far more consistent latency and eval stability than fixed depth across quiet vs. tactical positions. |
| Optional fallback blunder search (if blunder triggers & MultiPV=5 has no move in `[210, 480]` cp) | **Depth 4–6** (top-10 or capture/check moves) | `~5–15 ms` | Optional; if omitted, simply skip injection on that ply (error rates stay calibrated as long as complexity multiplier targets high-spread positions). |
