/* Crawl Console — Tuning, Timing Lab, Policy Lab, Settings, and Calibration. */

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));

const BAND_TIERS = [
  [1200, "Casual"],
  [1500, "Intermediate"],
  [1800, "Club"],
  [2100, "Expert"],
  [2400, "Master"],
  [2550, "IM"],
  [2700, "GM"],
];

export function bandTierLabel(band) {
  let best = BAND_TIERS[0][1];
  for (const [r, name] of BAND_TIERS) {
    if (band >= r - 125) best = name;
  }
  return best;
}

const BASIC_SCHEMA = [
  {
    g: "Game Setup", scope: "Instant / Next game",
    fields: [
      { k: "capture.my_color", label: "Play as", t: "seg", opts: [["auto", "Auto"], ["w", "White"], ["b", "Black"]], hint: "Auto detects the color at the bottom of the board on game start.", scope: "HOT" },
      { k: "capture.auto_play", label: "Assist mode", t: "seg", opts: [[true, "Auto-Play"], [false, "Guide Only"]], hint: "Guide Only shows move arrows without touching your mouse.", scope: "HOT" },
      { k: "policy.band", label: "Skill rating band", t: "num", min: 1200, max: 2700, step: 25, unit: "Elo", hint: "Controls human move accuracy and error rate (2500–2700 = IM/GM).", scope: "HOT" },
      { k: "time_control.initial_sec", label: "Initial clock", t: "num", min: 30, max: 3600, step: 30, unit: "sec", hint: "Used to pace move timing (600s = 10 min).", scope: "NEXT" },
      { k: "time_control.increment_sec", label: "Increment per move", t: "num", min: 0, max: 60, step: 1, unit: "sec", scope: "NEXT" },
      { k: "policy.book", label: "Opening book (.bin)", t: "text", placeholder: "Optional Polyglot .bin path", hint: "Leave empty to let Stockfish + humanizer play openings.", scope: "HOT" },
    ],
  },
];

const ADVANCED_SCHEMA = [
  {
    g: "Stockfish Engine", scope: "Path/Threads/Hash restart engine",
    fields: [
      { k: "stockfish.path", label: "Executable path", t: "text", scope: "ENGINE" },
      { k: "stockfish.threads", label: "CPU threads", t: "num", min: 1, max: 32, step: 1, scope: "ENGINE" },
      { k: "stockfish.hash_mb", label: "Hash memory", t: "num", min: 16, max: 4096, step: 16, unit: "MB", scope: "ENGINE" },
      { k: "stockfish.multipv", label: "Candidate lines (MultiPV)", t: "seg", opts: [[1, "1"], [2, "2"], [3, "3"], [4, "4"], [5, "5"], [6, "6"], [8, "8"]], scope: "HOT" },
      { k: "stockfish.nodes", label: "Nodes per move", t: "num", min: 0, max: 2000000, step: 25000, hint: "0 = use fixed depth instead.", scope: "HOT" },
      { k: "stockfish.depth", label: "Fallback depth", t: "num", min: 6, max: 30, step: 1, scope: "HOT" },
    ],
  },
  {
    g: "Capture & Aim", scope: "Monitor change needs re-calibration",
    fields: [
      { k: "capture.monitor", label: "Monitor index", t: "num", min: 1, max: 8, step: 1, scope: "RECAL" },
      { k: "capture.poll_idle_hz", label: "Idle scan rate", t: "num", min: 5, max: 30, step: 1, unit: "Hz", scope: "HOT" },
      { k: "capture.poll_active_hz", label: "Verify scan rate", t: "num", min: 10, max: 60, step: 1, unit: "Hz", scope: "HOT" },
      { k: "capture.settle_frames", label: "Settle frames", t: "num", min: 1, max: 10, step: 1, hint: "Higher prevents reading mid-animation.", scope: "HOT" },
      { k: "capture.aim_sigma_px", label: "Pointer aim jitter", t: "num", min: 0, max: 12, step: 0.5, unit: "px", scope: "HOT" },
    ],
  },
  {
    g: "Input & Promotion", scope: "Instant",
    fields: [
      { k: "input.promotion_piece", label: "Default promotion", t: "seg", opts: [["q", "Q"], ["r", "R"], ["b", "B"], ["n", "N"]], scope: "HOT" },
      { k: "input.promo_alt_prob", label: "Underpromotion chance", t: "num", min: 0, max: 1, step: 0.01, scope: "HOT" },
      { k: "input.verify_timeout", label: "Move verify timeout", t: "num", min: 0.5, max: 10, step: 0.1, unit: "sec", scope: "HOT" },
      { k: "input.retry_on_mismatch", label: "Retry attempts", t: "num", min: 0, max: 3, step: 1, scope: "HOT" },
    ],
  },
];

let CFG = null;
let DRAFT = null;
let META = null;
let TAB = "policy";
let toastTimer = null;

const deepCopy = (o) => JSON.parse(JSON.stringify(o));
const getPath = (o, p) => p.split(".").reduce((a, k) => (a == null ? undefined : a[k]), o);
const setPath = (o, p, v) => {
  const ks = p.split(".");
  const last = ks.pop();
  let t = o;
  for (const k of ks) {
    if (!t[k] || typeof t[k] !== "object") t[k] = {};
    t = t[k];
  }
  t[last] = v;
};

export function showToast(msg, level = "") {
  const el = $("#toast");
  if (!el) return;
  el.textContent = msg;
  el.className = level;
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, 3500);
}

function collectLeafPaths(obj, prefix, out) {
  if (!obj || typeof obj !== "object" || Array.isArray(obj)) return;
  for (const [k, v] of Object.entries(obj)) {
    const p = `${prefix}.${k}`;
    if (v && typeof v === "object" && !Array.isArray(v)) collectLeafPaths(v, p, out);
    else out.add(p);
  }
}

function dirtyPaths() {
  if (!CFG || !DRAFT) return [];
  const out = [];
  for (const g of [...BASIC_SCHEMA, ...ADVANCED_SCHEMA]) {
    for (const f of g.fields) {
      if (JSON.stringify(getPath(CFG, f.k)) !== JSON.stringify(getPath(DRAFT, f.k))) {
        out.push(f.k);
      }
    }
  }
  const tPaths = new Set();
  collectLeafPaths(CFG.timing ?? {}, "timing", tPaths);
  collectLeafPaths(DRAFT.timing ?? {}, "timing", tPaths);
  for (const p of tPaths) {
    if (JSON.stringify(getPath(CFG, p)) !== JSON.stringify(getPath(DRAFT, p))) {
      out.push(p);
    }
  }
  return out;
}

export async function patchConfigImmediate(patch, successMsg = "Saved") {
  const r = await fetch("/api/config", {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  const body = await r.json();
  if (!r.ok) {
    showToast(String(body.error ?? body.detail ?? "Failed to update setting"), "err");
    return false;
  }
  CFG = body.config ?? CFG;
  DRAFT = deepCopy(CFG);
  renderTab();
  window.dispatchEvent(new CustomEvent("crawl:config-updated", { detail: CFG }));
  const msg = formatApplyActions(body.actions, successMsg);
  showToast(msg.text, msg.level);
  return true;
}

function formatApplyActions(actions, fallback = "Settings saved") {
  const list = (actions ?? []).filter((a) => a && a !== "none");
  if (!list.length) return { text: fallback, level: "" };
  const notes = [];
  let level = "";
  if (list.includes("recalibrate")) {
    notes.push("Monitor changed — please re-calibrate board");
    level = "warn";
  }
  if (list.includes("engine_restart")) notes.push("Stockfish restarted");
  if (list.includes("rebootstrap")) notes.push("Re-scanning board");
  return { text: notes.join(" · "), level };
}

/* ------------------------------- boot ------------------------------------ */

export async function initBench() {
  const [cfgRes, metaRes] = await Promise.all([
    fetch("/api/config"),
    fetch("/api/meta"),
  ]);
  CFG = await cfgRes.json();
  META = await metaRes.json();
  DRAFT = deepCopy(CFG);

  $$("#bench-tabs button[role='tab']").forEach((b) =>
    b.addEventListener("click", () => {
      TAB = b.dataset.tab;
      $$("#bench-tabs button[role='tab']").forEach((x) => x.classList.toggle("on", x === b));
      renderTab();
    })
  );
  $("#apply-discard").addEventListener("click", () => {
    DRAFT = deepCopy(CFG);
    renderTab();
    showToast("Unsaved changes discarded");
  });
  $("#apply-save").addEventListener("click", applyAndSave);
  window.addEventListener("crawl:apply", () => { if (dirtyPaths().length) applyAndSave(); });

  renderTab();
  window.dispatchEvent(new CustomEvent("crawl:config-updated", { detail: CFG }));
  return CFG;
}

export function getLoadedConfig() {
  return CFG;
}

async function applyAndSave() {
  const dirty = dirtyPaths();
  if (!dirty.length) return;
  const patch = {};
  const timingDirty = dirty.some((p) => p.startsWith("timing."));
  for (const p of dirty) {
    if (!p.startsWith("timing.")) {
      setPath(patch, p, getPath(DRAFT, p));
    }
  }
  if (timingDirty) {
    patch.timing = DRAFT.timing && Object.keys(DRAFT.timing).length ? deepCopy(DRAFT.timing) : {};
  }
  const r = await fetch("/api/config", {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  const body = await r.json();
  if (!r.ok) {
    $("#apply-scope").textContent = String(body.error ?? body.detail ?? "Save failed").slice(0, 90);
    showToast(String(body.error ?? "Save failed"), "err");
    return;
  }
  CFG = body.config ?? CFG;
  DRAFT = deepCopy(CFG);
  renderTab();
  window.dispatchEvent(new CustomEvent("crawl:config-updated", { detail: CFG }));
  const msg = formatApplyActions(body.actions);
  showToast(msg.text, msg.level);
}

function updateApplyBar() {
  const dirty = dirtyPaths();
  const bar = $("#applybar");
  bar.classList.toggle("on", dirty.length > 0);
  if (!dirty.length) return;
  const scopes = new Set();
  for (const g of [...BASIC_SCHEMA, ...ADVANCED_SCHEMA]) {
    for (const f of g.fields) {
      if (dirty.includes(f.k)) scopes.add(f.scope);
    }
  }
  if (dirty.some((p) => p.startsWith("timing."))) scopes.add("HOT");
  $("#apply-count").textContent = `${dirty.length} unsaved change${dirty.length > 1 ? "s" : ""}`;
  const labels = {
    HOT: "applies immediately",
    NEXT: "next game",
    ENGINE: "restarts Stockfish",
    RECAL: "needs re-calibrate",
  };
  $("#apply-scope").textContent = [...scopes].map((s) => labels[s] ?? s).join(" · ");
}

function renderTab() {
  const body = $("#bench-body");
  if (!body || !DRAFT) return;
  body.innerHTML = "";
  if (TAB === "policy") renderPolicy(body);
  else if (TAB === "timing") renderTiming(body);
  else renderSettings(body);
  updateApplyBar();
}

/* ------------------------------ policy lab ------------------------------- */

function lerp(a, b, t) {
  if (Array.isArray(a)) return a.map((x, i) => lerp(x, b[i], t));
  if (typeof a === "object" && a !== null) {
    const out = {};
    for (const k of Object.keys(a)) out[k] = lerp(a[k], b[k], t);
    return out;
  }
  return a + (b - a) * t;
}

function interpBand(rating) {
  const anchors = META.anchors;
  const keys = Object.keys(anchors).map(Number).sort((a, b) => a - b);
  const r = Math.max(keys[0], Math.min(keys[keys.length - 1], rating));
  let lo = keys[0], hi = keys[keys.length - 1];
  for (let i = 0; i < keys.length - 1; i++) {
    if (keys[i] <= r && r <= keys[i + 1]) { lo = keys[i]; hi = keys[i + 1]; break; }
  }
  if (lo === hi) return anchors[String(lo)];
  return lerp(anchors[String(lo)], anchors[String(hi)], (r - lo) / (hi - lo));
}

function renderPolicy(body) {
  const anchors = META?.anchors ?? {};
  const keys = Object.keys(anchors).map(Number).sort((a, b) => a - b);
  const minB = keys[0] ?? 1200;
  const maxB = keys[keys.length - 1] ?? 2400;
  const band = getPath(DRAFT, "policy.band") ?? 1800;

  const box = document.createElement("div");
  box.className = "group";
  box.innerHTML = `
    <div class="group-h">
      <span class="group-title">Playing Strength</span>
      <span class="group-scope" id="pol-tier">${band} &middot; ${bandTierLabel(band)}</span>
    </div>
    <div class="field">
      <div class="ctrl">
        <input type="range" id="pol-range" min="${minB}" max="${maxB}" step="25" value="${Math.min(maxB, Math.max(minB, band))}">
        <input type="number" id="pol-num" min="${minB}" max="${maxB}" step="25" value="${band}">
      </div>
      <div style="display:flex;justify-content:space-between;font-size:11px;color:var(--ink-3);margin-top:2px" class="mono">
        ${keys.map((k) => `<span>${k}</span>`).join("")}
      </div>
    </div>
  `;
  body.appendChild(box);

  const bars = document.createElement("div");
  bars.className = "rankbars";
  body.appendChild(bars);

  const legend = document.createElement("div");
  legend.className = "rank-legend";
  legend.innerHTML = `
    <span><i style="background:var(--ok-solid)"></i>#1 Best</span>
    <span><i style="background:var(--accent-solid)"></i>#2</span>
    <span><i style="background:var(--rule-2)"></i>#3</span>
    <span><i style="background:var(--surface-3)"></i>#4–#5</span>
  `;
  body.appendChild(legend);

  const kv = document.createElement("div");
  kv.className = "kv-list";
  body.appendChild(kv);

  const update = (v) => {
    const clamped = Math.min(maxB, Math.max(minB, Number(v) || 1800));
    setPath(DRAFT, "policy.band", clamped);
    $("#pol-range", box).value = clamped;
    $("#pol-num", box).value = clamped;
    $("#pol-tier", box).textContent = `${clamped} · ${bandTierLabel(clamped)}`;
    updateApplyBar();
    drawPolicyDetails(clamped);
  };

  function drawPolicyDetails(rating) {
    const P = interpBand(rating);
    bars.innerHTML = ["opening", "middlegame", "endgame"].map((ph) => {
      const probs = P.rank_probs[ph];
      const segs = probs.map((p, i) =>
        `<i class="r${i + 1}" style="width:${(p * 100).toFixed(1)}%" title="Rank #${i + 1}: ${(p * 100).toFixed(0)}%">` +
        `${p >= 0.11 ? `${Math.round(p * 100)}%` : ""}</i>`
      ).join("");
      return `<div class="ph">${ph}</div><div class="bar">${segs}</div>`;
    }).join("");

    const er = P.error_rates_per_move;
    const fo = P.forced;
    kv.innerHTML = [
      ["Inaccuracy rate / move", `${(er.inaccuracy * 100).toFixed(1)}%`],
      ["Mistake rate / move", `${(er.mistake * 100).toFixed(1)}%`],
      ["Blunder rate / move", `${(er.blunder * 100).toFixed(1)}%`],
      ["Forced-move threshold", `${fo.only_move_gap_cp} cp`],
      ["Typical book exit", `Move ${P.book.max_move_mean.toFixed(0)} ± ${P.book.max_move_std.toFixed(1)}`],
    ].map(([k, v]) => `<div class="kv-row"><span>${k}</span><b class="mono">${v}</b></div>`).join("");
  }

  $("#pol-range", box).addEventListener("input", (e) => update(e.target.value));
  $("#pol-num", box).addEventListener("change", (e) => update(e.target.value));
  drawPolicyDetails(band);
}

/* ------------------------------ timing lab ------------------------------- */

const TIMING_PRESETS = {
  Opening: { move_number: 5, piece_count: 32, eval_spread: 20, n_candidates: 3, clock_frac: 0.95, phase: "opening", is_capture: false },
  Middlegame: { move_number: 22, piece_count: 22, eval_spread: 15, n_candidates: 4, clock_frac: 0.65, phase: "middlegame", is_capture: false },
  Endgame: { move_number: 48, piece_count: 8, eval_spread: 35, n_candidates: 2, clock_frac: 0.30, phase: "endgame", is_capture: false },
  "Low Clock": { move_number: 42, piece_count: 12, eval_spread: 25, n_candidates: 3, clock_frac: 0.03, phase: "middlegame", is_capture: false },
  "Recapture": { move_number: 18, piece_count: 26, eval_spread: 220, n_candidates: 1, clock_frac: 0.72, phase: "middlegame", is_capture: true },
};

let TFEAT = { ...TIMING_PRESETS.Middlegame, is_check: false, gives_check_or_capture: false };
let TPRESET = "Middlegame";
let TCOMPARE = false;
let previewTimer = null;

function effectiveTimingVal(sec, key) {
  const v = getPath(DRAFT, `timing.${sec}.${key}`);
  if (v !== undefined && v !== null) return v;
  return getPath(META?.timing_defaults ?? {}, `${sec}.${key}`);
}

function renderTiming(body) {
  const paceGrp = document.createElement("div");
  paceGrp.className = "group";
  const curIntercept = effectiveTimingVal("mean_weights", "intercept") ?? 2.05;
  paceGrp.innerHTML = `
    <div class="group-h">
      <span class="group-title">Overall Pace</span>
      <span class="group-scope mono">intercept ${Number(curIntercept).toFixed(2)}</span>
    </div>
    <div style="display:flex;gap:6px;flex-wrap:wrap">
      <button class="chip" data-pace="1.65">Fast</button>
      <button class="chip" data-pace="2.05">Natural</button>
      <button class="chip" data-pace="2.40">Deliberate</button>
      <button class="btn sm" id="t-reset" style="margin-left:auto">Reset defaults</button>
    </div>
  `;
  $$("[data-pace]", paceGrp).forEach((b) => {
    const val = Number(b.dataset.pace);
    b.classList.toggle("on", Math.abs(curIntercept - val) < 0.12);
    b.addEventListener("click", () => {
      setPath(DRAFT, "timing.mean_weights.intercept", val);
      renderTab();
    });
  });
  $("#t-reset", paceGrp).addEventListener("click", () => {
    DRAFT.timing = {};
    renderTab();
  });
  body.appendChild(paceGrp);

  const simGrp = document.createElement("div");
  simGrp.className = "group";
  simGrp.innerHTML = `<div class="group-h"><span class="group-title">Think-Time Simulator</span></div>`;
  const presetRow = document.createElement("div");
  presetRow.className = "preset";
  for (const name of Object.keys(TIMING_PRESETS)) {
    const b = document.createElement("button");
    b.className = "chip" + (TPRESET === name ? " on" : "");
    b.textContent = name;
    b.addEventListener("click", () => {
      TPRESET = name;
      TFEAT = { ...TFEAT, ...TIMING_PRESETS[name] };
      renderTab();
    });
    presetRow.appendChild(b);
  }
  simGrp.appendChild(presetRow);

  const grid = document.createElement("div");
  grid.className = "sim-grid";
  const sliders = [
    ["eval_spread", "Eval spread (cp)", 0, 500, 5],
    ["n_candidates", "Good options", 1, 5, 1],
    ["clock_frac", "Clock left", 0.02, 1, 0.02],
    ["move_number", "Move #", 1, 80, 1],
  ];
  for (const [k, label, min, max, step] of sliders) {
    const f = document.createElement("div");
    f.className = "field";
    const fmt = k === "clock_frac" ? `${Math.round(TFEAT[k] * 100)}%` : String(TFEAT[k]);
    f.innerHTML = `<div class="fl"><label>${label}</label><span class="val">${fmt}</span></div>`;
    const r = document.createElement("input");
    r.type = "range"; r.min = min; r.max = max; r.step = step; r.value = TFEAT[k];
    r.addEventListener("input", () => {
      TFEAT[k] = Number(r.value);
      f.querySelector(".val").textContent = k === "clock_frac" ? `${Math.round(TFEAT[k] * 100)}%` : String(TFEAT[k]);
      queuePreview();
    });
    f.appendChild(r);
    grid.appendChild(f);
  }
  simGrp.appendChild(grid);

  const cmpRow = document.createElement("div");
  cmpRow.style.cssText = "display:flex;align-items:center;justify-content:space-between;margin-top:6px";
  cmpRow.innerHTML = `<span style="font-size:12px;color:var(--ink-2)">Fine-tune &amp; compare vs saved</span>
    <button class="chip ${TCOMPARE ? "on" : ""}" id="t-cmp-btn">${TCOMPARE ? "Hide knobs" : "Tune knobs"}</button>`;
  $("#t-cmp-btn", cmpRow).addEventListener("click", () => { TCOMPARE = !TCOMPARE; renderTab(); });
  simGrp.appendChild(cmpRow);

  if (TCOMPARE) {
    const knobs = document.createElement("div");
    knobs.style.cssText = "margin-top:10px;padding-top:8px;border-top:1px solid var(--rule)";
    const KNOBS = [
      ["Base pace (intercept)", "mean_weights", "intercept", 0.05, 0.5, 4.0],
      ["Spread (sigma_healthy)", "dispersion", "sigma_healthy", 0.05, 0.2, 1.5],
      ["Pace momentum (AR1)", "noise", "ar1_phi", 0.05, 0.0, 0.8],
      ["Min reaction floor (s)", "floor", "normal_min_sec", 0.05, 0.15, 2.0],
    ];
    for (const [label, sec, key, step, min, max] of KNOBS) {
      const cur = effectiveTimingVal(sec, key) ?? 0;
      const row = document.createElement("div");
      row.className = "field";
      row.innerHTML = `<div class="fl"><label>${label}</label><span class="val">${Number(cur).toFixed(2)}</span></div>`;
      const ctrl = document.createElement("div");
      ctrl.className = "ctrl";
      const rng = document.createElement("input");
      rng.type = "range"; rng.min = min; rng.max = max; rng.step = step; rng.value = cur;
      const num = document.createElement("input");
      num.type = "number"; num.min = min; num.max = max; num.step = step; num.value = cur;
      const onEdit = (v) => {
        const val = Number(v);
        setPath(DRAFT, `timing.${sec}.${key}`, val);
        rng.value = val; num.value = val;
        row.querySelector(".val").textContent = val.toFixed(2);
        updateApplyBar();
        queuePreview();
      };
      rng.addEventListener("input", () => onEdit(rng.value));
      num.addEventListener("change", () => onEdit(num.value));
      ctrl.append(rng, num);
      row.appendChild(ctrl);
      knobs.appendChild(row);
    }
    simGrp.appendChild(knobs);
  }

  const hist = document.createElement("div");
  hist.id = "hist";
  simGrp.appendChild(hist);
  const hk = document.createElement("div");
  hk.className = "hist-k mono";
  hk.id = "hist-k";
  simGrp.appendChild(hk);
  body.appendChild(simGrp);
  queuePreview();
}

function queuePreview() {
  clearTimeout(previewTimer);
  previewTimer = setTimeout(runPreview, 70);
}

async function runPreview() {
  const hist = $("#hist");
  const kRow = $("#hist-k");
  if (!hist) return;
  const ra = await fetch("/api/timing/preview", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ features: TFEAT, draws: 1200, seed: 12345, params: CFG.timing ?? null }),
  });
  const A = await ra.json();
  let B = null;
  if (JSON.stringify(DRAFT.timing ?? {}) !== JSON.stringify(CFG.timing ?? {})) {
    const rb = await fetch("/api/timing/preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ features: TFEAT, draws: 1200, seed: 12345, params: DRAFT.timing ?? {} }),
    });
    B = await rb.json();
  }
  const bins = 24;
  const hi = Math.max(A.p90 * 1.4, B ? B.p90 * 1.4 : 0, 1);
  const histA = new Array(bins).fill(0);
  for (const s of A.samples) histA[Math.min(bins - 1, Math.floor(s / hi * bins))]++;
  const histB = B ? new Array(bins).fill(0) : null;
  if (B) for (const s of B.samples) histB[Math.min(bins - 1, Math.floor(s / hi * bins))]++;
  const peak = Math.max(...histA, ...(histB ?? [0]), 1);
  hist.innerHTML = histA.map((v, i) =>
    `<i style="height:${Math.round(v / peak * 100)}%" title="Saved ${(i * hi / bins).toFixed(1)}s"></i>` +
    (histB ? `<i class="b" style="height:${Math.round(histB[i] / peak * 100)}%" title="Draft ${(i * hi / bins).toFixed(1)}s"></i>` : "")
  ).join("");

  const diff = B && A.p50 ? ` → Draft ${B.p50.toFixed(1)}s (${((B.p50 / A.p50 - 1) * 100).toFixed(0)}%)` : "";
  kRow.textContent = `p10 ${A.p10.toFixed(1)}s · Median ${A.p50.toFixed(1)}s${diff} · p90 ${A.p90.toFixed(1)}s`;
}

/* ------------------------------ settings --------------------------------- */

function renderSettings(body) {
  for (const g of BASIC_SCHEMA) body.appendChild(renderGroup(g));

  const adv = document.createElement("details");
  adv.className = "adv-box";
  adv.innerHTML = `<summary>Advanced (Stockfish, Capture, Input)</summary>`;
  for (const g of ADVANCED_SCHEMA) adv.appendChild(renderGroup(g));
  body.appendChild(adv);
}

function renderGroup(g) {
  const grp = document.createElement("div");
  grp.className = "group";
  grp.innerHTML = `<div class="group-h"><span class="group-title">${g.g}</span><span class="group-scope">${g.scope}</span></div>`;
  for (const f of g.fields) grp.appendChild(fieldEl(f));
  return grp;
}

function fieldEl(f) {
  const wrap = document.createElement("div");
  const isDirty = () => JSON.stringify(getPath(DRAFT, f.k)) !== JSON.stringify(getPath(CFG, f.k));
  wrap.className = "field" + (isDirty() ? " dirty" : "");
  const val = getPath(DRAFT, f.k);

  const fl = document.createElement("div");
  fl.className = "fl";
  const valSpan = document.createElement("span");
  valSpan.className = "val";
  fl.innerHTML = `<label>${f.label}</label>`;
  fl.appendChild(valSpan);
  wrap.appendChild(fl);

  const upd = () => {
    const cur = getPath(DRAFT, f.k);
    if (f.t === "num") valSpan.textContent = f.unit ? `${cur} ${f.unit}` : String(cur);
    else if (f.t === "seg") valSpan.textContent = String(cur).toUpperCase();
    wrap.classList.toggle("dirty", isDirty());
  };

  if (f.t === "num") {
    const ctrl = document.createElement("div");
    ctrl.className = "ctrl";
    const range = document.createElement("input");
    range.type = "range"; range.min = f.min; range.max = f.max; range.step = f.step ?? 1; range.value = val;
    const num = document.createElement("input");
    num.type = "number"; num.min = f.min; num.max = f.max; num.step = f.step ?? 1; num.value = val;
    ctrl.append(range, num);
    wrap.appendChild(ctrl);
    const commit = (v) => { setPath(DRAFT, f.k, Number(v)); upd(); updateApplyBar(); };
    range.addEventListener("input", () => { num.value = range.value; commit(range.value); });
    num.addEventListener("change", () => {
      const clamped = Math.min(f.max, Math.max(f.min, Number(num.value)));
      num.value = clamped; range.value = clamped; commit(clamped);
    });
  } else if (f.t === "text") {
    const inp = document.createElement("input");
    inp.type = "text";
    inp.value = val ?? "";
    if (f.placeholder) inp.placeholder = f.placeholder;
    inp.addEventListener("change", () => {
      const next = inp.value.trim();
      setPath(DRAFT, f.k, f.k === "policy.book" && !next ? null : next);
      upd(); updateApplyBar();
    });
    wrap.appendChild(inp);
  } else if (f.t === "seg") {
    const seg = document.createElement("div");
    seg.className = "seg";
    for (const [optVal, optLabel] of f.opts) {
      const b = document.createElement("button");
      b.textContent = optLabel;
      b.classList.toggle("on", String(optVal) === String(val));
      b.addEventListener("click", () => {
        setPath(DRAFT, f.k, optVal);
        $$("button", seg).forEach((x) => x.classList.toggle("on", x === b));
        upd(); updateApplyBar();
      });
      seg.appendChild(b);
    }
    wrap.appendChild(seg);
  }

  if (f.hint) {
    const h = document.createElement("div");
    h.className = "hint";
    h.textContent = f.hint;
    wrap.appendChild(h);
  }
  upd();
  return wrap;
}

/* ---------------------------- calibration modal -------------------------- */

let CMON = null;       // { index, left, top, width, height, scale }
let CIMG = null;       // ImageBitmap
let CRECT = null;      // { x, y, size } in monitor-relative physical px
let VIEW_SCALE = 1;    // CSS scale applied to CIMG inside #calib-stage
let scoreTimer = null;

export async function openCalibration(currentCalib = null) {
  const dlg = $("#calib");
  if (!dlg.open) dlg.showModal();
  for (const sel of ["#calib-rect .grid8", "#snap-preview .grid8"]) {
    const g = $(sel);
    if (g && !g.children.length) g.innerHTML = "<i></i>".repeat(64);
  }
  await loadMonitors(currentCalib?.monitor ?? CFG?.capture?.monitor ?? 1);
  if (currentCalib && CMON) {
    CRECT = {
      x: currentCalib.x - CMON.left,
      y: currentCalib.y - CMON.top,
      size: currentCalib.w,
    };
  }
  await captureCalib();
}

async function loadMonitors(prefer = 1) {
  const sel = $("#calib-monitor");
  if (!sel.options.length) {
    const mons = await (await fetch("/api/calibration/monitors")).json();
    for (const m of mons) {
      const o = document.createElement("option");
      o.value = m.index;
      o.textContent = `Monitor ${m.index} (${m.width}×${m.height})`;
      sel.appendChild(o);
    }
    sel.onchange = () => { CRECT = null; captureCalib(); };
  }
  if (sel.querySelector(`option[value="${prefer}"]`)) sel.value = String(prefer);
}

async function captureCalib() {
  const mon = Number($("#calib-monitor").value || 1);
  $("#calib-status").textContent = "Capturing…";
  const r = await fetch(`/api/calibration/screenshot?monitor=${mon}&max_dim=1920`);
  CMON = {
    index: Number(r.headers.get("X-Monitor-Index") || mon),
    left: Number(r.headers.get("X-Monitor-Left")),
    top: Number(r.headers.get("X-Monitor-Top")),
    width: Number(r.headers.get("X-Monitor-Width")),
    height: Number(r.headers.get("X-Monitor-Height")),
    scale: Number(r.headers.get("X-Image-Scale")),
  };
  const blob = await r.blob();
  if (CIMG) CIMG.close?.();
  CIMG = await createImageBitmap(blob);
  const cv = $("#calib-img");
  cv.width = CIMG.width;
  cv.height = CIMG.height;
  cv.getContext("2d").drawImage(CIMG, 0, 0);

  fitStageImage();
  if (!CRECT) {
    const s = Math.round(Math.min(CMON.width, CMON.height) * 0.55);
    CRECT = { x: Math.round((CMON.width - s) / 2), y: Math.round((CMON.height - s) / 2), size: s };
  }
  $("#calib-status").textContent = "Ready";
  drawCalib();
  queueLiveScore();
}

function fitStageImage() {
  const stage = $("#calib-stage");
  const img = $("#calib-img");
  if (!stage || !CIMG) return;
  const sr = stage.getBoundingClientRect();
  VIEW_SCALE = Math.min((sr.width - 16) / CIMG.width, (sr.height - 16) / CIMG.height, 1);
  VIEW_SCALE = Math.max(0.1, VIEW_SCALE);
  img.style.width = `${Math.round(CIMG.width * VIEW_SCALE)}px`;
  img.style.height = `${Math.round(CIMG.height * VIEW_SCALE)}px`;
}

function totalScale() {
  return (CMON?.scale ?? 1) * VIEW_SCALE;
}

function clampRect() {
  if (!CRECT || !CMON) return;
  const maxS = Math.min(CMON.width, CMON.height);
  CRECT.size = Math.max(160, Math.min(maxS, Math.round(CRECT.size)));
  CRECT.x = Math.max(0, Math.min(CMON.width - CRECT.size, Math.round(CRECT.x)));
  CRECT.y = Math.max(0, Math.min(CMON.height - CRECT.size, Math.round(CRECT.y)));
}

function drawCalib() {
  if (!CRECT || !CMON || !CIMG) return;
  clampRect();
  const img = $("#calib-img");
  const stage = $("#calib-stage");
  const ir = img.getBoundingClientRect();
  const sr = stage.getBoundingClientRect();
  const ox = ir.left - sr.left;
  const oy = ir.top - sr.top;
  const k = totalScale();

  const rect = $("#calib-rect");
  rect.style.left = `${Math.round(ox + CRECT.x * k)}px`;
  rect.style.top = `${Math.round(oy + CRECT.y * k)}px`;
  rect.style.width = `${Math.round(CRECT.size * k)}px`;
  rect.style.height = `${Math.round(CRECT.size * k)}px`;

  const sq = CRECT.size / 8;
  $("#calib-read").innerHTML =
    `X <b>${CMON.left + CRECT.x}</b> &middot; Y <b>${CMON.top + CRECT.y}</b> &middot; ` +
    `Size <b>${CRECT.size}px</b> (${sq.toFixed(1)}px/sq)`;

  const cv = $("#snap-preview");
  let c = cv.querySelector("canvas");
  if (!c) {
    c = document.createElement("canvas");
    c.width = 240; c.height = 240;
    c.style.cssText = "position:absolute;inset:0;width:100%;height:100%";
    cv.prepend(c);
  }
  const s = CMON.scale;
  c.getContext("2d").drawImage(
    CIMG,
    CRECT.x * s, CRECT.y * s, CRECT.size * s, CRECT.size * s,
    0, 0, 240, 240
  );
}

function queueLiveScore() {
  clearTimeout(scoreTimer);
  scoreTimer = setTimeout(async () => {
    if (!CRECT || !CMON) return;
    try {
      const r = await fetch("/api/calibration/score", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          x: CMON.left + CRECT.x, y: CMON.top + CRECT.y,
          w: CRECT.size, h: CRECT.size, monitor: CMON.index,
        }),
      });
      const data = await r.json();
      const sc = data.grid_lock_score;
      const tag = sc >= 1.8 ? "Good" : sc >= 1.4 ? "Fair" : "Poor — adjust box";
      $("#calib-score").textContent = `${sc.toFixed(2)} (${tag})`;
    } catch { /* ignore */ }
  }, 180);
}

function initCalibEvents() {
  const stage = $("#calib-stage");
  let drag = null;

  const toMonitorXY = (e) => {
    const ir = $("#calib-img").getBoundingClientRect();
    const k = totalScale();
    return [
      Math.round((e.clientX - ir.left) / k),
      Math.round((e.clientY - ir.top) / k),
    ];
  };

  stage.addEventListener("pointerdown", (e) => {
    if (!CMON) return;
    const [mx, my] = toMonitorXY(e);
    const handle = e.target.closest(".handle")?.dataset.h;
    if (handle && CRECT) {
      const anchorX = handle.includes("w") ? CRECT.x + CRECT.size : CRECT.x;
      const anchorY = handle.includes("n") ? CRECT.y + CRECT.size : CRECT.y;
      drag = { mode: "resize", handle, anchorX, anchorY };
    } else if (e.target.closest("#calib-rect") && CRECT) {
      drag = { mode: "move", dx: mx - CRECT.x, dy: my - CRECT.y };
    } else {
      drag = { mode: "draw", x0: mx, y0: my };
    }
    stage.setPointerCapture(e.pointerId);
  });

  stage.addEventListener("pointermove", (e) => {
    if (!drag || !CMON) return;
    const [mx, my] = toMonitorXY(e);
    if (drag.mode === "move") {
      CRECT.x = mx - drag.dx;
      CRECT.y = my - drag.dy;
    } else if (drag.mode === "resize") {
      const size = Math.max(160, Math.max(Math.abs(mx - drag.anchorX), Math.abs(my - drag.anchorY)));
      CRECT.x = drag.handle.includes("w") ? drag.anchorX - size : drag.anchorX;
      CRECT.y = drag.handle.includes("n") ? drag.anchorY - size : drag.anchorY;
      CRECT.size = size;
    } else if (drag.mode === "draw") {
      const size = Math.max(40, Math.max(Math.abs(mx - drag.x0), Math.abs(my - drag.y0)));
      CRECT = {
        x: mx < drag.x0 ? drag.x0 - size : drag.x0,
        y: my < drag.y0 ? drag.y0 - size : drag.y0,
        size,
      };
    }
    drawCalib();
  });

  stage.addEventListener("pointerup", () => {
    if (!drag) return;
    drag = null;
    drawCalib();
    queueLiveScore();
  });

  window.addEventListener("resize", () => {
    if ($("#calib").open) { fitStageImage(); drawCalib(); }
  });

  $("#calib").addEventListener("keydown", (e) => {
    if (!CRECT) return;
    const step = e.shiftKey ? 8 : 1;
    const move = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }[e.key];
    if (move) {
      CRECT.x += move[0]; CRECT.y += move[1];
      drawCalib(); queueLiveScore(); e.preventDefault();
    } else if (e.key === "[" || e.key === "]") {
      CRECT.size += (e.key === "]" ? step : -step);
      drawCalib(); queueLiveScore(); e.preventDefault();
    } else if (e.key === "Enter") {
      $("#calib-confirm").click();
    }
  });

  $("#calib-auto").addEventListener("click", async () => {
    const mon = Number($("#calib-monitor").value || 1);
    $("#calib-status").textContent = "Scanning for chessboard…";
    await captureCalib();
    const r = await fetch(`/api/calibration/auto?monitor=${mon}`, { method: "POST" });
    const res = await r.json();
    if (res.ok && res.rect) {
      CRECT = {
        x: res.rect.x - CMON.left,
        y: res.rect.y - CMON.top,
        size: res.rect.w,
      };
      drawCalib();
      $("#calib-status").textContent = `Board detected (${res.inliers} corners)`;
      $("#calib-score").textContent = `${res.grid_lock.toFixed(2)} (Good)`;
    } else {
      $("#calib-status").textContent = `Auto-detect failed (${res.reason}) — drag manually`;
    }
  });

  $("#calib-now").addEventListener("click", () => captureCalib());
  $("#calib-3s").addEventListener("click", async () => {
    const b = $("#calib-3s");
    b.disabled = true;
    for (let s = 3; s > 0; s--) {
      b.textContent = `Capture in ${s}s`;
      await new Promise((r) => setTimeout(r, 1000));
    }
    b.textContent = "Capture in 3s";
    b.disabled = false;
    await captureCalib();
  });

  $("#calib-cancel").addEventListener("click", () => $("#calib").close());
  $("#calib-confirm").addEventListener("click", async () => {
    if (!CRECT || !CMON) return;
    const body = {
      x: CMON.left + CRECT.x,
      y: CMON.top + CRECT.y,
      w: CRECT.size,
      h: CRECT.size,
      monitor: CMON.index,
    };
    const r = await fetch("/api/calibration", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const res = await r.json();
    $("#calib").close();
    showToast(`Calibration saved (lock ${res.grid_lock_score ?? "—"})`);
  });
}

initCalibEvents();
