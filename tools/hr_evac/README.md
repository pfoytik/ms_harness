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
| `demand_scale` | 0.8–1.2 | 1.0 | Multiplier on total evacuating vehicles per TAZ (participation/shadow-evac uncertainty) |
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
   `background_traffic_proportions.xml` (clipped), and, if closures are active,
   `scenario.xml` with one hour-0 permanent `<Evolved_Networks><Removed_Links>` block.
3. Writes `settings.txt` (base Scenario_ID, `Num_Threads=3`, `Stochastic=0`, paths).
   Thread count is per-engine; raise `num_threads` only if per-engine parallelism,
   not fleet size, is the bottleneck.
4. Runs the engine under `timeout --kill-after=60 <engine_timeout>` (config: 7h),
   capturing stdout to `sim.log`.
5. Parses outputs; deletes bulky `comp/` + `temp/`; prints exit tail on failure.

**Determinism:** `Stochastic=0` — identical inputs give identical outputs. Required
for resume/resume-verification to be meaningful.

**Censored clearances:** clearance time = first hour with zero vehicles in every
zone. If the network never empties by the simulated-hour cap, `cleared=0` and
`clearance_h` = last simulated hour. This is data, not failure — a never-clearing
scenario is exactly the kind of outcome the campaign is looking for.

**Integrity check:** `output_processor.py` fails the scenario if
`closed_link_veh > 0` — any throughput on a link that was supposed to be closed
means the closures didn't apply (bad scenario.xml edit, wrong link IDs).

## Metrics emitted

`clearance_h` (objective), `cleared`, `last_hour`, `peak_in_network`,
`veh_hours_in_network`, `closed_link_veh`, `nopath_msgs`, `runtime_s`.

## Operational numbers (measured 2026-12-19, 16-wide, 2×Xeon Gold 6248 / 187 GB)

- Path setup phase ≈ **42 min** of every run (identical cost every scenario —
  not amortized), then simulation.
- Wall time ≈ **70–73 min/run**, essentially independent of scenario (clock
  stops at clearance or the sim-hour cap). Never-clearing runs: 3.5–4 h.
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
   result → harness marks the scenario **failed**, not censored. The engine's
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
