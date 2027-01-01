"""
Hampton Roads hurricane-evacuation adapter: input processor.

The harness inputs are scalar knobs applied to one fixed base scenario
(a Simulation_Engine_Inputs/ES-XX directory):

  response_hours   departure response-curve duration (rounded to whole hours)
  demand_scale     multiplier on every TAZ's total evacuating vehicles
  background_mult  multiplier on background_traffic_proportions (clipped to [0, 1])
  <closure id>     hour-0 permanent closure toggle, one per entry in closures.json;
                   CLOSED iff value > closure_threshold. With the optional
                   adapter_config.closure_lane_threshold set (below closure_threshold)
                   the input has three ordered states instead:
                     value <= closure_lane_threshold   open
                     up to closure_threshold           closure_lanes_left lanes stay
                                                       open (default 1), speed unchanged
                     value > closure_threshold         closed

  band<k>_loss     (optional; only when adapter_config.bands_file is set) fractional
                   capacity loss in spatial band k (B1 = next to the exits ... BN = east
                   coast; bands from evacuation/spatial_layers/cut_bands.py). Every
                   segment of every link in the band gets Freeflow_Speed * (1 - loss);
                   engine capacity is Freeflow_Speed x 30 x lanes, so capacity (and
                   free-flow speed) drop by that fraction. Nominal 0 = unchanged network.
                   Set adapter_config.closures to [] to run bands without closures.

  scenario         (optional; only when adapter_config.scenarios is set) which base
                   scenario to run: [0,1] is split into equal bins over the scenario
                   list sorted by baseline clearance (lightest first), so the input is
                   an ordinal severity axis and PRIM bounds on it are meaningful.
                   The spec carries that scenario's baseline so build_and_run.py
                   can report added_clearance_h = clearance_h - baseline.

Nominal values reproduce the calibrated baseline exactly (original 8-hr
departure schedule, original background file, no closures). A toggle's nominal
equals closure_threshold (closure_lane_threshold in three-state mode), so the
harness's "value > nominal" degraded test in the SP/surprise math is true exactly
when the closure or lane closure is applied.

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
    "US58_WB_BowersHill": "US-58/13/460 westbound, Bowers Hill to Suffolk (main route) closed from hour 0",
    "I264_WB_VaBeach": "I-264 westbound, Virginia Beach oceanfront to I-64 (main route) closed from hour 0",
    "Jefferson_NB": "Jefferson Ave northbound, Newport News (arterial) closed from hour 0",
    "US60_WB_Williamsburg": "Merrimac Trl and Richmond Rd westbound beside I-64 (arterial) closed from hour 0",
    "VA10_WB_IsleOfWight_Surry": "Brewers Neck Blvd, Benns Church Blvd and VA-10 westbound (arterial) closed from hour 0",
    "NorthSuffolk_WB": "VA-164 and Bridge Rd westbound (arterial) closed from hour 0",
    "VaBeach_Local": "Virginia Beach Blvd, 22nd St and Birdneck Rd outbound (arterial) closed from hour 0",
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


def closure_thresholds(adapter_config: dict) -> tuple[float | None, float]:
    """(lane_threshold, closure_threshold); lane_threshold is None in two-state mode."""
    thr = float(adapter_config.get("closure_threshold", 0.75))
    lane = adapter_config.get("closure_lane_threshold")
    if lane is None:
        return None, thr
    lane = float(lane)
    if not 0.0 <= lane < thr:
        raise ValueError(f"closure_lane_threshold {lane} must be in [0, closure_threshold {thr})")
    left = adapter_config.get("closure_lanes_left", 1)
    if isinstance(left, bool) or not isinstance(left, int) or left < 1:
        raise ValueError(f"closure_lanes_left must be a whole number >= 1, not {left!r}")
    return lane, thr


def two_state_closures(adapter_config: dict) -> set[str]:
    """Corridors that are already one lane: in lanes mode they stay open up to closure_threshold."""
    names = set(adapter_config.get("two_state_closures", []))
    unknown = names - set(adapter_config.get("closures", DEFAULT_CLOSURES))
    if unknown:
        raise ValueError(f"two_state_closures not in closures: {sorted(unknown)}")
    return names


def band_layout(adapter_config: dict) -> list[str]:
    """Band names from adapter_config.bands_file (cut_bands.py output), or []."""
    path = adapter_config.get("bands_file")
    if not path:
        return []
    with open(path) as f:
        return list(json.load(f)["names"])


def band_input_ids(adapter_config: dict) -> list[str]:
    return [f"band{k + 1}_loss" for k in range(len(band_layout(adapter_config)))]


def fleet_scenarios(adapter_config: dict) -> list[tuple[str, float]]:
    """[(scenario, baseline_h)] sorted by baseline clearance, or [] if single-scenario."""
    names = adapter_config.get("scenarios") or []
    if not names:
        return []
    base = adapter_config.get("scenario_baselines_h", {})
    missing = [n for n in names if n not in base]
    if missing:
        raise ValueError(f"scenario_baselines_h missing for {missing}")
    for n in names:
        if not os.path.isdir(os.path.join(adapter_config["scenarios_root"], n)):
            raise ValueError(f"scenario dir not found: {n}")
    return sorted(((n, float(base[n])) for n in names), key=lambda t: (t[1], t[0]))


def scenario_for(value: float, adapter_config: dict) -> tuple[int, str, float]:
    """Map a [0,1] scenario input to (index, name, baseline_h): equal-width bins."""
    fl = fleet_scenarios(adapter_config)
    i = min(len(fl) - 1, max(0, int(float(value) * len(fl))))
    return (i, *fl[i])


def _scenario_nominal(adapter_config: dict) -> float:
    """Just below the top edge of nominal_scenario's bin (default: base_scenario, else
    the lightest). It still maps to that scenario (smoke run = its baseline), and the
    analyzer's "value > nominal = elevated" test is then true exactly for heavier
    scenarios, not for the upper half of the nominal scenario's own bin."""
    fl = fleet_scenarios(adapter_config)
    names = [n for n, _ in fl]
    want = adapter_config.get("nominal_scenario", adapter_config.get("base_scenario"))
    i = names.index(want) if want in names else 0
    return (i + 1) / len(fl) - 1e-6


def discover_inputs(adapter_config: dict) -> list[dict]:
    lane_thr, thr = closure_thresholds(adapter_config)
    left = adapter_config.get("closure_lanes_left", 1)
    two_state = two_state_closures(adapter_config)
    rule2 = f" (applied iff value > {thr})"
    rule = (rule2 if lane_thr is None else
            f"; three states: open if value <= {lane_thr}, {left} lane(s) left open if "
            f"{lane_thr} < value <= {thr}, fully closed if value > {thr}")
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
    fl = fleet_scenarios(adapter_config)
    if fl:
        specs.append({
            "id": "scenario", "type": "float", "range": [0.0, 1.0],
            "nominal": _scenario_nominal(adapter_config),
            "description": "Base evacuation scenario, ordinal by baseline clearance: [0,1] split into "
                           f"{len(fl)} equal bins, lightest first: "
                           + ", ".join(f"{n} ({b:g} h)" for n, b in fl),
        })
    for name in _closure_links(adapter_config):
        desc = CLOSURE_DESCRIPTIONS.get(name, f"{name} closed from hour 0")
        lanes = lane_thr is not None and name not in two_state
        specs.append({
            "id": name, "type": "float", "range": [0.0, 1.0],
            "nominal": lane_thr if lanes else thr,
            "description": desc.replace(" closed from hour 0", ", from hour 0") + rule if lanes else desc + rule2,
        })
    bl = adapter_config.get("band_loss_range", [0.0, 0.5])
    for bid, bname in zip(band_input_ids(adapter_config), band_layout(adapter_config)):
        specs.append({
            "id": bid, "type": "float", "range": [float(bl[0]), float(bl[1])], "nominal": 0.0,
            "description": f"Fractional capacity loss on every road in spatial band {bname} "
                           "(bands ordered from the exits to the east coast, equal shares of "
                           "evacuation vehicle-miles): free-flow speed and capacity x (1 - loss) "
                           "from hour 0",
        })
    return specs


def process(scenario: dict, adapter_config: dict) -> str:
    specs = {s["id"]: s for s in discover_inputs(adapter_config)}
    lane_thr, thr = closure_thresholds(adapter_config)
    links = _closure_links(adapter_config)

    def val(k):
        return float(scenario.get(k, specs[k]["nominal"]))

    closed = [n for n in links if val(n) > thr]
    lanes = [] if lane_thr is None else [
        n for n in links if lane_thr < val(n) <= thr and n not in two_state_closures(adapter_config)]
    closed_links = {l for n in closed for l in links[n]}
    if "scenario" in specs:
        s_idx, s_name, s_base = scenario_for(val("scenario"), adapter_config)
    else:
        s_idx, s_name, s_base = 0, adapter_config["base_scenario"], \
            adapter_config.get("scenario_baselines_h", {}).get(adapter_config["base_scenario"])
    spec = {
        "base_dir": os.path.join(adapter_config["scenarios_root"], s_name),
        "scenario": s_name,
        "scenario_index": s_idx,
        "baseline_h": s_base,
        "engine": adapter_config["engine"],
        "engine_settings": adapter_config.get("engine_settings", {}),
        "engine_timeout": adapter_config.get("engine_timeout", "7h"),
        "num_threads": int(adapter_config.get("num_threads", 3)),
        "archive_dir": adapter_config.get("archive_dir", ""),
        "response_hours": int(round(val("response_hours"))),
        "demand_scale": val("demand_scale"),
        "background_mult": val("background_mult"),
        "closures": closed,
        "closed_links": sorted(closed_links),
        "lane_closures": lanes,
        "lane_closed_links": sorted({l for n in lanes for l in links[n]} - closed_links),
        "lanes_left": int(adapter_config.get("closure_lanes_left", 1)),
        "bands_file": adapter_config.get("bands_file", ""),
        "band_loss": {bid: val(bid) for bid in band_input_ids(adapter_config)},
        "band_speed_floor_mph": float(adapter_config.get("band_speed_floor_mph", 65.01)),
        "inputs": {k: val(k) for k in specs},
    }
    fd, path = tempfile.mkstemp(prefix="hr_evac_spec_", suffix=".json")
    with os.fdopen(fd, "w") as f:
        json.dump(spec, f, indent=1)
    return path


def describe_model(adapter_config: dict) -> dict:
    lane_thr, thr = closure_thresholds(adapter_config)
    return {
        "summary": (
            "Mesoscopic hurricane-evacuation traffic simulation of Hampton Roads, Virginia "
            + (f"(base scenarios {', '.join(n for n, _ in fleet_scenarios(adapter_config))}, chosen by the "
               "'scenario' input; ~2,200 TAZs, ~13k links). "
               if fleet_scenarios(adapter_config) else
               f"(base scenario {adapter_config['base_scenario']}; ~2,200 TAZs, ~13k links). ")
            + "Vehicles depart per an hourly schedule, are admitted onto A* paths only up to the "
            "remaining hourly capacity of every segment on the path (unadmitted flow waits at the "
            "origin), and the run ends when every zone is empty. Water crossings (HRBT, MMMBT, "
            "Downtown Tunnel, JRB) and the western exits are the main routes."
        ),
        "input_semantics": (
            "response_hours/demand_scale/background_mult are continuous; above nominal is the "
            "expected-worse direction for demand and background. Each closure input "
            + (f"is a toggle: closed iff value > {thr}. " if lane_thr is None else
               f"has three ordered states: open if value <= {lane_thr}, only "
               f"{adapter_config.get('closure_lanes_left', 1)} lane(s) left open (speed unchanged) up to "
               f"{thr}, fully closed above {thr}. Values within a state are equivalent. ")
            + "Closures are hour-0 and "
            "permanent (timed closures are not supported by the engine)."
            + (" band<k>_loss inputs degrade a whole spatial band (B1 next to the exits, last band on "
               "the east coast): capacity and free-flow speed x (1 - loss); "
               "higher loss = worse." if band_layout(adapter_config) else "")
            + (" 'scenario' is ordinal: higher = heavier base scenario (longer baseline clearance); "
               "use added_clearance_h (clearance minus that scenario's own baseline) to compare "
               "across scenarios." if fleet_scenarios(adapter_config) else "")
        ),
    }
