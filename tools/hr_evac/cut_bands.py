#!/usr/bin/env python3
"""Cut the Hampton Roads network into N spatial bands, from the exits (west) to
the east coast, with equal shares of evacuation traffic (vehicle-miles).

Distance: network distance (miles) from a link's head node to the nearest exit
destination (the weighted <Destination> nodes in scenario.xml), via Dijkstra on
the reversed graph. Traffic: each link's total vehicles = max cumulative
Throughput over all comp/<hour>/Network_Performance.xml samples, times length.

Links are ordered by distance to exit; band edges are where cumulative
vehicle-miles (pooled over the given scenarios, each scenario normalised to
equal weight) cross k/N. One band split is written for all scenarios: a link
missing from a lane-reversal network is simply not degraded there.

Usage: cut_bands.py OUT_DIR SCENARIO_DIR [SCENARIO_DIR ...] [--bands 4]
       [--closures closures.json]
Writes OUT_DIR/bands.json ({"edges_mi": [...], "band_of_link": {id: k}, ...}),
OUT_DIR/bands_summary.json and OUT_DIR/bands_map.png.
"""
import argparse, collections, glob, json, os, re

import numpy as np
import networkx as nx

NODE_RE = re.compile(r"<ID>(\d+)</ID><Latitude>([-\d.]+)</Latitude><Longitude>([-\d.]+)</Longitude>")
LINK_RE = re.compile(r"<Link><ID>(\d+)</ID><ANode>(\d+)</ANode><BNode>(\d+)</BNode>"
                     r"<Length>([\d.eE-]+)</Length>.*?<Name>([^<]*)</Name><Class>([^<]*)</Class>")
EXIT_RE = re.compile(r"<Node_ID>(\d+)</Node_ID>\s*<Weight>\d+</Weight>")
SEG_RE = re.compile(r"<Segment_ID>(\d+)</Segment_ID>.*?<Throughput>(\d+)</Throughput>", re.S)
SEGLINK_RE = re.compile(r"<Segment><ID>(\d+)</ID><Link_ID>(\d+)</Link_ID>")


def load_network(sdir):
    nodes = {m[0]: (float(m[1]), float(m[2])) for m in NODE_RE.findall(open(f"{sdir}/nodes.xml").read())}
    links = {m[0]: dict(a=m[1], b=m[2], len=float(m[3]), name=m[4], cls=m[5])
             for m in LINK_RE.findall(open(f"{sdir}/links.xml").read())}
    exits = EXIT_RE.findall(open(f"{sdir}/scenario.xml").read())
    seg2link = dict(SEGLINK_RE.findall(open(f"{sdir}/segments.xml").read()))
    return nodes, links, exits, seg2link


def dist_to_exit(links, exits):
    G = nx.DiGraph()
    for lid, l in links.items():
        G.add_edge(l["a"], l["b"], w=l["len"])
    d = nx.multi_source_dijkstra_path_length(G.reverse(copy=False), [e for e in exits if e in G], weight="w")
    return {lid: d[l["b"]] + l["len"] for lid, l in links.items() if l["b"] in d}


def link_volumes(sdir, seg2link):
    vol = collections.defaultdict(int)
    for f in glob.glob(f"{sdir}/comp/*/Network_Performance.xml"):
        for sid, thr in SEG_RE.findall(open(f).read()):
            lid = seg2link.get(sid, sid)
            vol[lid] = max(vol[lid], int(thr))
    return vol


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out"); ap.add_argument("scenarios", nargs="+")
    ap.add_argument("--bands", type=int, default=4)
    ap.add_argument("--closures")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)

    per = {}
    for sdir in a.scenarios:
        name = os.path.basename(sdir.rstrip("/"))
        nodes, links, exits, seg2link = load_network(sdir)
        dist = dist_to_exit(links, exits)
        vol = link_volumes(sdir, seg2link)
        vmt = {lid: vol.get(lid, 0) * links[lid]["len"] for lid in dist}
        per[name] = dict(nodes=nodes, links=links, exits=exits, dist=dist, vmt=vmt)
        print(f"{name}: {len(links)} links, {len(exits)} exits, {sum(vmt.values()):,.0f} veh-mi", flush=True)

    # pool: one distance per link (median across scenarios), traffic share averaged per scenario
    dist_all = collections.defaultdict(list); share = collections.defaultdict(float)
    for p in per.values():
        tot = sum(p["vmt"].values()) or 1.0
        for lid, d in p["dist"].items():
            dist_all[lid].append(d); share[lid] += p["vmt"][lid] / tot / len(per)
    dist = {lid: float(np.median(v)) for lid, v in dist_all.items()}
    order = sorted(dist, key=dist.get)
    cum = np.cumsum([share[l] for l in order]); cum /= cum[-1]
    cuts = [k / a.bands for k in range(1, a.bands)]
    edges = [dist[order[int(np.searchsorted(cum, c))]] for c in cuts]
    band = {lid: int(np.searchsorted(edges, d, side="right")) for lid, d in dist.items()}

    # per-scenario edges, to show the split is stable across scenarios
    per_edges = {}
    for name, p in per.items():
        o = sorted(p["dist"], key=p["dist"].get)
        c = np.cumsum([p["vmt"][l] for l in o]); c /= c[-1]
        per_edges[name] = [round(p["dist"][o[int(np.searchsorted(c, q))]], 1) for q in cuts]

    ref = per[next(iter(per))]
    clos = json.load(open(a.closures)) if a.closures else {}
    names = ["B1 exits (west)"] + [f"B{k+1}" for k in range(1, a.bands - 1)] + [f"B{a.bands} east coast"]
    summary = {"method": "equal vehicle-miles by network distance to nearest exit",
               "scenarios": list(per), "edges_mi": [round(e, 1) for e in edges],
               "per_scenario_edges_mi": per_edges, "bands": {}}
    for k in range(a.bands):
        ids = [l for l, b in band.items() if b == k]
        summary["bands"][names[k]] = {
            "links": len(ids),
            "major_or_ramp": sum(ref["links"].get(i, {}).get("cls", "") != "Minor Arterial" for i in ids),
            "traffic_share": round(sum(share[i] for i in ids), 3),
            "closures": sorted({c for c, ls in clos.items() if c != "AllCrossings" and any(band.get(x) == k for x in ls)})}
    json.dump(summary, open(f"{a.out}/bands_summary.json", "w"), indent=1)
    json.dump({"edges_mi": edges, "names": names, "scenarios": list(per), "band_of_link": band},
              open(f"{a.out}/bands.json", "w"))
    print(json.dumps(summary, indent=1))

    import matplotlib; matplotlib.use("Agg"); import matplotlib.pyplot as plt
    cols = plt.get_cmap("RdYlBu_r")(np.linspace(0.05, 0.95, a.bands))
    fig, ax = plt.subplots(figsize=(9, 9))
    nodes, links = ref["nodes"], ref["links"]
    for lid, l in links.items():
        if lid not in band or l["a"] not in nodes or l["b"] not in nodes: continue
        (y1, x1), (y2, x2) = nodes[l["a"]], nodes[l["b"]]
        ax.plot([x1, x2], [y1, y2], color=cols[band[lid]], lw=0.4 if l["cls"] == "Minor Arterial" else 1.1)
    for e in ref["exits"]:
        if e in nodes: ax.plot(nodes[e][1], nodes[e][0], "k^", ms=7)
    for c, ls in clos.items():
        if c == "AllCrossings": continue
        pts = [nodes[links[x]["b"]] for x in ls if x in links and links[x]["b"] in nodes]
        if pts:
            y, x = np.mean(pts, axis=0); ax.annotate(c, (x, y), fontsize=7, weight="bold")
    for k in range(a.bands):
        b = summary["bands"][names[k]]
        ax.plot([], [], color=cols[k], lw=3, label=f"{names[k]}: {b['traffic_share']:.0%} of veh-mi")
    ax.plot([], [], "k^", label="exit destinations")
    ax.legend(loc="lower left", fontsize=8); ax.set_aspect(1.25)
    ax.set_title(f"{a.bands} bands, equal traffic (veh-mi), by network distance to nearest exit\n"
                 f"edges {', '.join(f'{e:.0f}' for e in edges)} mi; pooled over {', '.join(per)}", fontsize=10)
    fig.savefig(f"{a.out}/bands_map.png", dpi=130, bbox_inches="tight")


if __name__ == "__main__":
    main()
