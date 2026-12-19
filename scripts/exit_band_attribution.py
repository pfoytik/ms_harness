import sys, json, time
sys.path.insert(0, 'scripts')
import numpy as np
from bnbn_sim import simulate, GROUPS, ALL_NODES

import sys as _s
rng = np.random.default_rng(int(_s.argv[1]) if len(_s.argv)>1 else 20261130)
M = 2000
RESULTS = {}

def eval_scenarios(deltas_list):
    return np.array([simulate(d, n_walkers=M, rng=rng) * 100 for d in deltas_list])

def saltelli(groups_dims, fix, N=4096):
    """groups_dims: dict group->list of node ids. fix: dict node->delta (clamped)."""
    names = list(groups_dims)
    dims = [len(groups_dims[g]) for g in names]
    d = sum(dims)
    nodes = [n for g in names for n in groups_dims[g]]
    A = rng.uniform(-1, 1, (N, d))
    B = rng.uniform(-1, 1, (N, d))
    def to_deltas(row):
        d_ = dict(zip(nodes, row))
        d_.update(fix)
        return d_
    fA = eval_scenarios([to_deltas(r) for r in A])
    fB = eval_scenarios([to_deltas(r) for r in B])
    fAB = []
    for gi, g in enumerate(names):
        lo, hi = sum(dims[:gi]), sum(dims[:gi+1])
        AB = A.copy(); AB[:, lo:hi] = B[:, lo:hi]
        fAB.append(eval_scenarios([to_deltas(r) for r in AB]))
    varY = np.var(np.concatenate([fA, fB]))
    out = {}
    for i, g in enumerate(names):
        S = float(np.mean(fB * (fAB[i] - fA)) / varY)
        ST = float(np.mean((fA - fAB[i]) ** 2) / (2 * varY))
        out[g] = {'S1': S, 'ST': ST}
    out['_varY'] = float(varY)
    out['_mean'] = float(np.mean(np.concatenate([fA, fB])))
    return out

GROUPS4 = {g: GROUPS[g] for g in ['entries_1-9', 'midA_10-13', 'midB_14-22', 'near_exit_23-31']}
GROUPS5 = dict(GROUPS4); GROUPS5['exits_33-34'] = GROUPS['exits_33-34']

t0 = time.time()
for s in [0.0, 0.25, 0.5, 0.75, 1.0]:
    fix = {'33': s, '34': s, '32': 0.0}
    out = saltelli(GROUPS4, fix)
    out['s_exits'] = s
    RESULTS[f'conditioned_joint_s={s}'] = out
    print(f"s={s}: mean={out['_mean']:.1f} varY={out['_varY']:.1f}")
    for g, v in out.items():
        if g.startswith('_') or g.startswith('s_'): continue
        print(f"    {g:>16} S1={v['S1']:+.3f}  ST={v['ST']:.3f}", flush=True)

# unconditioned (exits free), node32 clamped
out = saltelli(GROUPS5, {'32': 0.0})
RESULTS['unconditioned'] = out
print('unconditioned (exits free): mean=%.1f varY=%.1f' % (out['_mean'], out['_varY']))
for g, v in out.items():
    if g.startswith('_'): continue
    print(f"    {g:>16} S1={v['S1']:+.3f}  ST={v['ST']:.3f}", flush=True)

# node32-free arm, conditioned at s=0.5
GROUPS6 = dict(GROUPS4); GROUPS6['node32'] = GROUPS['node32']
out = saltelli(GROUPS6, {'33': 0.5, '34': 0.5})
RESULTS['conditioned_s=0.5_node32free'] = out
print('s=0.5 with node32 free: mean=%.1f varY=%.1f' % (out['_mean'], out['_varY']))
for g, v in out.items():
    if g.startswith('_'): continue
    print(f"    {g:>16} S1={v['S1']:+.3f}  ST={v['ST']:.3f}", flush=True)

with open('results/results_exit_band_sobol.json', 'w') as f:
    json.dump(RESULTS, f, indent=2)
print(f'done in {time.time()-t0:.0f}s -> results/results_exit_band_sobol.json')
