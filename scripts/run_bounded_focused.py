#!/usr/bin/env python3
"""Focused upstream-versus-exit counterfactual arms for the bounded-log-odds model."""
import argparse, json, sys
from pathlib import Path
import numpy as np
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from core.store import init_db, create_sweep, complete_sweep
from core.runner import run_batch

ALL=[str(i) for i in range(1,35)]
EXIT={'33','34'}
NEAR=[str(i) for i in range(23,32)]
UPSTREAM=[str(i) for i in range(1,23)] + ['32']
OTHER=[n for n in ALL if n not in EXIT and n not in NEAR and n not in UPSTREAM]
ARMS={
  'exits_nominal_full_rest': ('exits0', 'near_free', 'upstream_free'),
  'exits_nominal_upstream_stress': ('exits0', 'near_suppressed', 'upstream_positive'),
  'exits_hardened_upstream_stress': ('exits_hard', 'near_suppressed', 'upstream_positive'),
}

def sample(rng, arm):
    exit_mode, near_mode, up_mode = ARMS[arm]
    s={}
    if exit_mode=='exits0':
        exits={str(n):0.0 for n in EXIT}
    else:
        exits={str(n):float(rng.uniform(-1.0,-0.5)) for n in EXIT}
    if near_mode=='near_free':
        near={str(n):float(rng.uniform(-1,1)) for n in NEAR}
    else:
        near={str(n):float(rng.uniform(-1,0.2)) for n in NEAR}
    if up_mode=='upstream_positive':
        up={str(n):float(rng.uniform(0,1)) for n in UPSTREAM}
    else:
        up={str(n):float(rng.uniform(-1,1)) for n in UPSTREAM}
    other={str(n):float(rng.uniform(-1,1)) for n in OTHER}
    s.update(exits); s.update(near); s.update(up); s.update(other)
    return s

ap=argparse.ArgumentParser()
ap.add_argument('--config', default=str(ROOT/'tools/bayes_sampler/harness_config.bounded_logodds_25.json'))
ap.add_argument('--db', default=str(ROOT/'db/bounded_three_part.db'))
ap.add_argument('--per-arm', type=int, default=300)
ap.add_argument('--seeds', default='101,202,303')
args=ap.parse_args()
if Path(args.db).exists():
    raise SystemExit(f'refusing to overwrite {args.db}')
cfg=json.loads(Path(args.config).read_text())
init_db(args.db)
for seed in [int(x) for x in args.seeds.split(',') if x.strip()]:
    rng=np.random.default_rng(seed)
    for arm in ARMS:
        scenarios=[sample(rng,arm) for _ in range(args.per_arm)]
        sid=create_sweep(args.db,'counterfactual',len(scenarios),notes=f'three_part|seed={seed}|arm={arm}')
        print(f'[start] seed={seed} arm={arm} sweep={sid} n={len(scenarios)}',flush=True)
        ok=run_batch(cfg,scenarios,sid,args.db)
        complete_sweep(args.db,sid,ok)
        print(f'[done] seed={seed} arm={arm} {ok}/{len(scenarios)}',flush=True)
