import sys, json, time, math
sys.path.insert(0, 'scripts')
import numpy as np
from bnbn_sim import simulate, GROUPS, ALL_NODES

import sys as _s
rng = np.random.default_rng(int(_s.argv[1]) if len(_s.argv)>1 else 20261130)
M = 2000          # walkers per scenario
TAUS = (20.0, 25.0, 30.0)
OUT = {}

def crit_rate(res, tau=25.0):
    return float(np.mean(np.array(res) <= tau))

def scan_arm(name, exit_deltas_fn, grid, n_scen=600):
    """LHS over non-exit nodes; exit deltas from fn(s) -> dict."""
    free = [n for n in ALL_NODES if n not in ('33', '34', '32')]
    rows = []
    for s in grid:
        res = []
        # LHS per dimension
        lhs = (np.arange(n_scen)[:, None] + rng.random((n_scen, len(free)))) / n_scen
        perm = np.array([rng.permutation(n_scen) for _ in range(len(free))]).T
        lhs = lhs[perm, np.arange(len(free))]
        for i in range(n_scen):
            d = {n: float(-1.0 + 2.0 * lhs[i, j]) for j, n in enumerate(free)}
            d['32'] = 0.0
            d.update(exit_deltas_fn(s))
            res.append(100 * simulate(d, n_walkers=M, rng=rng))
        res = np.array(res)
        rows.append({'s': s, 'n': n_scen,
                     'mean_resilience': float(res.mean()),
                     'crit_20': crit_rate(res, 20), 'crit_25': crit_rate(res, 25), 'crit_30': crit_rate(res, 30)})
        print(f"{name:>10} s={s:+.2f}  meanR={res.mean():6.2f}  crit@25={crit_rate(res):.3f}", flush=True)
    OUT[name] = rows

GRID = [-0.5, -0.25, 0.0, 0.25, 0.5, 0.75, 1.0]
scan_arm('joint', lambda s: {'33': s, '34': s}, GRID)
scan_arm('exit33_only', lambda s: {'33': s, '34': 0.0}, GRID)
scan_arm('exit34_only', lambda s: {'33': 0.0, '34': s}, GRID)

with open('results/results_exit_band_scan.json', 'w') as f:
    json.dump(OUT, f, indent=2)
print('saved results/results_exit_band_scan.json')
