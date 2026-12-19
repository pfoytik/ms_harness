# Two-Phase Strategy — Confirm the SME Hypothesis, Then Mine It

**Date:** 2026-12-01 · **Model:** net_local_02, bounded log-odds perturbation (±1.0) · **τ = 25**

## The separation of concerns

The Bayes-net simulator was upgraded (bounded log-odds perturbation instead of i.i.d. raw-weight sampling). That changes the *model*, not the *method*. The harness should not care how the simulator works internally; it needs only two inputs from the human:

1. **The SME hypothesis** — "critical scenarios concentrate on the exit bottleneck (33/34) and on the near-exit rung the SME expects" — treated as a *question to test*, not an assumption.
2. **The criticality criterion** — resilience ≤ τ (25 in bounded runs).

> Phase 0 (implemented 2026-12-13, validation pending on net_local_02): Morris elementary-effects screening to cut large input spaces down to the handful Sobol/PRIM can afford. See [`MORRIS_SCREENING.md`](MORRIS_SCREENING.md).

## Two instruments, two jobs: Sobol **and** PRIM

Both stay in the harness/strategy permanently; they answer different questions and cross-validate each other.

| | **Sobol (variance-based)** | **PRIM (patient rule induction)** |
|---|---|---|
| Question | *How much* does each input (group) contribute to resilience variance, and with what confidence? | *Which concrete ranges* of inputs characterize the critical region, in SME-readable rules? |
| Output | ST/S1 indices with bootstrap CIs | Boxes: `node ∈ [lo, hi]` with precision/coverage |
| Strength | Statistically rigorous, interaction-aware (ST), ranking without committing to axis-aligned regions | Interpretable sufficient conditions; directly usable as hunting criteria / handoff to domain experts |
| Weakness | No actionable rule; indices are global, not local | Greedy, axis-aligned, density–coverage tradeoff must be chosen; needs decent base rate |
| Role here | **Evidence**: establishes the exit gate, ranks mid-ladder > near-exit > mid-B, quantifies uncertainty | **Explanation**: converts the finding into ranges ("exits ≥ +0.5 joint shift AND 10/11 elevated") an SME can act on |

Cross-validation protocol: a PRIM box is only credible if its constrained variables overlap the high-ST Sobol set (it does here: 10/11 + exits). Conversely Sobol's "mid-ladder dominates in-band" claim is only communicable through PRIM's boxes. Use both on every contested question: **Sobol for the claim, PRIM for the handoff.**

Implementation status: Sobol lives in `scripts/exit_band_attribution.py`, `sobol_bootstrap.py`, `sobol_highN.py`; PRIM lives in `core/analyzer.py` (`_prim`) plus `scripts/prim_band_test.py`, `prim_band_curve.py`, `sp_prim_band.py`. Both run against the same scenario ensembles (`results_prim_band_seed*.npz`). Open decision: promote Sobol into `harness.py` as a first-class analyzer (e.g. `harness.py analyze --method sobol`) vs. keeping it script-side.

## Phase 1 — Confirm (or refute) the SME hypothesis

Goal: establish *where* criticals can exist at all, and who decides membership inside that region.

Status: **done, replicated, bootstrapped** (see `EXIT_BAND_STUDY.md`):

- **Exit gate confirmed.** No critical scenario occurs unless both exits are elevated; criticality impossible below joint shift s ≈ +0.25, near-certain by s ≈ +1.0. Exit 33 stronger (0.567 vs 0.408 solo at s=+1.0).
- **Inside the band, mid-ladder 10–13 decides** (ST ≈ 0.73–0.82, bootstrap CIs ±0.02; S1 rises 0.31→0.85 with exit level). 10/11/13 carry it; 12 is interaction-dominated.
- **Near-exit rung (23–31) fades** as exits rise (ST 0.42→0.25). Mid-B (14–22): nothing (S1 CI includes 0).
- **No exit-free criticals exist** in this model. SME hypothesis confirmed as *gate*, refuted as *complete explanation*.

Loose ends from Phase 1: probability-scale reporting of the boundary (s → marginal P(exit compromised)); cross-network replication; τ sensitivity.

## Phase 2 — Mine surprises *from* the confirmation

Search **inside the confirmed region** for criticals that are surprising under the modeler's prior — operationalized as **low Scenario Potential (SP) + critical**. Framing constraint: "surprising" cannot mean exit-free (none exist). The Phase-2 target is:

> **Low-band-exit criticals carried by the mid-ladder chokepoint** — criticals the exit-focused prior deprioritizes, decided in-band by 10–13.

### Phase 2 results so far (2026-12-01)

PRIM on fresh 20k-scenario in-band ensembles (exits ~ U(0.25,1.0), node 32 = 0, τ = 25; seeds 777, 424242; base crit rate ≈ 0.60):

**Severity PRIM (λ=(1,0))** — replicates the gate and the chokepoint:

| n_min | box | prec | cov | key constraints |
|---|---|---|---|---|
| 1000 | 1012 | 0.99 | 0.08 | 33≥0.63–0.65, 34≥0.52–0.57, 10≥−0.2, 11≥−0.2, 12 |
| 2000 | 2086 | 0.97 | 0.17 | 33≥0.63, 34≥0.50, 10≥−0.3…−0.4, 11 |
| 4000 | 4071 | 0.92 | 0.31 | 33≥0.55, 34≥0.45, 10/11 ≈ −0.4…−0.5 |
| 8000 | 8357 | 0.81 | 0.56 | 33≥0.42, 34≥0.39, 10/11 ≈ −0.4…−0.8 |

Without exit features, PRIM still finds 10/11 unaided: prec 0.95 @ 1k pts → 0.86 @ 4k → 0.77–0.78 @ 8k. Node 26 recurs in boxes (near-exit; worth its own look).

**SP-weighted PRIM (the surprise test)** — bias ratio flips as designed (severity-only BR ≈ 14–20 → surprise-weighted BR ≈ 0.00–0.06):

- `sme_exits` potential (SME driver = exits), λ=(0.5,1.0), both seeds: box = **exits capped at ≈0.27–0.61, 10 ≥ −0.39/−0.11, 11 ≥ −0.22/−0.19, 26, 27** — the low-edge-of-band, mid-ladder-carried critical region, exactly the Phase-2 target. Precision 0.60–0.62 (≈ base rate), coverage ~5%.
- paths_to_exit / betweenness potentials, λ=(0.5,1.0): same qualitative box, captured criticals have SP ≈ 0.29–0.39 vs 0.55 average (vs 0.64 in the severity box).
- λ=(0.25,1.5): too aggressive; precision collapses (0.11–0.64).

**Honest reading:** the surprise region is real and *characterizable* — low-band exits + elevated 10/11 (+ 26/27) — but not *separable*: no box isolates it above base rate. SP-weighting identifies and labels the region (and the bias-ratio flip is the quantitative signature), it does not yield a dense rule. Deliverable = the characterization + the ranked scenario list, not a classifier. Same density wall as campaigns 2–3, now localized inside the confirmed band.

### Phase 2 remaining

- [ ] Per-scenario SP table for the census (harness SP machinery) → ranked "most surprising criticals" list for inspection (top-N with node-level deltas).
- [x] Node-26 contribution check (Sobol singles + box ablation) — done 2026-12-13, see below.
- [ ] Probability-scale exit boundary (s → marginal P(exit compromised)).
- [ ] Cross-network replication (net_28 or similar) before claiming generality.
- [ ] Choose the reporting operating point on the density/coverage curve (candidate: ~17% coverage, prec ≈ 0.97 with exits; ~8% coverage prec ≈ 0.95 without).
- [x] Sobol as first-class harness citizen (2026-12-01): `harness.py sobol --config … --db … [--n N] [--bootstrap B] [--analyze-only]`. `core/sobol.py` (Saltelli/Jansen estimators, bootstrap CIs, layout stored in sweep notes), `_print_sobol` reporter, finding saved to DB. Validated on synthetic f(x)=x₀+2x₁x₂ (indices within ~2% of analytic at N=8192) and end-to-end on the bounded config (tiny N smoke). First real run pending — use n≥128 (scenarios = n×(D+2) ≈ 4600 at D=34).

### Node-26 contribution check (2026-12-13)

Three independent angles, all conditioned on the contested band (exits ~ U(0.25,1.0), node 32 = 0):

**Paired counterfactual** (`scripts/node26_counterfactual.py`, N=4000 in-band scenarios, 1000 walkers, common random numbers):

| condition | mean resilience | crit rate |
|---|---|---|
| sampled (base) | 24.33 | 0.591 |
| do(26=+1) | 22.95 | 0.751 |
| do(26=−1) | 25.73 | 0.430 |
| do(26=0) | 24.31 | 0.600 |

do(+1)−do(−1) = −2.78 pts resilience, 95% CI [−2.82, −2.74]; crit-rate swing +0.32. 646 of 1635 initially-non-critical scenarios flip critical under do(26=+1). do(26=0) ≈ base (Δ −0.02) → 26 acts through its deviation from nominal.

**Nominal-CPT causal check** (ancestral sampling, N=20,000 per clamp): do(26) moves P(exit 34 compromised) by **+0.139**; P(exit 33) by −0.018 (nil). Siblings are flat: 27 → 34: +0.018; 29 → 34: −0.047; 31 → 34: −0.009. Node 26 is the only near-exit node with a real net pull on exit 34 — consistent with PRIM boxes repeatedly selecting it.

**In-band Sobol singles** (`scripts/node26_sobol_singles.py`, Saltelli design, N=2048 base scenarios ×(2D+2) evals, 1000 walkers, bootstrap CIs; saved to `results/results_sobol_singles_band.npz`):

| node | S1 (Jansen) | S1 (Saltelli) | ST [95% CI] |
|---|---|---|---|
| 33 | +0.208 | +0.134 | 0.177 [0.163, 0.189] |
| 34 | +0.165 | +0.108 | 0.133 [0.124, 0.141] |
| 10 | +0.155 | +0.108 | 0.148 [0.136, 0.160] |
| 11 | +0.183 | +0.140 | 0.147 [0.136, 0.158] |
| 12 | +0.130 | +0.067 | 0.101 [0.092, 0.109] |
| 13 | +0.107 | +0.084 | 0.084 [0.076, 0.092] |
| **26** | **+0.112** | **+0.100** | **0.076 [0.070, 0.083]** |
| 27 | +0.055 | +0.120 | 0.023 [0.021, 0.025] |
| 29 | +0.039 | +0.024 | 0.013 [0.012, 0.014] |
| 31 | +0.043 | +0.002 | 0.008 [0.007, 0.009] |

26 is the #7 node overall and the only near-exit node whose ST interval clears the pack. S1 > ST point estimates here is estimator noise (CIs overlap); quote ST. (var(Y)=10.84; Saltelli S1 noisier than Jansen at this N.)

**Box ablation** on the two 20k in-band ensembles (`scripts/node26_box_ablation.py`):

| box | seed | full prec/cov | effect of removing the 26 constraint |
|---|---|---|---|
| severity λ=(1,0) | 777 / 424242 | 0.995 / 0.992 · cov 0.08 | −0.005 / −0.014 prec; −0.002/−0.003 for 27 → near free-riders |
| sme_exits λ=(0.5,1.0) (the Phase-2 surprise box) | 777 | 0.603 / 0.051 | **−0.091 prec** (0.603→0.511), cov +0.015 |
| sme_exits λ=(0.5,1.0) | 424242 | 0.621 / 0.052 | −0.032 (0.621→0.589) |
| paths_to_exit λ=(0.5,1.0) | 777 | 0.479 / 0.040 | +0.001 (26 nearly idle) |

26 alone: prec 0.62–0.65 vs 0.60 base — not a standalone rule.

**Verdict:** node 26 is a genuine in-band moderator — real causal effect (paired counterfactual + nominal-CPT do-check agree), top near-exit Sobol ST with clean separation from 27/29/31, and it earns its place specifically in the low-SP surprise box, not in the severity box and not standalone. Report it as an interaction partner of the exit gate + mid-ladder, not as an independent early-warning indicator. Caveats: in-band Sobol at N=2048 (vs 2000-walker campaign settings); ablation is correlational w.r.t. box membership; the exit-34 mechanism is nominal-CPT-based.

## What this means for the paper

Phase 1 gives the boundary result (exit gate + band + mid-ladder decider). Phase 2 gives the "surprising critical scenarios" result: criticals a severity-driven, exit-focused prior ranks lowest, formed by mid-ladder loading at the low edge of the contested band — quantified by SP, demonstrated by PRIM with and without exit features, triangulated by Sobol (ST ranking + bootstrap CIs), replicated across seeds. PRIM supplies the SME-readable ranges; Sobol supplies the confidence.

Artifacts: `scripts/prim_band_test.py`, `prim_band_curve.py`, `sp_prim_band.py`, `results_prim_band_seed{777,424242}.npz`, `scripts/bnbn_sim.py`; Sobol side: `exit_band_study.py`, `exit_band_attribution.py`, `sobol_bootstrap.py`, `sobol_highN.py`; node-26 check: `scripts/node26_counterfactual.py`, `scripts/node26_sobol_singles.py`, `scripts/node26_box_ablation.py`, `results/results_sobol_singles_band.npz`.
