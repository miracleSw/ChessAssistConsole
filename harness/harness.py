"""Live integration harness: a tkinter board window that mimics a chess.com board.

- Renders the board from a python-chess Board as a PIL image (same palette,
  glyphs and strokes the PieceClassifier was validated against).
- Accepts OS-level mouse drags (the tool's pydirectinput replay lands here as
  real Windows mouse messages) as moves.
- Replies with a random legal move after a short delay (the "opponent").
- Starts the game when harness_go.txt appears, so the assist tool can
  bootstrap its piece templates from the starting position first.

Usage:  python harness/harness.py        (window at screen 100,100  640x640)
"""
from __future__ import annotations

import os
import queue
import random
import sys
import threading
import time

import chess
from PIL import Image, ImageDraw, ImageFont, ImageTk
import tkinter as tk

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from boardstate import vis_to_chess
from input_sim import set_dpi_awareness

SIZE = 640
SQ = SIZE // 8
X0, Y0 = 100, 100
GO_FILE = os.path.join(ROOT, "harness_go.txt")
LOG_FILE = os.path.join(ROOT, "harness.log")

GLYPHS = {"K": "\u2654", "Q": "\u2655", "R": "\u2656", "B": "\u2657", "N": "\u2658",
          "P": "\u2659", "k": "\u265a", "q": "\u265b", "r": "\u265c", "b": "\u265d",
          "n": "\u265e", "p": "\u265f"}
LIGHT = (235, 236, 208)
DARK = (115, 149, 82)


def render(board: chess.Board) -> Image.Image:
    img = Image.new("RGB", (SIZE, SIZE), LIGHT)
    d = ImageDraw.Draw(img)
    for r in range(8):
        for c in range(8):
            if (r + c) % 2 == 1:
                d.rectangle([c * SQ, r * SQ, (c + 1) * SQ - 1, (r + 1) * SQ - 1], fill=DARK)
    font = ImageFont.truetype("seguisym.ttf", int(SQ * 0.78))
    for vis in range(64):
        piece = board.piece_at(vis_to_chess(vis, "w"))
        if piece is None:
            continue
        r, c = divmod(vis, 8)
        sym = GLYPHS[piece.symbol()]
        bb = d.textbbox((0, 0), sym, font=font, stroke_width=2)
        x = c * SQ + (SQ - (bb[2] - bb[0])) / 2 - bb[0]
        y = r * SQ + (SQ - (bb[3] - bb[1])) / 2 - bb[1]
        d.text((x, y), sym, font=font, stroke_width=2,
               fill=(250, 250, 250) if piece.symbol().isupper() else (30, 30, 30),
               stroke_fill=(40, 40, 40))
    return img


def main() -> None:
    set_dpi_awareness()
    rng = random.Random(20261210)
    logf = open(LOG_FILE, "w", encoding="utf-8")

    def log(msg: str) -> None:
        line = f"[{time.strftime('%H:%M:%S')}] {msg}"
        print(line, flush=True)
        logf.write(line + "\n")
        logf.flush()

    board = chess.Board()
    dirty = {"v": False}
    drags: queue.Queue = queue.Queue()

    root = tk.Tk()
    root.overrideredirect(True)
    root.geometry(f"{SIZE}x{SIZE}+{X0}+{Y0}")
    canvas = tk.Canvas(root, width=SIZE, height=SIZE, highlightthickness=0)
    canvas.pack()
    root.attributes("-topmost", True)  # stay above terminals during the test
    root.lift()
    photo_ref = {"img": None}

    def refresh() -> None:
        photo_ref["img"] = ImageTk.PhotoImage(render(board))
        canvas.delete("all")
        canvas.create_image(0, 0, anchor="nw", image=photo_ref["img"])
        dirty["v"] = False

    press: dict = {}

    def on_press(e):
        press["sq"] = (e.y // SQ, e.x // SQ)  # (row, col) visual index order
        log(f"raw press ({e.x},{e.y}) -> sq {press['sq']}")

    def on_release(e):
        dst = (e.y // SQ, e.x // SQ)
        log(f"raw release ({e.x},{e.y}) -> sq {dst}")
        src = press.pop("sq", None)
        if src is not None and src != dst and all(0 <= v < 8 for v in (*src, *dst)):
            drags.put((src, dst))

    canvas.bind("<Button-1>", on_press)
    canvas.bind("<ButtonRelease-1>", on_release)

    def tick():
        if dirty["v"]:
            refresh()
        root.after(60, tick)

    def apply_move(m: chess.Move, tag: str) -> bool:
        if m not in board.legal_moves:
            log(f"{tag} stray drag {chess.square_name(m.from_square)}"
                f"{chess.square_name(m.to_square)}")
            return False
        san = board.san(m)
        board.push(m)
        dirty["v"] = True
        log(f"{tag} {san}")
        return True

    def reply_random() -> None:
        moves = list(board.legal_moves)
        if not moves:
            return
        apply_move(moves[rng.randrange(len(moves))], "opp")

    def worker() -> None:
        while not os.path.exists(GO_FILE):
            time.sleep(0.5)
        log("game start (white opens)")
        dirty["v"] = True
        time.sleep(1.5)
        reply_random()
        while True:
            src, dst = drags.get()
            log(f"drag queue: {src} -> {dst}")
            f = vis_to_chess(src[0] * 8 + src[1], "w")
            t = vis_to_chess(dst[0] * 8 + dst[1], "w")
            m = chess.Move(f, t)
            piece = board.piece_at(f)
            if piece and piece.piece_type == chess.PAWN and \
                    chess.square_rank(t) in (0, 7):
                m = chess.Move(f, t, promotion=chess.QUEEN)
            if apply_move(m, "tool"):
                time.sleep(rng.uniform(1.5, 3.0))
                if not board.is_game_over():
                    reply_random()

    threading.Thread(target=worker, daemon=True).start()
    dirty["v"] = True  # initial render of the starting position
    root.after(60, tick)
    root.mainloop()


if __name__ == "__main__":
    main()