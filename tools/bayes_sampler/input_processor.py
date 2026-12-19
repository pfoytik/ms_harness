"""
Bayesian attack network input processor.

Takes a scenario dict {node_id_str: weight} and the adapter_config,
injects weights into the network JSON CPT structure, and returns the
path to a modified network file ready for headless_sampler.js.
"""

import json
import math
import tempfile

try:
    import orjson  # much faster JSON (de)serialization for the multi-MB network files
except ImportError:  # pragma: no cover - optional acceleration
    orjson = None


def _load_json(path):
    with open(path, 'rb') as f:
        data = f.read()
    return orjson.loads(data) if orjson else json.loads(data)


def _dump_json(obj, fp):
    data = orjson.dumps(obj) if orjson else json.dumps(obj).encode()
    fp.write(data)


def discover_inputs(adapter_config: dict) -> list[dict]:
    """
    Read the network template and return the input parameter schema:
    [{"id": "1", "description": "Node title", "type": "float",
      "range": [0.01, 0.99], "nominal": 0.5}, ...]
    """
    perturb = adapter_config.get("perturbation", {})
    bounded = bool(perturb.get("enabled", perturb.get("mode") == "log_odds_shift"))
    span = float(perturb.get("max_abs_logit", 1.0))
    net = _load_json(adapter_config["network_template"])
    return [
        {
            "id": str(node["id"]),
            "description": node.get("title", f"Node {node['id']}"),
            "type": "float",
            "range": [-span, span] if bounded else [0.01, 0.99],
            "nominal": 0.0 if bounded else 0.5,
        }
        for node in net["nodes"]
    ]


def process(scenario: dict, adapter_config: dict) -> str:
    """
    Inject LHS weights into the network CPT structure.

    scenario      : {node_id_str: weight}  e.g. {"1": 0.42, "7": 0.81}
    adapter_config: from harness_config tool.adapter_config

    Returns path to a temporary network JSON file (caller must delete it).
    """
    # fresh object per call; mutate in place (no deepcopy needed)
    net = _load_json(adapter_config["network_template"])

    leak = float(adapter_config.get("leak", 0.0))
    perturb = adapter_config.get("perturbation", {})
    bounded = bool(perturb.get("enabled", perturb.get("mode") == "log_odds_shift"))
    for node in net["nodes"]:
        node_id = str(node["id"])
        if node_id in scenario:
            if bounded:
                _shift_cpt_logits(node["tbl"], node["id"], float(scenario[node_id]), leak)
            else:
                _set_cpt_weight(node["tbl"], node["id"], float(scenario[node_id]), leak)

    tmp = tempfile.NamedTemporaryFile(
        mode="wb", suffix=".json", delete=False, prefix="harness_input_"
    )
    _dump_json(net, tmp)
    tmp.close()
    return tmp.name


def _logit(p: float) -> float:
    p = min(max(float(p), 1e-6), 1.0 - 1e-6)
    return math.log(p / (1.0 - p))


def _sigmoid(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-x))


def _shift_cpt_logits(tbl: dict, node_id: int, delta: float,
                      leak: float = 0.0, _foothold: bool = False,
                      _depth: int = 0) -> None:
    """
    Perturb an existing CPT without discarding its structure.

    Each input value is a shared log-odds shift for one node. For every conditional
    probability that would be active under the original harness semantics
    (root node, or at least one parent on the path compromised), compute
    p' = sigmoid(logit(p) + delta). This preserves the ordering and relative
    differences between the original conditional probabilities while letting the
    node become uniformly harder or easier to compromise.
    """
    yes_key = str(node_id) + "yes"
    no_key = str(node_id) + "no"
    if yes_key in tbl:
        if _depth == 0 or _foothold:
            p = float(tbl[yes_key])
            p2 = _sigmoid(_logit(p) + delta)
        else:
            p2 = leak
        tbl[yes_key] = round(p2, 6)
        tbl[no_key] = round(1.0 - p2, 6)
        return
    for key, value in tbl.items():
        if isinstance(value, dict):
            _shift_cpt_logits(value, node_id, delta, leak,
                              _foothold or key.endswith("yes"), _depth + 1)


def _set_cpt_weight(tbl: dict, node_id: int, weight: float,
                    leak: float = 0.0, _foothold: bool = False,
                    _depth: int = 0) -> None:
    """
    Foothold-gated CPT mapping.

    The CPT is a nest of parent-state keys ("<pid>yes" / "<pid>no") ending in
    a leaf {"<node>yes": p, "<node>no": 1-p}. For each leaf:
      - entry node (no parents, leaf at the top level) -> P(yes) = weight
      - at least one parent compromised on the path   -> P(yes) = weight
      - no parent compromised                          -> P(yes) = leak
    """
    yes_key = str(node_id) + "yes"
    no_key  = str(node_id) + "no"
    if yes_key in tbl:
        p = weight if (_depth == 0 or _foothold) else leak
        tbl[yes_key] = round(p, 4)
        tbl[no_key]  = round(1.0 - p, 4)
        return
    for key, v in tbl.items():
        if isinstance(v, dict):
            _set_cpt_weight(v, node_id, weight, leak,
                            _foothold or key.endswith("yes"), _depth + 1)


def describe_model(adapter_config: dict) -> dict:
    """
    Optional adapter hook: structural facts about the model for the AI preamble.
    Derived from the network itself, so the AI doesn't depend on the SME
    having typed node IDs into the free-text context.
    """
    net = _load_json(adapter_config["network_template"])
    parents = {str(n["id"]): [] for n in net["nodes"]}
    has_child = set()
    for e in net["edges"]:
        src, dst = str(e["source"]["id"]), str(e["target"]["id"])
        parents[dst].append(src)
        has_child.add(src)
    nodes = {
        str(n["id"]): {"title": n.get("title", f"Node {n['id']}"),
                       "parents": sorted(parents[str(n["id"])], key=int)}
        for n in net["nodes"]
    }
    leak = float(adapter_config.get("leak", 0.0))
    perturb = adapter_config.get("perturbation", {})
    bounded = bool(perturb.get("enabled", perturb.get("mode") == "log_odds_shift"))
    if bounded:
        span = float(perturb.get("max_abs_logit", 1.0))
        semantics = (
            f"Each input parameter is a node ID; its value is an additive log-odds "
            f"perturbation in [-{span}, {span}] applied to that node's existing CPT "
            "probabilities. A value of 0 reproduces the unperturbed network exactly; "
            "positive values make every compromise probability for that node more likely, "
            "while preserving the original CPT's conditional structure. Resilience = % of "
            f"Monte Carlo runs in which no exit node is compromised. Off-path leaves use leak={leak}."
        )
    else:
        semantics = (
            "Each input parameter is a node ID; its value w is the probability the "
            "attacker compromises that node given at least one parent node is "
            f"compromised (entry nodes: probability w outright). With no compromised "
            f"parent the probability is {leak}. Resilience = % of Monte Carlo runs in "
            "which no exit node is compromised."
        )
    return {
        "summary": f"{len(nodes)} nodes, {len(net['edges'])} directed edges",
        "entry_nodes": sorted((k for k, v in parents.items() if not v), key=int),
        "exit_nodes":  sorted((k for k in nodes if k not in has_child), key=int),
        "input_semantics": semantics,
        "nodes": nodes,
    }
