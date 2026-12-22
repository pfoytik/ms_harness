"""
SME interview — elicit, refine and record subject-matter-expert knowledge for a config.

Most harness configs ship with hand-written SME text (``sme_context``, ``sme_notes``,
``sme_expected_drivers``, ``surprise_definition``, ...). This module runs a structured
interview to produce that text with the human expert, using the AI only as a translator
and proposer — never as the source of truth:

  1. BRIEF     — assemble a model brief from the config, the adapter's describe_model()
                 hook and an optional notes file. Deterministic, no AI.
  2. VALIDATE  — show the brief to the SME; they correct it. Corrections are appended
                 verbatim to the brief used for later estimates.
  3. ESTIMATE  — the AI proposes a candidate answer per question, with a stated basis.
                 (Skipped with --no-estimates.)
  4. ASK       — the SME sees question + estimate and answers: Enter = accept estimate,
                 or type their own answer.
  5. REFINE    — the AI translates the raw answer into harness-ready text. Its rules:
                 never add facts not in the raw answer or the brief; preserve hedges,
                 caveats and numbers verbatim; flag (never resolve) contradictions.
  6. REVIEW    — the SME accepts the refined text, edits it, or skips the field.
  7. COMMIT    — writes the config (with a timestamped backup) plus a
                 ``<config stem>.sme_profile.json`` sidecar recording the brief, the raw
                 answers, the refined text, the decision and a provenance tier
                 (sme-stated / sme-confirmed-estimate / sme-edited) per field.

Human answers never go through the AI call path. If stdin is a TTY they are asked
interactively; otherwise (agent-driven, e.g. a remote campaign agent) they are written
to ``sme_q_NNN.md`` in the exchange directory and the answer is awaited from
``sme_a_NNN.md`` — the same file-watching pattern the manual AI mode uses, on separate
filenames so the two never consume each other's slots.

--replay PATH replays a scripted transcript (JSON list of {"role": "human"|"ai",
"response": "..."}) in call order. Used for testing and demos; no AI or human needed.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from rich import box as rbox
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt
from rich.table import Table

try:
    from .conversation import _call_claude, ai_available, _load_model_description
except ImportError:  # allow running as a loose module
    from core.conversation import _call_claude, ai_available, _load_model_description

console = Console()

# ── The interview protocol: ordered fields ────────────────────────────────────
FIELDS = [
    {
        "key": "sme_context",
        "label": "System & failure modes",
        "question": ("In your own words: what does this model represent, what does a "
                     "'bad' outcome look like, and which failure modes do you care about most?"),
        "target": ("objective", "sme_context"),
        "estimate_hint": "One paragraph (<=120 words) on what the system is and what 'bad' looks like.",
    },
    {
        "key": "sme_drivers",
        "label": "Expected drivers",
        "question": ("Which inputs do you expect to drive bad outcomes, and roughly how strongly? "
                     "(e.g. 'HRBT dominates, Williamsburg second, demand matters but less')"),
        "target": None,  # composite: inputs.sme_notes + objective.sme_expected_drivers
        "estimate_hint": ("Prose estimate of the expected drivers PLUS a proposed_drivers object "
                          "mapping input IDs (from the brief's input list ONLY) to weights: "
                          "1.0 = strongest expected driver, ~0.5 = secondary. If no basis, use {}."),
    },
    {
        "key": "surprise_definition",
        "label": "What counts as surprising",
        "question": ("What would a genuinely surprising bad outcome look like — the failure you "
                     "don't expect, the combination nobody would bet on?"),
        "target": ("objective", "surprise_definition"),
        "estimate_hint": "1-2 sentences defining the surprising-critical direction.",
    },
    {
        "key": "critical_threshold",
        "label": "Critical threshold",
        "question": ("Is there a hard line for 'bad' (e.g. clearance time above N hours), or is 'bad' "
                     "only relative to other runs? If hard: what value, in which units?"),
        "target": ("objective", "critical_threshold"),
        "estimate_hint": ("Either a number (with unit) or the word 'relative'. "
                          "Use 'relative' unless the brief states a hard cutoff."),
    },
    {
        "key": "caveats",
        "label": "Caveats & noise",
        "question": ("Anything the analysis should not over-trust — noise floors, known artifacts, "
                     "effects smaller than which differences are meaningless?"),
        "target": ("objective", "sme_context"),  # appended as a Caveats paragraph
        "append": True,
        "estimate_hint": "1-3 sentences on noise/artifacts. 'None known' is a valid answer.",
    },
]


class SMEInterviewError(Exception):
    pass


# ── Brief construction (deterministic, no AI) ─────────────────────────────────

def _load_specs_safe(config: dict):
    """Introspect adapter inputs; returns list of input dicts, or ('__error__', msg)."""
    try:
        import importlib.util
        adapter = config["tool"]["adapter"]
        tools_dir = Path(__file__).resolve().parent.parent / "tools" / adapter
        spec = importlib.util.spec_from_file_location("input_processor", tools_dir / "input_processor.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.discover_inputs(config.get("tool", {}).get("adapter_config", {}))
    except Exception as exc:
        return ("__error__", str(exc))


def build_brief(config: dict, notes_text: str | None = None, specs=None) -> str:
    tool = config.get("tool", {})
    lines = [
        f"Tool: {tool.get('name', '?')} (domain: {tool.get('domain', 'unspecified')}; "
        f"adapter: {tool.get('adapter', '?')})",
        tool.get("description", "").strip(),
    ]
    desc = _load_model_description(config)
    if desc:
        if desc.get("summary"):
            lines.append("\nModel: " + str(desc["summary"]).strip())
        if desc.get("input_semantics"):
            lines.append("Input semantics: " + str(desc["input_semantics"]).strip())
        nodes = desc.get("nodes") or {}
        if nodes:
            lines.append(f"Graph: {len(nodes)} nodes; "
                         f"entry: {', '.join(desc.get('entry_nodes', [])) or '?'}; "
                         f"exit: {', '.join(desc.get('exit_nodes', [])) or '?'}")
    if specs is None:
        specs = _load_specs_safe(config)
    if isinstance(specs, tuple):
        lines.append(f"\n(Inputs could not be introspected: {specs[1]})")
    elif specs:
        lines.append("\nINPUTS (id | range | nominal | description):")
        for s in specs[:60]:
            lines.append(f"  {s.get('id')} | {s.get('range', '')} | {s.get('nominal', '')} | "
                         f"{s.get('description', '')}")
        if len(specs) > 60:
            lines.append(f"  … and {len(specs) - 60} more")
    obj = config.get("objective", {})
    crit = obj.get("critical_metric", "?")
    outs = config.get("outputs", [])
    out_desc = next((o.get("description", "") for o in outs if o.get("id") == crit), "")
    lines.append(f"\nCritical metric: {crit} ({obj.get('critical_direction', '?')} is bad) — {out_desc}")
    thr = obj.get("critical_threshold")
    lines.append(f"Critical threshold: "
                 + (str(thr) if thr is not None
                    else f"relative (quantile {obj.get('critical_threshold_quantile', 0.5)})"))
    inp = config.get("inputs", {})
    existing = []
    if inp.get("sme_notes"):
        existing.append(("inputs.sme_notes", inp["sme_notes"]))
    if obj.get("sme_context"):
        existing.append(("objective.sme_context", obj["sme_context"]))
    if obj.get("surprise_definition"):
        existing.append(("objective.surprise_definition", obj["surprise_definition"]))
    if obj.get("sme_expected_drivers"):
        existing.append(("objective.sme_expected_drivers", json.dumps(obj["sme_expected_drivers"])))
    if existing:
        lines.append("\nSME content ALREADY ON FILE (you may keep, edit or replace it):")
        for k, v in existing:
            lines.append(f"- {k}: {v}")
    else:
        lines.append("\nSME content on file: none.")
    if notes_text:
        lines.append("\nADDITIONAL CONTEXT (provided by the operator):")
        lines.append(notes_text.strip())
    return "\n".join(lines)


def check_report(config: dict, profile: dict | None) -> str:
    obj, inp = config.get("objective", {}), config.get("inputs", {})
    field_map = [
        ("inputs.sme_notes", inp.get("sme_notes"), "sme_drivers"),
        ("objective.sme_context", obj.get("sme_context"), "sme_context"),
        ("objective.surprise_definition", obj.get("surprise_definition"), "surprise_definition"),
        ("objective.sme_expected_drivers", obj.get("sme_expected_drivers"), "sme_drivers"),
        ("objective.critical_threshold", obj.get("critical_threshold"), "critical_threshold"),
    ]
    prof_fields = (profile or {}).get("fields", {})
    out = ["SME field status:"]
    for name, val, key in field_map:
        state = "set  " if val not in (None, "", [], {}) else "EMPTY"
        src = ""
        if key in prof_fields:
            f = prof_fields[key]
            src = f"  [source: {f.get('source', '?')}, decided {f.get('decided_at', '?')}]"
        out.append(f"  {name:38s} {state}{src}")
    return "\n".join(out)


# ── I/O channel: TTY, file exchange, or scripted replay ─────────────────────

class Channel:
    """Routes human questions and AI calls to the right transport.

    Human: interactive TTY prompt, or sme_q_NNN.md / sme_a_NNN.md file exchange
    (when stdin is not a TTY, e.g. an agent driving the session remotely), or a
    scripted replay file. AI calls go through core.conversation (API or manual
    exchange mode) unless a replay script is in use.
    """

    def __init__(self, replay_path: str | None = None, exchange_dir: str | None = None):
        self.replay = None
        self.n = 0
        if replay_path:
            with open(replay_path) as f:
                self.replay = list(json.load(f))
            if not isinstance(self.replay, list):
                raise SMEInterviewError("Replay file must be a JSON list of {\"role\",\"response\"}.")
        self.exchange = Path(exchange_dir or os.environ.get("HARNESS_AI_EXCHANGE_DIR", "ai_exchange"))
        self.interactive = sys.stdin.isatty() and self.replay is None

    def _next_scripted(self, role: str) -> str:
        if self.n >= len(self.replay):
            raise SMEInterviewError(f"Replay script exhausted; expected a {role!r} response next.")
        item = self.replay[self.n]
        if item.get("role") != role:
            raise SMEInterviewError(
                f"Replay mismatch at step {self.n + 1}: expected role {role!r}, "
                f"got {item.get('role')!r}.")
        self.n += 1
        return str(item.get("response", ""))

    def ask_human(self, title: str, prompt: str) -> str:
        if self.replay is not None:
            return self._next_scripted("human")
        if self.interactive:
            console.print(Panel(prompt, title=title, box=rbox.ROUNDED, border_style="cyan"))
            return Prompt.ask("[bold cyan]You[/bold cyan]", default="").strip()
        return self._ask_via_file(title, prompt)

    def _ask_via_file(self, title: str, prompt: str) -> str:
        self.exchange.mkdir(parents=True, exist_ok=True)
        n = 1
        while (self.exchange / f"sme_q_{n:03d}.md").exists() or (self.exchange / f"sme_a_{n:03d}.md").exists():
            n += 1
        q, a = self.exchange / f"sme_q_{n:03d}.md", self.exchange / f"sme_a_{n:03d}.md"
        q.write_text(f"# Question to SME ({title})\n\n{prompt}\n\n"
                     f"---\nWrite the answer to: {a}\n")
        console.print(f"[cyan]Question written to {q} — waiting for {a} ...[/cyan]")
        while not a.exists():
            time.sleep(2)
        last, size = -1, a.stat().st_size
        while size != last or size == 0:
            last, size = size, a.stat().st_size
            time.sleep(1)
        return a.read_text().strip()

    def call_ai(self, system: str, user: str) -> str:
        if self.replay is not None:
            return self._next_scripted("ai")
        return _call_claude([{"role": "user", "content": user}], system=system)


def _extract_json(text: str):
    t = text.strip()
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", t, re.S)
    if m:
        t = m.group(1)
    else:
        start, end = t.find("{"), t.rfind("}")
        if start != -1 and end > start:
            t = t[start:end + 1]
    return json.loads(t)


def _blank(s) -> bool:
    return s is None or not str(s).strip()


ESTIMATE_SYSTEM = """You are preparing one question in a structured subject-matter-expert (SME) interview for a modeling & simulation study. You are given a brief of the model/simulation, the current contents of the SME section of its config, and the interview question.

Propose the answer the SME is MOST LIKELY to give, and be explicit about its basis. Hard rules:
1. Ground every claim in the brief or in generic domain knowledge — and SAY WHICH.
2. If the brief contains no basis for a project-specific claim, keep the estimate generic and set confidence to "low". Never invent project-specific numbers.
3. If you have nothing defensible at all, return "estimate": null.
4. Be concise (the SME reads this). No preamble.
5. Respond ONLY with JSON."""

REFINE_SYSTEM = """You translate a subject-matter expert's raw answer into concise, harness-ready text for the config of a modeling & simulation analysis. Hard rules:
1. Never add facts, numbers, mechanisms or claims that are not in the raw answer or the model brief. Translation, not invention.
2. Preserve hedges, qualifiers, caveats and numbers VERBATIM where possible (e.g. "about", "roughly", "~1 h noise", "only for fast scenarios"). Never drop or harden a caveat.
3. If the raw answer contradicts the brief, keep the raw answer — the SME wins — and note the contradiction in "notes". Never silently "fix" the SME.
4. If the raw answer is empty, set "refined" to the provided estimate verbatim.
5. Be concise: this text goes into a config read by an LLM prompt later.
6. Respond ONLY with JSON: {"refined": "...", "notes": "what you changed and why, or 'verbatim'"}. For the drivers question ALSO include "drivers": {input_id: weight} with ids taken ONLY from the brief's input list, or {} if none are justified."""

_DRIVER_KEYS_NOTE = ("The SME's answer may name drivers in plain language. Map ONLY to input IDs "
                     "present in the brief. Weights: 1.0 strongest, ~0.5 secondary, ~0.2 minor. "
                     "Output the drivers object even if it only has one entry.")


def _estimate(channel: Channel, brief: str, field: dict, current: str) -> dict:
    sys_prompt = ESTIMATE_SYSTEM
    if field["key"] == "sme_drivers":
        sys_prompt += "\n" + _DRIVER_KEYS_NOTE
    extra = ('\nAlso return "proposed_drivers": {"<input_id>": weight} (may be {}).'
             if field["key"] == "sme_drivers" else "")
    user = (f"MODEL BRIEF:\n{brief}\n\n"
            f"CURRENT VALUE ON FILE for '{field['key']}': {current or '(empty)'}\n\n"
            f"QUESTION ({field['label']}): {field['question']}\n"
            f"ANSWER SHAPE: {field['estimate_hint']}{extra}\n\n"
            'Respond ONLY with JSON: {"estimate": "..."|null, "basis": "...", '
            '"confidence": "low|medium|high"'
            + (', "proposed_drivers": {...}' if field["key"] == "sme_drivers" else "")
            + "}")
    raw = channel.call_ai(sys_prompt, user)
    try:
        d = _extract_json(raw)
    except Exception:
        d = {"estimate": raw.strip(), "basis": "unparsed model output", "confidence": "low"}
    d.setdefault("estimate", None)
    d.setdefault("basis", "unspecified")
    d.setdefault("confidence", "low")
    return d


def _refine(channel: Channel, brief: str, field: dict, raw_answer: str, estimate) -> dict:
    est_text = (estimate or {}).get("estimate") or ""
    user = (f"MODEL BRIEF:\n{brief}\n\n"
            f"QUESTION ({field['label']}): {field['question']}\n"
            f"ESTIMATE SHOWN TO THE SME (may be ignored): {est_text or '(none)'}\n"
            f"SME RAW ANSWER: {raw_answer!r}\n\n"
            "Produce the refined config text as specified.")
    raw = channel.call_ai(REFINE_SYSTEM, user)
    try:
        d = _extract_json(raw)
    except Exception:
        d = {"refined": raw_answer.strip() or est_text,
             "notes": "refiner output unparseable; kept raw answer"}
    d.setdefault("refined", raw_answer.strip() or est_text)
    d.setdefault("notes", "")
    if field["key"] == "sme_drivers":
        d.setdefault("drivers", (estimate or {}).get("proposed_drivers") or {})
    return d


# ── Interview flow ────────────────────────────────────────────────────────────

def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_threshold(text: str):
    """Returns (value, explicit_relative). value None + explicit_relative True -> set null."""
    t = (text or "").lower()
    if any(w in t for w in ("relative", "no hard", "none", "no cutoff", "no hard line")):
        return None, True
    m = re.search(r"[-+]?\d+(?:\.\d+)?", t)
    return (float(m.group()) if m else None), False


def _parse_weights(text: str) -> dict:
    out = {}
    for part in text.replace(";", ",").split(","):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        try:
            out[k.strip()] = float(v.strip())
        except ValueError:
            pass
    return out


def _validate_drivers(drivers, valid_ids, notes: list) -> dict:
    if not drivers:
        return {}
    out = {}
    for k, v in drivers.items():
        kid = str(k).strip()
        if valid_ids and kid not in valid_ids:
            notes.append(f"dropped driver '{kid}': not an input id in this model")
            continue
        try:
            out[kid] = float(v)
        except (TypeError, ValueError):
            notes.append(f"dropped driver '{kid}': weight {v!r} not a number")
    return out


def _current_value(config, key):
    obj, inp = config.get("objective", {}), config.get("inputs", {})
    return {
        "sme_context": obj.get("sme_context"),
        "sme_drivers": {"sme_notes": inp.get("sme_notes"),
                        "sme_expected_drivers": obj.get("sme_expected_drivers")},
        "surprise_definition": obj.get("surprise_definition"),
        "critical_threshold": obj.get("critical_threshold"),
        "caveats": None,
    }.get(key)


def _rec(field, est, raw, refined, drivers, decision, source, notes, warnings):
    return {
        "label": field["label"], "question": field["question"],
        "estimate": (est or {}).get("estimate"),
        "basis": (est or {}).get("basis"), "confidence": (est or {}).get("confidence"),
        "proposed_drivers": (est or {}).get("proposed_drivers"),
        "raw": raw, "refined": refined, "drivers": drivers,
        "decision": decision, "source": source,
        "notes": notes, "warnings": warnings,
        "decided_at": _now(),
    }


def _review(channel: Channel, field, raw, refined, drivers, valid_ids):
    is_drivers = field["key"] == "sme_drivers"
    warns: list = []
    w = _validate_drivers(drivers or {}, set(valid_ids) if valid_ids else None, warns)
    for msg in warns:
        console.print(f"[yellow]warning: {msg}[/yellow]")
    lines = [f"RAW (your words):\n{raw or '(accepted the estimate)'}",
             f"\nREFINED (harness-ready):\n{refined}"]
    if is_drivers:
        lines.append(f"\nDRIVER WEIGHTS: {w or '(none)'}")
    console.print(Panel("\n".join(lines), title=f"Review — {field['label']}",
                        box=rbox.ROUNDED, border_style="green"))
    opts = ("[a]ccept refined"
            + ("  [w] edit driver weights" if is_drivers else "")
            + "  [e]dit text  [r]aw verbatim  [s]kip")
    while True:
        choice = channel.ask_human(f"Review — {field['label']}", opts).strip().lower()
        if choice in ("a", "accept", ""):
            return ("accept", refined, w if is_drivers else None,
                    "sme-confirmed-estimate" if _blank(raw) else "sme-stated")
        if choice in ("r", "raw"):
            return ("raw", raw if not _blank(raw) else refined,
                    w if is_drivers else None, "sme-stated")
        if choice in ("e", "edit"):
            new = channel.ask_human("Edit", "Replacement text (kept verbatim):")
            if not _blank(new):
                refined = new.strip()
            return ("edit", refined, w if is_drivers else None, "sme-edited")
        if choice in ("w", "weights") and is_drivers:
            new = channel.ask_human("Driver weights",
                                    "Comma-separated id=weight pairs (e.g. HRBT_NB=1.0, demand_scale=0.5). "
                                    "Blank keeps current.")
            if not _blank(new):
                merged = dict(w)
                merged.update(_parse_weights(new))
                w = _validate_drivers(merged, set(valid_ids) if valid_ids else None, warns)
                for msg in warns:
                    console.print(f"[yellow]warning: {msg}[/yellow]")
            return ("accept", refined, w, "sme-edited")
        if choice in ("s", "skip"):
            return ("skipped", None, None, "skipped")
        console.print("[yellow]Please answer a / w / e / r / s.[/yellow]")


def run_sme_interview(config_path: str, *, notes_file: str | None = None,
                      brief_only: bool = False, check: bool = False,
                      no_estimates: bool = False, replay: str | None = None,
                      profile_path: str | None = None, backup: bool = True) -> int:
    cfg_path = Path(config_path)
    if not cfg_path.exists():
        console.print(f"[red]config not found: {cfg_path}[/red]")
        return 2
    with open(cfg_path) as f:
        config = json.load(f)

    sidecar = Path(profile_path) if profile_path else cfg_path.with_suffix(".sme_profile.json")
    prior_profile = None
    if sidecar.exists():
        try:
            prior_profile = json.loads(sidecar.read_text())
        except Exception:
            prior_profile = None

    if check:
        print(check_report(config, prior_profile))
        return 0

    notes_text = Path(notes_file).read_text() if notes_file else None
    specs = _load_specs_safe(config)
    specs_list = None if isinstance(specs, tuple) else specs
    try:
        brief = build_brief(config, notes_text, specs)
    except Exception as exc:
        console.print(f"[red]failed to build model brief: {exc}[/red]")
        return 2

    if brief_only:
        print(brief)
        return 0

    if replay is None and not no_estimates and not ai_available():
        console.print("[red]No AI backend available. Set ANTHROPIC_API_KEY (or HARNESS_API_FORMAT=openai "
                      "+ HARNESS_API_URL), run with HARNESS_AI_MODE=manual, or pass --no-estimates.[/red]")
        return 2

    channel = Channel(replay_path=replay)
    if replay is not None:
        console.print("[yellow]Replay mode: answers come from the script; nothing is asked live.[/yellow]")

    # ── Phase 1: validate the brief ──────────────────────────────────────────
    console.print(Panel(brief, title="Model brief (what the AI will assume)",
                        box=rbox.ROUNDED, border_style="cyan"))
    corr = channel.ask_human(
        "Check my understanding",
        "Is this brief accurate? Correct anything that's wrong or missing "
        "(or press Enter / write 'ok' to accept).")
    corrections = None if _blank(corr) or corr.strip().lower() in {"ok", "yes", "y", "accept"} else corr.strip()
    brief_full = (brief + f"\n\nSME CORRECTIONS (verbatim, authoritative over the brief):\n{corrections}"
                  if corrections else brief)

    # ── Phases 2–6 per field ─────────────────────────────────────────────────
    valid_ids = [s.get("id") for s in specs_list] if specs_list else None
    results = {}

    for field in FIELDS:
        key = field["key"]
        console.print(f"\n[bold]— {field['label']} —[/bold]")
        cur = _current_value(config, key)

        # 3. ESTIMATE
        est = None
        if not no_estimates:
            est = _estimate(channel, brief_full, field,
                            json.dumps(cur) if cur is not None else "")
            if est.get("estimate"):
                console.print(Panel(
                    f"[bold]Proposed answer[/bold] (confidence: {est.get('confidence', '?')})\n"
                    f"{est['estimate']}\n\n"
                    f"[dim]Basis: {est.get('basis', '?')}[/dim]"
                    + (f"\n[dim]Proposed drivers: {est['proposed_drivers']}[/dim]"
                       if est.get("proposed_drivers") else ""),
                    box=rbox.ROUNDED, border_style="yellow"))

        # 4. ASK
        est_txt = (est or {}).get("estimate") or ""
        prompt = (f"{field['question']}\n\n"
                  + (f"Proposed answer (Enter = accept it):\n{est_txt}\n\n" if est_txt else "")
                  + "Your answer (or 'skip'):")
        raw = channel.ask_human(field["label"], prompt)
        if raw.strip().lower() in {"skip", "s", "/skip"}:
            results[key] = _rec(field, est, raw, None, None, "skipped", "skipped", None, [])
            console.print("[dim]skipped[/dim]")
            continue

        # 5. REFINE (skipped when the SME accepted the estimate verbatim)
        if _blank(raw) and est_txt:
            refined, notes, drivers = est_txt, "estimate accepted verbatim", (est or {}).get("proposed_drivers") or {}
        else:
            try:
                ref = _refine(channel, brief_full, field, raw, est)
            except Exception as exc:
                console.print(f"[yellow]refine step failed ({exc}); keeping your raw answer verbatim.[/yellow]")
                ref = {"refined": raw, "notes": f"refine failed: {exc}"}
            refined, notes = ref.get("refined", raw), ref.get("notes", "")
            drivers = ref.get("drivers") if key == "sme_drivers" else None

        # 6. REVIEW
        decision, final_text, final_drivers, source = _review(
            channel, field, raw, refined, drivers, valid_ids)
        if decision == "edit":
            notes = f"{notes}; SME edited" if notes else "SME edited"
        results[key] = _rec(field, est, raw, final_text, final_drivers, decision, source, notes, [])

    # ── 7. COMMIT ─────────────────────────────────────────────────────────────
    _commit(cfg_path, config, results, corrections, sidecar, prior_profile, backup)
    return 0


# ── Commit ────────────────────────────────────────────────────────────────────

def _commit(cfg_path: Path, config: dict, results: dict, corrections,
            sidecar: Path, prior_profile, backup: bool) -> None:
    obj = config.setdefault("objective", {})
    inp = config.setdefault("inputs", {})

    for key, rec in results.items():
        if rec["decision"] == "skipped":
            continue
        if key == "sme_context":
            obj["sme_context"] = rec["refined"]
            rec["written_to"] = ["objective.sme_context"]
        elif key == "caveats":
            base = (obj.get("sme_context") or "").rstrip()
            obj["sme_context"] = (base + ("\n\nCaveats: " if base else "Caveats: ")
                                  + rec["refined"]).strip()
            rec["written_to"] = ["objective.sme_context (+Caveats)"]
        elif key == "sme_drivers":
            inp["sme_notes"] = rec["refined"]
            rec["written_to"] = ["inputs.sme_notes"]
            if rec["drivers"]:
                obj["sme_expected_drivers"] = {k: float(v) for k, v in rec["drivers"].items()}
                rec["written_to"].append("objective.sme_expected_drivers")
        elif key == "surprise_definition":
            obj["surprise_definition"] = rec["refined"]
            rec["written_to"] = ["objective.surprise_definition"]
        elif key == "critical_threshold":
            val, explicit_relative = _parse_threshold(rec["refined"] or rec["raw"] or "")
            if val is not None:
                obj["critical_threshold"] = val
                rec["written_to"] = ["objective.critical_threshold"]
            elif explicit_relative:
                obj["critical_threshold"] = None
                rec["written_to"] = ["objective.critical_threshold (null = relative)"]
            else:
                console.print("[yellow]Could not parse a number or 'relative' from the threshold "
                              "answer; objective.critical_threshold left unchanged.[/yellow]")
                rec["written_to"] = []

    if backup:
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        bak = cfg_path.with_name(cfg_path.name + f".bak-{ts}")
        bak.write_text(cfg_path.read_text())
        console.print(f"[dim]backup: {bak}[/dim]")
    cfg_path.write_text(json.dumps(config, indent=2, ensure_ascii=False) + "\n")

    profile = prior_profile or {"tool": config.get("tool", {}).get("name"),
                                "config": cfg_path.name, "rounds": []}
    round_rec = {"at": _now(), "brief_corrections": corrections, "fields": results}
    profile.setdefault("rounds", []).append(round_rec)
    profile["fields"] = results          # latest round, flattened for --check
    profile["updated"] = _now()
    sidecar.write_text(json.dumps(profile, indent=2, ensure_ascii=False) + "\n")

    t = Table(show_header=True, header_style="bold magenta", box=rbox.SIMPLE)
    t.add_column("field"); t.add_column("decision"); t.add_column("source")
    for k, rec in results.items():
        t.add_row(rec["label"], rec["decision"], rec["source"])
    console.print(t)
    console.print(f"[green]config written:[/green] {cfg_path}")
    console.print(f"[green]profile written:[/green] {sidecar}")

    if results.get("sme_drivers", {}).get("drivers") and \
            config.get("objective", {}).get("element_potential") != "sme":
        console.print("[dim]Hint: objective.element_potential is "
                      f"{config['objective'].get('element_potential')!r}; set it to 'sme' to score "
                      "surprise against these expected drivers.[/dim]")
    if any(r["source"] == "sme-confirmed-estimate" for r in results.values()):
        console.print("[dim]Note: some fields were accepted from AI estimates without edits "
                      "(source=sme-confirmed-estimate) — worth a look in the sidecar.[/dim]")
