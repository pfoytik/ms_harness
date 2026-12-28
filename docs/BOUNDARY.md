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
2. Fits a classifier — **HistGradientBoosting** by default; `--model rf` for a
   class-weighted RandomForest — and reports
   - stratified cross-validated ROC AUC, PR AUC, balanced accuracy, Brier, and
     the majority-class baseline (so 90% "accuracy" on a 90/10 problem can't
     fool anyone),
   - **permutation importances** (roc_auc scoring, 20 repeats — not
     impurity-based importances, which favor high-cardinality inputs),
   - the **uncertainty band**: the fraction of scenarios whose out-of-fold
     predicted probability lands in [0.35, 0.65] — the region where small input
     changes flip the outcome (the 50/50 zone analogue from classification
     boundary fitting). Note the band *share* is model-dependent: a sharper
     boosted model concentrates probabilities near 0/1 and reports a narrower
     band than a forest with broader probabilities.

   On the 1000-scenario demo campaign (4×5 repeated stratified CV): HistGB
   0.976 AUC / 0.964 PR / 0.059 Brier vs RandomForest 0.966 / 0.946 / 0.118
   (LHS-only: 0.956 / 0.932 / 0.075 vs 0.951 / 0.938 / 0.141). An ExtraTrees
   variant was benchmarked and dropped — its permutation importances collapsed
   to ~0 on this data, making the ranking meaningless.
3. Fits a **logistic boundary with pairwise interaction terms** on the dominant
   inputs (smallest set reaching 85% cumulative permutation importance, capped at 6) and
   reports signed, standardized coefficients — e.g. `+1.3 response_curve`,
   `-0.6 curve × demand` — an interpretable equation for the boundary, not
   just a ranking.
4. Persists everything to the `boundary_models` table (fit parameters, τ and
   its source, metrics, importances, coefficients) so the boundary is part of
   the campaign record, and prints a human-readable summary.

## When it runs

- **Automatically** at the end of `harness.py run` (opt out with `--no-boundary`).
  Failures never abort a campaign; you get a one-line warning instead. The
  auto-run also writes a decision-surface figure (top importance input pairs,
  predicted P(critical) filled contour, 0.5 contour in black) next to the DB as
  `<db-stem>.boundary.png`; if matplotlib is missing or rendering fails you get
  a one-line warning instead of a broken campaign.
- **Standalone**: `harness.py boundary --config CFG --db DB [--lhs-only] [--model rf|hist_gb] [--figure out.png]`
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
  scope: all sweeps  |  model: hist_gb  [includes targeted sweeps; pass --lhs-only for the unbiased view]
  classifier (CV k=5): AUC 0.966 | PR-AUC 0.945 | bal-acc 0.904 | Brier 0.073 | majority baseline 0.626
  uncertainty band [0.35,0.65]: 6.9% of scenarios (out-of-fold)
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

## On/off inputs

Some inputs are really switches: the adapter samples a number but only acts on
whether it is above a threshold. List them in the config so the boundary and
the layer atlas see 0/1 instead of the raw number:

```json
"analysis": {
  "binary_inputs": {"valve_closed": 0.5, "pump_off": 0.75}
}
```

Each entry is `input id: threshold`; the input counts as on when its value is
**greater than** the threshold, so use the same threshold as the adapter.
Without this, the classifier can fit noise in the variation within each state,
which means nothing to the simulator. Converted inputs are named in the output,
and figures spread their points slightly so overlapping runs stay visible.

- Leave out inputs whose size matters, even if they can be 0. Converting them
  throws that information away.
- Only two states are supported. An input with three or more states (open,
  reduced, closed) loses a distinction whichever threshold is used.
- PRIM, Morris and Sobol still use the sampled values.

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
τ and its source, n, base rate, model name, cross-validated metrics (JSON),
permutation importances, LR coefficients (JSON), parameter order, and config
flags (`lhs_only`, seed, `model`). The auto-run additionally writes a
`<db-stem>.boundary.png` figure next to the database (standalone
`boundary --figure path.png` lets you choose the location).

## Layer-value diagnostic (`scripts/layer_value.py`)

Answers "how many boundary layers does this model support, and which strata
earn one?" — a selection criterion to replace fixing a layer count a priori.
For each stratum (set of inputs, added cumulatively in the order given), it
fits a HistGradientBoosting classifier with 5-fold out-of-fold prediction and
reports held-out log-loss / AUC / PR-AUC / balanced accuracy / Brier and the
**residual uncertain mass**: the share of OOF predictions inside [0.35, 0.65],
the model-disagreement band used elsewhere in the harness. Add layers until
the deltas go flat; the scree (`--figure`) shows the elbow.

```
.venv/bin/python scripts/layer_value.py --db /path/to.db [--cv-seed 7] \
    [--strata layers.json] [--out-json out.json] [--figure scree.png] [--greedy]
```

Strata come from `--strata` (inline JSON or a file) or default to the
net_local_02 preset `exits=33/34, near_exit=23–31, mid_ladder=14–22,
chokepoint=10–13, entries=1–9/32`. Note: node 32 is often clamped in the
bounded in-band ensemble and is then absent from the DB (the script drops it
with a note). `--threshold`/`--comparison` default to
`overall_system_resilience <= 25`; pass the run's actual tau/direction
otherwise. This is a diagnostic — not wired into `harness.py`, and it does not
re-simulate anything.

**net_local_02, 100k in-band ensemble** (exits ∈ [0.25, 1.0], node 32 = 0;
critical = resilience ≤ 25). OOF AUC by layer added:

| layer added        | AUC   | uncertain mass |
|--------------------|-------|----------------|
| exits              | 0.760 | 0.353 |
| + near_exit (23–31)| 0.796 | 0.289 |
| + mid_ladder (14–22)| 0.798 | 0.289 |
| + chokepoint (10–13)| 0.951 | 0.137 |
| + entries (1–9)    | 0.962 | 0.140 |

Repeats within ±0.001 AUC across fold seeds (cv-seed 7) and across
independent seed halves (777+555+31337 AUC 0.760→0.961; 424242+888 AUC
0.759→0.961; uncertain mass 0.35→0.14 both). Greedy ordering picks
chokepoint first, then exits, then near_exit.

Reading: **two decision layers** (exits as gate, chokepoint 10–13 as the
resolver) carry essentially the whole boundary; near_exit is a minor third;
**mid_ladder and entries add nothing** once upstream layers are included. A
fixed N-layer count (e.g. 4) is not supported by this ensemble — use the
scree, not a convention.

Caveats: single CV design (replicate with `--cv-seed` and/or an independent
ensemble before publishing layer counts); deltas below ~0.01 AUC are ties;
the residual-uncertainty metric is model-class specific; strata boundaries
are a choice, not a given — sensitivity to the grouping should be checked
when reusing on other networks.

## Layer-boundary atlas

See [LAYER_ATLAS.md](LAYER_ATLAS.md) for the conditioned, per-layer boundary
variant (`harness.py layer-atlas`), which fits each layer inside the
uncertainty zone left by prior layers and renders one boundary panel per
layer. Complement, not replacement, for the global boundary above.
