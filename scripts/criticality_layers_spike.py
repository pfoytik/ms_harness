"""Criticality-strata spike: nested PRIM pruning + shallow CART on the
bounded in-band ensembles (seeds 777 / 424242).

Layer 1: separate criticals (res<=25) from rest, whole ensemble (PRIM).
Layer 2A: within layer-1 box, separate catastrophic (res<=10) from the rest (PRIM).
Layer 2B: shallow CART depth 2..4, fit on seed 777, evaluated on 777 and 424242.
"""
import sys, json
sys.path.insert(0, '.')
import numpy as np
from core.analyzer import _prim
from sklearn.tree import DecisionTreeClassifier, export_text

FEATS = [str(i) for i in range(1, 35) if i != 32]
TAU, SEV = 25.0, 10.0

def load(seed):
    d = np.load(f'results/results_prim_band_seed{seed}.npz')
    X = np.array([d[n] for n in FEATS]).T
    res = d['res']
    return X, res

def prim_box(X, z, n_min=2000):
    box, meta = _prim(X, z, FEATS, alpha=0.05, n_min=n_min)
    return box, meta

def box_mask(box, X):
    m = np.ones(len(X), dtype=bool)
    for p, (lo, hi) in box.items():
        j = FEATS.index(p)
        if lo is not None: m &= X[:, j] >= lo
        if hi is not None: m &= X[:, j] <= hi
    return m

def show(tag, box):
    print(tag)
    for k in sorted(box, key=int):
        lo, hi = box[k]
        print(f"    node {k:>2}: [{lo if lo is not None else '-inf'}, {hi if hi is not None else '+inf'}]")

for seed in (777, 424242):
    print("=" * 78)
    print(f"SEED {seed}")
    X, res = load(seed)
    crit = res <= TAU
    print(f"n={len(res)}  crit rate={crit.mean():.3f}  catastrophic(res<={SEV})={ (res<=SEV).mean():.3f}")

    y = 100.0 - res
    box1, meta1 = prim_box(X, y)
    m1 = box_mask(box1, X)
    print(f"\nLAYER 1 box: {m1.sum()} pts, precision={crit[m1].mean():.3f}, coverage={crit[m1].sum()/crit.sum():.3f}")
    show("  constraints:", box1)

    # Layer 2: within layer-1, separate catastrophic from critical
    y2 = np.where(res <= SEV, 5.0, 0.0) + (100.0 - res) / 100.0  # prioritize catastrophic but keep gradient
    idx = np.where(m1)[0]
    if len(idx) >= 500:
        box2, meta2 = prim_box(X[idx], y2[idx], n_min=max(100, len(idx)//20))
        m2_local = box_mask(box2, X[idx])
        m2 = np.zeros(len(X), dtype=bool); m2[idx[m2_local]] = True
        cas = res <= SEV
        print(f"\nLAYER 2 box (within layer 1): {m2.sum()} pts, P(catastrophic|box)={cas[m2].mean():.3f} (base {cas.mean():.3f}), crit rate={crit[m2].mean():.3f}")
        show("  constraints:", box2)
    print()

# --- CART, trained on 777, tested on both seeds ---
print("=" * 78)
print("CART (critical = res<=25)")
X7, r7 = load(777)
X4, r4 = load(424242)
y7, y4 = (r7 <= TAU).astype(int), (r4 <= TAU).astype(int)
for depth in (2, 3, 4, 5):
    clf = DecisionTreeClassifier(max_depth=depth, min_samples_leaf=200,
                                 class_weight="balanced", random_state=0)
    clf.fit(X7, y7)
    tr, te = clf.score(X7, y7), clf.score(X4, y4)
    acc_maj = max(y4.mean(), 1 - y4.mean())
    print(f"\ndepth={depth}  train acc={tr:.3f}  test acc(seed 424242)={te:.3f}  (majority-class floor {acc_maj:.3f})")
    if depth <= 3:
        print(export_text(clf, feature_names=FEATS, max_depth=depth, decimals=2))
