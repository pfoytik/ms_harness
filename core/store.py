"""
Tool-agnostic SQLite interface for the MS Harness samples database.
"""

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(db_path: str) -> None:
    schema = Path(__file__).parent.parent / "db" / "schema.sql"
    conn = _connect(db_path)
    conn.executescript(schema.read_text())
    conn.commit()
    conn.close()


# ── Sweeps ────────────────────────────────────────────────────────────────────

def create_sweep(db_path: str, sweep_type: str, n_planned: int, notes: str = None) -> int:
    conn = _connect(db_path)
    cur = conn.execute(
        "INSERT INTO sweeps (sweep_type, n_planned, status, notes, created_at) VALUES (?,?,?,?,?)",
        (sweep_type, n_planned, "running", notes, _now()),
    )
    sweep_id = cur.lastrowid
    conn.commit()
    conn.close()
    return sweep_id


def complete_sweep(db_path: str, sweep_id: int, n_complete: int) -> None:
    conn = _connect(db_path)
    conn.execute(
        "UPDATE sweeps SET status=?, n_complete=?, completed_at=? WHERE sweep_id=?",
        ("complete", n_complete, _now(), sweep_id),
    )
    conn.commit()
    conn.close()


def list_sweeps(db_path: str) -> list[dict]:
    conn = _connect(db_path)
    rows = conn.execute("SELECT * FROM sweeps ORDER BY sweep_id").fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ── Scenarios ─────────────────────────────────────────────────────────────────

def create_scenario(db_path: str, sweep_id: int, inputs: dict | None = None) -> int:
    """Create a pending scenario row. If `inputs` is given, the planned inputs
    are stored in scenario_plan so the scenario can be resumed later."""
    conn = _connect(db_path)
    cur = conn.execute(
        "INSERT INTO scenarios (sweep_id, status, created_at) VALUES (?,?,?)",
        (sweep_id, "pending", _now()),
    )
    sid = cur.lastrowid
    if inputs is not None:
        conn.execute(
            "INSERT INTO scenario_plan (scenario_id, inputs_json) VALUES (?,?)",
            (sid, json.dumps({k: float(v) for k, v in inputs.items()})),
        )
    conn.commit()
    conn.close()
    return sid


def create_scenarios(db_path: str, sweep_id: int, scenarios: list[dict]) -> list[int]:
    """Create pending rows (with plans) for a whole design in one transaction,
    in design order."""
    conn = _connect(db_path)
    ids = []
    now = _now()
    for inputs in scenarios:
        cur = conn.execute(
            "INSERT INTO scenarios (sweep_id, status, created_at) VALUES (?,?,?)",
            (sweep_id, "pending", now),
        )
        ids.append(cur.lastrowid)
        conn.execute(
            "INSERT INTO scenario_plan (scenario_id, inputs_json) VALUES (?,?)",
            (cur.lastrowid, json.dumps({k: float(v) for k, v in inputs.items()})),
        )
    conn.commit()
    conn.close()
    return ids


def mark_scenario_failed(db_path: str, scenario_id: int, error: str) -> None:
    conn = _connect(db_path)
    conn.execute(
        "UPDATE scenarios SET status='failed', completed_at=? WHERE scenario_id=?",
        (_now(), scenario_id),
    )
    conn.execute(
        "INSERT INTO scenario_plan (scenario_id, inputs_json, attempts, last_error) "
        "VALUES (?, '{}', 1, ?) ON CONFLICT(scenario_id) DO UPDATE SET "
        "attempts = attempts + 1, last_error = excluded.last_error",
        (scenario_id, (error or "")[-4000:]),
    )
    conn.commit()
    conn.close()


def sweep_scenarios(db_path: str, sweep_id: int) -> list[dict]:
    """All scenarios of a sweep in design (scenario_id) order, with status and
    any stored plan: [{scenario_id, status, plan (dict|None), attempts, last_error}]."""
    conn = _connect(db_path)
    rows = conn.execute(
        "SELECT s.scenario_id, s.status, p.inputs_json, p.attempts, p.last_error "
        "FROM scenarios s LEFT JOIN scenario_plan p USING (scenario_id) "
        "WHERE s.sweep_id=? ORDER BY s.scenario_id", (sweep_id,)).fetchall()
    conn.close()
    out = []
    for r in rows:
        plan = json.loads(r["inputs_json"]) if r["inputs_json"] else None
        out.append({"scenario_id": r["scenario_id"], "status": r["status"],
                    "plan": plan or None, "attempts": r["attempts"] or 0,
                    "last_error": r["last_error"]})
    return out


def scenario_inputs(db_path: str, scenario_id: int) -> dict:
    """Recorded inputs of a completed scenario."""
    conn = _connect(db_path)
    rows = conn.execute("SELECT parameter, value FROM inputs WHERE scenario_id=?",
                        (scenario_id,)).fetchall()
    conn.close()
    return {r["parameter"]: r["value"] for r in rows}


def get_sweep(db_path: str, sweep_id: int) -> dict | None:
    conn = _connect(db_path)
    row = conn.execute("SELECT * FROM sweeps WHERE sweep_id=?", (sweep_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def update_sweep_notes(db_path: str, sweep_id: int, notes: str) -> None:
    conn = _connect(db_path)
    conn.execute("UPDATE sweeps SET notes=? WHERE sweep_id=?", (notes, sweep_id))
    conn.commit()
    conn.close()


def finding_for_sweep(db_path: str, sweep_id: int) -> dict | None:
    """Latest saved analysis report for a sweep, or None."""
    conn = _connect(db_path)
    row = conn.execute("SELECT report_json FROM findings WHERE sweep_id=? "
                       "ORDER BY finding_id DESC LIMIT 1", (sweep_id,)).fetchone()
    conn.close()
    return json.loads(row[0]) if row else None


def ai_outputs_for_sweep(db_path: str, sweep_id: int) -> dict:
    """Latest AI output of each kind for a sweep: {kind: content}."""
    conn = _connect(db_path)
    rows = conn.execute("SELECT kind, content FROM ai_outputs WHERE sweep_id=? "
                        "ORDER BY ai_output_id", (sweep_id,)).fetchall()
    conn.close()
    return {r["kind"]: r["content"] for r in rows}


def latest_unfinished_sweep(db_path: str) -> int | None:
    """Most recent sweep that is still 'running' or has non-complete scenarios."""
    conn = _connect(db_path)
    row = conn.execute(
        "SELECT sw.sweep_id FROM sweeps sw WHERE sw.status != 'complete' OR EXISTS ("
        " SELECT 1 FROM scenarios s WHERE s.sweep_id = sw.sweep_id AND s.status != 'complete')"
        " ORDER BY sw.sweep_id DESC LIMIT 1").fetchone()
    conn.close()
    return row[0] if row else None


def count_complete(db_path: str, sweep_id: int) -> int:
    conn = _connect(db_path)
    n = conn.execute("SELECT COUNT(*) FROM scenarios WHERE sweep_id=? AND status='complete'",
                     (sweep_id,)).fetchone()[0]
    conn.close()
    return n


def write_scenario_result(db_path: str, scenario_id: int,
                          inputs: dict, outputs: dict) -> None:
    conn = _connect(db_path)
    # A resumed scenario may have partial rows from an interrupted write.
    conn.execute("DELETE FROM inputs  WHERE scenario_id=?", (scenario_id,))
    conn.execute("DELETE FROM outputs WHERE scenario_id=?", (scenario_id,))
    conn.executemany(
        "INSERT INTO inputs (scenario_id, parameter, value) VALUES (?,?,?)",
        [(scenario_id, k, float(v)) for k, v in inputs.items()],
    )
    conn.executemany(
        "INSERT INTO outputs (scenario_id, metric, value) VALUES (?,?,?)",
        [(scenario_id, k, float(v)) for k, v in outputs.items()],
    )
    conn.execute(
        "UPDATE scenarios SET status=?, completed_at=? WHERE scenario_id=?",
        ("complete", _now(), scenario_id),
    )
    conn.commit()
    conn.close()


def load_sweep_data(db_path: str, sweep_id: int) -> tuple[list[dict], list[dict]]:
    """Return (inputs_rows, outputs_rows) for all complete scenarios in sweep."""
    conn = _connect(db_path)
    scenario_ids = [
        r[0] for r in conn.execute(
            "SELECT scenario_id FROM scenarios WHERE sweep_id=? AND status='complete'",
            (sweep_id,),
        ).fetchall()
    ]
    if not scenario_ids:
        conn.close()
        return [], []

    ph = ",".join("?" * len(scenario_ids))
    inputs = conn.execute(
        f"SELECT scenario_id, parameter, value FROM inputs WHERE scenario_id IN ({ph})",
        scenario_ids,
    ).fetchall()
    outputs = conn.execute(
        f"SELECT scenario_id, metric, value FROM outputs WHERE scenario_id IN ({ph})",
        scenario_ids,
    ).fetchall()
    conn.close()
    return [dict(r) for r in inputs], [dict(r) for r in outputs]


def first_lhs_sweep_id(db_path: str) -> int | None:
    """Earliest completed LHS sweep — the unbiased baseline for the critical threshold."""
    conn = _connect(db_path)
    row = conn.execute(
        "SELECT sweep_id FROM sweeps WHERE sweep_type='lhs' AND status='complete' "
        "ORDER BY sweep_id LIMIT 1"
    ).fetchone()
    conn.close()
    return row[0] if row else None


def load_all_data(db_path: str) -> tuple[list[dict], list[dict]]:
    """Return all complete scenario inputs and outputs across all sweeps."""
    conn = _connect(db_path)
    inputs = conn.execute(
        "SELECT i.scenario_id, i.parameter, i.value FROM inputs i "
        "JOIN scenarios s USING (scenario_id) WHERE s.status='complete'"
    ).fetchall()
    outputs = conn.execute(
        "SELECT o.scenario_id, o.metric, o.value FROM outputs o "
        "JOIN scenarios s USING (scenario_id) WHERE s.status='complete'"
    ).fetchall()
    conn.close()
    return [dict(r) for r in inputs], [dict(r) for r in outputs]


# ── Findings ──────────────────────────────────────────────────────────────────

def save_finding(db_path: str, sweep_id: int, report: dict) -> int:
    conn = _connect(db_path)
    cur = conn.execute(
        "INSERT INTO findings (sweep_id, report_json, created_at) VALUES (?,?,?)",
        (sweep_id, json.dumps(report), _now()),
    )
    fid = cur.lastrowid
    conn.commit()
    conn.close()
    return fid


# ── Boundary models ───────────────────────────────────────────────────────────

def save_boundary_model(db_path: str, record: dict) -> int:
    conn = _connect(db_path)
    cur = conn.execute(
        """INSERT INTO boundary_models
           (created_at, scope, metric, direction, tau, tau_source,
            n_samples, n_critical, base_rate,
            metrics_json, importances_json, terms_json, params_json, config_json)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (_now(), record["scope"], record["metric"], record["direction"],
         record["tau"], record["tau_source"], record["n_samples"],
         record["n_critical"], record["base_rate"],
         json.dumps({"model": record.get("model"), "metrics": record["model_metrics"],
                    "lr": record["lr_metrics"]}),
         json.dumps(record["importances"]),
         json.dumps({"coefficients": record["lr_coefficients"],
                     "intercept": record["lr_intercept"],
                     "active_inputs": record["active_inputs"]}),
         json.dumps(record["params"]),
         json.dumps({"lhs_only": record.get("lhs_only"), "seed": record.get("seed"),
                     "model": record.get("model")})),
    )
    bid = cur.lastrowid
    conn.commit()
    conn.close()
    return bid


def latest_boundary_model(db_path: str) -> dict | None:
    conn = _connect(db_path)
    row = conn.execute(
        "SELECT * FROM boundary_models ORDER BY boundary_id DESC LIMIT 1"
    ).fetchone()
    conn.close()
    if not row:
        return None
    d = dict(row)
    for key in ("metrics_json", "importances_json", "terms_json", "params_json", "config_json"):
        d[key[:-5]] = json.loads(d.pop(key))
    return d


def save_ai_output(db_path: str, sweep_id: int, kind: str, content: str) -> int:
    conn = _connect(db_path)
    cur = conn.execute(
        "INSERT INTO ai_outputs (sweep_id, kind, content, created_at) VALUES (?,?,?,?)",
        (sweep_id, kind, content, _now()),
    )
    oid = cur.lastrowid
    conn.commit()
    conn.close()
    return oid


def load_latest_finding(db_path: str) -> dict | None:
    conn = _connect(db_path)
    row = conn.execute(
        "SELECT report_json FROM findings ORDER BY finding_id DESC LIMIT 1"
    ).fetchone()
    conn.close()
    return json.loads(row[0]) if row else None


def db_summary(db_path: str) -> dict:
    conn = _connect(db_path)
    n_sweeps   = conn.execute("SELECT COUNT(*) FROM sweeps").fetchone()[0]
    n_complete = conn.execute("SELECT COUNT(*) FROM scenarios WHERE status='complete'").fetchone()[0]
    n_pending  = conn.execute("SELECT COUNT(*) FROM scenarios WHERE status='pending'").fetchone()[0]
    n_failed   = conn.execute("SELECT COUNT(*) FROM scenarios WHERE status='failed'").fetchone()[0]
    n_findings = conn.execute("SELECT COUNT(*) FROM findings").fetchone()[0]
    conn.close()
    return {
        "sweeps": n_sweeps,
        "scenarios_complete": n_complete,
        "scenarios_pending": n_pending,
        "scenarios_failed": n_failed,
        "findings": n_findings,
    }


def latest_sweep_of_type(db_path: str, sweep_type: str):
    """Return the sweep_id of the most recent sweep of the given type, or None."""
    conn = _connect(db_path)
    row = conn.execute(
        "SELECT sweep_id FROM sweeps WHERE sweep_type=? ORDER BY sweep_id DESC LIMIT 1",
        (sweep_type,),
    ).fetchone()
    conn.close()
    return row[0] if row else None


def save_atlas_run(db_path: str, result: dict) -> str:
    """Persist one layer-atlas run; returns the shared run_id."""
    import uuid
    run_id = uuid.uuid4().hex[:12]
    conn = _connect(db_path)
    for r in result["layers"]:
        conn.execute(
            """INSERT INTO atlas_layers
               (run_id, created_at, scope, metric, direction, tau, tau_source,
                band_lo, band_hi, lhs_only, seed,
                layer_index, name, members_json, n, n_critical, base_rate,
                metrics_json, uncertain_share, top2_json, importances_json)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (run_id, _now(), result["scope"], result["metric"], result["direction"],
             result["tau"], result["tau_source"], result["band"][0], result["band"][1],
             int(result.get("lhs_only", False)), result.get("seed", 12345),
             r["layer_index"], r["name"], json.dumps(r["members"]),
             r["n"], r["n_critical"], r["base_rate"],
             json.dumps({k: r[k] for k in
                         ("roc_auc", "pr_auc", "balanced_accuracy", "brier", "log_loss", "cv_folds")}
                        | ({"cumulative": True} if result.get("cumulative") else {})),
             r["uncertain_share"], json.dumps(r["top2"]), json.dumps(r["importances"])),
        )
    conn.commit()
    conn.close()
    return run_id
