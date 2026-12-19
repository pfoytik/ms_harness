# Problem space: exhaustive exploration vs. sampled scenario discovery

**Status:** project-specific (Hampton Roads evacuation, `tools/hr_evac/`). Lives on
branch `hr-evac-adapter-and-resume`. Do not cherry-pick to generic `main`; see
`merge_decisions.md`. Numbers measured 2026-12-19.

How big is the input space the hr_evac campaign explores, what would it cost to
run all of it, and what does the screen + PRIM discovery approach buy instead?

## The inputs

11 inputs, all applied to one fixed base scenario (ES-22; baseline clearance 24.25 h).
See `tools/hr_evac/README.md` for exact semantics.

| Input | Kind | Range |
|---|---|---|
| `response_hours` | discrete (whole hours) | 2–24 h, so 23 values |
| `demand_scale` | continuous | 0.8–1.2× |
| `background_mult` | continuous | 0.5–1.5× |
| 8 closure toggles | binary (open/closed from hour 0) | HRBT_NB, MMMBT_NB, DowntownTunnel_WB, JRB, I64_WB_Williamsburg, US58_WB_Suffolk, US460_WB, US17_NB_Gloucester |

## How big is the space?

It depends on how you count, because two inputs are continuous.

| Way of counting | Combinations |
|---|---|
| Closure patterns alone (8 binary toggles) | 2⁸ = **256** |
| Closure patterns × response curves (23 whole-hour values) | 256 × 23 = **5,888** |
| Morris 4-level grid as numbers (4¹¹) | 4,194,304 |
| Morris 4-level grid as **distinct simulations** (closures collapse to open/closed: 2⁸ × 4³) | 256 × 64 = **16,384** |
| Everything (demand and background are continuous) | infinite |

On the 4-level grid (0, ⅓, ⅔, 1), the toggle values 0 and ⅓ are both "open" and ⅔ and 1
are both "closed" at the screen's 0.5 threshold. So the 4.2 M grid points reduce to 16,384
distinct runs.

## What running all of it would cost

### Run-time basis

- Every run spends about **42 min** on path setup (520k A* paths). That cost is the same for
  every scenario and isn't shared between runs.
- Wall time is about **70–73 min per run** at 16 concurrent, essentially independent of the
  inputs. ES-22 runs with all crossings closed (42 h clearance) took the same time as the
  24 h baseline.
- Runs finish in near-synchronous **waves**, so throughput is about 16 runs per 72 min.
- 24 concurrent is the estimated ceiling on this server (2× Xeon Gold 6248, 80 threads,
  187 GB; RAM-bound at about 4–5 GB per engine). It is untested on this fleet, so the
  24-wide figures assume each run doesn't slow down much.
- Scenarios that never clear run until the engine's 120 h simulation limit. On the heavier
  ES-52 that took 3.5–4 h; for ES-22 it's rare but would lengthen a wave.

| Set | Runs | At 16 concurrent | At 24 concurrent (est.) |
|---|---|---|---|
| All closure patterns at baseline curve/demand/background | 256 | ≈ 19 h | ≈ 13 h |
| Closure patterns × 23 curves | 5,888 | ≈ 18 days | ≈ 12–13 days |
| Full Morris grid (distinct runs) | 16,384 | ≈ 51 days | ≈ 34 days |

## What sampled discovery costs

| Stage | Runs | Time at 16 concurrent |
|---|---|---|
| Morris screen (10 trajectories × 12) | 120 | ≈ 9.5–10 h (8 waves) |
| Discovery campaign (LHS + 2 targeted sweeps, e.g. 64 + 48 + 48) | ≈ 160–170 | ≈ 12 h, plus AI-reply time |
| **Total** | **≈ 290** | **≈ 1 day** |

That's about **5% of the 5,888** closure × curve combinations, and an even smaller
share once demand and background, which are continuous, are counted. The screen alone
covers about 0.7% of the 16,384-run grid.

### How the campaign sweeps work

The Morris screen involves no AI. It only ranks inputs before the campaign. The
campaign (`harness.py run`, `--sweeps 3`, manual-AI mode) narrows the input ranges
twice:

| Sweep | Runs | How inputs are drawn | Z objective (`lambda_schedule`) |
|---|---|---|---|
| 1 | 64 (`initial_n`) | Latin hypercube over all 11 inputs at full range | λ = (1.0, 0.0): severity only, which finds the whole critical region |
| 2 | 48 | Targeted inside the box proposed after sweep 1 | λ = (0.5, 1.0): severity and surprise balanced |
| 3 | 48 | Targeted inside the box proposed after sweep 2 | λ = (0.25, 1.5): surprise emphasized inside the critical region |

Follow-up sizes come from `followup_budget()`: `int(sweep_budget × followup_fraction)`
= int(160 × 0.3) = 48.

After each sweep:

1. **Analyze.** PRIM fits a box: bounds on a few inputs that contain the critical
   scenarios. From sweep 2 on, the fit uses all campaign data so far
   (`use_all_data`), not only the latest sweep.
2. **Ask the AI.** Two manual-AI requests go out: an interpretation of the
   findings, then a proposal for the next sweep, given as `focus_parameters` with
   lower/upper bounds. The proposal can tighten, loosen or drop PRIM's bounds, and
   it replaces PRIM's box when present. After the final sweep only the
   interpretation is requested. That's **5 requests per 3-sweep campaign**, and the
   campaign blocks on each one.
3. **Draw the next sweep.** Boxed inputs are drawn uniformly within the proposed
   bounds. Inputs not in the box still span their **full range**, so they keep being
   explored.

The box decision is saved in the sweep notes (`campaign.next_box`), so
`run --resume` continues from that point without asking again.

**The sweep count is fixed. Reaching it doesn't mean the campaign has converged.**
The harness doesn't check whether the box has stabilized. That's judged after
sweep 3 (see "How to tell the campaign has converged" below). If it hasn't,
extend with more 48-run targeted sweeps. The Morris ranking feeds into the
proposals: if only 3–4 inputs matter, the boxes concentrate on those, which is
what makes 48-run sweeps dense enough to locate the boundaries.

## Why sampling can converge with so few runs

1. **The question is coarse.** Discovery doesn't need clearance time for every
   combination, only where the critical region lies. PRIM describes it as a box, a few
   bounds on a few inputs. Locating a few boundaries takes far fewer runs than mapping
   every point.
2. **The effective dimension is likely small.** If the screen shows only 3–4 of the 11
   inputs drive clearance, the space that matters collapses. Four binary closures × 23
   curves is 368 combinations, which targeted sweeps can sample densely.
3. **Sampling is adaptive.** Each targeted sweep concentrates where the previous one
   found critical or surprising scenarios. Exhaustive enumeration spends most of its runs
   in the large, uninteresting regions.
4. **The screen pays for itself.** Morris (r × (k+1) = 120 runs) ranks the inputs and
   flags interactions (σ/μ*) before the campaign spends its budget.

## What sampling gives up

- **No guarantee of finding a rare, isolated critical combination.** For example, a
  specific 3-closure set that's critical when none of its pairs is. If it sits outside
  the regions sampled densely, the campaign can miss it; enumeration can't.
- **Its answers are statistical.** PRIM gives box coverage and density with uncertainty,
  not an exact count of how many combinations are critical.
- **Results are conditional on ES-22.** Other base scenarios (heavier zones, inland
  variants) have different bottlenecks; the closure batch showed that the effect of a
  closure depends heavily on the scenario.

## How to tell the campaign has converged

- The PRIM box stops moving between sweeps: the same inputs constrained, with similar
  bounds.
- New sweeps stop producing critical scenarios outside the current box.
- Box coverage and density are stable from one sweep to the next.

If sweep 3's box still differs a lot from sweep 2's, extend the campaign:
`harness.py run --resume --sweeps 4 …` (or `tools/hr_evac/launch.sh run-resume` after
raising `--sweeps`).

## Exhaustive option, if needed

The 256 closure patterns at baseline curve, demand and background take about
**13–19 h**, one overnight batch. That gives an exact, complete map of every closure
combination and its interactions on ES-22. It isn't required for the discovery question,
but it's the cheap way to rule out the "rare isolated combination" risk for closures
specifically, or to validate the campaign's PRIM box against ground truth.

## Bottom line

Screen + discovery should answer the main question (which inputs and combinations make
evacuation critical) for about 290 runs and about a day of compute, around 5% of the
cost of enumerating closures × curves. The residual risk is rare, isolated combinations,
which a targeted exhaustive check of the 256 closure patterns can cover overnight if it
matters.
