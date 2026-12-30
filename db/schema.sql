-- MS Harness — tool-agnostic samples database schema

CREATE TABLE IF NOT EXISTS sweeps (
    sweep_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    sweep_type   TEXT    NOT NULL,  -- 'lhs', 'targeted', 'manual'
    n_planned    INTEGER NOT NULL,
    n_complete   INTEGER DEFAULT 0,
    status       TEXT    DEFAULT 'pending',
    notes        TEXT,
    created_at   TEXT    NOT NULL,
    completed_at TEXT
);

CREATE TABLE IF NOT EXISTS scenarios (
    scenario_id  INTEGER PRIMARY KEY AUTOINCREMENT,
    sweep_id     INTEGER NOT NULL REFERENCES sweeps(sweep_id),
    status       TEXT    DEFAULT 'pending',
    created_at   TEXT    NOT NULL,
    completed_at TEXT
);

CREATE TABLE IF NOT EXISTS inputs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    scenario_id  INTEGER NOT NULL REFERENCES scenarios(scenario_id),
    parameter    TEXT    NOT NULL,
    value        REAL    NOT NULL
);

CREATE TABLE IF NOT EXISTS outputs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    scenario_id  INTEGER NOT NULL REFERENCES scenarios(scenario_id),
    metric       TEXT    NOT NULL,
    value        REAL    NOT NULL
);

CREATE TABLE IF NOT EXISTS findings (
    finding_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    sweep_id     INTEGER NOT NULL REFERENCES sweeps(sweep_id),
    report_json  TEXT    NOT NULL,
    created_at   TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS ai_outputs (
    ai_output_id INTEGER PRIMARY KEY AUTOINCREMENT,
    sweep_id     INTEGER REFERENCES sweeps(sweep_id),
    kind         TEXT    NOT NULL,  -- 'interpretation', 'proposal'
    content      TEXT    NOT NULL,
    created_at   TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_inputs_scenario  ON inputs(scenario_id);
CREATE INDEX IF NOT EXISTS idx_outputs_scenario ON outputs(scenario_id);
CREATE INDEX IF NOT EXISTS idx_scenarios_sweep  ON scenarios(sweep_id);

-- Findings lifecycle (Tier 0) — additive, does not touch existing tables
CREATE TABLE IF NOT EXISTS findings_ledger (
    finding_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    kind           TEXT NOT NULL,              -- 'prim_box' | 'counterfactual' | 'attribution' | 'manual'
    title          TEXT NOT NULL,
    claim          TEXT NOT NULL,              -- the falsifiable claim, one sentence
    status         TEXT NOT NULL DEFAULT 'proposed',  -- proposed|testing|confirmed|refuted|contested
    evidence_json  TEXT,                       -- attached evidence (box stats, deltas, CIs)
    provenance_json TEXT,                      -- model, config hash, seeds, db ref
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    resolved_at    TEXT
);

CREATE TABLE IF NOT EXISTS finding_checks (
    check_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    finding_id     INTEGER NOT NULL REFERENCES findings_ledger(finding_id),
    check_type     TEXT NOT NULL,              -- 'replicate' | 'ablate' | 'counterfactual' | 'model_swap' | 'manual'
    decisive       INTEGER NOT NULL DEFAULT 1, -- 1 = counts toward verdict, 0 = informational
    status         TEXT NOT NULL DEFAULT 'pending',  -- pending|pass|fail|inconclusive
    detail_json    TEXT,                       -- pre-registered rule + observed values
    created_at     TEXT NOT NULL,
    completed_at   TEXT
);

CREATE INDEX IF NOT EXISTS idx_finding_checks_finding ON finding_checks(finding_id);
CREATE INDEX IF NOT EXISTS idx_findings_ledger_status  ON findings_ledger(status);

-- Critical-scenario registry (increment 3): every critical scenario we observe,
-- deduplicated by input signature. Documentation layer, not a verdict layer.
CREATE TABLE IF NOT EXISTS critical_scenarios (
    cs_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    scenario_uid   TEXT NOT NULL UNIQUE,   -- sha1 of canonical (rounded) inputs
    sweep_id       INTEGER REFERENCES sweeps(sweep_id),
    source         TEXT NOT NULL DEFAULT 'sweep',  -- sweep|targeted|counterfactual|manual
    metric         TEXT,
    resilience     REAL,                   -- raw metric value at observation
    sp             REAL,                   -- scenario potential (if computed)
    z_score        REAL,
    in_box         INTEGER NOT NULL DEFAULT 0,
    inputs_json    TEXT NOT NULL,
    drivers_json   TEXT,                   -- e.g. SME drivers elevated vs nominal
    discovered_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_critical_scenarios_sweep ON critical_scenarios(sweep_id);
CREATE INDEX IF NOT EXISTS idx_critical_scenarios_res   ON critical_scenarios(resilience);

-- Resume support: each scenario's planned inputs are stored when the row is
-- created (inputs/outputs tables are still written only on completion), plus
-- the last error and attempt count, so 'harness.py resume' can re-run pending
-- and failed scenarios with their original IDs (design order is preserved).
CREATE TABLE IF NOT EXISTS scenario_plan (
    scenario_id  INTEGER PRIMARY KEY REFERENCES scenarios(scenario_id),
    inputs_json  TEXT    NOT NULL,
    attempts     INTEGER NOT NULL DEFAULT 0,
    last_error   TEXT
);

-- Decision-boundary models (boundary discovery): one row per analysis run.
-- The model itself is not serialized; the row records what was fit, on what
-- data, and how well it distinguished critical from non-critical scenarios.
CREATE TABLE IF NOT EXISTS boundary_models (
    boundary_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at    TEXT NOT NULL,
    scope         TEXT NOT NULL,          -- e.g. 'all sweeps' or 'lhs sweep 1'
    metric        TEXT NOT NULL,
    direction     TEXT NOT NULL,
    tau           REAL NOT NULL,
    tau_source    TEXT NOT NULL,
    n_samples     INTEGER NOT NULL,
    n_critical    INTEGER NOT NULL,
    base_rate     REAL NOT NULL,
    metrics_json   TEXT NOT NULL,         -- CV metrics for RF and LR
    importances_json TEXT NOT NULL,       -- RF importances, sorted desc
    terms_json      TEXT NOT NULL,        -- signed standardized LR terms (main + pairwise)
    params_json     TEXT NOT NULL,        -- parameter names used as columns
    config_json     TEXT                  -- caveats/options (lhs_only, cv folds, ...)
);

-- Layer-boundary atlas: one row per fitted layer per atlas run.
CREATE TABLE IF NOT EXISTS atlas_layers (
    atlas_layer_id  INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id          TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    scope           TEXT NOT NULL,
    metric          TEXT NOT NULL,
    direction       TEXT NOT NULL,
    tau             REAL NOT NULL,
    tau_source      TEXT NOT NULL,
    band_lo         REAL NOT NULL,
    band_hi         REAL NOT NULL,
    lhs_only        INTEGER NOT NULL,
    seed            INTEGER NOT NULL,
    layer_index     INTEGER NOT NULL,
    name            TEXT NOT NULL,
    members_json    TEXT NOT NULL,
    n               INTEGER NOT NULL,
    n_critical      INTEGER NOT NULL,
    base_rate       REAL NOT NULL,
    metrics_json    TEXT NOT NULL,   -- roc_auc, pr_auc, balanced_accuracy, brier, log_loss, cv_folds
    uncertain_share REAL NOT NULL,
    top2_json       TEXT NOT NULL,
    importances_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_atlas_layers_run ON atlas_layers(run_id);

CREATE TABLE IF NOT EXISTS campaigns (
    campaign_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL,
    config_json   TEXT NOT NULL,
    created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS campaign_arms (
    arm_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id   INTEGER NOT NULL REFERENCES campaigns(campaign_id),
    name          TEXT NOT NULL,
    sweep_id      INTEGER NOT NULL UNIQUE REFERENCES sweeps(sweep_id),
    quota         INTEGER NOT NULL,
    sampler_type  TEXT NOT NULL,
    sampler_json  TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'planned',
    created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS scenario_arms (
    scenario_id   INTEGER PRIMARY KEY REFERENCES scenarios(scenario_id),
    arm_id        INTEGER NOT NULL REFERENCES campaign_arms(arm_id),
    arm_name      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_scenario_arms_arm ON scenario_arms(arm_id);
