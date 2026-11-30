import sys, time
sys.path.insert(0, 'scripts')
import numpy as np
from bnbn_sim import simulate

rng = np.random.default_rng(90909090)
M = 1500
N = 12288
GROUPS = {'entries_1-9': [str(i) for i in range(1,10)],
          'midA_10-13': ['10','11','12','13'],
          'midB_14-22': [str(i) for i in range(14,23)],
          'near_exit_23-31': [str(i) for i in range(23,32)]}
names = list(GROUPS); dims=[len(v) for v in GROUPS.values()]
nodes = [n for g in names for n in GROUPS[g]]
fix = {'33': 0.5, '34': 0.5, '32': 0.0}
A = rng.uniform(-1,1,(N,len(nodes))); B = rng.uniform(-1,1,(N,len(nodes)))
def ev(rows):
    out=np.empty(len(rows))
    for i,r in enumerate(rows):
        d=dict(zip(nodes,r)); d.update(fix)
        out[i]=100*simulate(d,n_walkers=M,rng=rng)
    return out
t0=time.time()
fA=ev(A); fB=ev(B)
fABs=[]
off=0
for g,k in zip(names,dims):
    AB=A.copy(); AB[:,off:off+k]=B[:,off:off+k]; off+=k
    fABs.append(ev(AB))
varY=np.var(np.concatenate([fA,fB]))
print(f's=0.5  N={N} varY={varY:.2f} mean={np.mean(np.concatenate([fA,fB])):.1f}')
for i,g in enumerate(names):
    S=float(np.mean(fB*(fABs[i]-fA))/varY)
    ST=float(np.mean((fA-fABs[i])**2)/(2*varY))
    print(f'{g:>16} S1={S:+.3f}  ST={ST:.3f}')
print(f'{time.time()-t0:.0f}s')
