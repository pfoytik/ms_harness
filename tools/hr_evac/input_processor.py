"""
Hampton Roads hurricane-evacuation adapter: input processor.

The harness inputs are scalar knobs applied to one fixed base scenario
(a Simulation_Engine_Inputs/ES-XX directory):

  response_hours   departure response-curve duration (rounded to whole hours)
  demand_scale     multiplier on every TAZ's total evacuating vehicles
  background_mult  multiplier on background_traffic_proportions (clipped to [0, 1])
  <closure id>     hour-0 permanent closure toggle, one per entry in closures.json;
                   CLOSED iff value > closure_threshold

Nominal values reproduce the calibrated baseline exactly (original 8-hr
departure schedule, original background file, no closures). A toggle's nominal
equals closure_threshold, so the harness's "value > nominal" degraded test in
the SP/surprise math is true exactly when the closure is applied.

process() does not build the case (scenario.xml is 28-47 MB); it writes a small
JSON spec that run_model.sh -> build_and_run.py turns into a case directory
inside the harness's per-scenario OUTPUT_DIR.
"""

import json
import os
import tempfile

DEFAULT_CLOSURES = [
    "HRBT_NB", "MMMBT_NB", "DowntownTunnel_WB", "JRB",
    "I64_WB_Williamsburg", "US58_WB_Suffolk", "US460_WB", "US17_NB_Gloucester",
]

CLOSURE_DESCRIPTIONS = {
    "HRBT_NB": "Hampton Roads Bridge-Tunnel (I-64) northbound closed from hour 0",
    "MMMBT_NB": "Monitor-Merrimac Memorial Bridge-Tunnel (I-664) northbound closed from hour 0",
    "DowntownTunnel_WB": "Downtown Tunnel (I-264) westbound closed from hour 0",
    "JRB": "James River Bridge (US-17/258) closed from hour 0",
    "I64_WB_Williamsburg": "I-64 westbound 15.7-mile section near Williamsburg closed from hour 0",
    "US58_WB_Suffolk": "US-58 westbound near Suffolk closed from hour 0",
    "US460_WB": "US-460 westbound closed from hour 0",
    "US17_NB_Gloucester": "US-17 northbound in Gloucester closed from hour 0",
}


def _closure_links(adapter_config: dict) -> dict:
    with open(adapter_config["closures_file"]) as f:
        allc = json.load(f)
    # JRB is not a separate entry in closures.json: it is the link AllCrossings
    # adds on top of HRBT + MMMBT + Downtown Tunnel.
    if "JRB" not in allc and "AllCrossings" in allc:
        others = set()
        for k in ("HRBT_NB", "MMMBT_NB", "DowntownTunnel_WB"):
            others |= set(allc.get(k, []))
        allc["JRB"] = [l for l in allc["AllCrossings"] if l not in others]
    names = adapter_config.get("closures", DEFAULT_CLOSURES)
    missing = [n for n in names if n not in allc]
    if missing:
        raise ValueError(f"closures not in {adapter_config['closures_file']}: {missing}")
    return {n: [str(l) for l in allc[n]] for n in names}


def discover_inputs(adapter_config: dict) -> list[dict]:
    thr = float(adapter_config.get("closure_threshold", 0.75))
    rh = adapter_config.get("response_hours_range", [2, 24])
    ds = adapter_config.get("demand_scale_range", [0.8, 1.2])
    bg = adapter_config.get("background_mult_range", [0.5, 1.5])
    specs = [
        {"id": "response_hours", "type": "float", "range": [float(rh[0]), float(rh[1])], "nominal": 8.0,
         "description": "Departure response-curve duration in hours (rounded); 8 = original calibrated schedule, "
                        "other values = logistic curve preserving each TAZ's total"},
        {"id": "demand_scale", "type": "float", "range": [float(ds[0]), float(ds[1])], "nominal": 1.0,
         "description": "Multiplier on total evacuating vehicles per TAZ (participation / shadow-evacuation uncertainty)"},
        {"id": "background_mult", "type": "float", "range": [float(bg[0]), float(bg[1])], "nominal": 1.0,
         "description": "Multiplier on background-traffic proportions (each adds 3.1*p+0.5 phantom length per vehicle), clipped to [0,1]"},
    ]
    for name in _closure_links(adapter_config):
        specs.append({
            "id": name, "type": "float", "range": [0.0, 1.0], "nominal": thr,
            "description": CLOSURE_DESCRIPTIONS.get(name, f"{name} closed from hour 0")
                           + f" (applied iff value > {thr})",
        })
    return specs


def process(scenario: dict, adapter_config: dict) -> str:
    specs = {s["id"]: s for s in discover_inputs(adapter_config)}
    thr = float(adapter_config.get("closure_threshold", 0.75))
    links = _closure_links(adapter_config)

    def val(k):
        return float(scenario.get(k, specs[k]["nominal"]))

    closed = [n for n in links if val(n) > thr]
    spec = {
        "base_dir": os.path.join(adapter_config["scenarios_root"], adapter_config["base_scenario"]),
        "engine": adapter_config["engine"],
        "engine_timeout": adapter_config.get("engine_timeout", "7h"),
        "num_threads": int(adapter_config.get("num_threads", 3)),
        "archive_dir": adapter_config.get("archive_dir", ""),
        "response_hours": int(round(val("response_hours"))),
        "demand_scale": val("demand_scale"),
        "background_mult": val("background_mult"),
        "closures": closed,
        "closed_links": sorted({l for n in closed for l in links[n]}),
        "inputs": {k: val(k) for k in specs},
    }
    fd, path = tempfile.mkstemp(prefix="hr_evac_spec_", suffix=".json")
    with os.fdopen(fd, "w") as f:
        json.dump(spec, f, indent=1)
    return path


def describe_model(adapter_config: dict) -> dict:
    return {
        "summary": (
            "Mesoscopic hurricane-evacuation traffic simulation of Hampton Roads, Virginia "
            f"(base scenario {adapter_config['base_scenario']}; ~2,200 TAZs, ~13k links). "
            "Vehicles depart per an hourly schedule, are admitted onto A* paths only up to the "
            "remaining hourly capacity of every segment on the path (unadmitted flow waits at the "
            "origin), and the run ends when every zone is empty. Binding bottlenecks are I-64, the "
            "Hampton Roads Beltway, and low-speed one-lane ramps; water crossings (HRBT, MMMBT, "
            "Downtown Tunnel, JRB) are the obvious single points of failure."
        ),
        "input_semantics": (
            "response_hours/demand_scale/background_mult are continuous; above nominal is the "
            "expected-worse direction for demand and background. Each closure input is a toggle: "
            f"closed iff value > {adapter_config.get('closure_threshold', 0.75)}. Closures are hour-0 and "
            "permanent (timed closures are not supported by the engine)."
        ),
    }
