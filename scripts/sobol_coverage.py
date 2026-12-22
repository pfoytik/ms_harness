"""Coverage study for the harness's Sobol' estimator + bootstrap CIs.

Truth: one big Saltelli design (N_ref) scored with high walker count.
Test:  R replicate designs at production settings, scored with the harness's
       own estimator (core.sobol._estimators / compute_indices).
Metric: does the 95% bootstrap CI contain the reference index? Pooled and
        per-input coverage for S1 and ST.

Usage: .venv/bin/python scripts/sobol_coverage.py
Writes results/sobol_coverage.json and prints a summary.
"""
import json
import sys
import time
import os
from multiprocessing import Pool

import numpy as np

MODE = sys.argv[1] if len(sys.argv) > 1 else "indep"  # "crn" | "indep"

sys.path.insert(0, '.')
from core.sobol import saltelli_matrices, _estimators, compute_indices  # noqa: E402
sys.path.insert(0, 'scripts')
from bnbn_sim import simulate  # noqa: E402

WORKERS = 8
D = 34
SPECS = [{"id": str(i + 1), "range": [-1.0, 1.0], "nominal": 0.0, "type": "float"} for i in range(D)]


def block_seeds(seed, block, n):
    if MODE == "crn":
        return [seed + i for i in range(n)]          # same stream-indices per block (common random numbers)
    return [seed + block * 1_000_003 + i for i in range(n)]  # independent noise per scenario


def eval_design(rows, n_walkers, seeds):
    out = np.empty(len(rows))
    noise = np.empty(len(rows))
    for i, row in enumerate(rows):
        deltas = {k: float(v) for k, v in zip([s["id"] for s in SPECS], row)}
        rng = np.random.default_rng(seeds[i])
        p = simulate(deltas, n_walkers=n_walkers, rng=rng)
        out[i] = 100.0 * p
        noise[i] = 100.0**2 * p * (1.0 - p) / n_walkers   # per-scenario inner-MC variance in percent^2
    return (out, noise)


def _eval_block(arg):
    mat, n_walkers, seeds = arg
    return eval_design(list(map(list, mat)), n_walkers, list(seeds))


def reference(n_ref=8192, m_ref=4000):
    scenarios, meta = saltelli_matrices(SPECS, n_ref, seed=987654321)
    N, D_ = meta["n_base"], meta["D"]
    keys = [s["id"] for s in SPECS]
    mats = [np.array([[s[k] for k in keys] for s in scenarios[o:o + N]]) for o in range(0, len(scenarios), N)]
    t0 = time.time()
    with Pool(WORKERS) as pool:
        outs = pool.map(_eval_block, [(m, m_ref, block_seeds(555, k, len(m))) for k, m in enumerate(mats)])
    fA, nA = outs[0]
    fB, nB = outs[1]
    fABs = [o[0] for o in outs[2:]]
    fABsN = [o[1] for o in outs[2:]]
    res, var_y = compute_indices(fA, fB, np.array(fABs), bootstrap=1000, seed=777)
    res_db, var_y_db = compute_indices(fA, fB, np.array(fABs), bootstrap=1000, seed=777,
                                       noiseA=nA, noiseB=nB, noiseABs=np.array(fABsN))
    print(f"reference done in {time.time()-t0:.0f}s  Var(Y)={var_y:.4f}  Var(Y) debiased={var_y_db:.4f}", flush=True)
    return {"s1": [r['s1'] for r in res], "st": [r['st'] for r in res],
            "db_s1": [r['s1'] for r in res_db], "db_st": [r['st'] for r in res_db],
            "var_y": var_y, "var_y_db": var_y_db, "n": N, "walkers": m_ref}


def one_replicate(args):
    rep_seed, n_base, m_walkers, boot = args
    scenarios, meta = saltelli_matrices(SPECS, n_base, seed=rep_seed)
    N, D_ = meta["n_base"], meta["D"]
    keys = [s["id"] for s in SPECS]
    mats = [np.array([[s[k] for k in keys] for s in scenarios[o:o + N]]) for o in range(0, len(scenarios), N)]
    seeds = [block_seeds(rep_seed, k, len(m)) for k, m in enumerate(mats)]
    outs = [eval_design(list(map(list, m)), m_walkers, seeds[k]) for k, m in enumerate(mats)]
    fA, nA = outs[0]
    fB, nB = outs[1]
    fABs = [o[0] for o in outs[2:]]
    fABsN = [o[1] for o in outs[2:]]
    res, var_y = compute_indices(fA, fB, np.array(fABs), bootstrap=boot, seed=12345)
    # noise-corrected (debias) on the SAME data; noise already tracked per scenario
    res_db, var_y_db = compute_indices(fA, fB, np.array(fABs), bootstrap=boot, seed=12345,
                                       noiseA=nA, noiseB=nB, noiseABs=np.array(fABsN))
    return {"seed": rep_seed, "n": N, "var_y": var_y,
            "s1": [r["s1"] for r in res], "s1_lo": [r["s1_lo"] for r in res], "s1_hi": [r["s1_hi"] for r in res],
            "st": [r["st"] for r in res], "st_lo": [r["st_lo"] for r in res], "st_hi": [r["st_hi"] for r in res],
            "dbc_s1": [r["s1"] for r in res_db], "dbc_s1_lo": [r["s1_lo"] for r in res_db],
            "dbc_s1_hi": [r["s1_hi"] for r in res_db], "dbc_st": [r["st"] for r in res_db],
            "dbc_st_lo": [r["st_lo"] for r in res_db], "dbc_st_hi": [r["st_hi"] for r in res_db]}


def main():
    t0 = time.time()
    print("Building reference...", flush=True)
    ref = reference()
    np.save(f"results/sobol_coverage_ref_{MODE}.npy",
            np.array([ref["s1"], ref["st"], ref["db_s1"], ref["db_st"]]))

    report = {"reference": {k: ref[k] for k in ("s1", "st", "db_s1", "db_st", "var_y", "var_y_db", "n", "walkers")},
              "configs": {}}
    for n_base in (128, 512):
        R = 100
        print(f"Running {R} replicates at N={n_base}, M=1000...", flush=True)
        t1 = time.time()
        with Pool(WORKERS) as pool:
            reps = pool.map(one_replicate, [(1000 + 17 * r, n_base, 1000, 1000) for r in range(R)])
        print(f"  {time.time()-t1:.0f}s", flush=True)
        s1_cov = np.mean([(r["s1_lo"][i] <= ref["s1"][i] <= r["s1_hi"][i])
                          for r in reps for i in range(D)])
        st_cov = np.mean([(r["st_lo"][i] <= ref["st"][i] <= r["st_hi"][i])
                          for r in reps for i in range(D)])
        s1_w = np.mean([r["s1_hi"][i] - r["s1_lo"][i] for r in reps for i in range(D)])
        st_w = np.mean([r["st_hi"][i] - r["st_lo"][i] for r in reps for i in range(D)])
        s1_bias = np.mean(np.stack([np.array(r["s1"]) - np.array(ref["s1"]) for r in reps]), axis=0)
        st_bias = np.mean(np.stack([np.array(r["st"]) - np.array(ref["st"]) for r in reps]), axis=0)
        per_input_s1 = [float(np.mean([r["s1_lo"][i] <= ref["s1"][i] <= r["s1_hi"][i] for r in reps])) for i in range(D)]
        per_input_st = [float(np.mean([r["st_lo"][i] <= ref["st"][i] <= r["st_hi"][i] for r in reps])) for i in range(D)]
        ref_st_db = np.array(ref["db_st"]); ref_s1_db = np.array(ref["db_s1"])
        ref_st_raw = np.array(ref["st"]);  ref_s1_raw = np.array(ref["s1"])
        dbc_st_cov_vs_raw = float(np.mean([r["dbc_st_lo"][i] <= ref_st_raw[i] <= r["dbc_st_hi"][i] for r in reps for i in range(D)]))
        dbc_st_cov = float(np.mean([r["dbc_st_lo"][i] <= ref_st_db[i] <= r["dbc_st_hi"][i] for r in reps for i in range(D)]))
        dbc_s1_cov = float(np.mean([r["dbc_s1_lo"][i] <= ref_s1_db[i] <= r["dbc_s1_hi"][i] for r in reps for i in range(D)]))
        dbc_st_w = float(np.mean([r["dbc_st_hi"][i] - r["dbc_st_lo"][i] for r in reps for i in range(D)]))
        dbc_bias = np.mean(np.stack([np.array(r["dbc_st"]) - np.array(ref["st"]) for r in reps]), axis=0)
        report.setdefault("raw", {})[str(n_base)] = reps
        report["configs"][str(n_base)] = {
            "replicates": R, "n_base": n_base, "walkers": 1000, "m_reference": ref["walkers"],
            "s1_coverage": float(s1_cov), "st_coverage": float(st_cov),
            "mean_s1_ci_width": float(s1_w), "mean_st_ci_width": float(st_w),
            "s1_bias_per_input": [float(x) for x in s1_bias],
            "st_bias_per_input": [float(x) for x in st_bias],
            "s1_cov_per_input": per_input_s1, "st_cov_per_input": per_input_st,
            "dbc_s1_coverage": dbc_s1_cov, "dbc_st_coverage": dbc_st_cov,
            "dbc_st_coverage_vs_raw_ref": dbc_st_cov_vs_raw,
            "dbc_st_ci_width": dbc_st_w,
            "dbc_st_bias_per_input": [float(x) for x in dbc_bias],
        }
        print(f"  S1 coverage {s1_cov:.3f}   ST coverage {st_cov:.3f}   "
              f"mean CI width s1={s1_w:.4f} st={st_w:.4f}", flush=True)
        print(f"  DBC S1 coverage {dbc_s1_cov:.3f}   ST coverage (vs debiased ref) {dbc_st_cov:.3f}   "
              f"(vs raw ref {dbc_st_cov_vs_raw:.3f})   mean ST CI width {dbc_st_w:.4f}", flush=True)

    with open(f"results/sobol_coverage_{MODE}.json", "w") as f:
        json.dump(report, f, indent=1)
    print(f"total {time.time()-t0:.0f}s -> results/sobol_coverage_{MODE}.json")


if __name__ == "__main__":
    main()
