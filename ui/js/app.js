/* Crawl Console — Pro Chess Studio client (binary WS, large board, eval bar, HUD & pin controls). */
import {
  bandTierLabel, getLoadedConfig, initBench, openCalibration,
  patchConfigImmediate, showToast,
} from "./bench.js";

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));

const S = {
  mode: "unconfigured",
  fen: null,
  orientation: null,
  my_color: "auto",
  effective_my_color: "w",
  bootstrapped: false,
  ply: 0,
  clock_rem: null,
  clock_init: 600,
  lock: null,
  profile: null,
  calibration: null,
  pendingMove: null,
  advisedMove: null,
  candidates: [],
  lastEval: null,
  autoPlay: true,
  overlayEnabled: false,
  overlaySupported: false,
  pinned: false,
  compact: false,
  lastMeta: null,
  moves: [],
  agg: null,
  logs: [],
  follow: true,
  conFilter: "all",
  conSearch: "",
  tblFilter: "all",
  tblNewestFirst: true,
  workTab: "moves",
  fps: 0,
  _fc: 0,
  _ft: performance.now(),
  _alertAction: null,
  _alertAction2: null,
};

/* ------------------------------- websocket ------------------------------- */

let ws = null;
let reconnectMs = 500;

function connect() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(`${proto}://${location.host}/ws`);
  ws.binaryType = "arraybuffer";
  ws.onopen = () => {
    reconnectMs = 500;
    $("#ws-banner").classList.remove("on");
    $("#ws-dot").classList.add("on");
  };
  ws.onmessage = (ev) => {
    if (ev.data instanceof ArrayBuffer) {
      handleBinaryFrame(ev.data);
      return;
    }
    let msg;
    try { msg = JSON.parse(ev.data); } catch { return; }
    if (msg.type === "state") renderState(msg.payload);
    else if (msg.type === "stats") renderStats(msg.payload);
    else if (msg.type === "log") pushLog(msg.payload);
    else if (msg.type === "event") onEvent(msg.payload);
  };
  ws.onclose = () => {
    $("#ws-banner").classList.add("on");
    $("#ws-dot").classList.remove("on");
    setTimeout(connect, reconnectMs);
    reconnectMs = Math.min(reconnectMs * 2, 8000);
  };
}

async function handleBinaryFrame(buf) {
  if (buf.byteLength < 4) return;
  const view = new DataView(buf);
  const metaLen = view.getUint32(0, false);
  if (buf.byteLength < 4 + metaLen) return;
  const metaText = new TextDecoder().decode(new Uint8Array(buf, 4, metaLen));
  let meta;
  try { meta = JSON.parse(metaText); } catch { return; }
  const jpegBlob = new Blob([buf.slice(4 + metaLen)], { type: "image/jpeg" });

  S._fc += 1;
  const now = performance.now();
  if (now - S._ft > 1000) {
    S.fps = Math.round((S._fc * 1000) / (now - S._ft));
    S._fc = 0;
    S._ft = now;
    $("#meta-fps").textContent = `${S.fps} fps`;
  }
  try {
    const bmp = await createImageBitmap(jpegBlob);
    if (bitmap) bitmap.close?.();
    bitmap = bmp;
    S.lastMeta = meta;
    paintBoard(meta);
  } catch { /* ignore transient decode */ }
}

/* ------------------------------- helpers --------------------------------- */

const STATE_LABEL = {
  unconfigured: "Needs Calibration",
  idle: "Ready",
  bootstrap: "Scanning Board",
  running: "Live",
  thinking: "Thinking",
  playing: "Moving Piece",
  paused: "Paused",
  calibrating: "Calibrating",
  error: "Error",
};

function fmtClock(sec) {
  if (sec == null) return "—:—";
  const m = Math.floor(sec / 60);
  const s = Math.floor(sec % 60);
  return `${m}:${String(s).padStart(2, "0")}`;
}

function fmtEval(ev) {
  if (!ev) return "0.0";
  if (ev.mate != null) return `${ev.mate > 0 ? "+" : "-"}M${Math.abs(ev.mate)}`;
  const p = (ev.cp ?? 0) / 100;
  return `${p >= 0 ? "+" : ""}${p.toFixed(1)}`;
}

function evalToWhitePct(ev) {
  if (!ev) return 50;
  if (ev.mate != null) return ev.mate > 0 ? 97 : 3;
  const pawns = (ev.cp ?? 0) / 100;
  // Smooth logistic mapping (+/- 4 pawns -> ~88%/12%)
  const pct = 50 + 47 * Math.tanh(pawns / 3.8);
  return Math.max(4, Math.min(96, pct));
}

function renderEvalBar(ev) {
  const bar = $("#eval-bar");
  const fill = $("#eval-fill");
  const lab = $("#eval-label");
  if (!bar || !fill || !lab) return;
  const whitePct = evalToWhitePct(ev);
  const orient = S.orientation ?? "w";
  // When Black is at bottom, invert visual bar height so bottom = your side? Standard convention: White fill from bottom when white-bottom, top when black-bottom.
  const dispPct = orient === "b" ? 100 - whitePct : whitePct;
  fill.style.height = `${dispPct.toFixed(1)}%`;
  const blackAdv = ev && ((ev.mate != null && ev.mate < 0) || (ev.mate == null && (ev.cp ?? 0) < -15));
  bar.classList.toggle("black-adv", orient === "w" ? Boolean(blackAdv) : !blackAdv);
  lab.textContent = fmtEval(ev);
}

function renderMultiPV(cands, chosenSan = null) {
  const box = $("#multipv");
  if (!box) return;
  if (!cands || !cands.length) {
    box.innerHTML = `<div class="mpv-empty">Engine lines appear here when active.</div>`;
    return;
  }
  box.innerHTML = "";
  for (const c of cands.slice(0, 5)) {
    const row = document.createElement("div");
    const isChosen = chosenSan && c.san === chosenSan;
    row.className = "mpv-row" + (isChosen ? " ch" : "");
    row.dataset.san = c.san;
    const pct = evalToWhitePct(c);
    row.innerHTML = `
      <span class="mpv-rk">#${c.rank}</span>
      <span class="mpv-san">${c.san}</span>
      <span class="mpv-ev">${fmtEval(c)}</span>
      <span class="mpv-bar"><i style="width:${pct.toFixed(0)}%"></i></span>
    `;
    box.appendChild(row);
  }
}

/* ------------------------------- state UI -------------------------------- */

function renderState(st) {
  S.mode = st.mode;
  S.fen = st.fen;
  S.orientation = st.orientation;
  S.my_color = st.my_color;
  S.effective_my_color = st.effective_my_color ?? (st.my_color === "b" ? "b" : "w");
  S.bootstrapped = Boolean(st.bootstrapped);
  S.ply = st.ply;
  S.clock_rem = st.clock_rem_sec;
  S.clock_init = st.clock_init_sec;
  S.lock = st.grid_lock_score;
  S.profile = st.profile;
  S.calibration = st.calibration;
  S.pendingMove = st.pending_move ?? null;
  S.advisedMove = st.advised_move ?? null;
  S.autoPlay = st.auto_play ?? true;
  S.overlayEnabled = Boolean(st.overlay_enabled);
  S.overlaySupported = Boolean(st.overlay_supported);
  if (Array.isArray(st.last_candidates)) S.candidates = st.last_candidates;
  if (st.last_eval !== undefined) S.lastEval = st.last_eval;

  const pill = $("#state-pill");
  pill.dataset.mode = st.mode;
  let stateText = STATE_LABEL[st.mode] ?? st.mode;
  if (st.mode === "bootstrap" && st.bootstrap_reason === "midgame") {
    stateText = st.has_cached_templates ? "Mid-Game Ready" : "Needs Start Position";
  } else if (st.mode === "running" && !S.autoPlay) {
    stateText = S.advisedMove ? `Guide · ${S.advisedMove.san}` : "Guide · Watching";
  } else if (st.mode === "thinking" && st.pending_wait_sec != null) {
    stateText = `Thinking · ${st.pending_wait_sec.toFixed(1)}s`;
  }
  $("#state-text").textContent = stateText;

  // Board footer tags
  const turn = S.fen ? S.fen.split(" ")[1] : null;
  $("#tag-turn").textContent = `Turn: ${turn === "w" ? "White" : turn === "b" ? "Black" : "—"}`;
  $("#btn-flip-turn").hidden = !(S.bootstrapped && (turn === "w" || turn === "b"));

  const youTxt = st.my_color === "auto"
    ? (S.bootstrapped ? `You: ${S.effective_my_color === "w" ? "White" : "Black"} (Auto)` : "You: Auto")
    : `You: ${st.my_color === "w" ? "White" : "Black"}`;
  $("#tag-you").textContent = youTxt;

  const lockTag = $("#tag-lock");
  const lockDot = $("#lock-dot");
  const lockVal = $("#lock-val");
  if (st.grid_lock_score == null) {
    lockVal.textContent = "Align —";
    lockTag.className = "pill-tag";
    lockDot.className = "s-dot";
  } else if (st.grid_lock_score >= 1.8) {
    lockVal.textContent = `Lock ${st.grid_lock_score.toFixed(1)}`;
    lockTag.className = "pill-tag ok";
    lockDot.className = "s-dot on";
  } else {
    lockVal.textContent = `Weak ${st.grid_lock_score.toFixed(1)}`;
    lockTag.className = "pill-tag warn";
    lockDot.className = "s-dot warn";
  }
  $("#board-overlay-warn").hidden = !(st.grid_lock_score != null && st.grid_lock_score < 1.5);
  $("#fen-text").textContent = st.fen ?? "—";
  $("#meta-clock").textContent = fmtClock(st.clock_rem_sec);

  $("#turn-profile").textContent = st.profile
    ? `Eff ${st.profile.effective_rating} · ${st.profile.form}×`
    : stateText;

  // Top bar buttons
  const activeLoop = ["bootstrap", "running", "thinking", "playing"].includes(st.mode);
  const startBtn = $("#btn-start");
  $("#start-svg").innerHTML = activeLoop
    ? '<rect x="2" y="2" width="6" height="6" fill="currentColor"/>'
    : '<path d="M2 1 L9 5 L2 9 Z" fill="currentColor"/>';
  $("#start-label").textContent = activeLoop ? "Stop" : "Start";
  startBtn.classList.toggle("primary", !activeLoop);
  startBtn.classList.toggle("danger", activeLoop);
  startBtn.disabled = st.mode === "unconfigured";

  const pauseBtn = $("#btn-pause");
  if (st.mode === "paused") {
    pauseBtn.textContent = "Resume";
    pauseBtn.disabled = false;
  } else {
    pauseBtn.textContent = "Pause";
    pauseBtn.disabled = !activeLoop;
  }

  const ovBtn = $("#btn-overlay");
  ovBtn.classList.toggle("on", S.overlayEnabled);
  ovBtn.disabled = !S.overlaySupported;

  const thinkingNow = st.mode === "thinking" && S.pendingMove != null;
  $("#btn-playnow").hidden = !thinkingNow;
  $("#turn-playnow").hidden = !thinkingNow;
  $("#turn-abort").hidden = st.mode !== "thinking";
  $("#btn-rescan").disabled = st.mode === "unconfigured";

  // Hero Engine Move
  const evalEl = $("#turn-eval");
  if (S.lastEval) {
    evalEl.hidden = false;
    evalEl.textContent = fmtEval(S.lastEval);
  } else {
    evalEl.hidden = true;
  }

  let activeSan = null;
  if (st.mode === "thinking" && S.pendingMove) {
    activeSan = S.pendingMove.san;
    $(".turn-label").textContent = "Planned move";
    $("#turn-move").textContent = S.pendingMove.san;
    const rk = $("#turn-rank");
    rk.hidden = false;
    rk.textContent = S.pendingMove.rank === 0 ? "BOOK" : `#${S.pendingMove.rank}`;
    $("#turn-think").textContent = `Think ${S.pendingMove.think_sec}s · Left ${(st.pending_wait_sec ?? S.pendingMove.wait_sec).toFixed(1)}s`;
  } else if (st.mode === "running" && S.advisedMove && !S.autoPlay) {
    activeSan = S.advisedMove.san;
    $(".turn-label").textContent = "Suggested move";
    $("#turn-move").textContent = S.advisedMove.san;
    const rk = $("#turn-rank");
    rk.hidden = false;
    rk.textContent = S.advisedMove.rank === 0 ? "BOOK" : `#${S.advisedMove.rank}`;
    $("#turn-think").textContent = "Guide Only · Play on board";
  } else if (st.mode !== "playing") {
    $(".turn-label").textContent = S.autoPlay ? "Chosen move" : "Suggested move";
    $("#turn-move").textContent = "—";
    $("#turn-rank").hidden = true;
    $("#turn-think").textContent = S.bootstrapped ? "Waiting for turn" : "Idle";
    const fill = $("#think-fill");
    fill.style.transition = "none";
    fill.style.width = "0%";
  }

  const resEl = $("#q-color-resolved");
  if (resEl) {
    resEl.textContent = st.my_color === "auto" && S.bootstrapped
      ? `(${S.effective_my_color === "w" ? "W" : "B"})` : "";
  }

  renderEvalBar(S.lastEval);
  renderMultiPV(S.candidates, activeSan);
  renderAlertBanner(st);
  paintBoard(S.lastMeta ?? {});
}

function renderAlertBanner(st) {
  const bar = $("#alert-bar");
  const msg = $("#alert-msg");
  const btn = $("#alert-btn");
  const btn2 = $("#alert-btn2");
  S._alertAction = null;
  S._alertAction2 = null;
  btn.hidden = true;
  btn2.hidden = true;

  if (st.mode === "unconfigured") {
    bar.hidden = false;
    bar.className = "warn";
    msg.textContent = "No chessboard locked yet. Make chess.com visible and click Auto-Align.";
    btn.hidden = false;
    btn.textContent = "Auto-Align Now";
    S._alertAction = () => runAutoAlign();
    btn2.hidden = false;
    btn2.textContent = "Manual Calibrate";
    S._alertAction2 = () => openCalibration(st.calibration);
    return;
  }
  if (st.mode === "error") {
    bar.hidden = false;
    bar.className = "err";
    msg.textContent = `Worker error: ${st.last_error ?? "unknown fault"}`;
    btn.hidden = false;
    btn.textContent = "Re-scan";
    S._alertAction = () => postControl("rebootstrap");
    return;
  }
  if (st.mode === "paused") {
    bar.hidden = false;
    bar.className = "warn";
    msg.textContent = "Paused — move execution disabled until resumed.";
    btn.hidden = false;
    btn.textContent = "Resume";
    S._alertAction = () => postControl("resume");
    return;
  }
  if (st.mode === "bootstrap") {
    bar.hidden = false;
    if (st.bootstrap_reason === "covered" || (st.grid_lock_score != null && st.grid_lock_score < 1.4)) {
      bar.className = "warn";
      msg.textContent = "Board covered or moved — auto-relocking, or click Auto-Align when chess.com is visible.";
      btn.hidden = false;
      btn.textContent = "Auto-Align";
      S._alertAction = () => runAutoAlign();
      btn2.hidden = false;
      btn2.textContent = "Calibrate";
      S._alertAction2 = () => openCalibration(st.calibration);
      return;
    }
    if (st.bootstrap_reason === "misaligned") {
      bar.className = "warn";
      msg.textContent = "Board box edges are slightly off — click Auto-Align to snap to exact grid lines.";
      btn.hidden = false;
      btn.textContent = "Auto-Align";
      S._alertAction = () => runAutoAlign();
      btn2.hidden = false;
      btn2.textContent = "Calibrate";
      S._alertAction2 = () => openCalibration(st.calibration);
      return;
    }
    if (st.bootstrap_reason === "midgame") {
      bar.className = "info";
      if (st.has_cached_templates) {
        msg.textContent = "Mid-game detected. Make or wait for 1 move to auto-attach, or select turn now:";
        btn.hidden = false;
        btn.textContent = "White to move";
        S._alertAction = () => attachMidgame("w");
        btn2.hidden = false;
        btn2.textContent = "Black to move";
        S._alertAction2 = () => attachMidgame("b");
      } else {
        bar.className = "warn";
        msg.textContent = "First-time setup: open a starting position once so Crawl learns piece shapes (mid-game works automatically afterward).";
      }
      return;
    }
    bar.className = "info";
    msg.textContent = "Scanning chessboard…";
    return;
  }
  if (st.mode === "running" && st.desynced) {
    bar.hidden = false;
    bar.className = "warn";
    msg.textContent = "Board out of sync — auto-syncing shortly, or pick active turn right now:";
    btn.hidden = false;
    btn.textContent = "Sync: White to move";
    S._alertAction = () => resyncBoard("w");
    btn2.hidden = false;
    btn2.textContent = "Sync: Black to move";
    S._alertAction2 = () => resyncBoard("b");
    return;
  }
  bar.hidden = true;
}

async function resyncBoard(turn = null) {
  const b = $("#btn-resync");
  if (b) { b.disabled = true; b.textContent = "Syncing…"; }
  try {
    const r = await fetch("/api/control/resync", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(turn ? { turn } : {}),
    });
    const body = await r.json().catch(() => ({}));
    if (!r.ok) showToast(body.error ?? "Board sync failed", "err");
    else showToast(`Synced (${body.turn === "w" ? "White" : "Black"} to move)`);
  } catch {
    showToast("Sync request failed", "err");
  } finally {
    if (b) { b.disabled = false; b.textContent = "Sync Board"; }
  }
}

async function attachMidgame(turn) {
  const r = await fetch("/api/control/attach_midgame", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ turn }),
  });
  const body = await r.json().catch(() => ({}));
  if (!r.ok) showToast(body.error ?? "Mid-game attach failed", "err");
  else showToast(`Attached mid-game (${turn === "w" ? "White" : "Black"} to move)`);
}

async function runAutoAlign() {
  const btn = $("#btn-autoalign");
  btn.disabled = true;
  btn.textContent = "Aligning…";
  try {
    const r = await fetch("/api/calibration/auto_apply", { method: "POST" });
    const res = await r.json();
    if (res.ok) {
      showToast(`Locked board (${res.rect.w}px · lock ${res.grid_lock})`);
    } else {
      showToast(`Board not found (${res.reason ?? "hidden"}) — keep chess.com visible`, "warn");
    }
  } catch {
    showToast("Auto-Align request failed", "err");
  } finally {
    btn.disabled = false;
    btn.textContent = "Auto-Align";
  }
}

/* ------------------------------- board canvas ---------------------------- */

const canvas = $("#board-canvas");
const ctx = canvas.getContext("2d");
let bitmap = null;

function paintBoard(meta = {}) {
  const n = canvas.width;
  const sq = n / 8;
  ctx.clearRect(0, 0, n, n);
  if (!bitmap) {
    for (let r = 0; r < 8; r++) {
      for (let c = 0; c < 8; c++) {
        ctx.fillStyle = (r + c) % 2 ? "#4B634E" : "#CBD5C0";
        ctx.fillRect(c * sq, r * sq, sq, sq);
      }
    }
    ctx.fillStyle = "rgba(13, 16, 20, 0.72)";
    ctx.fillRect(n * 0.16, n * 0.44, n * 0.68, n * 0.12);
    ctx.fillStyle = "#F1F5F9";
    ctx.font = "600 22px Segoe UI, sans-serif";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText("Click Start or Auto-Align to stream board", n / 2, n / 2);
    return;
  }

  ctx.drawImage(bitmap, 0, 0, n, n);
  const orient = meta.orientation ?? S.orientation ?? "w";

  // Last-move square highlights
  const uci = meta.last_move_uci;
  if (uci && uci.length >= 4) {
    for (const part of [uci.slice(0, 2), uci.slice(2, 4)]) {
      const box = sqToRect(part, orient, sq);
      if (!box) continue;
      ctx.fillStyle = "rgba(59, 130, 246, 0.22)";
      ctx.fillRect(box[0], box[1], sq, sq);
      ctx.strokeStyle = "rgba(59, 130, 246, 0.85)";
      ctx.lineWidth = 3;
      ctx.strokeRect(box[0] + 1.5, box[1] + 1.5, sq - 3, sq - 3);
    }
  }

  // Secondary candidate (#2) subtle arrow in Guide mode
  const primaryUci = S.pendingMove?.uci || S.advisedMove?.uci;
  if (!S.autoPlay && primaryUci && S.candidates.length >= 2) {
    const c2 = S.candidates[1]?.uci;
    if (c2 && c2 !== primaryUci) {
      drawBoardArrow(c2, orient, sq, "rgba(148, 163, 184, 0.65)", 0.085, false);
    }
  }

  // Primary recommended / planned arrow
  if (primaryUci && primaryUci.length >= 4) {
    const col = S.autoPlay ? "rgba(59, 130, 246, 0.92)" : "rgba(16, 185, 129, 0.94)";
    drawBoardArrow(primaryUci, orient, sq, col, 0.135, true);
  }
}

function sqToRect(part, orient, sq) {
  const file = part.charCodeAt(0) - 97;
  const rank = parseInt(part[1], 10);
  if (file < 0 || file > 7 || rank < 1 || rank > 8) return null;
  let vis = (8 - rank) * 8 + file;
  if (orient === "b") vis = 63 - vis;
  return [(vis % 8) * sq, Math.floor(vis / 8) * sq];
}

function sqToCenter(part, orient, sq) {
  const rc = sqToRect(part, orient, sq);
  return rc ? [rc[0] + sq * 0.5, rc[1] + sq * 0.5] : null;
}

function drawBoardArrow(uci, orient, sq, color, widthFrac, withHalo) {
  const p0 = sqToCenter(uci.slice(0, 2), orient, sq);
  const p1 = sqToCenter(uci.slice(2, 4), orient, sq);
  if (!p0 || !p1) return;
  const [x0, y0] = p0;
  const [x1, y1] = p1;
  const ang = Math.atan2(y1 - y0, x1 - x0);
  const head = sq * (withHalo ? 0.34 : 0.25);
  const sx = x0 + Math.cos(ang) * sq * 0.14;
  const sy = y0 + Math.sin(ang) * sq * 0.14;
  const endX = x1 - Math.cos(ang) * head * 0.6;
  const endY = y1 - Math.sin(ang) * head * 0.6;

  ctx.save();
  if (withHalo) {
    ctx.strokeStyle = color;
    ctx.lineWidth = 4;
    ctx.beginPath();
    ctx.arc(x0, y0, sq * 0.42, 0, Math.PI * 2);
    ctx.stroke();
  }
  ctx.shadowColor = "rgba(0, 0, 0, 0.45)";
  ctx.shadowBlur = 8;
  ctx.strokeStyle = color;
  ctx.fillStyle = color;
  ctx.lineWidth = Math.max(7, sq * widthFrac);
  ctx.lineCap = "round";
  ctx.beginPath();
  ctx.moveTo(sx, sy);
  ctx.lineTo(endX, endY);
  ctx.stroke();

  ctx.beginPath();
  ctx.moveTo(x1, y1);
  ctx.lineTo(x1 - head * Math.cos(ang - Math.PI / 6), y1 - head * Math.sin(ang - Math.PI / 6));
  ctx.lineTo(x1 - head * Math.cos(ang + Math.PI / 6), y1 - head * Math.sin(ang + Math.PI / 6));
  ctx.closePath();
  ctx.fill();
  ctx.restore();
}

/* ------------------------------- events ---------------------------------- */

function onEvent(e) {
  const d = e.data ?? {};
  switch (e.kind) {
    case "analysis_done": {
      S.candidates = d.candidates ?? [];
      if (S.candidates.length) S.lastEval = { cp: S.candidates[0].cp, mate: S.candidates[0].mate };
      renderEvalBar(S.lastEval);
      renderMultiPV(S.candidates, S.pendingMove?.san || S.advisedMove?.san);
      const evalEl = $("#turn-eval");
      if (S.lastEval && evalEl) { evalEl.hidden = false; evalEl.textContent = fmtEval(S.lastEval); }
      break;
    }
    case "think_started": {
      $(".turn-label").textContent = d.guide_only ? "Suggested move" : "Planned move";
      $("#turn-move").textContent = d.san ?? "—";
      const rk = $("#turn-rank");
      rk.hidden = false;
      rk.textContent = d.rank === 0 ? "BOOK" : `#${d.rank}`;
      $("#turn-think").textContent = d.guide_only ? "Guide Only · Play on board" : `Think ${d.think_sec}s · Left ${d.wait_sec}s`;
      const fill = $("#think-fill");
      fill.style.transition = "none";
      fill.style.width = d.guide_only ? "100%" : "0%";
      if (!d.guide_only) {
        requestAnimationFrame(() => {
          fill.style.transition = `width ${Math.max(0.1, d.wait_sec ?? 0.1)}s linear`;
          fill.style.width = "100%";
        });
      }
      if (d.uci) {
        S.pendingMove = d.guide_only ? null : d;
        S.advisedMove = d.guide_only ? d : null;
        renderMultiPV(S.candidates, d.san);
        paintBoard(S.lastMeta ?? {});
      }
      break;
    }
    case "board_resynced":
      showToast(`Board synced (${d.turn === "w" ? "White" : "Black"} to move)`);
      break;
    case "auto_relocked":
      showToast(`Auto-relocked board (${d.rect?.w ?? "?"}px · lock ${d.grid_lock})`);
      break;
    case "move_retry":
      showToast(`Retrying ${d.san} (attempt ${d.attempt})`, "warn");
      break;
    case "move_failed":
      showToast(`Could not verify ${d.san} — check board`, "err");
      break;
    case "failsafe_abort":
      showToast("Paused by corner mouse failsafe", "warn");
      break;
    default:
      break;
  }
}

/* ------------------------------- stats & table --------------------------- */

function renderStats(p) {
  S.agg = p.aggregate;
  S.moves = p.moves ?? [];
  renderKpis();
  renderPaceStrip();
  renderTable();
}

function renderKpis() {
  const a = S.agg;
  $("#k-moves").textContent = a?.our_moves != null ? String(a.our_moves) : "0";
  $("#k-acpl").textContent = a?.mean_eval_delta_cp != null ? `${Math.round(a.mean_eval_delta_cp)} cp` : "—";
  $("#k-top1").textContent = a?.rank1_rate != null ? `${Math.round(a.rank1_rate * 100)}%` : "—";
  $("#k-p50").textContent = a?.p50_think_sec != null ? `${a.p50_think_sec}s` : "—";
}

function renderPaceStrip() {
  const strip = $("#pace-strip");
  const recent = [...S.moves].slice(0, 32).reverse();
  if (!recent.length) {
    strip.innerHTML = `<span class="pace-empty">Think-time pulse appears as moves are played.</span>`;
    return;
  }
  const maxT = Math.max(8, ...recent.filter((m) => m.by_me).map((m) => m.think_sec ?? 0));
  strip.innerHTML = recent.map((m) => {
    if (!m.by_me) return `<div class="pace-bar opp" title="#${m.ply} ${m.san} (Opp)"></div>`;
    const h = Math.max(6, Math.round(((m.think_sec ?? 0.5) / maxT) * 30));
    const cls = m.chosen_rank === 0 ? "book" : m.chosen_rank && m.chosen_rank > 1 ? "non1" : "";
    const rk = m.chosen_rank === 0 ? "Book" : `#${m.chosen_rank}`;
    return `<div class="pace-bar ${cls}" style="height:${h}px" title="#${m.ply} ${m.san} · ${m.think_sec ?? 0}s · ${rk}"></div>`;
  }).join("");
  strip.scrollLeft = strip.scrollWidth;
}

function renderTable() {
  let rows = [...S.moves];
  if (!S.tblNewestFirst) rows.reverse();
  rows = rows.filter((m) => {
    if (S.tblFilter === "us") return m.by_me;
    if (S.tblFilter === "non1") return m.by_me && m.chosen_rank != null && m.chosen_rank !== 1;
    if (S.tblFilter === "err") return (m.eval_delta_cp ?? 0) >= 100;
    return true;
  });
  $("#tbl-count").textContent = String(S.moves.length);
  $("#tbl-empty").style.display = rows.length ? "none" : "block";
  const body = $("#tbl-body");
  body.innerHTML = "";
  const maxT = Math.max(10, ...S.moves.map((m) => m.think_sec ?? 0));
  for (const m of rows.slice(0, 200)) {
    const tr = document.createElement("tr");
    let cls = m.by_me ? "us" : "opp";
    if (m.by_me && m.eval_delta_cp != null) {
      if (m.eval_delta_cp >= 200) cls += " blunder";
      else if (m.eval_delta_cp >= 80) cls += " mistake";
    }
    tr.className = cls;
    const rankTxt = !m.by_me ? "—" : m.chosen_rank === 0 ? "Book" : (m.chosen_rank != null ? `#${m.chosen_rank}` : "—");
    const lossTxt = !m.by_me || m.eval_delta_cp == null ? "—" : `${Math.round(m.eval_delta_cp)}cp`;
    const thinkW = m.by_me && m.think_sec != null ? Math.max(4, Math.min(44, Math.round((m.think_sec / maxT) * 44))) : 0;
    const thinkHtml = m.by_me && m.think_sec != null
      ? `<span class="think-cell"><span class="think-mini" style="width:${thinkW}px"></span>${m.think_sec.toFixed(1)}s</span>`
      : "—";
    tr.innerHTML = `
      <td>${m.ply}</td>
      <td><b>${m.san}</b></td>
      <td>${m.by_me ? "Us" : "Opp"}</td>
      <td>${thinkHtml}</td>
      <td>${rankTxt}</td>
      <td class="loss">${lossTxt}</td>
      <td>${(m.phase ?? "").slice(0, 4)}</td>
    `;
    body.appendChild(tr);
  }
}

/* ------------------------------- logs ------------------------------------ */

function pushLog(rec) {
  S.logs.push(rec);
  if (S.logs.length > 400) S.logs.splice(0, S.logs.length - 400);
  updateLogCounts();
  if (logMatches(rec)) appendLogLine(rec);
}

function logMatches(rec) {
  const lvl = (rec.level ?? "INFO").toUpperCase();
  if (S.conFilter === "inf" && lvl !== "INFO") return false;
  if (S.conFilter === "wrn" && lvl !== "WARNING") return false;
  if (S.conFilter === "err" && lvl !== "ERROR" && lvl !== "CRITICAL") return false;
  if (S.conSearch) {
    const q = S.conSearch.toLowerCase();
    return (`${rec.logger ?? ""} ${rec.msg ?? ""}`).toLowerCase().includes(q);
  }
  return true;
}

function appendLogLine(rec) {
  const sc = $("#con-scroll");
  const d = document.createElement("div");
  const lvl = (rec.level ?? "INFO").toUpperCase();
  d.className = "ln" + (lvl === "WARNING" ? " wrn" : (lvl === "ERROR" || lvl === "CRITICAL") ? " err" : "");
  const t = new Date(rec.ts_ms ?? Date.now()).toTimeString().slice(0, 8);
  d.innerHTML = `<span class="ts">${t}</span> ${lvl.slice(0, 3)} ${escapeHtml(rec.logger ?? "")} - ${escapeHtml(rec.msg ?? "")}`;
  sc.appendChild(d);
  while (sc.childNodes.length > 350) sc.removeChild(sc.firstChild);
  if (S.follow) sc.scrollTop = sc.scrollHeight;
}

function rebuildLogs() {
  const sc = $("#con-scroll");
  sc.innerHTML = "";
  for (const r of S.logs) if (logMatches(r)) appendLogLine(r);
}

function updateLogCounts() {
  let w = 0, e = 0;
  for (const r of S.logs) {
    const l = (r.level ?? "").toUpperCase();
    if (l === "WARNING") w++;
    else if (l === "ERROR" || l === "CRITICAL") e++;
  }
  $("#wrn-count").textContent = w ? `(${w})` : "";
  $("#err-count").textContent = e ? `(${e})` : "";
  const badge = $("#log-alert-badge");
  if (badge) {
    if (e > 0) { badge.hidden = false; badge.className = "mono tab-badge err"; badge.textContent = `${e}E`; }
    else if (w > 0) { badge.hidden = false; badge.className = "mono tab-badge warn"; badge.textContent = `${w}W`; }
    else { badge.hidden = true; }
  }
}

function escapeHtml(s) {
  return String(s).replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c]));
}

/* ------------------------------- controls -------------------------------- */

async function postControl(name, body = null) {
  const opts = { method: "POST" };
  if (body) {
    opts.headers = { "Content-Type": "application/json" };
    opts.body = JSON.stringify(body);
  }
  const r = await fetch(`/api/control/${name}`, opts);
  const res = await r.json().catch(() => ({}));
  if (!r.ok) showToast(res.error ?? `${name} failed`, "err");
  return r.ok ? res : null;
}

function syncQuickBar(cfg) {
  if (!cfg) return;
  const ap = String(cfg.capture?.auto_play ?? true);
  $$("#q-mode button").forEach((b) => b.classList.toggle("on", b.dataset.val === ap));

  const col = cfg.capture?.my_color ?? "auto";
  $$("#q-color button").forEach((b) => b.classList.toggle("on", b.dataset.val === col));

  const band = cfg.policy?.band ?? 1800;
  $("#q-band").value = band;
  $("#q-band-val").textContent = `${band} · ${bandTierLabel(band)}`;

  const init = Math.round(cfg.time_control?.initial_sec ?? 600);
  const inc = Math.round(cfg.time_control?.increment_sec ?? 0);
  $$("#q-tc button").forEach((b) => {
    b.classList.toggle("on", Number(b.dataset.init) === init && Number(b.dataset.inc) === inc);
  });
  $("#q-tc-custom").textContent = `${Math.round(init / 60)}+${inc}`;
}

async function syncWindowStatus() {
  try {
    const r = await fetch("/api/window/status");
    const st = await r.json();
    S.pinned = Boolean(st.pinned);
    S.compact = Boolean(st.compact);
    $("#btn-pin").classList.toggle("on", S.pinned);
    $("#btn-compact").classList.toggle("on", S.compact);
    document.body.classList.toggle("compact-mode", S.compact);
  } catch { /* ignore */ }
}

// Workbench tabs (Moves | Stats | Logs)
$$("#work-tabs button[role='tab']").forEach((btn) => {
  btn.addEventListener("click", () => {
    const target = btn.dataset.wtab;
    S.workTab = target;
    $$("#work-tabs button[role='tab']").forEach((b) => b.classList.toggle("on", b === btn));
    $$(".work-pane").forEach((p) => { p.hidden = p.id !== `pane-${target}`; });
  });
});

// Move table filters & sort
$$("#tbl-toolbar .chip[data-f]").forEach((b) => b.addEventListener("click", () => {
  S.tblFilter = b.dataset.f;
  $$("#tbl-toolbar .chip[data-f]").forEach((x) => x.classList.toggle("on", x === b));
  renderTable();
}));
$("#tbl-sortbtn").addEventListener("click", (e) => {
  S.tblNewestFirst = !S.tblNewestFirst;
  e.target.textContent = S.tblNewestFirst ? "Newest ↓" : "Oldest ↑";
  renderTable();
});

// Log filters
$$("#con-toolbar .chip[data-l]").forEach((b) => b.addEventListener("click", () => {
  S.conFilter = b.dataset.l;
  $$("#con-toolbar .chip[data-l]").forEach((x) => x.classList.toggle("on", x === b));
  rebuildLogs();
}));
$("#con-search").addEventListener("input", (e) => { S.conSearch = e.target.value; rebuildLogs(); });
$("#con-follow").addEventListener("click", (e) => {
  S.follow = !S.follow;
  e.target.classList.toggle("on", S.follow);
  if (S.follow) $("#con-scroll").scrollTop = $("#con-scroll").scrollHeight;
});

// Quick setup controls
window.addEventListener("crawl:config-updated", (e) => syncQuickBar(e.detail));

$$("#q-mode button").forEach((b) => b.addEventListener("click", async () => {
  const auto_play = b.dataset.val === "true";
  const ok = await patchConfigImmediate({ capture: { auto_play } },
    auto_play ? "Mode: Auto-Play" : "Mode: Guide Only (arrows only)");
  if (ok) syncQuickBar(getLoadedConfig());
}));

$$("#q-color button").forEach((b) => b.addEventListener("click", async () => {
  const my_color = b.dataset.val;
  const ok = await patchConfigImmediate({ capture: { my_color } },
    `Playing as ${my_color === "auto" ? "Auto" : my_color === "w" ? "White" : "Black"}`);
  if (ok) syncQuickBar(getLoadedConfig());
}));

let bandDebounce = null;
$("#q-band").addEventListener("input", (e) => {
  const val = Number(e.target.value);
  $("#q-band-val").textContent = `${val} · ${bandTierLabel(val)}`;
  clearTimeout(bandDebounce);
  bandDebounce = setTimeout(async () => {
    const ok = await patchConfigImmediate({ policy: { band: val } }, `Skill band: ${val}`);
    if (ok) syncQuickBar(getLoadedConfig());
  }, 180);
});

$$("#q-tc button").forEach((b) => b.addEventListener("click", async () => {
  const initial_sec = Number(b.dataset.init);
  const increment_sec = Number(b.dataset.inc);
  const ok = await patchConfigImmediate({ time_control: { initial_sec, increment_sec } },
    `Clock preset: ${Math.round(initial_sec / 60)}+${increment_sec}`);
  if (ok) syncQuickBar(getLoadedConfig());
}));

$("#btn-toggle-sync").addEventListener("click", () => {
  const d = $("#sync-drawer");
  d.hidden = !d.hidden;
  if (!d.hidden) $("#sync-min").focus();
});

$("#btn-sync-clock").addEventListener("click", async () => {
  const m = Math.max(0, Number($("#sync-min").value || 0));
  const s = Math.max(0, Math.min(59, Number($("#sync-sec").value || 0)));
  const total = m * 60 + s;
  if (total <= 0) { showToast("Enter remaining minutes or seconds", "warn"); return; }
  const res = await postControl("clock", { remaining_sec: total });
  if (res) {
    if (res.remaining == null) showToast("Start a game before syncing live clock", "warn");
    else {
      showToast(`Clock synced to ${fmtClock(res.remaining)}`);
      $("#sync-drawer").hidden = true;
    }
  }
});

// Top Command Bar actions
$("#btn-start").addEventListener("click", () => {
  const active = ["bootstrap", "running", "thinking", "playing"].includes(S.mode);
  postControl(active ? "stop" : "start");
});
$("#btn-pause").addEventListener("click", () => {
  postControl(S.mode === "paused" ? "resume" : "pause");
});
$("#btn-playnow").addEventListener("click", () => postControl("play_now"));
$("#turn-playnow").addEventListener("click", () => postControl("play_now"));
$("#turn-abort").addEventListener("click", () => postControl("abort_turn"));
$("#btn-rescan").addEventListener("click", () => postControl("rebootstrap"));
$("#btn-resync").addEventListener("click", () => resyncBoard(null));
$("#btn-footer-sync").addEventListener("click", () => resyncBoard(null));
$("#btn-autoalign").addEventListener("click", () => runAutoAlign());
$("#btn-calib").addEventListener("click", () => openCalibration(S.calibration));
$("#alert-btn").addEventListener("click", () => { if (S._alertAction) S._alertAction(); });
$("#alert-btn2").addEventListener("click", () => { if (S._alertAction2) S._alertAction2(); });

$("#btn-flip-turn").addEventListener("click", async () => {
  const curTurn = S.fen ? S.fen.split(" ")[1] : "w";
  const nextTurn = curTurn === "w" ? "b" : "w";
  const res = await postControl("set_turn", { turn: nextTurn });
  if (res) showToast(`Side to move -> ${nextTurn === "w" ? "White" : "Black"}`);
});

$("#btn-overlay").addEventListener("click", async () => {
  const next = !S.overlayEnabled;
  const r = await fetch("/api/overlay/toggle", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ enabled: next }),
  });
  const res = await r.json().catch(() => ({}));
  S.overlayEnabled = Boolean(res.enabled);
  $("#btn-overlay").classList.toggle("on", S.overlayEnabled);
  showToast(S.overlayEnabled ? "Board HUD Overlay ON (click-through over chess.com)" : "Board HUD Overlay OFF");
});

$("#btn-pin").addEventListener("click", async () => {
  const next = !S.pinned;
  const r = await fetch("/api/window/pin", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ pinned: next }),
  });
  const res = await r.json().catch(() => ({}));
  if (res.ok) {
    S.pinned = Boolean(res.pinned);
    $("#btn-pin").classList.toggle("on", S.pinned);
    showToast(S.pinned ? "Window pinned Always on Top" : "Window unpinned");
  } else {
    showToast(res.error ?? "Could not pin window", "warn");
  }
});

$("#btn-compact").addEventListener("click", async () => {
  const next = !S.compact;
  S.compact = next;
  document.body.classList.toggle("compact-mode", next);
  $("#btn-compact").classList.toggle("on", next);
  try {
    const r = await fetch("/api/window/compact", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ compact: next }),
    });
    const res = await r.json().catch(() => ({}));
    if (res.ok && res.pinned != null) {
      S.pinned = Boolean(res.pinned);
      $("#btn-pin").classList.toggle("on", S.pinned);
    }
  } catch { /* CSS compact still applies */ }
});

function toggleBench(open) {
  const shouldOpen = open ?? !document.body.classList.contains("bench-open");
  document.body.classList.toggle("bench-open", shouldOpen);
  $("#bench-backdrop").hidden = !shouldOpen;
}
$("#btn-bench").addEventListener("click", () => toggleBench());
$("#bench-close").addEventListener("click", () => toggleBench(false));
$("#bench-backdrop").addEventListener("click", () => toggleBench(false));

$("#btn-theme").addEventListener("click", () => {
  const next = document.documentElement.dataset.theme === "ink" ? "paper" : "ink";
  document.documentElement.dataset.theme = next;
  localStorage.setItem("crawl-theme", next);
});

$("#btn-quit").addEventListener("click", async () => {
  showToast("Shutting down Crawl server…");
  try {
    await fetch("/api/control/shutdown", { method: "POST" });
  } catch { /* server already exiting */ }
  window.close();
});

$("#btn-copy-fen").addEventListener("click", () => {
  if (!S.fen) return;
  navigator.clipboard?.writeText(S.fen);
  showToast("FEN copied");
});

$("#btn-export").addEventListener("click", async () => {
  const r = await fetch("/api/stats/history?limit=500");
  const blob = await r.blob();
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "crawl-stats.json";
  a.click();
  URL.revokeObjectURL(a.href);
});

/* ------------------------------- shortcuts ------------------------------- */

document.addEventListener("keydown", (e) => {
  const inField = /INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName ?? "");
  if (e.ctrlKey && e.shiftKey && e.key.toLowerCase() === "s") {
    e.preventDefault();
    $("#btn-start").click();
  } else if (e.ctrlKey && e.shiftKey && e.key.toLowerCase() === "c") {
    e.preventDefault();
    openCalibration(S.calibration);
  } else if (e.ctrlKey && e.key.toLowerCase() === "s") {
    e.preventDefault();
    window.dispatchEvent(new CustomEvent("crawl:apply"));
  } else if (e.key === "Escape" && document.body.classList.contains("bench-open")) {
    toggleBench(false);
  } else if (e.key === "/" && !inField && !$("#calib").open) {
    e.preventDefault();
    $$("#work-tabs button[data-wtab='logs']")[0]?.click();
    $("#con-search").focus();
  }
});

/* ------------------------------- boot ------------------------------------ */

document.documentElement.dataset.theme =
  new URLSearchParams(location.search).get("theme") ||
  localStorage.getItem("crawl-theme") ||
  "ink";
paintBoard({});
initBench().then((cfg) => {
  syncQuickBar(cfg ?? getLoadedConfig());
  const bootTab = new URLSearchParams(location.search).get("tab");
  if (bootTab) {
    toggleBench(true);
    $(`#bench-tabs button[data-tab="${bootTab}"]`)?.click();
  }
});
syncWindowStatus();
connect();
