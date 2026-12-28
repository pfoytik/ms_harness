"""Shared critical-threshold (tau) resolution.

The boundary between critical and non-critical scenarios is defined once,
here, so every analyzer (PRIM, Sobol, boundary discovery) applies the exact
same line. tau lives on the internal "higher = worse" scale.

Resolution order (frozen against targeted-sweep drift):
  1. objective.critical_threshold (metric units), if set in config, else
  2. the `critical_threshold_quantile` of the first completed LHS sweep, else
  3. the same quantile of the data being analyzed (fallback).
"""

import numpy as np

from core.store import first_lhs_sweep_id, load_sweep_data


def resolve_tau(config: dict, db_path: str, y: np.ndarray):
    """Return (tau, tau_source) on the internal 'higher = worse' scale."""
    obj       = config["objective"]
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


def critical_also_mask(config: dict, valid: list, out_map: dict) -> tuple[np.ndarray, list]:
    """objective.critical_also: list of {"metric", "op", "value"} rules. A run
    matching any rule is critical whatever its critical_metric value (e.g. a
    run that hit the engine cap: {"metric": "cleared", "op": "<", "value": 0.5}).
    A run missing the rule's metric does not match it."""
    rules = config["objective"].get("critical_also") or []
    mask = np.zeros(len(valid), dtype=bool)
    for r in rules:
        op = _OPS[r.get("op", "==")]
        vals = np.array([out_map[sid].get(r["metric"], np.nan) for sid in valid], dtype=float)
        with np.errstate(invalid="ignore"):
            mask |= ~np.isnan(vals) & op(vals, float(r["value"]))
    return mask, rules


def critical_mask(config: dict, y: np.ndarray, tau: float, forced=None) -> np.ndarray:
    """Boolean mask of critical scenarios, given y on the internal scale and tau.
    `forced` (from critical_also_mask) marks runs critical regardless of y."""
    m = y >= tau
    return m | forced if forced is not None else m
