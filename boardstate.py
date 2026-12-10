"""Board state -> chess.Board + move detection by legality-constrained matching.

The capture layer produces 64 piece labels per frame (visual order, row 0 =
screen top): piece symbols, "." empty, "?" unknown/occluded. MoveDetector
converts to python-chess square order (A1=0 .. H8=63), waits for a stable
frame, then matches the observation against every legal move of the
authoritative board (push-and-compare). This subsumes captures, castling, en
passant and promotion dialogs; a geometric diff resolver remains as a fallback
when classification noise defeats exact match.

Square conventions:
- python-chess order: A1=0 .. H8=63 (rank*8 + file).
- visual order: row-major screen tiles, row 0 = top of the board widget.
  White-bottom: visual(0,0) = a8; black-bottom: visual(0,0) = h1.
- FEN placement string: rank 8 first, file a first (== visual order when
  white is at the bottom).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

import chess

log = logging.getLogger("crawl.board")

Placement = list[Optional[str]]  # 64 entries, python-chess order (0 = a1 ... 63 = h8)
PROMO_MAP = {"Q": chess.QUEEN, "R": chess.ROOK, "B": chess.BISHOP, "N": chess.KNIGHT}
MAX_UNKNOWN = 3            # more unknown squares => board occluded, skip frame
LEGAL_MIN_SCORE = 0.54     # min top-3 score for a changed square under disambiguation
LEGAL_MIN_MARGIN = 0.08    # min score gap over the runner-up legal move


def vis_to_chess(sq_vis: int, orientation: str) -> int:
    """Visual tile index (row 0 = screen top) -> python-chess square."""
    r, c = divmod(sq_vis, 8)
    chess_sq = (7 - r) * 8 + c          # white at the bottom
    return chess_sq if orientation == "w" else 63 - chess_sq


def chess_to_vis(chess_sq: int, orientation: str) -> int:
    """python-chess square -> visual tile index."""
    r, c = divmod(chess_sq, 8)
    vis = (7 - r) * 8 + c
    return vis if orientation == "w" else 63 - vis


def to_chess_order(placement_visual: Placement, orientation: str) -> Placement:
    out: Placement = [None] * 64
    for v in range(64):
        out[vis_to_chess(v, orientation)] = placement_visual[v]
    return out


def to_visual_order(placement_chess: Placement, orientation: str) -> Placement:
    out: Placement = [None] * 64
    for s in range(64):
        out[chess_to_vis(s, orientation)] = placement_chess[s]
    return out


def placement_to_fen(placement: Placement) -> str:
    """python-chess-order placement -> FEN placement string (rank 8 first)."""
    rows = []
    for rank in range(7, -1, -1):
        row, skip = "", 0
        for file in range(8):
            piece = placement[rank * 8 + file]
            if piece is None:
                skip += 1
            else:
                if skip:
                    row += str(skip)
                    skip = 0
                row += piece
        if skip:
            row += str(skip)
        rows.append(row)
    return "/".join(rows)


def is_start_position(placement: Placement) -> bool:
    start = chess.Board()
    for sq in chess.SQUARES:
        piece = start.piece_at(sq)
        if placement[sq] != (piece.symbol() if piece else None):
            return False
    return True


def is_180_flip(prev_visual: Placement, obs_visual: Placement,
                min_pieces: int = 6, min_ratio: float = 0.85) -> bool:
    """Detect a mid-game board flip (180-degree rotation, same pieces).

    NB: visual labels use "." for empty squares - both sentinels must be
    excluded or sparse late-game boards false-flip on "."->"." matches.
    """
    occupied = [sq for sq in range(64) if prev_visual[sq] not in (None, ".", "?")]
    if len(occupied) < min_pieces:
        return False
    matches = sum(1 for sq in occupied if obs_visual[63 - sq] == prev_visual[sq])
    return matches / len(occupied) >= min_ratio


@dataclass
class MoveEvent:
    move: chess.Move
    san: str
    by_me: bool
    ply: int
    board_before: chess.Board
    board_after: chess.Board


class MoveDetector:
    """Authoritative chess.Board + stable-frame move matching."""

    def __init__(self, my_color: str = "w") -> None:
        self.my_color = chess.WHITE if my_color == "w" else chess.BLACK
        self._orientation = "w"
        self.board = chess.Board()
        self.history: list[chess.Move] = []
        self.last_event: Optional[MoveEvent] = None
        self._obs: Optional[Placement] = None
        self._stable = 0
        self.settled_idle = False

    # -- public API -------------------------------------------------------------

    def seed(self, placement: Optional[Placement] = None,
             fen: Optional[str] = None) -> None:
        """Reset to game start (or a known position given as FEN/placement)."""
        if fen:
            self.board = chess.Board(fen)
        elif placement:
            self.board = chess.Board(fen=placement_to_fen(placement) + " w KQkq - 0 1")
        else:
            self.board = chess.Board()
        self.history = []
        self.last_event = None
        self._obs = None
        self._stable = 0

    def invalidate(self) -> None:
        """Drop the tracked observation (e.g. after a board flip)."""
        self._obs = None
        self._stable = 0
        self.settled_idle = False

    def invalidate(self) -> None:
        """Drop the tracked observation (e.g. after a board flip)."""
        self._obs = None
        self._stable = 0
        self.settled_idle = False
    def update(self, obs_visual: Placement, settle_frames: int = 3) -> Optional[MoveEvent]:
        """Feed a frame's visual-order placement; returns a MoveEvent when the
        position has been stable for `settle_frames` frames and a unique legal
        move explains the change."""
        events = self.update_many(obs_visual, settle_frames=settle_frames)
        return events[-1] if events else None

    def update_many(self, obs_visual: Placement, settle_frames: int = 3) -> list[MoveEvent]:
        """Like update(), but also catches fast 2-ply pairs (e.g. instant bot reply
        or premove landing inside one settle window) and returns all committed events."""
        raw = to_chess_order(obs_visual, self._orientation_hint())
        obs: Placement = [None if p == "." else p for p in raw]
        unknown = sum(1 for p in obs if p == "?")

        if self._obs is not None and obs == self._obs:
            self._stable += 1
        else:
            self._obs = obs
            self._stable = 1
            self.settled_idle = False
            return []
        if self._stable < settle_frames:
            return []
        if unknown > MAX_UNKNOWN:
            log.debug("board occluded (%d unknown squares)", unknown)
            return []

        events = self._match_and_commit_many(obs, unknown)
        if not events:
            # allow one more settle window before giving up on this diff
            self._stable = settle_frames - 1
        return events

    def set_orientation(self, orientation: str) -> None:
        self._orientation = orientation

    def _orientation_hint(self) -> str:
        return self._orientation

    # -- matching -----------------------------------------------------------------

    def _match_and_commit_many(self, obs: Placement, unknown: int = 0) -> list[MoveEvent]:
        ev = self._match_and_commit(obs)
        if ev is not None:
            return [ev]
        if unknown == 0 and not self.settled_idle:
            pair = self._resolve_two_ply(obs)
            if pair is not None:
                m1, m2 = pair
                e1 = self._commit(m1)
                e2 = self._commit(m2)
                log.info("caught fast 2-ply pair: %s + %s", e1.san, e2.san)
                return [e1, e2]
        return []

    def _resolve_two_ply(self, obs: Placement) -> Optional[tuple[chess.Move, chess.Move]]:
        """O(1)-bitboard 2-ply search catching fast bot replies or premoves."""
        tw = tb = tp = tn = tc = tr = tq = tk = 0
        for sq, sym in enumerate(obs):
            if sym is None:
                continue
            bit = 1 << sq
            if sym.isupper():
                tw |= bit
            else:
                tb |= bit
            lo = sym.lower()
            if lo == "p": tp |= bit
            elif lo == "n": tn |= bit
            elif lo == "b": tc |= bit
            elif lo == "r": tr |= bit
            elif lo == "q": tq |= bit
            elif lo == "k": tk |= bit
            else: return None

        board = self.board.copy(stack=False)
        hits: list[tuple[chess.Move, chess.Move]] = []
        for m1 in list(board.legal_moves):
            board.push(m1)
            for m2 in list(board.legal_moves):
                board.push(m2)
                if (board.occupied_co[chess.WHITE] == tw
                        and board.occupied_co[chess.BLACK] == tb
                        and board.pawns == tp
                        and board.knights == tn
                        and board.bishops == tc
                        and board.rooks == tr
                        and board.queens == tq
                        and board.kings == tk):
                    hits.append((m1, m2))
                    board.pop()
                    if len(hits) > 2:
                        board.pop()
                        return hits[0]
                    continue
                board.pop()
            board.pop()
        if hits:
            return hits[0]
        return None

    def _match_and_commit(self, obs: Placement) -> Optional[MoveEvent]:
        board = self.board
        cur_placement = [board.piece_at(sq).symbol() if board.piece_at(sq) else None
                         for sq in range(64)]

        changed = [sq for sq in range(64)
                   if (cur_placement[sq] or ".") != (obs[sq] or ".") and obs[sq] != "?"]
        if not changed:
            self.settled_idle = True
            return None
        self.settled_idle = False

        candidates: list[tuple[float, chess.Move]] = []
        for move in board.legal_moves:
            expected = board.copy(stack=False)
            expected.push(move)
            valid = True
            score_sum = 0.0
            for sq in range(64):
                o = obs[sq]
                if o == "?":
                    continue
                e_sym = expected.piece_at(sq)
                e = e_sym.symbol() if e_sym else None
                if e != o:
                    valid = False
                    break
                if sq in changed or (cur_placement[sq] or ".") != (e or "."):
                    # affected square: use prediction confidence if available
                    score_sum += 1.0
            if valid:
                # prefer moves whose affected squares were confident
                candidates.append((score_sum, move))

        if not candidates:
            log.debug("no legal match; changed=%s -> geometric fallback",
                      [chess.square_name(sq) for sq in changed])
            move = self._resolve_geometric(obs, changed)
            if move is not None and move in board.legal_moves:
                candidates = [(1.0, move)]
            else:
                return None

        if len(candidates) > 1:
            candidates.sort(key=lambda t: t[0], reverse=True)
            # all score 1.0 under exact matching; disambiguate by promotion
            # piece or by prediction top-3 when provided
            top = candidates[0]
            runner = candidates[1]
            if top[0] - runner[0] < LEGAL_MIN_MARGIN:
                best = self._disambiguate(top[1], runner[1], obs)
                if best is None:
                    log.debug("ambiguous moves: %s vs %s - waiting",
                              top[1], runner[1])
                    return None
                chosen = best
            else:
                chosen = top[1]
        else:
            chosen = candidates[0][1]

        return self._commit(chosen)

    def _disambiguate(self, a: chess.Move, b: chess.Move, obs: Placement) -> Optional[chess.Move]:
        """Two legal moves explain the frame (e.g. promotion Q vs R with the
        dialog still open). Pick the one whose affected squares agree with the
        observation; if both still agree, wait for more frames."""
        board = self.board
        ea = board.copy(stack=False); ea.push(a)
        eb = board.copy(stack=False); eb.push(b)
        diff_squares = [sq for sq in range(64)
                        if (ea.piece_at(sq).symbol() if ea.piece_at(sq) else None) !=
                           (eb.piece_at(sq).symbol() if eb.piece_at(sq) else None)]
        # squares that differ between the two candidates and are known in obs
        informative = [sq for sq in diff_squares if obs[sq] not in (None, "?")]
        if not informative:
            return None  # dialog open; wait for the pick to land
        for sq in informative:
            sa = ea.piece_at(sq); sb = eb.piece_at(sq)
            if sa and sa.symbol() == obs[sq]:
                return a
            if sb and sb.symbol() == obs[sq]:
                return b
        return None

    def _resolve_geometric(self, obs: Placement, changed: list[int]) -> Optional[chess.Move]:
        """Fallback: geometric diff resolution (used when classification noise
        defeats exact legal matching)."""
        board = self.board
        prev = [board.piece_at(sq).symbol() if board.piece_at(sq) else None
                for sq in range(64)]
        vanished = [sq for sq in changed if prev[sq] and not obs[sq]]
        appeared = [sq for sq in changed if not prev[sq] and obs[sq]]
        swapped = [sq for sq in changed if prev[sq] and obs[sq]]

        # castling: king vanished + king appeared two files over
        for kf in vanished:
            if prev[kf] in ("K", "k"):
                for kt in appeared + swapped:
                    if obs[kt] in ("K", "k") and \
                            chess.square_rank(kt) == chess.square_rank(kf) and \
                            abs(chess.square_file(kt) - chess.square_file(kf)) == 2:
                        return chess.Move(kf, kt)

        if len(vanished) == 1:
            f = vanished[0]
            piece = prev[f]
            dsts = appeared + swapped
            if len(dsts) >= 1:
                t = dsts[0]
                if piece in ("P", "p") and chess.square_rank(t) in (0, 7):
                    new = obs[t]
                    if new in PROMO_MAP:
                        return chess.Move(f, t, promotion=PROMO_MAP[new])
                return chess.Move(f, t)
            # promotion dialog: pawn vanished, nothing landed yet
            if piece in ("P", "p"):
                fr = chess.square_rank(f)
                if fr in (1, 6):
                    log.debug("promotion pending from %s", chess.square_name(f))
        return None

    # -- commit ---------------------------------------------------------------------

    def _commit(self, move: chess.Move) -> MoveEvent:
        board = self.board
        before = board.copy(stack=False)
        mover_color = board.turn
        try:
            san = board.san(move)
        except Exception:  # noqa: BLE001
            san = move.uci()
        board.push(move)
        self.history.append(move)
        by_me = mover_color == self.my_color
        event = MoveEvent(move=move, san=san, by_me=by_me, ply=len(self.history),
                          board_before=before, board_after=board.copy(stack=False))
        self.last_event = event
        log.info("ply %d: %s (%s) by %s", event.ply, san, move.uci(),
                 "me" if by_me else "opponent")
        return event