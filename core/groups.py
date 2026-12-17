"""
Graph-derived causal groupings for the explore archive descriptor.

Groups are structural and stable for a given network — unlike data-driven
clustering they do not drift as the archive grows. Used when config sets
`explore_groups: "exit_affinity"` (or passes an explicit {label: [ids]} dict).
"""

import networkx as nx


def absorption_probs(G):
    """
    Absorption (hitting) probabilities of each node toward each sink,
    assuming the attack diffuses downhill with uniform branching.
    Returns {(node, exit): prob}. Solved exactly by reverse topological sweep —
    this is the "if entry v is compromised, where does the attack end?" question.
    """
    try:
        topo = list(nx.topological_sort(G))
    except nx.NetworkXUnfeasible:
        return None
    exits = [n for n in G.nodes if G.out_degree(n) == 0]
    h = {e: {e: 1.0} for e in exits}
    probs = {n: {e: 0.0 for e in exits} for n in G.nodes}
    for n in reversed(topo):
        for e in exits:
            if n == e:
                probs[n][e] = 1.0
            else:
                succs = list(G.successors(n))
                if succs:
                    probs[n][e] = sum(probs[s][e] for s in succs) / len(succs)
                # no successors and not an exit: zero (dead end)
    return probs


def exit_affinity_groups(G, node_ids, dominance: float = 0.6):
    """
    Partition nodes by which sink (exit) an attack launched at the node most
    likely ends at, using absorption probabilities (uniform branching).

    Nodes whose top-exit probability >= `dominance` join that exit's group;
    everything else is 'shared'. Exits themselves form an 'exits' group.

    Returns {label: [node_id_str, ...]} with labels: exits, to_<exit>, shared.
    """
    exits = [n for n in G.nodes if G.out_degree(n) == 0]
    probs = absorption_probs(G)
    groups = {"exits": [str(n) for n in exits]}
    for e in exits:
        groups[f"to_{e}"] = []
    groups["shared"] = []
    for nid in node_ids:
        n = int(nid)
        if n in exits:
            continue
        best_e, best_p = max(((e, probs[n][e]) for e in exits),
                             key=lambda kv: kv[1], default=(None, 0.0))
        if best_e is not None and best_p >= dominance:
            groups[f"to_{best_e}"].append(str(nid))
        else:
            groups["shared"].append(str(nid))
    return {k: sorted(v, key=int) for k, v in groups.items() if v}


def community_groups(G, node_ids):
    """Fallback: greedy modularity communities on the undirected graph."""
    UG = G.to_undirected()
    comms = nx.community.greedy_modularity_communities(UG)
    groups = {}
    for i, comm in enumerate(comms, 1):
        members = sorted((str(n) for n in comm if str(n) in set(node_ids)), key=int)
        if members:
            groups[f"comm_{i}"] = members
    return groups

def depth_strata_groups(G, node_ids, max_strata: int = 5):
    """Bucket nodes by topological depth (longest path from any source).

    For net_local_02 this recovers the known architecture exactly:
    d0 entries+shortcut, d1 chokepoint, d2 mid-ladder, d3 near-exit, d4 exits.
    For deeper DAGs, strata beyond max_strata are merged into the last bucket.
    """
    try:
        topo = list(nx.topological_sort(G))
    except nx.NetworkXUnfeasible:
        return None
    depth = {}
    for n in topo:
        preds = list(G.predecessors(n))
        depth[n] = 0 if not preds else 1 + max(depth[p] for p in preds)
    max_d = max(depth.values()) if depth else 0
    n_buckets = min(max_strata, max_d + 1)
    bucket_of = {}
    for n, d in depth.items():
        b = round(d * (n_buckets - 1) / max(max_d, 1)) if max_d else 0
        bucket_of[n] = b
    groups = {}
    for n in node_ids:
        groups.setdefault(f"d{bucket_of[int(n)]}", []).append(str(n))
    return {k: sorted(v, key=int) for k, v in sorted(groups.items())}
