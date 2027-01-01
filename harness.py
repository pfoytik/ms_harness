#!/usr/bin/env python3
"""
MS Harness — AI-assisted critical scenario discovery for M&S tools.

Commands:
  run     Run a sweep campaign (LHS → analyze → targeted follow-up loop)
  sobol   Run a Saltelli/Sobol' ensemble and report variance-based indices
  screen  Run a Morris (elementary effects) screening and report which inputs matter
  status  Show DB summary for a project
  chat    Open a conversation about current findings
  new     Start onboarding conversation to generate a new config (requires API key)

Usage:
  python harness.py run   --config tools/bayes_sampler/harness_config.json --db demo.db
  python harness.py status --config tools/bayes_sampler/harness_config.json --db demo.db
  python harness.py chat   --config tools/bayes_sampler/harness_config.json --db demo.db
"""

import importlib.util
import json
import os
import sys
from pathlib import Path

import click
from rich import box as rbox
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.table import Table
from rich.text import Text

# Ensure core/ is importable
sys.path.insert(0, str(Path(__file__).parent))

from core import store, planner, runner, analyzer
from core import boundary as boundary_mod
from core import atlas as atlas_mod
from core import findings as findings_mod
from core import sobol as sobol_mod
from core import morris as morris_mod
from core.conversation import (
    OnboardingSession,
    interpret_findings, propose_next_sweep,
    ai_available, build_preamble, _report_block,
)

console = Console()

BANNER = """[bold cyan]
╔══════════════════════════════════════════════════╗
║          M&S AI Harness  —  v0.1 POC             ║
║  Surprise-Driven Critical Scenario Discovery     ║
╚══════════════════════════════════════════════════╝[/bold cyan]"""


REPO_ROOT = Path(__file__).parent


def _resolve_workers(workers):
    if workers is None:
        return min(16, os.cpu_count() or 1)
    if workers < 1:
        raise SystemExit("--workers must be >= 1")
    return min(workers, max(1, len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else workers))


def _load_config(config_path: str) -> dict:
    """Load a config; relative paths in adapter_config that exist under the
    repo root are made absolute, so runs don't depend on the current directory."""
    with open(config_path) as f:
        cfg = json.load(f)
    ac = cfg.get("tool", {}).get("adapter_config", {})
    for key, val in ac.items():
        if isinstance(val, str) and val and not os.path.isabs(val) and (REPO_ROOT / val).exists():
            ac[key] = str(REPO_ROOT / val)
    return cfg


DB_DIR = Path(__file__).parent / "db"


def _resolve_db(db: str) -> str:
    """A bare filename (e.g. 'demo.db') lives in db/; any path with a directory is used as given."""
    if "/" not in db and os.sep not in db:
        DB_DIR.mkdir(exist_ok=True)
        return str(DB_DIR / db)
    return db


def _lambda_for_sweep(config: dict, sweep_num: int) -> tuple[float, float]:
    """Return (lambda1, lambda2) for this sweep from sampling.lambda_schedule.
    The last entry is reused for any sweep beyond the schedule length.
    Default schedule: pure severity on sweep 1, then balanced."""
    schedule = config["sampling"].get("lambda_schedule", [[1.0, 0.0], [0.5, 1.0]])
    pair = schedule[min(sweep_num - 1, len(schedule) - 1)]
    return float(pair[0]), float(pair[1])


def _load_input_specs(config: dict) -> list[dict]:
    adapter_name   = config["tool"]["adapter"]
    adapter_config = config["tool"]["adapter_config"]
    tools_dir = Path(__file__).parent / "tools" / adapter_name
    spec = importlib.util.spec_from_file_location(
        "input_processor", tools_dir / "input_processor.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.discover_inputs(adapter_config)


def _print_findings(report: dict) -> None:
    console.print()
    console.print(Panel(
        f"[bold]Sweep {report['sweep_id']} — Analysis Complete[/bold]",
        style="cyan", box=rbox.ROUNDED,
    ))

    t = Table(show_header=True, header_style="bold magenta", box=rbox.SIMPLE)
    t.add_column("Metric", style="dim")
    t.add_column("Value")
    t.add_row("Scenarios analyzed",  str(report["n_scenarios"]))
    if "tau_raw" in report:
        op = "≤" if report.get("direction") == "below" else "≥"
        t.add_row("Critical",        f"{report['n_critical']}  ({report['metric']} {op} "
                                     f"{report['tau_raw']:.1f}; {report['tau_source']})")
    else:  # findings saved before tau_raw existed
        t.add_row("Critical (τ)",    f"{report['n_critical']}  (τ = {report['tau']:.1f})")
    if "lambda1" in report:
        l1, l2 = report["lambda1"], report["lambda2"]
        mode = ("pure severity" if l2 == 0.0
                else "emphasise surprise" if l1 < 0.4
                else "balanced")
        t.add_row("Z objective (λ₁, λ₂)", f"{l1}, {l2}  [{mode}]")
    t.add_row("Z̄ (mean surprise)",   f"{report['z_bar']:.3f}")
    t.add_row("Box size",            str(report["n_in_box"]))
    t.add_row("Precision",           f"{report['precision']:.1%}")
    br = report["bias_ratio"]
    br_str = f"{br:.3f}×" if br != float("inf") else "∞"
    t.add_row("Bias Ratio",          f"[green]{br_str}[/green]")
    t.add_row("Completeness Index",  f"{report['completeness_index']:.3f}")
    console.print(t)

    if report["box"]:
        console.print("\n[bold yellow]Surprising region (PRIM box):[/bold yellow]")
        bt = Table(show_header=True, header_style="bold", box=rbox.SIMPLE)
        bt.add_column("Parameter")
        bt.add_column("Lower bound")
        bt.add_column("Upper bound")
        for item in report["box"]:
            bt.add_row(
                item["parameter"],
                item["lower_str"] if item["lower"] is not None else "[dim]none[/dim]",
                item["upper_str"] if item["upper"] is not None else "[dim]none[/dim]",
            )
        console.print(bt)

    if report.get("top_surprising"):
        console.print("\n[bold yellow]Top surprising critical scenarios:[/bold yellow]")
        st = Table(show_header=True, header_style="bold", box=rbox.SIMPLE)
        st.add_column("Scenario ID")
        st.add_column("Z score")
        st.add_column("SP")
        st.add_column("Resilience")
        for s in report["top_surprising"]:
            st.add_row(
                str(s["scenario_id"]),
                f"{s['z_score']:.3f}",
                f"{s['sp']:.3f}",
                f"{s['y_raw']:.1f}%",
            )
        console.print(st)


def _print_sobol(report: dict) -> None:
    console.print()
    console.print(Panel(
        f"[bold]Sobol' indices — sweep {report['sweep_id']}[/bold]\n"
        f"metric: {report['metric']}   scenarios: {report['n_total']} "
        f"(N={report['n_base']}, D={report['D']})   Var(Y) = {report['var_output']:.3f}   "
        f"bootstrap: {report['bootstrap']}",
        style="cyan", box=rbox.ROUNDED,
    ))
    t = Table(show_header=True, header_style="bold magenta", box=rbox.SIMPLE)
    t.add_column("Parameter")
    t.add_column("S1", justify="right")
    t.add_column("S1 95% CI", justify="right")
    t.add_column("ST", justify="right")
    t.add_column("ST 95% CI", justify="right")
    for row in report["indices"]:
        st_style = "bold" if row["st_lo"] > 0.05 else "dim"
        t.add_row(
            str(row["parameter"]),
            f"{row['s1']:+.3f}",
            f"[{row['s1_lo']:+.3f}, {row['s1_hi']:+.3f}]",
            f"[{st_style}]{row['st']:.3f}[/]",
            f"[{row['st_lo']:.3f}, {row['st_hi']:.3f}]",
        )
    console.print(t)
    console.print("[dim]Sorted by total-order index (ST). S1 = first-order effect, "
                  "ST = S1 + all interactions. ST CI excluding 0 ⇒ the input matters.[/dim]")


def _print_morris(report: dict) -> None:
    console.print()
    console.print(Panel(
        f"[bold]Morris screening — sweep {report['sweep_id']}[/bold]\n"
        f"metric: {report['metric']}   scenarios: {report['n_total']} "
        f"(trajectories={report['trajectories']}, levels={report['levels']}, D={report['D']})   "
        f"bootstrap: {report['bootstrap']}",
        style="cyan", box=rbox.ROUNDED,
    ))
    t = Table(show_header=True, header_style="bold magenta", box=rbox.SIMPLE)
    t.add_column("Parameter")
    t.add_column("μ*", justify="right")
    t.add_column("μ* 95% CI", justify="right")
    t.add_column("σ", justify="right")
    t.add_column("σ/μ*", justify="right")
    t.add_column("keep?", justify="center")
    keep = set(report["keep"])
    for row in report["indices"]:
        keep_mark = "[green]✓[/green]" if row["parameter"] in keep else "[dim]·[/dim]"
        t.add_row(
            str(row["parameter"]),
            f"{row['mu_star']:.4f}",
            f"[{row['mu_star_lo']:.4f}, {row['mu_star_hi']:.4f}]",
            f"{row['sigma']:.4f}",
            f"{row['sigma_over_mu']:.2f}",
            keep_mark,
        )
    console.print(t)
    console.print("[dim]Sorted by μ* (mean |elementary effect|). μ* CI excluding 0 ⇒ input is active. "
                  "High σ/μ* ⇒ non-monotone / interaction-heavy. Morris is a screen, not an attribution — "
                  "confirm with 'sobol'.[/dim]")
    console.print(f"[bold]Suggested keep set ({len(report['keep'])}):[/bold] {', '.join(report['keep'])}")

def _ai_interpret(report: dict, config: dict, db: str, final: bool,
                  reuse_saved: bool = False) -> dict | None:
    """Call Claude for findings interpretation (+ next-sweep proposal unless final).
    Both outputs are stored in the DB. Returns the proposal or None.
    reuse_saved: (resume) use an interpretation/proposal already stored for
    this sweep instead of asking again."""
    if not ai_available():
        console.print("[dim]  (ANTHROPIC_API_KEY not set and HARNESS_AI_MODE != manual — skipping AI interpretation)[/dim]")
        return None
    saved = store.ai_outputs_for_sweep(db, report["sweep_id"]) if reuse_saved else {}
    try:
        if "interpretation" in saved:
            interpretation = saved["interpretation"]
            console.print("[dim]  Using the saved AI interpretation.[/dim]")
        else:
            console.print("[dim]  Asking AI for interpretation...[/dim]")
            interpretation = interpret_findings(report, config)
            store.save_ai_output(db, report["sweep_id"], "interpretation", interpretation)
        console.print(Panel(interpretation, title="[bold cyan]AI Interpretation[/bold cyan]",
                             border_style="cyan", box=rbox.ROUNDED))
        if final:
            return None
        if "proposal" in saved:
            console.print("[dim]  Using the saved AI proposal.[/dim]")
            return json.loads(saved["proposal"])
        proposal = propose_next_sweep(report, config, interpretation)
        store.save_ai_output(db, report["sweep_id"], "proposal", json.dumps(proposal))
        if proposal.get("rationale"):
            console.print(f"[dim]  AI proposal: {proposal['rationale']}[/dim]")
        return proposal
    except Exception as exc:
        console.print(f"[yellow]  AI interpretation failed: {exc}[/yellow]")
        return None


# ── Commands ──────────────────────────────────────────────────────────────────

@click.group()
def cli():
    pass


def _box_to_json(box: dict) -> dict:
    return {pid: [lo, hi] for pid, (lo, hi) in box.items()}


def _box_from_json(box: dict | None) -> dict:
    return {pid: (v[0], v[1]) for pid, v in (box or {}).items()}


def _campaign_notes(sweep: dict) -> dict | None:
    try:
        notes = json.loads(sweep.get("notes") or "")
    except (TypeError, json.JSONDecodeError):
        return None
    return notes.get("campaign") if isinstance(notes, dict) else None


def _finish_campaign_sweep(cfg: dict, db: str, sweep_id: int, sweep_num: int, sweeps: int,
                           l1: float, l2: float, no_ai: bool, prev_box: dict,
                           resuming: bool = False) -> dict:
    """Analyze a completed campaign sweep, get the AI interpretation/proposal,
    and decide the box for the next targeted sweep. The decision is stored in
    the sweep's notes (campaign.next_box) so 'run --resume' can continue after
    a crash at any point. Returns the next box."""
    notes = json.loads(store.get_sweep(db, sweep_id)["notes"])
    camp = notes["campaign"]
    if "next_box" in camp:          # already decided before the interruption
        return _box_from_json(camp["next_box"])

    report = store.finding_for_sweep(db, sweep_id) if resuming else None
    if report is None:
        console.print("\n[cyan]Analyzing...[/cyan]")
        report = analyzer.analyze(sweep_id, db, cfg,
                                  use_all_data=(sweep_num > 1),
                                  lambda1=l1, lambda2=l2)
        if "error" in report:
            console.print(f"[red]Analysis error:[/red] {report['error']}")
            report = None
        else:
            store.save_finding(db, sweep_id, report)
    else:
        console.print(f"[dim]Using the saved analysis of sweep {sweep_id}.[/dim]")

    box = prev_box
    if report is not None:
        _print_findings(report)
        proposal = None
        if not no_ai:
            proposal = _ai_interpret(report, cfg, db, final=(sweep_num == sweeps),
                                     reuse_saved=resuming)
        if report["box"]:
            if proposal and "focus_parameters" in proposal:
                box = {pid: (v.get("lower"), v.get("upper"))
                       for pid, v in proposal["focus_parameters"].items()}
            else:
                box = {item["parameter"]: (item["lower"], item["upper"])
                       for item in report["box"]}

    camp["next_box"] = _box_to_json(box)
    store.update_sweep_notes(db, sweep_id, json.dumps(notes))
    return box



def _emit_boundary(cfg, db):
    """Best-effort boundary fit at the end of a campaign. Never breaks the run."""
    try:
        result = boundary_mod.analyze_boundary(db, cfg)
    except boundary_mod.BoundaryError as e:
        console.print(f"[yellow]Boundary analysis skipped:[/yellow] {e}")
        return
    except Exception as e:  # keep the campaign alive no matter what
        console.print(f"[yellow]Boundary analysis failed (campaign unaffected):[/yellow] {e}")
        return
    console.print("\n[bold]Decision boundary[/bold]  [dim](critical vs non-critical)[/dim]")
    console.print(boundary_mod.boundary_for_humans(result))
    try:
        fig_path = Path(db).with_name(Path(db).stem + ".boundary.png")
        boundary_mod.render_figure(db, cfg, str(fig_path))
        console.print(f"[dim]boundary figure → {fig_path}[/dim]")
    except Exception as e:
        console.print(f"[yellow]Boundary figure skipped:[/yellow] {e}")


@cli.command()
@click.option("--config", required=True, help="Path to harness_config.json")
@click.option("--db",     required=True, help="SQLite samples DB; a bare filename is stored in db/ (created if absent)")
@click.option("--sweeps", default=3,     show_default=True,
              help="Maximum number of sweeps to run (with --resume: total, including those already run)")
@click.option("--no-ai",  is_flag=True,  help="Skip AI interpretation (run analysis only)")
@click.option("--yes",    is_flag=True,  help="Skip all confirmation prompts (fully autonomous)")
@click.option("--resume", "resume_campaign", is_flag=True,
              help="Continue the campaign in this DB where it stopped: finish the last sweep's "
                   "scenarios, analysis and AI step, then run the remaining sweeps.")
@click.option("--workers", default=None, type=int,
              help="Parallel scenario workers (default: min(16, cpu_count)). 1 = sequential.")
@click.option("--timeout", default=120, show_default=True,
              help="Per-scenario wall-clock limit in seconds.")
@click.option("--no-boundary", is_flag=True,
              help="Skip the decision-boundary analysis that runs at the end of the campaign.")
def run(config, db, sweeps, no_ai, yes, resume_campaign, workers, timeout, no_boundary):
    """Run a sweep campaign: LHS → analyze → targeted follow-up loop."""
    db = _resolve_db(db)
    console.print(BANNER)
    cfg = _load_config(config)
    store.init_db(db)

    console.print(f"\n[bold]Project:[/bold] {cfg['project']['name']}")
    console.print(f"[bold]Tool:[/bold]    {cfg['tool']['name']}")
    console.print(f"[bold]DB:[/bold]      {db}\n")

    # Smoke test
    console.print("[cyan]Running smoke test...[/cyan]")
    result = runner.smoke_test(cfg)
    if not result["ok"]:
        console.print(f"[red]✗ Smoke test failed:[/red] {result['error']}")
        sys.exit(1)
    console.print(f"[green]✓ Smoke test passed[/green]  "
                  f"({result['n_inputs']} inputs discovered, "
                  f"output: {result['outputs']})\n")

    input_specs = _load_input_specs(cfg)
    box_constraints = {}  # grows with each targeted sweep

    base_seed = cfg.get("sampling", {}).get("seed")
    if base_seed is not None:
        base_seed = int(base_seed)

    first_sweep = 1
    if resume_campaign:
        camp_sweeps = [(sw, _campaign_notes(sw)) for sw in store.list_sweeps(db)]
        camp_sweeps = [(sw, c) for sw, c in camp_sweeps if c]
        if not camp_sweeps:
            console.print("[red]No resumable campaign in this DB[/red] (campaign sweeps record "
                          "their state in sweep notes; older DBs don't have it).")
            sys.exit(1)
        last, camp = camp_sweeps[-1]
        k = int(camp["sweep_num"])
        sweep_id = last["sweep_id"]
        l1, l2 = camp["lambda"]
        rows = store.sweep_scenarios(db, sweep_id)
        todo = [r for r in rows if r["status"] != "complete"]
        console.print(Panel(
            f"[bold]Resuming campaign at sweep {k}[/bold] (sweep_id {sweep_id}, {last['sweep_type']})\n"
            f"{len(rows) - len(todo)}/{len(rows)} scenarios complete, {len(todo)} to run; "
            f"next-sweep box {'decided' if 'next_box' in camp else 'not decided yet'}",
            style="blue"))
        if any(r["plan"] is None for r in todo):
            console.print("[red]Some unfinished scenarios have no stored inputs; can't resume.[/red]")
            sys.exit(1)
        if todo:
            try:
                runner.run_batch(cfg, [r["plan"] for r in todo], sweep_id, db,
                                 workers=_resolve_workers(workers), timeout=timeout,
                                 scenario_ids=[r["scenario_id"] for r in todo])
            except runner.DBBusyError as e:
                console.print(f"[red]Not resuming:[/red] {e}")
                sys.exit(1)
        n_ok = store.count_complete(db, sweep_id)
        store.complete_sweep(db, sweep_id, n_ok)
        console.print(f"\n[green]✓ {n_ok}/{len(rows)} scenarios complete[/green]")
        box_constraints = _finish_campaign_sweep(
            cfg, db, sweep_id, k, sweeps, l1, l2, no_ai,
            _box_from_json(camp.get("box")), resuming=True)
        first_sweep = k + 1
        if first_sweep > sweeps:
            console.print(f"[dim]Campaign already has {k} sweep(s); pass a larger --sweeps to extend it.[/dim]")

    for sweep_num in range(first_sweep, sweeps + 1):
        l1, l2 = _lambda_for_sweep(cfg, sweep_num)
        seed = None if base_seed is None else base_seed + sweep_num * 1000
        # Design sweep
        if sweep_num == 1:
            n = cfg["sampling"]["initial_n"]
            sweep_type = "lhs"
            scenarios  = planner.lhs_sweep(input_specs, n, seed=seed)
            console.print(Panel(
                f"[bold]Sweep {sweep_num} of {sweeps}[/bold]  —  Initial LHS  (N={n})\n"
                f"Purpose: establish baseline distribution and element potentials\n"
                f"Z objective: λ₁={l1}  λ₂={l2}  "
                + ("(pure severity — find full critical region)" if l2 == 0.0
                   else "(balanced severity + surprise)"),
                style="blue",
            ))
        else:
            n = planner.followup_budget(cfg, sweep_num)
            sweep_type = "targeted"
            scenarios  = planner.targeted_sweep(input_specs, box_constraints, n, seed=seed)
            console.print(Panel(
                f"[bold]Sweep {sweep_num} of {sweeps}[/bold]  —  Targeted follow-up  (N={n})\n"
                f"Focus: {len(box_constraints)} constrained parameter(s)\n"
                f"Z objective: λ₁={l1}  λ₂={l2}  "
                + ("(pure severity)" if l2 == 0.0
                   else "(emphasise surprise)" if l1 < 0.4
                   else "(balanced severity + surprise)"),
                style="blue",
            ))

        if not yes and not Confirm.ask("Proceed?", default=True):
            console.print("[yellow]Sweep skipped.[/yellow]")
            continue

        # Execute. The campaign state goes in the sweep notes so the campaign
        # can be resumed ('run --resume') after an interruption.
        sweep_id = store.create_sweep(db, sweep_type, n, notes=json.dumps({"campaign": {
            "sweep_num": sweep_num, "sweeps": sweeps, "lambda": [l1, l2], "seed": seed,
            "box": _box_to_json(box_constraints)}}))
        try:
            n_ok = runner.run_batch(cfg, scenarios, sweep_id, db, workers=_resolve_workers(workers), timeout=timeout)
        except runner.DBBusyError as e:
            console.print(f"[red]{e}[/red]")
            sys.exit(1)
        store.complete_sweep(db, sweep_id, n_ok)
        console.print(f"\n[green]✓ {n_ok}/{n} scenarios complete[/green]")

        # Analyze, AI interpretation, next box
        box_constraints = _finish_campaign_sweep(cfg, db, sweep_id, sweep_num, sweeps,
                                                 l1, l2, no_ai, box_constraints)

        if sweep_num < sweeps:
            console.print()
            if not yes and not Confirm.ask("Continue to next sweep?", default=True):
                break

    if not no_boundary:
        _emit_boundary(cfg, db)

    console.print("\n[bold green]Campaign complete.[/bold green]  "
                  f"Results stored in [cyan]{db}[/cyan]")


@cli.command()
@click.option("--config", required=True, help="Path to harness_config.json")
@click.option("--db",     required=True, help="SQLite samples DB; a bare filename is looked up in db/")
def status(config, db):
    """Show DB summary for a project."""
    db = _resolve_db(db)
    console.print(BANNER)
    cfg = _load_config(config)
    if not os.path.exists(db):
        console.print("[red]DB not found.[/red] Run 'harness.py run' first.")
        sys.exit(1)

    summary = store.db_summary(db)
    sweeps  = store.list_sweeps(db)

    console.print(f"\n[bold]Project:[/bold] {cfg['project']['name']}")
    console.print(f"[bold]DB:[/bold]      {db}\n")

    t = Table(show_header=True, header_style="bold magenta", box=rbox.SIMPLE)
    t.add_column("Metric")
    t.add_column("Value")
    t.add_row("Sweeps completed",    str(summary["sweeps"]))
    t.add_row("Scenarios complete",  str(summary["scenarios_complete"]))
    t.add_row("Scenarios pending",   str(summary["scenarios_pending"]))
    t.add_row("Scenarios failed",    str(summary.get("scenarios_failed", 0)))
    t.add_row("Findings stored",     str(summary["findings"]))
    console.print(t)

    if sweeps:
        console.print("\n[bold]Sweep history:[/bold]")
        st = Table(show_header=True, header_style="bold", box=rbox.SIMPLE)
        st.add_column("ID")
        st.add_column("Type")
        st.add_column("Planned")
        st.add_column("Complete")
        st.add_column("Status")
        st.add_column("Created")
        for sw in sweeps:
            st.add_row(
                str(sw["sweep_id"]), sw["sweep_type"],
                str(sw["n_planned"]), str(sw["n_complete"]),
                sw["status"], sw["created_at"][:19],
            )
        console.print(st)

    finding = store.load_latest_finding(db)
    if finding:
        console.print("\n[bold]Latest findings:[/bold]")
        _print_findings(finding)


@cli.command()
@click.option("--config", required=True, help="Path to harness_config.json")
@click.option("--db",     required=True, help="SQLite samples DB; a bare filename is looked up in db/")
@click.option("--trajectories", default=20, show_default=True,
              help="Number of Morris trajectories. Total scenarios = trajectories × (D+1). "
                   "Use >=10 for a first pass, >=20 for decisions.")
@click.option("--levels", default=4, show_default=True,
              help="Grid levels per input (Δ = levels / (2·(levels-1))).")
@click.option("--bootstrap", default=1000, show_default=True,
              help="Bootstrap resamples for μ* 95% CIs.")
@click.option("--seed", default=42, show_default=True, help="Seed for the trajectory design.")
@click.option("--analyze-only", is_flag=True,
              help="Skip running; re-analyze the latest morris sweep in this DB.")
@click.option("--workers", default=None, type=int,
              help="Parallel scenario workers (default: min(16, cpu_count)). 1 = sequential.")
@click.option("--timeout", default=120, show_default=True,
              help="Per-scenario wall-clock limit in seconds.")
def screen(config, db, trajectories, levels, bootstrap, seed, analyze_only, workers, timeout):
    """Morris (elementary effects) screening: which inputs are worth Sobol/PRIM?

    Cheap global screen for large or expensive models. Reports μ* (influence)
    and σ (non-monotonicity/interactions) per input, with bootstrap CIs, and a
    suggested keep-set (μ* CI excluding 0). Screening is not attribution:
    follow up with 'sobol' on the survivors.
    """
    db = _resolve_db(db)
    console.print(BANNER)
    cfg = _load_config(config)
    store.init_db(db)
    metric = cfg["objective"]["critical_metric"]

    if analyze_only:
        sweep_id = store.latest_sweep_of_type(db, "morris")
        if sweep_id is None:
            console.print("[red]No morris sweep found in this DB.[/red]")
            sys.exit(1)
        console.print(f"[cyan]Re-analyzing morris sweep {sweep_id}...[/cyan]")
    else:
        console.print("[cyan]Running smoke test...[/cyan]")
        result = runner.smoke_test(cfg)
        if not result["ok"]:
            console.print(f"[red]✗ Smoke test failed:[/red] {result['error']}")
            sys.exit(1)
        console.print(f"[green]✓ Smoke test passed[/green]  ({result['n_inputs']} inputs)\n")
        input_specs = _load_input_specs(cfg)
        scenarios, meta = morris_mod.morris_design(input_specs, trajectories, levels, seed)
        console.print(Panel(
            f"[bold]Morris screen[/bold]   D = {meta['D']} parameters\n"
            f"trajectories = {meta['trajectories']}  →  {meta['n_total']} scenarios "
            f"(levels={meta['levels']}, Δ={meta['delta']:.3f})\n"
            f"metric: {metric}   bootstrap: {bootstrap}",
            style="blue",
        ))
        sweep_id = store.create_sweep(
            db, "morris", meta["n_total"],
            notes=json.dumps({"morris": meta, "metric": metric, "seed": seed}))
        n_ok = runner.run_batch(cfg, scenarios, sweep_id, db, workers=_resolve_workers(workers), timeout=timeout)
        store.complete_sweep(db, sweep_id, n_ok)
        console.print(f"\n[green]✓ {n_ok}/{meta['n_total']} scenarios complete[/green]")
        if n_ok != meta["n_total"]:
            console.print("[yellow]Incomplete design — indices need all points. "
                          "Fix the failures, then re-run with --analyze-only.[/yellow]")
            sys.exit(1)

    input_specs = _load_input_specs(cfg)
    report = morris_mod.analyze_sweep(db, sweep_id, metric, trajectories, levels, seed,
                                      bootstrap=bootstrap, input_specs=input_specs)
    if "error" in report:
        console.print(f"[red]{report['error']}[/red]")
        sys.exit(1)
    _print_morris(report)
    store.save_finding(db, sweep_id, report)
    console.print("\n[dim]Finding saved. Morris is a screen — confirm survivors with 'sobol' "
                  "and 'run' before concluding anything.[/dim]")

@cli.command()
@click.option("--config", required=True, help="Path to harness_config.json")
@click.option("--db",     required=True, help="SQLite samples DB; a bare filename is looked up in db/")
@click.option("--n", "n_base", default=128, show_default=True,
              help="Base sample size (rounded up to a power of 2). Total scenarios = n × (D+2). "
                   "Use ≥128 for meaningful indices; ≥256 recommended.")
@click.option("--bootstrap", default=1000, show_default=True,
              help="Bootstrap resamples for 95% CIs on the indices.")
@click.option("--seed", default=42, show_default=True, help="Seed for the Sobol' sequence.")
@click.option("--analyze-only", is_flag=True,
              help="Skip running; re-analyze the latest sobol sweep in this DB.")
@click.option("--workers", default=None, type=int,
              help="Parallel scenario workers (default: min(16, cpu_count)). 1 = sequential.")
@click.option("--timeout", default=120, show_default=True,
              help="Per-scenario wall-clock limit in seconds.")
@click.option("--noise-metric", default=None,
              help="Outputs metric holding per-scenario inner-Monte-Carlo noise variance. "
                   "Defaults to objective.noise_metric from the config, if set. "
                   "Enables Jansen de-biasing of ST and the Var(Y) used in the indices.")
def sobol(config, db, n_base, bootstrap, seed, analyze_only, workers, timeout, noise_metric):
    """Run a Saltelli/Sobol' ensemble and report variance-based sensitivity indices.

    Sobol' indices are distribution-dependent: they describe the input ensemble
    defined by this config's parameter ranges (e.g. the bounded log-odds ranges
    for the bounded_logodds_25 config), not universal truths about the model.
   """
    db = _resolve_db(db)
    console.print(BANNER)
    cfg = _load_config(config)
    store.init_db(db)
    metric = cfg["objective"]["critical_metric"]
    noise_metric = noise_metric or (cfg.get("objective") or {}).get("noise_metric")

    if analyze_only:
        sweep_id = store.latest_sweep_of_type(db, "sobol")
        if sweep_id is None:
            console.print("[red]No sobol sweep found in this DB.[/red]")
            sys.exit(1)
        console.print(f"[cyan]Re-analyzing sobol sweep {sweep_id}...[/cyan]")
    else:
        console.print("[cyan]Running smoke test...[/cyan]")
        result = runner.smoke_test(cfg)
        if not result["ok"]:
            console.print(f"[red]✗ Smoke test failed:[/red] {result['error']}")
            sys.exit(1)
        console.print(f"[green]✓ Smoke test passed[/green]  ({result['n_inputs']} inputs)\n")
        input_specs = _load_input_specs(cfg)
        scenarios, meta = sobol_mod.saltelli_matrices(input_specs, n_base, seed)
        console.print(Panel(
            f"[bold]Sobol' ensemble[/bold]   D = {meta['D']} parameters\n"
            f"N = {meta['n_base']}  →  {meta['n_total']} scenarios (A + B + D×AB)\n"
            f"metric: {metric}   bootstrap: {bootstrap}",
            style="blue",
        ))
        sweep_id = store.create_sweep(
            db, "sobol", meta["n_total"],
            notes=json.dumps({"sobol": meta, "metric": metric, "seed": seed}))
        n_ok = runner.run_batch(cfg, scenarios, sweep_id, db, workers=_resolve_workers(workers), timeout=timeout)
        store.complete_sweep(db, sweep_id, n_ok)
        console.print(f"\n[green]✓ {n_ok}/{meta['n_total']} scenarios complete[/green]")
        if n_ok != meta["n_total"]:
            console.print("[yellow]Incomplete ensemble — indices need the full A/B/AB matrix. "
                          "Fix the failures, then re-run with --analyze-only.[/yellow]")
            sys.exit(1)

    report = sobol_mod.analyze_sweep(db, sweep_id, metric, bootstrap=bootstrap, seed=12345,
                                     noise_metric=noise_metric)
    if "error" in report:
        console.print(f"[red]{report['error']}[/red]")
        sys.exit(1)
    if report.get("noise_corrected"):
        console.print(f"[dim]Noise-corrected indices (mean inner MC variance "
                      f"{report['noise_var_mean']:.4g}); ST inner-MC bias removed.[/dim]")
    else:
        console.print("[yellow]Noise metric not available — ST estimates will be biased up; "
                      "treat ST CIs as optimistic.[/yellow]")
    _print_sobol(report)
    store.save_finding(db, sweep_id, report)
    console.print("\n[dim]Finding saved. Note: Sobol' indices describe THIS ensemble "
                  "(config input ranges), not universal model behavior.[/dim]")

def _regenerate_design(cfg: dict, sweep: dict) -> list[dict] | None:
    """Rebuild a Morris/Sobol' design from its sweep notes (both are deterministic
    given the input specs and seed). Used for sweeps created before plans were
    stored. Returns None if the sweep type can't be regenerated."""
    try:
        notes = json.loads(sweep.get("notes") or "{}")
    except (TypeError, json.JSONDecodeError):
        return None
    specs = _load_input_specs(cfg)
    if sweep["sweep_type"] == "morris" and "morris" in notes:
        m = notes["morris"]
        scen, _ = morris_mod.morris_design(specs, m["trajectories"], m["levels"], m.get("seed"),
                                           pool_multiplier=m.get("pool_multiplier", 6))
        return scen
    if sweep["sweep_type"] == "sobol" and "sobol" in notes:
        scen, _ = sobol_mod.saltelli_matrices(specs, notes["sobol"].get("requested_n",
                                              notes["sobol"]["n_base"]), notes.get("seed"))
        return scen
    return None


@cli.command()
@click.option("--config", required=True, help="Path to the harness_config.json the sweep was run with")
@click.option("--db",     required=True, help="SQLite samples DB; a bare filename is looked up in db/")
@click.option("--sweep",  "sweep_id", default=None, type=int,
              help="Sweep to resume (default: latest sweep with unfinished scenarios).")
@click.option("--include-failed/--pending-only", default=True, show_default=True,
              help="Also re-run scenarios marked failed.")
@click.option("--dry-run", is_flag=True, help="Show what would be re-run, then exit.")
@click.option("--no-analyze", is_flag=True, help="Don't run the sweep's analysis afterwards.")
@click.option("--bootstrap", default=1000, show_default=True,
              help="Bootstrap resamples for the Morris/Sobol' CIs (match the original command).")
@click.option("--workers", default=None, type=int,
              help="Parallel scenario workers (default: min(16, cpu_count)). 1 = sequential.")
@click.option("--timeout", default=120, show_default=True,
              help="Per-scenario wall-clock limit in seconds.")
def resume(config, db, sweep_id, include_failed, dry_run, no_analyze, bootstrap, workers, timeout):
    """Re-run the unfinished scenarios of an interrupted sweep, keeping their IDs.

    Scenario IDs (= design order) are preserved, so Morris trajectories and the
    Sobol' A/B/AB matrices stay intact. Planned inputs come from scenario_plan;
    Morris/Sobol' sweeps from before plans were stored are rebuilt from their
    seed and checked against already-completed scenarios. Afterwards Morris and
    Sobol' sweeps are analyzed as 'screen'/'sobol' would; for an interrupted
    'run' campaign only the sweep itself is completed (start the next sweeps
    with 'run' again).
    """
    db = _resolve_db(db)
    console.print(BANNER)
    cfg = _load_config(config)
    store.init_db(db)

    if sweep_id is None:
        sweep_id = store.latest_unfinished_sweep(db)
        if sweep_id is None:
            console.print("[green]Nothing to resume: every sweep is complete.[/green]")
            return
    sweep = store.get_sweep(db, sweep_id)
    if sweep is None:
        raise SystemExit(f"No sweep {sweep_id} in {db}")

    rows = store.sweep_scenarios(db, sweep_id)
    todo_status = {"pending", "failed"} if include_failed else {"pending"}
    todo = [r for r in rows if r["status"] in todo_status]
    n_done = sum(r["status"] == "complete" for r in rows)

    # Fill in plans that weren't stored (sweeps from before resume support).
    if any(r["plan"] is None for r in todo):
        design = _regenerate_design(cfg, sweep)
        if design is None:
            raise SystemExit(
                f"Sweep {sweep_id} ({sweep['sweep_type']}) has scenarios without stored inputs "
                "and its design can't be regenerated (only Morris/Sobol' sweeps can).")
        if len(design) != len(rows):
            raise SystemExit(f"Regenerated design has {len(design)} points but the sweep has "
                             f"{len(rows)} scenario rows — wrong --config?")
        # Verify against completed scenarios before trusting it.
        checked = 0
        for pos, r in enumerate(rows):
            if r["status"] == "complete":
                got = store.scenario_inputs(db, r["scenario_id"])
                want = design[pos]
                if set(got) != set(want) or any(abs(got[k] - want[k]) > 1e-9 * max(1.0, abs(want[k]))
                                                for k in want):
                    raise SystemExit(f"Regenerated design does not match completed scenario "
                                     f"{r['scenario_id']} — wrong --config or seed; not resuming.")
                checked += 1
        for pos, r in enumerate(rows):
            if r["plan"] is None:
                r["plan"] = design[pos]
        console.print(f"[dim]Rebuilt {sweep['sweep_type']} design from sweep notes; "
                      f"verified against {checked} completed scenario(s).[/dim]")

    console.print(Panel(
        f"[bold]Resume sweep {sweep_id}[/bold] ({sweep['sweep_type']})\n"
        f"{n_done}/{len(rows)} complete, {len(todo)} to run "
        f"({sum(r['status'] == 'failed' for r in todo)} previously failed)",
        style="blue"))
    for r in todo[:10]:
        if r["last_error"]:
            console.print(f"[dim]  {r['scenario_id']}: last error: {r['last_error'][-200:]}[/dim]")
    if dry_run:
        console.print("[dim]Dry run — nothing executed.[/dim]")
        return

    if todo:
        try:
            runner.run_batch(cfg, [r["plan"] for r in todo], sweep_id, db,
                             workers=_resolve_workers(workers), timeout=timeout,
                             scenario_ids=[r["scenario_id"] for r in todo])
        except runner.DBBusyError as e:
            console.print(f"[red]Not resuming:[/red] {e}")
            sys.exit(1)
    n_ok = store.count_complete(db, sweep_id)
    store.complete_sweep(db, sweep_id, n_ok)
    console.print(f"\n[green]✓ {n_ok}/{len(rows)} scenarios complete[/green]")
    if n_ok != len(rows):
        console.print("[yellow]Still incomplete — fix the failures and resume again.[/yellow]")
        sys.exit(1)
    if no_analyze:
        return

    notes = json.loads(sweep.get("notes") or "{}") if (sweep.get("notes") or "").startswith("{") else {}
    metric = cfg["objective"]["critical_metric"]
    if sweep["sweep_type"] == "morris":
        m = notes["morris"]
        report = morris_mod.analyze_sweep(db, sweep_id, notes.get("metric", metric),
                                          m["trajectories"], m["levels"], m.get("seed"),
                                          pool_multiplier=m.get("pool_multiplier", 6),
                                          bootstrap=bootstrap, input_specs=_load_input_specs(cfg))
        if "error" in report:
            console.print(f"[red]{report['error']}[/red]"); sys.exit(1)
        _print_morris(report)
        store.save_finding(db, sweep_id, report)
    elif sweep["sweep_type"] == "sobol":
        noise_metric = (cfg.get("objective") or {}).get("noise_metric")
        report = sobol_mod.analyze_sweep(db, sweep_id, notes.get("metric", metric),
                                         bootstrap=bootstrap, seed=12345,
                                         noise_metric=noise_metric)
        if "error" in report:
            console.print(f"[red]{report['error']}[/red]"); sys.exit(1)
        _print_sobol(report)
        store.save_finding(db, sweep_id, report)
    else:
        console.print(f"[dim]Sweep {sweep_id} ({sweep['sweep_type']}) is complete. To continue a "
                      "'run' campaign (analysis, AI step and remaining sweeps) use "
                      "'run --resume'.[/dim]")


@cli.command()
@click.option("--config", required=True, help="Path to harness_config.json")
@click.option("--db",     required=True, help="SQLite samples DB; a bare filename is looked up in db/")
def chat(config, db):
    """Open a conversation about current findings with the AI."""
    db = _resolve_db(db)
    if not ai_available():
        console.print("[red]ANTHROPIC_API_KEY not set (or use HARNESS_AI_MODE=manual).[/red]")
        sys.exit(1)

    cfg     = _load_config(config)
    finding = store.load_latest_finding(db) if os.path.exists(db) else None
    console.print(BANNER)
    console.print(f"\n[bold]Chatting about:[/bold] {cfg['project']['name']}\n")

    from core.conversation import _call_claude

    system = build_preamble(cfg, finding) + "\n\n" + (
        "LATEST FINDINGS:\n" + _report_block(finding) if finding else "No runs yet."
    ) + "\n\nAnswer the modeler's questions about these results."
    history = []

    console.print("[dim]Type your question. Enter 'quit' to exit.[/dim]\n")
    while True:
        user_input = Prompt.ask("[bold cyan]You[/bold cyan]")
        if user_input.lower() in ("quit", "exit", "q"):
            break
        history.append({"role": "user", "content": user_input})
        reply = _call_claude(history, system=system)
        history.append({"role": "assistant", "content": reply})
        console.print(Panel(reply, title="[bold cyan]AI[/bold cyan]",
                             border_style="cyan", box=rbox.ROUNDED))


@cli.command()
@click.option("--db",      required=True, help="SQLite samples DB; a bare filename is looked up in db/")
@click.option("--status",  default=None, type=click.Choice(["proposed","testing","confirmed","refuted","contested"]),
              help="Filter by status")
@click.option("--show",    default=None, type=int, help="Show full detail for a finding ID")
@click.option("--digest",  default=None, type=int, metavar="DAYS", help="Show N-day digest and contested items")
@click.option("--add",     nargs=2, default=None, metavar="TITLE CLAIM",
              help="Add a finding manually (quote title and claim); kind from --kind")
@click.option("--kind",    default="manual", show_default=True,
              type=click.Choice(["prim_box","counterfactual","attribution","manual"]))
@click.option("--check",   nargs=3, default=None, metavar="FINDING_ID TYPE STATUS",
              help="Record a check result, e.g. --check 3 ablate pass")
@click.option("--nondecisive", is_flag=True, help="With --check: mark the check informational only")
def findings(db, status, show, digest, add, kind, check, nondecisive):
    """Findings ledger (Tier 0): list, inspect, add, record checks, digest."""
    db = _resolve_db(db)
    store.init_db(db)  # ensures new tables exist (IF NOT EXISTS)

    if add:
        title, claim = add
        fid = findings_mod.add_finding(db, kind=kind, title=title, claim=claim)
        console.print(f"[green]Added finding #{fid}[/green]")
        return

    if check:
        fid_s, ctype, cstatus = check
        cid = findings_mod.add_check(db, int(fid_s), ctype, status=cstatus,
                                     decisive=not nondecisive)
        f = findings_mod.get_finding(db, int(fid_s))
        console.print(f"[green]Recorded check #{cid}[/green] on finding #{fid_s} — status now: [bold]{f['status']}[/bold]")
        return

    if show is not None:
        f = findings_mod.get_finding(db, show)
        if not f:
            console.print(f"[red]Finding #{show} not found.[/red]"); return
        console.print(f"\n[bold]Finding #{f['finding_id']} — {f['title']}[/bold]  [{f['status']}]")
        console.print(f"[dim]kind:[/dim] {f['kind']}   [dim]created:[/dim] {f['created_at'][:19]}   [dim]updated:[/dim] {f['updated_at'][:19]}")
        console.print(f"\n[bold]Claim:[/bold] {f['claim']}")
        for key in ("evidence_json", "provenance_json"):
            if f.get(key):
                console.print(f"\n[bold]{key.replace('_json','')}:[/bold]")
                console.print_json(f[key])
        if f["checks"]:
            t = Table(show_header=True, header_style="bold", box=rbox.SIMPLE)
            t.add_column("ID"); t.add_column("Type"); t.add_column("Decisive"); t.add_column("Status")
            for c in f["checks"]:
                t.add_row(str(c["check_id"]), c["check_type"], "yes" if c["decisive"] else "no", c["status"])
            console.print(t)
        return

    if digest is not None:
        d = findings_mod.digest(db, days=digest)
        console.print(f"\n[bold]Findings digest — last {d['days']}d[/bold]")
        for s, n in sorted(d["counts"].items()):
            console.print(f"  {s:10s} {n}")
        if d["contested"]:
            console.print("\n[yellow]Contested (may need your eyes):[/yellow]")
            for f in d["contested"]:
                console.print(f"  #{f['finding_id']}  {f['title']}")
        else:
            console.print("\n[green]Nothing contested.[/green]")
        return

    rows = findings_mod.list_findings(db, status=status)
    if not rows:
        console.print("[dim]No findings recorded yet.[/dim]")
        return
    t = Table(show_header=True, header_style="bold magenta", box=rbox.SIMPLE)
    t.add_column("ID"); t.add_column("Status"); t.add_column("Kind"); t.add_column("Title"); t.add_column("Updated")
    for f in rows:
        style = {"confirmed": "green", "refuted": "red", "contested": "yellow"}.get(f["status"], "")
        t.add_row(str(f["finding_id"]), f"[{style}]{f['status']}[/{style}]" if style else f["status"],
                  f["kind"], f["title"], f["updated_at"][:19])
    console.print(t)


@cli.command()
@click.option("--db",       required=True, help="SQLite samples DB; a bare filename is looked up in db/")
@click.argument("finding_id", type=int)
@click.option("--type",     "ctype", required=True,
              type=click.Choice(["ablate", "replicate", "counterfactual"]))
@click.option("--box",      default=None, help="PRIM box as JSON, e.g. '{\"26\": [0.1, 1.0]}'. Defaults to finding's evidence_json.box")
@click.option("--ensemble", default=None, help="Path to ensemble .npz (ablate). Default: evidence_json.ensemble")
@click.option("--holdout",  default=None, help="Held-out ensemble .npz (replicate). Fit ensemble from --ensemble/evidence")
@click.option("--drop",     default=None, help="Node to drop (ablate), e.g. 26")
@click.option("--node",     default=None, help="Node to clamp (counterfactual), e.g. 26")
@click.option("--node-lo",  default=-1.0, type=float)
@click.option("--node-hi",  default=1.0, type=float)
@click.option("--net",      default="tools/bayes_sampler/nets/net_local_02.json", show_default=True)
@click.option("--n",        default=2000, show_default=True, help="Scenarios per seed (counterfactual)")
@click.option("--walkers",  default=1000, show_default=True)
@click.option("--seeds",    default="20261217,20261218", show_default=True, help="Comma-separated seeds")
@click.option("--min-delta", default=0.05, show_default=True, help="Ablate: required precision drop (pre-registered 0.05)")
@click.option("--max-drop", default=0.10, show_default=True, help="Replicate: max allowed precision drop on holdout")
@click.option("--min-lift", default=0.05, show_default=True, help="Replicate: min precision lift over base rate on holdout")
def check(db, finding_id, ctype, box, ensemble, holdout, drop, node, node_lo, node_hi,
          net, n, walkers, seeds, min_delta, max_drop, min_lift):
    """Run an automated refutation check against a finding and record the verdict."""
    import json as _json
    from core import checks as checks_mod
    db = _resolve_db(db)
    store.init_db(db)
    f = findings_mod.get_finding(db, finding_id)
    if not f:
        console.print(f"[red]Finding #{finding_id} not found.[/red]"); sys.exit(1)
    evidence = _json.loads(f["evidence_json"]) if f.get("evidence_json") else {}

    if box:
        box_d = _json.loads(box)
    else:
        box_d = evidence.get("box")
    ens = ensemble or evidence.get("ensemble")

    if ctype == "ablate":
        if not box_d:
            console.print("[red]No box: pass --box or set evidence_json.box[/red]"); sys.exit(1)
        if not ens:
            console.print("[red]No ensemble: pass --ensemble or set evidence_json.ensemble[/red]"); sys.exit(1)
        drop_node = drop or (evidence.get("drop"))
        if not drop_node:
            console.print("[red]Which constraint to drop? Pass --drop NODE[/red]"); sys.exit(1)
        detail = checks_mod.ablate_check(box_d, str(drop_node), ens, min_delta=min_delta)
    elif ctype == "replicate":
        if not box_d:
            console.print("[red]No box: pass --box or set evidence_json.box[/red]"); sys.exit(1)
        fit = ens
        hold = holdout or evidence.get("holdout_ensemble")
        if not fit or not hold:
            console.print("[red]Need fit and holdout ensembles (--ensemble/--holdout or evidence_json)[/red]"); sys.exit(1)
        detail = checks_mod.replicate_check(box_d, fit, hold, max_drop=max_drop, min_lift=min_lift)
    else:  # counterfactual
        node_id = str(node or evidence.get("node") or "")
        if not node_id:
            console.print("[red]Pass --node (e.g. --node 26) or set evidence_json.node[/red]"); sys.exit(1)
        seed_list = [int(s) for s in seeds.split(",") if s.strip()]
        detail = checks_mod.counterfactual_check(node_id, node_hi, node_lo, net,
                                                 n=n, walkers=walkers, seeds=tuple(seed_list))

    status = "pass" if detail.get("passed") else "fail"
    cid = findings_mod.add_check(db, finding_id, ctype, status=status,
                                 decisive=True, detail=detail)
    f = findings_mod.get_finding(db, finding_id)
    console.print(f"[bold]Check #{cid} ({ctype}):[/bold] {status.upper()}")
    console.print_json(_json.dumps(detail, indent=2))
    console.print(f"Finding #{finding_id} is now: [bold]{f['status']}[/bold]")


@cli.command()
@click.option("--db",    required=True, help="SQLite samples DB; a bare filename is looked up in db/")
@click.option("--limit", default=20, show_default=True)
@click.option("--order", type=click.Choice(["sp", "resilience", "recent", "id"]), default="sp", show_default=True)
@click.option("--stats", "stats_only", is_flag=True, help="Show summary stats instead of rows")
def criticals(db, limit, order, stats_only):
    """List cataloged critical scenarios (registry), weakest-signal last by --order."""
    from core import registry as registry_mod
    db = _resolve_db(db)
    store.init_db(db)
    if stats_only:
        s = registry_mod.critical_stats(db)
        console.print(f"\n[bold]Critical-scenario registry[/bold]  ({db})")
        console.print(f"  total cataloged : {s['total']}")
        console.print(f"  inside PRIM box : {s['in_box']}")
        console.print(f"  by source       : {s['by_source']}")
        if s['sp_avg'] is not None:
            console.print(f"  SP  min/avg/max : {s['sp_min']:.3f} / {s['sp_avg']:.3f} / {s['sp_max']:.3f}")
            console.print(f"  SP histogram    : {s['sp_histogram']}")
        return
    rows = registry_mod.list_criticals(db, limit=limit, order=order)
    if not rows:
        console.print("[dim]Registry empty — run a sweep (or re-run analyze) to populate it.[/dim]")
        return
    t = Table(show_header=True, header_style="bold magenta", box=rbox.SIMPLE)
    t.add_column("ID"); t.add_column("Res"); t.add_column("SP"); t.add_column("Z"); t.add_column("Box"); t.add_column("Src"); t.add_column("Drivers")
    for r in rows:
        drivers = ",".join(json.loads(r["drivers_json"])) if r.get("drivers_json") else "-"
        t.add_row(str(r["cs_id"]),
                  f"{r['resilience']:.1f}" if r["resilience"] is not None else "?",
                  f"{r['sp']:.3f}" if r["sp"] is not None else "?",
                  f"{r['z_score']:.2f}" if r["z_score"] is not None else "?",
                  "yes" if r["in_box"] else "",
                  r["source"], drivers[:40])
    console.print(t)


@cli.command()
@click.option("--config", required=True, help="Path to harness_config.json")
@click.option("--db",      required=True, help="SQLite samples DB; a bare filename is looked up in db/")
@click.option("--rounds",  default=10, show_default=True, help="Max exploration rounds")
@click.option("--per-round", default=100, show_default=True, help="Scenarios per round")
@click.option("--patience", default=3, show_default=True,
              help="Stop after this many consecutive rounds with no newly-filled archive cell")
@click.option("--max-scenarios", default=2000, show_default=True, help="Hard cap on total scenarios run")
@click.option("--seed",    default=None, type=int, help="Base RNG seed (round r uses seed+r)")
@click.option("--lambda1", default=1.0, show_default=True, help="Severity weight for Z scoring")
@click.option("--lambda2", default=0.0, show_default=True, help="Surprise weight for Z scoring")
@click.option("--no-ai",   is_flag=True, help="No AI proposals; sample globally (LHS) each round")
@click.option("--lhs-every", default=3, show_default=True,
              help="Every Nth round is global LHS regardless of the AI (0 = AI every round; the LHS floor is what sustains coverage)")
@click.option("--boundary", default=None,
              help="JSON object {node: threshold} — sample ONLY in a band around this decision boundary; disables the AI proposer")
@click.option("--boundary-band", default=0.1, show_default=True,
              help="Half-width of the boundary band (per parameter, clipped to range)")
@click.option("--workers", default=None, type=int, help="Parallel scenario workers (default: min(16, cpu_count))")
@click.option("--timeout", default=120, show_default=True, help="Per-scenario wall-clock limit in seconds")
def explore(config, db, rounds, per_round, patience, max_scenarios, seed, lambda1, lambda2, no_ai, lhs_every, boundary, boundary_band, workers, timeout):
    """Open-ended exploration: the agent (or LHS baseline) hunts for criticals that
    fill gaps in the critical-scenario archive, round by round."""
    import json as _json
    from core import registry as registry_mod
    db = _resolve_db(db)
    store.init_db(db)
    cfg = _load_config(config)
    specs = _load_input_specs(cfg)
    workers = _resolve_workers(workers)

    def _archive_blurb():
        st = registry_mod.archive_stats(db)
        filled = st["cells_filled"]
        return st, f"archive: {st['total_with_descriptor']} cataloged criticals in {filled} cells"

    def _cell_universe():
        from core.analyzer import _resolve_groups
        groups = _resolve_groups(cfg, [s["id"] for s in _load_input_specs(cfg)]) or {}
        labels = sorted(groups) or ["g1", "g2", "g3", "g4"]
        bands = ["le10", "10-25", "25-50", "gt50"]
        return [f"sp{d}|{b}|{g}" for d in range(10) for b in bands for g in labels], labels

    def _group_legend():
        from core.analyzer import _resolve_groups
        groups = _resolve_groups(cfg, [s["id"] for s in _load_input_specs(cfg)])
        if not groups:
            return "groups are quartiles of sorted input ids (g1=lowest ids ...)"
        return "; ".join(f"{k} = nodes {v}" for k, v in sorted(groups.items()))

    prior_boxes = []

    def _ai_proposal(round_no, st):
        universe, _ = _cell_universe()
        filled = st["cells"]
        empty = [c for c in universe if c not in filled]
        prompt = (
            f"Exploration round {round_no} of a critical-scenario search.\n"
            f"Group legend: {_group_legend()}\n"
            f"resilience bands: le10 = critically failed, 10-25 = critical, 25-50 = marginal, gt50 = mildly critical. "
            f"sp = scenario potential (surprise vs SME expectation), sp0 = most surprising.\n\n"
            f"FILLED cells ({len(filled)}): {_json.dumps(filled)}\n"
            f"EMPTY cells ({len(empty)}): {_json.dumps(empty)}\n\n"
            f"Previously proposed boxes (DO NOT repeat or trivially re-center these): {_json.dumps(prior_boxes[-6:])}\n\n"
            f"Task: propose ONE parameter box to sample next. Either (a) target specific EMPTY cells you "
            f"judge reachable — name the target cells — or (b) if you believe discovery is saturated, target a "
            f"FILLED cell region whose criticality THRESHOLD is least characterized, to sharpen our understanding "
            f"of where the boundary lies (useful for explainability). "
            f"State which cells you target and why. Respond with ONLY JSON: "
            f"{{\"box\": {{\"<node>\": [lo, hi], ...}}, \"target\": \"<cells or region>\", \"rationale\": \"...\"}} "
            f"omitted nodes stay global. Stay within the declared input ranges."
        )
        try:
            from core.conversation import _call_claude, build_preamble
            reply = _call_claude([{"role": "user", "content": prompt}],
                                 system=build_preamble(cfg, None) + "\n\nYou are steering an open-ended exploration of a critical-scenario archive. Prioritize coverage of unseen failure modes over refining known ones.")
            text = reply.strip()
            if text.startswith("```"):
                text = text.strip("`").split("\n", 1)[1].rsplit("```", 1)[0]
            data = _json.loads(text)
            box = data.get("box") or None
            return box, data.get("rationale", ""), reply
        except Exception as e:
            return None, f"AI proposal failed ({e}); falling back to global LHS", str(e)

    boundary_spec = None
    if boundary:
        try:
            boundary_spec = {str(k): float(v) for k, v in json.loads(boundary).items()}
        except Exception as e:
            console.print(f"[red]--boundary must be JSON like {{\"33\": 0.63, \"34\": 0.61}} ({e})[/red]")
            sys.exit(1)
        no_ai = True
        console.print(f"[yellow]Boundary mode:[/yellow] sampling band +/-{boundary_band} around {boundary_spec} (AI disabled)\n")

    console.print(f"\n[bold]Open-ended exploration[/bold] — {rounds} rounds x {per_round} scenarios, patience {patience}, cap {max_scenarios}\n")
    before = registry_mod.archive_stats(db)["cells_filled"]
    total_run, dry = 0, 0
    for r in range(1, rounds + 1):
        st, blurb = _archive_blurb()
        if boundary_spec is not None:
            rseed = (seed + r) if seed is not None else None
            scenarios = planner.boundary_sweep(specs, boundary_spec, boundary_band, per_round, seed=rseed)
            mode = f"boundary +/-{boundary_band} @ {boundary_spec}"
            box = None
            rationale = "boundary sampling"
        elif no_ai or (lhs_every and r % lhs_every == 0):
            box, rationale = None, ("LHS baseline (no AI)" if no_ai else f"LHS floor round (every {lhs_every})")
        else:
            box, rationale, raw = _ai_proposal(r, st)
            prior_boxes.append(box or {})
            store.save_ai_output(db, None, "explore_proposal", f"round {r}: {raw}")
        rseed = (seed + r) if seed is not None else None
        if boundary_spec is not None:
            pass  # scenarios already built
        elif box:
            scenarios = planner.targeted_sweep(specs, box, per_round, seed=rseed)
            mode = f"box {list(box)[:6]}{'...' if len(box) > 6 else ''}"
        else:
            scenarios = planner.lhs_sweep(specs, per_round, seed=rseed)
            mode = "global LHS"

        sweep_type = "boundary" if boundary_spec is not None else "explore"
        sweep_id = store.create_sweep(db, sweep_type, per_round, f"explore round {r}: {mode}")
        n_ok = runner.run_batch(cfg, scenarios, sweep_id, db, workers=workers, timeout=timeout)
        rep = analyzer.analyze(sweep_id, db, cfg, lambda1=lambda1, lambda2=lambda2,
                               emit_finding=False, min_support=min(30, per_round))
        if isinstance(rep, dict) and "error" in rep:
            console.print(f"  [yellow]round {r}: analyze skipped: {rep['error']}[/yellow]")
            rep = {}
        total_run += n_ok
        after = registry_mod.archive_stats(db)["cells_filled"]
        new_cells = after - before
        if new_cells > 0:
            dry = 0
        else:
            dry += 1
        crit = rep.get("n_critical", 0) if isinstance(rep, dict) else 0
        console.print(f"[cyan]round {r}[/cyan]  {mode}  -> {n_ok} runs, {crit} criticals, "
                      f"+{new_cells} new cells (total {after})  | {rationale[:80]}")
        before = after
        if total_run >= max_scenarios:
            console.print("[yellow]scenario cap reached[/yellow]"); break
        if dry >= patience:
            console.print(f"[yellow]no new cells for {patience} rounds — archive saturated (or proposals stuck). Stopping.[/yellow]"); break

    final = registry_mod.archive_stats(db)
    console.print(f"\n[bold]Explore complete.[/bold] Scenarios run: {total_run}. "
                  f"Archive cells filled: {final['cells_filled']} ({final['total_with_descriptor']} criticals cataloged).")


@cli.command()
@click.option("--config", required=True, help="Path to harness_config.json")
@click.option("--notes", "notes_file", type=click.Path(exists=True), default=None,
              help="Extra context file (e.g. campaign notes) to seed the model brief")
@click.option("--check", "check_only", is_flag=True,
              help="Report SME field status and provenance, then exit (no AI, no prompts)")
@click.option("--brief", "brief_only", is_flag=True,
              help="Print the model brief and exit (no AI, no prompts)")
@click.option("--no-estimates", is_flag=True,
              help="Ask the questions without AI-proposed answers")
@click.option("--replay", type=click.Path(exists=True), default=None,
              help="Replay a scripted transcript (JSON list of {role: human|ai, response})")
@click.option("--profile", "profile_path", default=None,
              help="Sidecar output path (default: <config> with .sme_profile.json suffix)")
@click.option("--no-backup", is_flag=True, help="Do not back up the config before writing")
def sme(config, notes_file, check_only, brief_only, no_estimates, replay, profile_path, no_backup):
    """Structured SME interview: brief -> estimates -> your answers -> refined -> sidecar."""
    from core import sme_interview
    sys.exit(sme_interview.run_sme_interview(
        config, notes_file=notes_file, check=check_only, brief_only=brief_only,
        no_estimates=no_estimates, replay=replay, profile_path=profile_path,
        backup=not no_backup))


@cli.command()
@click.option("--output", default="harness_config.json",
              help="Output path for generated config")
def new(output):
    """Start onboarding conversation to generate a new harness_config.json."""
    if not ai_available():
        console.print("[red]ANTHROPIC_API_KEY required for onboarding (or HARNESS_AI_MODE=manual).[/red]")
        console.print("Copy and edit tools/bayes_sampler/harness_config.json as a template.")
        sys.exit(1)

    console.print(BANNER)
    console.print("\n[bold cyan]New project onboarding[/bold cyan]\n")

    session = OnboardingSession()
    console.print(Panel(session.start(), title="AI", border_style="cyan",
                         box=rbox.ROUNDED))

    while True:
        user_input = Prompt.ask("[bold cyan]You[/bold cyan]")
        reply, cfg = session.respond(user_input)
        console.print(Panel(reply, title="AI", border_style="cyan", box=rbox.ROUNDED))
        if cfg:
            console.print("\n[green]Config generated:[/green]")
            console.print_json(json.dumps(cfg, indent=2))
            if Confirm.ask(f"Save to {output}?", default=True):
                with open(output, "w") as f:
                    json.dump(cfg, f, indent=2)
                console.print(f"[green]✓ Saved to {output}[/green]")
            break




@cli.command()
@click.option("--config", required=True, help="Path to harness_config.json")
@click.option("--db",     required=True, help="SQLite samples DB; a bare filename is looked up in db/")
@click.option("--lhs-only", is_flag=True,
              help="Fit on the first LHS sweep only (unbiased; default uses all sweeps, where targeted follow-ups oversample criticals)")
@click.option("--figure", default=None, type=click.Path(dir_okay=False, writable=True),
              help="Write a PNG figure of the fitted boundary to this path (needs matplotlib)")
@click.option("--model", type=click.Choice(["hist_gb", "rf"]),
              default="hist_gb", show_default=True,
              help="Classifier for the boundary: gradient boosting (default) or forests")
@click.option("--no-save", is_flag=True, help="Do not persist the fit to the boundary_models table")
def boundary(config, db, lhs_only, figure, no_save, model):
    """Fit and report the critical/non-critical decision boundary.

    Fits class-weighted random forests (importance + honest stratified-CV
    metrics) and a logistic boundary with pairwise interactions on the dominant
    inputs, against the same frozen tau the rest of the harness uses. Stored in
    the DB (boundary_models) unless --no-save.
    """
    db = _resolve_db(db)
    console.print(BANNER)
    cfg = _load_config(config)
    if not os.path.exists(db):
        console.print("[red]DB not found.[/red] Run 'harness.py run' first.")
        sys.exit(1)
    store.init_db(db)
    try:
        result = boundary_mod.analyze_boundary(db, cfg, lhs_only=lhs_only, save=not no_save, model=model)
    except boundary_mod.BoundaryError as e:
        console.print(f"[yellow]boundary:[/yellow] {e}")
        sys.exit(1)
    console.print(boundary_mod.boundary_for_humans(result))
    if not no_save:
        console.print(f"\n[dim]stored in boundary_models (row {result.get('boundary_id')})[/dim]")
    if figure:
        try:
            boundary_mod.render_figure(db, cfg, figure, lhs_only=lhs_only, model=model)
            console.print(f"[green]figure[/green] → {figure}")
        except boundary_mod.BoundaryError as e:
            console.print(f"[yellow]figure skipped:[/yellow] {e}")


@cli.command("layer-atlas")
@click.option("--config", required=True, help="Path to harness_config.json")
@click.option("--db",     required=True, help="SQLite samples DB; a bare filename is looked up in db/")
@click.option("--lhs-only", is_flag=True, help="Restrict to the first LHS sweep")
@click.option("--figure", default=None, type=click.Path(dir_okay=False, writable=True),
              help="Write the atlas figure to this path (default: <db>.atlas.png next to the DB)")
@click.option("--no-figure", is_flag=True, help="Skip figure generation")
@click.option("--band", type=(float, float), default=(0.35, 0.65), show_default=True,
              help="Uncertainty band on P(critical) defining each conditioned zone")
@click.option("--no-save", is_flag=True, help="Do not persist layers to the atlas_layers table")
@click.option("--cumulative/--separate", default=None,
              help="Fit each layer on its own inputs plus all earlier layers' inputs (cumulative) "
                   "or on its own inputs only (separate). Default: boundary_atlas.cumulative, else separate")
def layer_atlas(config, db, lhs_only, figure, no_figure, band, no_save, cumulative):
    """Sequential layer-conditioned boundary atlas.

    Fits one boundary per layer, each inside the "uncertain" zone left by the
    previous layers (OOF band on P(critical)), and prints a per-layer report.
    Layers come from boundary_atlas.layers in the config, or from topological
    depth strata of the network (sinks first) when not configured.
    """
    db = _resolve_db(db)
    console.print(BANNER)
    cfg = _load_config(config)
    if not os.path.exists(db):
        console.print("[red]DB not found.[/red] Run 'harness.py run' first.")
        sys.exit(1)
    store.init_db(db)
    if figure is None and not no_figure:
        figure = os.path.splitext(db)[0] + ".atlas.png"
    try:
        result = atlas_mod.run_atlas(db, cfg, lhs_only=lhs_only, band=band,
                                     save=not no_save, figure_path=(None if no_figure else figure),
                                     cumulative=cumulative)
    except atlas_mod.AtlasError as e:
        console.print(f"[yellow]layer-atlas:[/yellow] {e}")
        sys.exit(1)
    console.print(atlas_mod.atlas_for_humans(result))
    if not no_save:
        console.print(f"\n[dim]stored {len(result['layers'])} layer rows in atlas_layers (run {result.get('run_id')})[/dim]")
    if result.get("figure"):
        console.print(f"[green]figure[/green] -> {result['figure']}")


@cli.command("atlas-resample")
@click.option("--config", required=True, help="Path to harness_config.json")
@click.option("--db",     required=True, help="SQLite samples DB; a bare filename is looked up in db/")
@click.option("--n",      default=200, show_default=True, type=int, help="Number of scenarios to generate")
@click.option("--lhs-only/--all-sweeps", default=True, show_default=True,
              help="Fit the atlas on the first LHS sweep only (unbiased baseline), or on all sweeps")
@click.option("--cumulative/--separate", default=None,
              help="Override boundary_atlas.cumulative. Default: config value, else separate")
@click.option("--target", default="last", show_default=True,
              help="Layer to resample: 'last' (deepest fitted layer), a layer number (1-based), or a layer name")
@click.option("--band", type=(float, float), default=(0.35, 0.65), show_default=True,
              help="Uncertainty band on P(critical) defining the zone to resample")
@click.option("--seed", type=int, default=None, help="RNG seed for scenario generation")
@click.option("--fit-seed", type=int, default=12345, show_default=True, help="Random seed for refitting the atlas (CV splits / model init)")
@click.option("--perturb", default=0.08, show_default=True, type=float,
              help="Anchor jitter as a fraction of each input's range")
@click.option("--max-attempts", default=0, show_default=True, type=int,
              help="Maximum proposal attempts (0 = 250x requested n)")
@click.option("--execute", is_flag=True,
              help="Create a new atlas_targeted sweep and run the scenarios. Default is a dry run only.")
@click.option("--workers", default=None, type=int, help="Parallel scenario workers (default: min(16, cpu_count))")
@click.option("--timeout", default=120, show_default=True, type=int, help="Per-scenario wall-clock limit in seconds")
def atlas_resample(config, db, n, lhs_only, cumulative, target, band, seed, fit_seed, perturb,
                   max_attempts, execute, workers, timeout):
    """Sample finer scenarios from the atlas's residual uncertainty zone.

    This uses the unbiased LHS baseline (by default) to find the nested boundary
    layers and their uncertainty zones, then proposes new scenarios anchored to
    runs that remain uncertain through the selected layer. Treat the result as a
    biased targeted sweep: it fleshes out the finer critical-boundary region
    found by the baseline; it is not a replacement for the unbiased baseline.
    """
    db = _resolve_db(db)
    cfg = _load_config(config)
    if not os.path.exists(db):
        console.print("[red]DB not found.[/red] Run 'harness.py run' first.")
        sys.exit(1)
    store.init_db(db)
    specs = _load_input_specs(cfg)
    try:
        plan = atlas_mod.plan_atlas_resample(
            db, cfg, specs, lhs_only=lhs_only, n=n, band=band, seed=seed,
            cumulative=cumulative, target=target, perturb=perturb,
            max_attempts=max_attempts, fit_seed=fit_seed,
        )
    except atlas_mod.AtlasError as e:
        console.print(f"[yellow]atlas-resample:[/yellow] {e}")
        sys.exit(1)
    console.print(atlas_mod.atlas_resample_for_humans(plan))
    if not execute:
        console.print("\n[dim]Dry run only — no sweep created. Re-run with --execute to write and run an atlas_targeted sweep.[/dim]")
        return

    scenarios = plan["scenarios"]
    if not scenarios:
        console.print("[red]No scenarios survived the uncertainty-zone filter.[/red] Try a wider --band, larger --perturb, or a coarser target layer.")
        sys.exit(1)
    notes = {"atlas_resample": plan["meta"], "config": str(config)}
    sweep_id = store.create_sweep(db, "atlas_targeted", len(scenarios), notes=json.dumps(notes))
    try:
        n_ok = runner.run_batch(cfg, scenarios, sweep_id, db,
                                workers=_resolve_workers(workers), timeout=timeout)
    except runner.DBBusyError as e:
        console.print(f"[red]{e}[/red]")
        sys.exit(1)
    store.complete_sweep(db, sweep_id, n_ok)
    console.print(f"\n[green]✓ atlas-targeted sweep {sweep_id}: {n_ok}/{len(scenarios)} scenarios complete[/green]")


if __name__ == "__main__":
    cli()
