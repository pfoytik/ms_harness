# Threshold Ladder — recursive threshold analysis of criticality (2026-12-17)

Spike of the "threshold ladder" idea on the bounded in-band ensembles
(`results_prim_band_seed{777,424242}.npz`, 20k scenarios each, 2000 walkers,
tau=25, exits ~ U(0.25,1), node 32 clamped 0).

## Method
Rung 1: PRIM (severity) on the full ensemble -> box separating criticals.
Rung 2: within the rung 1 box, PRIM targeting severe (res <= 20; floor of the
distribution is 14.65, res <= 10 does not exist in this model).
CART (depth 2-5) fit on seed 777, evaluated on both seeds.

## Results

### Rung 1 (critical vs not)
| seed | precision | coverage | constraints |
|------|-----------|----------|-------------|
| 777  | 0.972 | 0.169 | 33>=0.635, 34>=0.500, 10>=-0.40, 11>=-0.33, 12>=-0.81, 13>=-0.90, 26>=-0.63 |
| 424242 | 0.966 | 0.168 | 33>=0.633, 34>=0.519, 10>=-0.34, 11>=-0.19, 12>=-0.71 |

Cross-seed application: box_777 -> 0.960 on seed 424242; box_424242 -> 0.965 on seed 777.
Thresholds replicate to within ~0.02-0.16 (mid-ladder looser than exits).

### Rung 2 (severe res<=20, inside rung 1)
Base rate inside rung 1 box: ~0.37 both seeds.
- seed 777:   n=85 box; P(res<=20) = **0.988**. Constraints: 33>=0.74, 34>=0.65,
  10>=0.15, 11>=0.16, 26>=-0.33, 27>=-0.49 (+ supporting 5/9/12/20/21/30 upper bounds)
- seed 424242: n=85 box; P(res<=20) = **0.976**. Constraints: 33>=0.67, 34>=0.76,
  10>=0.17, 11>=0.24, 26>=-0.27, 27>=-0.23 (+ 14/16/25/31 supporting)

Both seeds independently find: exits pushed higher + chokepoint 10/11 actually
*elevated* (not just above their low floors) + node 26 back in. Same 85-scenario core.

### CART (critical vs not)
depth=3 rules (test acc 0.728 seed-agnostic vs 0.600 majority floor):
  if 33 <= 0.63 and 34 <= 0.61 -> not critical
  elif 33 <= 0.63 and 34 > 0.61: critical iff 11 > 0.02
  elif 33 > 0.63: critical iff 10 > -0.19 (or 11 > -0.48)
depth=5: 0.771 train / 0.761 test — modestly better, still honest split.

## Read
1. The boundary is real, sharp, and replicates across seeds and methods
   (PRIM and CART agree on the 33/34 gate values to ~0.02).
2. Criticality is genuinely runged: exits gate (L1), then exits-harder +
   chokepoint saturation + node 26 (L2). Not a continuum smear.
3. No res<=10 outcomes exist here; "severity" saturates ~15. Choose the severe
   stratum as res<=20 for this model.
4. Node 26 appears in rung 1 AND rung 2 — consistently the surprise bridge
   between "gate open" and "catastrophic".

## Boundary sampling (implemented 2026-12-17)
`harness.py explore --boundary '{"33": 0.63, "34": 0.61, "10": -0.19}' --boundary-band 0.08`

Confines the named parameters to t +/- band (clipped to range) and samples all
others freely — concentrates runs exactly on the rung-1 cliff edge, where label
noise and threshold error live. Use it to refine rung thresholds rather than
fill the interior. Implemented in planner.boundary_sweep (LHS over per-dim
bounds); boundary sweeps are recorded as sweep_type='boundary'. Note: thresholds
are in bounded-log-odds units; the unbounded local config clips/mis-scales them
(visible as the band silently widening to the full range there).

## Ledger outcome (2026-12-17, db/threshold_ladder.db)
Registered via core/ladder.py (kind=threshold_ladder_rung; one finding per rung,
full per-plank math in evidence; checks carry the falsification):

- **Rung 1 — CONFIRMED** (`finding_id=1`). replicate (0.960/0.965 both directions) + ablate pass.
- **Rung 2 (per-seed fits) — REFUTED** (`finding_id=2`). Cross-seed precision 0.879/0.800 —
  the per-seed boxes leaned on seed-specific planks (5/9/12/20/21/30 vs 14/16/25/31);
  shared core was only 10/11/26/27/33/34. A real warning about how fast PRIM can overfit
  inside a small conditional. Kept in the ledger as the honest failed attempt.
- **Rung 2 (pooled refit) — CONFIRMED** (`finding_id=3`). Pooled 40k fit, parent=pooled
  rung-1 box. Honest status after repair: fresh-seed (31337, n=20k) precision 0.933
  (n=30 in box, base rate 0.375); 5-fold OOF CV mean 0.947 (min 0.909); in-sample check
  demoted to non-decisive. NOTE: adaptive refit — evidence is strong but this is the
  model whose failure mode we just watched. `validate_on_fresh_seed()` re-runs the
  decisive test on any new seed.
- Rung 1 also replicates on fresh seed 31337: 95.9% precision (n=2089).

Check bookkeeping: each rung carries `replicate` (decisive) + `ablate` (decisive,
immutable "weakest plank keeps >=0.80 precision" rule) + optional non-decisive
informational checks. DB not committed (regenerate: `python -c "from core.ladder import register_ladder, register_rung2_pooled"` + fresh-seed validation).

## Open / next
- Transportability: re-fit ladder on abs10/unbounded ensembles.
- Rung-3 probe: inside rung-2 severe box, is there a further split at all?
- AI-chosen boundary selection (agent picks which boundary to probe next).
- Regenerate db/threshold_ladder.db via register_ladder + fresh-seed validation in CI-style check.
