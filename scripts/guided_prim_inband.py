"""Guided PRIM on the in-band 20k ensembles (proper contested-band definition).

Ensemble: exits ~ U(0.25, 1.0) each, node 32 = 0 (same design as
prim_band_test.py / exit_band study), seeds 777 and 424242, tau: resilience <= 25.

Variants (all evaluated against the same in-band ensemble):
  baseline        — PRIM on all 33 features
  top8 / top12    — top-k by ST from the n=256 Sobol run (exits included)
  top6_noexits    — top-6 by ST excluding the exits (33, 34)
  midladder       — hand-set {10,11,12,13} (+ optional 26) sanity check

Run with both lambda settings: (1.0, 0.0) severity, (0.5, 1.0) SP-weighted.
Usage: .venv/bin/python scripts/guided_prim_inband.py
"""

import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import analyzer, sobol as sobol_mod  # noqa: E402

CFG = "tools/bayes_sampler/harness_config.bounded_logodds_25.json"
ST_DB = "db/sobol_bounded_logodds_n256.db"
N_MIN, ALPHA = 50, 0.05


def load_band(seed):
    d = np.load(f"results/results_prim_band_seed{seed}.npz")
    nodes = [str(i) for i in range(1, 35) if str(i) in d]
    X = np.column_stack([d[n] for n in nodes])
    res = d["res"]
    y = 100.0 - res
    return X, y, nodes


def sp_series(X, nodes, config):
    potential_type = config["objective"]["element_potential"]
    potentials = analyzer._compute_potentials(potential_type, nodes, X, config)
    nominal = {n: X[:, j].mean() for j, n in enumerate(nodes)}
    out = np.empty(len(X))
    for k, row in enumerate(X):
        d = {n: row[j] for j, n in enumerate(nodes)}
        out[k] = analyzer._scenario_potential(d, potentials, nominal, potential_type)
    return out


def run_prim(X, y, nodes, feat_idx, sp, config, lam1, lam2):
    cols = [nodes[i] for i in feat_idx] if feat_idx is not None else list(nodes)
    Xl = X[:, feat_idx] if feat_idx is not None else X

    Z, _, _ = analyzer._surprise_scores(y, sp, lambda1=lam1, lambda2=lam2)
    box, meta = analyzer._prim(Xl, Z, cols, alpha=ALPHA, n_min=N_MIN)

    in_box = np.ones(len(y), dtype=bool)
    name_to_col = {n: i for i, n in enumerate(nodes)}
    for nm, (lo, hi) in box.items():
        g = name_to_col[nm]
        if lo is not None:
            in_box &= X[:, g] >= lo
        if hi is not None:
            in_box &= X[:, g] <= hi

    tau = 100.0 - float(config["objective"]["critical_threshold"])
    crit = y >= tau
    nb = int(in_box.sum())
    prec = float((in_box & crit).sum() / max(nb, 1))
    rec = float((in_box & crit).sum() / crit.sum())
    br = analyzer._bias_ratio(in_box, crit, sp)
    ci = analyzer._completeness_index(in_box, crit, sp)
    bp = {k: [None if v[0] is None else round(float(v[0]), 3),
              None if v[1] is None else round(float(v[1]), 3)] for k, v in box.items()}
    return {"lambda": [lam1, lam2], "features": cols, "n_feat": len(cols),
            "box": bp, "n_in_box": nb, "coverage_all": round(nb / len(y), 4),
            "precision": round(prec, 4), "recall_crit": round(rec, 4),
            "bias_ratio": (None if br == float("inf") else round(float(br), 4)),
            "completeness": round(float(ci), 4),
            "base_rate": round(float(crit.mean()), 4)}


def main():
    config = json.load(open(CFG))
    rep = sobol_mod.analyze_sweep(ST_DB, 1, config["objective"]["critical_metric"],
                                  bootstrap=1000, seed=12345)
    st_map = {r["parameter"]: r for r in rep["indices"]}
    order = sorted(st_map, key=lambda p: -st_map[p]["st"])  # node ids, best first
    print("ST ranking:", order)

    results = {}
    for seed in (777, 424242):
        X, y, nodes = load_band(seed)
        col_of = {n: i for i, n in enumerate(nodes)}
        print(f"computing SP for seed {seed} ...", flush=True)
        sp = sp_series(X, nodes, config)
        variants = {
            "baseline": None,
            "top8_st": [col_of[n] for n in order[:8]],
            "top12_st": [col_of[n] for n in order[:12]],
            "top6_noexits": [col_of[n] for n in [p for p in order if p not in ("33", "34")][:6]],
            "midladder": [col_of[n] for n in ["10", "11", "12", "13"]],
            "midladder26": [col_of[n] for n in ["10", "11", "12", "13", "26"]],
        }
        for lam in [(1.0, 0.0), (0.5, 1.0)]:
            for vname, fidx in variants.items():
                tag = f"seed{seed}/{vname}/lam{lam[0]}-{lam[1]}"
                print(f"running {tag} ...", flush=True)
                results[tag] = run_prim(X, y, nodes, fidx, sp, config, *lam)
                r = results[tag]
                print(f"   box={r['box']}  n={r['n_in_box']} prec={r['precision']:.3f} "
                      f"recall={r['recall_crit']:.3f} BR={r['bias_ratio']} CI={r['completeness']:.3f}",
                      flush=True)

    Path("results/results_guided_prim_inband.json").write_text(json.dumps(results, indent=2))
    print("\nsaved results/results_guided_prim_inband.json")


if __name__ == "__main__":
    main()
