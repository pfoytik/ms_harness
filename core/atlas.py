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

from core.boundary import (BoundaryError, _labels, _load_matrix, _pivot,
                           binarize_inputs, jitter_binary)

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

def _prepare_atlas(db_path, config, *, lhs_only=False, layers_override=None,
                   cumulative=None):
    obj = config["objective"]
    metric, direction = obj["critical_metric"], obj["critical_direction"]
    scope, in_rows, out_rows = _load_matrix(db_path, lhs_only)
    params, X_raw, y_raw, valid, out_map = _pivot(in_rows, out_rows, metric)
    X, binarized = binarize_inputs(config, params, X_raw.copy())
    if cumulative is None:
        cumulative = bool((config.get("boundary_atlas") or {}).get("cumulative", False))
    y = ((100.0 - y_raw) if direction == "below" else y_raw)
    tau, tau_source, y_bin, _ = _labels(config, db_path, y, valid, out_map)
    if len(y_bin) < 100:
        raise AtlasError(f"only {len(y_bin)} complete scenarios; atlas needs >= 100")

    layers = layers_override or resolve_layers(config, params)
    params_set = set(params)
    layers = [(n, [m for m in ms if m in params_set]) for n, ms in layers]
    layers = [(n, ms) for n, ms in layers if ms]
    if len(layers) < 2:
        raise AtlasError("fewer than two non-empty layers after matching to DB parameters")

    bin_spec = {str(k): float(v) for k, v in ((config.get("analysis") or {}).get("binary_inputs") or {}).items()}
    return {
        "scope": scope, "metric": metric, "direction": direction,
        "tau": tau, "tau_source": tau_source, "y_bin": y_bin,
        "params": params, "X": X, "X_raw": X_raw, "binarized": binarized,
        "bin_spec": bin_spec, "layers": layers, "cumulative": cumulative,
        "lhs_only": bool(lhs_only),
    }


def _fit_layers(prep, *, band, cv_folds, seed):
    try:
        from sklearn.ensemble import HistGradientBoostingClassifier
        from sklearn.inspection import permutation_importance
        from sklearn.metrics import (average_precision_score, balanced_accuracy_score,
                                     brier_score_loss, roc_auc_score, log_loss)
        from sklearn.model_selection import StratifiedKFold, cross_val_predict
    except ImportError as e:
        raise AtlasError("atlas requires scikit-learn") from e

    params = prep["params"]; X = prep["X"]; y_bin = prep["y_bin"]
    idx = {p: i for i, p in enumerate(params)}
    lo, hi = band
    zone = np.ones(len(y_bin), dtype=bool)
    fits, truncated = [], None
    prior = []
    for k, (name, members) in enumerate(prep["layers"], 1):
        feats = ([m for m in prior if m not in members] + members) if prep["cumulative"] else members
        prior = prior + [m for m in members if m not in prior]
        fi = [idx[m] for m in feats]
        base = np.where(zone)[0]
        Xs, ys = X[np.ix_(base, fi)], y_bin[base]
        n_pos = int(ys.sum())
        if len(ys) < MIN_ZONE or n_pos < MIN_POS or (len(ys) - n_pos) < MIN_POS:
            truncated = (f"layer {k} ({name}): zone too small (n={len(ys)}, "
                         f"positives={n_pos}); remaining layers skipped")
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
        top2 = list(imp_map)[:2]
        if len(feats) > len(members):
            own = next(n for n in imp_map if n in members)
            top2 = [own, next(n for n in imp_map if n != own)]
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
        nz = (oof >= lo) & (oof <= hi)
        new_zone = np.zeros(len(y_bin), dtype=bool)
        new_zone[base[nz]] = True
        zone_after = np.where(new_zone)[0]
        fits.append({"rec": rec, "model": model, "fi": fi, "feats": feats,
                     "base": base, "oof": oof, "zone_after": zone_after})
        zone = new_zone
    return fits, truncated


def run_atlas(db_path, config, *, lhs_only=False, band=DEFAULT_BAND, cv_folds=5,
              seed=12345, save=True, figure_path=None, layers_override=None,
              cumulative=None):
    """Fit the layer atlas. Returns a result dict (also saved if save=True).

    cumulative (default: boundary_atlas.cumulative, else False): layer k is fit
    on its own inputs PLUS every earlier layer's inputs, still only inside the
    zone the earlier layers left uncertain. Without it each layer sees only its
    own inputs, so an effect that depends on an earlier layer looks weak or
    vanishes."""
    prep = _prepare_atlas(db_path, config, lhs_only=lhs_only,
                          layers_override=layers_override, cumulative=cumulative)
    lo, hi = band
    fits, truncated = _fit_layers(prep, band=band, cv_folds=cv_folds, seed=seed)
    results = [(f["rec"], f["model"], f["base"], f["fi"]) for f in fits]
    X = prep["X"]; params = prep["params"]; y_bin = prep["y_bin"]
    metric = prep["metric"]; tau = prep["tau"]; tau_source = prep["tau_source"]
    scope = prep["scope"]; binarized = prep["binarized"]; direction = prep["direction"]
    cumulative = prep["cumulative"]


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
                                          results, metric, tau, scope, binarized=binarized,
                                          cumulative=cumulative)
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



def _select_target_fit(fits, target):
    if target is None:
        target = "last"
    t = str(target).strip().lower()
    if t in {"last", "last_layer", "deepest", "finest"}:
        idx = len(fits) - 1
    elif t.isdigit():
        idx = int(t) - 1
    else:
        matches = [i for i, f in enumerate(fits)
                   if f["rec"]["name"].lower() == t or f"l{f['rec']['layer_index']}" == t]
        if len(matches) != 1:
            names = ", ".join(f["rec"]["name"] for f in fits)
            raise AtlasError(f"target layer {target!r} not found; available layers: {names}")
        idx = matches[0]
    if idx < 0 or idx >= len(fits):
        raise AtlasError(f"target layer index {target!r} out of range (fitted layers: {len(fits)})")
    return idx, fits[idx]


def plan_atlas_resample(db_path, config, input_specs, *, lhs_only=True, n=200,
                        band=DEFAULT_BAND, seed=None, cumulative=None,
                        layers_override=None, target="last", perturb=0.08,
                        max_attempts=0, fit_seed=12345):
    """Generate scenarios inside the atlas's residual uncertainty zone.

    Strategy: refit the atlas (usually on the unbiased LHS baseline), choose a
    target layer (default: deepest layer that fitted), anchor candidates to real
    runs that remain uncertain after the prior layers, jitter them, and keep only
    candidates that every layer up to the target also scores as uncertain.

    Returns {"scenarios": [...], "meta": {...}}. Scenarios are raw input values
    in the same format the harness emits elsewhere; nothing is written to the DB.
    """
    if int(n) <= 0:
        raise AtlasError("n must be > 0")
    prep = _prepare_atlas(db_path, config, lhs_only=lhs_only,
                          layers_override=layers_override, cumulative=cumulative)
    lo, hi = band
    fit_seed = int(fit_seed)
    fits, truncated = _fit_layers(prep, band=band, cv_folds=5, seed=fit_seed)
    if not fits:
        raise AtlasError("no atlas layers could be fit; nothing to resample")

    t_idx, target_fit = _select_target_fit(fits, target)
    post = target_fit["zone_after"]
    anchors = post if len(post) >= 10 else target_fit["base"]
    if len(anchors) == 0:
        anchors = np.arange(len(prep["y_bin"]))

    params = prep["params"]
    d = len(params)
    spec = {str(s["id"]): (float(s["range"][0]), float(s["range"][1])) for s in input_specs}
    missing = [p for p in params if p not in spec]
    if missing:
        raise AtlasError(f"input specs missing parameters present in DB: {', '.join(missing[:8])}")
    lo_rng = np.array([spec[p][0] for p in params], dtype=float)
    hi_rng = np.array([spec[p][1] for p in params], dtype=float)
    ranges = hi_rng - lo_rng

    X_raw = prep["X_raw"]
    anchor_mat = X_raw[anchors]
    anchor_y = prep["y_bin"][anchors]
    rng = np.random.default_rng(seed)
    sigma = np.where(ranges > 0,
                     np.maximum(float(perturb) * ranges, 1e-6),
                     0.0)

    bin_idx = {p: params.index(p) for p in prep["bin_spec"] if p in params}
    models = fits[:t_idx + 1]
    max_attempts = int(max_attempts) if max_attempts and int(max_attempts) > 0 else int(n) * 250

    accepted, seen = [], set()
    for attempt in range(1, max_attempts + 1):
        if len(accepted) >= n:
            break
        a = anchor_mat[rng.integers(0, len(anchor_mat))]
        cand = a + rng.normal(0.0, sigma, size=d)
        # reflect once, then clip, to avoid piling everything onto the bounds
        below = cand < lo_rng
        above = cand > hi_rng
        cand[below] = 2 * lo_rng[below] - cand[below]
        cand[above] = 2 * hi_rng[above] - cand[above]
        cand = np.minimum(np.maximum(cand, lo_rng), hi_rng)

        x = cand.copy()
        for p, j in bin_idx.items():
            x[j] = 1.0 if cand[j] > prep["bin_spec"][p] else 0.0

        ok = True
        for fit in models:
            fi = fit["fi"]
            prob = fit["model"].predict_proba(x[fi].reshape(1, -1))[0, 1]
            if not (lo - 1e-12 <= prob <= hi + 1e-12):
                ok = False
                break
        if not ok:
            continue
        key = tuple(round(float(v), 6) for v in cand)
        if key in seen:
            continue
        seen.add(key)
        accepted.append({params[j]: float(cand[j]) for j in range(d)})

    rec = target_fit["rec"]
    meta = {
        "lhs_only": bool(lhs_only),
        "cumulative": bool(prep["cumulative"]),
        "band": [float(lo), float(hi)],
        "seed": seed,
        "fit_seed": fit_seed,
        "target": {"layer_index": rec["layer_index"], "name": rec["name"],
                   "members": rec["members"], "features": rec["features"]},
        "fitted_layers": [f["rec"]["name"] for f in fits],
        "truncated": truncated,
        "anchor_count": int(len(anchors)),
        "anchor_critical_rate": float(anchor_y.mean()) if len(anchor_y) else None,
        "requested": int(n),
        "returned": len(accepted),
        "attempts": int(min(attempt if accepted else max_attempts, max_attempts)),
        "acceptance_rate": float(len(accepted) / max(1, min(attempt if accepted else max_attempts, max_attempts))),
        "perturb": float(perturb),
        "binarized": prep["binarized"],
    }
    return {"scenarios": accepted, "meta": meta}


def atlas_resample_for_humans(plan):
    m = plan["meta"]; t = m["target"]
    lines = [
        f"Atlas resample plan — target L{t['layer_index']} {t['name']} "
        f"({', '.join(t['members'])})",
        f"  scope: {'LHS-only baseline' if m['lhs_only'] else 'all sweeps'}"
        + (", cumulative layers" if m["cumulative"] else ""),
        f"  band: [{m['band'][0]:.2f}, {m['band'][1]:.2f}]   perturb: {m['perturb']:.3f}",
        f"  anchors: {m['anchor_count']}  base critical rate: "
        + (f"{m['anchor_critical_rate']:.1%}" if m['anchor_critical_rate'] is not None else "n/a"),
        f"  generated: {m['returned']}/{m['requested']} accepted "
        f"({m['acceptance_rate']:.1%} acceptance over {m['attempts']} attempts)",
    ]
    if m.get("truncated"):
        lines.append(f"  [truncated] {m['truncated']}")
    if m.get("binarized"):
        lines.append(f"  binary (0/1) inputs: {', '.join(m['binarized'])}")
    lines.append("  note: biased by construction — use as a targeted sweep, not as unbiased baseline data.")
    return "\n".join(lines)

def _render_single_input(ax, X, y_all, base, model, ia, rec, rng, points, binary, legend):
    """Panel for a one-input layer: P(critical) along that input, with the runs
    drawn along the bottom (not critical) and top (critical)."""
    g = np.linspace(X[:, ia].min(), X[:, ia].max(), 200)
    P = model.predict_proba(g.reshape(-1, 1))[:, 1]
    ax.axhspan(0.5, 1.0, color="#fdae61", alpha=0.25)
    ax.plot(g, P, color="k", linewidth=1.6, label="P(critical)")
    ax.axhline(0.5, color="k", linestyle=":", linewidth=0.8)
    sub = rng.choice(base, size=min(points, len(base)), replace=False)
    crit = y_all[sub] == 1
    x = jitter_binary(X[sub, ia], binary, rng)
    jit = rng.uniform(-0.03, 0.03, size=len(sub))
    ax.scatter(x[~crit], (0.02 + jit)[~crit], s=14, c="#1a9850",
               edgecolor="k", linewidth=0.3, label="not critical")
    ax.scatter(x[crit], (0.98 + jit)[crit], s=18, c="#d7301f",
               marker="x", label="critical")
    ax.set_ylim(-0.05, 1.05)
    ax.set_xlabel(rec["members"][0]); ax.set_ylabel("P(critical)")
    ax.set_title(f"L{rec['layer_index']} {rec['name']} — single input | "
                 f"OOF AUC {rec['roc_auc']:.3f} | n={rec['n']:,}", fontsize=10)
    if legend:
        ax.legend(loc="best", fontsize=8)


def _render_figure(path, X, y_all, params, results, metric, tau, scope,
                   points=3500, seed=0, binarized=(), cumulative=False):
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
        members = rec["features"]
        top = rec["top2"]
        if len(top) < 2:
            _render_single_input(ax, X, y_all, base, model, idx[top[0]], rec, rng, points,
                                 top[0] in binarized, legend=(k == 0))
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
        xa = jitter_binary(X[sub, ia], top[0] in binarized, rng)
        xb = jitter_binary(X[sub, ib], top[1] in binarized, rng)
        ax.scatter(xa[~crit], xb[~crit], s=5, c="#1a9850",
                   alpha=.35, label="not critical")
        ax.scatter(xa[crit], xb[crit], s=7, c="#d7301f",
                   marker="x", alpha=.5, label="critical")
        ax.set_xlabel(top[0]); ax.set_ylabel(top[1])
        ax.set_title(f"L{rec['layer_index']} {rec['name']} — top-2: {top[0]},{top[1]} | "
                     f"OOF AUC {rec['roc_auc']:.3f} | n={rec['n']:,}", fontsize=10)
        if k == 0:
            ax.legend(loc="best", fontsize=8)
    for j in range(n, nrows * ncols):
        axes.ravel()[j].axis("off")
    fig.suptitle(f"Layered boundary atlas — {metric}, tau={tau:.4g} ({scope})\n"
                 "each layer fit on the scenarios the prior layers cannot call"
                 + (" (cumulative: earlier layers' inputs included)" if cumulative else ""),
                 fontsize=11)
    fig.tight_layout(rect=[0, 0, 1, 0.93])
    fig.savefig(path, dpi=150, bbox_inches="tight")
    plt.close(fig)
    return path
