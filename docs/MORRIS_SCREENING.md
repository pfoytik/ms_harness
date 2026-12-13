# Morris Screening for MS Harness — Phase 0 Front-End

**Status: implemented and validated on net_local_02 (2026-12-13).** `harness.py screen` exists as of 2026-12-13 (`core/morris.py`): Morris trajectories with Campolongo selection, μ*/σ with bootstrap CIs, and a suggested keep-set (μ* CI excluding 0). Validation run on net_local_02 reproduced the known ranking (see §4). Keep-set rule kept all 34 inputs on this dense model — ranking is the useful output here; sparser models should discriminate properly.

---

## 1. The gap it fills

Everything in this repo so far assumes the input space is small enough to brute-force:

- ** Sobol** (`core/sobol.py`) costs `(2D+2)·N` simulator evaluations. At D=34 that is already ~4,600 evals per N=128 — fine for net_local_02, infeasible for a model with 200+ knobs.
- **PRIM** (`core/analyzer.py`) needs enough in-box support per box (n_min=1000) to be trustworthy. In high dimensions, critical-scenario density drops exponentially and boxes stop being findable without enormous N.
- The **exit-band conditioning** trick (`exit_band_study.py`) collapsed the problem from 34-D to ~"exits + whoever survives" — but that collapse was affordable only because we *knew* which 2 of 34 variables were the gate. Finding *which* handful of variables matter in an unknown, larger model is exactly what Morris is for.

For the NS-3 and SUMO projects (per-run cost: seconds to minutes, input space: dozens to hundreds of parameters — topology, demand, protocol timers, seeds-as-inputs), the honest answer to "can we run the Two-Phase Strategy directly?" is no. Morris is the cheap yes/no filter that makes it yes.

## 2. What the Morris method is

Morris (1991), a.k.a. **Elementary Effects** screening:

1. Discretize each of the *k* inputs to *p* levels (typically p = 4–6, coded 0…p−1).
2. Build *r* randomized trajectories through the grid, each touching all k inputs (one input changes per step). With optimized (Campolongo) trajectory selection, ~r = 10–20 trajectories are enough.
3. For each input, compute the *elementary effect* at each of its perturbation points:

   EE_i^(j) = [ f(x + Δ·e_i) − f(x) ] / Δ,   Δ = p / (2(p−1))

4. Summarize per input:
   - **μ\*** = mean(|EE|) — overall influence (use this, not mean(EE): sign-changing effects would cancel out)
   - **σ** = std(EE) — interaction/nonlinearity signal; high σ/μ\* ⇒ the effect is not additive, expect strong Sobol-style interactions or regime switching

**Cost:** r(k+1) model runs (e.g., 20 × (k+1)). For k = 50: ~1,000 runs, independent of dimension in the exponent — this is the whole point.

**What it is not:** it gives no variance fractions (that's Sobol's job) and no decision rules (that's PRIM's job). It answers only: *which inputs are alive?*

## 3. Where it plugs in

```
Phase 0  MORRIS SCREEN        which inputs matter at all?        r(k+1) runs
            ↓ surviving inputs (typically 10–30% of k)
Phase 1  EXIT-GATE / CONFIRM  does a gate exist? where's the band?  bounded sims + Sobol
            ↓ band located
Phase 2  MINE THE SURPRISES   what criticals hide in the band?     PRIM + SP weighting + Sobol
```

Morris is deliberately *model-agnostic and band-agnostic*: it screens on the raw output (e.g., mean resilience, or critical-rate under the τ criterion) without assuming any structure. The Two-Phase Strategy then operates on the survivors.

Mapping to existing harness pieces:

| Existing piece | Role under Morris |
|---|---|
| `harness.py run` / adapter / config | unchanged — Morris is just another sweep design |
| `core/sobol.py` (Saltelli/Jansen, bootstrap CIs) | downstream of the screen; runs only on survivors |
| `exit_band_study.py` band-conditioning | unchanged; applied after screening |
| `core/analyzer.py` PRIM | unchanged; runs on survivors, in-band |
| bounded log-odds perturbation (`harness_config.bounded_*`) | reused as the input domain for the screen (levels ↔ grid points) |

### Implementation (v1, 2026-12-13)

- `harness.py screen --config <cfg> --trajectories 20 --levels 4` — generates Campolongo-optimized trajectories (or simple random trajectories first), runs the tool via the existing adapter, stores runs in the same SQLite schema tagged `sweep_type='morris'`.
- New `core/morris.py`: trajectory generation, EE computation, μ\*/σ with bootstrap CIs, ranking table.
- Reporter output mirrors `_print_sobol`: ranked table, plus a `screen_keep` list (μ\* above a fold-change-over-noise threshold) written into the DB and offered as the feature set for a follow-up `sobol` run.
- Decision rule: keep inputs whose μ\* CI excludes ~0, plus anything with σ/μ\* > ~1 (strong interaction → keep for Sobol even if μ\* is modest). Everything else is fixed at nominal for subsequent phases.

## 4. Validating it on net_local_02 first

Before trusting it on NS-3/SUMO, run Morris on net_local_02, where ground truth is known from the bounded campaigns:

**Result (2026-12-13, net_local_02, bounded log-odds, 20 trajectories x 35 points = 700 evals, ~10 min, sweep 1 in `db/morris_screen_net_local_02.db`):**

- Exits dominate: μ*(33) = 16.9, μ*(34) = 14.5 — far above everything else. OK
- Next: 11 (4.51), **26 (4.13)**, 10 (3.40), 3 (3.38), 13 (3.26) — mid-ladder and node 26, matching the Sobol/PRIM story. OK
- Node 26 ranks #4 overall, **above all near-exit siblings** (29 = 3.26, 31 = 2.93, 27 = 2.48). OK — consistent with the node-26 causal check.
- Honest failure mode: the "keep if μ* CI excludes 0" rule kept **all 34** inputs — every parameter moves resilience by ≥2 μ* under bounded log-odds perturbation, so a CI-based keep-rule screens out nothing on this network. On this model class Morris's value is the **ranking** (exits >> everything; 26 > siblings), not a hard cut. On genuinely sparse models (NS-3/SUMO with many inert knobs) the keep-rule should discriminate; if not, switch to a top-quantile or absolute μ* threshold.
- Verdict: Morris reproduces the known structure cheaply (700 evals, ~10 min). Validated as a ranking screen; the automatic keep-set is only useful on sparser input spaces. The original "expected" bullets above were the pre-run hypotheses; the result supersedes the 32-specific worry (node 32 ranks #19 with μ* = 2.67 — unremarkable, as it should be under bounded perturbation of everything).

## 5. Honest limitations

- **μ\* can misrank** non-monotone effects (use μ\*, not |mean(EE)|; Morris with p≥4 levels mitigates).
- **Correlated inputs break independence assumptions** — fine for the bounded log-odds design here, a problem for, e.g., derived SUMO demand profiles; then you need correlated-input variants or screening on residuals.
- **μ\* ≠ variance share.** A screened-in input can still have ~0 variance share inside the band (cf. node 26's history); the screen is necessary, not sufficient — that's what Phase 1/2 are for.
- **Rare-event outputs are hard to screen.** If criticals are vanishingly rare globally, μ\* computed on raw resilience is dominated by the gate; consider screening on a shaped output (e.g., logit of P(critical) estimate from many walkers, or on mean resilience) and/or importance sampling. In-band screening (after a cheap gate check) is the fallback.
- Morris measures *average* behavior; the Phase-2 question ("which low-potential inputs carry criticals") still requires SP-weighted PRIM on the survivors — screening does not replace it.

## 6. What ms_harness would contribute once this exists

- A **validated, documented screening front-end** (Morris → keep-set) as a first-class harness command (`harness.py screen`), same CLI/config discipline as `harness.py sobol`.
- The **end-to-end story**: screen (Morris) → gate/band (Phase 1) → attribute (Sobol) → explain (PRIM/SP) — a complete, reproducible critical-scenario pipeline that survives contact with expensive simulators, which is precisely the gap between the current Bayesian-net demos and the NS-3/SUMO research program.
- A reusable **validation harness for screens**: net_local_02 as a known-ground-truth benchmark before touching real infrastructure models.

## References

- Morris, M.D. (1991). Factorial sampling plans for preliminary computational experiments. *Technometrics* 33(2).
- Campolongo, F., Cariboni, J., Saltelli, A. (2007). An effective screening design for sensitivity analysis of large models. *Environmental Modelling & Software* 22(10).
- Saltelli, A. et al. — *Global Sensitivity Analysis: The Primer* (2008), ch. 3–4 (Morris, and Morris→Sobol workflow).
- Companion docs: `TWO_PHASE_STRATEGY.md` (Phases 1–2), `EXIT_BAND_STUDY.md` (band identification), `case_study_sme_context_bayes_sampler.md`.
