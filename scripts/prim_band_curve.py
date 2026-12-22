"""Density/coverage tradeoff for PRIM on the contested band.

Reuses saved scenario matrices from prim_band_test.py. Runs _prim with
increasing n_min to trace the peeling trajectory: each n_min stops the
same greedy peel later/earlier, giving (box size, precision, coverage)
points along one trajectory.
"""
import sys
sys.path.insert(0, '.')
import numpy as np
from core.analyzer import _prim

ALL = ['1','2','3','4','5','6','7','8','9','10','11','12','13','14','15','16','17','18','19','20','21','22','23','24','25','26','27','28','29','30','31','32','33','34']

for seed in (777, 424242):
    d = np.load(f'results/results_prim_band_seed{seed}.npz')
    res = d['res']
    crit = res <= 25.0
    y = 100.0 - res
    print(f'### seed {seed}  (base rate {crit.mean():.3f}, {crit.sum()} criticals)')
    for drop_exits in (False, True):
        feats = [n for n in ALL if n != '32' and not (drop_exits and n in ('33', '34'))]
        X = np.array([d[n] for n in feats]).T
        print(f'  drop_exits={drop_exits}')
        for n_min in (200, 500, 1000, 2000, 4000, 8000):
            box, meta = _prim(X, y, feats, alpha=0.05, n_min=n_min)
            inb = meta['in_box']
            prec = crit[inb].mean(); cov = (crit & inb).sum() / crit.sum()
            keys = {k: (round(v[0],2) if v[0] is not None else None, round(v[1],2) if v[1] is not None else None) for k,v in sorted(box.items(), key=lambda kv: int(kv[0]))}
            print(f'   n_min={n_min:5d}  box={inb.sum():5d}  prec={prec:.3f}  cov={cov:.3f}  {keys}')
    print()
