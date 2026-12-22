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


def critical_mask(config: dict, y: np.ndarray, tau: float) -> np.ndarray:
    """Boolean mask of critical scenarios, given y on the internal scale and tau."""
    return y >= tau
