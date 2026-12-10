### 1. Root-Cause Verdict & `e7`→`e5` Arithmetic

**Verdict: Confirmed.** The 10:31 failure is purely a **`(col, row)` vs `(row, col)` transposition inside `harness/harness.py`** between its Tk mouse handlers (`on_press`/`on_release`) and `worker()`. The tool's drag-coordinate path (`chess_to_vis` → `square_center` → `generate_drag_path` → `replay`) is internally consistent.

*(Note: your current [harness.py](file:///D:/Workspace/Projects/Temp/crawl/harness/harness.py#L100-L108) already has the `(e.y // SQ, e.x // SQ)` fix applied, and the subsequent 10:33 run in [harness.log](file:///D:/Workspace/Projects/Temp/crawl/harness.log#L1-L71) / [crawl.log](file:///D:/Workspace/Projects/Temp/crawl/crawl.log#L1-L76) confirms a full 28-ply game to `Nd1#` with zero mis-mapped drags.)*

#### Arithmetic Check (`orientation = "w"`, board `640×640` at `(100, 100)`, `SQ = 80`)

| Step | `e7` (source) | `e5` (target) |
|---|---|---|
| `python-chess` square (`rank*8 + file`) | `rank=6, file=4` → **`52`** | `rank=4, file=4` → **`36`** |
| `chess_to_vis(sq, "w") = (7 - rank)*8 + file` ([boardstate.py](file:///D:/Workspace/Projects/Temp/crawl/boardstate.py#L42-L46)) | `(7-6)*8 + 4` = **`12`** → `(row=1, col=4)` | `(7-4)*8 + 4` = **`28`** → `(row=3, col=4)` |
| Tool `square_center(sq)` screen px (`100 + (c+0.5)*80`, `100 + (r+0.5)*80`) ([main.py](file:///D:/Workspace/Projects/Temp/crawl/main.py#L103-L111)) | `(460, 220)` *(or `(459.4, 219.8)` with calibrated `639px`)* | `(460, 380)` *(or `(459.4, 379.6)`)* |
| Expected canvas-relative px (`screen - (100,100)`) | **`(360, 120)`** | **`(360, 280)`** |
| Observed in 10:31 log | `(353, 121)`, `(359, 126)` (Δ ≤ 7 px) | `(366, 274)`, `(370, 270)` (Δ ≤ 10 px) |
| **Buggy harness** `(e.x // 80, e.y // 80)` → `(col, row)` | `(4, 1)` | `(4, 3)` |
| **Buggy worker** `vis = t[0]*8 + t[1]` (expects `(row, col)`) | `4*8 + 1` = **`33`** → `vis_to_chess(33, "w") = (7-4)*8 + 1 = 25` = **`b4`** | `4*8 + 3` = **`35`** → `vis_to_chess(35, "w") = (7-4)*8 + 3 = 27` = **`d4`** |
| **Buggy move** | **`b4d4`** (transposed across `a8–h1`, illegal → `stray drag b4d4`) | — |
| **Fixed harness** `(e.y // 80, e.x // 80)` → `(row, col)` | `(1, 4)` → `vis = 12` → `vis_to_chess(12, "w") = 52` = **`e7`** | `(3, 4)` → `vis = 28` → `vis_to_chess(28, "w") = 36` = **`e5`** |
| **Fixed move** | **`e7e5` (`e5`)** | — |

Both orientations are exact inverses in [boardstate.py](file:///D:/Workspace/Projects/Temp/crawl/boardstate.py#L35-L46): for `"b"`, `chess_to_vis(s, "b") = 63 - ((7-r)*8 + c) = 8*r + (7-c)` (putting `h1` at `vis=0`, `a8` at `vis=63`), and `vis_to_chess(v, "b") = 63 - (63 - s) = s`.

---

### 2. Coordinate-Convention Boundary Table

| Chain | Boundary & Code Location | Source Convention | Target Convention | Verdict | Notes / Other Mismatches |
|---|---|---|---|---|---|
| **Tool Read** | Screen px → `mss` ROI crop ([capture.py](file:///D:/Workspace/Projects/Temp/crawl/capture.py#L203-L225), [main.py](file:///D:/Workspace/Projects/Temp/crawl/main.py#L772-L824)) | Physical screen `(x=left, y=top)` | NumPy `(H=y, W=x, 3)` BGR, `shot[oy:oy+size, ox:ox+size]` | **OK** *(caveat)* | **Caveat**: [set_dpi_awareness](file:///D:/Workspace/Projects/Temp/crawl/input_sim.py#L28-L43) calls `_user32.shcore.SetProcessDpiAwarenessContext` and `_user32.SetProcessDpiAwareness` (wrong DLL attributes; both raise `AttributeError`) and silently falls back to System DPI awareness (`SetProcessDPIAware`). Fine on primary monitor; will misalign on a differently-scaled secondary monitor. |
| **Tool Read** | `mss` crop → tile index `0..63` ([capture.py](file:///D:/Workspace/Projects/Temp/crawl/capture.py#L251-L265)) | `(H, W)` BGR image | Row-major `idx = r*8 + c` (`r=0` top, `c=0` left), sliced as `board_bgr[y1:y2, x1:x2]` | **OK** | 10% inset per tile; `y` indexed by `r`, `x` by `c`. |
| **Tool Read** | Tile index → visual index & orientation ([capture.py](file:///D:/Workspace/Projects/Temp/crawl/capture.py#L43-L48), [capture.py](file:///D:/Workspace/Projects/Temp/crawl/capture.py#L353-L418)) | Row-major `vis = r*8 + c` | `START_SYMBOLS` FEN-order index: `fen = vis` (`"w"`) or `63 - vis` (`"b"`) | **OK** *(minor)* | Square parity `(r+c)%2` is 180°-invariant. Minor: `modal_files.add(c)` ([capture.py](file:///D:/Workspace/Projects/Temp/crawl/capture.py#L436-L441)) stores **visual column** `0..7` (mirrored from chess file under `"b"`), though callers only check truthiness. |
| **Tool Read** | Visual index → `python-chess` square ([boardstate.py](file:///D:/Workspace/Projects/Temp/crawl/boardstate.py#L35-L53)) | Row-major `vis` (`0=a8..63=h1` for `"w"`, `0=h1..63=a8` for `"b"`) | `rank*8 + file` (`0=a1..63=h8`) | **OK** | Exact bijection for `"w"` and `"b"`. |
| **Tool Read** | `python-chess` square → FEN string ([boardstate.py](file:///D:/Workspace/Projects/Temp/crawl/boardstate.py#L63-L80)) | `Placement[0..63]` (`A1=0`) | Rank 8 down to Rank 1 (`rank=7..0`, `file=0..7`) | **OK** | Matches standard FEN / `chess.Board`. |
| **Tool Flip** | Mid-game 180° flip detection ([main.py](file:///D:/Workspace/Projects/Temp/crawl/main.py#L197-L205), [boardstate.py](file:///D:/Workspace/Projects/Temp/crawl/boardstate.py#L92-L99)) | `obs.labels_visual` (empty = `"."`) | `is_180_flip` (expects `Placement`, empty = `None`) | **MISMATCH** | **Bug**: `is_180_flip` checks `prev_visual[sq] not in (None, "?")`. Because `labels_visual` uses `"."` for empty squares, all 64 squares count as "occupied", bypassing `min_pieces=6`. With `≤ 4` pieces left (no flip), at least `56/64 = 87.5% ≥ 85%` of squares map `"."→"."` under `63-sq`, causing an **infinite false-flip loop every tick** (and earlier if pieces are symmetric). Unit test [main.py](file:///D:/Workspace/Projects/Temp/crawl/main.py#L523) missed this because `_placement_of` uses `None`. |
| **Tool Write** | `python-chess` square → visual index → screen px ([main.py](file:///D:/Workspace/Projects/Temp/crawl/main.py#L103-L111), [input_sim.py](file:///D:/Workspace/Projects/Temp/crawl/input_sim.py#L73-L104)) | `sq` (`A1=0`) | `x = rect.x + (c+0.5)*s`, `y = rect.y + (r+0.5)*s` (absolute screen px) | **OK** *(minor)* | Minor: aim noise is applied **twice** (`square_center` adds `N(0, aim_sigma_px)` and `generate_drag_path` adds a second truncated normal of the same σ via `_traj_cfg()`), inflating effective σ by `√2` (grab) / `√2.44` (drop), still well inside ±40 px. |
| **Tool Write** | Promotion-slot click offset ([main.py](file:///D:/Workspace/Projects/Temp/crawl/main.py#L359-L364)) | `dst = square_center(to_square)` (screen px) | `(dst[0] + (slot - 1.5)*s, dst[1])` | **MISMATCH** | **Severe bug**: (1) **Wrong axis**: chess.com's promotion modal is a **vertical 4-square column** along the promotion file (as documented in [design_capture.md](file:///D:/Workspace/Projects/Temp/crawl/docs/design_capture.md#L380)), not a horizontal row. (2) **Wrong alignment/bounds**: `(slot - 1.5)*s` puts slots at `{-1.5, -0.5, +0.5, +1.5}*s` horizontally—landing on square borders and **off the board** on files `a`/`b` (`"w"`) or `g`/`h` (`"b"`). (3) **Direction depends on visual row**: for `vis_row == 0` (top edge) slots extend downward `(dst[0], dst[1] + slot*s)`; for `vis_row == 7` (bottom edge) slots extend upward `(dst[0], dst[1] - slot*s)`. *(Also: `_handle_promotion` ignores `move.promotion` and commits via `detector.update` before returning to `_play_move`'s own verification loop, which will always time out and retry the drag after a promotion.)* |
| **Harness** | Screen px → Tk canvas `(e.x, e.y)` ([harness.py](file:///D:/Workspace/Projects/Temp/crawl/harness/harness.py#L83-L90)) | Screen px (top-left `(100, 100)`) | Canvas-relative `(e.x, e.y)` in `[0..639]` | **OK** *(minor)* | `overrideredirect(True)` removes window chrome. Minor: no clamping if cursor is released outside `[0, 640)`. |
| **Harness** | Tk canvas `(e.x, e.y)` → `press["sq"]` → worker `vis` (buggy code in brief) | `on_press`/`on_release`: `(e.x // SQ, e.y // SQ)` = **`(col, row)`** | `worker`: `src[0]*8 + src[1]` = **`(row, col)`** | **MISMATCH** | **Root cause** of `e7e5` → `b4d4`. |
| **Harness** | Worker `vis` → `python-chess` square ([harness.py](file:///D:/Workspace/Projects/Temp/crawl/harness/harness.py#L54), [harness.py](file:///D:/Workspace/Projects/Temp/crawl/harness/harness.py#L144-L145)) | Row-major `vis` (`"w"`) | `vis_to_chess(vis, "w")` | **OK** | Consistent with `render()`, which also hardcodes `"w"`. |

---

### 3. Minimal Diff & Tool Change Verdict

#### Minimal diff for the buggy harness (exact root-cause fix)

```diff
--- a/harness/harness.py
+++ b/harness/harness.py
@@ -98,13 +98,13 @@
     press: dict = {}
 
     def on_press(e):
-        press["sq"] = (e.x // SQ, e.y // SQ)
+        press["sq"] = (e.y // SQ, e.x // SQ)  # (row, col) visual index order
         log(f"raw press ({e.x},{e.y}) -> sq {press['sq']}")
 
     def on_release(e):
-        log(f"raw release ({e.x},{e.y}) -> sq ({e.x // SQ},{e.y // SQ})")
+        dst = (e.y // SQ, e.x // SQ)
+        log(f"raw release ({e.x},{e.y}) -> sq {dst}")
-        if "sq" in press:
-            drags.put((press["sq"], (e.x // SQ, e.y // SQ)))
+        src = press.pop("sq", None)
+        if src is not None and src != dst and all(0 <= v < 8 for v in (*src, *dst)):
+            drags.put((src, dst))
```

*(Strictly, only swapping `e.x // SQ` and `e.y // SQ` fixes the transposition; `press.pop("sq", None)`, `src != dst`, and bounds checks prevent the stale-press / idle-click / off-canvas issues below.)*

#### Does the tool need any change?
- **For this drag-replay bug: No.** The tool's capture, board-state, and drag-replay coordinate chain is consistent and verified by the 10:33 full-game log.
- **Before live chess.com play (separate bugs spotted in this audit): Yes**, three targeted fixes are recommended:
  1. [boardstate.py](file:///D:/Workspace/Projects/Temp/crawl/boardstate.py#L95): change `not in (None, "?")` to `not in (None, ".", "?")` in `is_180_flip`.
  2. [main.py](file:///D:/Workspace/Projects/Temp/crawl/main.py#L361): fix promotion slot offsets from horizontal `(dst[0] + (slot - 1.5) * s, dst[1])` to vertical `(dst[0], dst[1] + sign * slot * s)` where `sign = +1 if (chess_to_vis(move.to_square, self.classifier.orientation) // 8) == 0 else -1` (and honor `move.promotion` / avoid re-verifying after `_handle_promotion` commits).
  3. [input_sim.py](file:///D:/Workspace/Projects/Temp/crawl/input_sim.py#L31-L42) & [input_sim.py](file:///D:/Workspace/Projects/Temp/crawl/input_sim.py#L89-L103): fix `SetProcessDpiAwarenessContext` (`_user32.SetProcessDpiAwarenessContext` directly) / `shcore.SetProcessDpiAwareness`, and wrap `replay()`'s loop in `try ... finally` so `mouseUp` always fires on `FailSafeException`.

---

### 4. Note on Stray-Drag Bursts & Duplicate `<ButtonRelease-1>`

**(a) Bursts of repeated same-square `raw press` + `raw release` pairs while the tool is idle:**
- The tool itself does **not** emit any mouse events during idle `_tick()` polling (only `mss` grabs).
- `harness.py` places an **`overrideredirect(True)` + `-topmost` 640×640 canvas at `(100, 100)–(740, 740)`**—directly over where terminals/editors usually sit—and has **no `src != dst` filter**. Every physical click (or double-click, since Tk fires `<Button-1>` + `<ButtonRelease-1>` on *both* clicks of a double-click) landing anywhere in that 640×640 region enqueues `(sq, sq)`, which `worker` converts to a zero-length move `chess.Move(f, f)` (e.g. `e4e4`), always illegal → `tool stray drag e4e4`.
- *(If a promotion occurs, `_handle_promotion` also fires up to 4 same-square `generate_click_path` clicks ~1.4 s apart.)*

**(b) Stuck mouse button state & Tk `<ButtonRelease-1>` semantics:**
- Under normal single-press input, Tk does **not** fabricate duplicate `<ButtonRelease-1>` events for one `WM_LBUTTONUP`.
- However, `harness.py` **never clears `press["sq"]`** (`if "sq" in press:` instead of `press.pop("sq", None)`). Once any press has occurred on the canvas, `"sq" in press` remains `True` permanently, so **any subsequent unpaired `<ButtonRelease-1>`** (e.g. pressing outside the harness and releasing over the `-topmost` canvas, or a synthetic `MOUSEEVENTF_LEFTUP` arriving over the canvas after a focus change) replays a phantom drag from the **stale** `press["sq"]`.
- A stuck `VK_LBUTTON` down state is also possible if [input_sim.py:replay()](file:///D:/Workspace/Projects/Temp/crawl/input_sim.py#L89-L103) aborts mid-drag (e.g. `pydirectinput.FailSafeException` or `KeyboardInterrupt`): because the loop has no `try...finally`, the trailing `pydirectinput.mouseUp()` at line 103 is skipped. Subsequent physical clicks or synthetic `mouseUp` transitions then deliver unpaired `WM_LBUTTONUP` → `<ButtonRelease-1>` messages to whatever window is under the cursor, which combined with the unpopped `press["sq"]` immediately emit stray drags.
