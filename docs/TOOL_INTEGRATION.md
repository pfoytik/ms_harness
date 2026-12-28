# Connecting a New M&S Tool to ms_harness

How to wire a critical-infrastructure modeling & simulation tool — NS-3, SUMO, a power-grid solver, a custom Python model — into the harness so it can run sweeps, Sobol' analysis, Morris screening, and the AI-guided critical-scenario search.

The reference adapter is `tools/bayes_sampler/` (Bayesian attack network). Everything below describes the same contract, generalized. If you follow this document and the adapter works, the entire analysis stack (`run`, `sobol`, `screen`) works on your tool unchanged.

---

## 0. The contract in one paragraph

The harness knows nothing about your tool. It knows three things:

1. **A way to list your inputs** — `discover_inputs()` returns parameter ids, ranges, nominals.
2. **A way to turn a scenario dict into a tool invocation** — `process()` writes a native input file, and `run_model.sh <input> <scenario_id> <output_dir> <sampler_path> <n_samples>` runs it and leaves artifacts in `output_dir`.
3. **A way to read results back** — `process()` (output side) parses those artifacts into `{metric_name: float}`.

Everything else — LHS sweeps, Sobol', Morris screening, PRIM boxes, SQLite storage, the AI layer — is tool-agnostic and comes for free.

### Layout

```
tools/<your_tool>/
├── input_processor.py     # discover_inputs() + process()
├── output_processor.py    # process() -> {metric: float}
├── run_model.sh           # bash launcher; exit 0 on success
└── harness_config.json    # tool + objective + sampling config
```

The tool itself can live anywhere on disk; only `run_model.sh` needs to know how to invoke it (binary path, license server, container, sbatch, …).

---

## 1. Decide what the "inputs" and "output" actually are

Before writing any code, answer four questions — they determine everything else.

### 1.1 What varies between scenarios?

The harness perturbs **scalar inputs**. Typical CI choices:

- **Network/IT (NS-3):** link failure rates, link delays/bandwidths, node compromise probabilities, traffic intensity, routing weights.
- **Power systems:** line/branch unavailability (log-odds shifts around a baseline power-flow case), load-shed levels, protection-setting perturbations.
- **SUMO/transport:** demand scaling per zone, signal timing offsets, incident probabilities on corridors, reroute compliance.

Each input needs: `id` (string), `range` [lo, hi], a `nominal` (baseline value), and ideally a `description` that the AI layer will read.

**Two parameterization styles:**

| Style | `range` / `nominal` | When to use |
|---|---|---|
| Bounded log-odds shift | `[-1, 1]`, nominal `0.0`; adapter applies `logit(base) + δ` to the tool's native probabilities | Your tool has a native probabilistic model and you want perturbations around a *calibrated* baseline (this is what the bounded_logodds configs do — strongly preferred for attack-network-style tools) |
| Absolute values | physical units, e.g. `[0.0, 0.3]` for failure prob | The tool has no meaningful baseline, or you want to re-derate the model wholesale |

The bounded style keeps the design points in a plausible neighborhood of the calibrated model and is almost always the right choice for "find surprising-but-plausible critical scenarios" — which is the harness's whole thesis. Absolute ranges risk filling the design with absurd worlds.

### 1.2 What is the single scalar output (`metric`)?

One float per scenario. Examples: `overall_system_resilience` (0–100), `unserved_load_mWh`, `mean_delay_seconds`, `critically_failed_nodes`. The harness compares it against a criticality criterion (absolute threshold or quantile), so pick something monotonic with "how bad is it".

### 1.3 What does "critical" mean (`objective` in config)?

- `critical_metric`: the output id from 1.2.
- `critical_direction`: `below` (e.g. resilience) or `above` (e.g. unserved load).
- `critical_threshold` (fixed) **or** `critical_threshold_quantile` (e.g. 0.5 → worst half of a baseline ensemble). For new tools, quantile-relative thresholds are more robust until you know the output distribution.
- `element_potential`: what counts as the "expected" driver — `paths_to_exit` (topological, default), `likelihood`, `betweenness`, or `sme` (explicit list `sme_expected_drivers`). This defines *surprise*: criticals that don't load on the expected drivers are the interesting ones. For a new domain, `paths_to_exit` on the dependency graph is a fine default; `sme` is best once the domain expert has named suspect components.
- `critical_also` (objective, optional): a list of `{"metric", "op", "value"}` rules (op one of `< <= > >= == !=`). A run matching any rule is critical whatever its `critical_metric` value, and its metric is lifted to the threshold for the surprise score so PRIM sees it as critical. Use it for censored runs, e.g. `{"metric": "cleared", "op": "<", "value": 0.5}` when the engine stops at a time cap before the run finishes. A run without the rule's metric does not match.
- `sp_nominal` (objective, optional): what "elevated" means when computing Scenario Potential and the expected-driver labels. `sample_mean` (default) compares each input with its mean in the analyzed data, which drifts as targeted sweeps are pooled. `configured` compares it with its `nominal` from `discover_inputs`, which stays fixed. Use `configured` for switches whose nominal is the value above which they act. Avoid it when an input's nominal is the bottom of its range (e.g. a loss with nominal 0): that input counts as elevated in nearly every run, so Scenario Potential stops telling runs apart.
- `analysis.binary_inputs` (config section `analysis`, optional): `{input id: threshold}` for inputs that are really on/off switches, so the boundary and layer atlas treat them as 0/1. See "On/off inputs" in `docs/BOUNDARY.md`.
- `sme_notes` / `sme_context`: free text the AI reads. Cheap and high-leverage — describe the failure modes you worry about.

### 1.4 How expensive is one run?

Budget math: `screen` costs `r×(k+1)` runs; Sobol' costs `(2D+2)×N`; the discovery campaign costs `sweep_budget ×` follow-up sweeps. For NS-3 at ~1–5 min/run, a 700-point Morris screen is an overnight job with `--workers 16` — fine. A Sobol' with D=34 at N=128 is ~35,000 runs — 30+ days serially. **Rule: screen → confirm handful of survivors with `sobol` → run discovery loop. Never point `sobol` at an unscreened 100-input model.** (See `docs/MORRIS_SCREENING.md`.)

Set `timeout` in `run_model.sh`/`--timeout` realistically, and prefer fast deterministic seeds.

---

## 2. The adapter files, in detail

### 2.1 `input_processor.py`

```python
def discover_inputs(adapter_config: dict) -> list[dict]:
    ...

def process(scenario: dict, adapter_config: dict) -> str:
    ...
```

**`discover_inputs`** is called by the harness to learn the parameter space *every* run — it must be cheap and deterministic. It reads the tool's own model file (path from `adapter_config`) and enumerates parameters. Example: the bayes adapter iterates network nodes and emits `{id, description, type: "float", range, nominal}` using the config's perturbation mode to choose bounds.

Requirements:
- `id` must be a unique string; it is the join key between DB rows, scenario dicts, and your `process()`.
- `range` is `[lo, hi]` floats; the harness samples inside it. If using bounded log-odds, return `[-max_abs_logit, +max_abs_logit]` and nominal `0.0`.
- Return order matters for Sobol' reproducibility — sort or otherwise make it stable.

**`process(scenario, adapter_config) -> str`** translates `{param_id: value}` into a concrete input file for one run and returns its path. Rules:

- Write to a fresh `tempfile.NamedTemporaryFile(delete=False)` or `tempfile.TemporaryDirectory`; the harness deletes the file after the run.
- The scenario dict contains *only* keys from `discover_inputs`. Missing keys = use `nominal` (the harness always sends the full dict, so don't rely on this, but be robust).
- Apply perturbations by editing your tool's native format (XML, JSON, YAML, .sumocfg include, scenario file). For bounded log-odds: load the baseline file, apply `logit(p) += value`, clip to [ε, 1−ε], write back.
- **Determinism**: if the tool is stochastic, seed it from the scenario (e.g. hash of `sorted(scenario.items())`) inside `run_model.sh` or via `adapter_config`. Otherwise identical inputs give different outputs and every analysis downstream gets noisier.

Optional but recommended: `describe_model(adapter_config) -> dict` — a compact structural summary (entry/exit nodes, adjacency, semantics) that gets injected into the AI's context. Without it the AI reasons from raw node ids only.

### 2.2 `run_model.sh`

Contract:

```bash
#!/usr/bin/env bash
set -euo pipefail                       # fail loudly — the harness treats non-zero as scenario failure
INPUT_FILE="$1"       # from process()
SCENARIO_ID="$2"      # unique string — use it to name outputs
OUTPUT_DIR="$3"       # where artifacts go
TOOL_PATH="${4:-default}"   # from adapter_config
N_SAMPLES="${5:-1000}"      # from adapter_config
```

- Must exit 0 on success; non-zero → scenario marked failed (harness continues with the rest).
- Must run unattended: no prompts, no X11, no interactive licensing. If the tool wants a display, use its headless flags or `xvfb-run`.
- Put all outputs under `$OUTPUT_DIR` and key filenames by `$SCENARIO_ID` — the harness runs scenarios in parallel (see §4).
- Keep stderr informative; the harness surfaces it on failure (`stderr` tail).
- Set `ulimit -t` / `timeout` inside the script if the tool can hang, in addition to the harness's `--timeout`.

### 2.3 `output_processor.py`

```python
def process(output_dir: str, scenario_id: str) -> dict:
    return {"overall_system_resilience": 73.0}   # keys must match config outputs[].id
```

- Parse whatever `run_model.sh` wrote (JSON, CSV, log scraping — last resort).
- If the metric is absent or unparseable, raise — the scenario gets marked failed rather than silently ingested as 0.
- Return floats; NaN/inf will poison downstream stats — coerce or reject.

### 2.4 `harness_config.json`

Minimum viable fields (see `config/harness_config.template.json` for the full reference):

```json
{
  "project":  {"name": "...", "description": "..."},
  "tool": {
    "name": "NS-3 Interdependency Model",
    "adapter": "ns3_interdep",              // matches tools/<dir>
    "adapter_config": {
      "base_scenario": "scenarios/base_case.xml",
      "sampler_path": "/opt/ns3/build/ns3",
      "n_samples_per_run": 200,
      "perturbation": {"mode": "log_odds_shift", "enabled": true, "max_abs_logit": 1.0}
    }
  },
  "inputs":  {"discovery": "dynamic", "range": [-1.0, 1.0], "nominal": 0.0,
              "sme_notes": "volatile lines + long-haul fiber are the expected suspects"},
  "outputs": [{"id": "unserved_load_mwh", "type": "float", "range": [0, 1e6],
               "higher_is_better": false}],
  "objective": {
    "critical_metric": "unserved_load_mwh",
    "critical_direction": "above",
    "critical_threshold_quantile": 0.5,
    "element_potential": "paths_to_exit",
    "sme_context": "..."
  },
  "sampling": {"initial_n": 200, "sweep_budget": 1000, "min_box_support": 30,
               "alpha": 0.05, "followup_fraction": 0.4}
}
```

Use a `*.local.json` variant for machine-specific absolute paths — those are git-ignored.

---

## 3. Verification ladder (do these in order)

1. **Smoke test:** `python harness.py status --config cfg --db test.db` after one `run_model.sh` invocation by hand, then `harness.py run --sweeps 1 --no-ai --yes` with a tiny `sweep_budget`. The smoke test the runner executes catches adapter bugs instantly.
2. **Determinism check:** run the same scenario twice (fixed seed). Outputs should match to tool tolerance. If not, seed inside `run_model.sh`.
3. **Screen:** `harness.py screen --trajectories 10` — sanity-check the ranking against engineering intuition. Exits/gatekeepers should float to the top; if everything looks uniform, your perturbations may be inert (check the log-odds shift is actually applied).
4. **Small Sobol':** `sobol --n 32` to validate the whole DB/analysis path end-to-end.
5. **Full campaign:** `run --sweeps 3` (or `--sweeps 1` for a first look).

Each rung is cheap; never skip to step 5.

---

## 4. Performance & parallelism

- `run` / `screen` / `sobol` all accept `--workers N` (default `min(16, cpu_count)`) and `--timeout SECONDS`. Scenarios are independent subprocesses; IDs are pre-assigned in design order, SQLite writes happen on the main thread.
- For minute-scale simulators, also shard across machines: replicate the repo + config + DB path on each node, run disjoint `--seed` Morris/Sobol designs (or disjoint sweep slices), then merge DBs (`sqlite3 db1.db '.dump' | sqlite3 combined.db`) — or ask for the sharding feature, it is a small addition.
- Reduce `n_samples_per_run` during bring-up; raise it for final production runs. Stochastic noise inflates apparent Sobol' indices if the inner Monte Carlo is thin.

---

## 5. Domain sketches

**NS-3 (network interdependency):** input = per-link availability rates (bounded log-odds around measured values) + offered-load scaling; scenario file = modified `.cc` parameters via a generated `scenarios/scenario_<id>.json` consumed by a small driver; metric = `fraction_delivered` or `p99_delay`; output parser reads the NS-3 stats JSON. `describe_model` should return the topology (nodes/edges as JSON) — then the AI layer can reason about paths.

**SUMO (traffic/evacuation):** input = demand multipliers per edge/zone + incident probabilities on corridors; scenario injects `<rerouter>` or `<flow scale=...>` edits into a copy of the .sumocfg; metric = mean trip time or unserved vehicles; `--workers` matters a lot here.

**Power grid (e.g. pandapower/PYPSA):** input = line unavailability/rating perturbations (bounded log-odds); scenario writes a modified netlist; metric = load shed MW; baseline runs should converge and match the calibrated case at nominal inputs — verify that first, it catches 90% of adapter bugs.

**Bayesian network (reference):** see `tools/bayes_sampler/` — smallest possible complete example. Copy it as your template.

---

## 6. Common failure modes

- **Scenarios all "fail" fast:** usually `set -e` + tool exiting non-zero on warnings, or a wrong `SAMPLER_PATH`. Run `run_model.sh` by hand.
- **Empty/garbage metrics:** output filename mismatch — `$OUTPUT_DIR/result_<id>.json` vs what your `process()` reads.
- **All inputs score equal in screening:** perturbations not actually applied (adapter writing the file but tool ignoring it — wrong file, wrong key names, or the perturbation applied to a copy that's never used).
- **Non-determinism inflates noise:** missing seed → Sobol' indices flatten. Seed everything.
- **Timeouts kill slow tool:** raise `--timeout`, or set `ulimit`/tool-internal limit instead of letting the 120s default guillotine good runs.
- **DB bloat:** keep `n_samples_per_run` modest until the pipeline works; outputs table grows one row per scenario — delete test DBs (`db/*.db` is gitignored) freely.

---

## 7. Checklist

- [ ] `tools/<name>/` with the four files; `bash run_model.sh <in> test_id /tmp/out "" 10` works by hand
- [ ] `discover_inputs()` round-trips: ids stable, ranges sane, `nominal` reproduces the baseline
- [ ] Determinism verified (two identical runs → same metric, or known noise floor)
- [ ] `run --sweeps 1 --no-ai --yes` completes; rows appear in `db/<db>` (`harness.py status`)
- [ ] `screen` gives a non-degenerate ranking (not all ties)
- [ ] `--workers > 1` used for anything slower than ~10 s/run; `--timeout` set accordingly
- [ ] `harness_config.local.json` keeps absolute paths out of git

## See also

- README § "Connecting a New Tool" — condensed version of this guide
- `docs/MORRIS_SCREENING.md` — why screen before Sobol'
- `docs/TWO_PHASE_STRATEGY.md` — how the analysis layers fit together
- `tools/bayes_sampler/` — reference adapter, end to end
