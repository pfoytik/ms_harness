"""
Hampton Roads evacuation adapter: output processor.
Reads result_<scenario_id>.json written by build_and_run.py.
"""

import json
import math
import os


def process(output_dir: str, scenario_id: str) -> dict:
    with open(os.path.join(output_dir, f"result_{scenario_id}.json")) as f:
        res = json.load(f)
    out = {k: float(v) for k, v in res.items()}
    bad = [k for k, v in out.items() if not math.isfinite(v)]
    if bad:
        raise ValueError(f"non-finite metrics: {bad}")
    if out.get("closed_link_veh", 0) > 0:
        raise ValueError(f"closure not applied: {out['closed_link_veh']} veh on a closed link")
    return out
