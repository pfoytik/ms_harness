"""Vectorized Monte Carlo for the bounded-perturbation Bayesian attack network.

Port of tools/bayes_sampler (input_processor._shift_cpt_logits semantics +
headless_sampler.js sampling) to numpy. For the exit-band / Sobol study.

Per scenario: shift each node's CPT logits by its delta, then sample M walkers.
Resilience = fraction of walkers where no exit node (33, 34) is compromised.
"""
import json
import math
import numpy as np

NET = json.load(open('/home/kyla/.openclaw/workspace/ms_harness/tools/bayes_sampler/nets/net_local_02.json'))
NODES = [str(n['id']) for n in NET['nodes']]
EDGES = [(str(e['source']['id']), str(e['target']['id'])) for e in NET['edges']]
PARENTS = {n: [] for n in NODES}
for s, d in EDGES:
    PARENTS[d].append(s)
for n in NODES:
    PARENTS[n] = sorted(PARENTS[n], key=int)

from collections import deque
indeg = {n: len(PARENTS[n]) for n in NODES}
children = {n: [] for n in NODES}
for d, ps in PARENTS.items():
    for p in ps:
        children[p].append(d)
q = deque(sorted([n for n in NODES if indeg[n] == 0], key=int))
ORDER = []
while q:
    n = q.popleft()
    ORDER.append(n)
    for c in children[n]:
        indeg[c] -= 1
        if indeg[c] == 0:
            q.append(c)
assert len(ORDER) == len(NODES)

def _build_node_tables():
    tables = {}
    for n in NET['nodes']:
        nid = str(n['id'])
        parents = PARENTS[nid]
        tbl = n['tbl']
        k = len(parents)
        combos = [()]
        for p in parents:
            combos = [c + (v,) for c in combos for v in ('no', 'yes')]
        base_p = np.empty(len(combos))
        foot = np.zeros(len(combos), dtype=bool)
        masks = np.zeros(len(combos), dtype=np.int64)
        for i, combo in enumerate(combos):
            node = tbl
            fh = False
            mask = 0
            for bit, (p, v) in enumerate(zip(parents, combo)):
                node = node[f'{p}{v}']
                if v == 'yes':
                    fh = True
                    mask |= 1 << bit
            base_p[i] = float(node[f'{nid}yes'])
            foot[i] = (k == 0) or fh
            masks[i] = mask
        tables[nid] = (parents, masks, base_p, foot)
    return tables

TABLES = _build_node_tables()
LOGIT_EPS = 1e-6

def simulate(deltas, n_walkers=2000, rng=None, chunk=None):
    """deltas: dict node->logit shift. Returns resilience in [0,1]."""
    if rng is None:
        rng = np.random.default_rng()
    state = {}
    for nid in ORDER:
        parents, masks, base_p, foot = TABLES[nid]
        k = len(parents)
        d = deltas.get(nid, 0.0)
        bp = np.clip(base_p, LOGIT_EPS, 1 - LOGIT_EPS)
        if d == 0.0:
            p_lut = np.where(foot, bp, 0.0)
        else:
            p_lut = np.where(foot, 1.0 / (1.0 + np.exp(-(np.log(bp / (1 - bp)) + d))), 0.0)
        if k == 0:
            p = np.full(n_walkers, p_lut[0])
        else:
            lut = np.zeros(2 ** k)
            lut[masks] = p_lut
            combo = np.zeros(n_walkers, dtype=np.int64)
            for bit, pname in enumerate(parents):
                combo |= state[pname].astype(np.int64) << bit
            p = lut[combo]
        state[nid] = rng.random(n_walkers) < p
    ok = ~state['33'] & ~state['34']
    return ok.mean()

GROUPS = {
    'entries_1-9': [str(i) for i in range(1, 10)],
    'midA_10-13': ['10', '11', '12', '13'],
    'midB_14-22': [str(i) for i in range(14, 23)],
    'near_exit_23-31': [str(i) for i in range(23, 32)],
    'node32': ['32'],
    'exits_33-34': ['33', '34'],
}
ALL_NODES = NODES
