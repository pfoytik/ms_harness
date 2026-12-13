"""Morris (elementary effects) global sensitivity screening.

Purpose: cheap dimension screen to run BEFORE Sobol/PRIM on large models.
Morris answers "which inputs are worth a closer look?" — it does not give
variance fractions (Sobol) or actionable rule boxes (PRIM).

Method (Morris 1991; Campolongo et al. 2007 for trajectory selection):
  * p-level grid per input (default 4), delta = p / (2(p-1)) in [0,1] units
  * r trajectories (default 20), each of D+1 points, one dimension perturbed
    per step, Campolongo-optimized spread over a candidate pool
  * per input: EE = mean of |f(x + Δe_i) − f(x)| / Δ  → μ* (overall influence)
    and σ = std(EE) (non-monotonicity / interactions)

Design is stored via sweep notes (like sobol.py) and rebuilt deterministically
on --analyze-only; scenarios are emitted trajectory by trajectory.
"""

import json
import sqlite3

import numpy as np


# ── Design generation ─────────────────────────────────────────────────────────

def _random_trajectory(D: int, delta: float, levels: int, rng: np.random.Generator) -> np.ndarray:
    grid = np.arange(levels) / (levels - 1)
    point = grid[rng.integers(0, levels, D)].copy()
    perm = rng.permutation(D)
    traj = [point.copy()]
    for d in perm:
        nxt = point.copy()
        step = delta if point[d] <= 0.5 else -delta
        nxt[d] = point[d] + step
        # clamp to grid bounds (shouldn't trigger for interior bases)
        nxt[d] = min(1.0, max(0.0, nxt[d]))
        traj.append(nxt.copy())
        point = nxt
    return np.array(traj)


def _traj_distance(a: np.ndarray, b: np.ndarray) -> float:
    # Campolongo et al. (2007): sum over all points/dims of |a - b|
    return float(np.abs(a - b).sum())


def _campolongo_select(pool: list[np.ndarray], r: int) -> list[int]:
    """Greedy max-spread selection of r trajectories from pool."""
    m = len(pool)
    if r >= m:
        return list(range(m))
    d = np.zeros((m, m))
    for i in range(m):
        for j in range(i + 1, m):
            d[i, j] = d[j, i] = _traj_distance(pool[i], pool[j])
    # seed with the farthest pair
    i0, j0 = np.unravel_index(np.argmax(d), d.shape)
    selected = [int(i0), int(j0)]
    while len(selected) < r:
        best_idx, best_score = None, -np.inf
        for k in range(m):
            if k in selected:
                continue
            score = sum(d[k, s] for s in selected)
            if score > best_score:
                best_score, best_idx = score, k
        selected.append(best_idx)
    return selected


def morris_design(input_specs: list[dict], trajectories: int = 20, levels: int = 4,
                  seed: int | None = None, pool_multiplier: int = 6):
    """Build the Morris design. Returns (scenarios, meta).

    Scenarios are normalized internally to [0,1]^D for the grid; values are
    scaled back into each input's [lo, hi] range for the simulator.
    Scenario emission order: trajectory-major (traj 0 pts 0..D, traj 1 ...).
    """
    D = len(input_specs)
    delta = levels / (2 * (levels - 1))
    rng = np.random.default_rng(seed)
    pool = [_random_trajectory(D, delta, levels, rng)
            for _ in range(max(trajectories * pool_multiplier, trajectories + 10))]
    chosen = _campolongo_select(pool, trajectories)
    trajs = [pool[i] for i in chosen]

    ids = [s["id"] for s in input_specs]
    lo = np.array([s["range"][0] for s in input_specs], dtype=float)
    hi = np.array([s["range"][1] for s in input_specs], dtype=float)

    scenarios = []
    for traj in trajs:
        for row in traj:
            scenarios.append({ids[j]: float(lo[j] + row[j] * (hi[j] - lo[j]))
                              for j in range(D)})
    meta = {"D": D, "trajectories": trajectories, "levels": levels,
            "delta": delta, "seed": seed, "pool_multiplier": pool_multiplier,
            "n_total": len(scenarios)}
    return scenarios, meta


# ── Analysis ──────────────────────────────────────────────────────────────────

def _elementary_effects(traj: np.ndarray, f: np.ndarray, D: int):
    """Return per-dimension EEs for one trajectory."""
    ees = [None] * D
    for k in range(D):
        d = int(np.argmax(np.abs(traj[k + 1] - traj[k])))  # the single moved dim
        step = traj[k + 1, d] - traj[k, d]
        ees[d] = (f[k + 1] - f[k]) / step
    return ees


def compute_indices(design: list[np.ndarray], f: np.ndarray, D: int,
                    bootstrap: int = 1000, seed: int = 12345) -> list[dict]:
    """mu*, sigma per parameter with bootstrap 95% CIs (resample trajectories)."""
    ees = np.array([_elementary_effects(t, f[i * (D + 1):(i + 1) * (D + 1)], D)
                    for i, t in enumerate(design)])  # (r, D)
    mu_star = np.mean(np.abs(ees), axis=0)
    sigma = ees.std(axis=0, ddof=1) if len(ees) > 1 else np.zeros(D)

    rng = np.random.default_rng(seed)
    boot = np.empty((bootstrap, D))
    r = len(ees)
    for b in range(bootstrap):
        idx = rng.integers(0, r, r)
        boot[b] = np.mean(np.abs(ees[idx]), axis=0)
    lo = np.percentile(boot, 2.5, axis=0)
    hi = np.percentile(boot, 97.5, axis=0)

    return [{"index": i, "mu_star": float(mu_star[i]),
             "mu_star_lo": float(lo[i]), "mu_star_hi": float(hi[i]),
             "sigma": float(sigma[i]),
             "sigma_over_mu": float(sigma[i] / mu_star[i]) if mu_star[i] > 0 else float("inf")}
            for i in range(D)]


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
                  trajectories: int = 20, levels: int = 4,
                  seed: int | None = None, pool_multiplier: int = 6,
                  bootstrap: int = 1000, bootstrap_seed: int = 12345,
                  input_specs: list[dict] | None = None) -> dict:
    """Compute Morris indices for a completed 'morris' sweep."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM sweeps WHERE sweep_id=?", (sweep_id,)).fetchone()
    meta = {}
    if row and row["notes"]:
        try:
            meta = json.loads(row["notes"]).get("morris", {})
        except (json.JSONDecodeError, TypeError):
            meta = {}
    conn.close()
    trajectories = int(meta.get("trajectories", trajectories))
    levels = int(meta.get("levels", levels))
    seed = meta.get("seed", seed)
    pool_multiplier = int(meta.get("pool_multiplier", pool_multiplier))

    if input_specs is None:
        raise ValueError("input_specs required (order must match scenario emission)")
    D = len(input_specs)

    # Rebuild the design deterministically and re-derive points in [0,1]^D
    delta = levels / (2 * (levels - 1))
    rng = np.random.default_rng(seed)
    pool = [_random_trajectory(D, delta, levels, rng)
            for _ in range(max(trajectories * pool_multiplier, trajectories + 10))]
    chosen = _campolongo_select(pool, trajectories)
    design = [pool[i] for i in chosen]

    ids = _scenario_ids_in_order(db_path, sweep_id)
    vals = _load_metric(db_path, ids, metric)
    missing = [sid for sid in ids if sid not in vals]
    if missing:
        return {"error": f"{len(missing)} of {len(ids)} scenarios have no '{metric}' output "
                         f"(first: {missing[:5]}). Morris needs the complete design."}
    expected = trajectories * (D + 1)
    if len(ids) != expected:
        return {"error": f"Sweep has {len(ids)} complete scenarios; expected {expected} "
                         f"(trajectories={trajectories}, D={D})."}

    f = np.array([vals[sid] for sid in ids], dtype=float)
    indices = compute_indices(design, f, D, bootstrap=bootstrap, seed=bootstrap_seed)
    conn = sqlite3.connect(db_path)
    names = [r[0] for r in conn.execute(
        "SELECT parameter FROM inputs WHERE scenario_id=? ORDER BY rowid", (ids[0],)).fetchall()]
    conn.close()
    if len(names) != D:
        names = [str(i) for i in range(D)]
    for i, d in enumerate(indices):
        d["parameter"] = names[i]
    indices.sort(key=lambda d: -d["mu_star"])
    keep = [d["parameter"] for d in indices if d["mu_star_lo"] > 0]
    return {
        "sweep_id": sweep_id,
        "metric": metric,
        "D": D,
        "trajectories": trajectories,
        "levels": levels,
        "n_total": len(ids),
        "bootstrap": bootstrap,
        "indices": indices,
        "keep": keep,
    }
