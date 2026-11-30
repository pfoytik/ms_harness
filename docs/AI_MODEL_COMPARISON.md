# AI-Layer Model Comparison — Bayesian Case Study (net_local_02)

**Date:** 2026-11-28; Opus 5.5 addendum 2026-11-29 · **Protocol:** identical 3-sweep campaigns (200 LHS + 400 + 400 targeted, 1000 scenarios each, τ = median-based q0.5 ≈ 25–26%)
**Providers:** ppq (Claude) vs Maple TEE enclave, local proxy (all others). Zero marginal cost for Maple models.

## Headline numbers

| Metric | Claude-4.6 (ppq) | kimi-k3-1-pro | **inkling-2-small** | gpt-oss-120b |
|---|---|---|---|---|
| S1 box precision / CI | 1.00 / 0.749 | 1.00 / 0.927 | 1.00 / 0.778 | 1.00 / **0.935** |
| S2 (targeted) precision | 0.20 | 0.00 | **0.60** | 0.27 |
| S2 completeness | 0.340 | 0.000 | 0.503 | **0.636** |
| S3 precision / CI | 0.00 / 0.000 | 0.00 / 0.000 | 0.07 / 0.100 | 0.00 / 0.000 |
| New criticals found (S2+S3) | **274** | ~5 | 396 | 0 |
| AI call failures | 1 (504) | 1 (504) | **0** | **0** |
| Interpretation depth (chars) | 4.4k/2.9k/2.9k | 3.1k/2.8k/2.4k | 4.7k/**5.3k**/3.3k | 3.9k/3.8k/3.2k |

CI = completeness index. Criticals are cumulative after each sweep.

## Scientific personalities

- **Claude — the empirical anomaly-hunter.** Best mechanistic find: node 32 (zero element potential, direct edge to exit 33) driving top surprise scenarios → concrete SME action (verify edge 32→33 or harden node 32). Productive targeted sweeps. Weaknesses: never derived the feasibility bound; over-narrates beyond what 30 in-box scenarios support; sweep-3 failure misattributed purely to λ₂ tuning.
- **Kimi — the theorist.** Derived the key closed-form bound: single-compromise-chance semantics ⇒ attacker success ≤ w33+w34, so resilience ≤ 25.8% *requires* w33+w34 ≥ 0.742. Surprise can only be "unexpected route to an inevitable exit." Caught the λ₂=0 "surprising" labeling artifact. But then quarantined the node-32 lead (pinned 32 = 0) and spent its targeted sweeps on feasibility-boundary tests → ~0 yield. Honest self-diagnosis ("failed discovery run").
- **Inkling-2-small — the best scientist.** Independently derived the feasibility bound AND used it to design a feasible-but-surprising search region (exits 0.5–0.75, mid-graph elevated, 32 severed) → best targeted box (0.60 precision / 0.503 CI) and criticals with exit 33 as low as 0.104 (scenario 32), both exits ≤ 0.56 (scenarios 321/455). Central revision: **"exit hardening necessary but not sufficient"** — soft spot is the penultimate consolidation layer (23/25/15/21) + zero-potential 32→33 shortcut + node-34 asymmetry (protect 34 and its parent set 24/26/27/29/31 disproportionately). Only model to: flag the q0.5 threshold as barely discriminative, catch noise-adjacency of top scenarios, frame SME feedback as "revision, not rejection," and ask which real-world segments the nodes correspond to. Sweep 3 = self-designed sufficiency/necessity test → pathway failed exits-forced-low → honestly reported its own surprise as "mostly by construction" (paths_to_exit metric artifact + λ₂).
- **gpt-oss-120b — best baseline eye, worst targeted strategist.** Best S1 characterization (CI 0.935). Found scenario 45 (critical at 33 = 0.116, with 34 = 0.918) — real SME contradiction. But never derived the feasibility bound: its S2 proposal forced exits ≤ 0.05/0.1 (sum ≤ 0.15, impossible per the bound) → 0 new criticals in 800 targeted scenarios; then blamed "sampling density" and recommended 5–10k more runs (wrong fix). Also inverted the surprise polarity in S1 (called high-exit criticals "surprising" — they're the SME-*expected* mode; Kimi and Inkling both explicitly corrected this framing).

## Cross-cutting findings (paper-ready)

1. **The feasibility bound separates the field.** Models that derived w33+w34 ≥ 0.742 (Kimi, Inkling) designed viable searches; models that didn't (Claude, gpt-oss) burned targeted sweeps on impossible or lucky regions. Formal reasoning about model semantics → better exploration, independent of intelligence level.
2. **Scenario Potential manifests inside the AI layer.** Kimi's exploration stayed in high-potential (expert-intuitive) regions of search-strategy space and found nothing; Inkling/Claude's lower-potential moves (anomaly-chasing, designed tests) found the surprises. The bias the harness measures in scenarios also governs how the AI explores. n = 4 supporting cases.
3. **Consistent node-32 signal across independent models.** Claude (empirically), Kimi + Inkling (as metric-artifact audit), Inkling (as actionable shortcut) all flagged the zero-potential node with a direct exit edge. Independent convergence on the same structural discrepancy = strong candidate finding for SME review.
4. **Recommendation for the harness:** interpret with Inkling-class models, always run the paths_to_exit potential audit (node 32 case), replace q0.5 thresholds with domain thresholds, and consider a two-model AI layer (one interpreter, one proposer).

## Claude Opus 5.5 addendum (2026-11-29)

**Runs:** `kyla_opus55` and `kyla_opus_opt` via `./run_campaign.sh claude-opus-5.5 <db> ppq 3`, max_tokens 16384. Important: `kyla_opus_opt` was intended to use a new `tools/bayes_sampler/harness_config.opus_opt.json` with an absolute critical threshold, but `run_campaign.sh` was not given `CONFIG=...`, so both Opus runs used the default local config (`critical_threshold_quantile: 0.5`). The intended config was subsequently fixed to use `critical_threshold` (not `critical_threshold_absolute`), but the absolute-threshold run has **not** been executed yet.

**Observed behavior:** Opus 5.5 was a strong critic but not a strong recruiter of genuinely new criticals. It independently converged on the two central facts: (1) exit nodes dominate criticality — resilience is approximately `(1-w33)(1-w34)`, with the node 32→33 shortcut as an additional route; and (2) the `paths_to_exit` potential metric assigns node 32 ~zero potential, so shortcut-driven critical scenarios are mislabeled as "surprising." It argued that the SME's low-exit/low-mid-graph surprise hypothesis is effectively infeasible in this model (exits ≤0.3 imply resilience remains far above the critical threshold) and that the "surprises" found were mostly metric artifacts plus Monte-Carlo noise.

**Observed results (default local config, tau_raw ≈ 24–26):**
- `kyla_opus55`: 100/200 critical in sweep 1, 0 new in sweep 2, 15 in sweep 3 (115 cumulative). S2/S3 PRIM boxes had precision 0.0.
- `kyla_opus_opt`: 100/200 critical in sweep 1, 13 in sweep 2 (113/600 cumulative), 122 in sweep 3 (235/1000 cumulative). S2 precision ≈0.267 / CI ≈0.415 / bias ratio 0.0; S3 precision/CI 0.0.

**Interpretation cautions:**
- Opus confirmed the SME exit-bottleneck expectation, but the user's definition of surprise is *criticality not driven by the expected exit/near-exit bottleneck*. Opus did not prove no such surprises exist; it showed the current metric cannot identify them reliably.
- Opus underweighted/missed the earlier campaign's mid-ladder chokepoint signal (nodes 10–13), which remains the strongest candidate for genuinely unexpected critical drivers.
- To test genuinely surprising scenarios: clamp/ablate node 32 (or remove/rewire 32→33 in a model variant), keep exits in a feasible criticality band (~0.45–0.60, not ≤0.30), suppress or SME-score the near-exit rung, leave mid-ladder nodes free, and evaluate with R²/sensitivity — not just PRIM box precision.

## Absolute-threshold comparison (2026-11-29, τ = 10% resilience)

All three models were rerun under the same fixed `critical_threshold = 10.0` config (`tools/bayes_sampler/harness_config.abs10.json`): 200 LHS + 400 + 400 targeted scenarios, same local `net_local_02` network and PRIM settings. The objective is stricter than the q0.5 threshold used in earlier runs and isolates only extreme failures.

| Metric | Opus 5.5 (`kyla_opus_abs10`) | kimi-k3-1-pro (`kyla_maple_kimi3_abs10`) | inkling-2-small (`kyla_maple_inkling_abs10`) |
|---|---:|---:|---:|
| S1 critical | 39/200 | 41/200 | 50/200 |
| S1 PRIM precision / CI / bias | 0.767 / 0.743 / 1.36 | 0.800 / 0.556 / ∞ | 0.833 / 0.726 / 1.10 |
| S2 proposal | Exits 0.62–0.78; entries/node 32 ≤0.30 | Exits ≤0.20; node 32 ≤0.05; mid/late mostly low | Exits 0.55–0.85; saturate shared mid/late cut-set (12/13/16/17/19/22/26/27/29/31) |
| S2 new criticals | 0 | 0 | **223** |
| S2 PRIM precision / CI / bias | 0.0 / 0.0 / 1.0 | 0.0 / 0.0 / 1.0 | 0.133 / 0.375 / 0.0 |
| S3 proposal | Exits 0.85–1.00 | No usable AI proposal; PRIM-derived constraints | Clamp node 32 ≤0.02, exits ≤0.35/0.50, elevate 13/18/26/31, suppress 12/17 |
| S3 new criticals | **334** | 0 | 0 |
| S3 PRIM precision / CI / bias | 0.0 / 0.0 / 1.0 | 0.0 / 0.0 / 1.0 | 0.0 / 0.0 / 1.0 |
| Total criticals /1000 | **373** | 41 | 273 |

**Interpretation.** This τ=10 run sharply separates proposal quality from PRIM quality:

- **Opus** reasoned correctly that exit probability gates criticality and tested an “exits high enough, entries low” hypothesis in S2; it found 0 criticals. Its S3 proposal (exits 0.85–1.0) then found 334/400, but that is expected severe-failure sampling, not a surprising region.
- **Kimi** tested the boldest SME-surprise hypothesis (exits ≤0.2, node 32 suppressed, mid/late nodes low) and found **zero** critical scenarios. This supports the claim that low-exit/low-node criticality is absent in this model, but it is too extreme to discover feasible moderate-exit critical mass.
- **Inkling** proposed spreading risk across a correlated mid/late cut-set while keeping exits below ~0.85, and found **223/400 critical scenarios**. This shows substantial critical mass exists at sub-extreme exits when the shared bottleneck is activated. However, PRIM could not isolate it (13.3% precision, 37.5% CI, bias ratio 0.0), so this is a coarse discovery signal, not an actionable surprise region. Its S3 adversarial clamp found 0/400, consistent with the exit gate being necessary once node 32 is neutralized and exits are capped.

**Bottom line.** At τ=10, exit/bottleneck conditions remain necessary; low-exit criticality appears infeasible. Inkling produced the only meaningful targeted enrichment (223 criticals), but not an interpretable low-potential surprise box. Opus produced the largest raw critical count through conservative high-severity sampling; Kimi cleanly falsified the strongest “exits very low” hypothesis. None of the models produced a validated, SME-surprising critical region under paths_to_exit scoring.

Caveats: these counts are proposal-dependent and not a clean benchmark of model intelligence. S3 results are especially confounded by each model’s own S2 design. A fairer surprise test needs either (a) a corrected node-32/direct-edge potential or SME-defined expected drivers, or (b) a fixed counterfactual design: node 32 ≈ 0, exits held at ~0.45–0.60, near-exit rung suppressed/SME-scored, mid-ladder nodes free.

## Raw artifacts

- DBs: `db/kyla_demo.db` (Claude), `db/kyla_maple_kimi3`, `db/kyla_maple_inkling`, `db/kyla_maple_gptoss`, `db/kyla_opus55` and `db/kyla_opus_opt` (Opus 5.5; note: `kyla_opus_opt` used the default local config, not the intended absolute-threshold config), `db/kyla_opus_abs10`, `db/kyla_maple_kimi3_abs10`, `db/kyla_maple_inkling_abs10` (fixed τ=10 comparison)
- Extracted AI texts: `/tmp/{claude_all,kimi_all,inkling_all,gptoss_all}.txt` (copy to `docs/` before /tmp cleanup)
- Launcher: `./run_campaign.sh <model> <db> [ppq|maple] [sweeps]`

## Bounded log-odds runs (2026-11-29/30, tau = 25% fixed, config `tools/bayes_sampler/harness_config.bounded_logodds_25.json`)

**Motivation.** Earlier runs sampled node compromise probabilities i.i.d. uniform, which produces unrealistic CPTs (a node can flip to near-certain compromise regardless of parents). The bounded-log-odds variant perturbs the *original* net_local_02 CPTs by at most ±1.0 in log-odds, preserving the nominal network structure. Criticality threshold fixed at resilience <= 25% (`critical_threshold: 25.0`). All bounded runs below are complete; nothing is pending.

### Bounded AI campaigns (200 LHS + 400 + 400 targeted, 1000 scenarios each)

| Metric | Opus 5.5 (`kyla_opus_bounded25`) | kimi-k3-1-pro (`kyla_maple_kimi3_bounded25`) | inkling-2-small (`kyla_maple_inkling_bounded25`) |
|---|---:|---:|---:|
| Criticals — sweep 1 (LHS) | 22 | 24 | 24 |
| Criticals — sweep 2 | 0 | **66** | 0 |
| Criticals — sweep 3 | 0 | **7** | 0 |
| **Total /1000** | **22** | **97** | **24** |
| S1 PRIM box precision / CI | 0.633 / 0.538 | 0.733 / 0.609 | 0.633 / 0.696 |
| S2 PRIM precision / CI | 0.033 / 0.100 | 0.000 / 0.000 | 0.000 / 0.000 |
| S3 PRIM precision / CI | 0.000 / 0.000 | 0.000 / 0.000 | 0.000 / 0.000 |

(Counts use resilience <= 25; sweep findings report tau_raw = 25.0. ABOVE matches `findings` tables: 22 / 97 / 24.)

- **Kimi was the only model to enrich in targeted sweeps under the bounded model** (66 in S2, 7 in S3). Its S2 proposal held mid-network nodes 14/15/16/31 hardened and late-parent nodes 24/25/29 stressed, with exits 33/34 swept across their full range — explicitly to test whether direct exit perturbations drive criticality rather than the PRIM box or Monte Carlo noise. It found substantial critical mass, but PRIM could not isolate a box around it (S2/S3 precision 0.0), so again: real enrichment, no actionable region.
- **Opus and Inkling found nothing beyond LHS.** Opus's S2/S3 boxes had ~0 precision; Inkling likewise. Their BLL (bounded) proposals did not transfer.
- LHS base rates were nearly identical across models (22/24/24), i.e. ~11-12% of LHS scenarios are critical under bounded perturbations — a useful reference rate for the seed-replicate experiment below.

### Seeded LHS replicates (2000 scenarios each, no AI)

| Seed | Criticals (<=25) | Rate |
|---|---:|---:|
| 101 | 268 | 13.4% |
| 202 | 262 | 13.1% |
| 303 | 272 | 13.6% |

Highly repeatable (~13.4% overall). (Using strict < 25 instead of <= 25: 260 / 252 / 265.) Compare with the AI-campaign LHS rate of ~11-12% — consistent.

### Focused counterfactual arms (`bounded_three_part.db`, 3 arms x 300 per seed x 3 seeds = 2700 scenarios)

Node 32 left free; exits manipulated directly; near-exit rung (23-31) either free or suppressed (<= +0.2 log-odds); upstream (1-22, 32) either free or forced positive (stressed).

| Arm | n | min resilience | criticals (<=25) |
|---|---:|---:|---:|
| exits nominal (0), near free, upstream free | 900 | 26.1 | **0** |
| exits nominal (0), near suppressed, upstream stressed | 900 | 25.4 | **0** |
| exits hardened (-0.5..-1.0), near suppressed, upstream stressed | 900 | 36.4 | **0** |

Even the extreme arm (hardened exits + fully stressed upstream + suppressed near-exit rung) never produced a critical scenario; minimum observed resilience 25.4% across all 2700.

### Counterfactual pilot (2026-11-29, `counterfactual_pilot.db`)

Node 32 clamped to 0, near-exit nodes 23-31 <= 0.30, exits in the 0.45-0.60 feasibility band, six strata (exit band x mid-ladder 10-13 low/high), fixed tau=10: **0/2400 critical**. Medians dropped sharply with high mid-ladder (e.g. ~50 vs ~76 in the lowest exit band) but never approached threshold. Re-analysis at tau = 20/25/30 also yields 0 criticals (min observed 30.4%).

### Interpretation

1. **The exit gate is necessary, and nothing upstream substitutes for it.** Across the bounded AI campaigns, the seeded replicates, the 2700-scenario focused arms, and the 2400-scenario node-32-clamped pilot, no configuration with exits nominal or hardened produced a critical scenario. The mid-ladder (10-13) moves the resilience distribution but cannot push it under threshold on its own.
2. **The bounded model roughly halves the critical rate** vs the i.i.d. uniform sampling (~13% vs ~26% at tau~25), and makes the AI-targeted sweeps much less productive — only Kimi's exit-sweep design found anything, and PRIM could not localize it.
3. **No validated SME-surprising critical region emerged.** The strongest remaining candidate for a genuine (non-exit-gate, non-node-32-artifact) surprise signal remains the mid-ladder chokepoint observed in the original Claude campaign; the bounded experiments narrow but do not close that question, because the mid-ladder effect was real (medians shifted ~26 points) even though it never crossed threshold without exit participation.
4. **Methodological note:** counts in this section use resilience <= 25 (matching `critical_threshold: 25.0` and the harness `findings` tables). Strict < 25 counts are 260/252/265 for the three LHS replicates.

### Artifacts

- Bounded AI DBs: `db/kyla_opus_bounded25`, `db/kyla_maple_kimi3_bounded25`, `db/kyla_maple_inkling_bounded25`
- Seeded replicates: `db/bounded_lhs_seed101`, `db/bounded_lhs_seed202`, `db/bounded_lhs_seed303` (note: no `.db` extension)
- Focused arms: `db/bounded_three_part.db`; generator `scripts/run_bounded_focused.py`; driver `scripts/run_bounded_three_part.sh`
- Counterfactual pilot: `db/counterfactual_pilot.db`; generator `scripts/run_counterfactual_pilot.py`
- Configs: `tools/bayes_sampler/harness_config.bounded_logodds_25.json`, `harness_config.bounded_lhs_seed{101,202,303}.json`
