# `harness.py sme` — Structured SME interview

Problem: a config's SME section (`sme_context`, `sme_notes`, `sme_expected_drivers`,
`surprise_definition`, `critical_threshold`) is the highest-leverage text in the whole
harness — the AI's preamble, PRIM's narrative and the Scenario Potential scores all
hang off it — and it's usually pasted in by hand with no record of where it came from.
`sme` interviews the subject-matter expert (SME) and produces that text with the human
as author and the AI strictly as translator and proposer.

```bash
python harness.py sme --config tools/hr_evac/harness_config.json
python harness.py sme --config <cfg> --check     # what's set, and who vouched for it
python harness.py sme --config <cfg> --brief     # just print the model brief, no AI, no prompts
```

## The flow

| Phase | Who acts | What happens |
|---|---|---|
| 1. Brief | harness | Builds a model brief from the config + the adapter's `describe_model()` hook (+ `--notes FILE` for extra context, e.g. campaign results). Deterministic, no AI. |
| 2. Validate | SME | The SME reads the brief and corrects it. Corrections are appended verbatim as authoritative overrides. |
| 3. Estimate | AI | Proposes an answer per question **with an explicit basis** ("from the brief's S1=0.44…", "no basis — generic"). Never silently invents numbers. |
| 4. Ask | SME | Question + estimate shown. Enter = accept the estimate; or type your own answer; or `skip`. |
| 5. Refine | AI | Translates the raw answer into harness-ready text. Hard rules: never add facts not in your answer or the brief; never drop hedges/numbers ("about", "~1 h noise", "only for fast scenarios"); on contradiction with the brief, **you win** and the contradiction is noted. |
| 6. Review | SME | Per field: accept refined / edit / raw verbatim / skip. Driver weights can be edited inline. |
| 7. Commit | harness | Writes the config (timestamped `.bak-*` alongside) and a `<config>.sme_profile.json` sidecar with the full record. |

## Provenance, not vibes

Every field lands in the sidecar with its provenance tier:

| `source` | Meaning |
|---|---|
| `sme-stated` | You wrote or edited the text |
| `sme-confirmed-estimate` | You accepted the AI estimate unchanged |
| `sme-edited` | You edited the AI/refined text |
| `skipped` | Not answered |

`--check` prints the per-field status and provenance at any time. The sidecar also
holds the full round history (raw answers, refined texts, estimates, bases, notes) —
a ready-made methods paragraph for a paper, and an honest audit of what the model
actually assumed about you.

## Running it

- **Normal (interactive):** run it in a terminal with an AI backend configured
  (`ANTHROPIC_API_KEY`, or `HARNESS_API_FORMAT=openai` + `HARNESS_API_URL`, or
  `HARNESS_AI_MODE=manual`).
- **Agent-driven / remote campaign:** stdin not a TTY → questions are written to
  `sme_q_NNN.md` and answers awaited from `sme_a_NNN.md` in the exchange directory
  (`HARNESS_AI_EXCHANGE_DIR`, default `ai_exchange/`). The answering agent must route
  these to the human — "Question to SME" means a human answers, not the agent.
- **Scripted/testing:** `--replay transcript.json` with
  `[{"role": "human"|"ai", "response": "..."}]` in call order. See below.
- **No AI backend available:** `--no-estimates` asks blank questions (refine step then
  also skipped; your words are kept verbatim).

Driver inputs (`sme_drivers`) become `objective.sme_expected_drivers` (weights you
confirm; IDs validated against the model's input list) plus `inputs.sme_notes` with
your own wording. Setting `element_potential: "sme"` afterwards makes Scenario
Potential score against *your* drivers — the interview prints a reminder if it's off.

## Replay example (for tests and demos)

```json
[
  {"role": "human", "response": "ok"},
  {"role": "ai",    "response": "{\"estimate\": \"...\", \"basis\": \"...\", \"confidence\": \"low\"}"},
  {"role": "human", "response": ""},
  {"role": "human", "response": "a"}
]
```

Call order per field: `ai` (estimate, skipped with `--no-estimates`) → `human` (answer)
→ `ai` (refine; skipped if you accepted the estimate verbatim) → `human` (review
decision). After the brief-validation `human` call, that is the whole transcript.

## Design rules baked in

- The AI never answers for the SME. Only `role: ai` slots in replay call the model.
- The raw answer is always kept in the sidecar, even when the refined version is used.
- Nothing overwrites an existing config without a timestamped `.bak-*` next to it.
- Skips write nothing; partial interviews are fine.
- Estimates carry an explicit basis; "no basis" is a valid, common answer and lowers
  confidence rather than inventing project-specific detail.
