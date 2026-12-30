"""Shared critical-threshold (tau) resolution.

The boundary between critical and non-critical scenarios is defined once,
here, so every analyzer (PRIM, Sobol, boundary discovery) applies the exact
same line. tau lives on the internal "higher = worse" scale.

Resolution order (frozen against targeted-sweep drift):
  1. objective.critical_threshold (metric units), if set in config, else
  2. the `critical_threshold_quantile` of the first completed LHS sweep, else
  3. the same quantile of the data being analyzed (fallback).
"""

import math

import numpy as np

from core.store import first_lhs_sweep_id, load_sweep_data


def _direction_sign(direction: str) -> float:
    d = (direction or "above").strip().lower().replace("_", "-")
    # Internal score is always "higher = worse".
    return -1.0 if d in {"below", "lower", "lower-is-worse", "low"} else 1.0


def resolve_tau(config: dict, db_path: str, y: np.ndarray):
    """Return (tau, tau_source) on the internal 'higher = worse' scale."""
    obj = config.get("objective", {})
    if obj.get("criticality"):
        # Multi-rule criticality has no single numeric threshold on the primary
        # metric. Analyzers receive the evaluated mask through critical_also_mask.
        return 0.0, f"objective.criticality ({obj['criticality'].get('type', 'rules')})"
    metric    = obj["critical_metric"]
    direction = obj["critical_direction"]  # 'below' or 'above'
    tau_q     = obj.get("critical_threshold_quantile", 0.5)

    explicit = obj.get("critical_threshold")
    if explicit is not None:
        tau = (100.0 - float(explicit)) if direction == "below" else float(explicit)
        return tau, "config critical_threshold"

    base_id = first_lhs_sweep_id(db_path)
    if base_id is not None:
        _, base_out = load_sweep_data(db_path, base_id)
        vals = [r["value"] for r in base_out if r["metric"] == metric]
        if vals:
            base_raw = np.array(vals, dtype=float)
            base_y   = (100.0 - base_raw) if direction == "below" else base_raw
            return float(np.quantile(base_y, tau_q)), f"q{tau_q:g} of initial LHS sweep {base_id}"

    return float(np.quantile(y, tau_q)), f"q{tau_q:g} of analyzed data"


_OPS = {"<": np.less, "<=": np.less_equal, ">": np.greater,
        ">=": np.greater_equal, "==": np.equal, "!=": np.not_equal}


def _raw_values(valid: list, out_map: dict, metric: str) -> np.ndarray:
    return np.array([out_map[sid].get(metric, np.nan) for sid in valid], dtype=float)


def _reference_values(config: dict, db_path: str | None, metric: str,
                      valid: list, out_map: dict) -> np.ndarray:
    """Prefer the frozen LHS reference; fall back to the runs being analyzed."""
    if db_path:
        base_id = first_lhs_sweep_id(db_path)
        if base_id is not None:
            _, base_out = load_sweep_data(db_path, base_id)
            vals = np.array([r["value"] for r in base_out if r["metric"] == metric],
                            dtype=float)
            vals = vals[np.isfinite(vals)]
            if vals.size:
                return vals
    vals = _raw_values(valid, out_map, metric)
    return vals[np.isfinite(vals)]


def _harm_scores(vals: np.ndarray, direction: str, reference: np.ndarray,
                 normalization: str = "percentile") -> np.ndarray:
    """Map raw output values to comparable 'higher = worse' harm scores."""
    sign = _direction_sign(direction)
    vals = np.asarray(vals, dtype=float)
    ref = np.asarray(reference, dtype=float)
    ref = ref[np.isfinite(ref)]
    out = np.full(vals.shape, np.nan, dtype=float)
    finite = np.isfinite(vals)
    norm = (normalization or "percentile").strip().lower().replace("_", "-")
    if norm in ("none", "raw"):
        out[finite] = sign * vals[finite]
        return out
    if ref.size == 0:
        mean = np.nanmean(vals)
        scale = np.nanstd(vals)
        out[finite] = sign * (vals[finite] - mean) / (scale if scale > 0 else 1.0)
        return out
    if norm in ("range", "minmax"):
        lo, hi = float(np.min(ref)), float(np.max(ref))
        span = hi - lo
        scaled = (vals[finite] - lo) / span if span > 0 else np.zeros(finite.sum())
        out[finite] = scaled if sign > 0 else 1.0 - scaled
        return out
    if norm == "zscore":
        mean, std = float(ref.mean()), float(ref.std())
        out[finite] = sign * ((vals[finite] - mean) / (std if std > 0 else 1.0))
        return out
    if norm in ("percentile", "empirical-cdf", "ecdf"):
        sorted_ref = np.sort(ref)
        pct = np.searchsorted(sorted_ref, vals[finite], side="right") / len(sorted_ref)
        out[finite] = pct if sign > 0 else 1.0 - pct
        return out
    raise ValueError(f"Unsupported criticality normalization: {normalization}")


def _reference_rows(config: dict, db_path: str | None, metrics: list[str],
                    valid: list, out_map: dict) -> np.ndarray:
    """Aligned reference rows for composite rules; falls back to current rows."""
    if db_path:
        base_id = first_lhs_sweep_id(db_path)
        if base_id is not None:
            _, base_out = load_sweep_data(db_path, base_id)
            by_sid: dict[int, dict[str, float]] = {}
            for row in base_out:
                by_sid.setdefault(row["scenario_id"], {})[row["metric"]] = row["value"]
            rows = []
            for values in by_sid.values():
                row = [values.get(m, np.nan) for m in metrics]
                row = [np.nan if v is None else float(v) for v in row]
                if np.isfinite(row).all():
                    rows.append(row)
            if rows:
                return np.asarray(rows, dtype=float)
    rows = []
    for sid in valid:
        row = [out_map[sid].get(m, np.nan) for m in metrics]
        if np.isfinite(row).all():
            rows.append(row)
    return np.asarray(rows, dtype=float) if rows else np.empty((0, len(metrics)))


def _criticality_spec(config: dict) -> dict | None:
    spec = config.get("objective", {}).get("criticality")
    if spec is None:
        return None
    if not isinstance(spec, dict):
        raise ValueError("objective.criticality must be an object")
    return spec


def criticality_rule_mask(config: dict, valid: list, out_map: dict,
                          db_path: str | None = None) -> tuple[np.ndarray, dict]:
    """Evaluate the generic objective.criticality block.

    Supported types:
      - rules: {"logic": "any|all", "rules": [{metric, direction, op, value}, ...]}
      - quantile: {"metric", "direction", "quantile", "normalization"?}
      - relative_argmax: {"target", "metrics": [...], "margin"?,
                          "minimum_severity"?, "normalization"?}
      - weighted_composite: {"metrics": [{id, direction, weight}],
                             "threshold"? | "quantile"?}
    Returns (mask, trace). Missing metrics never silently count as critical.
    """
    spec = _criticality_spec(config)
    if spec is None:
        return np.zeros(len(valid), dtype=bool), {"type": None}
    typ = str(spec.get("type", "rules")).strip().lower().replace("-", "_")
    n = len(valid)

    def metric_ref(metric):
        return _reference_values(config, db_path, metric, valid, out_map)

    if typ == "rules":
        rules = spec.get("rules") or []
        if not rules:
            return np.zeros(n, dtype=bool), {"type": typ, "rules": 0}
        masks = []
        for rule in rules:
            vals = _raw_values(valid, out_map, rule["metric"])
            direction = str(rule.get("direction", "above")).lower()
            op = rule.get("op") or (">=" if direction in {"above", "higher", "high"} else "<=")
            op_fn = _OPS.get(op)
            if op_fn is None:
                raise ValueError(f"Unsupported criticality operator: {op}")
            with np.errstate(invalid="ignore"):
                masks.append(np.isfinite(vals) & op_fn(vals, float(rule["value"])))
        logic = str(spec.get("logic", "any")).lower()
        mask = np.logical_and.reduce(masks) if logic == "all" else np.logical_or.reduce(masks)
        return mask, {"type": typ, "logic": logic, "rules": len(rules)}

    if typ == "quantile":
        metric = spec["metric"]
        direction = spec.get("direction", "above")
        normalization = spec.get("normalization", "percentile")
        q = float(spec.get("quantile", config.get("objective", {}).get("critical_threshold_quantile", 0.95)))
        ref = metric_ref(metric)
        vals = _raw_values(valid, out_map, metric)
        scores = _harm_scores(vals, direction, ref, normalization)
        ref_scores = _harm_scores(ref, direction, ref, normalization)
        threshold = float(np.quantile(ref_scores, q))
        return np.isfinite(scores) & (scores >= threshold), {
            "type": typ, "metric": metric, "quantile": q,
            "normalization": normalization, "threshold": threshold,
        }

    if typ == "relative_argmax":
        metrics = list(spec.get("metrics") or [])
        target = spec.get("target")
        metric_specs = []
        for item in metrics:
            metric_specs.append({"id": item, "direction": "above"} if isinstance(item, str) else dict(item))
        target_ids = [item.get("id") for item in metric_specs]
        if target not in target_ids:
            raise ValueError("relative_argmax requires 'target' to appear in 'metrics'")
        normalization = spec.get("normalization", "percentile")
        matrix = [
            _harm_scores(_raw_values(valid, out_map, item["id"]), item.get("direction", "above"),
                         metric_ref(item["id"]), normalization)
            for item in metric_specs
        ]
        scores = np.column_stack(matrix)
        target_idx = target_ids.index(target)
        finite = np.isfinite(scores).all(axis=1)
        target_scores = scores[:, target_idx]
        other_max = np.max(np.delete(scores, target_idx, axis=1), axis=1) if scores.shape[1] > 1 else np.full(n, -np.inf)
        margin = float(spec.get("margin", 0.0))
        mask = finite & (target_scores >= other_max + margin)
        min_severity = spec.get("minimum_severity")
        if min_severity is not None:
            mask &= np.isfinite(target_scores) & (target_scores >= float(min_severity))
        return mask, {"type": typ, "target": target, "margin": margin,
                      "normalization": normalization,
                      "minimum_severity": min_severity}

    if typ == "weighted_composite":
        metric_specs = spec.get("metrics") or []
        if not metric_specs:
            return np.zeros(n, dtype=bool), {"type": typ, "metrics": 0}
        normalization = spec.get("normalization", "percentile")
        metrics = [item["id"] for item in metric_specs]
        ref_matrix = _reference_rows(config, db_path, metrics, valid, out_map)
        score_cols = []
        ref_cols = []
        weights = []
        valid_total = np.ones(n, dtype=bool)
        for j, item in enumerate(metric_specs):
            metric = item["id"]
            direction = item.get("direction", "above")
            weight = float(item.get("weight", 1.0))
            vals = _raw_values(valid, out_map, metric)
            ref = ref_matrix[:, j] if ref_matrix.size else metric_ref(metric)
            score_cols.append(_harm_scores(vals, direction, ref, normalization))
            ref_cols.append(_harm_scores(ref, direction, ref, normalization) if ref.size else np.array([]))
            valid_total &= np.isfinite(score_cols[-1])
            weights.append(weight)
        total_weight = sum(weights) or 1.0
        score = np.sum([w * s for w, s in zip(weights, score_cols)], axis=0) / total_weight
        if "threshold" in spec:
            threshold = float(spec["threshold"])
        else:
            if ref_cols and all(c.size == ref_cols[0].size for c in ref_cols) and ref_cols[0].size:
                ref_total = np.sum([w * c for w, c in zip(weights, ref_cols)], axis=0) / total_weight
            else:
                ref_total = score[np.isfinite(score)]
            threshold = float(np.quantile(ref_total, float(spec.get("quantile", 0.95)))) if ref_total.size else 0.0
        return valid_total & (score >= threshold), {
            "type": typ, "metrics": len(metric_specs), "normalization": normalization,
            "threshold": threshold, "quantile": spec.get("quantile"),
        }

    raise ValueError(f"Unsupported objective.criticality type: {typ}")


def critical_also_mask(config: dict, valid: list, out_map: dict, db_path: str | None = None) -> tuple[np.ndarray, list]:
    """objective.critical_also rules, or the generic objective.criticality block.

    A run matching the configured rule(s) is critical whatever its primary metric value.
    A run missing a required metric does not match the rule.
    """
    spec = _criticality_spec(config)
    if spec is not None:
        mask, trace = criticality_rule_mask(config, valid, out_map, db_path)
        return mask, [trace]

    rules = config["objective"].get("critical_also") or []
    mask = np.zeros(len(valid), dtype=bool)
    for r in rules:
        op = _OPS[r.get("op", "==")]
        vals = _raw_values(valid, out_map, r["metric"])
        with np.errstate(invalid="ignore"):
            mask |= ~np.isnan(vals) & op(vals, float(r["value"]))
    return mask, rules


def critical_mask(config: dict, y: np.ndarray, tau: float, forced=None) -> np.ndarray:
    """Boolean mask of critical scenarios, given y on the internal scale and tau.
    `forced` (from critical_also_mask) marks runs critical regardless of y."""
    if _criticality_spec(config) is not None:
        # Generic criticality is evaluated from outputs in critical_also_mask.
        return np.zeros_like(y, dtype=bool) if forced is None else forced.copy()
    m = y >= tau
    return m | forced if forced is not None else m
