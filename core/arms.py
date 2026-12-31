"""Parallel, quota-scheduled search arms for the harness.

An arm is a named, reproducible sampling strategy with its own quota. Arms can
share one workers pool and one simulator campaign while remaining separately
identifiable in the database. This is intentionally generic: the harness does
not know what an 'exit asymmetry' or 'upstream bottleneck' means; it only
knows how to sample the input space under the configured constraints.
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from pathlib import Path
from typing import Any

import numpy as np
from rich.console import Console
from rich.table import Table

from core import adaptive, criticality, planner, runner, store

console = Console()

OPS = {
    "<": lambda a, b: a < b,
    "<=": lambda a, b: a <= b,
    ">": lambda a, b: a > b,
    ">=": lambda a, b: a >= b,
    "==": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
}


def ensure_tables(db_path: str) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS campaigns (
            campaign_id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            config_json TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE TABLE IF NOT EXISTS campaign_arms (
            arm_id INTEGER PRIMARY KEY AUTOINCREMENT,
            campaign_id INTEGER NOT NULL REFERENCES campaigns(campaign_id),
            name TEXT NOT NULL,
            sweep_id INTEGER NOT NULL UNIQUE REFERENCES sweeps(sweep_id),
            quota INTEGER NOT NULL,
            sampler_type TEXT NOT NULL,
            sampler_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'planned',
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            round_number INTEGER NOT NULL DEFAULT 1,
            parent_arm_id INTEGER,
            origin TEXT NOT NULL DEFAULT 'configured',
            rationale TEXT
        );
        CREATE TABLE IF NOT EXISTS scenario_arms (
            scenario_id INTEGER PRIMARY KEY REFERENCES scenarios(scenario_id),
            arm_id INTEGER NOT NULL REFERENCES campaign_arms(arm_id),
            arm_name TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_scenario_arms_arm ON scenario_arms(arm_id);
        """)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(campaign_arms)")}
        migrations = {
            "round_number": "ALTER TABLE campaign_arms ADD COLUMN round_number INTEGER NOT NULL DEFAULT 1",
            "parent_arm_id": "ALTER TABLE campaign_arms ADD COLUMN parent_arm_id INTEGER",
            "origin": "ALTER TABLE campaign_arms ADD COLUMN origin TEXT NOT NULL DEFAULT 'configured'",
            "rationale": "ALTER TABLE campaign_arms ADD COLUMN rationale TEXT",
        }
        for name, ddl in migrations.items():
            if name not in columns:
                conn.execute(ddl)


def _stable_seed(*parts: str) -> int:
    digest = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()
    return int(digest[:16], 16) % (2**32 - 1)


def _normalise_bounds(spec: dict, input_specs: list[dict]) -> dict[str, list[float]]:
    configured = spec.get("bounds") or {}
    out = {}
    for inp in input_specs:
        sid = str(inp["id"])
        input_type = str(inp.get("type", "float")).lower()
        if input_type not in {"float", "integer", "number", "probability"}:
            raise ValueError(f"arm input {sid!r} has unsupported type {input_type!r}; numeric inputs only for now")
        try:
            lo0, hi0 = inp["range"]
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"input {sid!r} must define a numeric [min, max] range") from exc
        default = [float(lo0), float(hi0)]
        raw = configured.get(sid, configured.get(inp["id"], default))
        if isinstance(raw, dict):
            lo = raw.get("min", default[0])
            hi = raw.get("max", default[1])
        elif isinstance(raw, (list, tuple)) and len(raw) == 2:
            lo, hi = raw
        else:
            raise ValueError(f"arms bounds for {sid!r} must be [min, max] or {{min, max}}")
        lo = default[0] if lo is None else float(lo)
        hi = default[1] if hi is None else float(hi)
        if not lo < hi:
            raise ValueError(f"arms bounds for {sid!r} are empty: [{lo}, {hi}]")
        if lo < default[0] or hi > default[1]:
            raise ValueError(f"arms bounds for {sid!r} exceed declared input range [{default[0]}, {default[1]}]")
        out[sid] = [lo, hi]
    unknown = sorted(set(map(str, configured)) - {str(inp["id"]) for inp in input_specs})
    if unknown:
        raise ValueError(f"unknown inputs in arm bounds: {', '.join(unknown)}")
    return out


def _stat(values: list[float], statistic: str) -> float:
    arr = np.asarray(values, dtype=float)
    statistic = statistic.lower()
    if statistic == "mean":
        return float(arr.mean())
    if statistic == "median":
        return float(np.median(arr))
    if statistic == "min":
        return float(arr.min())
    if statistic == "max":
        return float(arr.max())
    if statistic == "std":
        return float(arr.std())
    if statistic == "sum":
        return float(arr.sum())
    raise ValueError(f"unsupported arm constraint statistic: {statistic}")


def _constraint_holds(sample: dict[str, float], constraint: dict) -> bool:
    op_name = constraint.get("op", ">=")
    op = OPS.get(op_name)
    if op is None:
        raise ValueError(f"unsupported arm constraint operator: {op_name}")
    value = float(constraint["value"])

    # {"input": "33", "op": "<", "value": 0.4}
    if "input" in constraint:
        return op(float(sample[str(constraint["input"])]), value)

    # {"inputs": ["14", ...], "statistic": "mean", "op": ">", "value": 0.55}
    inputs = constraint.get("inputs")
    if inputs:
        missing = [str(i) for i in inputs if str(i) not in sample]
        if missing:
            raise ValueError(f"constraint references unknown inputs: {', '.join(missing)}")
        return op(_stat([sample[str(i)] for i in inputs], constraint.get("statistic", "mean")), value)

    raise ValueError("arm constraint needs either 'input' or 'inputs'")


def _constraints_hold(sample: dict[str, float], constraints: list[dict]) -> bool:
    return all(_constraint_holds(sample, c) for c in constraints)


def _sample_arm(spec: dict, input_specs: list[dict], quota: int, seed: int) -> list[dict[str, float]]:
    sampler = dict(spec.get("sampler", {}))
    sampler_type = str(sampler.get("type", "uniform")).lower()
    bounds = _normalise_bounds(sampler, input_specs)
    constraints = sampler.get("constraints") or sampler.get("require") or []
    if not isinstance(constraints, list):
        raise ValueError(f"arm {spec.get('name')!r}: sampler.constraints must be a list")

    rng = np.random.default_rng(seed)

    # Unconstrained LHS keeps the space-filling property. Constrained arms use
    # rejection sampling because clipping an LHS design breaks coverage.
    if sampler_type in ("lhs",) and not constraints:
        return planner.lhs_sweep(input_specs, quota, seed=seed, bounds=bounds)

    if sampler_type not in ("uniform", "lhs"):
        raise ValueError(f"unsupported arm sampler type: {sampler_type}")

    samples: list[dict[str, float]] = []
    seen: set[tuple] = set()
    attempts = 0
    max_attempts = max(10000, quota * 1000)
    while len(samples) < quota and attempts < max_attempts:
        attempts += 1
        sample = {k: float(rng.uniform(v[0], v[1])) for k, v in bounds.items()}
        if constraints and not _constraints_hold(sample, constraints):
            continue
        key = tuple(round(sample[str(i["id"])], 10) for i in input_specs)
        if key in seen:
            continue
        seen.add(key)
        samples.append(sample)

    if len(samples) < quota:
        raise ValueError(
            f"arm {spec.get('name')!r}: only found {len(samples)}/{quota} feasible samples "
            f"after {attempts} attempts; loosen constraints or reduce quota"
        )
    return samples


def load_arms(config: dict) -> list[dict]:
    arms = config.get("arms")
    if not isinstance(arms, list) or not arms:
        raise ValueError("config must contain a non-empty 'arms' list")
    names = [str(a.get("name") or a.get("id") or "").strip() for a in arms]
    if any(not n for n in names):
        raise ValueError("every arm needs a non-empty 'name'")
    if len(set(names)) != len(names):
        raise ValueError("arm names must be unique")
    out = []
    total = 0
    for index, arm in enumerate(arms):
        name = names[index]
        quota = arm.get("quota")
        if not isinstance(quota, int) or quota <= 0:
            raise ValueError(f"arm {name!r}: quota must be a positive integer")
        sampler = arm.get("sampler") or {}
        if not isinstance(sampler, dict):
            raise ValueError(f"arm {name!r}: sampler must be an object")
        seed = sampler.get("seed")
        if seed is None:
            seed = _stable_seed(str(config.get("project", {}).get("name", "campaign")), name)
        sampler = dict(sampler)
        sampler["seed"] = int(seed)
        total += quota
        out.append({"name": name, "quota": quota, "sampler": sampler,
                    "kind": str(arm.get("kind", "discovery")).lower(),
                    "sweep_type": "lhs" if str(sampler.get("type", "uniform")).lower() == "lhs" else "multi_arm",
                    "round_number": 1, "parent_arm_id": None,
                    "origin": str(arm.get("origin", "configured")),
                    "rationale": arm.get("rationale")})
    max_total = (config.get("campaign") or {}).get("max_scenarios")
    if max_total is not None and total > int(max_total):
        raise ValueError(f"arm quotas total {total}, exceeding campaign.max_scenarios={max_total}")
    return out


def prepare_arms(arms: list[dict], input_specs: list[dict]) -> list[dict]:
    planned = []
    for arm in arms:
        sampler = arm["sampler"]
        bounds = _normalise_bounds(sampler, input_specs)
        constraints = sampler.get("constraints") or sampler.get("require") or []
        planned.append({**arm, "bounds": bounds, "constraints": constraints})
    return planned


def plan_arms(config: dict, input_specs: list[dict]):
    return prepare_arms(load_arms(config), input_specs)


def print_plan(config: dict, planned: list[dict], round_number: int | None = None, rounds: int | None = None) -> None:
    title = "Multi-arm plan"
    if round_number is not None and rounds is not None:
        title = f"Multi-arm plan — round {round_number}/{rounds}"
    table = Table("arm", "type", "quota", "seed", "constraints", title=title)
    for arm in planned:
        constraints = arm["constraints"]
        table.add_row(arm["name"], str(arm["sampler"].get("type", "uniform")),
                      str(arm["quota"]), str(arm["sampler"].get("seed")),
                      str(len(constraints)) if isinstance(constraints, list) else "-")
    console.print(table)
    console.print(f"[cyan]Total scenarios this round: {sum(a['quota'] for a in planned)}[/cyan]")


def _analysis_reports_for_round(config, db_path, arm_rows, analyze, lambda1, lambda2):
    analysis_reports = []
    if not analyze:
        return analysis_reports
    from core import analyzer
    sampling = config.get("sampling") or {}
    min_box = int(sampling.get("min_box_support", 30))
    for arm, arm_id, sweep_id, ids in arm_rows:
        n_complete = store.count_complete(db_path, sweep_id)
        if n_complete < 5:
            analysis_reports.append({
                "arm_name": arm["name"],
                "arm_id": arm_id,
                "sweep_id": sweep_id,
                "error": f"Only {n_complete} complete scenarios; need >= 5",
            })
            continue
        min_support = max(5, min(min_box, n_complete))
        try:
            report = analyzer.analyze(
                sweep_id, db_path, config,
                use_all_data=False,
                lambda1=lambda1,
                lambda2=lambda2,
                emit_finding=True,
                min_support=min_support,
            )
        except Exception as exc:
            report = {"arm_name": arm["name"], "arm_id": arm_id,
                      "sweep_id": sweep_id, "error": str(exc)}
        report["arm_name"] = arm["name"]
        report["arm_id"] = arm_id
        if "error" not in report:
            store.save_finding(db_path, sweep_id, report)
        analysis_reports.append(report)
    return analysis_reports


def _apply_total_budget(arms: list[dict], remaining: int | None) -> list[dict]:
    if remaining is None:
        return arms
    accepted = []
    for arm in arms:
        quota = int(arm["quota"])
        if quota <= remaining:
            accepted.append(arm)
            remaining -= quota
            continue
        if remaining >= 5:
            reduced = dict(arm)
            reduced["quota"] = int(remaining)
            accepted.append(reduced)
        remaining = 0
        break
    return accepted


def _next_round_arms(config, base_arms, previous_planned, reports, input_specs,
                     campaign_id, round_number, options):
    fresh = adaptive.fresh_control_arms(base_arms, campaign_id, round_number, options)
    planned_by_name = {arm["name"]: arm for arm in previous_planned}
    previous_with_ids = []
    for report in reports:
        parent = planned_by_name.get(report.get("arm_name"))
        if parent is None:
            continue
        parent = dict(parent)
        parent["arm_id"] = report.get("arm_id") or parent.get("arm_id")
        previous_with_ids.append(parent)

    children = adaptive.generate_adaptive_arms(
        previous_with_ids, reports, input_specs, campaign_id, round_number, options)
    next_arms = fresh + children
    if int(options.get("exploration_quota", 0) or 0) > 0:
        next_arms.append(adaptive.exploration_arm(
            campaign_id, round_number, int(options["exploration_quota"])))
    elif not children and options.get("fallback_exploration", True):
        next_arms.append(adaptive.exploration_arm(
            campaign_id, round_number, int(options.get("fallback_quota", 10))))
    for arm in next_arms:
        arm["round_number"] = round_number
        arm.setdefault("origin", "adaptive")
    return next_arms


def run_multi_arm(config: dict, db_path: str, workers: int, timeout: int,
                  keep_workdirs: bool = False, dry_run: bool = False,
                  analyze: bool = True, lambda1: float = 1.0, lambda2: float = 0.0,
                  rounds: int | None = None):
    # Import here to avoid a cycle for callers that only validate configs.
    from core import runner as runner_mod

    options = adaptive.multi_arm_options(config, rounds)
    if options["rounds"] > 1 and not options["enabled"]:
        raise ValueError("multi_arm.adaptive.enabled=false is incompatible with iterative rounds; set multi_arm.rounds=1")
    if options["rounds"] > 1 and not analyze and options["enabled"]:
        raise ValueError("Iterative multi-arm requires analysis; remove --no-analyze or set multi_arm.rounds=1")

    input_proc, _ = runner_mod._load_adapter(config["tool"]["adapter"])
    input_specs = input_proc.discover_inputs(config["tool"]["adapter_config"])
    base_config_arms = load_arms(config)
    first_round = prepare_arms(base_config_arms, input_specs)

    if dry_run:
        print_plan(config, first_round, round_number=1, rounds=options["rounds"])
        if options["rounds"] > 1:
            console.print("[dim]Later rounds are generated from analysis of round 1; dry-run shows the configured round only.[/dim]")
        return {"planned": first_round, "executed": 0, "rounds": options["rounds"]}

    store.init_db(db_path)
    ensure_tables(db_path)
    campaign_name = str((config.get("project") or {}).get("name") or Path(db_path).stem)
    lock = runner_mod._lock_db(db_path)  # one long-lived lock for the whole campaign
    all_scenarios: list[dict] = []
    all_scenario_ids: list[int] = []
    all_analysis_reports: list[dict] = []
    total_planned = 0
    n_ok_total = 0
    try:
        with sqlite3.connect(db_path) as conn:
            cur = conn.execute("INSERT INTO campaigns(name, config_json) VALUES (?, ?)",
                               (campaign_name, json.dumps(config, separators=(",", ":"))))
            campaign_id = int(cur.lastrowid)

        max_total = (config.get("campaign") or {}).get("max_scenarios")
        max_total = int(max_total) if max_total is not None else None
        planned = first_round
        for round_number in range(1, options["rounds"] + 1):
            remaining = None if max_total is None else max_total - total_planned
            planned = _apply_total_budget(planned, remaining)
            if not planned:
                console.print(f"[yellow]Stopping before round {round_number}: campaign.max_scenarios reached.[/yellow]")
                break

            # Validate feasibility before creating campaign rows for this round.
            sampled = {arm["name"]: _sample_arm(arm, input_specs, arm["quota"], int(arm["sampler"]["seed"]))
                       for arm in planned}
            print_plan(config, planned, round_number=round_number, rounds=options["rounds"])

            arm_rows = []
            round_scenarios: list[dict] = []
            round_scenario_ids: list[int] = []
            scenario_arm_rows: list[tuple[int, int, str]] = []
            for arm in planned:
                sampler = arm["sampler"]
                sweep_id = store.create_sweep(
                    db_path, arm.get("sweep_type", "multi_arm"), arm["quota"],
                    f"multi-arm campaign {campaign_id} round {round_number}: {arm['name']}",
                )
                with sqlite3.connect(db_path) as conn:
                    cur = conn.execute(
                        "INSERT INTO campaign_arms(campaign_id, name, sweep_id, quota, sampler_type, sampler_json, "
                        "round_number, parent_arm_id, origin, rationale) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (campaign_id, arm["name"], sweep_id, arm["quota"],
                         str(sampler.get("type", "uniform")), json.dumps(sampler, sort_keys=True),
                         int(arm.get("round_number", round_number)), arm.get("parent_arm_id"),
                         str(arm.get("origin", "configured")), arm.get("rationale")),
                    )
                    arm_id = int(cur.lastrowid)

                scenarios = sampled[arm["name"]]
                ids = store.create_scenarios(db_path, sweep_id, scenarios)
                arm["arm_id"] = arm_id
                arm_rows.append((arm, arm_id, sweep_id, ids))
                round_scenarios.extend(scenarios)
                round_scenario_ids.extend(ids)
                scenario_arm_rows.extend((sid, arm_id, arm["name"]) for sid in ids)
                total_planned += len(ids)

            with sqlite3.connect(db_path) as conn:
                conn.executemany(
                    "INSERT INTO scenario_arms(scenario_id, arm_id, arm_name) VALUES (?, ?, ?)",
                    scenario_arm_rows,
                )

            n_ok = runner_mod.execute_scenarios(
                config, round_scenarios, round_scenario_ids, db_path,
                workers=workers, timeout=timeout, keep_workdirs=keep_workdirs,
            )
            n_ok_total += n_ok
            all_scenarios.extend(round_scenarios)
            all_scenario_ids.extend(round_scenario_ids)

            for arm, arm_id, sweep_id, ids in arm_rows:
                n_complete = store.count_complete(db_path, sweep_id)
                store.complete_sweep(db_path, sweep_id, n_complete)
                with sqlite3.connect(db_path) as conn:
                    conn.execute("UPDATE campaign_arms SET status=? WHERE arm_id=?",
                                 ("complete" if n_complete == len(ids) else "partial", arm_id))

            reports = _analysis_reports_for_round(config, db_path, arm_rows,
                                                  analyze, lambda1, lambda2)
            all_analysis_reports.extend(reports)

            if round_number < options["rounds"]:
                next_arms = _next_round_arms(config, base_config_arms, planned, reports,
                                             input_specs, campaign_id, round_number + 1,
                                             options)
                planned = prepare_arms(next_arms, input_specs)

        summary = summarize_campaign(config, db_path, campaign_id)
        console.print(f"\n[bold]Multi-arm campaign {campaign_id} complete.[/bold] "
                      f"{n_ok_total}/{len(all_scenario_ids)} scenarios succeeded across "
                      f"{options['rounds']} planned round(s).")
        console.print(summary)
        return {"campaign_id": campaign_id, "n_ok": n_ok_total, "scenario_ids": all_scenario_ids,
                "analysis_reports": all_analysis_reports, "rounds": options["rounds"]}
    finally:
        lock.close()


def summarize_campaign(config: dict, db_path: str, campaign_id: int) -> str:
    with sqlite3.connect(db_path) as conn:
        arm_rows = conn.execute(
            "SELECT arm_id, name, sweep_id, quota, status, round_number, origin, parent_arm_id FROM campaign_arms WHERE campaign_id=? ORDER BY round_number, arm_id",
            (campaign_id,),
        ).fetchall()

    lines = []
    for arm_id, name, sweep_id, quota, status, round_number, origin, parent_arm_id in arm_rows:
        inputs, outputs = store.load_sweep_data(db_path, sweep_id)
        valid = sorted({r["scenario_id"] for r in outputs})
        label = f"r{round_number} {name}"
        if parent_arm_id:
            label += f" (child of arm {parent_arm_id})"
        if not valid:
            lines.append(f"{label}: 0/{quota} complete [{origin}, {status}]")
            continue
        out_map: dict[int, dict[str, float]] = {}
        for r in outputs:
            out_map.setdefault(r["scenario_id"], {})[r["metric"]] = r["value"] if r["value"] is not None else math.nan
        metric = config.get("objective", {}).get("critical_metric")
        primary = np.array([out_map[s].get(metric, np.nan) for s in valid], dtype=float)
        # Match core.analyzer: criticality operates on a "higher is worse" scale.
        direction = str(config.get("objective", {}).get("critical_direction", "above")).strip().lower().replace("_", "-")
        internal = (100.0 - primary) if direction in {"below", "lower", "lower-is-worse", "low"} else primary
        tau, source = criticality.resolve_tau(config, db_path, internal[np.isfinite(internal)])
        forced, _ = criticality.critical_also_mask(config, valid, out_map, db_path)
        mask = criticality.critical_mask(config, internal, tau, forced=forced)
        ncrit = int(mask.sum())
        lines.append(f"{label}: {len(valid)}/{quota} complete, {ncrit} critical ({100*ncrit/max(len(valid),1):.1f}%), tau_source={source} [{origin}, {status}]")
    return "\n".join(lines)
