"""Interaction/threshold analysis on the in-band 20k ensembles (seeds 777, 424242).

Questions:
  Q1. P(crit) as a joint function of exit load and mid-ladder (10-13) load —
      the "threshold" surface.
  Q2. How does mid-ladder leverage change with exit level (and vice versa)?
  Q3. Do entry-level nodes (depth 0: 1-9, 32) matter anywhere once
      exits + mid-ladder are accounted for? Conditional crit rate by entry
      tercile inside (exit x mid) cells, plus logistic regression contrasts.
"""
import json
import sys
import numpy as np

EXIT = ['33', '34']
MID = ['10', '11', '12', '13']
ENTRY = [str(i) for i in range(1, 10)]

def load(seed):
    d = np.load(f'results/results_prim_band_seed{seed}.npz')
    nodes = [str(i) for i in range(1, 35) if str(i) in d]
    X = {n: d[n] for n in nodes}
    res = d['res']
    return X, res <= 25.0

Xs, ys = [], []
for s in (777, 424242):
    X, crit = load(s)
    Xs.append(X); ys.append(crit)

N = sum(len(y) for y in ys)
crit = np.concatenate(ys)
exit_sum = np.concatenate([X['33'] + X['34'] for X in Xs])
exit_min = np.minimum(np.concatenate([X['33'] for X in Xs]),
                      np.concatenate([X['34'] for X in Xs]))
mid = np.mean([np.concatenate([X[n] for X in Xs]) for n in MID], axis=0)
entry = np.mean([np.concatenate([X[n] for X in Xs]) for n in ENTRY], axis=0)
node26 = np.concatenate([X['26'] for X in Xs])
print(f'N={N}  crit rate={crit.mean():.3f}\n')

def table(row_name, row_edges, row_vals, col_name, col_edges, col_vals, cell_min=120):
    print(f'=== P(crit): {row_name} (rows) x {col_name} (cols) ===')
    header = 'row\\col  ' + '  '.join(f'{col_edges[i]:>5.2f}' for i in range(len(col_edges)-1))
    print(header)
    for ri in range(len(row_edges) - 1):
        rmask = (row_vals >= row_edges[ri]) & (row_vals < row_edges[ri+1])
        cells = []
        for ci in range(len(col_edges) - 1):
            m = rmask & (col_vals >= col_edges[ci]) & (col_vals < col_edges[ci+1])
            n = m.sum()
            cells.append(f'{crit[m].mean():.2f}/{n}' if n >= cell_min else '   .  ')
        print(f'{row_edges[ri]:>5.2f}  ' + '  '.join(cells))
    print()

# Q1: exit_sum x mid grid
table('exit_sum', [0.5, 0.8, 1.1, 1.4, 1.7, 2.01], exit_sum,
      'mid', [-1.0, -0.2, 0.1, 0.4, 1.01], mid)

# exit_min x mid — the "weakest link" view
table('exit_min', [0.25, 0.4, 0.55, 0.7, 1.01], exit_min,
      'mid', [-1.0, -0.2, 0.1, 0.4, 1.01], mid)

# Q2: mid effect within exit bands
print('=== crit rate by mid tercile, within exit bands ===')
for lo, hi in [(0.5, 0.8), (0.8, 1.1), (1.1, 1.4), (1.4, 2.01)]:
    m = (exit_sum >= lo) & (exit_sum < hi)
    for q, lab in [(0, 'mid < -0.2'), (1, '-0.2..0.1'), (2, '> 0.1')]:
        edges = [-1.01, -0.2, 0.1, 1.01]
        mm = m & (mid >= edges[q]) & (mid < edges[q+1])
        if mm.sum() > 30:
            print(f'  exit_sum [{lo:.1f},{hi:.1f})  {lab:>10}: crit={crit[mm].mean():.3f}  n={mm.sum()}')

# Q3a: entry terrain — within high-exit & high-mid cells, does entry load move crit?
print('\n=== entry-node effect inside exit>=0.8 & mid>0.1 cells ===')
mask = (exit_sum >= 0.8) & (mid > 0.1)
for lo, hi, lab in [(-1.01, -0.2, 'entry<-0.2'), (-0.2, 0.1, '-0.2..0.1'), (0.1, 1.01, '>0.1')]:
    m = mask & (entry >= lo) & (entry < hi)
    if m.sum() > 30:
        print(f'  entry {lab:>10}: crit={crit[m].mean():.3f}  n={m.sum()}')

# Q3b: logistic with interactions (standardized)
from numpy.linalg import lstsq
def z(v): return (v - v.mean()) / (v.std() + 1e-12)
Xdesign = np.column_stack([
    np.ones(N), z(exit_sum), z(exit_min), z(mid), z(node26), z(entry),
    z(exit_sum)*z(mid), z(exit_sum)*z(entry), z(mid)*z(entry),
])
names = ['intercept', 'exit_sum', 'exit_min', 'mid', 'node26', 'entry',
         'exit_sum:mid', 'exit_sum:entry', 'mid:entry']
y = crit.astype(float)
# IRLS for logistic regression
beta = np.zeros(Xdesign.shape[1])
for it in range(200):
    eta = Xdesign @ beta
    p = 1 / (1 + np.exp(-eta))
    W = p * (1 - p) + 1e-9
    H = Xdesign.T @ (Xdesign * W[:, None])
    g = Xdesign.T @ (y - p)
    step = np.linalg.solve(H, g)
    beta += step
    if np.max(np.abs(step)) < 1e-8: break
var = np.linalg.inv(H).diagonal()
print('\n=== logistic regression (log-odds of crit), standardized ===')
for n, b, v in zip(names, beta, var):
    se = np.sqrt(v)
    print(f'  {n:>14}: {b:+.3f}  (z={b/se:+.2f})')
