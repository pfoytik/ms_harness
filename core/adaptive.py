"""Adaptive arm generation for iterative multi-arm campaigns.

The first round is configured by the user. Later rounds consist of:
  * fresh copies of configured control arms (new seeds), and
  * a small number of children sampled from PRIM boxes found in the previous
    round.

Adaptation is intentionally deterministic and local: it never rewrites the
original control arms, and every child records its parent and rationale in the
campaign_arms table.
"""

from __future__ import annotations

import hashlib
import math


def multi_arm_options(config: dict, rounds_override: int | None = None) -> dict:
    raw = config.get("multi_arm") or {}
    rounds = int(rounds_override if rounds_override is not None else raw.get("rounds", 1))
    if rounds < 1:
        raise ValueError("multi_arm.rounds must be >= 1")
    adaptive = raw.get("adaptive", {})
    if adaptive is True:
        adaptive = {}
    elif adaptive in (False, None):
        adaptive = {"enabled": False}
    elif not isinstance(adaptive, dict):
        raise ValueError("multi_arm.adaptive must be an object or boolean")
    return {
        "rounds": rounds,
        "enabled": bool(adaptive.get("enabled", True)),
        "max_children": int(adaptive.get("max_children", 2)),
        "child_quota": adaptive.get("child_quota"),
        "min_critical": int(adaptive.get("min_critical", 2)),
        "min_box_support": int(adaptive.get("min_box_support", 5)),
        "min_width_fraction": float(adaptive.get("min_width_fraction", 0.02)),
        "include_controls": bool(adaptive.get("include_controls", True)),
        "exploration_quota": int(adaptive.get("exploration_quota", 0)),
        "fallback_exploration": bool(adaptive.get("fallback_exploration", True)),
        "fallback_quota": int(adaptive.get("fallback_quota", 10)),
        "control_arms": list(raw.get("control_arms", [])),
    }


def stable_seed(*parts: object) -> int:
    digest = hashlib.sha256(":".join(str(p) for p in parts).encode("utf-8")).hexdigest()
    return int(digest[:8], 16)


def is_control_arm(arm: dict, options: dict) -> bool:
    name = str(arm.get("name", "")).lower()
    kind = str(arm.get("kind", "discovery")).lower()
    configured = {str(n).lower() for n in options.get("control_arms", [])}
    return kind == "control" or name in configured or "control" in name


def fresh_control_arms(base_arms: list[dict], campaign_id: int, round_number: int,
                       options: dict) -> list[dict]:
    fresh = []
    for arm in base_arms:
        if not is_control_arm(arm, options):
            continue
        child = dict(arm)
        sampler = dict(arm.get("sampler", {}))
        base_name = str(arm["name"])
        child["name"] = f"{base_name}_r{round_number}"
        sampler["seed"] = stable_seed("control", campaign_id, base_name, round_number)
        child["sampler"] = sampler
        child["kind"] = "control"
        child["origin"] = "control"
        child["parent_arm_id"] = None
        child["rationale"] = f"Fresh control replicate of {base_name} for round {round_number}"
        fresh.append(child)
    return fresh


def _spec_domain(spec: dict) -> tuple[float | None, float | None]:
    if spec.get("range") is not None:
        lo, hi = spec["range"]
        return float(lo), float(hi)
    lo = spec.get("min")
    hi = spec.get("max")
    return (float(lo) if lo is not None else None,
            float(hi) if hi is not None else None)


def _spec_lookup(input_specs: list[dict]) -> dict[str, dict]:
    return {str(s.get("id")): s for s in input_specs}


def _clamp(value: float | None, lo: float | None, hi: float | None) -> float | None:
    if value is None:
        return None
    if lo is not None:
        value = max(value, float(lo))
    if hi is not None:
        value = min(value, float(hi))
    return value


def _bounds_from_box(box: list[dict], input_specs: list[dict], min_width_fraction: float) -> dict[str, list[float]]:
    spec_by_id = _spec_lookup(input_specs)
    bounds: dict[str, list[float]] = {}
    for item in box:
        pid = str(item.get("parameter"))
        spec = spec_by_id.get(pid, {})
        domain_lo, domain_hi = _spec_domain(spec)
        lo = item.get("lower")
        hi = item.get("upper")
        lo = float(lo) if lo is not None else (float(domain_lo) if domain_lo is not None else None)
        hi = float(hi) if hi is not None else (float(domain_hi) if domain_hi is not None else None)
        if lo is not None:
            lo = _clamp(lo, domain_lo, domain_hi)
        if hi is not None:
            hi = _clamp(hi, domain_lo, domain_hi)
        if lo is None and domain_lo is not None:
            lo = float(domain_lo)
        if hi is None and domain_hi is not None:
            hi = float(domain_hi)
        if lo is None or hi is None:
            continue
        if lo > hi:
            lo, hi = hi, lo
        domain_span = float(domain_hi - domain_lo) if domain_lo is not None and domain_hi is not None else max(abs(hi - lo), 1.0)
        min_width = max(1e-9, domain_span * min_width_fraction)
        width = hi - lo
        if width < min_width:
            mid = (lo + hi) / 2.0
            lo, hi = mid - min_width / 2.0, mid + min_width / 2.0
            lo = _clamp(lo, domain_lo, domain_hi)
            hi = _clamp(hi, domain_lo, domain_hi)
        bounds[pid] = [lo, hi]
    # Drop entries with no usable restriction.
    return {k: v for k, v in bounds.items() if v[0] is not None and v[1] is not None}


def _score_report(report: dict) -> float:
    precision = float(report.get("precision", 0.0) or 0.0)
    completeness = float(report.get("completeness_index", 0.0) or 0.0)
    br = report.get("bias_ratio", math.inf)
    try:
        br = float(br)
    except (TypeError, ValueError):
        br = math.inf
    if math.isnan(br):
        br = math.inf
    surprise = 1.0 / (1.0 + max(br, 0.0)) if math.isfinite(br) else 0.0
    return precision * (0.5 + 0.5 * surprise) * (0.5 + 0.5 * completeness)


def _child_quota(parent: dict, options: dict) -> int:
    configured = options.get("child_quota")
    if configured:
        return max(1, int(configured))
    return max(5, int(parent.get("quota", 10)) // 2)


def _box_signature(bounds: dict[str, list[float | None]]) -> tuple:
    sig = []
    for key in sorted(bounds):
        lo, hi = bounds[key]
        sig.append((key, None if lo is None else round(lo, 3), None if hi is None else round(hi, 3)))
    return tuple(sig)


def generate_adaptive_arms(parent_arms: list[dict], reports: list[dict], input_specs: list[dict],
                           campaign_id: int, round_number: int, options: dict) -> list[dict]:
    by_name = {arm["name"]: arm for arm in parent_arms}
    candidates = []
    seen = set()
    for report in reports:
        if "error" in report:
            continue
        arm = by_name.get(report.get("arm_name"))
        if arm is None:
            continue
        if not options.get("include_controls", True) and is_control_arm(arm, options):
            continue
        if int(report.get("n_critical", 0) or 0) < options["min_critical"]:
            continue
        if int(report.get("n_in_box", 0) or 0) < options["min_box_support"]:
            continue
        box = report.get("box") or []
        bounds = _bounds_from_box(box, input_specs, options["min_width_fraction"])
        if not bounds:
            continue
        signature = _box_signature(bounds)
        if signature in seen:
            continue
        seen.add(signature)
        score = _score_report(report)
        candidates.append((score, arm, report, bounds))

    candidates.sort(key=lambda item: (item[0], item[2].get("precision", 0.0), item[2].get("n_in_box", 0)), reverse=True)
    children = []
    for idx, (score, parent, report, bounds) in enumerate(candidates[: options["max_children"]], start=1):
        parent_id = parent.get("arm_id")
        parent_name = str(parent["name"])
        quota = _child_quota(parent, options)
        child = {
            "name": f"adaptive_r{round_number}_{idx}_{parent_name}".replace(" ", "_")[:80],
            "quota": quota,
            "sampler": {
                "type": "uniform",
                "seed": stable_seed("adaptive", campaign_id, round_number, parent_id, parent_name, idx, bounds),
                "bounds": bounds,
            },
            "kind": "adaptive",
            "sweep_type": "multi_arm",
            "origin": "adaptive",
            "parent_arm_id": parent_id,
            "rationale": (
                f"PRIM child of {parent_name}: score={score:.3f}, "
                f"precision={float(report.get('precision', 0.0)):.3f}, "
                f"bias_ratio={float(report.get('bias_ratio', math.inf)) if report.get('bias_ratio') is not None else math.inf:.3g}, "
                f"completeness={float(report.get('completeness_index', 0.0)):.3f}"
            ),
        }
        children.append(child)
    return children


def exploration_arm(campaign_id: int, round_number: int, quota: int) -> dict:
    return {
        "name": f"global_explore_r{round_number}",
        "quota": int(quota),
        "sampler": {"type": "lhs", "seed": stable_seed("explore", campaign_id, round_number)},
        "kind": "exploration",
        "sweep_type": "lhs",
        "origin": "exploration",
        "parent_arm_id": None,
        "rationale": "Fresh global LHS exploration fallback for the adaptive round",
    }
