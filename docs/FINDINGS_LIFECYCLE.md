# Findings Lifecycle (design proposal)

Status: **proposal, not implemented.** Thin version first (record + auto-verdict, zero mandatory human steps), arbitration queue later if volume justifies it.

## Why

Findings today evaporate into chat and ad-hoc scripts. Example: node 26 was found, checked, and written up — but only because a human noticed it. A finding should be a durable, checkable object with provenance, or "what do we believe and why" is unanswerable six weeks later.

## Data model (SQLite, alongside existing tables)

```sql
CREATE TABLE findings (
  finding_id   INTEGER PRIMARY KEY,
  sweep_id     INTEGER REFERENCES sweeps(sweep_id),
  kind         TEXT NOT NULL,      -- 'prim_box' | 'critical_scenario' | 'attribution'
                                   -- | 'boundary' | 'counterfactual'
  title        TEXT NOT NULL,      -- one-line human summary
  claim        TEXT NOT NULL,      -- THE falsifiable statement, e.g.
                                   -- "dropping the 26≥-0.34 constraint from the sme_exits
                                   --  box costs ≥5% precision on fresh seeds"
  evidence     TEXT NOT NULL,      -- JSON: stats behind the claim (precisions, CIs, diffs)
  provenance   TEXT NOT NULL,      -- JSON: {model, harness_version, config_hash, seed,
                                   --  analyzer, author: 'agent:<model>'|'human:<id>'}
  status       TEXT NOT NULL DEFAULT 'proposed',
                                   -- proposed → testing → confirmed | refuted | contested
  verdict      TEXT,               -- JSON: per-check results + rule outcome
  created_at   TEXT NOT NULL,
  updated_at   TEXT NOT NULL
);
CREATE TABLE finding_checks (
  finding_id   INTEGER REFERENCES findings(finding_id),
  check_name   TEXT NOT NULL,      -- 'seed_replication' | 'ablation' | 'counterfactual' | 'model_swap'
  status       TEXT NOT NULL,      -- 'pass' | 'fail' | 'inconclusive'
  detail       TEXT,               -- JSON: seeds, deltas, CIs
  ran_at       TEXT NOT NULL
);
```

## Lifecycle

```
 proposed ──► testing ──► confirmed
                │    └──► refuted
                └──────► contested  → (optional) human arbitration → confirmed|refuted
```

- **proposed**: emitted by an analyzer (PRIM box, Sobol rank change, band boundary…). Nothing else required; emission is free.
- **testing**: the harness auto-builds refutation checks from `kind`:
  - `prim_box` → refit on 2–3 fresh seeds (IoU of boxes? precision drop?);
    ablate each constraint in turn (does precision collapse when the claimed-load-bearing constraint is dropped?)
  - `counterfactual` → re-run do()-clamp at 2 fresh seeds, require sign consistency + CI excludes 0
  - `attribution` (Sobol) → bootstrap CI replication; require ST sign + rank order stable
- **confirmed**: all *decisive* checks pass.
- **refuted**: any decisive check fails decisively (e.g., sign flip, ablation no-op).
- **contested**: mixed/inconclusive — the only state that may reach a human.

"Decisive" is defined per check (pre-registered thresholds, stored in `verdict`), not negotiated per case.

## What the operator sees

One new command:

```
$ harness.py findings                  # table: id, status, title, age, checks
$ harness.py findings --status contested
$ harness.py findings --show 12        # full claim, evidence, provenance, check log
```

Plus a weekly digest (`harness.py findings --digest 7d`) — counts by status, newly confirmed risks, contested items awaiting eyes. Glanceable, not a work queue.

## Tiering — start at Tier 0

| Tier | Human role | When |
|---|---|---|
| 0 | None routinely; reads digest whenever | now |
| 1 | Approves promotion confirmed→"accepted for action" | if stakeholders demand sign-off |
| 2 | Arbitrates contested only | once contested volume justifies |

## Worked example (real, from 2026-12-13)

Claim: *"Node 26 is load-bearing in the low-SP sme_exits box; removing its constraint costs ≥5% precision."*
- Evidence auto-attached: ablation deltas 0.091 (seed 777), 0.032 (seed 424242).
- Auto-checks: (a) counterfactual do(26=±1) sign replicates at fresh seeds → pass; (b) refit box on unseen seed → contains 26 with comparable precision → pass; (c) model-swap (inkling vs gpt-oss interpretation) → both flagged 26 → pass.
- Rule: ≥2 decisive checks pass, none fail → **confirmed (statistical)**. Human never touched it.
- Digest entry: "F-014 confirmed: node-26 load-bearing, SME box, 13:02, by inkling-2-small."

## Cost estimate

- Schema + `findings` CLI + emission in `analyzer.py` (PRIM results): ~0.5 day.
- 3 check implementations (replicate/ablate/counterfactual) reusing existing scripts: ~1–1.5 days.
- Digest + docs: ~0.5 day.

Total ~2–3 focused days. Tier 1/2 (arbitration UX) only if/when Tier 0 proves its value.

## Honest limits / non-goals

- Checks are only as strong as their reference distributions; a systematic model bias survives all of them (garbage model → confidently confirmed garbage).
- `model_swap` checks share LLM failure modes; never let an all-agent verdict override a human's explicit "I don't buy this."
- This does NOT decide actionability. It answers "is the claim statistically repeatable," not "should we harden node 26."
- Findings are per-campaign unless linked; cross-campaign roll-up (this node keeps reappearing) is a phase-2 feature, deliberately excluded.

## Guiding principle (owner, 2026-12-17)

Critical-scenario signal is weak by nature — the targets are rare. The job of
this ledger is to **document weak-potential criticals**, not to certify strong
ones. Goal: surface as many critical scenarios as possible, including ones that
cut against SME assumptions; explainability comes afterward. Consequences:

- "Refuted" never means discarded — refuted findings stay visible; they are
  data for the post-hoc explainability pass.
- Effect-size thresholds (min_lift etc.) are triage aids, not gatekeepers for
  recording a scenario. Weak lift ≠ worthless; it means "document it, flag it,
  keep exploring."
- The explainability layer ("why is THIS scenario critical, in SME-legible
  terms") is a first-class deliverable, still to be designed.

## Owner decisions (2026-12-17)

1. **Tier 0 approved to start.** No routine human involvement; digest-only.
2. **"Decisive" thresholds** — owner asked for clarification; these are the verdict
   cutoffs for the auto-verification checks (NOT the criticality criterion, which stays
   resilience ≤ 25). See below. Starting point: fixed defaults, revisited as we learn.
3. **Refuted findings stay visible** (struck through). Keep everything — we're still learning.
