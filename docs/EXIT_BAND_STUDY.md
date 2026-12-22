# Exit-Band Study — where does the criticality boundary sit, and who matters there?

**Date:** 2026-11-30 · **Model:** net_local_02, bounded log-odds perturbation (±1.0) · **τ = 25** (resilience ≤ 25 ⇒ critical) · **Node 32 clamped to 0** in the main analysis · **Simulator:** numpy Monte Carlo port of the harness sampler, validated against `headless_sampler.js` (agreement ≤ ~1 pt at 20k–40k walkers; per-scenario MC noise ≈ ±0.5 pt at 2000 walkers).

Motivation: the Bitcoin fork paper (arXiv:2608.05461) located a contested band for the dominant variable (economic weight) and then asked how secondary variables behave *inside* it. Same recipe here: exits are the confirmed dominant variable (five campaigns, exit-gate finding); this study maps the exit–criticality boundary and performs conditional attribution inside it.

## 1. Exit-band scan (600 LHS scenarios per point, node 32 = 0)

Critical rate (τ=25) vs joint exit shift s (both exits shifted together):

| s | −0.5 | −0.25 | 0.0 | +0.25 | +0.5 | +0.75 | +1.0 |
|---|---|---|---|---|---|---|---|
| mean resilience | 40.1 | 36.2 | 32.5 | 29.1 | 25.8 | 22.9 | 20.4 |
| crit rate | 0.000 | 0.000 | 0.000 | 0.047 | 0.425 | 0.795 | 0.938 |

Single-exit arms (other exit nominal):
- exit 33 only: 0.000 / 0.000 / 0.000 / 0.003 / 0.062 / 0.260 / **0.567**
- exit 34 only: 0.000 / 0.000 / 0.000 / 0.003 / 0.040 / 0.178 / **0.408**

Findings:
- The contested band for the joint shift is roughly **s ∈ [+0.25, +1.0]**; criticality is impossible below ~+0.25 and ~94% by +1.0. Exit 33 is the stronger lever (0.567 vs 0.408 at s=+1.0) — consistent with the 33→32/23/25/26/27/28/29/30/31 fan-out and prior campaigns.
- Both exits are individually insufficient at moderate shift; they act jointly. Neither exit alone reaches 50% critical below s=+1.0.
- Even with *both* exits at maximum shift, ~6% of scenarios avoid criticality — the rest of the network still matters at the extreme.

## 2. Conditional attribution (Sobol, Saltelli, N=4096, 2000 walkers/scenario)

Groups: entries 1–9, mid-A 10–13, mid-B 14–22, near-exit 23–31.

| Condition | entries S1/ST | midA 10-13 S1/ST | midB 14-22 S1/ST | near-exit S1/ST | mean R | Var(Y) |
|---|---|---|---|---|---|---|
| exits s=0.0  | +0.01 / 0.24 | +0.02 / 0.73 | −0.12 / 0.18 | +0.24 / 0.40 | 32.5 | 6.6 |
| exits s=0.25 | +0.03 / 0.22 | **+0.31 / 0.73** | −0.11 / 0.17 | +0.06 / 0.36 | 29.0 | 6.7 |
| exits s=0.5  | +0.02 / 0.20 | **+0.63 / 0.77** | −0.03 / 0.15 | +0.11 / 0.29 | 25.8 | 7.1 |
| exits s=0.75 | +0.03 / 0.21 | +0.27 / 0.80 | −0.03 / 0.14 | +0.16 / 0.27 | 23.0 | 7.0 |
| exits s=1.0  | +0.10 / 0.20 | **+0.60 / 0.80** | −0.03 / 0.13 | +0.17 / 0.22 | 20.3 | 7.1 |
| unconditioned (exits free) | −0.00 / 0.04 | +0.10 / 0.12 | +0.01 / 0.03 | +0.06 / 0.06 | 32.5 | **41.1** |
| exits free, node 32 freed (s=0.5) | +0.02 / 0.21 | **+0.50 / 0.77** | −0.01 / 0.15 | +0.19 / 0.30 | 25.7 | 6.8 |

Exits unconditioned dominate everything (S1 ≈ 0.74, ST ≈ 0.85 — consistent with the exit-gate finding). **But conditioned on exit level, the picture inverts: nodes 10–13 carry the majority of remaining variance** (S1 0.31–0.63 across the contested band; ST ~0.73–0.80 throughout). The near-exit rung 23–31 contributes mainly at low exit levels (S1 0.24 at s=0) and fades as exits rise — i.e., once exits are vulnerable, the mid-ladder decides *which* scenarios go critical.

Per-node decomposition of midA at s=0.5 (singleton Sobol, same protocol):
- node 11: S1 = +0.20, ST = 0.33
- node 13: S1 = +0.22, ST = 0.24
- node 10: S1 = +0.13, ST = 0.34 (large interaction component)
- node 12: S1 = +0.02, ST = 0.26 (almost pure interaction — it modulates, doesn't drive)

Node 32 free vs clamped at s=0.5: adds ST ≈ 0.15, S1 ≈ 0.06 — real but second-order; the midA dominance is unchanged.

## 3. Surprise inventory inside the contested band

20,000 LHS scenarios, exits ~ U(0.25, 1.0), node 32 = 0 → 11,980 (59.9%) critical.
- Criticals: mean exit sum 1.36, mean midA shift +0.12 (non-criticals: 1.08 / −0.18). The mid-ladder signal is real: criticals load positively on 10–13.
- Example critical with exits barely into the band and heavy mid-ladder: exits (0.26, 0.31), midA = (+0.89, +0.98, +0.75, +0.90) → resilience 22.2. These are “SME-hypothesis-consistent but mid-ladder-decisive”: the boundary is set by 10–13, not by pushing exits further.
- Lowest-exit-burden criticals all still require both exits ≥ ~0.25 (as the scan predicts) and show elevated 10–13.

## 4. Interpretation

1. The SME hypothesis stands, and this study sharpens it: **exits are the gate; 10–13 are the gatekeeper's hands.** Given vulnerable exits, whether a scenario goes critical is decided predominantly by the 10–13 chokepoint (especially 10/11/13; 12 acts through interactions).
2. The contested band is s ≈ +0.25…+1.0 (joint). Below it the model is robust; inside it, mid-ladder hardening is the highest-leverage defensive intervention — a *different* action than "protect the exits/near-exits," which is what near-exit-rung analysis alone would suggest.
3. The surprise question gets a quantitative answer: scenarios with exits at the bottom of the band (≈ +0.25) that go critical do so on the back of strong 10–13 elevation — e.g. (33,34)=(0.26,0.31) with midA ≈ +0.9 across the board. These are the best candidates for "surprising" critical scenarios under the bounded model, though they remain *exit-gated* — none occurs with exits nominal. A genuinely exit-independent surprise does not exist in this model; the honest framing is "mid-ladder-decided criticals inside an exit-gated contested band."

## 5. Caveats

- Bounded log-odds model, ±1.0 cap: the upper edge of the contested band (s ≥ 1) is truncated by construction.
- Sobol indices are for resilience (continuous), not the binary critical indicator; varY ≈ 6.6–7.1 in-band.
- MC noise: scenario-level resilience ±0.5–1 pt at 2000 walkers; S1 estimates carry ±0.05 or so. Rankings (midA ≫ others) are not noise.
- midB S1 slightly negative (MC noise — indices should be ≥0; magnitude <0.13).
- Single-seed study; replicate before publication claims. Node 32 clamp mirrors the main analysis; the free-32 arm shows the finding is robust to it.

## Artifacts

- `scripts/bnbn_sim.py` (validated numpy port), `scripts/exit_band_study.py` (scan), `scripts/exit_band_attribution.py` (Sobol), `scripts/exit_band_surprise.py` (band census), `scripts/midA_attribution.py` (per-node)
- Results: `results/results_exit_band_scan.json`, `results/results_exit_band_sobol.json`, `results/results_exit_band_surprise.npz`

## 6. Replication (second seed, 2026-11-30)

All four stages re-run with independent RNG seeds (scan/attribution seed 777001/888002; surprise census seed 777001; midA seed 31337):

- **Exit-band scan:** near-identical. Joint arm crit rates: 0.000/0.000/0.002/0.053/0.415/0.788/0.928 vs 0.000/0.000/0.000/0.047/0.425/0.795/0.938. Single-exit arms match to ≤0.02. Contested band unchanged.
- **Sobol (total effects ST are robust; first-order S1 are noisy):**

| Condition | midA S1 (rep) | midA ST (rep) | near-exit S1 (rep) | exits S1 (uncond.) |
|---|---|---|---|---|
| s=0.0 | 0.47 (vs 0.02) | 0.73 (0.73) | 0.44 (0.24) | — |
| s=0.25 | 0.83 (0.31) | 0.74 (0.73) | 0.35 (0.06) | — |
| s=0.5 | 0.81 (0.63) | 0.78 (0.77) | 0.19 (0.11) | — |
| s=0.75 | 0.43 (0.27) | 0.80 (0.80) | 0.15 (0.16) | — |
| s=1.0 | 0.72 (0.60) | 0.82 (0.80) | 0.06 (0.17) | — |
| unconditioned | 0.18 (0.10) | 0.12 (0.12) | 0.03 (0.06) | 0.71 (0.74), ST 0.86 (0.85) |
| s=0.5 node32 free | 0.67 (0.50) | 0.77 (0.77) | 0.14 (0.19) | node32 ST 0.15 (0.15) |

- **High-N check at s=0.5 (N=12288, seed 90909090):** midA S1 = 0.70, ST = 0.80; near-exit S1 = 0.17; entries S1 = 0.07; midB S1 = 0.02. → The mid-ladder dominance is real; S1 point estimates carry ±0.2 MC noise at N=4096 and should be read as "midA S1 ∈ ~[0.6, 0.8]". **ST is the reliable index here.**
- **Surprise census:** replicates tightly — 12,058/20,000 critical (60.3% vs 59.9%), mean exit 33/34 = 0.68/0.68, mean midA = +0.12. Lowest-exit-burden criticals all still have both exits ≥ ~0.25.
- **Per-node midA attribution:** ST stable across seeds (10: .34/.38, 11: .33/.36, 12: .26/.28, 13: .24/.24). S1 NOT stable per node — 10–13 act as an interacting block, so no single member of the chokepoint should be singled out; 12 in particular is interaction-dominated (ST ≫ S1 in both runs).

**Replication verdict:** qualitative findings hold — contested band location, exit-gate necessity, midA (10–13) dominance of in-band variance, node-32 second-order, no exit-free criticals. Quantitative precisions: trust ST (±0.02), treat S1 as ±0.2 unless run at N≥12k.

## 7. Bootstrap confidence intervals (2026-11-30, N=8192/scenario-block, 1000 resamples, M=1500 walkers)

Script: `scripts/sobol_bootstrap.py`; raw results: `results/results_sobol_bootstrap.json`.

| Condition | group | S1 [95% CI] | ST [95% CI] |
|---|---|---|---|
| s=0.0 | midA 10-13 | +0.31 [−0.02, +0.66] | **0.733 [0.711, 0.755]** |
| s=0.0 | near-exit 23-31 | +0.24 [−0.03, +0.49] | 0.423 [0.409, 0.438] |
| s=0.0 | entries | +0.06 [−0.13, +0.26] | 0.269 [0.259, 0.278] |
| s=0.0 | midB 14-22 | −0.05 [−0.22, +0.13] | 0.225 [0.217, 0.234] |
| s=0.25 | midA | +0.51 [+0.20, +0.81] | **0.745 [0.723, 0.766]** |
| s=0.25 | near-exit | −0.08 [−0.28, +0.11] | 0.376 [0.364, 0.389] |
| s=0.5 | midA | +0.62 [+0.37, +0.90] | **0.777 [0.756, 0.800]** |
| s=0.5 | near-exit | +0.19 [+0.03, +0.36] | 0.330 [0.318, 0.342] |
| s=0.75 | midA | +0.76 [+0.51, +1.00] | **0.802 [0.781, 0.825]** |
| s=0.75 | entries | +0.15 [+0.03, +0.27] | 0.227 [0.220, 0.236] |
| s=0.75 | near-exit | +0.17 [+0.03, +0.30] | 0.284 [0.274, 0.294] |
| s=1.0 | midA | +0.85 [+0.65, +1.08] | **0.824 [0.802, 0.847]** |
| s=1.0 | near-exit | +0.10 [−0.02, +0.20] | 0.252 [0.243, 0.261] |
| uncond. | exits 33-34 | +0.89 [+0.74, +1.04] | 0.880 [0.858, 0.902] |
| uncond. | midA | +0.08 [+0.03, +0.14] | 0.123 [0.118, 0.127] |
| uncond. | near-exit | +0.01 [−0.03, +0.06] | 0.070 [0.068, 0.073] |

**Reading the CIs:**
- **ST intervals are tight (±0.01–0.02)** — the total-effect ranking (midA >> near-exit > entries >> midB, conditioned on exits; exits dominant unconditioned) is statistically settled.
- **midA S1 rises monotonically with exit level** (0.31 → 0.51 → 0.62 → 0.76 → 0.85), intervals overlapping between adjacent points but not across the range — the dose-response trend is real.
- midB 14–22: S1 CI includes 0 in every condition — no detectable first-order effect, full stop.
- near-exit first-order effect is only distinguishable from zero at s ≥ 0.5 and shrinks as exits strengthen; its ST shrinks monotonically (0.42→0.25).
- Unconditioned exits: S1 = 0.89 [0.74, 1.04] — the CI includes >1 because Var(Y) is estimated from the same runs; interpret as "exits explain essentially all of the unconditioned variance," consistent with every campaign to date.
- ST > 1 is impossible in theory; values/CIs brushing 0.80 are fine; the S1 CI exceeding 1 is an estimator artifact of finite N, noted for honesty.

## 8. Node-26 check (2026-12-13)

Follow-up to the Phase-2 "node 26 recurs in boxes" observation (see TWO_PHASE_STRATEGY.md § Node-26 contribution check for full numbers). In-band results:

- **Paired counterfactual** (N=4000, common random numbers): do(26=+1) vs do(26=−1) → crit rate 0.751 vs 0.430 (Δresilience −2.78 pts, 95% CI [−2.82, −2.74]). 646/1635 non-critical scenarios flip critical under do(26=+1).
- **Nominal-CPT causal effect** (ancestral sampling, N=20k/clamp): do(26) → P(exit 34) moves **+0.139**; exit 33: −0.018. Siblings 27/29/31 are flat (≤0.05) on both exits. Node 26 is the only near-exit node with a real net pull on exit 34.
- **In-band Sobol singles** (Saltelli, N=2048×(2·33+2), 1000 walkers): 26 → S1 ≈ 0.11, ST = 0.076 [0.070, 0.083] — #7 overall, far clear of 27 (ST 0.023), 29 (0.013), 31 (0.008).
- **Box ablation**: removing 26 from the λ=(0.5,1.0) sme_exits surprise box costs 0.03–0.09 precision; in severity boxes it is nearly free; alone it only reaches ~0.63–0.65 (base 0.60).

Takeaway: 26 is a real in-band moderator of the exit-34 gate (an interaction partner of the mid-ladder/exit structure), not a standalone rule and not a severity-box driver — it belongs to the low-SP surprise characterization.
