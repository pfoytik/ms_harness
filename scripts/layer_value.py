#!/usr/bin/env python3
"""
layer_value.py — layer-value diagnostic for boundary analysis.

Answers: "how many boundary layers does this model actually support, and
which strata earn one?" Estimates, for each candidate layer (a stratum of
inputs), the held-out value of adding it to the model, using 5-fold
out-of-fold (OOF) predictions from a HistGradientBoosting classifier.

This is a *diagnostic script*, not a harness subcommand: it reads a scenario
DB (read-only) that already contains a completed sweep. It does NOT
re-simulate anything.

Outputs
-------
- table on stdout (log-loss / AUC / PR-AUC / balanced accuracy / Brier /
  residual uncertain mass, i.e. share of OOF predictions in [0.35, 0.65],
  the model-disagreement band used elsewhere in the harness)
- optional JSON dump (--out-json) and scree figure (--figure)

Strata
------
`--strata` accepts an inline JSON object {layer_name: [input, ...]} or a path
to such a JSON file. With no argument, uses the net_local_02 preset:

  exits      33,34                (gate)
  near_exit  23-31                (exit-adjacent routing; contains node 26)
  mid_ladder 14-22                (middle of the graph)
  chokepoint 10-13                (narrow rung; known critical)
  entries    1-9,32               (sources; 32 is clamped in the in-band
                                    ensemble and silently dropped there)

Layers are added cumulatively in the order given (dict order / file order).
A stratum whose inputs are entirely absent from the DB is skipped with a
warning. The greedy pass (--greedy) additionally reports the order obtained
by repeatedly adding the stratum that most reduces OOF log-loss.

Criticality
-----------
By default a scenario is critical iff `metric <= threshold` (default:
overall_system_resilience <= 25, i.e. tau=25 on the "higher is worse"
internal scale used by core/boundary.py). Use --metric/--threshold/
--comparison to adapt. NOTE: the harness normally derives tau from config
(objective.critical_threshold / quantile); pass the matching numbers here if
your run used a different tau, and say so in any write-up.

Caveats
-------
- Single CV seed by default; rerun with --cv-seed 7 (and on an independent
  ensemble if you have one) before writing "layer X is dead" in stone.
- OOF metrics are subject to fold noise; treat <0.01 AUC deltas as ties.
- Residual uncertain mass is a property of this model class on this ensemble.
"""
import argparse, json, sys, time
from pathlib import Path

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import (average_precision_score, balanced_accuracy_score,
                             brier_score_loss, log_loss, roc_auc_score)
from sklearn.model_selection import StratifiedKFold, cross_val_predict

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from core.boundary import _load_matrix, _pivot  # noqa: E402

DEFAULT_STRATA = {
    "exits":      ["33", "34"],
    "near_exit":  [str(i) for i in range(23, 32)],
    "mid_ladder": [str(i) for i in range(14, 23)],
    "chokepoint": ["10", "11", "12", "13"],
    "entries":    [str(i) for i in range(1, 10)] + ["32"],
}

def parse_strata(arg):
    if arg is None:
        return dict(DEFAULT_STRATA)
    p = Path(arg)
    if p.exists():
        data = json.loads(p.read_text())
    else:
        data = json.loads(arg)
    if not isinstance(data, dict) or not all(isinstance(v, list) for v in data.values()):
        raise SystemExit("--strata must decode to {layer: [inputs]}")
    return {k: [str(x) for x in v] for k, v in data.items()}

def evaluate(X, y, feats_idx, cv, seed):
    Xs = X[:, feats_idx]
    clf = HistGradientBoostingClassifier(random_state=seed)
    p = cross_val_predict(clf, Xs, y, cv=cv, method="predict_proba")[:, 1]
    return {
        "n_features": len(feats_idx),
        "log_loss":   float(log_loss(y, p)),
        "auc":        float(roc_auc_score(y, p)),
        "pr_auc":     float(average_precision_score(y, p)),
        "brier":      float(brier_score_loss(y, p)),
        "bal_acc":    float(balanced_accuracy_score(y, p > 0.5)),
        "uncertain":  float(np.mean((p > 0.35) & (p < 0.65))),
    }

def fmt_row(label, m):
    return (f"{label:44s} ll={m['log_loss']:.4f} auc={m['auc']:.4f} "
            f"pr={m['pr_auc']:.4f} bal={m['bal_acc']:.3f} "
            f"uncertain={m['uncertain']:.3f}")

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", required=True, help="scenarios DB (read-only use)")
    ap.add_argument("--metric", default="overall_system_resilience")
    ap.add_argument("--threshold", type=float, default=25.0)
    ap.add_argument("--comparison", choices=["le", "ge"], default="le")
    ap.add_argument("--lhs-only", action="store_true", help="restrict to first LHS sweep (matches boundary fit)")
    ap.add_argument("--strata", help="JSON file or inline JSON {layer: [inputs]} (default: net_local_02 preset)")
    ap.add_argument("--cv-folds", type=int, default=5)
    ap.add_argument("--cv-seed", type=int, default=42)
    ap.add_argument("--greedy", action="store_true", help="also run greedy layer ordering from scratch")
    ap.add_argument("--out-json", help="write metrics dict here")
    ap.add_argument("--figure", help="write scree figure here (requires matplotlib)")
    args = ap.parse_args()

    t0 = time.time()
    scope, in_rows, out_rows = _load_matrix(args.db, args.lhs_only)
    params, X, y_raw, _, _ = _pivot(in_rows, out_rows, args.metric)
    y = (y_raw <= args.threshold).astype(int) if args.comparison == "le" else (y_raw >= args.threshold).astype(int)
    idx = {p: i for i, p in enumerate(params)}

    strata = parse_strata(args.strata)
    clean, dropped = {}, {}
    for k, v in strata.items():
        have = [f for f in v if f in idx]
        dropped[k] = [f for f in v if f not in idx]
        if have:
            clean[k] = have
        else:
            print(f"warning: stratum {k!r} has no inputs in DB -> skipped", flush=True)
    if not clean:
        raise SystemExit("no usable strata")
    for k, miss in dropped.items():
        if miss and k in clean:
            print(f"note: stratum {k!r} missing inputs {miss} (dropped)", flush=True)

    cv = StratifiedKFold(n_splits=args.cv_folds, shuffle=True, random_state=args.cv_seed)

    def run(feats):
        return evaluate(X, y, [idx[f] for f in feats], cv, args.cv_seed)

    print(f"n={len(y)} positives={int(y.sum())} ({y.mean():.1%}) metric={args.metric} "
          f"comparison={args.comparison} threshold={args.threshold}", flush=True)

    results, cum = {}, []
    for name, members in clean.items():
        cum = cum + members
        label = "+".join(clean)[:0]  # placeholder, replaced below
        label = "+".join(list(clean)[:len(results) + 1])
        results[label] = run(cum)
        results[label]["added"] = name
        print(fmt_row(label, results[label]), flush=True)

    greedy_order = None
    if args.greedy:
        remaining, inc, order = list(clean), [], []
        while remaining:
            best = (None, np.inf, None)
            for s in remaining:
                m = run(inc + clean[s])
                print(fmt_row(f"greedy[+{s}]", m), flush=True)
                if m["log_loss"] < best[1]:
                    best = (s, m["log_loss"], clean[s])
            order.append(best[0]); inc += best[2]; remaining.remove(best[0])
        greedy_order = order
        print("greedy order:", " -> ".join(order), flush=True)

    if args.out_json:
        Path(args.out_json).write_text(json.dumps(
            {"n": len(y), "positives": int(y.sum()), "metric": args.metric,
             "threshold": args.threshold, "comparison": args.comparison,
             "cv_folds": args.cv_folds, "cv_seed": args.cv_seed,
             "strata": clean, "canonical": results, "greedy_order": greedy_order},
            indent=1))

    if args.figure:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        labels = list(results)
        fig, axes = plt.subplots(1, 2, figsize=(12, 4.5))
        axes[0].plot(range(1, len(labels) + 1), [results[k]["uncertain"] for k in labels], "o-")
        axes[0].set_xticks(range(1, len(labels) + 1))
        axes[0].set_xticklabels([l.replace("+", "\n+") for l in labels], fontsize=8)
        axes[0].set_ylabel("OOF uncertain mass (P in [0.35, 0.65])")
        axes[0].set_title("Residual uncertainty vs layers added")
        axes[0].grid(alpha=0.3)
        axes[1].bar(range(1, len(labels) + 1), [results[k]["log_loss"] for k in labels])
        axes[1].set_xticks(range(1, len(labels) + 1))
        axes[1].set_xticklabels([l.replace("+", "\n+") for l in labels], fontsize=8)
        axes[1].set_ylabel("OOF log-loss")
        axes[1].set_title("Held-out log-loss by layer")
        axes[1].grid(axis="y", alpha=0.3)
        fig.tight_layout()
        fig.savefig(args.figure, dpi=150)
        print(f"figure saved to {args.figure}", flush=True)

    print(f"done in {time.time() - t0:.0f}s", flush=True)

if __name__ == "__main__":
    main()
