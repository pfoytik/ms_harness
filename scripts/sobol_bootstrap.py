import sys, json, time, time as _t
sys.path.insert(0, 'scripts')
import numpy as np
from bnbn_sim import simulate

N = 8192
M = 1500           # walkers per scenario
NB = 1000          # bootstrap replicates
GROUPS = {'entries_1-9': [str(i) for i in range(1,10)],
          'midA_10-13': ['10','11','12','13'],
          'midB_14-22': [str(i) for i in range(14,23)],
          'near_exit_23-31': [str(i) for i in range(23,32)]}
names = list(GROUPS); dims=[len(v) for v in GROUPS.values()]
nodes = [n for g in names for n in GROUPS[g]]

def evaluate(fix, seed):
    rng = np.random.default_rng(seed)
    A = rng.uniform(-1,1,(N,len(nodes))); B = rng.uniform(-1,1,(N,len(nodes)))
    def ev(rows):
        out = np.empty(len(rows))
        for i,r in enumerate(rows):
            d = dict(zip(nodes,r)); d.update(fix)
            out[i] = 100*simulate(d, n_walkers=M, rng=rng)
        return out
    t0=time.time()
    fA = ev(A); fB = ev(B)
    fAB = []
    off = 0
    for g,k in zip(names,dims):
        AB = A.copy(); AB[:,off:off+k] = B[:,off:off+k]; off += k
        fAB.append(ev(AB))
    print(f'eval done in {time.time()-t0:.0f}s', flush=True)
    return fA, fB, fAB

def indices(fA, fB, fABs):
    f = np.concatenate([fA, fB]); varY = np.var(f)
    S, ST = [], []
    for fAB in fABs:
        S.append(float(np.mean(fB*(fAB-fA))/varY))
        ST.append(float(np.mean((fA-fAB)**2)/(2*varY)))
    return np.array(S), np.array(ST)

def bootstrap(fA, fB, fABs, seed=123):
    rng = np.random.default_rng(seed)
    Ns = len(fA)
    Ss, STs = [], []
    allF = np.stack([fA, fB] + fABs)  # k+2 x N
    for _ in range(NB):
        idx = rng.integers(0, Ns, Ns)
        a, b = fA[idx], fB[idx]
        abs_ = [f[idx] for f in fABs]
        S, ST = indices(a, b, abs_)
        Ss.append(S); STs.append(ST)
    return np.array(Ss), np.array(STs)

conditions = [('s=0.0', 0.0), ('s=0.25', 0.25), ('s=0.5', 0.5), ('s=0.75', 0.75), ('s=1.0', 1.0)]
out = {}
for label, s in conditions:
    fix = {'33': s, '34': s, '32': 0.0}
    print(f'=== conditioned {label} ===', flush=True)
    fA, fB, fAB = evaluate(fix, seed=hash(label) % 2**32)
    S, ST = indices(fA, fB, fAB)
    Ss, STs = bootstrap(fA, fB, fAB)
    res = {}
    for i, g in enumerate(names):
        res[g] = dict(S1=float(S[i]), ST=float(ST[i]),
                      S1_lo=float(np.percentile(Ss[:,i], 2.5)), S1_hi=float(np.percentile(Ss[:,i], 97.5)),
                      ST_lo=float(np.percentile(STs[:,i], 2.5)), ST_hi=float(np.percentile(STs[:,i], 97.5)))
        print(f"  {g:>16} S1={S[i]:+.3f} [{res[g]['S1_lo']:+.3f},{res[g]['S1_hi']:+.3f}]  ST={ST[i]:.3f} [{res[g]['ST_lo']:.3f},{res[g]['ST_hi']:.3f}]", flush=True)
    out[label] = res

# unconditioned (exits free) — add exits group
names2 = names + ['exits_33-34']; dims2 = dims + [2]
nodes2 = [n for g in names2 for n in (GROUPS[g] if g in GROUPS else ['33','34'])]
nodes2 = [n for g in names2 for n in (GROUPS.get(g, ['33','34']))]
fix = {'32': 0.0}
rng = np.random.default_rng(hash('uncond') % 2**32)
A = rng.uniform(-1,1,(N,len(nodes2))); B = rng.uniform(-1,1,(N,len(nodes2)))
def ev2(rows):
    out = np.empty(len(rows))
    for i,r in enumerate(rows):
        d = dict(zip(nodes2,r)); d.update(fix)
        out[i] = 100*simulate(d, n_walkers=M, rng=rng)
    return out
print('=== unconditioned ===', flush=True)
t0=time.time()
fA = ev2(A); fB = ev2(B)
fAB = []
off=0
for g,k in zip(names2,dims2):
    AB=A.copy(); AB[:,off:off+k]=B[:,off:off+k]; off+=k
    fAB.append(ev2(AB))
print(f'eval done in {time.time()-t0:.0f}s', flush=True)
S, ST = indices(fA, fB, fAB)
Ss, STs = bootstrap(fA, fB, fAB)
res = {}
for i,g in enumerate(names2):
    res[g] = dict(S1=float(S[i]), ST=float(ST[i]),
                  S1_lo=float(np.percentile(Ss[:,i],2.5)), S1_hi=float(np.percentile(Ss[:,i],97.5)),
                  ST_lo=float(np.percentile(STs[:,i],2.5)), ST_hi=float(np.percentile(STs[:,i],97.5)))
    print(f"  {g:>16} S1={S[i]:+.3f} [{res[g]['S1_lo']:+.3f},{res[g]['S1_hi']:+.3f}]  ST={ST[i]:.3f} [{res[g]['ST_lo']:.3f},{res[g]['ST_hi']:.3f}]", flush=True)
out['unconditioned'] = res

with open('results/results_sobol_bootstrap.json','w') as f:
    json.dump(out, f, indent=2)
print('saved results/results_sobol_bootstrap.json')
