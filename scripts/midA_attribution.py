import sys, json, time
sys.path.insert(0, 'scripts')
import numpy as np
from bnbn_sim import simulate

import sys as _s
rng = np.random.default_rng(int(_s.argv[1]) if len(_s.argv)>1 else 4242)
M, N = 2000, 4096
# groups: each of 10..13 singleton; rest of network as two nuisance groups
# entries | midA singletons | midB_14-22 | near_23-31
group_dims = {'e': list(range(1,10)), 'n10':[10], 'n11':[11], 'n12':[12], 'n13':[13],
              'midB': list(range(14,23)), 'near': list(range(23,32))}
names = list(group_dims)
dims = [len(v) for v in group_dims.values()]
nodes = [str(i) for g in names for i in group_dims[g]]
A = rng.uniform(-1,1,(N,len(nodes))); B = rng.uniform(-1,1,(N,len(nodes)))
fix = {'33':0.5,'34':0.5,'32':0.0}
def mk(row):
    d = dict(zip(nodes,row)); d.update(fix); return d
t0=time.time()
fA=np.array([simulate(mk(r),n_walkers=M,rng=rng)*100 for r in A])
fB=np.array([simulate(mk(r),n_walkers=M,rng=rng)*100 for r in B])
fAB=[]
off=0
for g,k in zip(names,dims):
    AB=A.copy(); AB[:,off:off+k]=B[:,off:off+k]; off+=k
    fAB.append(np.array([simulate(mk(r),n_walkers=M,rng=rng)*100 for r in AB]))
varY=np.var(np.concatenate([fA,fB]))
print(f'varY={varY:.2f} mean={np.mean(np.concatenate([fA,fB])):.1f}')
for i,g in enumerate(names):
    S=float(np.mean(fB*(fAB[i]-fA))/varY); ST=float(np.mean((fA-fAB[i])**2)/(2*varY))
    print(f'{g:>5} S1={S:+.3f} ST={ST:.3f}')
print(f'{time.time()-t0:.0f}s')
