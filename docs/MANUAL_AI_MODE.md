# Manual AI mode (`HARNESS_AI_MODE=manual`)

Use when the machine running the campaign has **no API key** for the model you want
to drive the AI layer — e.g. a Claude Pro/Max subscription is available interactively
but doesn't expose an API key. A human or an agent in an interactive session plays the
"AI" part by hand.

This is not a degraded path — proposals are read from files exactly as if they came
from the API. It *is* operationally different: the campaign **blocks** between sweeps
until a response file appears. Plan for that.

## The exchange protocol

1. The harness writes `ai_exchange/request_NNN.md` (or `$HARNESS_AI_EXCHANGE_DIR/request_NNN.md`)
   containing the full prompt (system preamble + context + ask).
2. The responder writes `ai_exchange/response_NNN.md`.
3. The harness polls for `response_NNN.md`, reads it as the model's reply, and continues.

Rules of the road:

- **Numbering is continuous** across the whole exchange dir. Clearing the dir restarts
  at `001`. Don't delete files casually; renumbering breaks pairing.
- **Two kinds of requests:**
  - *Interpretation* — free text. Anything sane is accepted.
  - *Proposal* (when the harness expects the next sweep's box) — **must be plain JSON**
    with a `focus_parameters` object mapping parameter → `{"lower": …, "upper": …}`.
    Code fences are tolerated by the harness; anything else around the JSON is not.
    Validate before delivering (see `put_ai_response.sh` below).
- **Crash safety:** if the harness is interrupted after writing a request but before
  reading the response, the request file stays behind. On resume
  (`run --resume`), the saved interpretation/proposal are reused if present;
  otherwise the pending request must simply be answered — answer the **newest** one.
  Never delete a request you can't match to a response.
- **Nothing is lost on interruption.** Completed scenarios live in the DB;
  `resume`/`run --resume` rebuild the rest. Worst case is an idle machine, not
  lost work.

## Recommended: agent-answered manual mode

The pattern used for the hr_evac campaign: an interactive coding agent that watches
the exchange dir and answers requests itself.

Helper scripts (in `tools/manual_ai/`):

- `wait_for_ai_request.sh [exchange_dir] [campaign_pid]` — blocks until an
  unmatched `request_*.md` appears (2 s grace for the harness to finish writing),
  or until the campaign process exits. Exits 0 either way; the message says which.
  Run it in the background; re-arm it after each answer. No expiry.
- `put_ai_response.sh NNN SRC [exchange_dir]` — delivers a response atomically
  (tmp file + `rename(2)`, so the harness can never read a partial file). If the
  request mentions `focus_parameters`, the file is first validated as JSON with a
  `focus_parameters` object of `{lower, upper}` members; invalid → nothing is moved.
  Refuses to overwrite an existing response.

Operating rules for the answering agent:

1. When a request appears, it is the **top priority** — the whole campaign is idle
   until it's answered.
2. For a proposal, generate the JSON, then deliver via `put_ai_response.sh` — never
   `cp` or redirect directly into the exchange dir (partial reads).
3. Re-arm the watcher immediately after answering.
4. Watcher must also fire on campaign exit — that's how you learn the campaign
   finished (or died) without polling.
5. Keep the exchange dir clean before launching: archive or clear old requests/responses.

## Failure modes

| situation | outcome |
|---|---|
| Session/agent dies mid-campaign | Campaign blocks silently; nothing corrupted. Reopen the session, answer the pending request (or hand-write `response_NNN.md`), re-arm the watcher |
| Request appears while agent busy | Campaign waits; no timeout, no data loss — but wall-clock grows by the delay. Sweeps cost hours; an unanswered request can idle 16 engines indefinitely |
| Malformed proposal delivered | Harness can't parse → the AI step produces garbage or errors; sanitise first (`put_ai_response.sh` does this) |
| Stale request in dir at launch | Watcher fires immediately on an already-answered/old request — clear/archive the dir before launching |
| Two people answering concurrently | `put_ai_response.sh` refuses to overwrite; human must arbitrate |

## Honest caveats

- Only works while whatever-answers is alive. There is no daemon magic here unless
  you make one. If you need unattended overnight operation, either run an auto-approving
  responder (fixed JSON proposals are risky todo) or use a real API key with
  `HARNESS_AI_MODE=api`.
- Without any responder, the campaign simply never advances past the first sweep
  boundary. Check `ps` and the exchange dir if "nothing is happening".
- Every AI request adds latency equal to responder latency; with ~2 requests per
  sweep this is minutes — negligible next to a 70-minute sweep, but monitor it.

## Minimum viable setup

```bash
export HARNESS_AI_MODE=manual
export HARNESS_AI_EXCHANGE_DIR=$PWD/ai_exchange/my_run   # optional; default ./ai_exchange
./launch.sh run                       # or harness.py run ...
tools/manual_ai/wait_for_ai_request.sh &   # background watcher
# ...agent/human answers request NNN...
tools/manual_ai/put_ai_response.sh NNN proposal.json
tools/manual_ai/wait_for_ai_request.sh &   # re-arm
```

Environment variables: `HARNESS_AI_MODE`, `HARNESS_AI_EXCHANGE_DIR`. See
`README.md` → Environment Variables.
