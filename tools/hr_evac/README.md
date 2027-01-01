# hr_evac adapter — Hampton Roads evacuation simulation

**Status:** project-specific (do NOT merge to generic `main`). Lives on branch
`hr-evac-adapter-and-resume`. Validated 2026-12-19: the smoke run
reproduced the ES-22 baseline exactly.

**No results here.** This repository is public. Clearance times, baselines and campaign
findings stay in git-ignored local configs (`*.local.json`) and local notes.

## What it is

Thin adapter between ms_harness and the RTE-PM evacuation simulation engine
(.NET, `EvacuationSimulationEngine`). Mesoscopic model of Hampton Roads, VA:
~2,200 TAZs, ~13k links, hourly departure schedules assigned to A* paths,
hourly zone sampling, scenario ends when every zone is empty or the simulated
clock hits the limit.

One base scenario (`ES-22`) is perturbed. It is not a general "all Hampton Roads
scenarios" driver — it is one calibrated baseline with knobs turned.

## Inputs (11)

| input | range | nominal | meaning |
|---|---|---|---|
| `response_hours` | 2–24 (int) | 8 | Logistic departure-curve duration. 8 = original calibrated 8-h curve (scaled by demand_scale); other values re-derive a logistic curve preserving each TAZ's total |
| `demand_scale` | 0.8–1.2 | 1.0 | Multiplier on total evacuating vehicles per TAZ (participation/shadow-evac uncertainty). Scales `TAZ_Demand` and `Group_Demand` in `scenario.xml` **and** each TAZ's departures together — see sharp edge 6 |
| `background_mult` | 0.5–1.5 | 1.0 | Multiplier on background-traffic proportions, clipped to [0, 1] |
| 8 closure toggles | [0, 1] | threshold | Closed iff value > closure_threshold (0.75 default; 0.5 in the screen config so closures get real screening coverage) |

Closures: HRBT_NB, MMMBT_NB, DowntownTunnel_WB, JRB, I64_WB_Williamsburg,
US58_WB_Suffolk, US460_WB, US17_NB_Gloucester. `JRB` is derived as
`AllCrossings − (HRBT ∪ MMMBT ∪ DowntownTunnel)` from closures.json — if that
file's structure changes, re-check this derivation (first thing to break).

### Lane closures (optional, three-state corridors)

Set `adapter_config.closure_lane_threshold` (below `closure_threshold`) and each
closure input gets three ordered states. With 0.5 and 0.75:

| value | state |
|---|---|
| ≤ 0.5 | open (nominal is 0.5) |
| 0.5 to 0.75 | `closure_lanes_left` lanes stay open (default 1), free-flow speed unchanged |
| > 0.75 | fully closed: links removed |

- `Number_of_Lanes` is lowered in `segments.xml`, and the turn lanes into and out
  of those links are capped in `turnmove.xml`. Both are written as new files in the
  case directory; the shared inputs are never edited. Capacity falls with the lanes
  (free-flow speed × 30 × lanes), and so does the room for queued vehicles.
- Links that already have `closure_lanes_left` lanes or fewer are left alone.
- The result gains `lane_links_reduced` when any corridor is in this state.
- Do not list these inputs in `analysis.binary_inputs`; that would merge two states.
- Without `closure_lane_threshold` the inputs are the original on/off toggles.
- The engine holds vehicles at their origin when a path is full, so the extra
  queueing behind a lane closure is probably understated.

Template: `harness_config.lanes.json`. Launch: `launch.sh lanes-run`.

## How a run works

`run_model.sh` → `build_and_run.py`:
1. Symlinks static engine inputs (`links/nodes/segments/turnmove.xml`) into a fresh
   per-scenario dir. Never copies — 28–47 MB scenario files stay read-only in the base dir.
2. Rewrites `departure_schedules.xml` (scaled, or logistic-reshaped),
   `background_traffic_proportions.xml` (clipped), and `scenario.xml` when
   `demand_scale ≠ 1` (scaled `TAZ_Demand`/`Group_Demand`) and/or closures are
   active (one hour-0 permanent `<Evolved_Networks><Removed_Links>` block).
   At nominal inputs every file is a symlink to the base scenario.
3. Writes `settings.txt` (base Scenario_ID, `Num_Threads=3`, `Stochastic=0`, paths).
   Thread count is per-engine; raise `num_threads` only if per-engine parallelism,
   not fleet size, is the bottleneck.
4. Runs the engine under `timeout --kill-after=60 <engine_timeout>` (config: 7h),
   capturing stdout to `sim.log`.
5. Parses outputs; deletes bulky `comp/` + `temp/`; prints exit tail on failure.

**Determinism:** `Stochastic=0` — identical inputs give identical outputs. Required
for resume/resume-verification to be meaningful.

**Censored clearances:** clearance time = first hour with zero vehicles in every
zone. Two never-clearing cases are recorded as data, not failure — they are
exactly the kind of outcome the campaign is looking for:

- **Still running at the sim cap** (vehicles in the network at hour 120):
  `cleared=0`, `clearance_h` = last simulated hour.
- **Stranded zones** — engine exit code **100**
  (`SIMULATION_COMPLETED_INCOMPLETE_EVAC`): the network emptied and no demand is
  left to load, but some zones still hold vehicles that can't be routed (e.g.
  closures cut them off). The engine stops early, so the last hour would
  understate it. Recorded as `cleared=0`,
  `stranded=1`, `stranded_veh` = vehicles left in zones, and `clearance_h` =
  `adapter_config.stranded_clearance_h` (default **120 h**, the engine's cap, the
  same convention as a run still going at the cap).

**Integrity check:** `output_processor.py` fails the scenario if
`closed_link_veh > 0` — any throughput on a link that was supposed to be closed
means the closures didn't apply (bad scenario.xml edit, wrong link IDs).

## Metrics emitted

`clearance_h` (objective), `cleared`, `stranded`, `stranded_veh`, `last_hour`,
`peak_in_network`, `veh_hours_in_network`, `closed_link_veh`, `nopath_msgs`,
`demand_total` (sum of `TAZ_Demand` actually simulated — check it scales with
`demand_scale`), `runtime_s`. Fleet mode adds `added_clearance_h`,
`scenario_index`, `scenario_baseline_h`.

## Fleet mode (scenario as an input)

Set `adapter_config.scenarios` (list of `ES-XX` dirs) and `scenario_baselines_h`
(each one's nominal clearance: 8 h curve, demand 1, background 1, no closures;
left empty in the templates; measure them or copy them from your local config). The adapter then adds a 12th input,
`scenario` in [0,1]. That range is split into equal bins over the scenarios
**sorted by baseline clearance**, so `scenario` is an ordinal severity axis and
PRIM bounds on it mean "lighter / heavier base scenarios". Its nominal is just below the
top of the bin of `nominal_scenario` (default `base_scenario`). The nominal smoke run is
then that scenario's baseline, and values above the nominal are exactly the heavier
scenarios, which is what the analyzer counts as "elevated".

Each run also reports `added_clearance_h` = `clearance_h` − that scenario's
baseline, plus `scenario_index` and `scenario_baseline_h`. Use
`added_clearance_h` as the critical metric. Raw clearance with one global
threshold would only rediscover the slow scenarios. Without `scenarios` the
adapter behaves exactly as before: 11 inputs, no extra metrics.

`harness_config.fleet.json` is the template: 6 scenarios, two of them with lane reversal.
`launch.sh fleet-screen|fleet-run|...` uses
`harness_config.fleet[.screen].local.json` and the DBs `hr_evac_fleet[_screen].db`.
It also uses its own AI exchange dir, `ai_exchange/hr_evac_fleet`, and a 9.5 h
timeout. Pass that dir to `wait_for_ai_request.sh` and as the third argument of
`put_ai_response.sh`.

Checked 2026-12-20:

- All 8 closures' link IDs exist on all 82 scenarios, with identical geometry and
  lane counts.
- Lane reversal (23 scenarios, 12,523 links) only removes 70 I-64 / HR Beltway
  eastbound links and widens 23 others, so it adds no bypass around any closure.
- A run that reaches the engine's 120 h cap has a censored `added_clearance_h`.
  The fleet configs therefore set `objective.critical_also` to
  `[{"metric": "cleared", "op": "<", "value": 0.5}]`: a run that does not
  clear by the cap is critical whatever its added hours.

## Arterial corridors and the routing update

`harness_config.arterials.json` has 19 inputs: the 12 of lanes mode plus two main routes
(US-58 at Bowers Hill, I-264) and five arterial corridors, on the same engine and
baselines as lanes mode. `launch.sh arterials-sweep` runs only the wide sweep, with no AI step.
Two options, both off unless set in `adapter_config`:

- `engine_settings`: extra `Name=value` lines for the engine's `settings.txt`, such as
  `{"Add_Missing_Routes": 1, "Detour_Limit": 1.3}` for the routing-update build (not used by this config). It cannot replace a line the adapter writes.
- `two_state_closures`: corridors that are already one lane. In lanes mode they are open up to
  `closure_threshold` and closed above it, and their nominal is `closure_threshold`.

`scenario_baselines_h` must be measured with the same engine and `engine_settings` as the
campaign.

## Operational numbers (measured 2026-12-19, 16-wide, 2×Xeon Gold 6248 / 187 GB)

- Path setup phase ≈ **42 min** of every run (identical cost every scenario —
  not amortized), then simulation.
- Wall time ≈ **70–73 min/run**, essentially independent of scenario (clock
  stops at clearance or the sim-hour cap). A heavy
  scenario that runs to the 120 h cap takes longer, about 3.5–4 h wall time.
- Morris screen: 10 trajectories × 12 (k=11) = **120 runs ≈ 8 waves ≈ 9.5–10 h**.
- Memory: 3.3–3.9 GB RSS per engine (rises during path setup). 16 × 4 GB ≈ 64 GB;
  24 × 4–5 GB is the practical ceiling on 187 GB RAM — test at 24 on the campaign,
  not mid-screen.
- CPU: ~2.5 cores actually used per 3-thread engine.

## Resume / smoke cache

- `harness.py screen/run …` crash or interruption: use `resume` (screen) or
  `run --resume` (campaign). Keeps scenario IDs, so Morris trajectories and
  Sobol' ordering survive. See `docs/MANUAL_AI_MODE.md` for the AI side.
- `adapter_config.smoke_cache`: path to a `{"ok": true, …}` JSON from a known-good
  smoke run; later invocations skip the ~50 min serial smoke (the adapter's
  `process()` is still exercised). Leave empty to force a real smoke.
- `smoke_timeout_s`: smoke-run timeout (default 600 s is too small for this
  engine; set ~25200 = 7 h).
- `launch.sh` sets `--timeout 25200` and `WORKERS=16` (override via env:
  `WORKERS=24 ./launch.sh run`).

## Known sharp edges

- **SP nominal (fixed 2026-12-20).** Before the fix, the analyzer counted an input as elevated when it was above the *sample mean*, about 0.5 for a closure, not above its configured nominal of 0.75. That distorted the surprise scores and the targeted-sweep boxes (see `objective.sp_nominal` in docs/TOOL_INTEGRATION.md). Since 2026-12-28 the harness default is `sample_mean`, so every config here sets `"sp_nominal": "configured"` explicitly; keep it in your local copies. It suits the closures and lanes. In band mode the nominal loss is 0, so every band counts as elevated in nearly every run and the surprise scores and PRIM boxes say little. Results that use the actual closure state are unaffected.

1. If the engine is killed by `timeout` (7 h), `rc ≠ 0` → adapter discards the
   result → harness marks the scenario **failed**, not censored. (Exit code 100,
   stranded zones, is the one non-zero code accepted as a result.) The engine's
   internal 120 h sim cap normally ends first, so this is rare — but size
   `--timeout` ≥ `engine_timeout` + slack and don't set `timeout` below the
   engine's own limit.
2. `smoke_cache` trusts the file blindly — stale cache after an adapter change
   silently passes the smoke gate. Delete it when the adapter changes.
3. JRB-as-difference-of-closures is brittle to closures.json edits.
4. Screen threshold 0.5 ≠ campaign threshold 0.75: screens see 50% closure
   inclusion, campaign 25%. Deliberate, but don't "fix" one to match the other.
5. ~42 min of path setup is repeated per scenario with no sharing between
   scenarios — biggest lever if wall-clock ever dominates.
6. **Demand lives in two places, and they must agree.** The engine takes each
   zone's evacuee count from `TAZ_Demand` in `scenario.xml` (Scenario.cs
   `ExtractImpactedTAZs`), creates vehicles only while the zone still has
   vehicles remaining (TAZ.cs), and calls the zone evacuated only when that
   reaches zero. The departure schedule only sets *when* they leave. In the base
   scenario every zone's departures sum exactly to its `TAZ_Demand`, and
   evacuee groups sum exactly to it too; any edit that changes one must change
   the others. History: until commit `6b7549f` (2026-12-19) `demand_scale` scaled
   only the departures, so `< 1` left zones that could never empty (exit 100,
   mistaken at first for closure stranding) and `> 1` was silently capped at the
   original count (just a front-loaded schedule). The Morris screen started
   09:33 that day was invalidated by this; its DB is kept as
   `db/hr_evac_screen.INVALID_demand_bug_20261219.db`. The fix did not change the
   nominal path, so the cached smoke result stayed valid.

## File map

```
tools/hr_evac/
  build_and_run.py       # per-scenario builder (symlinks, XML rewrites, engine run, extract)
  input_processor.py     # discover_inputs / process (writes spec JSON)
  output_processor.py    # parse comp/ → metrics dict; closure-integrity check
  run_model.sh           # spec -> python3 -I build_and_run.py
  harness_config.json    # template (placeholder paths); local copy is harness_config.local.json (gitignored)
  harness_config.fleet.json  # fleet-mode template (scenario input, added_clearance_h)
  harness_config.lanes.json  # fleet mode with three-state corridors (open / one lane / closed)
  harness_config.arterials.json  # lanes mode + main routes and arterials
  launch.sh              # [fleet-]screen / run / run-resume / screen-resume launcher
```
