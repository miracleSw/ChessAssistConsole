"""Human-like pointer drag-trajectory generator.

Model (HCI-grounded):
- Cubic Bezier path with randomized control points (asymmetric arcs / S-curves).
- Fitts's Law duration + Flash-Hogan minimum-jerk speed profile with forward
  velocity warp (peak speed at ~36-44% of duration, long deceleration tail).
- Ornstein-Uhlenbeck band-limited micro-jitter (3-12 Hz physiological tremor),
  tapered to zero at segment endpoints.
- Meyer stochastic submovement: overshoot-and-correct on ~12-32% of drags.
- Pre-press dwell, grip latency, pre-release settle, post-release drift.
- Gaussian aim error inside source/destination squares.

Output: list of (x, y, t_sec, button_state) events ready for HID replay.
"""
from __future__ import annotations

import math
from typing import List, Optional, Tuple

import numpy as np

PointEvent = Tuple[int, int, float, int]  # x_px, y_px, t_sec, button (0=up, 1=down)

DEFAULT_CFG: dict = {
    # path shape
    "t1_mean": 0.28, "t1_std": 0.08,
    "t2_mean": 0.72, "t2_std": 0.08,
    "offset_ratio_median": 0.065, "offset_ratio_sigma": 0.55,
    "c_curve_prob": 0.72,
    # speed profile
    "fitts_a_ms": 150.0, "fitts_b_drag_ms": 155.0,
    "duration_noise_sigma": 0.15, "min_duration_ms": 110.0,
    "velocity_warp_mean": 0.82, "velocity_warp_std": 0.08,
    # micro jitter (OU)
    "ou_corr_time_s": 0.045,
    "jitter_perp_px": 1.2, "jitter_para_px": 0.5,
    "hover_jitter_px": 0.25, "hold_jitter_px": 0.40,
    "press_slip_px": 0.9,
    # overshoot & correct
    "overshoot_base_prob": 0.12,
    "overshoot_ratio_median": 0.055, "overshoot_ratio_sigma": 0.40,
    "overshoot_pause_ms": 32.0, "overshoot_pause_sigma": 0.30,
    "correction_ms": 115.0, "correction_sigma": 0.25,
    # dwell & buttons
    "pre_press_dwell_ms": 72.0, "pre_press_dwell_sigma": 0.35,
    "grip_latency_ms": 45.0, "grip_latency_sigma": 0.32,
    "pre_release_dwell_ms": 62.0, "pre_release_dwell_sigma": 0.35,
    "post_release_drift_prob": 0.45,
    "post_release_drift_px": 4.0,
    "post_release_drift_ms": 55.0,
    # aim error (fractions of square width W)
    "grab_sigma_ratio": 0.15, "grab_trunc_ratio": 0.36,
    "drop_sigma_ratio": 0.18, "drop_trunc_ratio": 0.38,
    # sampling
    "sample_rate_hz": 125.0, "sample_dt_jitter_s": 0.0007,
}


def _trunc_norm(rng: np.random.Generator, mean: float, std: float,
                lo: float, hi: float) -> float:
    for _ in range(16):
        val = rng.normal(mean, std)
        if lo <= val <= hi:
            return float(val)
    return float(np.clip(rng.normal(mean, std), lo, hi))


def _lognorm_clamped(rng: np.random.Generator, median: float, sigma: float,
                     lo: float, hi: float) -> float:
    val = rng.lognormal(math.log(median), sigma)
    return float(np.clip(val, lo, hi))


def _min_jerk_warped(tau: float, gamma: float) -> float:
    u = max(0.0, min(1.0, tau)) ** gamma
    return 10.0 * u ** 3 - 15.0 * u ** 4 + 6.0 * u ** 5


def _cubic_bezier(p0, p1, p2, p3, s: float) -> np.ndarray:
    mt = 1.0 - s
    return (mt ** 3) * p0 + 3.0 * (mt ** 2) * s * p1 + 3.0 * mt * (s ** 2) * p2 + (s ** 3) * p3


def _build_control_points(p0: np.ndarray, p3: np.ndarray,
                          rng: np.random.Generator, cfg: dict):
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


def _sample_ou_segment(p0: np.ndarray, p3: np.ndarray, duration_s: float,
                       t_start: float, button_state: int, rng: np.random.Generator,
                       cfg: dict, ou_state: np.ndarray,
                       curved: bool = True) -> Tuple[List[PointEvent], float, np.ndarray]:
    """One movement segment: warped min-jerk along a Bezier + OU tremor."""
    events: List[PointEvent] = []
    vec = p3 - p0
    dist = float(np.linalg.norm(vec))
    u_hat = vec / dist if dist > 1e-6 else np.array([1.0, 0.0])
    n_hat = np.array([-u_hat[1], u_hat[0]])

    if curved and dist > 2.0:
        p1, p2 = _build_control_points(p0, p3, rng, cfg)
    else:
        p1 = p0 + 0.33 * vec
        p2 = p0 + 0.67 * vec

    gamma = _trunc_norm(rng, cfg["velocity_warp_mean"], cfg["velocity_warp_std"], 0.65, 1.05)
    tau_ou = cfg["ou_corr_time_s"]
    sig_perp = cfg["jitter_perp_px"]
    sig_para = cfg["jitter_para_px"]

    t = 0.0
    while t < duration_s:
        dt = _trunc_norm(rng, 1.0 / cfg["sample_rate_hz"], cfg["sample_dt_jitter_s"],
                         0.004, 0.014)
        t = min(duration_s, t + dt)
        frac = t / duration_s
        s = _min_jerk_warped(frac, gamma)
        pos = _cubic_bezier(p0, p1, p2, p3, s)

        # Ornstein-Uhlenbeck update (correlated physiological tremor)
        decay = math.exp(-dt / tau_ou)
        noise_scale = math.sqrt(max(0.0, 1.0 - decay * decay))
        ou_state[0] = ou_state[0] * decay + sig_perp * noise_scale * rng.normal()
        ou_state[1] = ou_state[1] * decay + sig_para * noise_scale * rng.normal()

        env = math.sin(math.pi * frac)  # taper noise to zero at endpoints
        noisy = pos + env * (ou_state[0] * n_hat + ou_state[1] * u_hat)
        events.append((int(round(noisy[0])), int(round(noisy[1])), t_start + t, button_state))

    return events, t_start + duration_s, ou_state


def _sample_dwell(anchor: np.ndarray, duration_s: float, t_start: float,
                  button_state: int, rng: np.random.Generator, cfg: dict,
                  ou_state: np.ndarray) -> Tuple[List[PointEvent], float, np.ndarray]:
    """Low-amplitude isometric jitter during hover/grip/settle pauses."""
    events: List[PointEvent] = []
    tau_ou = cfg["ou_corr_time_s"]
    sig = cfg["hold_jitter_px"] if button_state == 1 else cfg["hover_jitter_px"]
    t = 0.0
    while t < duration_s:
        dt = _trunc_norm(rng, 1.0 / cfg["sample_rate_hz"], cfg["sample_dt_jitter_s"],
                         0.004, 0.014)
        t = min(duration_s, t + dt)
        decay = math.exp(-dt / tau_ou)
        scale = math.sqrt(max(0.0, 1.0 - decay * decay))
        ou_state = ou_state * decay + sig * scale * rng.normal(size=2)
        pos = anchor + ou_state
        events.append((int(round(pos[0])), int(round(pos[1])), t_start + t, button_state))
    return events, t_start + duration_s, ou_state


def generate_click_path(start: Tuple[float, float], end: Tuple[float, float],
                        rng: np.random.Generator, cfg: Optional[dict] = None,
                        start_pos: Optional[Tuple[float, float]] = None) -> List[PointEvent]:
    """Single-click trajectory: travel (curved, Fitts-timed) + dwell + press.

    Used for promotion-popup slot clicks (no drag).
    """
    cfg = cfg or DEFAULT_CFG
    events: List[PointEvent] = []
    t_now = 0.0
    ou_state = np.zeros(2, dtype=float)

    p_origin = np.array(start_pos if start_pos is not None else start, dtype=float)
    p_target = np.array(end, dtype=float)

    # travel with button up
    dist = float(np.linalg.norm(p_target - p_origin))
    if dist > 3.0:
        id_bits = math.log2(2.0 * max(1.0, dist) / 60.0 + 1.0)
        base_ms = cfg["fitts_a_ms"] * 0.8 + cfg["fitts_b_drag_ms"] * 0.6 * id_bits
        t_travel = max(0.07, base_ms * rng.lognormal(0.0, cfg["duration_noise_sigma"]) / 1000.0)
        seg, t_now, ou_state = _sample_ou_segment(
            p_origin, p_target, t_travel, t_now, 0, rng, cfg, ou_state, curved=True)
        events.extend(seg)

    # hover dwell, press with micro-slip, short hold, release
    events.append((int(round(p_target[0])), int(round(p_target[1])), t_now, 0))
    t_pre = _lognorm_clamped(rng, cfg["pre_press_dwell_ms"], cfg["pre_press_dwell_sigma"],
                             25.0, 220.0) / 1000.0
    seg, t_now, ou_state = _sample_dwell(p_target, t_pre, t_now, 0, rng, cfg, ou_state)
    events.extend(seg)

    slip = rng.normal(0.0, cfg["press_slip_px"], size=2)
    p_press = p_target + slip
    events.append((int(round(p_press[0])), int(round(p_press[1])), t_now, 1))
    t_hold = _lognorm_clamped(rng, cfg["grip_latency_ms"], cfg["grip_latency_sigma"],
                              18.0, 130.0) / 1000.0
    seg, t_now, ou_state = _sample_dwell(p_press, t_hold, t_now, 1, rng, cfg, ou_state)
    events.extend(seg)
    events.append((int(round(p_press[0])), int(round(p_press[1])), t_now, 0))
    return events


def generate_drag_path(start: Tuple[float, float], end: Tuple[float, float],
                       rng: np.random.Generator, square_width: float = 80.0,
                       cfg: Optional[dict] = None,
                       start_pos: Optional[Tuple[float, float]] = None) -> List[PointEvent]:
    """Generate a human-like drag from the `start` square center to `end`.

    `start_pos` optionally overrides the pointer's current location (where the
    hover begins); defaults to `start`.
    Returns [(x, y, t_sec, button_state), ...] with t relative to 0.
    """
    cfg = cfg or DEFAULT_CFG
    events: List[PointEvent] = []
    t_now = 0.0
    ou_state = np.zeros(2, dtype=float)

    # 1. Aim error within source & destination squares
    p_origin = np.array(start_pos if start_pos is not None else start, dtype=float)
    grab_lim = cfg["grab_trunc_ratio"] * square_width
    drop_lim = cfg["drop_trunc_ratio"] * square_width
    gs = cfg["grab_sigma_ratio"] * square_width
    ds = cfg["drop_sigma_ratio"] * square_width
    p_grab = np.array([
        start[0] + _trunc_norm(rng, 0.0, gs, -grab_lim, grab_lim),
        start[1] + _trunc_norm(rng, 0.0, gs, -grab_lim, grab_lim),
    ])
    p_drop = np.array([
        end[0] + _trunc_norm(rng, 0.0, ds, -drop_lim, drop_lim),
        end[1] + _trunc_norm(rng, 0.0, ds, -drop_lim, drop_lim),
    ])

    # 2. Travel from current pointer position to the grab point (button up)
    if float(np.linalg.norm(p_grab - p_origin)) > 3.0:
        t_travel = max(0.06, _lognorm_clamped(rng, 240.0, 0.30, 80.0, 900.0) / 1000.0)
        seg, t_now, ou_state = _sample_ou_segment(
            p_origin, p_grab, t_travel, t_now, 0, rng, cfg, ou_state, curved=True)
        events.extend(seg)

    # 3. Pre-press hover dwell (button up)
    events.append((int(round(p_grab[0])), int(round(p_grab[1])), t_now, 0))
    t_pre = _lognorm_clamped(rng, cfg["pre_press_dwell_ms"], cfg["pre_press_dwell_sigma"],
                             25.0, 220.0) / 1000.0
    seg, t_now, ou_state = _sample_dwell(p_grab, t_pre, t_now, 0, rng, cfg, ou_state)
    events.extend(seg)

    # 4. Button-down + micro-slip + grip latency (button down)
    slip = rng.normal(0.0, cfg["press_slip_px"], size=2)
    p_press = p_grab + slip
    events.append((int(round(p_press[0])), int(round(p_press[1])), t_now, 1))
    t_grip = _lognorm_clamped(rng, cfg["grip_latency_ms"], cfg["grip_latency_sigma"],
                              18.0, 130.0) / 1000.0
    seg, t_now, ou_state = _sample_dwell(p_press, t_grip, t_now, 1, rng, cfg, ou_state)
    events.extend(seg)

    # 5. Fitts's Law drag duration
    vec = p_drop - p_press
    dist = float(np.linalg.norm(vec))
    u_hat = vec / dist if dist > 1e-6 else np.array([1.0, 0.0])
    n_hat = np.array([-u_hat[1], u_hat[0]])

    id_bits = math.log2(2.0 * max(1.0, dist) / square_width + 1.0)
    base_ms = cfg["fitts_a_ms"] + cfg["fitts_b_drag_ms"] * id_bits
    drag_ms = max(cfg["min_duration_ms"], base_ms * rng.lognormal(0.0, cfg["duration_noise_sigma"]))
    drag_s = drag_ms / 1000.0

    # 6. Primary drag + optional Meyer overshoot-and-correct submovement
    p_over_prob = float(np.clip(cfg["overshoot_base_prob"] +
                                0.04 * math.log2(max(1.0, dist / square_width)),
                                0.12, 0.32))
    will_overshoot = (dist > 0.5 * square_width) and (rng.random() < p_over_prob)

    if will_overshoot:
        over_para = _lognorm_clamped(rng, cfg["overshoot_ratio_median"] * dist,
                                     cfg["overshoot_ratio_sigma"], 4.0, 24.0)
        over_perp = rng.normal(0.0, 0.25 * over_para)
        p_over = p_drop + over_para * u_hat + over_perp * n_hat

        seg, t_now, ou_state = _sample_ou_segment(p_press, p_over, drag_s, t_now, 1,
                                                  rng, cfg, ou_state, curved=True)
        events.extend(seg)
        t_rev = _lognorm_clamped(rng, cfg["overshoot_pause_ms"], cfg["overshoot_pause_sigma"],
                                 15.0, 80.0) / 1000.0
        seg, t_now, ou_state = _sample_dwell(p_over, t_rev, t_now, 1, rng, cfg, ou_state)
        events.extend(seg)
        t_corr = _lognorm_clamped(rng, cfg["correction_ms"], cfg["correction_sigma"],
                                  55.0, 240.0) / 1000.0
        seg, t_now, ou_state = _sample_ou_segment(p_over, p_drop, t_corr, t_now, 1,
                                                  rng, cfg, ou_state, curved=False)
        events.extend(seg)
    else:
        seg, t_now, ou_state = _sample_ou_segment(p_press, p_drop, drag_s, t_now, 1,
                                                  rng, cfg, ou_state, curved=True)
        events.extend(seg)

    # 7. Pre-release settle dwell (button down)
    t_settle = _lognorm_clamped(rng, cfg["pre_release_dwell_ms"],
                                cfg["pre_release_dwell_sigma"], 22.0, 180.0) / 1000.0
    seg, t_now, ou_state = _sample_dwell(p_drop, t_settle, t_now, 1, rng, cfg, ou_state)
    events.extend(seg)

    # 8. Button-up + optional post-release lift-off drift
    last_x, last_y, _, _ = events[-1]
    events.append((last_x, last_y, t_now, 0))

    if rng.random() < cfg["post_release_drift_prob"]:
        drift_dist = _lognorm_clamped(rng, cfg["post_release_drift_px"], 0.45, 1.0, 12.0)
        angle_err = rng.uniform(-math.radians(35.0), math.radians(35.0))
        c, s_ang = math.cos(angle_err), math.sin(angle_err)
        drift_dir = np.array([c * u_hat[0] - s_ang * u_hat[1],
                              s_ang * u_hat[0] + c * u_hat[1]])
        p_drift = np.array([float(last_x), float(last_y)]) + drift_dist * drift_dir
        t_drift = _lognorm_clamped(rng, cfg["post_release_drift_ms"], 0.30,
                                   25.0, 130.0) / 1000.0
        seg, t_now, ou_state = _sample_ou_segment(
            np.array([float(last_x), float(last_y)]), p_drift, t_drift, t_now, 0,
            rng, cfg, ou_state, curved=False)
        events.extend(seg)

    return events