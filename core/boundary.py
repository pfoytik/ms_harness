"""Decision-boundary discovery.

Fits an empirical boundary between critical and non-critical scenarios, on the
same frozen tau the rest of the harness uses (see core/criticality.py), so the
boundary is always drawn against the same definition of "critical" as PRIM,
Sobol and the findings ledger.

Two complementary views are produced:

1. A gradient-boosting classifier (HistGradientBoosting; class-weighted,
   stratified CV) answering "which inputs carry the boundary?" — permutation
   importances, plus honest cross-validated metrics (ROC AUC, PR AUC, balanced
   accuracy, Brier) with a majority-class baseline for calibration. RandomForest
   RandomForest remains available via model="rf".
   Targeted sweeps oversample criticals, so for an unbiased view pass
   lhs_only=True.

2. A logistic model with pairwise interaction terms on the dominant inputs,
   answering "what is the shape of the boundary?" — signed, standardized
   coefficients (mains + interactions), e.g. MMMBT × response_curve.

Also reports the "uncertainty band": the share of scenarios whose out-of-fold
predicted probability of being critical lands in [0.35, 0.65]. That band is
where small input changes flip the outcome — the analogue of the 50/50 zone in
classification boundary fitting.

scikit-learn is required (pip install scikit-learn); the module imports it
lazily and raises BoundaryError otherwise. Nothing here is imported until you
ask for a boundary analysis.
"""

import json
from datetime import datetime, timezone

import numpy as np

from core.store import load_all_data, load_sweep_data, first_lhs_sweep_id
from core.criticality import critical_also_mask, resolve_tau


class BoundaryError(RuntimeError):
    """Expected, user-actionable failure (no data, too few positives, missing sklearn)."""


def _load_matrix(db_path, lhs_only):
    if lhs_only:
        sid = first_lhs_sweep_id(db_path)
        if sid is None:
            raise BoundaryError("--lhs-only requested but no completed LHS sweep exists in this DB")
        scope = f"lhs sweep {sid}"
        in_rows, out_rows = load_sweep_data(db_path, sid)
    else:
        scope = "all sweeps"
        in_rows, out_rows = load_all_data(db_path)
    if not in_rows:
        raise BoundaryError("No complete scenarios found in this DB")
    return scope, in_rows, out_rows


def _pivot(in_rows, out_rows, metric):
    scenario_ids = sorted({r["scenario_id"] for r in in_rows})
    params = sorted({r["parameter"] for r in in_rows})

    inp_map = {}
    for r in in_rows:
        inp_map.setdefault(r["scenario_id"], {})[r["parameter"]] = r["value"]
    out_map = {}
    for r in out_rows:
        out_map.setdefault(r["scenario_id"], {})[r["metric"]] = r["value"]

    valid = [sid for sid in scenario_ids if metric in out_map.get(sid, {})]
    X = np.array([[inp_map[sid].get(p, 0.5) for p in params] for sid in valid], dtype=float)
    y_raw = np.array([out_map[sid][metric] for sid in valid], dtype=float)
    return params, X, y_raw, valid, out_map


def binarize_inputs(config, params, X):
    """analysis.binary_inputs: {input: threshold}. Inputs that are really on/off
    switches (on iff value > threshold) are replaced by 0/1 before any
    boundary/atlas fit, so the classifier does not chase noise in the
    meaningless variation within each state. Returns (X, [binarized names])."""
    spec = (config.get("analysis") or {}).get("binary_inputs") or {}
    unknown = [p for p in spec if p not in params]
    if unknown:
        print(f"[boundary] warning: analysis.binary_inputs not in the data, ignored: {unknown}")
    done = [p for p in params if p in spec]
    if done:
        X = X.copy()
        for p in done:
            j = params.index(p)
            X[:, j] = (X[:, j] > float(spec[p])).astype(float)
    return X, done


def jitter_binary(v, is_binary, rng):
    """Spread the points of a 0/1 input a little so figures show every run."""
    return v + rng.uniform(-0.04, 0.04, len(v)) if is_binary else v


def _labels(config, db_path, y, valid, out_map):
    """Critical labels: y >= tau, plus any run matching objective.critical_also
    (same rule as core.analyzer, so PRIM and the boundary agree)."""
    tau, tau_source = resolve_tau(config, db_path, y)
    forced, _ = critical_also_mask(config, valid, out_map, db_path)
    if config.get("objective", {}).get("criticality"):
        y_bin = forced.astype(int)
    else:
        y_bin = ((y >= tau) | forced).astype(int)
    n_forced_only = int((forced & ~(y >= tau)).sum()) if not config.get("objective", {}).get("criticality") else int(forced.sum())
    return tau, tau_source, y_bin, n_forced_only


def _fit(X, y_bin, params, seed, cv_folds, model_name="hist_gb"):
    try:
        from sklearn.ensemble import RandomForestClassifier
        from sklearn.linear_model import LogisticRegression
        from sklearn.model_selection import StratifiedKFold, cross_val_predict
        from sklearn.preprocessing import StandardScaler
        from sklearn.metrics import (roc_auc_score, average_precision_score,
                                     brier_score_loss, balanced_accuracy_score)
    except ImportError as e:
        raise BoundaryError(
            "boundary analysis requires scikit-learn (pip install scikit-learn)"
        ) from e

    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.inspection import permutation_importance

    def make_model(kind):
        if kind == "rf":
            return RandomForestClassifier(n_estimators=500, class_weight="balanced",
                                          random_state=seed, n_jobs=-1)
        if kind == "hist_gb":
            return HistGradientBoostingClassifier(
                max_iter=300, learning_rate=0.08, early_stopping=True,
                validation_fraction=0.15, class_weight="balanced", random_state=seed)
        raise BoundaryError(f"unknown model {kind!r} (choose from hist_gb, rf)")

    model = make_model(model_name)
    n, n_pos = X.shape[0], int(y_bin.sum())
    k = max(2, min(cv_folds, n_pos, n - n_pos))
    skf = StratifiedKFold(n_splits=k, shuffle=True, random_state=seed)

    oof = cross_val_predict(model, X, y_bin, cv=skf, method="predict_proba")[:, 1]
    model.fit(X, y_bin)

    maj = max(n_pos, n - n_pos) / n
    rf_metrics = {
        "roc_auc":            float(roc_auc_score(y_bin, oof)),
        "pr_auc":             float(average_precision_score(y_bin, oof)),
        "balanced_accuracy":  float(balanced_accuracy_score(y_bin, (oof >= 0.5).astype(int))),
        "brier":              float(brier_score_loss(y_bin, oof)),
        "majority_baseline":  float(maj),
        "cv_folds":           int(k),
        "oob_band_share":     float(np.mean((oof >= 0.35) & (oof <= 0.65))),
        "mean_p_critical":    float(oof[y_bin == 1].mean()) if n_pos else None,
        "mean_p_noncritical": float(oof[y_bin == 0].mean()),
    }

    perm = permutation_importance(model, X, y_bin, n_repeats=20,
                                  random_state=seed, scoring="roc_auc")
    importances = dict(sorted(zip(params, perm.importances_mean),
                              key=lambda kv: kv[1], reverse=True))

    # --- Logistic boundary on the dominant inputs, mains + pairwise products ---
    imp = np.array([importances[p] for p in params])
    imp = np.clip(imp, 0.0, None)
    order = np.argsort(-imp)
    cum = np.cumsum(imp[order])
    n_active = int(np.searchsorted(cum, 0.85) + 1)
    n_active = max(2, min(6, n_active, len(params)))
    active_idx = list(order[:n_active])
    active = [params[i] for i in active_idx]

    Xa = X[:, active_idx]
    Xs = StandardScaler().fit_transform(Xa)
    pair_terms = [(i, j) for i in range(len(active)) for j in range(i + 1, len(active))]
    mains_only = (1 + len(active) + len(pair_terms) > n / 3)
    if mains_only:
        pair_terms = []
    cols = list(range(len(active))) + []
    Phi = [Xs[:, i] for i in range(len(active))]
    names = list(active)
    for i, j in pair_terms:
        Phi.append(Xs[:, i] * Xs[:, j])
        names.append(f"{active[i]} × {active[j]}")
    Phi = np.column_stack(Phi)

    import warnings
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", category=FutureWarning)
        lr = LogisticRegression(C=1.0, class_weight="balanced",
                                max_iter=5000, random_state=seed)
        lr_oof = cross_val_predict(lr, Phi, y_bin, cv=skf, method="predict_proba")[:, 1]
        lr.fit(Phi, y_bin)
    lr_metrics = {
        "roc_auc": float(roc_auc_score(y_bin, lr_oof)),
        "pr_auc":  float(average_precision_score(y_bin, lr_oof)),
        "pairwise_terms": len(pair_terms),
        "mains_only": mains_only,
    }
    coefs = dict(zip(names, lr.coef_[0].tolist()))
    intercept = float(lr.intercept_[0])

    return {
        "model_metrics": rf_metrics,
        "lr_metrics": lr_metrics,
        "importances": importances,
        "estimator": model, "lr": lr,
        "active_inputs": active,
        "lr_coefficients": dict(sorted(coefs.items(), key=lambda kv: abs(kv[1]), reverse=True)),
        "lr_intercept": intercept,
        "oob_proba": oof,
    }


def analyze_boundary(db_path, config, *, lhs_only=False, min_samples=30,
                     min_positives=5, cv_folds=5, seed=12345, save=True,
                     model="hist_gb"):
    """Fit and report the criticality boundary. Raises BoundaryError on bad input."""
    obj = config["objective"]
    metric, direction = obj["critical_metric"], obj["critical_direction"]

    scope, in_rows, out_rows = _load_matrix(db_path, lhs_only)
    params, X, y_raw, valid, out_map = _pivot(in_rows, out_rows, metric)
    X, binarized = binarize_inputs(config, params, X)

    y = (100.0 - y_raw) if direction == "below" else y_raw
    if len(y) < min_samples:
        raise BoundaryError(f"only {len(y)} complete scenarios (need >= {min_samples})")

    tau, tau_source, y_bin, n_forced_only = _labels(config, db_path, y, valid, out_map)
    n_pos = int(y_bin.sum())
    if n_pos < min_positives:
        raise BoundaryError(
            f"only {n_pos} critical scenarios at tau={tau:.4g} ({tau_source}); "
            f"need >= {min_positives} to fit a boundary")

    fit = _fit(X, y_bin, params, seed, cv_folds, model)

    result = {
        "scope": scope, "metric": metric, "direction": direction,
        "tau": float(tau), "tau_source": tau_source,
        "n_samples": int(len(y)), "n_critical": n_pos,
        "critical_also": obj.get("critical_also") or [],
        "n_forced_only": n_forced_only,
        "binarized": binarized,
        "base_rate": float(n_pos / len(y)),
        "params": params,
        "model": model,
        "model_metrics": fit["model_metrics"], "lr_metrics": fit["lr_metrics"],
        "importances": fit["importances"],
        "lr_coefficients": fit["lr_coefficients"],
        "lr_intercept": fit["lr_intercept"],
        "active_inputs": fit["active_inputs"],
        "lhs_only": bool(lhs_only),
        "seed": seed,
    }
    if save:
        from core.store import save_boundary_model
        result["boundary_id"] = save_boundary_model(db_path, result)
    return result


def boundary_for_humans(result):
    """Compact ordered summary for CLI printing."""
    lines = []
    rf, lr = result["model_metrics"], result["lr_metrics"]
    lines.append(f"Boundary fit on {result['n_samples']} scenarios "
                 f"({result['n_critical']} critical, base rate {result['base_rate']:.1%}, "
                 f"tau={result['tau']:.4g} via {result['tau_source']})")
    if result.get("binarized"):
        lines.append(f"  binary (0/1) inputs: {', '.join(result['binarized'])}")
    if result.get("n_forced_only"):
        lines.append(f"  + {result['n_forced_only']} critical only via critical_also rules")
    lines.append(f"  scope: {result['scope']}  |  model: {result.get('model', 'hist_gb')}"
                 + ("" if result["lhs_only"] else
                    "  [includes targeted sweeps; pass --lhs-only for the unbiased view]"))
    lines.append(f"  classifier (CV k={rf['cv_folds']}): AUC {rf['roc_auc']:.3f} | "
                 f"PR-AUC {rf['pr_auc']:.3f} | bal-acc {rf['balanced_accuracy']:.3f} | "
                 f"Brier {rf['brier']:.3f} | majority baseline {rf['majority_baseline']:.3f}")
    lines.append(f"  uncertainty band [0.35,0.65]: {rf['oob_band_share']:.1%} of scenarios "
                 f"(out-of-fold)")
    lines.append(f"  logistic boundary (active: {', '.join(result['active_inputs'])}"
                 + ("; mains only" if lr["mains_only"] else "; mains + pairwise")
                 + f", AUC {lr['roc_auc']:.3f}):")
    for name, coef in list(result["lr_coefficients"].items())[:10]:
        lines.append(f"    {coef:+.3f}  {name}")
    lines.append(f"  intercept {result['lr_intercept']:+.3f}")
    top = list(result["importances"].items())[:8]
    lines.append("  top inputs (permutation importance): "
                 + ", ".join(f"{k} {v:.3f}" for k, v in top))
    return "\n".join(lines)



def render_figure(db_path, config, path, *, lhs_only=False, seed=12345, model="hist_gb"):
    """Scatter+ contour figure of the fitted boundary for the top input pairs.

    Requires matplotlib. Writes a PNG to `path`.
    """
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError as e:
        raise BoundaryError("figure rendering requires matplotlib (pip install matplotlib)") from e

    scope, in_rows, out_rows = _load_matrix(db_path, lhs_only)
    metric, direction = config["objective"]["critical_metric"], config["objective"]["critical_direction"]
    params, X, y_raw, valid, out_map = _pivot(in_rows, out_rows, metric)
    X, binarized = binarize_inputs(config, params, X)
    y = (100.0 - y_raw) if direction == "below" else y_raw
    tau, _, yb, _ = _labels(config, db_path, y, valid, out_map)
    fit = _fit(X, yb, params, seed, cv_folds=5, model_name=model)

    top = list(fit["importances"])[:3]
    pairs = [(top[i], top[j]) for i in range(len(top)) for j in range(i + 1, len(top))]
    fig, axes = plt.subplots(1, len(pairs), figsize=(6 * len(pairs), 5.2), squeeze=False)
    from sklearn.preprocessing import StandardScaler
    rng = np.random.default_rng(seed)
    for ax, (pa, pb) in zip(axes[0], pairs):
        ia, ib = params.index(pa), params.index(pb)
        ga, gb = np.linspace(X[:, ia].min(), X[:, ia].max(), 60), np.linspace(X[:, ib].min(), X[:, ib].max(), 60)
        GA, GB = np.meshgrid(ga, gb)
        grid = np.repeat(X.mean(axis=0, keepdims=True), GA.size, axis=0)
        grid[:, ia], grid[:, ib] = GA.ravel(), GB.ravel()
        P = fit["estimator"].predict_proba(grid)[:, 1].reshape(GA.shape)
        ax.contourf(GA, GB, P, levels=[0, .25, .5, .75, 1.0], cmap="RdYlGn_r", alpha=0.65)
        ax.contour(GA, GB, P, levels=[0.5], colors="k", linewidths=1.6)
        xa = jitter_binary(X[:, ia], pa in binarized, rng)
        xb = jitter_binary(X[:, ib], pb in binarized, rng)
        ax.scatter(xa[yb == 0], xb[yb == 0], s=14, c="#1a9850", edgecolor="k",
                   linewidth=0.3, label="not critical")
        ax.scatter(xa[yb == 1], xb[yb == 1], s=18, c="#d7301f", marker="x",
                   label="critical")
        ax.set_xlabel(pa); ax.set_ylabel(pb)
        ax.legend(loc="best", fontsize=8)
    fig.suptitle(f"Critical boundary (tau={tau:.4g}, {scope})")
    fig.tight_layout()
    fig.savefig(path, dpi=160)
    plt.close(fig)
    return path
