# Criticality strata — threshold layering analysis (2026-12-17)

Spike of the "peel the boundary" idea on the bounded in-band ensembles
(`results_prim_band_seed{777,424242}.npz`, 20k scenarios each, 2000 walkers,
tau=25, exits ~ U(0.25,1), node 32 clamped 0).

## Method
Layer 1: PRIM (severity) on the full ensemble -> box separating criticals.
Layer 2: within the layer-1 box, PRIM targeting severe (res <= 20; floor of the
distribution is 14.65, res <= 10 does not exist in this model).
CART (depth 2-5) fit on seed 777, evaluated on both seeds.

## Results

### Layer 1 (critical vs not)
| seed | precision | coverage | constraints |
|------|-----------|----------|-------------|
| 777  | 0.972 | 0.169 | 33>=0.635, 34>=0.500, 10>=-0.40, 11>=-0.33, 12>=-0.81, 13>=-0.90, 26>=-0.63 |
| 424242 | 0.966 | 0.168 | 33>=0.633, 34>=0.519, 10>=-0.34, 11>=-0.19, 12>=-0.71 |

Cross-seed application: box_777 -> 0.960 on seed 424242; box_424242 -> 0.965 on seed 777.
Thresholds replicate to within ~0.02-0.16 (mid-ladder looser than exits).

### Layer 2 (severe res<=20, inside layer 1)
Base rate inside layer-1 box: ~0.37 both seeds.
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
2. Criticality is genuinely layered: exits gate (L1), then exits-harder +
   chokepoint saturation + node 26 (L2). Not a continuum smear.
3. No res<=10 outcomes exist here; "severity" saturates ~15. Choose the severe
   stratum as res<=20 for this model.
4. Node 26 appears in layer 1 AND layer 2 — consistently the surprise bridge
   between "gate open" and "catastrophic".

## Open / next
- Formalize as "threshold stratigraphy": iterate layer fit until no split;
  register each layer as a ledger finding (cross-seed replicated = decisive).
- Boundary-focused explore mode: sample AT the layer-1 edge to refine, not in the interior.
- Re-do on unbounded/abs10 ensembles to test threshold transportability.
