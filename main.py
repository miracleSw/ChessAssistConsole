"""crawl - CLI dispatcher: run / serve / peek / calibrate / selftest.

The assist loop itself lives in service.py (AssistService worker thread);
`run` drives it headless with a NullEventSink, `serve` hosts it behind the
FastAPI console. Both call set_dpi_awareness() once at process entry.
"""
from __future__ import annotations

import logging
import os
import signal
import sys
import threading
import time
from typing import Optional

import chess
import numpy as np

from boardstate import (
    MoveDetector, chess_to_vis, is_180_flip, is_start_position,
    to_chess_order, to_visual_order,
)
from capture import BoardLocator, BoardReader, PieceClassifier
from config import Config, load_config, resolve_project_path
from engine import StockfishEngine
from humanizer import (
    TIMING_DEFAULTS, ForcedLevel, GameTimeState, PositionContext, _deep_merge,
    detect_forced, detect_phase, effective_cp_loss, make_game_profile,
    sample_think_time, select_move, to_pov,
)
from input_sim import set_dpi_awareness
from service import AssistService, NullEventSink, load_calibration
from trajectories import generate_click_path, generate_drag_path

log = logging.getLogger("crawl")

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
CALIB_FILE = os.path.join(PROJECT_ROOT, "calibration.json")
CONFIG_PATH = os.path.join(PROJECT_ROOT, "config.yaml")


# --------------------------------------------------------------------------- #
# run (headless) / serve (console)
# --------------------------------------------------------------------------- #

def cmd_run(cfg: Config) -> int:
    set_dpi_awareness()
    calib = load_calibration(CALIB_FILE)
    if not calib:
        log.error("no calibration found - run: python main.py calibrate")
        return 2
    os.makedirs(os.path.join(PROJECT_ROOT, "logs"), exist_ok=True)
    service = AssistService(cfg, CONFIG_PATH, CALIB_FILE, NullEventSink(),
                            stats_path=os.path.join(PROJECT_ROOT, "logs", "stats.jsonl"))
    stop = threading.Event()

    def _sig(*_a):
        stop.set()
        service.request_stop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _sig)
        except (ValueError, OSError):
            pass
    try:
        service.start_worker(auto_run=True)
    except Exception as exc:  # noqa: BLE001
        log.error("worker start failed: %r", exc)
        return 2
    log.info("headless run - Ctrl+C to stop")
    try:
        while not stop.is_set():
            time.sleep(0.25)
    except KeyboardInterrupt:
        service.request_stop()
    finally:
        service.stop(timeout=5.0)
    log.info("headless run stopped")
    return 0


def cmd_setup(cfg: Config, target_path: Optional[str] = None, force: bool = False) -> int:
    """Download and extract official Stockfish Windows x86-64 binary if missing."""
    import json
    import shutil
    import urllib.request
    import zipfile

    dest = os.path.abspath(target_path or resolve_project_path(cfg.stockfish.path))
    if os.path.isfile(dest) and not force:
        print(f"Stockfish already installed: {dest}")
        return 0

    os.makedirs(os.path.dirname(dest), exist_ok=True)
    fallback_url = (
        "https://github.com/official-stockfish/Stockfish/releases/latest/download/"
        "stockfish-windows-x86-64-universal.zip"
    )
    dl_url = fallback_url
    asset_name = "stockfish-windows-x86-64-universal.zip"
    try:
        req = urllib.request.Request(
            "https://api.github.com/repos/official-stockfish/Stockfish/releases/latest",
            headers={"User-Agent": "Crawl-Setup"},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            rel = json.loads(resp.read().decode("utf-8"))
        assets = rel.get("assets", [])
        picked = (
            next((a for a in assets if "windows-x86-64-universal.zip" in a.get("name", "").lower()), None)
            or next((a for a in assets if "windows-x86-64" in a.get("name", "").lower() and a.get("name", "").endswith(".zip")), None)
        )
        if picked and picked.get("browser_download_url"):
            dl_url = picked["browser_download_url"]
            asset_name = picked["name"]
            print(f"Found official Stockfish release {rel.get('tag_name', '')}: {asset_name}")
    except Exception as exc:  # noqa: BLE001
        log.debug("GitHub release metadata lookup failed (%r); using direct latest URL", exc)

    tmp_zip = dest + ".download.zip"
    tmp_exe = dest + ".tmp.exe"
    try:
        print(f"Downloading {asset_name} ...")
        req = urllib.request.Request(dl_url, headers={"User-Agent": "Crawl-Setup"})
        with urllib.request.urlopen(req, timeout=60) as resp, open(tmp_zip, "wb") as out:
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            last_pct = -1
            while True:
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
                if total > 0:
                    pct = int(done * 100 / total)
                    if pct >= last_pct + 10 or pct == 100:
                        print(f"  {done / 1048576:.1f} / {total / 1048576:.1f} MB ({pct}%)", flush=True)
                        last_pct = pct

        print("Extracting Stockfish binary ...")
        with zipfile.ZipFile(tmp_zip, "r") as zf:
            exe_members = [m for m in zf.namelist() if m.lower().endswith(".exe")]
            if not exe_members:
                raise RuntimeError("No .exe binary found inside Stockfish archive")
            chosen = next((m for m in exe_members if "universal" in m.lower()), exe_members[0])
            with zf.open(chosen) as src, open(tmp_exe, "wb") as dst:
                shutil.copyfileobj(src, dst)
        os.replace(tmp_exe, dest)
        print(f"Stockfish installed successfully: {dest}")
        return 0
    except Exception as exc:  # noqa: BLE001
        log.error("Stockfish setup failed: %r", exc)
        print(f"[ERROR] Failed to download Stockfish: {exc}")
        print(f"Please download manually from https://stockfishchess.org/download/ and place at:\n  {dest}")
        return 1
    finally:
        for p in (tmp_zip, tmp_exe):
            if os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass


def cmd_serve(cfg: Config, port: int, autostart: bool,
              exit_on_close: bool = False) -> int:
    set_dpi_awareness()
    import uvicorn
    from server import create_app
    os.makedirs(os.path.join(PROJECT_ROOT, "logs"), exist_ok=True)
    srv_ref: dict = {}

    def _request_exit() -> None:
        srv = srv_ref.get("server")
        if srv is not None:
            srv.should_exit = True

    app = create_app(
        cfg, CONFIG_PATH, CALIB_FILE,
        auto_run=autostart,
        exit_on_close=exit_on_close,
        on_shutdown_request=_request_exit,
    )
    server = uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=port, log_level="warning",
    ))
    srv_ref["server"] = server
    log.info("console: http://127.0.0.1:%d%s", port,
             " (auto-exit on window close)" if exit_on_close else "")
    server.run()
    return 0


# --------------------------------------------------------------------------- #
# peek (debug)
# --------------------------------------------------------------------------- #

def cmd_peek(cfg: Config, force_bootstrap: bool = False) -> None:
    set_dpi_awareness()
    calib = load_calibration(CALIB_FILE)
    if not calib:
        print("no calibration - run: python main.py calibrate")
        return
    locator = BoardLocator(calib["x"], calib["y"], calib["w"], calib["h"],
                           monitor=calib.get("monitor", 1))
    classifier = PieceClassifier()
    reader = BoardReader()
    board_bgr = locator.grab()
    tf = reader.extract(board_bgr)
    if force_bootstrap or not classifier.templates:
        classifier.bootstrap(tf)
    obs = classifier.classify(tf)
    labels = [None if lab in (".", "?") else lab for lab in obs.labels_visual]
    fen_pl = to_chess_order(labels, obs.orientation)
    from boardstate import placement_to_fen
    fen = placement_to_fen(fen_pl)
    print(f"orientation: {obs.orientation}   unknown: {obs.unknown_count}   "
          f"max_mad: {obs.max_mad:.2f}")
    print(f"FEN: {fen}")
    board = chess.Board(fen + " w KQkq - 0 1")
    print(board)
    eng = StockfishEngine(resolve_project_path(cfg.stockfish.path),
                          threads=cfg.stockfish.threads,
                          hash_mb=cfg.stockfish.hash_mb, multipv=cfg.stockfish.multipv)
    cands = eng.analyse(board, nodes=cfg.stockfish.nodes or None,
                        depth=max(cfg.stockfish.depth, 14))
    print("analysis:")
    for c in cands:
        print(f"  {c.multipv}. {c.san:<8} cp={c.cp:+7.1f} mate={c.mate} depth={c.depth}")
    eng.quit()


# --------------------------------------------------------------------------- #
# selftest (offline validation)
# --------------------------------------------------------------------------- #

def _placement_of(board: chess.Board):
    return [board.piece_at(sq).symbol() if board.piece_at(sq) else None
            for sq in range(64)]


def test_engine(cfg: Config) -> list[str]:
    results = []
    eng = StockfishEngine(resolve_project_path(cfg.stockfish.path),
                          threads=cfg.stockfish.threads,
                          hash_mb=cfg.stockfish.hash_mb, multipv=cfg.stockfish.multipv)
    try:
        cands = eng.analyse(chess.Board(), depth=12)
        ok = len(cands) >= 3 and cands[0].move in chess.Board().legal_moves
        results.append(f"engine analyse startpos: {len(cands)} candidates, "
                       f"best={cands[0].san} {'PASS' if ok else 'FAIL'}")
    finally:
        eng.quit()
    return results


def test_boardstate() -> list[str]:
    results = []
    rng = np.random.default_rng(7)

    # 1. random game replay through the detector
    det = MoveDetector("w")
    board = chess.Board()
    fails = 0
    plies = 0
    while not board.is_game_over() and plies < 80:
        moves = list(board.legal_moves)
        move = moves[int(rng.integers(len(moves)))]
        expected = move.uci()
        board.push(move)
        placement = to_visual_order(_placement_of(board), "w")
        ev = None
        for _ in range(3):
            ev = det.update(placement, settle_frames=2)
            if ev:
                break
        plies += 1
        if ev is None or ev.move.uci() != expected:
            fails += 1
            log.warning("mismatch ply %d: expected %s got %s",
                        plies, expected, ev.move.uci() if ev else None)
    results.append(f"boardstate random game ({plies} plies): {fails} mismatches "
                   f"{'PASS' if fails == 0 else 'FAIL'}")

    # 2. crafted: en passant
    det2 = MoveDetector("w")
    det2.seed(fen="rnbqkbnr/ppp1p1pp/8/3pPp2/8/8/PPPP1PPP/RNBQKBNR w KQkq d6 0 3")
    board2 = chess.Board("rnbqkbnr/ppp1p1pp/8/3pPp2/8/8/PPPP1PPP/RNBQKBNR w KQkq d6 0 3")
    move = chess.Move(chess.E5, chess.D6)  # exd6 e.p.
    board2.push(move)
    ev = None
    for _ in range(3):
        ev = det2.update(to_visual_order(_placement_of(board2), "w"), settle_frames=2)
        if ev:
            break
    ok = ev is not None and ev.move.uci() == "e5d6" and "x" in ev.san
    results.append(f"boardstate en passant: {ev.move.uci() if ev else None} "
                   f"{'PASS' if ok else 'FAIL'}")

    # 3. crafted: castling
    det3 = MoveDetector("w")
    det3.seed(fen="r3k2r/pppq1ppp/2npbn2/4p3/2B1P3/2NPBN2/PPPQ1PPP/R3K2R w KQkq - 0 1")
    board3 = chess.Board("r3k2r/pppq1ppp/2npbn2/4p3/2B1P3/2NPBN2/PPPQ1PPP/R3K2R w KQkq - 0 1")
    move = chess.Move(chess.E1, chess.G1)
    board3.push(move)
    ev = None
    for _ in range(3):
        ev = det3.update(to_visual_order(_placement_of(board3), "w"), settle_frames=2)
        if ev:
            break
    ok = ev is not None and ev.move.uci() == "e1g1" and ev.san == "O-O"
    results.append(f"boardstate castling: {ev.san if ev else None} "
                   f"{'PASS' if ok else 'FAIL'}")

    # 4. crafted: promotion (black king on e8, white pawn b7, white king g7)
    det4 = MoveDetector("w")
    det4.seed(fen="4k3/1P4K1/8/8/8/8/8/8 w - - 0 1")
    board4 = chess.Board("4k3/1P4K1/8/8/8/8/8/8 w - - 0 1")
    move = chess.Move(chess.B7, chess.B8, promotion=chess.QUEEN)
    board4.push(move)
    ev = None
    for _ in range(3):
        ev = det4.update(to_visual_order(_placement_of(board4), "w"), settle_frames=2)
        if ev:
            break
    ok = ev is not None and ev.move.uci() == "b7b8q"
    results.append(f"boardstate promotion: {ev.move.uci() if ev else None} "
                   f"{'PASS' if ok else 'FAIL'}")

    # 5. flip detection
    start = _placement_of(chess.Board())
    flipped = [start[63 - i] for i in range(64)]
    ok = is_180_flip(start, flipped)
    results.append(f"boardstate 180 flip detection: {'PASS' if ok else 'FAIL'}")

    # 6. false-flip guard: sparse endgame board with "." labels must not flip
    sparse = ["."] * 64
    sparse[0] = "k"; sparse[7] = "p"; sparse[8] = "p"
    sparse[56] = "K"; sparse[57] = "P"; sparse[58] = "P"
    sparse_rot = [sparse[63 - i] for i in range(64)]
    ok_no = not is_180_flip(sparse, list(sparse))       # identical -> no flip
    ok_yes = is_180_flip(sparse, sparse_rot)            # rotated -> flip
    results.append(f"boardstate sparse false-flip guard: "
                   f"{'PASS' if ok_no and ok_yes else 'FAIL'}")
    return results


def test_humanizer(cfg: Config) -> list[str]:
    results = []
    rng = np.random.default_rng(42)

    feats = {"eval_spread": 50, "n_candidates": 2, "piece_count": 24,
             "phase": "middlegame", "move_number": 20, "clock_frac": 0.70,
             "is_capture": False, "is_check": False, "gives_check_or_capture": False}
    state = GameTimeState(600, 0, 600)
    times = np.array([sample_think_time(feats, state, rng=rng) for _ in range(3000)])
    med = float(np.median(times))
    ok = 3.0 < med < 20.0 and float(np.percentile(times, 90)) < 90.0
    results.append(f"think-time ref position: median={med:.1f}s p90="
                   f"{np.percentile(times, 90):.1f}s {'PASS' if ok else 'FAIL'}")

    state_low = GameTimeState(600, 0, 25)
    times_low = np.array([sample_think_time(feats, state_low, rng=rng) for _ in range(2000)])
    ok = float(np.median(times_low)) < med
    results.append(f"think-time clock compression: low={np.median(times_low):.1f}s "
                   f"< healthy={med:.1f}s {'PASS' if ok else 'FAIL'}")

    ok = (effective_cp_loss(30, 30) == 0.0
          and effective_cp_loss(30, -50) > effective_cp_loss(30, 10) > 0)
    results.append(f"effective_cp_loss monotonic: {'PASS' if ok else 'FAIL'}")

    eng = StockfishEngine(resolve_project_path(cfg.stockfish.path),
                          threads=cfg.stockfish.threads,
                          hash_mb=cfg.stockfish.hash_mb, multipv=cfg.stockfish.multipv)
    board = chess.Board()
    positions = []
    try:
        for _ in range(25):
            if board.is_game_over():
                break
            cands = eng.analyse(board, depth=10)
            if cands:
                positions.append((board.copy(stack=False), cands))
            moves = list(board.legal_moves)
            board.push(moves[int(rng.integers(len(moves)))])
    finally:
        eng.quit()

    top1_hits, total, losses = 0, 0, []
    top1_all, total_all = 0, 0
    profile = make_game_profile(1800, rng)
    for pos_board, cands in positions:
        pov = [(c.move, *to_pov(c.cp, c.mate, pos_board.turn)) for c in cands]
        probe = PositionContext(board=pos_board, last_move=None,
                                last_move_was_capture=False, profile=profile,
                                book_reader=None, rng=rng)
        forced = detect_forced(pov, probe, profile.params["forced"])
        trivial = forced.level != ForcedLevel.NONE
        best_cp = pov[0][1]
        for _ in range(60):
            ctx = PositionContext(board=pos_board, last_move=None,
                                  last_move_was_capture=False, profile=profile,
                                  book_reader=None, rng=rng)
            move = select_move(pov, ctx)
            is_best = move == pov[0][0]
            total_all += 1
            top1_all += int(is_best)
            if trivial:
                continue
            total += 1
            top1_hits += int(is_best)
            for m, cp, _ in pov:
                if m == move:
                    losses.append(effective_cp_loss(best_cp, cp))
                    break
    if total < 100:
        total, top1_hits = total_all, top1_all
    rate = top1_hits / max(total, 1)
    mean_loss = float(np.mean(losses)) if losses else 0.0
    ok = 0.40 <= rate <= 0.70 and mean_loss < 90.0
    results.append(f"select_move band1800: top1={rate:.1%} (non-trivial, "
                   f"target ~49-54%) meanLoss={mean_loss:.0f}cp n={total} "
                   f"{'PASS' if ok else 'FAIL'}")
    return results


def test_trajectories() -> list[str]:
    results = []
    rng = np.random.default_rng(3)
    bad = 0
    durations = []
    efficiencies = []
    for _ in range(300):
        x0, y0 = 500.0, 400.0
        x1 = x0 + float(rng.integers(-3, 4)) * 80
        y1 = y0 + float(rng.integers(-3, 4)) * 80
        ev = generate_drag_path((x0, y0), (x1, y1), rng, square_width=80.0)
        ts = [e[2] for e in ev]
        if any(ts[i] > ts[i + 1] + 1e-9 for i in range(len(ts) - 1)):
            bad += 1
            continue
        states = [e[3] for e in ev]
        if states[0] != 0 or states[-1] != 0 or 1 not in states:
            bad += 1
            continue
        dur = ts[-1]
        if not (0.05 <= dur <= 4.0):
            bad += 1
            continue
        durations.append(dur)
        held = [e for e in ev if e[3] == 1]
        if len(held) >= 2:
            arc = sum(float(np.hypot(held[i + 1][0] - held[i][0],
                                     held[i + 1][1] - held[i][1]))
                      for i in range(len(held) - 1))
            straight = float(np.hypot(held[-1][0] - held[0][0],
                                      held[-1][1] - held[0][1]))
            if arc > 1:
                efficiencies.append(straight / arc)
        if any(np.isnan(e[0]) or np.isnan(e[1]) for e in ev):
            bad += 1
    med_dur = float(np.median(durations)) if durations else 0
    mean_eff = float(np.mean(efficiencies)) if efficiencies else 0
    ok = bad == 0 and 0.08 <= med_dur <= 2.0 and 0.80 <= mean_eff <= 1.0
    results.append(f"trajectories x300: bad={bad} med_dur={med_dur:.2f}s "
                   f"mean_efficiency={mean_eff:.3f} {'PASS' if ok else 'FAIL'}")

    ev = generate_click_path((100, 100), (300, 260), rng)
    ok = ev[0][3] == 0 and ev[-1][3] == 0 and any(e[3] == 1 for e in ev)
    results.append(f"click path: {len(ev)} events {'PASS' if ok else 'FAIL'}")
    return results


def test_capture_synthetic() -> list[str]:
    """End-to-end CV test on a PIL-rendered board (no screen needed)."""
    from PIL import Image, ImageDraw, ImageFont

    results = []
    glyphs = {"K": "♔", "Q": "♕", "R": "♖", "B": "♗", "N": "♘", "P": "♙",
              "k": "♚", "q": "♛", "r": "♜", "b": "♝", "n": "♞", "p": "♟"}

    def pick_font(px: int):
        for cand in ("seguisym.ttf", "seguiemj.ttf", "cambria.ttc", "msyh.ttc", "arial.ttf"):
            try:
                f = ImageFont.truetype(cand, px)
                good = True
                for g in glyphs.values():
                    probe = Image.new("L", (px * 2, px * 2), 0)
                    dprobe = ImageDraw.Draw(probe)
                    dprobe.text((4, 4), g, fill=255, font=f, stroke_width=2)
                    if sum(probe.getdata()) < 200:
                        good = False
                        break
                if good:
                    return f
            except OSError:
                continue
        return ImageFont.load_default()

    def render(placement, size: int = 640) -> np.ndarray:
        img = Image.new("RGB", (size, size), (235, 236, 208))
        d = ImageDraw.Draw(img)
        s = size // 8
        for r in range(8):
            for c in range(8):
                if (r + c) % 2 == 1:
                    d.rectangle([c * s, r * s, (c + 1) * s - 1, (r + 1) * s - 1],
                                fill=(115, 149, 82))
        font = pick_font(int(s * 0.78))
        for vis in range(64):
            piece = placement[chess_to_vis(vis, "w")]
            if not piece:
                continue
            r, c = divmod(vis, 8)
            sym = glyphs[piece]
            bb = d.textbbox((0, 0), sym, font=font, stroke_width=2)
            x = c * s + (s - (bb[2] - bb[0])) / 2 - bb[0]
            y = r * s + (s - (bb[3] - bb[1])) / 2 - bb[1]
            d.text((x, y), sym, font=font, stroke_width=2,
                   fill=(250, 250, 250) if piece.isupper() else (30, 30, 30),
                   stroke_fill=(40, 40, 40))
        return np.asarray(img)[:, :, ::-1].copy()  # RGB -> BGR

    start = _placement_of(chess.Board())
    reader = BoardReader()
    clf = PieceClassifier()
    tf = reader.extract(render(start))
    orientation = clf.bootstrap(tf)
    obs = clf.classify(tf)
    start_visual = to_visual_order(start, "w")
    correct = sum(1 for i in range(64)
                  if obs.labels_visual[i] == (start_visual[i] if start_visual[i] else "."))
    ok = orientation == "w" and correct >= 56
    results.append(f"synthetic capture bootstrap: orientation={orientation} "
                   f"correct={correct}/64 {'PASS' if ok else 'FAIL'}")

    det = MoveDetector("w")
    det.set_orientation(orientation)
    det.seed()
    board = chess.Board()
    board.push(chess.Move.from_uci("e2e4"))
    tf2 = reader.extract(render(_placement_of(board)))
    obs2 = clf.classify(tf2)
    ev = None
    for _ in range(3):
        ev = det.update(obs2.labels_visual, settle_frames=2)
        if ev:
            break
    ok = ev is not None and ev.move.uci() == "e2e4"
    results.append(f"synthetic capture -> detector: "
                   f"{ev.move.uci() if ev else None} {'PASS' if ok else 'FAIL'}")
    return results


def cmd_selftest(cfg: Config) -> int:
    print("=" * 64)
    print("crawl selftest")
    print("=" * 64)
    all_results: list[str] = []
    all_results += test_engine(cfg)
    all_results += test_boardstate()
    all_results += test_humanizer(cfg)
    all_results += test_trajectories()
    all_results += test_capture_synthetic()
    print()
    for r in all_results:
        print("  " + r)
    n_fail = sum(1 for r in all_results if "FAIL" in r)
    print("-" * 64)
    print(f"{len(all_results) - n_fail}/{len(all_results)} passed")
    return 1 if n_fail else 0


# --------------------------------------------------------------------------- #
# calibrate (tkinter overlay)
# --------------------------------------------------------------------------- #

def cmd_calibrate(monitor: int = 1) -> None:
    import tkinter as tk
    from PIL import Image, ImageTk
    import mss

    set_dpi_awareness()
    with mss.mss() as sct:
        mon = sct.monitors[monitor]
        shot = np.asarray(sct.grab(mon))[:, :, :3]

    img = Image.fromarray(shot)
    root = tk.Tk()
    root.overrideredirect(True)
    root.geometry(f"+{mon['left']}+{mon['top']}")
    root.attributes("-topmost", True)
    canvas = tk.Canvas(root, width=img.width, height=img.height,
                       cursor="crosshair", highlightthickness=0)
    canvas.pack()
    photo = ImageTk.PhotoImage(img)
    canvas.create_image(0, 0, anchor="nw", image=photo)

    hint = canvas.create_text(
        img.width // 2, 30, text="Drag a rectangle around the chess BOARD "
        "(board squares only, no coordinates bar)",
        fill="#ffd700", font=("Consolas", 14, "bold"))

    state = {"x0": 0, "y0": 0, "rect": None}

    def on_down(e):
        state["x0"], state["y0"] = e.x, e.y
        if state["rect"]:
            canvas.delete(state["rect"])
        state["rect"] = canvas.create_rectangle(e.x, e.y, e.x, e.y,
                                                outline="#00ff88", width=3)

    def on_move(e):
        if state["rect"]:
            canvas.coords(state["rect"], state["x0"], state["y0"], e.x, e.y)

    def on_up(e):
        x0, y0 = min(state["x0"], e.x), min(state["y0"], e.y)
        x1, y1 = max(state["x0"], e.x), max(state["y0"], e.y)
        w, h = x1 - x0, y1 - y0
        if w < 100 or h < 100:
            return
        canvas.delete(hint)
        root.update()
        root.destroy()
        size = min(w, h)
        data = {"x": mon["left"] + x0, "y": mon["top"] + y0,
                "w": size, "h": size, "monitor": monitor}
        import json
        with open(CALIB_FILE, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
        print(f"calibration saved: x={data['x']} y={data['y']} "
              f"size={size} (square {size / 8:.1f}px)")
        if abs(w - h) > 4:
            print(f"note: selection was {w}x{h}; snapped to {size}x{size}")

    canvas.bind("<ButtonPress-1>", on_down)
    canvas.bind("<B1-Motion>", on_move)
    canvas.bind("<ButtonRelease-1>", on_up)
    canvas.bind("<Escape>", lambda e: root.destroy())
    root.mainloop()


# --------------------------------------------------------------------------- #
# entry point
# --------------------------------------------------------------------------- #

def setup_logging(cfg: Config) -> None:
    os.makedirs(os.path.join(PROJECT_ROOT, "logs"), exist_ok=True)
    handlers: list[logging.Handler] = [
        logging.StreamHandler(),
        logging.FileHandler(os.path.join(PROJECT_ROOT, "logs",
                                         os.path.basename(cfg.log_file)),
                            encoding="utf-8"),
    ]
    logging.basicConfig(
        level=getattr(logging, cfg.log_level.upper(), logging.INFO),
        format="%(asctime)s %(name)s %(levelname)s: %(message)s",
        handlers=handlers,
    )
    for noisy in ("mss", "PIL", "asyncio"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def main(argv: Optional[list[str]] = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    import argparse
    parser = argparse.ArgumentParser(prog="crawl")
    parser.add_argument("command", nargs="?", default="run",
                        choices=["run", "serve", "peek", "calibrate", "selftest", "setup"])
    parser.add_argument("--config", default=None)
    parser.add_argument("--monitor", type=int, default=1)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--autostart", action="store_true")
    parser.add_argument("--exit-on-close", action="store_true")
    parser.add_argument("--force-bootstrap", action="store_true")
    args = parser.parse_args(argv)

    cfg = load_config(args.config)
    setup_logging(cfg)

    if args.command == "calibrate":
        cmd_calibrate(args.monitor)
        return 0
    if args.command == "peek":
        cmd_peek(cfg, force_bootstrap=args.force_bootstrap)
        return 0
    if args.command == "setup":
        return cmd_setup(cfg)
    if args.command == "selftest":
        return cmd_selftest(cfg)
    if args.command == "serve":
        return cmd_serve(cfg, args.port, args.autostart,
                         exit_on_close=args.exit_on_close)
    return cmd_run(cfg)


if __name__ == "__main__":
    sys.exit(main())