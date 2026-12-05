"""
Sobol' variance-based sensitivity analysis for harness sweeps.

Design notes
------------
* Saltelli/Jansen estimators over MATLAB-free numpy only.
* Ensembling: a sweep of type 'sobol' stores three blocks — A (N×D),
  B (N×D), then AB_i (A with column i replaced by B's, i=0..D-1) — in a
  single sweep, scenario rows created in that exact order.  Analysis
  reloads rows ordered by scenario_id, so creation order == matrix order.
* Sobol' indices are property of the *input distribution*; here the ranges
  come from the same input specs the harness already uses (config ranges),
  so indices are valid for "the bounded-log-odds ensemble," not universally.
* Complements PRIM: PRIM yields actionable boxes, Sobol yields attributed
  variance with bootstrap CIs. Report both.
"""

import json
import sqlite3

import numpy as np
from scipy.stats import qmc


# ── Sample generation ─────────────────────────────────────────────────────────

def saltelli_matrices(input_specs: list[dict], n_base: int, seed: int | None = None):
    """Build the Saltelli A/B/AB_i ensemble.

    Returns (scenarios, meta) where scenarios is a list of {param_id: value}
    dicts ordered as: A block (n_base), B block (n_base), then AB_i blocks
    (n_base each, i = 0..D-1). Total = n_base * (D + 2).
    """
    # Sobol' sequences are balanced at powers of two; round up.
    nb = 1 << int(np.ceil(np.log2(max(2, n_base))))
    D = len(input_specs)
    lo = np.array([s["range"][0] for s in input_specs], dtype=float)
    hi = np.array([s["range"][1] for s in input_specs], dtype=float)
    ids = [s["id"] for s in input_specs]

    unit = qmc.Sobol(d=2 * D, scramble=True, seed=seed).random(nb)
    A = lo + unit[:, :D] * (hi - lo)
    B = lo + unit[:, D:] * (hi - lo)

    scenarios = []

    def emit(mat):
        for row in mat:
            scenarios.append({ids[j]: float(row[j]) for j in range(D)})

    emit(A)
    emit(B)
    for i in range(D):
        ABi = A.copy()
        ABi[:, i] = B[:, i]
        emit(ABi)
    meta = {"n_base": int(nb), "D": D, "n_total": int(nb * (D + 2)),
            "requested_n": int(n_base)}
    return scenarios, meta


# ── Estimators ────────────────────────────────────────────────────────────────

def _estimators(fA, fB, fAB):
    """Saltelli (2010) first-order and Jansen total-order indices."""
    var = np.var(np.concatenate([fA, fB]), ddof=1)
    if var <= 0:
        return 0.0, 0.0
    s1 = float(np.mean(fB * (fAB - fA)) / var)
    st = float(0.5 * np.mean((fA - fAB) ** 2) / var)
    return s1, st


def compute_indices(fA, fB, fABs, bootstrap: int = 1000, seed: int = 12345):
    """Indices + bootstrap CIs.

    fA, fB : (N,) arrays; fABs : (D, N) array with one AB matrix per param.
    Returns list of dicts: {index, s1, s1_lo, s1_hi, st, st_lo, st_hi}.
    """
    fA = np.asarray(fA, dtype=float)
    fB = np.asarray(fB, dtype=float)
    fABs = np.asarray(fABs, dtype=float)
    D = fABs.shape[0]
    N = len(fA)

    s1 = np.zeros(D); st = np.zeros(D)
    for i in range(D):
        s1[i], st[i] = _estimators(fA, fB, fABs[i])

    boot = np.empty((bootstrap, D, 2))
    rng = np.random.default_rng(seed)
    for b in range(bootstrap):
        idx = rng.integers(0, N, N)
        a, bb = fA[idx], fB[idx]
        for i in range(D):
            boot[b, i, 0], boot[b, i, 1] = _estimators(a, bb, fABs[i][idx])

    out = []
    for i in range(D):
        out.append({
            "index": i,
            "s1": s1[i],
            "s1_lo": float(np.percentile(boot[:, i, 0], 2.5)),
            "s1_hi": float(np.percentile(boot[:, i, 0], 97.5)),
            "st": st[i],
            "st_lo": float(np.percentile(boot[:, i, 1], 2.5)),
            "st_hi": float(np.percentile(boot[:, i, 1], 97.5)),
        })
    return out, float(np.var(np.concatenate([fA, fB]), ddof=1))


# ── DB access ─────────────────────────────────────────────────────────────────

def _scenario_ids_in_order(db_path: str, sweep_id: int):
    conn = sqlite3.connect(db_path)
    rows = conn.execute(
        "SELECT scenario_id FROM scenarios WHERE sweep_id=? AND status='complete' "
        "ORDER BY scenario_id", (sweep_id,)).fetchall()
    conn.close()
    return [r[0] for r in rows]


def _load_metric(db_path: str, scenario_ids: list[int], metric: str) -> dict:
    conn = sqlite3.connect(db_path)
    ph = ",".join("?" * len(scenario_ids))
    rows = conn.execute(
        f"SELECT scenario_id, value FROM outputs WHERE metric=? AND scenario_id IN ({ph})",
        [metric, *scenario_ids]).fetchall()
    conn.close()
    return dict(rows)


def analyze_sweep(db_path: str, sweep_id: int, metric: str,
                  bootstrap: int = 1000, seed: int = 12345) -> dict:
    """Compute Sobol' indices for a completed 'sobol' sweep."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT * FROM sweeps WHERE sweep_id=?", (sweep_id,)).fetchone()
    meta = {}
    if row and row["notes"]:
        try:
            meta = json.loads(row["notes"]).get("sobol", {})
        except (json.JSONDecodeError, TypeError):
            meta = {}
    conn.close()

    ids = _scenario_ids_in_order(db_path, sweep_id)
    vals = _load_metric(db_path, ids, metric)
    missing = [sid for sid in ids if sid not in vals]
    if missing:
        return {"error": f"{len(missing)} of {len(ids)} scenarios have no '{metric}' output "
                         f"(first: {missing[:5]}). Sobol needs the complete ensemble."}

    y = np.array([vals[sid] for sid in ids], dtype=float)
    # Infer layout: notes if present, else D from count.
    D = meta.get("D")
    n_base = meta.get("n_base")
    if D is None:
        # try to infer: N = n_base*(D+2) with n_base a power of 2
        for cand in (1 << k for k in range(4, 16)):
            if len(y) % cand == 0 and (len(y) // cand) >= 2:
                D = len(y) // cand - 2
                n_base = cand
                break
        if D is None:
            return {"error": f"Cannot infer layout from {len(y)} scenarios; "
                             "run via 'harness.py sobol' so layout is stored in sweep notes."}
    expected = n_base * (D + 2)
    if len(y) != expected:
        return {"error": f"Sweep has {len(y)} complete scenarios; expected {expected} "
                         f"(n_base={n_base}, D={D}). Incomplete sweep?"}

    fA = y[:n_base]
    fB = y[n_base:2 * n_base]
    fABs = np.array([y[(2 + i) * n_base:(3 + i) * n_base] for i in range(D)])

    # parameter names from the first scenario's input rows
    conn = sqlite3.connect(db_path)
    names = [r[0] for r in conn.execute(
        "SELECT parameter FROM inputs WHERE scenario_id=? ORDER BY rowid",
        (ids[0],)).fetchall()]
    if len(names) != D:  # unexpected schema; fall back to positional labels
        names = [str(i) for i in range(D)]
    conn.close()

    indices, var_y = compute_indices(fA, fB, fABs, bootstrap=bootstrap, seed=seed)
    for i, d in enumerate(indices):
        d["parameter"] = names[i]
    indices.sort(key=lambda d: -d["st"])
    return {
        "sweep_id": sweep_id,
        "metric": metric,
        "n_base": n_base,
        "D": D,
        "n_total": len(y),
        "var_output": var_y,
        "bootstrap": bootstrap,
        "indices": indices,
    }
