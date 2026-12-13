"""Node-26 contribution check, part A: paired in-band counterfactuals.

Question: inside the contested exit band (exits ~ U(0.25,1.0), node 32 = 0),
does node 26's value actually move resilience / criticality? Paired design:
same walker seed, scenario identical except node 26 clamped.
"""
import sys, time
sys.path.insert(0, 'scripts')
import numpy as np
from bnbn_sim import simulate, ALL_NODES

N = 4000
TAU = 25.0
rng = np.random.default_rng(20261213)
scen = []
for _ in range(N):
    d = {n: float(rng.uniform(-1, 1)) for n in ALL_NODES}
    d['33'] = float(rng.uniform(0.25, 1.0))
    d['34'] = float(rng.uniform(0.25, 1.0))
    d['32'] = 0.0
    scen.append(d)

t0 = time.time()
base, hi, lo, zero = [], [], [], []
for i, d in enumerate(scen):
    seed = 1000003 + i
    base.append(simulate(d, n_walkers=1000, rng=np.random.default_rng(seed)))
    d_hi = dict(d, **{'26': 1.0});  hi.append(simulate(d_hi, n_walkers=1000, rng=np.random.default_rng(seed)))
    d_lo = dict(d, **{'26': -1.0}); lo.append(simulate(d_lo, n_walkers=1000, rng=np.random.default_rng(seed)))
    d_z  = dict(d, **{'26': 0.0});  zero.append(simulate(d_z, n_walkers=1000, rng=np.random.default_rng(seed)))
base, hi, lo, zero = map(lambda a: 100*np.array(a), (base, hi, lo, zero))
print(f'paired sims done in {time.time()-t0:.0f}s (N={N}, walkers=1000)')

for name, arr in [('sampled', base), ('do(26=+1)', hi), ('do(26=-1)', lo), ('do(26= 0)', zero)]:
    print(f'{name:10s}  mean res={arr.mean():6.2f}  crit rate={(arr<=TAU).mean():.3f}')

for name, arr in [('do(+1)-sampled', hi-base), ('do(-1)-sampled', lo-base), ('do(+1)-do(-1)', hi-lo), ('do(0)-sampled', zero-base)]:
    m, sd = arr.mean(), arr.std(ddof=1)/np.sqrt(N)
    print(f'{name:16s}  mean delta={m:+.3f}  95% CI [{m-1.96*sd:+.3f}, {m+1.96*sd:+.3f}]')

print(f'\ncrit rate delta  do(+1)-do(-1): {(hi<=TAU).mean()-(lo<=TAU).mean():+.3f}')
print(f'paired crit transitions: -1→crit {((base>TAU)&(lo<=TAU)).sum()}, +1→crit {((base>TAU)&(hi<=TAU)).sum()} of {(base>TAU).sum()} non-crit base')
