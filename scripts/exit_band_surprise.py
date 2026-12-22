import sys, json, time
sys.path.insert(0, 'scripts')
import numpy as np
from bnbn_sim import simulate, ALL_NODES

import sys as _s
rng = np.random.default_rng(int(_s.argv[1]) if len(_s.argv)>1 else 777)
M = 2000
N = 20000

# contested zone: exits ~ U(0.25, 1.0), others free, node32 clamped
scen = []
res = np.empty(N)
for i in range(N):
    d = {n: float(rng.uniform(-1, 1)) for n in ALL_NODES}
    d['33'] = float(rng.uniform(0.25, 1.0))
    d['34'] = float(rng.uniform(0.25, 1.0))
    d['32'] = 0.0
    scen.append(d)
    res[i] = 100 * simulate(d, n_walkers=M, rng=rng)
    if (i + 1) % 5000 == 0:
        print(f'{i+1}/{N} done', flush=True)

crit = np.where(res <= 25.0)[0]
print(f'critical: {len(crit)}/{N} ({100*len(crit)/N:.1f}%)')
midA = np.array([[s[n] for n in ('10','11','12','13')] for s in scen])
midB = np.array([[s[n] for n in ('14','15','16','17','18','19','20','21','22')] for s in scen])
near = np.array([[s[n] for n in map(str, range(23, 32))] for s in scen])
exit_lo = np.array([min(s['33'], s['34']) for s in scen])
exit_sum = np.array([s['33'] + s['34'] for s in scen])
midA_mean = midA.mean(1); midB_mean = midB.mean(1); near_mean = near.mean(1)

print('\ncritical scenarios: mean exit_sum=%.2f  mean midA=%.2f  mean midB=%.2f  mean near=%.2f' %
      (exit_sum[crit].mean(), midA_mean[crit].mean(), midB_mean[crit].mean(), near_mean[crit].mean()))
print('non-critical  : mean exit_sum=%.2f  mean midA=%.2f  mean midB=%.2f  mean near=%.2f' %
      (exit_sum[res>25].mean(), midA_mean[res>25].mean(), midB_mean[res>25].mean(), near_mean[res>25].mean()))

# "surprise" ranking: critical with low exit burden + high midA loading
score = midA_mean[crit] - exit_sum[crit]
order = np.argsort(-score)[:15]
print('\ntop-15 surprising criticals (high midA, low exit sum):')
for o in order:
    i = crit[o]
    print(f'  res={res[i]:5.1f} exits=({scen[i]["33"]:.2f},{scen[i]["34"]:.2f}) midA=({scen[i]["10"]:+.2f},{scen[i]["11"]:+.2f},{scen[i]["12"]:+.2f},{scen[i]["13"]:+.2f}) midB_mean={midB_mean[i]:+.2f}')

# criticals with the lowest exit sums
order2 = np.argsort(exit_sum[crit])[:10]
print('\ncriticals with lowest exit burden:')
for o in order2:
    i = crit[o]
    print(f'  res={res[i]:5.1f} exits=({scen[i]["33"]:.2f},{scen[i]["34"]:.2f}) midA=({scen[i]["10"]:+.2f},{scen[i]["11"]:+.2f},{scen[i]["12"]:+.2f},{scen[i]["13"]:+.2f}) midB_mean={midB_mean[i]:+.2f}')

np.savez('results/results_exit_band_surprise.npz', res=res,
         exit33=np.array([s['33'] for s in scen]), exit34=np.array([s['34'] for s in scen]),
         midA_mean=midA_mean, midB_mean=midB_mean, near_mean=near_mean)
print('\nsaved results/results_exit_band_surprise.npz')
