# Layer-boundary atlas (`harness.py layer-atlas`)

One boundary per *layer*, each fit **inside the uncertainty left by the layers
before it**. Answers: "given everything upstream cannot decide, what does this
layer contribute, and what does its boundary look like?"

This is deliberately different from `harness.py boundary` (one global fit) and
from `scripts/layer_value.py` (adds layers cumulatively over the *full* data to
scree-plot marginal value). Read them together:

- boundary  → "what does the whole system's criticality boundary look like?"
- layer-value scree → "how many layers does the data support?"
- layer atlas → "what does each layer decide, and where?"

## Method

1. Resolve an **ordered** layer list (see below) — e.g. exits → near_exit →
   mid_ladder → chokepoint → entries for net_local_02.
2. Fit layer 1 on **all** scenarios (OOF predictions, stratified CV).
3. Define the layer-1 *yellow zone*: OOF P(critical) ∈ [lo, hi] (default 0.35–0.65).
4. Fit layer 2 only on the yellow-zone scenarios; recompute the zone from layer 2's
   OOF probabilities; repeat. Stop when the zone is too small to fit
   (< 60 scenarios or < 10 criticals), recording what was truncated.
5. Output: per-layer table (OOF metrics, uncertain share, top-2 inputs by
   permutation importance), an optional figure (one panel per layer, boundary
   on the layer's top-2 inputs, or a P(critical) curve for a one-input layer),
   and rows in the `atlas_layers` table.

OOF predictions are used throughout, so no layer sees its own leakage.

Inputs listed in `analysis.binary_inputs` are fitted as 0/1 switches; see
"On/off inputs" in `docs/BOUNDARY.md`.

## Usage

```bash
.venv/bin/python harness.py layer-atlas --config <config.json> --db <db>
```

Options: `--lhs-only` (first sweep only), `--band LO HI`, `--figure PATH`
(default `<db>.atlas.png`), `--no-figure`, `--no-save`, `--cumulative` / `--separate`.

Layers are resolved in this order:

1. `boundary_atlas.layers` in the config — explicit and recommended:
   ```json
   "boundary_atlas": {
     "layers": [
       {"name": "exits",      "inputs": ["33", "34"]},
       {"name": "near_exit",  "inputs": ["23","24","25","26","27","28","29","30","31"]},
       {"name": "mid_ladder", "inputs": ["14","15","16","17","18","19","20","21","22"]},
       {"name": "chokepoint", "inputs": ["10","11","12","13"]},
       {"name": "entries",    "inputs": ["1","2","3","4","5","6","7","8","9","32"]}
     ]
   }
   ```
2. Else auto from the network's topological depth (sinks first) — layer names
   are `depth-dN`, which is only as interpretable as your network.

## Resampling the uncertainty zone (`atlas-resample`)

Once the atlas has found the residual uncertainty zone, `harness.py atlas-resample`
pulls *new* scenarios from that zone instead of sampling blindly. It refits the
atlas (LHS-only by default), picks a target layer — the deepest fitted layer
unless `--target` says otherwise — anchors new points to real runs that remain
uncertain through that layer, jitters them within input ranges, and keeps only
candidates every layer up to the target still scores inside the band.

```bash
.venv/bin/python harness.py atlas-resample --config <config.json> --db <db> \
  --n 400 --lhs-only --target last --seed 1            # dry run
.venv/bin/python harness.py atlas-resample --config <config.json> --db <db> \
  --n 400 --lhs-only --target last --seed 1 --execute  # create atlas_targeted sweep
```

Options: `--lhs-only/--all-sweeps`, `--band LO HI`, `--cumulative/--separate`,
`--target last|<layer-number>|<layer-name>`, `--seed` (scenario sampling), `--fit-seed` (atlas CV/model seed), `--perturb` (anchor jitter as a
fraction of each input's range), `--max-attempts`, `--execute`, `--workers`,
`--timeout`. Without `--execute` it only prints the plan.

This is a **biased targeted sweep** by design: it is for fleshing out the finer
critical-boundary region found by the unbiased baseline, not for replacing it.
The generated sweep is stored with type `atlas_targeted` and notes containing
the sampling plan; compare it against the LHS baseline (`--lhs-only` elsewhere),
never by pooling it into the baseline numbers.

## Cumulative layers

By default each layer sees only its own inputs. An input that matters only in
combination with an earlier layer (a closure that hurts only when demand is
high, say) can then look like it does nothing. With `--cumulative`, or
`"cumulative": true` in `boundary_atlas`, each layer also gets every earlier
layer's inputs. It is still fitted only on the runs those layers left uncertain.

- **Separate** asks what a layer can decide on its own.
- **Cumulative** asks what can be decided once a layer is added to what came
  before. A good AUC there is not proof that the new layer did the work: the
  earlier inputs can contribute too. Check the importances, and compare with a
  separate run.
- Layer 1 is the same in both. Later layers can be fitted on different runs, so
  do not compare their AUCs directly.
- Each figure panel shows the layer's own strongest input against the strongest
  other input. Saved rows have `"cumulative": true` in `metrics_json`.
- More inputs on few runs overfit more easily; be careful when `n` is small.

## net_local_02 reference run

100k-scenario in-band ensemble (exits ∈ [0.25, 1.0], node 32 clamped,
resilience ≤ 25 = critical), explicit layers as above:

```
L1 exits       n=100,000 pos=50.3% | AUC 0.765 | bal-acc 0.697 | uncertain 41% | top: 33, 34
L2 near_exit   n= 40,650 pos=51.6% | AUC 0.661 | bal-acc 0.617 | uncertain 66% | top: 26, 27
L3 mid_ladder  n= 26,945 pos=51.8% | AUC 0.533 | bal-acc 0.522 | uncertain 100% | top: 18, 21
L4 chokepoint  n= 26,914 pos=51.8% | AUC 0.886 | bal-acc 0.798 | uncertain 19% | top: 10, 11
L5 entries     n=  5,148 pos=52.0% | AUC 0.664 | bal-acc 0.613 | uncertain 57% | top: 3, 4
```

Reading: exits qualify scenarios, near-exit (node 26) refines, mid-ladder is
dead even in its native habitat (AUC ≈ 0.53, nothing leaves the yellow zone),
and the chokepoint resolves nearly everything that remains. Do not average
these AUCs; each conditions on a different, shrinking population.

## Caveats

- Zones are chosen by the model's own OOF uncertainty — bands and base rates
  shift with the band choice; report the band with any numbers.
- AUCs are not comparable across layers (different conditioned populations);
  compare *within* a layer across seeds/configs.
- Uncertainty at late layers (small n) is dominated by sampling noise.
- Null/mid layers (mid_ladder) are a real finding, not a failure — the atlas
  exists to distinguish "layer adds nothing" from "layer never got a chance".
