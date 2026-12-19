"""Prototype: Sobol-guided PRIM vs baseline PRIM on the same ensemble.

Compares, on the n=128 Sobol ensemble (db/sobol_bounded_logodds_n128.db):
  baseline          — PRIM on all 34 features
  guided_ci0        — PRIM restricted to features whose ST 95% CI excludes 0
  guided_top8       — PRIM restricted to top-8 features by ST
  guided_top12      — PRIM restricted to top-12 features by ST
  band              — PRIM on the contested exit band only (33+34 in [0.25, 1.0]),
                      Z recomputed in-band; box evaluated globally
  guided_ci0_band   — band-conditioned + CI-filtered features
Each variant is run with lambda (1.0, 0.0) pure severity and (0.5, 1.0) balanced.

Outputs a comparison table + JSON to results/results_sobol_guided_prim.json.
"""

import argparse
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import analyzer, sobol as sobol_mod  # noqa: E402

EXIT_IDS = ("33", "34")
BAND_LO, BAND_HI = 0.25, 1.0


def load_ensemble(db_path, config):
    sweep_id = 1
    metric = config["objective"]["critical_metric"]
    rows = analyzer.load_sweep_data(db_path, sweep_id)
    inp_rows, out_rows = rows
    inp_map, out_map = {}, {}
    for r in inp_rows:
        inp_map.setdefault(r["scenario_id"], {})[r["parameter"]] = r["value"]
    for r in out_rows:
        out_map.setdefault(r["scenario_id"], {})[r["metric"]] = r["value"]
    sids = sorted(s for s in out_map)
    params = sorted({r["parameter"] for r in inp_rows}, key=lambda s: int(s))
    X = np.array([[inp_map[s].get(p, 0.0) for p in params] for s in sids])
    y_raw = np.array([out_map[s][metric] for s in sids])
    return sids, params, X, y_raw


def evaluate(name, X, y, params_idx, sids, valid_mask, config, indices_by_name,
             lam1, lam2, subset_mask=None, feat_mask=None):
    """Run PRIM on (optionally) a subset of rows / feature list; score globally."""
    X_ = X[:, params_idx]
    if subset_mask is None:
        subset_mask = np.ones(len(y), dtype=bool)
    Xs = X_[subset_mask]
    ys = y[subset_mask]
    if feat_mask is not None:
        fidx = np.where(feat_mask)[0]
        Xs = Xs[:, fidx]
        names = [str(i) for i in fidx]
    else:
        names = [str(i) for i in range(X_.shape[1])]

    # SP from the FULL feature space, then subset rows
    potential_type = config["objective"]["element_potential"]
    all_names = [str(i) for i in range(X.shape[1])]
    potentials = analyzer._compute_potentials(potential_type, all_names, X, config)
    nominal = {n: X[:, j].mean() for j, n in enumerate(all_names)}

    def sp_for(rows):
        out = np.empty(len(rows))
        for k, row in enumerate(rows):
            d = {n: row[j] for j, n in enumerate(all_names)}
            out[k] = analyzer._scenario_potential(d, potentials, nominal, potential_type)
        return out

    sp_all = sp_for(X)
    sp_sub = sp_all[subset_mask]
    Z, _, _ = analyzer._surprise_scores(ys, sp_sub, lambda1=lam1, lambda2=lam2)
    box, meta = analyzer._prim(Xs, Z, names, alpha=config["sampling"]["alpha"],
                               n_min=config["sampling"]["min_box_support"])

    # Evaluate box globally — names are global parameter indices
    in_box = np.ones(len(y), dtype=bool)
    for nm, (lo, hi) in box.items():
        g = int(nm)
        if lo is not None:
            in_box &= X[:, g] >= lo
        if hi is not None:
            in_box &= X[:, g] <= hi

    tau = 100.0 - float(config["objective"]["critical_threshold"])  # y-scale
    crit = y >= tau
    prec = (in_box & crit).sum() / max(in_box.sum(), 1)
    br = analyzer._bias_ratio(in_box, crit, sp_all)
    ci = analyzer._completeness_index(in_box, crit, sp_all)
    return {
        "variant": name,
        "lambda": [lam1, lam2],
        "n_features": len(names),
        "box": {k: [None if v[0] is None else round(v[0], 3),
                    None if v[1] is None else round(v[1], 3)] for k, v in box.items()},
        "n_in_box": int(in_box.sum()),
        "coverage": round(in_box.sum() / len(y), 4),
        "precision": round(float(prec), 4),
        "bias_ratio": (None if br == float("inf") else round(float(br), 4)),
        "completeness": round(float(ci), 4),
        "n_critical": int(crit.sum()),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="db/sobol_bounded_logodds_n128.db")
    ap.add_argument("--config", default="tools/bayes_sampler/harness_config.bounded_logodds_25.json")
    ap.add_argument("--out", default="results/results_sobol_guided_prim.json")
    args = ap.parse_args()

    config = json.load(open(args.config))
    sids, params, X, y_raw = load_ensemble(args.db, config)
    y = 100.0 - y_raw  # higher = worse (attacker success)
    idx = {p: i for i, p in enumerate(params)}
    all_idx = np.arange(len(params))

    # Sobol ST per parameter from the saved sweep
    rep = sobol_mod.analyze_sweep(args.db, 1, config["objective"]["critical_metric"],
                                  bootstrap=1000, seed=12345)
    st = {r["parameter"]: r for r in rep["indices"]}
    missing = [p for p in params if p not in st]
    assert not missing, f"missing ST for {missing}"
    ci_excludes_0 = np.array([st[p]["st_lo"] > 0 for p in params])
    order = np.argsort([-st[p]["st"] for p in params])
    top8 = np.isin(all_idx, order[:8])
    top12 = np.isin(all_idx, order[:12])
    print("ST>0 features:", [params[i] for i in np.where(ci_excludes_0)[0]])
    print("top-8 by ST:", [params[i] for i in order[:8]])

    exit_sum = X[:, idx["33"]] + X[:, idx["34"]]
    band = (exit_sum >= BAND_LO) & (exit_sum <= BAND_HI)
    print(f"band scenarios: {band.sum()} / {len(band)}")

    results = []
    for lam in [(1.0, 0.0), (0.5, 1.0)]:
        results.append(evaluate("baseline", X, y, all_idx, sids, None, config, st, *lam))
        results.append(evaluate("guided_ci0", X, y, all_idx, sids, None, config, st,
                                *lam, feat_mask=ci_excludes_0))
        results.append(evaluate("guided_top8", X, y, all_idx, sids, None, config, st,
                                *lam, feat_mask=top8))
        results.append(evaluate("guided_top12", X, y, all_idx, sids, None, config, st,
                                *lam, feat_mask=top12))
        results.append(evaluate("band", X, y, all_idx, sids, None, config, st,
                                *lam, subset_mask=band))
        results.append(evaluate("band_ci0", X, y, all_idx, sids, None, config, st,
                                *lam, subset_mask=band, feat_mask=ci_excludes_0))

    Path(args.out).write_text(json.dumps(results, indent=2))
    hdr = f"{'variant':<14}{'λ':<10}{'#feat':>5}{'boxN':>6}{'cov':>6}{'prec':>7}{'BR':>7}{'CI':>6}"
    print("\n" + hdr)
    print("-" * len(hdr))
    for r in results:
        lam = f"{r['lambda'][0]},{r['lambda'][1]}"
        br = f"{r['bias_ratio']:.2f}" if r['bias_ratio'] is not None else "inf"
        print(f"{r['variant']:<14}{lam:<10}{r['n_features']:>5}{r['n_in_box']:>6}"
              f"{r['coverage']:>6.3f}{r['precision']:>7.3f}{br:>7}{r['completeness']:>6.3f}")


if __name__ == "__main__":
    main()
