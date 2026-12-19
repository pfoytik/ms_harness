"""PRIM test on the contested exit band.

Question: can PRIM recover the mid-ladder chokepoint (10-13) when restricted
to the in-band ensemble (exits ~ U(0.25, 1.0), node 32 clamped, tau=25), where
~60% of scenarios are critical and Sobol says midA decides membership?

The last bounded round never ran PRIM on band-conditioned data — S1 boxes were
fit on whole LHS samples (precision 0.63-0.73), S2/S3 on targeted sweeps
(~0.0). This is the missing test.

Generates a fresh in-band ensemble per seed (same design as
exit_band_surprise.py) and simulates it, so deltas and resilience are paired.
"""
import sys, time
sys.path.insert(0, '.')
sys.path.insert(0, 'scripts')
import numpy as np
from bnbn_sim import simulate, ALL_NODES
from core.analyzer import _prim

ALPHA, N_MIN, N = 0.05, 50, 20000


def gen(seed):
    rng = np.random.default_rng(seed)
    scen, res = [], np.empty(N)
    t0 = time.time()
    for i in range(N):
        d = {n: float(rng.uniform(-1, 1)) for n in ALL_NODES}
        d['33'] = float(rng.uniform(0.25, 1.0))
        d['34'] = float(rng.uniform(0.25, 1.0))
        d['32'] = 0.0
        scen.append(d)
        res[i] = 100 * simulate(d, n_walkers=2000, rng=rng)
    print(f'  simulated {N} scenarios in {time.time()-t0:.1f}s, crit rate {(res<=25).mean():.3f}')
    return scen, res


def run(tag, scen, res, drop_exits=False):
    feats = [n for n in ALL_NODES if n != '32']
    if drop_exits:
        feats = [n for n in feats if n not in ('33', '34')]
    X = np.array([[s[n] for n in feats] for s in scen])
    crit = res <= 25.0
    y = 100.0 - res  # attacker-success scale (standard severity PRIM)
    box, meta = _prim(X, y, feats, alpha=ALPHA, n_min=N_MIN)
    inb = meta['in_box']
    prec = crit[inb].mean()
    cov = (crit & inb).sum() / crit.sum()
    print(f'== {tag}  drop_exits={drop_exits}')
    print(f'   base rate: {crit.mean():.3f}   box size: {inb.sum()}  precision: {prec:.3f}  coverage of criticals: {cov:.3f}')
    for p, (lo, hi) in sorted(box.items(), key=lambda kv: int(kv[0])):
        print(f'     {p:>3}: [{lo if lo is not None else float("-inf"):+.3f}, {hi if hi is not None else float("inf"):+.3f}]')
    print()
    return box, prec, cov


if __name__ == '__main__':
    for seed in (777, 424242):
        print(f'### seed {seed}')
        scen, res = gen(seed)
        run(f'seed {seed} — all features', scen, res)
        run(f'seed {seed} — no exit features', scen, res, drop_exits=True)
        np.savez(f'results/results_prim_band_seed{seed}.npz', res=res,
                 **{n: np.array([s[n] for s in scen]) for n in ALL_NODES})
