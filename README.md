# MS Harness

**AI-assisted critical scenario discovery for modeling and simulation tools.**

MS Harness wraps any file-based M&S tool with an AI-driven sampling campaign that finds *surprising* critical scenarios — situations where bad outcomes occur despite inputs that look safe. It uses PRIM with surprise scoring (Foytik et al., "Discovering More Critical Scenarios in Critical Infrastructure Simulations Using Scenario Potential") as its core analysis method and Claude as the AI reasoning layer.

---

## Motivation

Standard sensitivity analysis and Monte Carlo sweeps find the obvious critical scenarios: push the high-impact inputs up, bad things happen. MS Harness is designed to find the *non-obvious* ones — where the attacker succeeds, the system fails, or the outcome degrades through a combination of low-importance inputs that standard methods never explore.

The modeler defines what "surprising" means for their domain. The harness runs the experiments, scores every scenario for surprise, and uses the AI to interpret findings and direct the next sampling campaign.

---

## Architecture

```
harness_config.json          ← describes the tool, inputs, outputs, and objective
        │
        ▼
   AI Harness (harness.py)
        │
        ├── Planner       — designs LHS and targeted sweep batches
        ├── Runner        — executes scenarios via run_model.sh
        ├── Analyzer      — PRIM and Sobol: finds surprising critical regions
        └── Conversation  — Claude interprets findings, proposes next sweep
        │
        ▼
   Samples DB (SQLite)      ← all inputs, outputs, and findings stored here
        │
        ▼
   Tool Adapters (tools/<name>/)
        ├── input_processor.py   — translate scenario dict → tool input format
        ├── output_processor.py  — parse tool output → metrics dict
        └── run_model.sh         — shell wrapper to execute one scenario
```

The harness never touches the M&S tool directly. All tool-specific logic lives in the adapter. Connecting a new tool means writing those three files — the harness core stays unchanged.

---

## Quick Start

### 1. Install dependencies

Requires Python 3.10+.

```bash
cd ms_harness
pip install -r requirements.txt
```

### 2. Set up the AI layer (optional)

**Anthropic API (direct):**

```bash
export ANTHROPIC_API_KEY=sk-ant-...
```

**Third-party provider (OpenAI-compatible, e.g. ppq.ai):**

```bash
export ANTHROPIC_API_KEY=sk-ppq-...      # your provider's key
export HARNESS_API_FORMAT=openai          # switches to OpenAI-compatible request/response format
export HARNESS_API_URL=https://api.ppq.ai/v1/chat/completions   # provider endpoint (default shown)
export HARNESS_MODEL=claude-sonnet-4-6   # any model name your provider accepts
```

`HARNESS_API_URL` defaults to `https://api.ppq.ai/v1/chat/completions` when `HARNESS_API_FORMAT=openai` is set, so it only needs to be set if your provider uses a different endpoint. `HARNESS_MODEL` defaults to `claude-sonnet-4-6` regardless of format.

**Without an API key (manual mode):** you or an assistant can play the AI role by hand:

```bash
export HARNESS_AI_MODE=manual
```

Each AI call then writes its full prompt (system preamble + user message) to `ai_exchange/request_NNN.md` and waits until `ai_exchange/response_NNN.md` appears. The harness uses that file's contents as the AI reply. Proposal replies must be plain JSON (code fences are tolerated). Numbering continues from existing files, so clear `ai_exchange/` between campaigns if you want it to restart at 001. The exchange directory can be changed with `HARNESS_AI_EXCHANGE_DIR`.

With neither, the harness still runs the full sampling and PRIM analysis. It just skips interpretation, and follow-up sweeps target the raw PRIM box.

### 3. Run a campaign

```bash
python harness.py run \
  --config tools/bayes_sampler/harness_config.json \
  --db demo.db \
  --sweeps 3
```

A bare `--db` filename is stored in `db/` (here `db/demo.db`). A path containing a directory (`./demo.db`, `results/demo.db`) is used as given. DB files are git-ignored.

The harness will:
1. Run a smoke test to verify the adapter works
2. Execute an initial LHS sweep (N from config)
3. Analyze with PRIM and display the surprising region
4. Ask the AI to interpret the findings and propose a targeted follow-up (no proposal after the final sweep)
5. Repeat for `--sweeps` iterations, each focused on the region the AI (or PRIM) selects

### 4. Check results at any time

```bash
python harness.py status \
  --config tools/bayes_sampler/harness_config.json \
  --db demo.db
```

### 5. Chat about the findings

```bash
python harness.py chat \
  --config tools/bayes_sampler/harness_config.json \
  --db demo.db
```

Opens a free-form conversation with Claude about the latest analysis results, using the same SME and model-structure preamble as the sweep interpretations.

---

## Commands

| Command | Purpose |
|---|---|
| `run`    | Run a sweep campaign: LHS → analyze → targeted follow-up loop |
| `sobol`  | Saltelli/Sobol' ensemble → variance-based sensitivity indices with bootstrap CIs |
| `screen` | Morris (elementary effects) screening — which inputs are worth Sobol/PRIM |
| `boundary` | Fit the critical/non-critical decision boundary (boosted-trees classifier + interpretable logistic boundary + uncertainty band); also runs automatically at the end of `run` |
| `multi-arm` | Run quota-controlled parallel discovery arms (LHS control + constrained strata), optionally over multiple adaptive rounds |
| `layer-atlas` | Sequential layer-conditioned boundary atlas — one boundary per layer, each fit inside the prior layers' OOF uncertainty zone (see [`docs/LAYER_ATLAS.md`](docs/LAYER_ATLAS.md)) |
| `resume` | Re-run the pending/failed scenarios of an interrupted sweep, keeping their IDs |
| `status` | Show DB summary and latest findings |
| `chat`   | Open AI conversation about current results |
| `new`    | Onboarding conversation to generate a new config (requires API key) |
| `sme`    | Structured SME interview — brief → estimates → your answers → refined config + provenance sidecar (see [`docs/SME_INTERVIEW.md`](docs/SME_INTERVIEW.md)) |


### Multi-arm campaigns

When you have several plausible search regions, define them as `arms` instead of running unrelated one-off sweeps. Every arm gets its own reproducible seed and quota, runs through the same worker pool, and is tagged in `scenario_arms` so control and discovery data can be analyzed separately. After execution, each arm is analyzed separately and its PRIM/critical-scenario findings are stored in the same DB; use `--no-analyze` to skip this step.

```bash
python harness.py multi-arm --config multi_arm.json --db multi_arm.db --workers 8
python harness.py multi-arm --config multi_arm.json --db multi_arm.db --dry-run
python harness.py multi-arm --config multi_arm.json --db multi_arm.db --no-analyze
python harness.py multi-arm --config multi_arm.json --db multi_arm.db --rounds 3
```

```json
"arms": [
  {"name": "control_lhs", "quota": 500,
   "sampler": {"type": "lhs", "seed": 101}},
  {"name": "reverse_asymmetry", "quota": 150,
   "sampler": {"type": "uniform", "seed": 102,
               "bounds": {"exit_a": [0.6, 1.0], "exit_b": [0.0, 0.4]}}},
  {"name": "compound_midlayer", "quota": 150,
   "sampler": {"type": "uniform", "seed": 103,
               "constraints": [{"inputs": ["link_14", "link_15", "link_16"],
                                "statistic": "mean", "op": ">", "value": 0.55}]}}
]
```

Per-arm analysis stores `findings` and `critical_scenarios` entries with the arm's sweep ID, so later runs can query which scenarios came from which arm. Arms are analyzed separately rather than pooled: pooling targeted strata into the control would bias prevalence estimates. If an arm has fewer than five complete scenarios, analysis is skipped for that arm; the execution summary still reports its results.

#### Iterative multi-arm

Set `"multi_arm": {"rounds": 3}` in the config, or pass `--rounds 3`, to enable an adaptive outer loop. Round 1 runs the configured arms. After each round, fresh copies of arms marked `"kind": "control"` (or arms whose name contains `"control"`) are spawned with new seeds, then the analyzer proposes up to `max_children` child arms from the strongest PRIM boxes. The child quota defaults to half the parent quota (minimum 5), and every child records its parent and rationale in `campaign_arms`.

```json
"multi_arm": {
  "rounds": 3,
  "adaptive": {
    "max_children": 2,
    "child_quota": 30,
    "min_critical": 3,
    "min_box_support": 10,
    "include_controls": true,
    "fallback_exploration": true,
    "fallback_quota": 20
  }
}
```

Adaptive children are generated from the previous round's findings; they are deliberately not pooled with the control. `campaign.max_scenarios` remains a hard cap across rounds. Use at least one true LHS control arm and keep it in every round for calibration. Adaptation is deterministic and uses no LLM tokens.

This is discovery infrastructure, not a source of unbiased prevalence estimates. Keep at least one LHS control arm, and do not pool targeted arms with the control when estimating untargeted frequencies or calibrating thresholds. Adaptive rounds improve search efficiency; they do not make the targeted arms statistically untargeted.

A runnable generic example is `examples/multi_arm_ishigami.json`. The iterative mode is deterministic and local; AI-proposed arms are not yet part of this path.

The `boundary` command also fits at the end of every `run` (opt out with `--no-boundary`), stores each fit in the `boundary_models` table, and saves a decision-surface figure next to the DB as `<db-stem>.boundary.png`. See [`docs/BOUNDARY.md`](docs/BOUNDARY.md).

The `layer-atlas` command fits one boundary per layer (exits → near-exit → …), each conditioned on the scenarios the prior layers cannot call, stores them in `atlas_layers`, and writes a per-layer panel figure. See [`docs/LAYER_ATLAS.md`](docs/LAYER_ATLAS.md).

### `run` options

| Flag | Default | Description |
|---|---|---|
| `--config` | required | Path to `harness_config.json` |
| `--db`     | required | SQLite DB (created if absent); a bare filename is stored in `db/` |
| `--sweeps` | 3 | Maximum number of sweeps |
| `--no-ai`  | false | Skip AI interpretation, run analysis only |
| `--yes`    | false | Skip all "Proceed?" and "Continue?" confirmation prompts — runs fully autonomously end to end |
| `--resume` | false | Continue the campaign in this DB where it stopped (see [`resume`](#resume--finish-an-interrupted-sweep)) |

**Fully autonomous example** (API key set, no human input required):

```bash
python harness.py run \
  --config tools/bayes_sampler/harness_config.json \
  --db auto_run.db \
  --sweeps 3 \
  --yes
```

---

### Parallel execution

All scenario-running commands (`run`, `sobol`, `screen`) accept:

- `--workers N` — run N simulations concurrently (default: `min(16, cpu_count)`; `1` = sequential). Scenario IDs are assigned in design order before dispatch, so Sobol/Morris analysis is unaffected. Simulation subprocesses are independent; SQLite writes happen on the main thread.
- `--timeout SECONDS` — per-scenario wall-clock limit (default 120). Raise this for slow simulators (e.g. NS-3/SUMO runs of minutes).

### `resume` — finish an interrupted sweep

Every scenario's planned inputs are stored (table `scenario_plan`) when its row
is created, and failed scenarios are marked `failed` with their last error. If a
sweep is interrupted (crash, reboot, Ctrl+C) or some scenarios fail:

```bash
python harness.py resume --config <cfg> --db <db> --dry-run          # what would run
python harness.py resume --config <cfg> --db <db> --workers 16 --timeout <s>
```

- Re-runs `pending` and (by default) `failed` scenarios of the latest unfinished
  sweep (`--sweep N` to pick one) under their **original scenario IDs**, so
  Morris trajectories and the Sobol' A/B/AB matrices stay intact; results are
  identical to an uninterrupted run.
- Then analyzes Morris and Sobol' sweeps as `screen`/`sobol` would (pass the
  same `--bootstrap`). For an interrupted `run` campaign use `run --resume` (below).
- Sweeps created before plans were stored: Morris/Sobol' designs are rebuilt
  from the seed in the sweep notes and verified against the completed scenarios
  (a mismatch, e.g. a different `--config`, is refused).
- A lock (`<db>.lock`) is held while scenarios run, so `resume` refuses to start
  while another harness process is still working on the same DB.
- Use the same `--config` the sweep was created with.

**Resuming a `run` campaign.** Each campaign sweep stores its state in the
sweep notes: sweep number, λ pair, seed, the box it sampled, and — once the
analysis and AI step are done — the box chosen for the next sweep. After a
crash at any point (mid-sweep, before analysis, or while waiting on an AI
reply, including manual mode):

```bash
python harness.py run --config <cfg> --db <db> --sweeps 3 --yes --resume --workers 16 --timeout <s>
```

finishes the last sweep's scenarios, reuses its saved analysis and any saved
AI interpretation/proposal (asking only for what is missing), then runs the
remaining sweeps. `--sweeps` is the campaign total, so a larger value extends a
finished campaign (the extra sweeps use the PRIM box, since the final sweep
gets no AI proposal). In manual mode an unanswered request from before the
crash is left in the exchange directory; answer the newest one. DBs from
before this change have no campaign state and can't be resumed this way.

### Slow simulators

- `--timeout` (per scenario, default 120 s) must exceed your longest run.
- The nominal smoke run before `run`/`screen`/`sobol` uses
  `adapter_config.smoke_timeout_s` (default 600 s).
- `adapter_config.smoke_cache`: path to a JSON file recording a passed smoke
  run (`{"ok": true, "outputs": {...}}`). If it exists, later commands skip the
  serial smoke run (the adapter's `process()` is still exercised).

### `screen` — Morris elementary-effects screening

For models with more inputs than Sobol' can afford, screen first. Builds `r`
Morris trajectories over a `levels`-level grid (Campolongo-optimized), runs them,
and reports per input:

- **μ\*** — mean |elementary effect|: overall influence (sorted, bootstrap 95% CI)
- **σ / σ/μ\*** — non-monotonicity / interaction strength
- **keep-set** — inputs whose μ* CI excludes 0 (review manually; on dense models
  everything may pass — use the ranking, not the cut)

```bash
python harness.py screen --config <cfg> --db <db>     --trajectories 20 --levels 4 --seed 42 --workers 16
python harness.py screen --config <cfg> --db <db> --analyze-only   # re-analyze without re-running
```

Cost is `r × (D+1)` model runs — e.g. 20 × 35 = 700 runs, vs ~4,600+ for Sobol' at D=34.
Validated on `net_local_02` (exits dominate; node 26 outranks all near-exit siblings).
Screening is not attribution — confirm survivors with `sobol` and `run`.
See [`docs/MORRIS_SCREENING.md`](docs/MORRIS_SCREENING.md) for method details and validation results.

## Configuration (`harness_config.json`)

The config describes everything the harness needs to know about the tool and the analysis objective. It has four sections.

### `project`

```json
"project": {
  "name": "My Analysis",
  "created": "2026-11-11",
  "description": "Optional description"
}
```

### `tool`

```json
"tool": {
  "name": "My Tool Name",
  "version": "1.0",
  "domain": "domain description",
  "description": "Plain language: what does this tool simulate?",
  "adapter": "my_tool",
  "adapter_config": {
    "any_key": "any_value"
  }
}
```

`adapter` must match a subdirectory under `tools/`. The `adapter_config` block is passed as-is to the input processor and runner — put any tool-specific paths or settings here.

### `objective`

```json
"objective": {
  "critical_metric": "my_output_metric",
  "critical_direction": "below",
  "critical_threshold_quantile": 0.5,
  "critical_threshold": null,
  "surprise_definition": "Plain language: what makes a scenario surprising?",
  "element_potential": "paths_to_exit",
  "sme_expected_drivers": [],
  "sme_context": "What you already know about this system."
}
```

| Field | Options | Meaning |
|---|---|---|
| `critical_direction` | `"below"` / `"above"` | Which direction of the metric is bad |
| `critical_threshold_quantile` | 0.0–1.0 | Q50 = bottom half of outcomes is "critical" |
| `critical_threshold` | number or `null` | Optional fixed threshold in the metric's own units (e.g. `20` = resilience ≤ 20% is critical) |
| `element_potential` | `betweenness`, `paths_to_exit`, `likelihood`, `sme` | How node importance is defined (see below) |
| `sme_expected_drivers` | list of input ids, or `{id: importance}` | Optional: inputs the SME expects to drive critical outcomes. Required for `sme`; otherwise shown to the AI, and each top scenario lists which of them were elevated |
| `sme_context` | string | Expert knowledge, placed in the AI's system preamble (see [How the AI Helps](#how-the-ai-helps)) |

**The critical threshold is fixed for the whole campaign.** If `critical_threshold` is set, it is used directly. Otherwise the threshold is `critical_threshold_quantile` of the **first LHS sweep**, and later targeted sweeps cannot move it. Targeted sweeps sample deliberately unrepresentative regions; recomputing the quantile from pooled data would make the definition of "critical" drift from sweep to sweep. The results table states the rule in metric units, e.g. `overall_system_resilience ≤ 25.5; q0.5 of initial LHS sweep 1`.

**Generic criticality rules.** If no single metric/threshold can be stated, add `objective.criticality`. The existing `critical_metric` remains required as the primary analysis axis, but the generic rule supplies the critical/non-critical mask. Examples:

```json
"criticality": {
  "type": "quantile",
  "metric": "unserved_load_mwh",
  "direction": "above",
  "quantile": 0.95,
  "normalization": "percentile"
}
```

or, when the SME knows X is the dominant harm but cannot state a cutoff:

```json
"criticality": {
  "type": "relative_argmax",
  "target": "fatalities",
  "metrics": [
    {"id": "fatalities", "direction": "above"},
    {"id": "hospitalizations", "direction": "above"},
    {"id": "economic_loss", "direction": "above"}
  ],
  "normalization": "percentile",
  "margin": 0.1,
  "minimum_severity": 0.8
}
```

Other supported rule types are `rules` (all/any absolute comparisons) and `weighted_composite` (weighted normalized harm with either `threshold` or `quantile`). Normalization can be `percentile`, `range`, `zscore`, or `raw`; `percentile` is the safest default when output units differ. `minimum_severity` prevents a tiny scenario from being called critical merely because it is the least-bad of several small harms.

These definitions are provisional decision rules, not ground truth. SMEs should review scenarios near the boundary, and the threshold/weights should be reported with every result.

**Element potential options:**

| Potential | Description | Best for |
|---|---|---|
| `paths_to_exit` | Fraction of all source→exit paths through each input node | Most robust default |
| `likelihood` | Mean LHS weight of each input across all runs | Systems with no clear topology |
| `betweenness` | Betweenness centrality of each node in the input graph | Confirming peripheral-node failures |
| `sme` | The inputs listed in `sme_expected_drivers` | Treating critical scenarios that **contradict the SME** as surprising |

With `sme`, a critical scenario scores as surprising when the SME's expected drivers are *not* elevated, so PRIM searches directly for critical regions the expert did not anticipate. This matters when the SME's expectations and the network topology disagree about which nodes matter: the topological potentials treat structurally central nodes as "expected", even if the SME would be surprised by them.

### `sampling`

```json
"sampling": {
  "initial_n": 200,
  "sweep_budget": 1000,
  "min_box_support": 30,
  "alpha": 0.05,
  "followup_fraction": 0.4
}
```

| Field | Description |
|---|---|
| `initial_n` | Scenarios in the first LHS sweep |
| `sweep_budget` | Total scenario budget across all sweeps |
| `min_box_support` | Minimum scenarios in a box (stops peeling if below this) |
| `alpha` | PRIM peeling fraction — proportion removed per step |
| `followup_fraction` | Fraction of budget used for each targeted follow-up sweep |

---

## Connecting a New Tool

> **Full guide:** see [`docs/TOOL_INTEGRATION.md`](docs/TOOL_INTEGRATION.md) — adapter contract details, config walkthrough, the verification ladder, performance guidance, and worked NS-3 / SUMO / power-grid sketches.

To wire in a new M&S tool, create a directory under `tools/` and write three files.

```
tools/
└── my_tool/
    ├── input_processor.py
    ├── output_processor.py
    └── run_model.sh
```

### `input_processor.py`

Must implement two functions:

```python
def discover_inputs(adapter_config: dict) -> list[dict]:
    """
    Return the input parameter schema for this tool.
    Each dict: {"id": str, "description": str, "type": "float",
                "range": [lo, hi], "nominal": float}
    """
    ...

def process(scenario: dict, adapter_config: dict) -> str:
    """
    Translate a scenario dict {param_id: value} into the tool's
    native input format. Return path to the prepared input file.
    The caller will delete this file after the run.
    """
    ...
```

It may also implement an optional hook that gives the AI structural facts about the model, so the AI does not depend on the SME having typed node IDs into the free-text context:

```python
def describe_model(adapter_config: dict) -> dict:
    """
    Optional. All keys optional:
    {"summary": str, "entry_nodes": [id], "exit_nodes": [id],
     "input_semantics": str,                      # what an input value means
     "nodes": {id: {"title": str, "parents": [id]}}}
    """
    ...
```

### `output_processor.py`

Must implement one function:

```python
def process(output_dir: str, scenario_id: str) -> dict:
    """
    Parse the tool's output files from output_dir.
    Return a dict of {metric_name: float_value}.
    The metric names must match those in harness_config outputs[].id.
    """
    ...
```

### `run_model.sh`

Receives five positional arguments:

```bash
#!/usr/bin/env bash
INPUT_FILE="$1"      # path to prepared input file
SCENARIO_ID="$2"     # unique ID string for this run
OUTPUT_DIR="$3"      # directory to write output files into
SAMPLER_PATH="$4"    # from adapter_config (tool executable path)
N_SAMPLES="$5"       # from adapter_config

# Run your tool here, writing outputs to $OUTPUT_DIR
my_tool "$INPUT_FILE" --output "$OUTPUT_DIR/result_${SCENARIO_ID}.json"
```

The harness calls this script via `bash run_model.sh ...` and expects exit code 0 on success.

### Add a `harness_config.json`

Start from `config/harness_config.template.json`, which documents every field, or copy `tools/bayes_sampler/harness_config.json`. Update the `tool`, `objective`, and `sampling` sections for your domain, and set `"adapter": "my_tool"`.

**Machine-specific configs:** name them `*.local.json` (e.g. `harness_config.local.json`). That pattern is git-ignored, so local tool and data paths stay out of the repository.

---

## Environment Variables

| Variable | Default | Description |
|---|---|---|
| `ANTHROPIC_API_KEY` | — | API key for Anthropic or a compatible provider |
| `HARNESS_AI_MODE` | `api` | Set to `manual` to use file-based human/agent exchange instead of an API call |
| `HARNESS_API_FORMAT` | `anthropic` | Set to `openai` for OpenAI-compatible providers (ppq.ai, etc.) |
| `HARNESS_API_URL` | Anthropic or ppq.ai endpoint (see above) | Override the API endpoint URL |
| `HARNESS_MODEL` | `claude-sonnet-4-6` | Model name passed to the API |
| `HARNESS_AI_EXCHANGE_DIR` | `ai_exchange` | Directory for manual-mode request/response files |

---

## Database Schema

All results are stored in a tool-agnostic SQLite database.

| Table | Contents |
|---|---|
| `sweeps` | Each sampling campaign sweep (type, size, status, timestamps) |
| `scenarios` | Each individual simulation run |
| `inputs` | Parameter values for each scenario (one row per parameter) |
| `outputs` | Metric values for each scenario (one row per metric) |
| `findings` | PRIM analysis reports stored as JSON (one per sweep) |
| `ai_outputs` | AI interpretations and proposals (`kind` = `interpretation` / `proposal`), one row per call |

You can query the DB directly with any SQLite tool. Example:

```sql
-- Worst-performing scenarios
SELECT s.scenario_id, o.value AS resilience
FROM scenarios s
JOIN outputs o USING (scenario_id)
WHERE o.metric = 'overall_system_resilience'
ORDER BY o.value ASC
LIMIT 10;

-- Input weights for a specific scenario
SELECT parameter, value
FROM inputs
WHERE scenario_id = 42
ORDER BY CAST(parameter AS INTEGER);
```

---

## Demo: Bayesian Attack Network

The included `tools/bayes_sampler/` adapter connects to the Bayesian attack network sampler from the `bayes_sampler` project. It was used to validate the PRIM methodology across 30 randomly generated attack networks.

**What it simulates:** Monte Carlo sampling of a Bayesian network where each node is an attack step and edge probabilities govern how likely an attacker traverses each path. `Overall System Resilience` measures the fraction of runs where no exit node was reached.

**Input semantics (foothold-gated):** each input is a node ID, and its value `w` is written into that node's conditional probability table as follows:

| Parent state | P(node compromised) |
|---|---|
| Entry node (no parents) | `w` |
| At least one parent compromised | `w` |
| No parent compromised | `leak` (`adapter_config.leak`, default 0) |

An attacker therefore needs a foothold before progressing, and the network topology shapes the outcome. Earlier versions wrote `w` into every row regardless of parent state. That removed all parent dependence, and resilience depended only on the exit-node weights. Results produced before this change may not reproduce.

A useful consequence: an exit can never be compromised with probability above its own weight, so resilience is bounded below by `100 × Π(1 − w_exit)`. A scenario can only be critical if that floor is below the threshold. To study upstream effects, hold the exit weights in a band where the floor straddles the threshold.

**Bundled sampler:** the adapter includes the Bayesian attack network sampler and network generator in `tools/bayes_sampler/sampler/`, developed by Ross Gore (see [Acknowledgments](#acknowledgments) and the README in that folder). If `adapter_config.sampler_path` is omitted or empty, `run_model.sh` uses the bundled `headless_sampler.js`. Set it only to use a different sampler build. Node.js is required. `run_model.sh` also detects whether a sampler takes the extra MITRE attack-group argument (newer versions) and passes the right number of placeholder arguments.

**Paths in `adapter_config`:** relative paths that exist under the repository root (e.g. `tools/bayes_sampler/nets/net_local_02.json`) are resolved against it, so configs work from any working directory.

**Pre-configured for:** `net_28` (baseline resilience ~26%). net_28 itself is not included: point `network_template` at your copy, ideally in a `harness_config.local.json`. A bundled example network, `tools/bayes_sampler/nets/net_local_02.json`, is the one used in [the SME-context case study](docs/case_study_sme_context_bayes_sampler.md). New test networks can be generated with the bundled `sampler/netGen.py --function createRandAG`. Its exit count is random, so screen generated networks for a small number of exits: a network with many exits gives near-0% resilience almost everywhere and leaves nothing to analyze.

**Run the demo:**

```bash
python harness.py run \
  --config tools/bayes_sampler/harness_config.json \
  --db net28_demo.db \
  --sweeps 3
```

---

## How the AI Helps

| Phase | What Claude does |
|---|---|
| Onboarding (`new`) | Interviews the SME, generates `harness_config.json` from conversation |
| After each sweep | Interprets PRIM findings, labelling critical scenarios as consistent with or contradicting the SME's expectations |
| Follow-up planning | Proposes targeted sweep bounds, given its own interpretation, the top scenarios and the budget (not after the final sweep) |
| Chat (`chat`) | Answers free-form questions about results using the latest findings as context |

**Shared preamble.** Every interpretation, proposal and chat call uses the same system preamble:

1. **Role and tool:** what the harness does, the tool description and the critical metric.
2. **Model structure:** taken from the adapter's `describe_model()` hook when present. This covers entry and exit nodes, node titles and parents, input semantics and each node's element potential. It comes from the model itself, not from the SME.
3. **SME prior understanding:** `sme_context`, `inputs.sme_notes`, `surprise_definition` and `sme_expected_drivers`, labelled as **hypotheses to test, not facts**.
4. **How to use the SME context:** label each critical scenario CONSISTENT WITH or CONTRADICTS the SME's expectations, lead with the contradicting ones (they are the surprising findings), say plainly when the data contradicts the SME overall, and separate real effects from noise and artifacts.

The per-sweep findings (threshold rule, metrics, box, top scenarios) go in the user message. Both AI outputs are saved in the `ai_outputs` table.

The SME context never enters the PRIM math directly. Only the structured fields (`critical_*`, `element_potential`, `sme_expected_drivers`) affect the analysis.

The AI never modifies the tool, the adapter, or the DB directly. Its role is reasoning and communication — the structural pipeline runs with or without it.

---

## Project Structure

```
ms_harness/
├── harness.py              Entry point — Click CLI
├── requirements.txt
├── config/
│   └── harness_config.template.json   Documented config template
├── core/
│   ├── store.py            Tool-agnostic SQLite interface
│   ├── planner.py          LHS and targeted sweep design
│   ├── runner.py           Batch execution (parallel subprocesses; --workers/--timeout)
│   ├── analyzer.py         PRIM analysis and metrics
│   ├── sobol.py            Sobol' sensitivity analysis
│   ├── morris.py           Morris (elementary effects) screening
│   ├── conversation.py     Claude API via httpx, AI preamble, manual mode
│   ├── criticality.py      Shared frozen-tau criticality definition (analyzer + boundary)
│   ├── boundary.py         Decision-boundary discovery (boosted trees + logistic, stored in boundary_models)
│   ├── atlas.py            Layer-conditioned boundary atlas (sequential OOF conditioning, stored in atlas_layers)
│   └── sme_interview.py    Structured SME elicitation (harness.py sme)
├── docs/
│   ├── related_work_and_gap.md
│   ├── TWO_PHASE_STRATEGY.md       Two-phase critical scenario discovery strategy
│   ├── MORRIS_SCREENING.md         Morris screening — method, integration, validation
│   ├── TOOL_INTEGRATION.md         Guide to wiring up a new M&S tool (adapter contract, config, verification)
│   ├── SME_INTERVIEW.md           Structured SME elicitation (`harness.py sme`)
│   ├── BOUNDARY.md                Decision-boundary discovery: method, caveats, usage
│   ├── LAYER_ATLAS.md             Layer-conditioned boundary atlas: method, config, reference run
│   ├── case_study_sme_context_bayes_sampler.md   SME-context case study
│   └── case_study_data/    Case-study config, scenario CSV, AI prompts, analysis script
├── db/
│   ├── schema.sql          Database schema
│   └── *.db                Campaign DBs (git-ignored)
├── ai_exchange/            Manual-mode prompts/replies (git-ignored)
└── tools/
    └── bayes_sampler/      Demo adapter — Bayesian network sampler
        ├── sampler/            Bundled sampler (headless_sampler.js) and netGen.py
        ├── nets/               Example networks (net_local_02.json)
        ├── harness_config.json
        ├── harness_config.local.json   Machine-specific copy (git-ignored)
        ├── input_processor.py
        ├── output_processor.py
        └── run_model.sh
```

---

## Acknowledgments

The Bayesian attack network sampler (`headless_sampler.js`) and network generator (`netGen.py`) bundled in `tools/bayes_sampler/sampler/` were developed by **Ross Gore**, co-author and colleague on this work.
