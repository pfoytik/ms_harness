"""Layer-boundary atlas.

Sequential, conditioned boundary discovery: instead of fitting one global
boundary, fit one layer at a time *inside the uncertainty zone left by the
previous layers*. Layer 1 is fit on all scenarios; its out-of-fold (OOF)
predicted P(critical) defines a "yellow zone" (default P in [0.35, 0.65]);
layer 2 is fit only on scenarios in that zone; and so on. Each layer answers
"given everything upstream cannot decide, what does THIS layer contribute?"

This is the complement of `core.boundary` (one global fit) and of the scree /
layer-value analysis in `scripts/layer_value.py` (which adds layers
cumulatively on the *full* data). The atlas answers a different question:
which inputs resolve the residual ambiguity, and where.

Layer definitions come from config `boundary_atlas.layers` (explicit
[{"name": ..., "inputs": [...]}, ...], applied in listed order) or, if absent,
auto-derived from the network's topological depth strata (sinks first), via
`explore_groups`-style network resolution. Explicit layers are recommended
when meaningful names matter (e.g. net_local_02 exits/near-exit/mid_ladder/
chokepoint/entries).

Requires scikit-learn; imported lazily, raises AtlasError otherwise.
"""

import json
import time
from datetime import datetime, timezone

import numpy as np

from core.boundary import BoundaryError, _labels, _load_matrix, _pivot, binarize_inputs
from core.criticality import resolve_tau

DEFAULT_BAND = (0.35, 0.65)
MIN_ZONE = 60          # stop conditioning below this many scenarios
MIN_POS = 10           # need this many criticals in-zone to bother fitting


class AtlasError(RuntimeError):
    """Expected, user-actionable failure (bad config, no data, sklearn missing)."""


# ── stratification ────────────────────────────────────────────────────────────

def _load_graph(config):
    try:
        import networkx as nx
    except ImportError as e:  # pragma: no cover
        raise AtlasError("atlas auto layering requires networkx") from e
    net_path = (config.get("tool", {}).get("adapter_config", {})
                .get("network_template"))
    if not net_path:
        raise AtlasError("no network_template in config; set boundary_atlas.layers explicitly")
    import json as _json
    import os
    if not os.path.exists(net_path):
        alt = os.path.join(os.path.dirname(os.path.dirname(__file__)), net_path)
        if os.path.exists(alt):
            net_path = alt
        else:
            raise AtlasError(f"network file not found: {net_path}")
    with open(net_path) as f:
        net = _json.load(f)
    G = nx.DiGraph()
    for e in net["edges"]:
        G.add_edge(e["source"]["id"], e["target"]["id"])
    return G


def resolve_layers(config, params):
    """Ordered [(name, [params])] for the atlas. Explicit config wins."""
    cfg = config.get("boundary_atlas", {}) or {}
    layers = cfg.get("layers")
    if layers:
        out = []
        for i, spec in enumerate(layers):
            try:
                name = str(spec["name"]); members = [str(m) for m in spec["inputs"]]
            except (KeyError, TypeError) as e:
                raise AtlasError(f"boundary_atlas.layers[{i}] must be {{'name': str, 'inputs': [...]}}") from e
            members = [m for m in members if m in params]
            if members:
                out.append((name, members))
        if len(out) < 2:
            raise AtlasError("fewer than two non-empty layers after matching to DB parameters")
        return out
    # auto: topological depth strata, sinks (exits) first
    G = _load_graph(config)
    from core.groups import depth_strata_groups
    strata = depth_strata_groups(G, params)  # {d0..dk: [node ids]}
    if not strata:
        raise AtlasError("could not derive depth strata from the network")
    out = []
    for key in sorted(strata, key=lambda k: int(k[1:]), reverse=True):
        members = [m for m in strata[key] if m in params]
        if members:
            out.append((f"depth-{key}" + (" (sinks)" if key == max(strata) else ""), members))
    if len(out) < 2:
        raise AtlasError("auto layering produced < 2 layers; set boundary_atlas.layers explicitly")
    return out


# ── core fit ──────────────────────────────────────────────────────────────────

def run_atlas(db_path, config, *, lhs_only=False, band=DEFAULT_BAND, cv_folds=5,
              seed=12345, save=True, figure_path=None, layers_override=None,
              cumulative=None):
    """Fit the layer atlas. Returns a result dict (also saved if save=True).

    cumulative (default: boundary_atlas.cumulative, else False): layer k is fit
    on its own inputs PLUS every earlier layer's inputs, still only inside the
    zone the earlier layers left uncertain. Without it each layer sees only its
    own inputs, so effects that depend on an earlier layer (e.g. a closure that
    matters only in heavy scenarios) look weak or vanish."""
    try:
        from sklearn.ensemble import HistGradientBoostingClassifier
        from sklearn.inspection import permutation_importance
        from sklearn.metrics import (average_precision_score, balanced_accuracy_score,
                                     brier_score_loss, roc_auc_score, log_loss)
        from sklearn.model_selection import StratifiedKFold, cross_val_predict
    except ImportError as e:
        raise AtlasError("atlas requires scikit-learn") from e

    obj = config["objective"]
    metric, direction = obj["critical_metric"], obj["critical_direction"]
    scope, in_rows, out_rows = _load_matrix(db_path, lhs_only)
    params, X, y_raw, valid, out_map = _pivot(in_rows, out_rows, metric)
    X, binarized = binarize_inputs(config, params, X)
    if cumulative is None:
        cumulative = bool((config.get("boundary_atlas") or {}).get("cumulative", False))
    y = ((100.0 - y_raw) if direction == "below" else y_raw)
    tau, tau_source, y_bin, _ = _labels(config, db_path, y, valid, out_map)
    if len(y_bin) < 100:
        raise AtlasError(f"only {len(y_bin)} complete scenarios; atlas needs >= 100")

    layers = layers_override or resolve_layers(config, params)
    idx = {p: i for i, p in enumerate(params)}
    params_set = set(params)
    layers = [(n, [m for m in ms if m in params_set]) for n, ms in layers]
    layers = [(n, ms) for n, ms in layers if ms]
    if len(layers) < 2:
        raise AtlasError("fewer than two non-empty layers after matching to DB parameters")

    lo, hi = band
    zone = np.ones(len(y_bin), dtype=bool)
    results, truncated = [], None
    prior = []
    for k, (name, members) in enumerate(layers, 1):
        feats = (prior + members) if cumulative else list(members)
        prior = prior + members
        fi = [idx[m] for m in feats]
        base = np.where(zone)[0]
        Xs, ys = X[np.ix_(base, fi)], y_bin[base]
        n_pos = int(ys.sum())
        if len(ys) < MIN_ZONE or n_pos < MIN_POS or (len(ys) - n_pos) < MIN_POS:
            truncated = f"layer {k} ({name}): zone too small (n={len(ys)}, positives={n_pos}); remaining layers skipped"
            break
        n_splits = int(min(cv_folds, n_pos, len(ys) - n_pos))
        skf = StratifiedKFold(n_splits=n_splits, shuffle=True, random_state=seed)
        model = HistGradientBoostingClassifier(
            max_iter=300, learning_rate=0.08, early_stopping=True,
            validation_fraction=0.15, class_weight="balanced", random_state=seed)
        oof = cross_val_predict(model, Xs, ys, cv=skf, method="predict_proba")[:, 1]
        model.fit(Xs, ys)
        imp = permutation_importance(model, Xs, ys, n_repeats=10,
                                     random_state=seed, scoring="roc_auc").importances_mean
        imp_map = dict(sorted(zip(feats, imp.tolist()), key=lambda kv: kv[1], reverse=True))
        if cumulative and len(feats) > len(members):
            # this layer's strongest input, paired with the strongest other input
            own = next(n for n in imp_map if n in members)
            top2 = [own, next(n for n in imp_map if n != own)]
        else:
            top2 = [n for n, _ in list(imp_map.items())[:2]]
        uncertain = float(np.mean((oof >= lo) & (oof <= hi)))
        rec = {
            "layer_index": k, "name": name, "members": members, "features": feats,
            "n": int(len(ys)), "n_critical": n_pos,
            "base_rate": float(ys.mean()),
            "roc_auc": float(roc_auc_score(ys, oof)),
            "pr_auc": float(average_precision_score(ys, oof)),
            "balanced_accuracy": float(balanced_accuracy_score(ys, oof >= 0.5)),
            "brier": float(brier_score_loss(ys, oof)),
            "log_loss": float(log_loss(ys, oof)),
            "uncertain_share": uncertain,
            "top2": top2, "importances": imp_map, "cv_folds": n_splits,
        }
        results.append((rec, model, base, fi))
        # advance the zone with this layer's OOF predictions
        nz = (oof >= lo) & (oof <= hi)
        new_zone = np.zeros(len(y_bin), dtype=bool)
        new_zone[base[nz]] = True
        zone = new_zone

    result = {
        "scope": scope, "metric": metric, "direction": direction,
        "tau": float(tau), "tau_source": tau_source,
        "lhs_only": bool(lhs_only), "seed": seed, "band": [lo, hi],
        "cumulative": bool(cumulative), "binarized": binarized,
        "layers": [r for r, _, _, _ in results],
        "truncated": truncated,
        "figure": None,
    }
    if figure_path:
        result["figure"] = _render_figure(figure_path, X, y_bin, params,
                                          results, metric, tau, scope)
    if save:
        from core.store import save_atlas_run
        result["run_id"] = save_atlas_run(db_path, result)
    return result


def atlas_for_humans(result):
    lines = [f"Layer atlas ({result['scope']}, tau={result['tau']:.4g} via {result['tau_source']}, "
             f"band [{result['band'][0]}, {result['band'][1]}]"
             + (", cumulative" if result.get("cumulative") else "") + ")"]
    if result.get("binarized"):
        lines.append(f"  binary (0/1) inputs: {', '.join(result['binarized'])}")
    for r in result["layers"]:
        lines.append(
            f"  L{r['layer_index']} {r['name']:<22s} n={r['n']:>6,} pos={r['base_rate']:.1%} | "
            f"AUC {r['roc_auc']:.3f} | bal-acc {r['balanced_accuracy']:.3f} | "
            f"brier {r['brier']:.3f} | uncertain {r['uncertain_share']:.0%} | "
            f"top: {', '.join(r['top2'])}")
    if result.get("truncated"):
        lines.append(f"  [truncated] {result['truncated']}")
    lines.append("  note: each row is OOF within a nested conditioned zone; read down the "
                 "list, do not compare AUCs across layers.")
    return "\n".join(lines)


def _render_single_input(ax, X, y_all, base, fi, model, idx, members, rec, rng, points, k):
    """Panel for a one-input layer: P(critical) along that input, runs as a rug."""
    name = members[0]
    ia = idx[name]
    g = np.linspace(X[:, ia].min(), X[:, ia].max(), 200)
    P = model.predict_proba(g.reshape(-1, 1))[:, 1]
    ax.axhspan(0.5, 1.0, color="#fdae61", alpha=0.25)
    ax.plot(g, P, color="k", linewidth=1.6, label="P(critical)")
    ax.axhline(0.5, color="k", linestyle=":", linewidth=0.8)
    sub = rng.choice(base, size=min(points, len(base)), replace=False)
    crit = y_all[sub] == 1
    jit = rng.uniform(-0.03, 0.03, size=len(sub))
    ax.scatter(X[sub, ia][~crit], (0.02 + jit)[~crit], s=14, c="#1a9850",
               edgecolor="k", linewidth=0.3, label="not critical")
    ax.scatter(X[sub, ia][crit], (0.98 + jit)[crit], s=18, c="#d7301f",
               marker="x", label="critical")
    ax.set_ylim(-0.05, 1.05)
    ax.set_xlabel(name); ax.set_ylabel("P(critical)")
    ax.set_title(f"L{rec['layer_index']} {rec['name']} — single input | "
                 f"OOF AUC {rec['roc_auc']:.3f} | n={rec['n']:,}", fontsize=10)
    if k == 0:
        ax.legend(loc="best", fontsize=8)


def _render_figure(path, X, y_all, params, results, metric, tau, scope,
                   points=3500, seed=0):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    idx = {p: i for i, p in enumerate(params)}
    n = len(results)
    ncols = min(3, n)
    nrows = int(np.ceil(n / ncols))
    fig, axes = plt.subplots(nrows, ncols, figsize=(7.2 * ncols, 5.6 * nrows), squeeze=False)
    rng = np.random.default_rng(seed)
    for k, (rec, model, base, fi) in enumerate(results):
        ax = axes.ravel()[k]
        members = rec.get("features", rec["members"])
        top = rec["top2"]
        if len(top) < 2:
            _render_single_input(ax, X, y_all, base, fi, model, idx, members, rec, rng, points, k)
            continue
        ia, ib = idx[top[0]], idx[top[1]]
        ia2, ib2 = members.index(top[0]), members.index(top[1])
        Xs = X[np.ix_(base, fi)]
        ga = np.linspace(X[:, ia].min(), X[:, ia].max(), 60)
        gb = np.linspace(X[:, ib].min(), X[:, ib].max(), 60)
        GA, GB = np.meshgrid(ga, gb)
        grid = np.repeat(Xs.mean(axis=0, keepdims=True), GA.size, axis=0)
        grid[:, ia2], grid[:, ib2] = GA.ravel(), GB.ravel()
        P = model.predict_proba(grid)[:, 1].reshape(GA.shape)
        ax.contourf(GA, GB, P, levels=[0, .25, .5, .75, 1.0], cmap="RdYlGn_r", alpha=0.7)
        ax.contour(GA, GB, P, levels=[0.5], colors="k", linewidths=1.5)
        sub = rng.choice(base, size=min(points, len(base)), replace=False)
        crit = y_all[sub] == 1
        def _jit(col):  # spread 0/1 inputs a little so the runs are visible
            v = X[sub, col]
            if np.isin(v, (0.0, 1.0)).all():
                v = np.clip(v + rng.uniform(-0.04, 0.04, len(v)), -0.04, 1.04)
            return v
        xa, xb = _jit(ia), _jit(ib)
        ax.scatter(xa[~crit], xb[~crit], s=8, c="#1a9850",
                   alpha=.5, label="not critical")
        ax.scatter(xa[crit], xb[crit], s=10, c="#d7301f",
                   marker="x", alpha=.7, label="critical")
        ax.set_xlabel(top[0]); ax.set_ylabel(top[1])
        ax.set_title(f"L{rec['layer_index']} {rec['name']} — top-2: {top[0]},{top[1]} | "
                     f"OOF AUC {rec['roc_auc']:.3f} | n={rec['n']:,}", fontsize=10)
        if k == 0:
            ax.legend(loc="best", fontsize=8)
    for j in range(n, nrows * ncols):
        axes.ravel()[j].axis("off")
    cum = any(len(r.get("features", r["members"])) > len(r["members"]) for r, _, _, _ in results)
    fig.suptitle(f"Layered boundary atlas — {metric}, tau={tau:.4g} ({scope})\n"
                 "each layer fit on the scenarios the prior layers cannot call"
                 + (" (cumulative: earlier layers' inputs included)" if cum else ""),
                 fontsize=11)
    fig.tight_layout(rect=[0, 0, 1, 0.93])
    fig.savefig(path, dpi=150, bbox_inches="tight")
    plt.close(fig)
    return path
