#!/usr/bin/env python3
"""Pre-specified counterfactual pilot for the net_local_02 Bayesian attack model.

Question: with the node-32 -> exit-33 shortcut removed, can the attacker still
drive overall resilience <= threshold when exits are only moderately elevated and
the near-exit rung is suppressed, and does the mid-ladder chokepoint (10-13)
control that outcome?

This is a fixed-design pilot, not an AI-proposed sweep. Scenarios are stratified
by exit band and mid-ladder level; all other parameters are sampled uniformly.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.runner import run_batch
from core.store import init_db, create_sweep, complete_sweep, _connect

NODES = [str(i) for i in range(1, 35)]
EXIT_NODES = {"33", "34"}
NODE32 = "32"
NEAR_EXIT = [str(i) for i in range(23, 32)]  # 23..31; 32 handled separately
MID_LADDER = [str(i) for i in range(10, 14)]
OTHER = [n for n in NODES if n not in EXIT_NODES | {NODE32} | set(NEAR_EXIT) | set(MID_LADDER)]

EXIT_BANDS = {
    "exit_0.45_0.50": (0.45, 0.50),
    "exit_0.50_0.55": (0.50, 0.55),
    "exit_0.55_0.60": (0.55, 0.60),
}
MID_LEVELS = {
    "mid_low": (0.01, 0.30),
    "mid_high": (0.70, 0.99),
}


def sample_scenario(rng: np.random.Generator, exit_band: tuple[float, float], mid_range: tuple[float, float]) -> dict[str, float]:
    s = {n: float(rng.uniform(0.01, 0.99)) for n in OTHER}
    # Pre-specified counterfactual: remove the node-32 shortcut entirely.
    s[NODE32] = 0.0
    # Suppress the near-exit collective gate 23-31.
    for n in NEAR_EXIT:
        s[n] = float(rng.uniform(0.01, 0.30))
    # Contrast the alleged chokepoint.
    for n in MID_LADDER:
        s[n] = float(rng.uniform(*mid_range))
    # Moderate exit band; independent sampling within band.
    for n in EXIT_NODES:
        s[n] = float(rng.uniform(*exit_band))
    return s


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "tools/bayes_sampler/harness_config.abs10.json"))
    ap.add_argument("--db", default=str(ROOT / "db/counterfactual_pilot.db"))
    ap.add_argument("--n-per-stratum", type=int, default=400)
    ap.add_argument("--seed", type=int, default=20261129)
    ap.add_argument("--analyze-only", action="store_true")
    args = ap.parse_args()

    config = json.loads(Path(args.config).read_text())
    db = Path(args.db)
    if not args.analyze_only:
        if db.exists():
            raise SystemExit(f"refusing to overwrite existing DB: {db}")
        init_db(str(db))
        rng = np.random.default_rng(args.seed)
        for exit_name, exit_band in EXIT_BANDS.items():
            for mid_name, mid_range in MID_LEVELS.items():
                stratum = f"{exit_name}__{mid_name}"
                scenarios = [sample_scenario(rng, exit_band, mid_range) for _ in range(args.n_per_stratum)]
                sweep_id = create_sweep(str(db), "counterfactual", len(scenarios), notes=stratum)
                print(f"[stratum] {stratum}: sweep_id={sweep_id} n={len(scenarios)}", flush=True)
                n_ok = run_batch(config, scenarios, sweep_id, str(db))
                complete_sweep(str(db), sweep_id, n_ok)
                print(f"[done] {stratum}: {n_ok}/{len(scenarios)} complete", flush=True)

    # Analysis
    conn = _connect(str(db))
    rows = conn.execute(
        """
        SELECT s.notes AS stratum, o.value AS resilience
        FROM sweeps s
        JOIN scenarios sc ON sc.sweep_id = s.sweep_id
        JOIN outputs o ON o.scenario_id = sc.scenario_id
        WHERE s.sweep_type = 'counterfactual' AND o.metric = 'overall_system_resilience'
        ORDER BY s.sweep_id, sc.scenario_id
        """
    ).fetchall()
    if not rows:
        raise SystemExit("No completed scenarios found")

    pooled_crit = sum(r["resilience"] <= 10.0 for r in rows)
    print("\n=== Counterfactual pilot: resilience <= 10 ===")
    print(f"total complete: {len(rows)}  critical: {pooled_crit} ({100*pooled_crit/len(rows):.2f}%)")
    for stratum in sorted({r["stratum"] for r in rows}):
        vals = [r["resilience"] for r in rows if r["stratum"] == stratum]
        crit = sum(v <= 10.0 for v in vals)
        print(f"{stratum:32s} n={len(vals):4d} critical={crit:3d} ({100*crit/len(vals):5.2f}%) median={np.median(vals):6.2f} min={min(vals):6.2f}")
    conn.close()
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
