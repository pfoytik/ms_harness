"""Node-26 contribution check, part B: in-band Sobol singles (Saltelli).

Conditioned on the contested band: exits 33/34 ~ U(0.25, 1.0), node 32 = 0,
all other nodes ~ U(-1, 1) (bounded log-odds). Reports S1 (Jansen) and ST
(Saltelli) per node with bootstrap 95% CIs.
"""
import sys, time, json
sys.path.insert(0, 'scripts')
import numpy as np
from bnbn_sim import simulate, ALL_NODES

N = 2048
WALKERS = 1000
feats = [n for n in ALL_NODES if n != '32']
D = len(feats)

def dist(n, rng, size):
    if n in ('33', '34'):
        return rng.uniform(0.25, 1.0, size)
    return rng.uniform(-1.0, 1.0, size)

rng = np.random.default_rng(20261213)
A = np.column_stack([dist(n, rng, N) for n in feats])
B = np.column_stack([dist(n, rng, N) for n in feats])

def run_matrix(M, tag):
    out = np.empty(len(M))
    t0 = time.time()
    for i in range(len(M)):
        d = dict(zip(feats, M[i])); d['32'] = 0.0
        out[i] = 100.0 * simulate(d, n_walkers=WALKERS, rng=np.random.default_rng(7000000 + i))
    print(f'{tag}: {len(M)} sims in {time.time()-t0:.0f}s', flush=True)
    return out

fA = run_matrix(A, 'A')
fB = run_matrix(B, 'B')
fAB = []
for j in range(D):
    ABj = A.copy(); ABj[:, j] = B[:, j]
    fAB.append(run_matrix(ABj, f'AB {feats[j]}'))
fAB = np.array(fAB)  # D x N

np.savez('results/results_sobol_singles_band.npz', fA=fA, fB=fB, fAB=fAB, feats=feats)

varY = np.var(np.concatenate([fA, fB]))
S1 = np.array([1 - np.mean((fB - fAB[j])**2) / (2 * varY) for j in range(D)])
ST = np.array([np.mean((fA - fAB[j])**2) / (2 * varY) for j in range(D)])

# bootstrap CIs over scenario index
rngb = np.random.default_rng(7)
NB = 500
S1b = np.zeros((NB, D)); STb = np.zeros((NB, D))
for b in range(NB):
    idx = rngb.integers(0, N, N)
    a, b_, ab = fA[idx], fB[idx], fAB[:, idx]
    v = np.var(np.concatenate([a, b_]))
    S1b[b] = [1 - np.mean((b_ - ab[j])**2) / (2 * v) for j in range(D)]
    STb[b] = [np.mean((a - ab[j])**2) / (2 * v) for j in range(D)]
S1_lo, S1_hi = np.percentile(S1b, [2.5, 97.5], axis=0)
ST_lo, ST_hi = np.percentile(STb, [2.5, 97.5], axis=0)

order = np.argsort(-ST)
print(f'\nvar(resilience) in-band = {varY:.2f}\n')
print(f'{"node":>4} {"S1":>7} {"S1 95% CI":>17} {"ST":>7} {"ST 95% CI":>17}')
for j in order:
    print(f'{feats[j]:>4} {S1[j]:+.4f} [{S1_lo[j]:+.3f},{S1_hi[j]:+.3f}] {ST[j]:+.4f} [{ST_lo[j]:+.3f},{ST_hi[j]:+.3f}]')
