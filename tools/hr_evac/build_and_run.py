#!/usr/bin/env python3
"""
Build one evacuation case from a spec JSON, run the engine, extract metrics.

usage: build_and_run.py SPEC_JSON SCENARIO_ID OUTPUT_DIR

Writes OUTPUT_DIR/result_<SCENARIO_ID>.json and deletes the bulky engine
output (comp/, temp/, scenario/departure/background copies). If spec
archive_dir is set, sim.log + spec + result are copied there for debugging.
"""

import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

STATIC = ["links.xml", "nodes.xml", "segments.xml", "turnmove.xml"]
K_TIMES_DURATION = 0.786 * 8  # same logistic fit as evacuation/gen_response_curve.py


def sigmoid_pct(duration):
    k = K_TIMES_DURATION / duration
    c = duration / 2
    F = lambda t: 1 / (1 + math.exp(-k * (t - c)))
    rates = [F(h + 1) - F(h) for h in range(duration)]
    tot = sum(rates)
    return [r / tot for r in rates]


def write_departures(src, dst, hours, new_demand):
    """Write the departure schedule. Each TAZ's total departures are set to
    new_demand[taz] (its TAZ_Demand in the case's scenario.xml): the engine only
    creates vehicles while a TAZ has vehicles remaining from TAZ_Demand, and a
    TAZ counts as evacuated only when that reaches zero, so the two must agree."""
    root = ET.parse(src).getroot()
    totals = {}
    for d in root.findall("Departure"):
        tid = d.findtext("TAZ_ID")
        totals[tid] = totals.get(tid, 0.0) + float(d.findtext("Departure_Rate"))
    factor = {t: (new_demand.get(t, tot) / tot if tot > 0 else 0.0) for t, tot in totals.items()}
    if hours == 8:
        # keep the original calibrated 8-hr shape, rescaled per TAZ
        for d in root.findall("Departure"):
            e = d.find("Departure_Rate")
            e.text = repr(round(float(e.text) * factor[d.findtext("TAZ_ID")], 6))
        ET.ElementTree(root).write(dst, encoding="UTF-8", xml_declaration=True)
        return
    pct = sigmoid_pct(hours)
    new = ET.Element("Departures")
    for tid, tot in totals.items():
        for h in range(hours):
            d = ET.SubElement(new, "Departure")
            ET.SubElement(d, "TAZ_ID").text = tid
            ET.SubElement(d, "From_Time").text = str(h * 3600)
            ET.SubElement(d, "To_Time").text = str(h * 3600 + 3599)
            ET.SubElement(d, "Departure_Rate").text = repr(round(tot * factor[tid] * pct[h], 6))
    ET.ElementTree(new).write(dst, encoding="UTF-8", xml_declaration=True)


TAZ_BLOCK = re.compile(r"<Impacted_TAZ>.*?</Impacted_TAZ>", re.S)


def scale_scenario_demand(sc, scale):
    """Scale TAZ_Demand (and Evacuee_Group Group_Demand, kept summing exactly to
    the new TAZ total) in scenario.xml text. Returns (new_text, {taz_id: new_demand})."""
    new_demand = {}

    def fix(m):
        blk = m.group(0)
        tid = re.search(r"<TAZ_ID>(\d+)</TAZ_ID>", blk).group(1)
        old = int(re.search(r"<TAZ_Demand>(\d+)</TAZ_Demand>", blk).group(1))
        new = int(round(old * scale))
        new_demand[tid] = new
        blk = re.sub(r"<TAZ_Demand>\d+</TAZ_Demand>", f"<TAZ_Demand>{new}</TAZ_Demand>", blk, count=1)
        groups = [int(x) for x in re.findall(r"<Group_Demand>(\d+)</Group_Demand>", blk)]
        if groups:
            gsum = sum(groups)
            target = new if gsum == old else int(round(gsum * scale))
            # largest-remainder rounding so the groups still sum exactly to target
            raw = [g * scale for g in groups]
            vals = [int(math.floor(r)) for r in raw]
            for i in sorted(range(len(raw)), key=lambda i: raw[i] - vals[i], reverse=True)[:target - sum(vals)]:
                vals[i] += 1
            it = iter(vals)
            blk = re.sub(r"<Group_Demand>\d+</Group_Demand>",
                         lambda _m: f"<Group_Demand>{next(it)}</Group_Demand>", blk)
        return blk

    return TAZ_BLOCK.sub(fix, sc), new_demand


def write_background(src, dst, mult):
    root = ET.parse(src).getroot()
    for p in root.findall("Proportion"):
        e = p.find("Background_Proportion")
        e.text = repr(min(1.0, max(0.0, float(e.text) * mult)))
    ET.ElementTree(root).write(dst, encoding="UTF-8", xml_declaration=True)


SEG_RE = re.compile(r"(<Segment><ID>[^<]*</ID><Link_ID>)([^<]*)(</Link_ID>.*?<Freeflow_Speed>)([^<]*)(</Freeflow_Speed>)")
FAST_NONRAMP_MPH = 65.0  # engine MAX_SPEED_FOR_SIGNAL: non-ramp links above it get no signals


def write_band_segments(src_dir, dst, spec):
    """segments.xml with Freeflow_Speed x (1 - loss) on every segment of every link
    in a degraded band. Engine capacity = Freeflow_Speed x 30 x lanes, so capacity
    falls by the same fraction. Non-ramp segments faster than 65 mph are floored just
    above 65 so the engine does not start treating them as signalised arterials.
    Returns (segments scaled, segments floored)."""
    band_of = json.load(open(spec["bands_file"]))["band_of_link"]
    loss = {k: spec["band_loss"].get(f"band{k + 1}_loss", 0.0) for k in set(band_of.values())}
    classes = dict(re.findall(r"<Link><ID>(\d+)</ID>.*?<Class>([^<]*)</Class>",
                              open(os.path.join(src_dir, "links.xml")).read()))
    floor = float(spec.get("band_speed_floor_mph", 65.01))
    n_scaled = n_floored = 0

    def fix(m):
        nonlocal n_scaled, n_floored
        lid = m.group(2)
        k = band_of.get(lid)
        f = loss.get(k, 0.0) if k is not None else 0.0
        if f <= 0.0:
            return m.group(0)
        ffs = float(m.group(4))
        new = ffs * (1.0 - f)
        if ffs > FAST_NONRAMP_MPH and classes.get(lid) != "Ramp" and new <= FAST_NONRAMP_MPH:
            new = floor
            n_floored += 1
        n_scaled += 1
        return f"{m.group(1)}{lid}{m.group(3)}{new!r}{m.group(5)}"

    txt = SEG_RE.sub(fix, open(os.path.join(src_dir, "segments.xml")).read())
    open(dst, "w").write(txt)
    return n_scaled, n_floored


LANE_RE = re.compile(r"(<Segment><ID>[^<]*</ID><Link_ID>)([^<]*)(</Link_ID>.*?<Number_of_Lanes>)(\d+)(</Number_of_Lanes>)")
UPSTREAM_RE = re.compile(r"<Upstream_Link><Upstream_Link_ID>([^<]*)</Upstream_Link_ID>.*?</Upstream_Link>", re.S)
DOWNSTREAM_RE = re.compile(r"(<Downstream_Link_ID>)([^<]*)(</Downstream_Link_ID><Lane_Count>)(\d+)(</Lane_Count>)")


def write_lane_closures(out, links, lanes_left):
    """Leave lanes_left lanes open on each link, free-flow speed unchanged, and cap the
    turn lanes into and out of those links to match. Edits segments.xml and turnmove.xml
    already in out; both may be symlinks to the shared inputs, so each link is dropped
    before writing. Links that already have lanes_left lanes or fewer stay as they are.
    Returns the number of links reduced."""
    links, seen, left = set(links), set(), {}

    def fix_segment(m):
        lid, lanes = m.group(2), int(m.group(4))
        if lid not in links:
            return m.group(0)
        seen.add(lid)
        if lanes <= lanes_left:
            return m.group(0)
        left[lid] = lanes_left
        return f"{m.group(1)}{lid}{m.group(3)}{lanes_left}{m.group(5)}"

    def fix_turns(m):
        up = m.group(1)

        def cap(d):
            n = int(d.group(4))
            n = min(n, left.get(up, n), left.get(d.group(2), n))
            return f"{d.group(1)}{d.group(2)}{d.group(3)}{n}{d.group(5)}"
        return DOWNSTREAM_RE.sub(cap, m.group(0))

    for name, rx, fix in (("segments.xml", LANE_RE, fix_segment), ("turnmove.xml", UPSTREAM_RE, fix_turns)):
        path = os.path.join(out, name)
        with open(path) as f:
            txt = rx.sub(fix, f.read())
        os.unlink(path)
        with open(path, "w") as f:
            f.write(txt)
    if seen != links:
        raise RuntimeError(f"lane-closure links not in segments.xml: {sorted(links - seen)}")
    return len(left)


def build_case(spec, out):
    base = spec["base_dir"]
    degrade = any(v > 0.0 for v in spec.get("band_loss", {}).values())
    spec["_band_stats"] = (0, 0)
    for f in STATIC:
        if f == "segments.xml" and degrade:
            spec["_band_stats"] = write_band_segments(base, os.path.join(out, f), spec)
            continue
        os.symlink(os.path.realpath(os.path.join(base, f)), os.path.join(out, f))
    spec["_lane_links"] = 0
    if spec.get("lane_closed_links"):
        spec["_lane_links"] = write_lane_closures(out, spec["lane_closed_links"], spec["lanes_left"])

    sc_src = os.path.join(base, "scenario.xml")
    scale = spec["demand_scale"]
    sc = None
    new_demand = {}
    if scale != 1.0 or spec["closed_links"]:
        sc = open(sc_src).read()
    if scale != 1.0:
        sc, new_demand = scale_scenario_demand(sc, scale)

    # departures
    if spec["response_hours"] == 8 and scale == 1.0:
        os.symlink(os.path.realpath(os.path.join(base, "departure_schedules.xml")),
                   os.path.join(out, "departure_schedules.xml"))
    else:
        write_departures(os.path.join(base, "departure_schedules.xml"),
                         os.path.join(out, "departure_schedules.xml"),
                         spec["response_hours"], new_demand)

    # background traffic
    if spec["background_mult"] == 1.0:
        os.symlink(os.path.realpath(os.path.join(base, "background_traffic_proportions.xml")),
                   os.path.join(out, "background_traffic_proportions.xml"))
    else:
        write_background(os.path.join(base, "background_traffic_proportions.xml"),
                         os.path.join(out, "background_traffic_proportions.xml"),
                         spec["background_mult"])

    # closures: one hour-0 permanent Evolved_Network block (same-hour blocks must be merged)
    if spec["closed_links"]:
        if sc.count("<Evolved_Networks />") != 1:
            raise RuntimeError("base scenario.xml must have exactly one empty <Evolved_Networks />")
        blk = ("<Evolved_Networks><Evolved_Network><From_Time>0</From_Time><Removed_Links>"
               + "".join(f"<Removed_Link><Link_ID>{l}</Link_ID></Removed_Link>" for l in spec["closed_links"])
               + "</Removed_Links></Evolved_Network></Evolved_Networks>")
        sc = sc.replace("<Evolved_Networks />", blk)
    if sc is not None:
        open(os.path.join(out, "scenario.xml"), "w").write(sc)
    else:
        os.symlink(os.path.realpath(sc_src), os.path.join(out, "scenario.xml"))

    sid = re.search(r"Scenario_ID=(\d+)", open(os.path.join(base, "settings.txt")).read()).group(1)
    o = os.path.abspath(out)
    with open(os.path.join(out, "settings.txt"), "w") as f:
        f.write(f"""Scenario_ID={sid}
Working_Directory={o}
Num_Threads={spec['num_threads']}
Stochastic=0
accidentRun=0
Scenario_Description_File={o}/scenario.xml
Nodes_File={o}/nodes.xml
Links_File={o}/links.xml
Segments_File={o}/segments.xml
Turnmove_File={o}/turnmove.xml
Departure_Schedules_File={o}/departure_schedules.xml
Background_Traffic_Proportions_File={o}/background_traffic_proportions.xml
Regional_Min_Light_Cycle_Length=15
Local_Min_Light_Cycle_Length=10
""")
    extra = spec.get("engine_settings") or {}
    if extra:
        path = os.path.join(out, "settings.txt")
        taken = {l.split("=")[0] for l in open(path)}
        clash = taken & set(extra)
        if clash:
            raise ValueError(f"engine_settings may not replace {sorted(clash)}")
        with open(path, "a") as f:
            f.writelines(f"{k}={v}\n" for k, v in extra.items())
    if new_demand:
        return sum(new_demand.values())
    return sum(int(x) for x in re.findall(r"<TAZ_Demand>(\d+)</TAZ_Demand>",
                                          sc if sc is not None else open(sc_src).read()))


ENGINE_INCOMPLETE_EVAC = 100  # AppSettings.SIMULATION_COMPLETED_INCOMPLETE_EVAC


def extract(out, closed_links, stranded_clearance_h=120.0):
    """Same definitions as closure_weekend/extract.py (clearance = first Zone_Status
    sample with zero vehicles remaining in every zone)."""
    comp = os.path.join(out, "comp")
    clear_s, last_h, closed_veh, remaining = None, 0, 0, 0
    hours = sorted(int(h) for h in os.listdir(comp) if h.isdigit()) if os.path.isdir(comp) else []
    if hours:
        last_h = hours[-1]
    for h in hours:
        try:
            r = ET.parse(f"{comp}/{h}/Zone_Status.xml").getroot()
        except Exception:
            continue
        for s in r.findall("Zone_Vehicle_Sample"):
            remaining = sum(int(z.findtext("Number_of_Vehicles_Remaining")) for z in s.findall("Zone_Data"))
            if remaining == 0:
                clear_s = int(s.findtext("To_Time"))
                break
        if clear_s is not None:
            break
    links = set(closed_links)
    if hours and links:
        for _, el in ET.iterparse(f"{comp}/{hours[-1]}/Network_Performance.xml"):
            if el.tag == "Segment_Data":
                if el.findtext("Segment_ID") in links:
                    closed_veh = max(closed_veh, int(el.findtext("Throughput")))
                el.clear()
    log = open(os.path.join(out, "sim.log"), errors="ignore").read()
    nets = [int(x) for x in re.findall(r"Total vehicles in simulation: (\d+)", log)]
    cleared = clear_s is not None
    stranded = (not cleared) and "Evacuated?: False" in log and log.rstrip().endswith(
        f"Finished {ENGINE_INCOMPLETE_EVAC}")
    if cleared:
        clearance = clear_s / 3600.0
    elif stranded:
        # Network emptied with zones still holding vehicles that can't be routed:
        # never clears. Use the penalty value (default = the engine's 120 h cap).
        clearance = float(stranded_clearance_h)
    else:
        clearance = float(last_h)  # still running at the sim cap: censored there
    return {
        "clearance_h": clearance,
        "stranded": 1.0 if stranded else 0.0,
        "stranded_veh": float(remaining if not cleared else 0),
        "cleared": 1.0 if cleared else 0.0,
        "last_hour": float(last_h),
        "peak_in_network": float(max(nets) if nets else 0),
        "veh_hours_in_network": float(sum(nets)),
        "closed_link_veh": float(closed_veh),
        "nopath_msgs": float(log.count("No paths to any")),
    }


def main():
    spec_path, scen_id, out = sys.argv[1], sys.argv[2], sys.argv[3]
    spec = json.load(open(spec_path))
    os.makedirs(out, exist_ok=True)
    demand_total = build_case(spec, out)

    t0 = time.time()
    with open(os.path.join(out, "sim.log"), "w") as logf:
        rc = subprocess.call(["timeout", "--kill-after=60", spec["engine_timeout"],
                              spec["engine"], os.path.join(out, "settings.txt")],
                             stdout=logf, stderr=subprocess.STDOUT)
    runtime = time.time() - t0

    try:
        ok_rc = (0, ENGINE_INCOMPLETE_EVAC)
        res = extract(out, spec["closed_links"], spec.get("stranded_clearance_h", 120.0)) \
            if rc in ok_rc else None
        if res is not None:
            res["demand_total"] = float(demand_total)
            if spec.get("lane_closed_links"):
                res["lane_links_reduced"] = float(spec["_lane_links"])
            if spec.get("band_loss"):
                res["band_segments_scaled"] = float(spec["_band_stats"][0])
                res["band_segments_floored"] = float(spec["_band_stats"][1])
            if spec.get("baseline_h") is not None:
                # fleet mode: compare across base scenarios on the added time
                res["scenario_index"] = float(spec["scenario_index"])
                res["scenario_baseline_h"] = float(spec["baseline_h"])
                res["added_clearance_h"] = res["clearance_h"] - float(spec["baseline_h"])
                # percent change from that scenario's own baseline
                res["added_clearance_pct"] = 100.0 * res["added_clearance_h"] / float(spec["baseline_h"])
            rc = 0
    except Exception as e:
        res, rc = None, rc or 97
        print(f"extract failed: {e}", file=sys.stderr)
    if res is not None:
        res["runtime_s"] = round(runtime, 1)
        json.dump(res, open(os.path.join(out, f"result_{scen_id}.json"), "w"), indent=1)

    if spec.get("archive_dir"):
        a = os.path.join(spec["archive_dir"], f"{time.strftime('%Y%m%d_%H%M%S')}_{scen_id}")
        os.makedirs(a, exist_ok=True)
        shutil.copy(spec_path, os.path.join(a, "spec.json"))
        shutil.copy(os.path.join(out, "sim.log"), a)
        if res is not None:
            shutil.copy(os.path.join(out, f"result_{scen_id}.json"), a)

    for d in ("comp", "temp"):
        shutil.rmtree(os.path.join(out, d), ignore_errors=True)
    for f in os.listdir(out):
        if f.endswith(".xml") or f.startswith("outputAnalyzer"):
            os.unlink(os.path.join(out, f))

    if rc != 0:
        tail = open(os.path.join(out, "sim.log"), errors="ignore").read()[-1500:]
        print(f"engine exit {rc} after {runtime:.0f}s\n{tail}", file=sys.stderr)
        sys.exit(rc)


if __name__ == "__main__":
    main()
