"""
Automated refutation checks for the findings ledger (Tier 0, increment 2).

Each check computes a measured effect and applies a PRE-REGISTERED pass/fail
rule. Nothing here decides "is the finding true" — only "did the refutation
attempt succeed or fail". Decisive results are recorded via core.findings.

Checks:
  ablate       - drop one constraint from a PRIM box; pass iff precision drops
                 >= min_delta (default 0.05). Supports claims of the form
                 "constraint X is load-bearing".
  replicate    - evaluate the finding's box on a held-out ensemble (the other
                 seed's npz); pass iff held-out precision >= fit precision -
                 max_drop AND >= base rate + min_lift.
  counterfactual - paired do()-clamp simulation of one node at two values;
                 pass iff the sign of the criticality-rate delta is consistent
                 across --seeds and the paired CI excludes 0.

All functions return a dict with at least: passed (bool), and the measured
quantities, suitable for finding_checks.detail_json.
"""

import json
import sys
from pathlib import Path

import numpy as np

ALL_NODES = [str(i) for i in range(1, 35)]
FEATS = [n for n in ALL_NODES if n != '32']  # 32 is the zero-potential shortcut
TAU = 25.0


def load_ensemble(npz_path: str):
    d = np.load(npz_path)
    res = d['res']
    X = np.array([d[n] for n in FEATS]).T
    crit = res <= TAU
    return X, crit, res


def eval_box(box: dict, X, crit):
    """box: {node: [lo, hi]}; None bounds are open. Returns (precision, coverage, n)."""
    feats = FEATS
    m = np.ones(len(X), dtype=bool)
    for node, (lo, hi) in box.items():
        j = feats.index(str(node))
        if lo is not None:
            m &= X[:, j] >= float(lo)
        if hi is not None:
            m &= X[:, j] <= float(hi)
    n = int(m.sum())
    if n == 0:
        return 0.0, 0.0, 0
    prec = float(crit[m].mean())
    cov = float(crit[m].sum() / crit.sum())
    return prec, cov, n


def ablate_check(box: dict, drop: str, ensemble: str, min_delta: float = 0.05) -> dict:
    X, crit, _ = load_ensemble(ensemble)
    prec_full, cov_full, n_full = eval_box(box, X, crit)
    sub = {k: v for k, v in box.items() if str(k) != str(drop)}
    if len(sub) == len(box):
        return {"passed": False, "error": f"node {drop} not in box", "box": box}
    prec_drop, cov_drop, n_drop = eval_box(sub, X, crit)
    delta = prec_full - prec_drop
    return {
        "passed": bool(delta >= min_delta),
        "drop_node": str(drop),
        "min_delta": min_delta,
        "precision_full": round(prec_full, 4),
        "precision_ablated": round(prec_drop, 4),
        "delta_precision": round(delta, 4),
        "coverage_full": round(cov_full, 4),
        "coverage_ablated": round(cov_drop, 4),
        "n_full": n_full,
        "n_ablated": n_drop,
        "base_rate": round(float(crit.mean()), 4),
        "ensemble": str(ensemble),
    }


def replicate_check(box: dict, fit_ensemble: str, holdout_ensemble: str,
                    max_drop: float = 0.10, min_lift: float = 0.05) -> dict:
    Xa, crita, _ = load_ensemble(fit_ensemble)
    Xb, critb, _ = load_ensemble(holdout_ensemble)
    prec_fit, cov_fit, n_fit = eval_box(box, Xa, crita)
    prec_ho, cov_ho, n_ho = eval_box(box, Xb, critb)
    base_ho = float(critb.mean())
    passed = (prec_ho >= prec_fit - max_drop) and (prec_ho >= base_ho + min_lift)
    return {
        "passed": bool(passed),
        "max_drop": max_drop,
        "min_lift": min_lift,
        "precision_fit": round(prec_fit, 4),
        "precision_holdout": round(prec_ho, 4),
        "precision_drop": round(prec_fit - prec_ho, 4),
        "base_rate_holdout": round(base_ho, 4),
        "lift_over_base": round(prec_ho - base_ho, 4),
        "coverage_fit": round(cov_fit, 4),
        "coverage_holdout": round(cov_ho, 4),
        "n_fit": n_fit,
        "n_holdout": n_ho,
        "fit_ensemble": str(fit_ensemble),
        "holdout_ensemble": str(holdout_ensemble),
    }


def counterfactual_check(node: str, node_hi: float, node_lo: float,
                         net: str, n: int = 2000, walkers: int = 1000,
                         seeds=(20261217, 20261218), tau: float = TAU,
                         band=(0.25, 1.0)) -> dict:
    """Paired do()-clamp of `node` at node_lo / node_hi inside the contested
    exit band. Pass iff sign(crit-rate delta) is consistent across seeds and
    the paired 95% CI excludes 0 in every seed."""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
    from bnbn_sim import simulate, ALL_NODES  # noqa: E402

    per_seed = []
    for seed in seeds:
        rng = np.random.default_rng(seed)
        scen = []
        for _ in range(n):
            d = {k: float(rng.uniform(-1, 1)) for k in ALL_NODES}
            lo, hi = band
            d['33'] = float(rng.uniform(lo, hi))
            d['34'] = float(rng.uniform(lo, hi))
            d['32'] = 0.0
            scen.append(d)
        lo_arr, hi_arr = [], []
        for i, d in enumerate(scen):
            wseed = 1000003 + i
            lo_arr.append(simulate({**d, node: node_lo}, n_walkers=walkers,
                                   rng=np.random.default_rng(wseed)))
            hi_arr.append(simulate({**d, node: node_hi}, n_walkers=walkers,
                                   rng=np.random.default_rng(wseed)))
        lo_arr, hi_arr = 100 * np.array(lo_arr), 100 * np.array(hi_arr)
        delta = hi_arr - lo_arr
        m = float(delta.mean())
        se = float(delta.std(ddof=1) / np.sqrt(len(delta)))
        ci = (m - 1.96 * se, m + 1.96 * se)
        crit_delta = float((hi_arr <= tau).mean() - (lo_arr <= tau).mean())
        per_seed.append({
            "seed": int(seed),
            "mean_delta_resilience": round(m, 3),
            "ci95": [round(ci[0], 3), round(ci[1], 3)],
            "ci_excludes_zero": bool(ci[0] > 0 or ci[1] < 0),
            "crit_rate_delta": round(crit_delta, 4),
            "sign": int(np.sign(m)),
        })

    signs = {s["sign"] for s in per_seed}
    sign_consistent = len(signs) == 1 and 0 not in signs
    all_ci_exclude = all(s["ci_excludes_zero"] for s in per_seed)
    return {
        "passed": bool(sign_consistent and all_ci_exclude),
        "node": str(node),
        "node_lo": node_lo,
        "node_hi": node_hi,
        "n_per_seed": n,
        "walkers": walkers,
        "tau": tau,
        "band": list(band),
        "per_seed": per_seed,
        "sign_consistent": bool(sign_consistent),
    }
