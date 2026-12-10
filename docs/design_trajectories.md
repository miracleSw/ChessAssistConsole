Below is a complete HCI-grounded design for a human-like drag-trajectory generator (`generate_drag_path`), followed by the YAML parameter specification and a statistical signature checklist.

---

### 1. Design Summary (8 Core Properties)

1. **Path Shape (Cubic Bézier)**
   - **Order**: **Cubic Bézier** ($P_0, P_1, P_2, P_3$). Quadratic curves force symmetric arcs and cannot represent the asymmetric curvature or slight S-inflections seen in human forearm/wrist movement.
   - **Control points**: Parameterized in the local frame of $\vec{v} = P_3 - P_0$ (length $D = \|\vec{v}\|$, unit tangent $\hat{u}$, unit normal $\hat{n}$):
     - Longitudinal fractions: $t_1 \sim \text{TruncNormal}(0.28, 0.08, [0.12, 0.48])$, $t_2 \sim \text{TruncNormal}(0.72, 0.08, [0.52, 0.88])$.
     - Lateral offsets: $d_1 = s_1 \cdot D \cdot k_1$, $d_2 = s_2 \cdot D \cdot k_2$ with $k_i \sim \text{LogNormal}(\ln(0.065), 0.55)$ (clamped to $[0.01, 0.20]$). With probability $p_{\text{C-curve}} = 0.72$, $s_1 = s_2 \in \{-1, +1\}$ (single-arc wrist sweep); otherwise $s_2 = -s_1$ (subtle S-curve).
   - **Curvature statistics**: Produces path efficiency ($D / L_{\text{arc}}$) in $[0.92, 0.99]$ and peak lateral deviation $\approx 0.04D\text{–}0.12D$, matching recorded pointer datasets.

2. **Speed Profile (Asymmetric Minimum-Jerk + Fitts's Law)**
   - **Duration (Fitts's Law, Shannon form + drag penalty)**:
     $$T_{\text{drag}} = \left(a + b_{\text{drag}} \log_2\!\left(\frac{2D}{W} + 1\right)\right) \cdot \varepsilon, \quad \varepsilon \sim \text{LogNormal}(0, 0.15)$$
     with $a = 150\text{ ms}$, $b_{\text{drag}} = 155\text{ ms/bit}$ (MacKenzie et al. report ~25–35% steeper slope for dragging vs. free pointing), clamped to $\ge 110\text{ ms}$.
   - **Velocity shape**: Flash–Hogan minimum-jerk $s(u) = 10u^3 - 15u^4 + 6u^5$, time-warped via $u(\tau) = \tau^{\gamma}$ with $\gamma \sim \text{TruncNormal}(0.82, 0.08, [0.65, 1.05])$. Because $\gamma < 1$, peak velocity shifts forward to $\tau_{\text{peak}} \approx 0.36\text{–}0.44$, reproducing the longer visual-homing deceleration tail.

3. **Micro-Jitter (Band-Limited Correlated Motor Noise)**
   - Avoid i.i.d. white noise per sample (creates unnatural high-frequency zig-zags). Use an **Ornstein–Uhlenbeck (OU) process** (mean-reverting correlated noise, correlation time $\tau_{\text{OU}} \approx 35\text{–}60\text{ ms}$, dominant energy in the 3–12 Hz physiological tremor band).
   - Apply separately along $\hat{n}$ ($\sigma_{\perp} = 1.2\text{ px}$) and $\hat{u}$ ($\sigma_{\parallel} = 0.5\text{ px}$), enveloped by $w(\tau) = \sin(\pi \tau)$ during travel so endpoints stay accurate.
   - During button-held dwell phases, reduce amplitude to $\sigma_{\text{hold}} \approx 0.4\text{ px}$ plus a small one-time **click micro-slip** ($\sigma_{\text{slip}} = 0.9\text{ px}$) at `button_down`.

4. **Overshoot-and-Correct (Meyer's Stochastic Submovement Model)**
   - Occurs with probability $p_{\text{over}} = \text{clip}(0.12 + 0.04 \log_2(\max(1, D/W)), 0.12, 0.32)$.
   - Primary ballistic submovement targets $P_{\text{over}} = P_{\text{drop}} + \delta_{\parallel}\hat{u} + \delta_{\perp}\hat{n}$, where $\delta_{\parallel} \sim \text{LogNormal}(\ln(0.055 D), 0.40)$ (clamped to $[4, 24]\text{ px}$) and $\delta_{\perp} \sim \mathcal{N}(0, 0.25\,\delta_{\parallel})$.
   - After a brief velocity-dip inflection ($T_{\text{pause}} \sim \text{LogNormal}(\ln(32), 0.30)\text{ ms}$), a secondary corrective minimum-jerk submovement brings the pointer to $P_{\text{drop}}$ over $T_{\text{corr}} \sim \text{LogNormal}(\ln(115), 0.25)\text{ ms}$.

5. **Pre-Press Dwell**
   - Hover pause on the source square before `button_down`: $T_{\text{pre}} \sim \text{LogNormal}(\ln(72), 0.35)\text{ ms}$ (clamped $[25, 220]\text{ ms}$).

6. **Press / Hold / Release**
   - **Grip latency** (`button_down` $\to$ drag onset): $T_{\text{grip}} \sim \text{LogNormal}(\ln(45), 0.32)\text{ ms}$ (clamped $[18, 130]\text{ ms}$).
   - **Pre-release settle** (drag stop $\to$ `button_up`): $T_{\text{settle}} \sim \text{LogNormal}(\ln(62), 0.35)\text{ ms}$ (clamped $[22, 180]\text{ ms}$).
   - **Post-release drift**: With probability $p_{\text{drift}} = 0.45$, pointer coasts $d_{\text{drift}} \sim \text{LogNormal}(\ln(4.0), 0.45)\text{ px}$ (clamped $[1, 12]\text{ px}$) roughly along the terminal tangent ($\pm 35^\circ$) over $T_{\text{drift}} \sim \text{LogNormal}(\ln(55), 0.30)\text{ ms}$ with `button_state = 0`.

7. **Aim Error (Within Square Hitbox)**
   - Both grab point $P_{\text{grab}}$ and drop point $P_{\text{drop}}$ are drawn from 2D truncated Gaussians around square centers (square width $W$):
     - $\sigma_{\text{grab}} = 0.15 W$, truncated to $[-0.36W, +0.36W]$ per axis.
     - $\sigma_{\text{drop}} = 0.18 W$, truncated to $[-0.38W, +0.38W]$ per axis (slightly looser than grab; aligns with ISO 9241-9 effective width $W_e \approx 4.133\sigma$).

8. **Sampling Rate & Resampling**
   - Standard USB HID polling is **125 Hz** ($\Delta t = 8.0\text{ ms}$); optional 250 Hz for high-polling mice.
   - Sample at jittered intervals $\Delta t_k \sim \text{TruncNormal}(1/f_s, 0.0007, [0.004, 0.014])\text{ s}$, round `(x, y)` to integer screen pixels, and emit exact timestamps for `button_down` and `button_up` transitions.
   - *Windows `pydirectinput` note*: Because Windows' default timer tick is 15.6 ms, replay timestamps using a `time.perf_counter()` hybrid sleep + spin-wait loop (or `winmm.timeBeginPeriod(1)`), not raw `time.sleep(0.008)`.

---

### 2. Generator Pseudocode

```python
import math
from typing import List, Tuple
import numpy as np

# Point tuple: (x_px, y_px, timestamp_sec, button_state)  # button_state: 0=up, 1=down
PointEvent = Tuple[int, int, float, int]


def _trunc_norm(rng, mean: float, std: float, lo: float, hi: float) -> float:
    for _ in range(16):
        val = rng.normal(mean, std)
        if lo <= val <= hi:
            return float(val)
    return float(np.clip(rng.normal(mean, std), lo, hi))


def _lognorm_clamped(rng, median: float, sigma: float, lo: float, hi: float) -> float:
    val = rng.lognormal(math.log(median), sigma)
    return float(np.clip(val, lo, hi))


def _min_jerk_warped(tau: float, gamma: float) -> float:
    u = max(0.0, min(1.0, tau)) ** gamma
    return 10.0 * (u ** 3) - 15.0 * (u ** 4) + 6.0 * (u ** 5)


def _cubic_bezier(p0, p1, p2, p3, s: float) -> np.ndarray:
    mt = 1.0 - s
    return (
        (mt ** 3) * p0
        + 3.0 * (mt ** 2) * s * p1
        + 3.0 * mt * (s ** 2) * p2
        + (s ** 3) * p3
    )


def _build_cubic_control_points(p0, p3, rng, cfg) -> Tuple[np.ndarray, np.ndarray]:
    vec = p3 - p0
    dist = float(np.linalg.norm(vec))
    if dist < 1e-6:
        return p0.copy(), p3.copy()
    u_hat = vec / dist
    n_hat = np.array([-u_hat[1], u_hat[0]])

    t1 = _trunc_norm(rng, cfg["t1_mean"], cfg["t1_std"], 0.12, 0.48)
    t2 = _trunc_norm(rng, cfg["t2_mean"], cfg["t2_std"], 0.52, 0.88)

    k1 = _lognorm_clamped(rng, cfg["offset_ratio_median"], cfg["offset_ratio_sigma"], 0.01, 0.20)
    k2 = _lognorm_clamped(rng, cfg["offset_ratio_median"], cfg["offset_ratio_sigma"], 0.01, 0.20)

    sign1 = 1.0 if rng.random() < 0.5 else -1.0
    sign2 = sign1 if rng.random() < cfg["c_curve_prob"] else -sign1

    p1 = p0 + (t1 * dist) * u_hat + (sign1 * k1 * dist) * n_hat
    p2 = p0 + (t2 * dist) * u_hat + (sign2 * k2 * dist) * n_hat
    return p1, p2


def _sample_ou_segment(
    p0: np.ndarray,
    p3: np.ndarray,
    duration_s: float,
    t_start: float,
    button_state: int,
    rng,
    cfg,
    ou_state: np.ndarray,
    curved: bool = True,
) -> Tuple[List[PointEvent], float, np.ndarray]:
    """Sample a single movement segment with warped min-jerk + OU micro-jitter."""
    events: List[PointEvent] = []
    vec = p3 - p0
    dist = float(np.linalg.norm(vec))
    u_hat = vec / dist if dist > 1e-6 else np.array([1.0, 0.0])
    n_hat = np.array([-u_hat[1], u_hat[0]])

    if curved and dist > 2.0:
        p1, p2 = _build_cubic_control_points(p0, p3, rng, cfg)
    else:
        p1 = p0 + 0.33 * vec
        p2 = p0 + 0.67 * vec

    gamma = _trunc_norm(rng, cfg["velocity_warp_mean"], cfg["velocity_warp_std"], 0.65, 1.05)
    tau_ou = cfg["ou_corr_time_s"]
    sig_perp = cfg["jitter_perp_px"]
    sig_para = cfg["jitter_para_px"]

    t = 0.0
    while t < duration_s:
        dt = _trunc_norm(rng, 1.0 / cfg["sample_rate_hz"], cfg["sample_dt_jitter_s"], 0.004, 0.014)
        t = min(duration_s, t + dt)
        frac = t / duration_s
        s = _min_jerk_warped(frac, gamma)
        pos = _cubic_bezier(p0, p1, p2, p3, s)

        # Ornstein-Uhlenbeck update for correlated physiological tremor
        decay = math.exp(-dt / tau_ou)
        noise_scale = math.sqrt(max(0.0, 1.0 - decay * decay))
        ou_state[0] = ou_state[0] * decay + sig_perp * noise_scale * rng.normal()
        ou_state[1] = ou_state[1] * decay + sig_para * noise_scale * rng.normal()

        env = math.sin(math.pi * frac)  # Taper noise to 0 at segment endpoints
        noisy_pos = pos + env * (ou_state[0] * n_hat + ou_state[1] * u_hat)

        events.append((int(round(noisy_pos[0])), int(round(noisy_pos[1])), t_start + t, button_state))

    return events, t_start + duration_s, ou_state


def _sample_dwell(
    anchor: np.ndarray,
    duration_s: float,
    t_start: float,
    button_state: int,
    rng,
    cfg,
    ou_state: np.ndarray,
) -> Tuple[List[PointEvent], float, np.ndarray]:
    """Emit low-amplitude isometric jitter during hover/grip/settle pauses."""
    events: List[PointEvent] = []
    tau_ou = cfg["ou_corr_time_s"]
    sig = cfg["hold_jitter_px"] if button_state == 1 else cfg["hover_jitter_px"]
    t = 0.0
    while t < duration_s:
        dt = _trunc_norm(rng, 1.0 / cfg["sample_rate_hz"], cfg["sample_dt_jitter_s"], 0.004, 0.014)
        t = min(duration_s, t + dt)
        decay = math.exp(-dt / tau_ou)
        scale = math.sqrt(max(0.0, 1.0 - decay * decay))
        ou_state = ou_state * decay + sig * scale * rng.normal(size=2)
        pos = anchor + ou_state
        events.append((int(round(pos[0])), int(round(pos[1])), t_start + t, button_state))
    return events, t_start + duration_s, ou_state


def generate_drag_path(
    start: Tuple[float, float],
    end: Tuple[float, float],
    rng: np.random.Generator,
    square_width_px: float = 80.0,
    cfg: dict = DEFAULT_CFG,
) -> List[PointEvent]:
    """
    Generate a human-like pointer drag trajectory from `start` square center
    to `end` square center. Returns [(x, y, t_sec, button_state), ...].
    """
    events: List[PointEvent] = []
    t_now = 0.0
    ou_state = np.zeros(2, dtype=float)

    # 1. Aim error within source & destination squares
    grab_lim = cfg["aim_trunc_ratio"] * square_width_px
    drop_lim = cfg["drop_trunc_ratio"] * square_width_px
    p_grab = np.array([
        start[0] + _trunc_norm(rng, 0.0, cfg["grab_sigma_ratio"] * square_width_px, -grab_lim, grab_lim),
        start[1] + _trunc_norm(rng, 0.0, cfg["grab_sigma_ratio"] * square_width_px, -grab_lim, grab_lim),
    ])
    p_drop = np.array([
        end[0] + _trunc_norm(rng, 0.0, cfg["drop_sigma_ratio"] * square_width_px, -drop_lim, drop_lim),
        end[1] + _trunc_norm(rng, 0.0, cfg["drop_sigma_ratio"] * square_width_px, -drop_lim, drop_lim),
    ])

    # 2. Pre-press hover dwell (button_state = 0)
    events.append((int(round(p_grab[0])), int(round(p_grab[1])), t_now, 0))
    t_pre = _lognorm_clamped(rng, cfg["pre_press_dwell_ms"], cfg["pre_press_dwell_sigma"], 25.0, 220.0) / 1000.0
    seg, t_now, ou_state = _sample_dwell(p_grab, t_pre, t_now, 0, rng, cfg, ou_state)
    events.extend(seg)

    # 3. Button-down + micro-slip + grip latency (button_state = 1)
    slip = rng.normal(0.0, cfg["press_slip_px"], size=2)
    p_press = p_grab + slip
    events.append((int(round(p_press[0])), int(round(p_press[1])), t_now, 1))
    t_grip = _lognorm_clamped(rng, cfg["grip_latency_ms"], cfg["grip_latency_sigma"], 18.0, 130.0) / 1000.0
    seg, t_now, ou_state = _sample_dwell(p_press, t_grip, t_now, 1, rng, cfg, ou_state)
    events.extend(seg)

    # 4. Fitts's Law drag duration
    vec = p_drop - p_press
    dist = float(np.linalg.norm(vec))
    u_hat = vec / dist if dist > 1e-6 else np.array([1.0, 0.0])
    n_hat = np.array([-u_hat[1], u_hat[0]])

    id_bits = math.log2(2.0 * max(1.0, dist) / square_width_px + 1.0)
    base_ms = cfg["fitts_a_ms"] + cfg["fitts_b_drag_ms"] * id_bits
    drag_ms = max(110.0, base_ms * rng.lognormal(0.0, cfg["duration_noise_sigma"]))
    drag_s = drag_ms / 1000.0

    # 5. Primary drag + optional Meyer overshoot-and-correct submovement
    p_over_prob = float(np.clip(cfg["overshoot_base_prob"] + 0.04 * math.log2(max(1.0, dist / square_width_px)), 0.12, 0.32))
    will_overshoot = (dist > 0.5 * square_width_px) and (rng.random() < p_over_prob)

    if will_overshoot:
        over_para = _lognorm_clamped(rng, cfg["overshoot_ratio_median"] * dist, cfg["overshoot_ratio_sigma"], 4.0, 24.0)
        over_perp = rng.normal(0.0, 0.25 * over_para)
        p_over = p_drop + over_para * u_hat + over_perp * n_hat

        seg, t_now, ou_state = _sample_ou_segment(p_press, p_over, drag_s, t_now, 1, rng, cfg, ou_state, curved=True)
        events.extend(seg)

        # Brief reversal inflection dwell
        t_rev = _lognorm_clamped(rng, cfg["overshoot_pause_ms"], cfg["overshoot_pause_sigma"], 15.0, 80.0) / 1000.0
        seg, t_now, ou_state = _sample_dwell(p_over, t_rev, t_now, 1, rng, cfg, ou_state)
        events.extend(seg)

        # Corrective submovement back to p_drop
        t_corr = _lognorm_clamped(rng, cfg["correction_ms"], cfg["correction_sigma"], 55.0, 240.0) / 1000.0
        seg, t_now, ou_state = _sample_ou_segment(p_over, p_drop, t_corr, t_now, 1, rng, cfg, ou_state, curved=False)
        events.extend(seg)
    else:
        seg, t_now, ou_state = _sample_ou_segment(p_press, p_drop, drag_s, t_now, 1, rng, cfg, ou_state, curved=True)
        events.extend(seg)

    # 6. Pre-release settle dwell (button_state = 1)
    t_settle = _lognorm_clamped(rng, cfg["pre_release_dwell_ms"], cfg["pre_release_dwell_sigma"], 22.0, 180.0) / 1000.0
    seg, t_now, ou_state = _sample_dwell(p_drop, t_settle, t_now, 1, rng, cfg, ou_state)
    events.extend(seg)

    # 7. Button-up + optional post-release lift-off drift (button_state = 0)
    last_x, last_y, _, _ = events[-1]
    events.append((last_x, last_y, t_now, 0))

    if rng.random() < cfg["post_release_drift_prob"]:
        drift_dist = _lognorm_clamped(rng, cfg["post_release_drift_px"], 0.45, 1.0, 12.0)
        angle_err = rng.uniform(-math.radians(35.0), math.radians(35.0))
        c, s_ang = math.cos(angle_err), math.sin(angle_err)
        drift_dir = np.array([c * u_hat[0] - s_ang * u_hat[1], s_ang * u_hat[0] + c * u_hat[1]])
        p_drift = np.array([float(last_x), float(last_y)]) + drift_dist * drift_dir
        t_drift = _lognorm_clamped(rng, cfg["post_release_drift_ms"], 0.30, 25.0, 130.0) / 1000.0
        seg, t_now, ou_state = _sample_ou_segment(
            np.array([float(last_x), float(last_y)]), p_drift, t_drift, t_now, 0, rng, cfg, ou_state, curved=False
        )
        events.extend(seg)

    return events
```

---

### 3. YAML-Ready Parameter Table

```yaml
pointer_drag_model:
  path_shape:
    bezier_order: 3                           # Cubic Bezier
    t1_fraction:
      distribution: trunc_gaussian
      mean: 0.28
      std: 0.08
      bounds: [0.12, 0.48]
    t2_fraction:
      distribution: trunc_gaussian
      mean: 0.72
      std: 0.08
      bounds: [0.52, 0.88]
    control_offset_ratio:                     # Multiplier on start->end distance D
      distribution: lognormal
      median: 0.065
      sigma: 0.55
      bounds: [0.01, 0.20]
    c_curve_probability:
      distribution: bernoulli
      p: 0.72                                 # 0.72 single-arc, 0.28 S-inflection

  speed_profile:
    fitts_a_ms: 150.0                         # Intercept (ms)
    fitts_b_drag_ms: 155.0                    # Drag slope (ms/bit, Shannon ID)
    duration_noise_multiplier:
      distribution: lognormal
      median: 1.0
      sigma: 0.15
    min_duration_ms: 110.0
    velocity_warp_gamma:                      # <1 shifts peak velocity earlier (~0.40)
      distribution: trunc_gaussian
      mean: 0.82
      std: 0.08
      bounds: [0.65, 1.05]

  micro_jitter:
    ou_correlation_time_s: 0.045              # ~45 ms (~4-12 Hz band-limited tremor)
    travel_perp_px:
      distribution: gaussian                  # OU stationary std perpendicular to path
      mean: 0.0
      std: 1.2
    travel_para_px:
      distribution: gaussian                  # OU stationary std along path
      mean: 0.0
      std: 0.5
    hover_jitter_px:
      distribution: gaussian
      mean: 0.0
      std: 0.25
    hold_jitter_px:
      distribution: gaussian
      mean: 0.0
      std: 0.40

  overshoot_and_correct:
    base_probability:
      distribution: bernoulli
      p: 0.12                                 # Scales with +0.04 * log2(D/W), capped at 0.32
    overshoot_magnitude_ratio:                # Multiplier on D, clamped [4, 24] px
      distribution: lognormal
      median: 0.055
      sigma: 0.40
      bounds_px: [4.0, 24.0]
    reversal_pause_ms:
      distribution: lognormal
      median: 32.0
      sigma: 0.30
      bounds: [15.0, 80.0]
    correction_duration_ms:
      distribution: lognormal
      median: 115.0
      sigma: 0.25
      bounds: [55.0, 240.0]

  dwell_and_button:
    pre_press_dwell_ms:
      distribution: lognormal
      median: 72.0
      sigma: 0.35
      bounds: [25.0, 220.0]
    press_micro_slip_px:
      distribution: gaussian                  # Isotropic 2D offset at button_down
      mean: 0.0
      std: 0.9
    grip_latency_ms:                          # button_down -> drag onset
      distribution: lognormal
      median: 45.0
      sigma: 0.32
      bounds: [18.0, 130.0]
    pre_release_dwell_ms:                     # drag stop -> button_up
      distribution: lognormal
      median: 62.0
      sigma: 0.35
      bounds: [22.0, 180.0]
    post_release_drift_prob:
      distribution: bernoulli
      p: 0.45
    post_release_drift_px:
      distribution: lognormal
      median: 4.0
      sigma: 0.45
      bounds: [1.0, 12.0]
    post_release_drift_angle_deg:
      distribution: uniform
      bounds: [-35.0, 35.0]
    post_release_drift_ms:
      distribution: lognormal
      median: 55.0
      sigma: 0.30
      bounds: [25.0, 130.0]

  aim_error:
    grab_sigma_ratio:                         # Fraction of square width W
      distribution: trunc_gaussian
      mean: 0.0
      std: 0.15
      bounds_ratio: [-0.36, 0.36]
    drop_sigma_ratio:
      distribution: trunc_gaussian
      mean: 0.0
      std: 0.18
      bounds_ratio: [-0.38, 0.38]

  sampling:
    nominal_rate_hz: 125.0                    # Standard USB HID mouse polling
    inter_sample_dt_s:
      distribution: trunc_gaussian
      mean: 0.008
      std: 0.0007
      bounds: [0.004, 0.014]
```

---

### 4. Key Human vs. Synthetic Statistical Signatures

| Synthetic Artifact | Observed Human Signature | Model Parameter / Mechanism Addressing It |
| :--- | :--- | :--- |
| **Straight-line paths** (efficiency = 1.00) | Mildly curved arcs (efficiency 0.92–0.99) from wrist/forearm pivot | Cubic Bézier `control_offset_ratio` + `c_curve_probability` |
| **Symmetric curves & velocity profiles** | Asymmetric curvature; peak speed at 36–44% of duration with longer deceleration tail | Independent `t1_fraction`/`t2_fraction`, `k1`/`k2`, and `velocity_warp_gamma < 1` |
| **Constant velocity / linear interpolation** | Bell-shaped minimum-jerk speed profile; Fitts's Law $\log_2(2D/W+1)$ duration scaling | `_min_jerk_warped` + `fitts_a_ms`, `fitts_b_drag_ms`, `duration_noise_multiplier` |
| **Zero aim error** (exact center clicks) | 2D Gaussian spread inside target bounds (ISO 9241-9 $W_e$) | `grab_sigma_ratio` and `drop_sigma_ratio` |
| **Zero dwell / instantaneous press-drag-release** | Distinct hover confirmation, grip latency, settle pause, and lift-off drift | `pre_press_dwell_ms`, `grip_latency_ms`, `pre_release_dwell_ms`, `post_release_drift_*` |
| **Zero overshoot** (100% single-shot landings) | 15–30% ballistic overshoots followed by a corrective submovement | `overshoot_and_correct.*` (Meyer submovement structure) |
| **High-frequency i.i.d. white noise** | Band-limited 3–12 Hz correlated tremor + button-down micro-slip | OU process (`ou_correlation_time_s`, `travel_perp_px`, `travel_para_px`) + `press_micro_slip_px` |
| **Exact clockwork timestamps** ($\Delta t \equiv 8.000\text{ ms}$) | Slight USB HID + OS scheduler jitter around nominal polling period | `inter_sample_dt_s` jittered resampling |
