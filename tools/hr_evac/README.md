# hr_evac adapter — Hampton Roads evacuation simulation

**Status:** project-specific (do NOT merge to generic `main`). Lives on branch
`hr-evac-adapter-and-resume`. Validated 2026-12-19: smoke run reproduced the ES-22
baseline exactly (24.2497 h clearance vs 24.25 h; 22,915 peak vehicles; 398,052
vehicle-hours).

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
  closures cut them off). The engine stops early (the run's last hour can be
  ~27), so the last hour would understate it. Recorded as `cleared=0`,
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
`demand_scale`), `runtime_s`.

## Operational numbers (measured 2026-12-19, 16-wide, 2×Xeon Gold 6248 / 187 GB)

- Path setup phase ≈ **42 min** of every run (identical cost every scenario —
  not amortized), then simulation.
- Wall time ≈ **70–73 min/run**, essentially independent of scenario (clock
  stops at clearance or the sim-hour cap). No ES-22 run has failed to clear
  (all crossings closed still cleared, in 42 h, in the same ~73 min). For
  reference, a never-clearing run of the heavier ES-52 (all crossings closed,
  2026-11-21 closure batch) ran to the 120 h cap and took 3.5–4 h wall time.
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
  launch.sh              # screen / run / run-resume / screen-resume launcher
```
