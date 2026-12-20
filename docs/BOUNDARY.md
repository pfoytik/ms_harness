# Decision-boundary discovery (`harness.py boundary`)

Most criticality analysis in the harness asks *"which inputs matter?"* (Sobol,
Morris) or *"where is the surprising critical region?"* (PRIM). The boundary
analyzer answers the complementary question: **where, in input space, does a
scenario cross from non-critical to critical?**

It is model- and simulator-agnostic — anything the harness drives works, from
the Bayesian-network tester to NS-3/SUMO traffic to an evacuation engine —
because it only needs stored `(inputs, metric)` rows.

## What it does

1. Freezes the criticality line exactly the way every other analyzer does
   (`core/criticality.py`): `objective.critical_threshold`, else the quantile
   (`objective.critical_threshold_quantile`, default 0.5) **of the first LHS
   sweep**, else the analyzed data. The boundary is always drawn against the
   same τ as PRIM and the Sobol indices, so results are mutually consistent.
2. Fits a **class-weighted random forest** and reports
   - stratified cross-validated ROC AUC, PR AUC, balanced accuracy, Brier, and
     the majority-class baseline (so 90% "accuracy" on a 90/10 problem can't
     fool anyone),
   - RF feature importances,
   - the **uncertainty band**: the fraction of scenarios whose out-of-fold
     predicted probability lands in [0.35, 0.65] — the region where small input
     changes flip the outcome (the 50/50 zone analogue from classification
     boundary fitting).
3. Fits a **logistic boundary with pairwise interaction terms** on the dominant
   inputs (smallest set reaching 85% cumulative RF importance, capped at 6) and
   reports signed, standardized coefficients — e.g. `+1.3 response_curve`,
   `-0.6 curve × demand` — an interpretable equation for the boundary, not
   just a ranking.
4. Persists everything to the `boundary_models` table (fit parameters, τ and
   its source, metrics, importances, coefficients) so the boundary is part of
   the campaign record, and prints a human-readable summary.

## When it runs

- **Automatically** at the end of `harness.py run` (opt out with `--no-boundary`).
  Failures never abort a campaign; you get a one-line warning instead.
- **Standalone**: `harness.py boundary --config CFG --db DB [--lhs-only] [--figure out.png]`
- `--lhs-only` fits on the initial LHS sweep only. The default uses *all*
  stored scenarios, which in a targeted campaign oversamples criticals —
  importances are then descriptive of the sampled envelope, not of input-space
  prevalence. Use `--lhs-only` for the unbiased view, especially when comparing
  across campaigns.

Matplotlib is optional (`pip install matplotlib`) and only needed for
`--figure`, which renders the top input pairs with the fitted p=0.5 contour.

## Reading the output

```
Boundary fit on 1000 scenarios (374 critical, base rate 37.4%, tau=73.8 via q0.5 of initial LHS sweep 1)
  random forest (CV k=5): AUC 0.960 | PR-AUC 0.934 | bal-acc 0.882 | Brier 0.119 | majority baseline 0.626
  uncertainty band [0.35,0.65]: 38.6% of scenarios (out-of-fold)
  logistic boundary (active: 33, 34, 10, 11, 12, 32; mains + pairwise, AUC 0.983):
    +4.681  33 ...
```

- **AUC ≫ baseline, Brier low** → a discoverable boundary exists in the data.
- **Large uncertainty band** → the boundary region is wide: many scenarios are
  "could go either way" — expect run-to-run flapping there, and treat borderline
  criticals (within noise of τ) with suspicion.
- **Coefficient signs** tell you the direction of each main effect on the
  log-odds of criticality; **negative interactions** are cases where one input
  dampens the effect of another.

## Honest limitations

- **Correlational, not causal.** The boundary describes the sampled input→output
  mapping; it is not proof that an input *drives* criticality. Use it to aim
  follow-ups (ladder-style factorial designs, targeted PRIM), not as a verdict.
- **Class imbalance.** With few criticals (<~20), CV metrics are high-variance;
  with <5, the fit is refused outright. Report per-class recall, not accuracy.
- **τ sensitivity.** A boundary fitted at τ₁ tells you little about τ₂. The
  model is cheap to refit — re-run with a different `critical_threshold` rather
  than extrapolate. Re-grading stored runs is always free (see
  `docs/THRESHOLD_LADDER.md`).
- **Targeted-sweep bias.** See `--lhs-only` above.
- **Noise.** If the simulator jitters ±δ near τ, treat both labels and the
  band's edges as soft; the band share partly reflects that jitter.

## Storage

`boundary_models` table: one row per fit — scope (`all sweeps` / `lhs sweep N`),
τ and its source, n, base rate, RF/LR cross-validated metrics (JSON), RF
importances, LR coefficients (JSON), parameter order, and config flags
(`lhs_only`, seed).
