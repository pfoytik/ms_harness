"""Phase 2: SP-weighted PRIM on the band-conditioned census.

Question: does surprise-weighting (lambda2 > 0) steer PRIM toward the
low-SP (SME-surprising) criticals — the mid-ladder-driven ones — instead of
the obvious high-exit ones? Uses the harness's own scoring machinery
(core.analyzer._surprise_scores, _prim, _bias_ratio) for consistency.

Potentials compared:
  paths_to_exit  — campaign default (topological)
  betweenness    — centrality-based
  sme_exits      — SME hypothesis as potential: {33: 1, 34: 1}
                   (low SP = exits not elevated = contradicts SME)
"""
import sys, time, json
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
P_BC  = _betweenness_potential(G, ALL)
P_SME = {n: (1.0 if n in ('33', '34') else 0.0) for n in ALL}
POTS = {'paths_to_exit': P_PTE, 'betweenness': P_BC, 'sme_exits': P_SME}

LAMBDAS = [(1.0, 0.0), (0.5, 1.0), (0.25, 1.5)]

for seed in (777, 424242):
    d = np.load(f'results/results_prim_band_seed{seed}.npz')
    res = d['res']
    feats = [n for n in ALL if n != '32']
    X = np.array([d[n] for n in feats]).T
    crit = res <= 25.0
    y = 100.0 - res
    nominal = X.mean(0)

    print(f'### seed {seed}  (n={len(res)}, crit {crit.mean():.3f})')
    for pname, pot in POTS.items():
        pot_f = np.array([pot[n] for n in feats])
        total = pot_f.sum() or 1.0
        # SP: fraction of total potential carried by nodes with delta > nominal
        sp = np.array([
            pot_f[row > nominal].sum() / total for row in X
        ])
        lo = np.quantile(sp[crit], 0.25)
        print(f'\n  potential={pname}   SP(crit) median={np.median(sp[crit]):.3f}  '
              f'SP(noncrit) median={np.median(sp[~crit]):.3f}  corr(SP,res|crit)={np.corrcoef(sp[crit], res[crit])[0,1]:+.3f}')
        for l1, l2 in LAMBDAS:
            Z, t_norm, sp_norm = _surprise_scores(y, sp, lambda1=l1, lambda2=l2)
            t0 = time.time()
            box, meta = _prim(X, Z, feats, alpha=0.05, n_min=N_MIN)
            inb = meta['in_box']
            prec = crit[inb].mean(); cov = (crit & inb).sum() / crit.sum()
            br = _bias_ratio(inb, crit, sp)
            box_desc = {k: (round(v[0],2) if v[0] is not None else None,
                            round(v[1],2) if v[1] is not None else None)
                        for k, v in sorted(box.items(), key=lambda kv: int(kv[0]))}
            print(f'   λ=({l1},{l2})  n={inb.sum():5d}  prec={prec:.3f}  cov={cov:.3f}  '
                  f'bias_ratio={br:.3f}  SP_in_box={sp[inb].mean():.3f} (all-crit {sp[crit].mean():.3f})  ({time.time()-t0:.0f}s)')
            print(f'      box: {box_desc}')
    print()
