# Merge Decisions — `hr-evac-adapter-and-resume` → `main`

Date: 2026-12-19
Status: decided, pending execution

## Decision

**`main` stays a generic, tool-agnostic harness.** Project-specific adapters stay on
project branches. This branch carries both kinds of changes; they were reviewed and
must be split before merging.

## What goes to `main` (cherry-pick, in order)

| Commit | Content | Notes |
|---|---|---|
| `e328304` | Resume support (`scenario_plan`, `resume` command, `--resume` for campaigns), configurable `smoke_timeout_s`/`smoke_cache`, `db/schema.sql`, README | Generic; the core of the merge |
| `f18ac7f` | `run --resume` for campaigns (sweep state in notes, `next_box`, reuse of saved AI outputs) | Depends on `e328304` |
| `d280ac8`, recategorized | `wait_for_ai_request.sh`, `put_ai_response.sh` | Generic in substance; **rehome** `tools/hr_evac/` → `tools/manual_ai/`, drop the hr_evac-flavored default exchange dir |
| `tools/ishigami/` | Ishigami function adapter — deterministic test fixture with known analytic Sobol' indices | Keep (optional but recommended; used to verify resume/Morris/Sobol without a simulator) |
| `.gitignore`, README resume docs | Part of the above commits | |

Also add (pending): `docs/MANUAL_AI_MODE.md` from `workspace/drafts/MANUAL_AI_MODE.md`.

## What stays on this branch (project-specific)

- `tools/hr_evac/` — adapter, launch.sh, `harness_config.json` (placeholder paths), `build_and_run.py`
- `tools/hr_evac/harness_config.local.json` — local, gitignored, never committed
- Any adapter docs containing Hampton Roads specifics (this directory's README when written)

Reasons:
1. **Genericity** — `main` should let anyone connect *their* simulator. The hr_evac
   adapter hardcodes ES-22 semantics, closure definitions, and engine paths/conventions.
2. **Content sensitivity** — SME estimates (ES-22 baseline 24.2497 h, closure rankings,
   clearance data) are project data. Whether the repo is public or private, they don't
   belong on the shared branch. Treat as project-confidential either way.
3. `main` already ships one adapter (`tools/bayes_sampler/`) as the generic example —
   that's the intended pattern. Adding a second, domain-specific one just for us breaks it.

## Execution plan

1. Branch `main-with-resume` off `origin/main`; cherry-pick `e328304`, `f18ac7f`.
2. Rehome the two scripts to `tools/manual_ai/` (rename + adjust default exchange dir +
   references), commit as one "harness: add manual-AI exchange helpers" commit.
3. Add/keep `tools/ishigami/`.
4. Open PR → review → merge to `main`.
5. Back-merge `main` into `hr-evac-adapter-and-resume` so this branch picks up resume.
6. `hr-evac-adapter-and-resume` remains the project branch; future generic fixes go to
   `main` first, project branch merges `main` in.

## Validation already done (2026-12-19)

- `resume` verified end-to-end with the Ishigami fixture: injected 3 failures in a
  Morris design → `resume --dry-run` correct → resume → 12/12 complete, original
  scenario IDs preserved → Morris analysis ran.
- Smoke run on the real engine reproduced the ES-22 baseline exactly
  (24.2497 h clearance, 22,915 peak vehicles, 398,052 vehicle-hours).
- The in-flight screen (started 09:33 on 2026-12-19, pre-merge code) is unaffected by
  any of this; if it is interrupted, the merged `resume` rebuilds the Morris design
  from the stored seed and verifies against completed scenarios before re-running.
- Known non-blockers: lock file lifetime relies on CPython refcounting; engine kill by
  `timeout` yields "failed" not censored metrics; `smoke_cache` trusts its file blindly;
  Morris μ* can read 0 on degenerate tiny designs (levels=2 at ±π) — test artifact, not a bug.

## Open items

- [ ] `docs/MANUAL_AI_MODE.md` drafted, not yet landed (path on merge).
- [ ] `tools/hr_evac/README.md` drafted (`workspace/drafts/hr_evac_adapter_README.md`), for this branch.
- [ ] PR review of the split; visibility check of the repo before publishing anything.
