"""Prototype: structural group discovery for critical-scenario analysis.

Three partitions of the 34 inputs, compared against SME ground truth:

A. Declared layering (structure.json sidecar) — "topology proposes"
B. Inferred layering: BFS distance-to-sink computed from the raw network edges
   (topology present but unannotated — the generic case for graph-bearing tools)
C. Inferred functional clustering from samples alone — spectral/hierarchical
   clustering on per-input signatures built from the in-band ensemble
   (the no-graph fallback; the case for tools whose internals are opaque)

Ground truth (net_local_02): entry 1-9 | chokepoint 10-13 | mid_ladder 14-22 |
near_exit 23-31 | 32 shortcut | exits 33,34.
"""
import json, sys
from collections import deque

import numpy as np
from scipy.cluster.hierarchy import fcluster, linkage
from scipy.spatial.distance import pdist

NET = 'tools/bayes_sampler/nets/net_local_02.json'
STRUCT = 'tools/bayes_sampler/nets/net_local_02.structure.json'

GT = {}
for a, b, g in [(1, 9, 'entry'), (10, 13, 'chokepoint'), (14, 22, 'mid_ladder'),
                (23, 31, 'near_exit')]:
    for i in range(a, b + 1):
        GT[str(i)] = g
GT['32'] = 'shortcut'
GT['33'] = GT['34'] = 'exit'
NODES = sorted(GT, key=int)

# ---------- load network + B ----------
net = json.load(open(NET))
edges = [(str(e['source']['id']), str(e['target']['id'])) for e in net['edges']]
adj = {n: [] for n in NODES}
radj = {n: [] for n in NODES}
for s, t in edges:
    adj[s].append(t)
    radj[t].append(s)
SINKS = ['33', '34']

# ---------- B: BFS distance to sink (reverse graph) ----------
dist = {n: None for n in NODES}
q = deque(SINKS)
for s in SINKS:
    dist[s] = 0
while q:
    n = q.popleft()
    for p in radj[n]:
        if dist[p] is None:
            dist[p] = dist[n] + 1
            q.append(p)
layer = {n: dist[n] for n in NODES}
print('BFS distance-to-sink layers:')
for d in sorted(set(layer.values()), reverse=True):
    members = sorted([n for n, v in layer.items() if v == d], key=int)
    print(f'  dist {d}: {members}')

# collapse BFS layers to the SME semantics where unambiguous:
# dist 4 -> entry, 3 -> chokepoint, 2 -> mid_ladder, 1 -> near_exit, 0 -> exit
BFS_MAP = {4: 'entry', 3: 'chokepoint', 2: 'mid_ladder', 1: 'near_exit', 0: 'exit'}
bfs = {n: BFS_MAP[layer[n]] for n in NODES}
bfs['32'] = 'near_exit'   # topology alone puts 32 in near_exit; SME calls it a shortcut

# ---------- A: declared layering (sidecar, verbatim) ----------
sidecar = json.load(open(STRUCT))
declared = {}
for k, v in sidecar['nodes'].items():
    if '..' in k:
        a, b = k.split('..')
        for i in range(int(a), int(b) + 1):
            declared[str(i)] = v['group']
    else:
        declared[k] = v['group']

# ---------- C: functional clustering from samples ----------
res_list, X_list = [], []
for seed in (777, 424242):
    d = np.load(f'results/results_prim_band_seed{seed}.npz')
    res_list.append(d['res'])
    X_list.append(np.column_stack([d[n] for n in NODES]))
res = np.concatenate(res_list)
X = np.concatenate(X_list)
crit = (res <= 25.0).astype(float)
exit_lvl = (X[:, NODES.index('33')] + X[:, NODES.index('34')]) / 2.0
terc = np.quantile(exit_lvl, [1/3, 2/3])
slice_masks = [exit_lvl <= terc[0], (exit_lvl > terc[0]) & (exit_lvl <= terc[1]), exit_lvl > terc[1]]

def pbc(x, y):  # point-biserial-ish correlation
    if x.std() < 1e-9 or y.std() < 1e-9:
        return 0.0
    return float(np.corrcoef(x, y)[0, 1])

feat = []
for j, n in enumerate(NODES):
    x = X[:, j]
    c_all = pbc(x, crit)
    c_slices = [pbc(x[m], crit[m]) if m.sum() > 30 else 0.0 for m in slice_masks]
    # also magnitude of mean shift between crit/non-crit (effect size)
    d_eff = (x[crit == 1].mean() - x[crit == 0].mean()) / (x.std() + 1e-9)
    feat.append([c_all, *c_slices, d_eff])
F = np.array(feat)
F = (F - F.mean(0)) / (F.std(0) + 1e-9)
print('\nfeatures (node: corr_all, corr_lo, corr_mid, corr_hi, cohens_d):')
for n, f in zip(NODES, F):
    print(f'  {n:>3}: ' + ' '.join(f'{v:+.2f}' for v in f))

Z = linkage(F, method='ward', metric='euclidean')

def labels_from_k(k):
    lab = fcluster(Z, k, criterion='maxclust')
    return {n: int(l) for n, l in zip(NODES, lab)}

def contingency(a, b):
    la, lb = sorted(set(a)), sorted(set(b))
    M = np.zeros((len(la), len(lb)), dtype=int)
    for x, y in zip(a, b):
        M[la.index(x), lb.index(y)] += 1
    return M

def ari(a, b):
    M = contingency(a, b)
    comb2 = lambda v: v * (v - 1) / 2
    sum_ij = comb2(M).sum()
    sum_a = comb2(M.sum(1)).sum()
    sum_b = comb2(M.sum(0)).sum()
    n = comb2(M.sum())
    exp = sum_a * sum_b / n
    mx = (sum_a + sum_b) / 2
    return float((sum_ij - exp) / (mx - exp)) if mx != exp else 1.0

def nmi(a, b):
    M = contingency(a, b).astype(float)
    n = M.sum()
    pa, pb = M.sum(1) / n, M.sum(0) / n
    pij = M / n
    nz = pij > 0
    mi = (pij[nz] * np.log(pij[nz] / np.outer(pa, pb)[nz])).sum()
    ha = -(pa[pa > 0] * np.log(pa[pa > 0])).sum()
    hb = -(pb[pb > 0] * np.log(pb[pb > 0])).sum()
    return float(2 * mi / (ha + hb)) if ha + hb > 0 else 1.0

print('\nclustering vs SME truth (ARI / NMI):')
for k in [3, 4, 5, 6]:
    lab = labels_from_k(k)
    a = [GT[n] for n in NODES]
    b = [lab[n] for n in NODES]
    print(f'  k={k}: ARI={ari(a, b):.3f}  NMI={nmi(a, b):.3f}')

print('\nBFS layering vs SME truth:')
a = [GT[n] for n in NODES]
print(f'  ARI={ari(a, [BFS_MAP[layer[n]] if n != "32" else "near_exit" for n in NODES]):.3f}  NMI={nmi(a, [BFS_MAP[layer[n]] if n != "32" else "near_exit" for n in NODES]):.3f}')

print('\nDeclared sidecar vs SME truth (should be ~1.0 minus the 32 hack):')
print(f'  ARI={ari(a, [declared[n] for n in NODES]):.3f}  NMI={nmi(a, [declared[n] for n in NODES]):.3f}')

for k in (5, 6):
    lab = labels_from_k(k)
    print(f'\nInferred clustering k={k}:')
    groups = {}
    for n, l in lab.items():
        groups.setdefault(l, []).append(int(n))
    for l, members in sorted(groups.items()):
        print(f'  cluster {l}: {sorted(members)}')
