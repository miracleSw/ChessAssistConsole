Below is a complete parametric generative specification for human move think times, anchored to rapid chess (~1500–2000 Elo, baseline 10+0 = 600s) and ready to fit on a PGN clock-timestamp corpus.

---

### 1. Functional Form

Model think time $T_{g,m}$ (seconds) for game $g$, move $m$ as a **shifted, upper-truncated Lognormal**:

$$T_{g,m} = t_{\min,m} + \exp(Y_{g,m}), \qquad Y_{g,m} = \mu_{g,m} + u_g + \eta_{g,m}$$

- **Why Shifted Lognormal**:
  1. **Support & Skew**: Strictly bounded below by human motor/perceptual reaction time $t_{\min}$ with a natural right-skewed tail that captures occasional deep thinks ("tanks") without producing negative values.
  2. **Multiplicative Effects**: Clock pressure, opening familiarity, and player pace act multiplicatively on think time; on the $\log(T - t_{\min})$ scale they become additive linear terms.
  3. **Tractability**: Admits standard mixed-effects regression, exact AR(1) error structure, and closed-form censored (Tobit) likelihoods.

- **Regression Setup** (on $y_{g,m} = \log(T_{g,m} - t_{\min})$):

$$\mu_{g,m} = \beta_0 + \gamma_{\text{tc}} \ln\!\left(\frac{C_{\text{init}}}{600}\right) + \mathbf{x}_{g,m}^\top \boldsymbol{\beta} + f_{\text{phase}}(\text{phase}_m, m) + g_{\text{clock}}(\text{clock\_frac}_m)$$

with heteroscedastic log-scale dispersion $\sigma_{g,m} = \sigma(\text{clock\_frac}_m, \text{phase}_m)$ and upper truncation at the remaining clock budget.

---

### 2. Feature Contributions & Transforms

Features are centered around a **reference position**: middlegame (`phase=middlegame`), `move_number=20`, `n_candidates=2`, `eval_spread=50 cp`, `piece_count=24`, `clock_frac=0.70`, no tactical flags, 10+0 rapid ($C_{\text{init}} = 600\text{s}$). At the reference point, $\mu_0 = 2.05 \implies \text{median} \approx 0.65 + e^{2.05} \approx 8.4\text{s}$, $\text{mean} \approx 10.4\text{s}$.

| Feature | Transform | Sign | Effect on $\mu$ (Default) | Empirical Rationale |
| :--- | :--- | :---: | :---: | :--- |
| `eval_spread` | $\ln(1 + \text{clip}(\Delta_{\text{cp}}, 0, 500)/50) - \ln 2$ | **−** | `-0.22` | Large cp gap = obvious best move (fast); near-0 gap = ambiguous choice (slow). |
| `n_candidates` | $\ln(\max(n, 1)) - \ln 2$ | **+** | `+0.35` | Hick–Hyman logarithmic scaling: more viable moves increase calculation time. |
| `piece_count` | $(\text{pieces} - 24) / 10$ | **+** | `+0.18` | Higher piece density increases branching and tactical complexity. |
| `is_capture` | binary $\{0, 1\}$ | **−** | `-0.40` | Captures/recaptures are salient and often pre-calculated on opponent's turn. |
| `is_check` | binary $\{0, 1\}$ (player is in check) | **−** | `-0.55` | Strictly pruned legal-move tree; forced evasions are played quickly. |
| `gives_check_or_capture` | binary $\{0, 1\}$ (chosen move) | **−** | `-0.12` | Mildly faster due to forcing-move salience once `is_capture` is controlled. |
| `phase` | one-hot (`middlegame` = 0) | **− / 0 / −** | `opening: -0.85`<br>`endgame: -0.35` | Opening book/pattern recall is fastest; middlegame peaks; endgames are simpler. |
| `move_number` | Opening ramp: $\exp(-(m-1)/\tau_{\text{open}})$<br>Late decay: $\max(0, m - 35)/30$ | **−**<br>**−** | `-0.75` ($\tau_{\text{open}}=4.5$)<br>`-0.12` | Captures rapid opening moves (moves 1–8) smoothly transitioning into middlegame peak (moves 12–25), plus mild late-game simplification/fatigue. |
| `clock_frac` | $\ln(\max(c, 0.01) / 0.70)$ | **+** | `+0.55` | Concave compression: gentle above 50% clock, steep below 20% clock ($\text{median} \propto c^{0.55}$). |
| `initial_clock` | $\ln(C_{\text{init}} / 600)$ | **+** | `+0.80` | Sublinear scaling across rapid controls (e.g., 15+10 vs 10+0). |

---

### 3. Minimum Reaction Floor

- **Empirical value**: Normal rapid mouse/UI moves have a perceptual + motor floor around **0.50–0.80s** (excluding premoves at $<0.15\text{s}$, which should be modeled as a separate discrete regime if desired).
- **Enforcement**: Use the **shifted lognormal** $T = t_{\min,m} + \exp(Y)$ rather than post-hoc clamping $\max(t_{\min}, \exp(Y))$, avoiding an artificial probability mass spike at $t_{\min}$.
- **Motor jitter & panic floor**: Draw per-move motor latency $t_{\min,m} \sim \text{Uniform}(0.45, 0.75)$ during normal play, smoothly relaxing downward to $\text{Uniform}(0.20, 0.35)$ when remaining clock $C_m < 15\text{s}$ (adrenaline / blitz reflex).

---

### 4. Clock-Pressure & Near-Flagging Behavior

1. **Mean compression**: Controlled smoothly by $\beta_{\text{clock}} \ln(\max(c, 0.01)/0.70)$. At $c = 0.05$ (30s left in 10+0), $\Delta\mu \approx -1.45$ (median drops ~4.3×).
2. **Variance compression**: Humans stop taking sudden 45-second tanks when low on time. Scale $\sigma$ downward with `clock_frac`:
   $$\sigma_{g,m} = \sigma_{\min} + (\sigma_0 - \sigma_{\min}) \cdot \frac{1}{1 + \exp(-(c - c_0)/w_c)} + \delta_{\sigma,\text{phase}}$$
   With $\sigma_0 = 0.65$, $\sigma_{\min} = 0.35$, $c_0 = 0.15$, $w_c = 0.06$: $\sigma$ stays near $0.65$ when healthy and tightens to $\sim 0.38$ below 10% clock.
3. **Near-flagging ($C_m < C_{\text{panic}}$, e.g., 15s)**:
   - Compute a soft per-move ceiling: $T_{\max} = \max(t_{\min,m} + 0.05,\; \alpha_{\text{cap}} C_m + \alpha_{\text{inc}} \cdot \text{increment})$ with $\alpha_{\text{cap}} = 0.30, \alpha_{\text{inc}} = 0.85$.
   - Sample $Y_{g,m}$ from an **upper-truncated Normal** at $y_{\max} = \ln(T_{\max} - t_{\min,m})$ instead of clamping, preserving a smooth tail below the flag limit.

---

### 5. Noise Model (Hierarchical + Autocorrelated)

Decompose log-time residuals into three components:

1. **Per-game pace ($u_g$)**: Drawn once at game start, $u_g \sim \mathcal{N}(0, \tau_{\text{game}}^2)$ with $\tau_{\text{game}} = 0.22$. Models game-level tempo (instinctive vs. deliberate session).
2. **Within-game AR(1) momentum ($\eta_{g,m}$)**:
   $$\eta_{g,m} = \phi \cdot \frac{\sigma_{g,m}}{\sigma_{g,m-1}} \eta_{g,m-1} + \sqrt{1 - \phi^2} \cdot \varepsilon_{g,m}, \qquad \phi = 0.25$$
   Scaling by $\frac{\sigma_{g,m}}{\sigma_{g,m-1}}$ and $\sqrt{1-\phi^2}$ preserves exact marginal variance $\text{Var}(\eta_{g,m}) = \sigma_{g,m}^2$ even as $\sigma_{g,m}$ compresses under clock pressure.
3. **Per-move innovation ($\varepsilon_{g,m}$)**: $\varepsilon_{g,m} \sim \mathcal{N}(0, \sigma_{g,m}^2)$ (or optionally Student-$t$ with $\nu = 10$ scaled by $\sqrt{(\nu-2)/\nu}$ if empirical QQ-plots show heavier "deep tank" tails).

---

### 6. Default Parameter Table (YAML-Ready, 1500–2000 Elo Rapid)

```yaml
model: shifted_lognormal_ar1
reference_elo_band: "1500-2000"
reference_time_control_sec: 600  # 10+0 rapid

floor:
  normal_min_sec: 0.45           # Uniform(normal_min_sec, normal_max_sec)
  normal_max_sec: 0.75
  panic_min_sec: 0.20            # Used when remaining_clock < panic_clock_sec
  panic_max_sec: 0.35
  panic_clock_sec: 15.0

mean_weights:
  intercept: 2.05                # Ref: middlegame, m=20, n=2, spread=50cp, pieces=24, c=0.7
  log_time_control: 0.80         # * ln(initial_clock / 600)
  eval_spread: -0.22             # * (ln(1 + clip(eval_spread, 0, 500)/50) - ln(2))
  n_candidates: 0.35             # * (ln(max(n_candidates, 1)) - ln(2))
  piece_count: 0.18              # * ((piece_count - 24) / 10)
  is_capture: -0.40              # binary
  is_check: -0.55                # binary (player is in check)
  gives_check_or_capture: -0.12  # binary (chosen move gives check or captures)
  phase:
    opening: -0.85
    middlegame: 0.00
    endgame: -0.35
  opening_ramp_weight: -0.75     # * exp(-(move_number - 1) / opening_ramp_tau)
  opening_ramp_tau: 4.5
  late_move_decay: -0.12         # * max(0, move_number - 35) / 30
  clock_frac: 0.55               # * ln(max(clock_frac, 0.01) / 0.70)

dispersion:
  sigma_healthy: 0.65            # Log-SD at high clock_frac
  sigma_min: 0.35                # Log-SD floor under severe clock pressure
  clock_sigmoid_mid: 0.15        # clock_frac inflection point
  clock_sigmoid_width: 0.06
  phase_sigma_delta:
    opening: -0.08
    middlegame: 0.00
    endgame: -0.05

noise:
  game_pace_sd: 0.22             # u_g ~ Normal(0, 0.22^2), drawn once per game
  ar1_phi: 0.25                  # Lag-1 autocorrelation of standardized residuals
  innovation_dist: "normal"      # "normal" or "student_t"
  student_t_df: 10               # Used only if innovation_dist == "student_t"

clock_limits:
  max_clock_fraction: 0.30       # Soft cap: 0.30 * remaining_clock + 0.85 * increment
  increment_weight: 0.85
  hard_cap_sec: 120.0            # Prevents unrealistic single-move tanks in rapid
```

---

### 7. Sampling Procedure

```python
import math
from dataclasses import dataclass
from typing import Mapping
import numpy as np
from scipy.stats import truncnorm

@dataclass
class GameTimeState:
    initial_clock: float
    increment: float
    remaining_clock: float
    pace_u: float | None = None
    prev_eta: float = 0.0
    prev_sigma: float | None = None

def _sigmoid(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z))))

def sample_think_time(
    features: Mapping[str, float | int | str | bool],
    game_state: GameTimeState,
    params: dict,
    rng: np.random.Generator,
) -> float:
    w = params["mean_weights"]
    d = params["dispersion"]
    n_cfg = params["noise"]
    f_cfg = params["floor"]
    lim = params["clock_limits"]

    # 1. Initialize game-level pace once per game
    if game_state.pace_u is None:
        game_state.pace_u = float(rng.normal(0.0, n_cfg["game_pace_sd"]))

    # 2. Extract and transform features
    spread = min(max(float(features["eval_spread"]), 0.0), 500.0)
    n_cand = max(int(features["n_candidates"]), 1)
    pieces = float(features["piece_count"])
    phase = str(features["phase"])  # "opening" | "middlegame" | "endgame"
    move_num = max(int(features["move_number"]), 1)
    c_frac = max(float(features["clock_frac"]), 0.01)

    mu = (
        w["intercept"]
        + w["log_time_control"] * math.log(max(game_state.initial_clock, 30.0) / 600.0)
        + w["eval_spread"] * (math.log1p(spread / 50.0) - math.log(2.0))
        + w["n_candidates"] * (math.log(n_cand) - math.log(2.0))
        + w["piece_count"] * ((pieces - 24.0) / 10.0)
        + w["is_capture"] * float(bool(features["is_capture"]))
        + w["is_check"] * float(bool(features["is_check"]))
        + w["gives_check_or_capture"] * float(bool(features["gives_check_or_capture"]))
        + w["phase"][phase]
        + w["opening_ramp_weight"] * math.exp(-(move_num - 1) / w["opening_ramp_tau"])
        + w["late_move_decay"] * max(0.0, move_num - 35.0) / 30.0
        + w["clock_frac"] * math.log(c_frac / 0.70)
    )

    # 3. Heteroscedastic dispersion sigma(clock_frac, phase)
    gate = _sigmoid((c_frac - d["clock_sigmoid_mid"]) / d["clock_sigmoid_width"])
    sigma = d["sigma_min"] + (d["sigma_healthy"] - d["sigma_min"]) * gate
    sigma = max(0.20, sigma + d["phase_sigma_delta"][phase])

    # 4. Reaction floor (relaxes downward in panic regime)
    rem = max(game_state.remaining_clock, 0.1)
    if rem < f_cfg["panic_clock_sec"]:
        t_min = float(rng.uniform(f_cfg["panic_min_sec"], f_cfg["panic_max_sec"]))
    else:
        t_min = float(rng.uniform(f_cfg["normal_min_sec"], f_cfg["normal_max_sec"]))
    t_min = min(t_min, 0.5 * rem)

    # 5. Upper budget & upper-truncated AR(1) conditional draw
    t_cap = min(
        lim["hard_cap_sec"],
        max(t_min + 0.05, lim["max_clock_fraction"] * rem + lim["increment_weight"] * game_state.increment),
        max(t_min + 0.05, rem - 0.10),
    )
    y_max = math.log(t_cap - t_min)

    phi = n_cfg["ar1_phi"]
    if game_state.prev_sigma is None:
        cond_mean = mu + game_state.pace_u
        cond_sd = sigma
    else:
        carry = phi * (sigma / game_state.prev_sigma) * game_state.prev_eta
        cond_mean = mu + game_state.pace_u + carry
        cond_sd = sigma * math.sqrt(1.0 - phi * phi)

    # Draw Y ~ UpperTruncatedNormal(cond_mean, cond_sd, upper=y_max)
    b = (y_max - cond_mean) / cond_sd
    if b < -4.0:
        y = y_max
    else:
        y = float(truncnorm.rvs(-8.0, b, loc=cond_mean, scale=cond_sd, random_state=rng))

    # 6. Update AR(1) state and return think time
    game_state.prev_eta = y - (mu + game_state.pace_u)
    game_state.prev_sigma = sigma
    return float(t_min + math.exp(y))
```

---

### 8. Fitting Procedure (From PGN Clock Corpus)

1. **Data Extraction & Cleaning**:
   - Compute per-move think time from `[%clk]` tags: $T_{g,m} = C_{g,m-1} - C_{g,m} + \text{inc}$ (skip move 1 if clock hasn't started).
   - Filter out premoves ($T < 0.25\text{s}$), disconnections/AFK stalls ($T > \min(180\text{s}, 0.5\, C_{\text{init}})$), and aborted games ($< 10$ plies).
   - Stratify or filter by target Elo band (e.g., 1500–2000) and time-control class.

2. **Estimating the Floor $t_{\min}$**:
   - Run a 1D profile-likelihood grid search over $t_{\min} \in [0.20, 0.90]\text{s}$ (step $0.05\text{s}$) maximizing the shifted lognormal log-likelihood:
     $$\ell(t_{\min}) = \sum_{g,m} \left[\log \phi\!\left(\frac{\log(T_{g,m} - t_{\min}) - \hat{\mu}_{g,m}}{\hat{\sigma}_{g,m}}\right) - \log(T_{g,m} - t_{\min}) - \log \hat{\sigma}_{g,m}\right]$$
     (Notice the Jacobian term $-\log(T_{g,m} - t_{\min})$ is mandatory when comparing different $t_{\min}$ values.)

3. **Joint Likelihood with Censoring, Random Effects, and AR(1)**:
   - **Right-censoring (flagging / clock-limit moves)**: If a player flags on move $m$ ($T_{g,m} \ge C_{g,m}$), let $y_{\text{cap}} = \log(C_{g,m} - t_{\min})$. Its log-likelihood contribution is the survival probability $\log\!\left(1 - \Phi\!\left(\frac{y_{\text{cap}} - \mu_{g,m} - u_g}{\sigma_{g,m}}\right)\right)$ (Tobit right-censoring).
   - **Left-censoring (fast non-premove clicks)**: Any retained move with $T_{g,m} \le t_{\min} + \delta$ ($\delta \approx 0.05\text{s}$) contributes $\log \Phi\!\left(\frac{\log \delta - \mu_{g,m} - u_g}{\sigma_{g,m}}\right)$.
   - **Practical estimation in Python**:
     - *Fast 2-stage baseline*: Fit a Linear Mixed Model (`statsmodels.regression.mixed_linear_model.MixedLM`) on $y_{g,m}$ with game-level random intercept $u_g$ to get $\hat{\boldsymbol{\beta}}$ and $\hat{\tau}_{\text{game}}$; estimate $\hat{\phi}$ from lag-1 residual autocorrelation within games; fit $\sigma(\text{clock\_frac})$ by minimizing negative Gaussian log-likelihood on squared residuals $\hat{r}_{g,m}^2$.
     - *Full MLE / Hierarchical Bayes*: Optimize the exact censored AR(1) marginal log-likelihood directly with `scipy.optimize` (L-BFGS-B, integrating $u_g$ via 15-point Gauss–Hermite quadrature) or PyTorch/NumPyro for posterior parameter uncertainty.

4. **Calibration Checks**:
   - Verify standardized innovation residuals $\hat{\varepsilon}_{g,m}/\hat{\sigma}_{g,m}$ via QQ-plot (if tails exceed Normal, switch `innovation_dist: "student_t"` and fit $\nu$).
   - Compare empirical vs. simulated 10th/50th/90th percentiles of $T$ stratified by `phase` and `clock_frac` deciles, lag-1/lag-2 ACF, and total clock consumption per game.
