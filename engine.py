"""Stockfish UCI wrapper with MultiPV analysis.

Provides ranked candidate moves + evaluations for a position, used by the
humanizer to pick a human-plausible move.
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Optional

import chess
import chess.engine

log = logging.getLogger("crawl.engine")


@dataclass(frozen=True)
class Candidate:
    """One MultiPV line for the position being analyzed."""

    multipv: int          # 1-based rank (1 = engine's best)
    move: chess.Move
    san: str
    cp: float             # eval in centipawns, WHITE perspective
    mate: Optional[int]   # mate in N (white perspective), if forced
    depth: int

    @property
    def score_white(self) -> float:
        """Eval from white's point of view; mate scored as +-30000-ish."""
        if self.mate is not None:
            return 30000.0 - abs(self.mate) if self.cp > 0 else -30000.0 + abs(self.mate)
        return self.cp


def _info_to_candidate(info: chess.engine.InfoDict, board: chess.Board) -> Optional[Candidate]:
    pv = info.get("pv")
    if not pv:
        return None
    move = pv[0]
    score: chess.engine.Score = info["score"]
    # Normalise to white perspective (analysis runs from side-to-move POV).
    white_score = score.white()
    if white_score.is_mate():
        mate: Optional[int] = white_score.mate()
        cp = (30000.0 - abs(mate)) if mate > 0 else (-30000.0 + abs(mate))
    else:
        mate = None
        cp = float(white_score.score())
    return Candidate(
        multipv=int(info.get("multipv", 1)),
        move=move,
        san=board.san(move),
        cp=cp,
        mate=mate,
        depth=int(info.get("depth", 0)),
    )


class StockfishEngine:
    """Long-lived Stockfish process for repeated position analysis."""

    def __init__(
        self,
        path: str,
        threads: int = 2,
        hash_mb: int = 256,
        multipv: int = 5,
    ) -> None:
        self._multipv = multipv
        self._engine = chess.engine.SimpleEngine.popen_uci(path)
        try:
            # NOTE: MultiPV is a python-chess MANAGED option - it must be passed
            # per-analysis via analyse(..., multipv=N), not via configure().
            self._engine.configure(
                {
                    "Threads": threads,
                    "Hash": hash_mb,
                    "SyzygyPath": "",
                }
            )
            self._options = dict(self._engine.id)
        except Exception:
            # don't leak the engine (its asyncio thread is non-daemon and
            # would block interpreter shutdown)
            try:
                self._engine.quit()
            except Exception:  # noqa: BLE001
                pass
            raise
        log.info("stockfish ready: %s", self._options.get("name", "?"))

    @property
    def name(self) -> str:
        return str(self._options.get("name", "stockfish"))

    def analyse(
        self,
        board: chess.Board,
        depth: Optional[int] = None,
        movetime: Optional[float] = None,
        nodes: Optional[int] = None,
    ) -> list[Candidate]:
        """Analyse `board`, returning up to MultiPV candidates sorted by rank.

        Latency priority: node cap (most consistent across quiet/tactical
        positions) > explicit movetime > explicit depth.
        """
        if nodes:
            limit = chess.engine.Limit(nodes=nodes)
        elif depth is not None:
            limit = chess.engine.Limit(depth=depth)
        elif movetime is not None:
            limit = chess.engine.Limit(time=movetime)
        else:
            limit = chess.engine.Limit(nodes=250000)

        result = self._engine.analyse(board, limit, multipv=self._multipv)
        infos: list[chess.engine.InfoDict]
        if isinstance(result, list):
            infos = result
        else:
            infos = [result]

        candidates = [c for c in (_info_to_candidate(i, board) for i in infos) if c is not None]
        candidates.sort(key=lambda c: c.multipv)
        return candidates

    def quit(self) -> None:
        try:
            self._engine.quit()
        except Exception:  # noqa: BLE001 - best effort shutdown
            log.debug("engine quit error", exc_info=True)

    def set_multipv(self, n: int) -> None:
        self._multipv = max(1, min(10, int(n)))

    def shutdown(self, timeout: float = 2.0) -> None:
        """Bounded quit: quit() can block if the pipe is mid-search or the
        child is wedged (python-chess's engine asyncio thread is non-daemon).
        Runs quit on a helper thread and gives up after `timeout`."""
        done = threading.Event()

        def _quit() -> None:
            try:
                self._engine.quit()
            except Exception:  # noqa: BLE001
                log.debug("engine quit error", exc_info=True)
            finally:
                done.set()

        threading.Thread(target=_quit, daemon=True).start()
        if not done.wait(timeout):
            log.warning("engine shutdown timed out after %.1fs", timeout)

    def __del__(self) -> None:
        # Last-resort guard: the engine's asyncio thread is non-daemon, so a
        # leaked engine would block interpreter shutdown. Best effort only.
        try:
            eng = getattr(self, "_engine", None)
            if eng is not None:
                eng.quit()
        except Exception:  # noqa: BLE001
            pass

    def __enter__(self) -> "StockfishEngine":
        return self

    def __exit__(self, *exc) -> None:
        self.quit()