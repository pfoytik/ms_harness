"""Node-26 contribution check, part C: PRIM box ablation on in-band ensembles.

Refits the SP-weighted (and severity) PRIM boxes from TWO_PHASE_STRATEGY.md on
the existing 20k in-band ensembles, then measures what the node-26 constraint
contributes: full box vs box-minus-26 vs 26-only.
"""
import sys, time
sys.path.insert(0, '.')
import numpy as np
from core.analyzer import (_prim, _surprise_scores, _bias_ratio,
                           _paths_to_exit_potential, _betweenness_potential,
                           _load_network)

NET = 'tools/bayes_sampler/nets/net_local_02.json'
N_MIN = 1000
ALL = [str(i) for i in range(1, 35)]
_, G = _load_network(NET)
P_PTE = _paths_to_exit_potential(G, ALL)
P_BC = _betweenness_potential(G, ALL)
P_SME = {n: (1.0 if n in ('33', '34') else 0.0) for n in ALL}
POTS = {'sme_exits': P_SME, 'paths_to_exit': P_PTE, 'betweenness': P_BC}

CONFIGS = [('severity', None, (1.0, 0.0)),
           ('sme_exits', 'sme_exits', (0.5, 1.0)),
           ('paths_to_exit', 'paths_to_exit', (0.5, 1.0)),
           ('betweenness', 'betweenness', (0.5, 1.0))]

def eval_box(constraints, X, feats, crit):
    m = np.ones(len(X), dtype=bool)
    for p, (lo, hi) in constraints.items():
        j = feats.index(p)
        if lo is not None: m &= X[:, j] >= lo
        if hi is not None: m &= X[:, j] <= hi
    if m.sum() == 0:
        return 0.0, 0.0, 0
    return crit[m].mean(), crit[m].sum() / crit.sum(), int(m.sum())

for seed in (777, 424242):
    d = np.load(f'results/results_prim_band_seed{seed}.npz')
    res = d['res']; crit = res <= 25.0
    feats = [n for n in ALL if n != '32']
    X = np.array([d[n] for n in feats]).T
    y = 100.0 - res
    nominal = X.mean(0)
    print(f'\n===== seed {seed}   base crit rate {crit.mean():.3f}   n={len(res)}')
    for label, pname, (l1, l2) in CONFIGS:
        if pname is None:
            Z = y.astype(float)
        else:
            pot_f = np.array([POTS[pname][n] for n in feats])
            total = pot_f.sum() or 1.0
            sp = np.array([pot_f[row > nominal].sum() / total for row in X])
            Z, _, _ = _surprise_scores(y, sp, lambda1=l1, lambda2=l2)
        box, meta = _prim(X, Z, feats, alpha=0.05, n_min=N_MIN)
        pr, cov, nsel = eval_box(box, X, feats, crit)
        print(f'\n[{label} λ=({l1},{l2})] full box ({nsel} pts): prec={pr:.3f} cov={cov:.3f}')
        print('   constraints:', {k: (round(v[0],2) if v[0] is not None else None,
                                      round(v[1],2) if v[1] is not None else None)
                                  for k, v in sorted(box.items(), key=lambda kv: int(kv[0]))})
        for drop in ('26', '27', '29', '31'):
            if drop in box:
                sub = {k: v for k, v in box.items() if k != drop}
                p2, c2, n2 = eval_box(sub, X, feats, crit)
                print(f'   minus {drop}: prec={p2:.3f} cov={c2:.3f} n={n2}  (Δprec {p2-pr:+.3f}, Δcov {c2-cov:+.3f})')
        for only in ('26', '27'):
            if only in box:
                sub = {only: box[only]}
                p2, c2, n2 = eval_box(sub, X, feats, crit)
                print(f'   only  {only}: prec={p2:.3f} cov={c2:.3f} n={n2}')
