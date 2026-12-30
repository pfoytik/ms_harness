"""
Batch runner — executes scenarios via the tool adapter's run_model.sh.

Parallelism: scenarios are independent subprocesses, so with workers > 1 a
ThreadPoolExecutor fans them out (threads are enough — the work is process
spawns, not Python CPU). Scenario rows are pre-created in the main thread in
design order (so scenario_id order == design order, which the Sobol/Morris
analyzers rely on); simulations and tool I/O happen in workers; results are
written back to SQLite from the main thread as futures complete.
"""

import fcntl
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn, TimeElapsedColumn

from .store import create_scenarios, mark_scenario_failed, write_scenario_result


def _load_adapter(adapter_name: str):
    """Dynamically load input_processor and output_processor for a named adapter."""
    tools_dir = Path(__file__).parent.parent / "tools" / adapter_name
    mods = {}
    for name in ("input_processor", "output_processor"):
        spec = importlib.util.spec_from_file_location(name, tools_dir / f"{name}.py")
        mod  = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mods[name] = mod
    return mods["input_processor"], mods["output_processor"]


class DBBusyError(RuntimeError):
    pass


def _lock_db(db_path: str):
    """Exclusive advisory lock (<db>.lock) held while scenarios run, so a
    'resume' can't re-run scenarios another live process is still running."""
    f = open(f"{db_path}.lock", "a+")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.close()
        raise DBBusyError(f"another harness process is running scenarios on {db_path} "
                          f"(lock {db_path}.lock is held); wait for it or stop it first")
    f.seek(0); f.truncate(); f.write(f"{os.getpid()}\n"); f.flush()
    return f


def run_batch(config: dict, scenarios: list[dict], sweep_id: int, db_path: str,
              workers: int = 1, timeout: int = 120, keep_workdirs: bool = False,
              scenario_ids: list[int] | None = None) -> int:
    """
    Execute a batch of scenarios against the M&S tool.

    workers: concurrent simulations (1 = sequential, old behaviour).
    timeout: per-scenario wall-clock limit in seconds.
    keep_workdirs: debugging aid — keep per-scenario temp dirs instead of deleting.
    scenario_ids: re-run existing scenario rows (resume) instead of creating new
                  ones; must align 1:1 with `scenarios`.

    Returns number of successfully completed scenarios.
    """
    adapter_name   = config["tool"]["adapter"]

    workers = max(1, int(workers))
    lock = _lock_db(db_path)  # released when this function returns or the process dies

    # Pre-create scenario rows in design order (analysis reconstructs the
    # design from ORDER BY scenario_id). Planned inputs are stored with each
    # row so an interrupted sweep can be resumed ('harness.py resume').
    if scenario_ids is None:
        scenario_ids = create_scenarios(db_path, sweep_id, scenarios)
    elif len(scenario_ids) != len(scenarios):
        raise ValueError("scenario_ids must align 1:1 with scenarios")

    try:
        return _execute_scenarios(config, scenarios, scenario_ids, db_path,
                                  workers=workers, timeout=timeout,
                                  keep_workdirs=keep_workdirs)
    finally:
        lock.close()


def execute_scenarios(config: dict, scenarios: list[dict], scenario_ids: list[int],
                      db_path: str, workers: int = 1, timeout: int = 120,
                      keep_workdirs: bool = False) -> int:
    """Execute pre-created scenario rows. Caller owns any DB-wide lock."""
    return _execute_scenarios(config, scenarios, scenario_ids, db_path,
                              workers=workers, timeout=timeout, keep_workdirs=keep_workdirs)


def _execute_scenarios(config: dict, scenarios: list[dict], scenario_ids: list[int],
                       db_path: str, workers: int, timeout: int,
                       keep_workdirs: bool) -> int:
    adapter_name   = config["tool"]["adapter"]
    adapter_config = config["tool"]["adapter_config"]
    sampler_path   = adapter_config.get("sampler_path", "")  # "" = adapter default
    n_samples      = adapter_config.get("n_samples_per_run", 1000)

    tools_dir  = Path(__file__).parent.parent / "tools" / adapter_name
    runner_sh  = str(tools_dir / "run_model.sh")

    input_proc, output_proc = _load_adapter(adapter_name)

    if len(scenario_ids) != len(scenarios):
        raise ValueError("scenario_ids must align 1:1 with scenarios")

    def run_one(i: int):
        scenario, scenario_id = scenarios[i], scenario_ids[i]
        workdir = tempfile.mkdtemp(prefix=f"harness_run_{scenario_id}_")
        input_path = None
        try:
            input_path = input_proc.process(scenario, adapter_config)
            result = subprocess.run(
                ["bash", runner_sh, input_path, str(scenario_id),
                 workdir, sampler_path, str(n_samples)],
                capture_output=True, text=True, timeout=timeout,
            )
            if result.returncode != 0:
                raise RuntimeError(result.stderr.strip() or f"exit code {result.returncode}")
            outputs = output_proc.process(workdir, str(scenario_id))
            return (i, scenario_id, scenario, outputs, None, workdir)
        except Exception as exc:
            return (i, scenario_id, scenario, None, str(exc), workdir)
        finally:
            if input_path and os.path.exists(input_path):
                os.unlink(input_path)

    n_ok = 0
    failures: list[tuple[int, str]] = []
    with Progress(
        SpinnerColumn(),
        TextColumn("[bold cyan]{task.description}"),
        BarColumn(),
        TextColumn("[progress.percentage]{task.percentage:>3.0f}%"),
        TextColumn("{task.completed}/{task.total}"),
        TimeElapsedColumn(),
    ) as progress:
        task = progress.add_task(f"Running scenarios (workers={workers})", total=len(scenarios))

        def handle(res):
            nonlocal n_ok
            i, scenario_id, scenario, outputs, err, workdir = res
            if outputs is not None:
                write_scenario_result(db_path, scenario_id, scenario, outputs)
                n_ok += 1
            else:
                failures.append((scenario_id, err))
                mark_scenario_failed(db_path, scenario_id, err)
                progress.console.print(f"[yellow]  scenario {scenario_id} failed: {err}[/yellow]")
            if not keep_workdirs:
                shutil.rmtree(workdir, ignore_errors=True)
            progress.advance(task)

        if workers == 1:
            for i in range(len(scenarios)):
                handle(run_one(i))
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(run_one, i) for i in range(len(scenarios))]
                for fut in as_completed(futures):
                    handle(fut.result())

    if failures:
        sys.stderr.write(f"\n{len(failures)} scenario(s) failed: "
                         + ", ".join(str(sid) for sid, _ in failures[:10])
                         + (" ..." if len(failures) > 10 else "") + "\n")
    return n_ok


def smoke_test(config: dict) -> dict:
    """
    Run one scenario at nominal input values to verify the adapter works.
    Returns {"ok": bool, "resilience": float, "error": str}.
    """
    adapter_name   = config["tool"]["adapter"]
    adapter_config = config["tool"]["adapter_config"]
    sampler_path   = adapter_config.get("sampler_path", "")  # "" = adapter default
    n_samples      = adapter_config.get("n_samples_per_run", 1000)

    tools_dir  = Path(__file__).parent.parent / "tools" / adapter_name
    runner_sh  = str(tools_dir / "run_model.sh")
    input_proc, output_proc = _load_adapter(adapter_name)

    input_specs = input_proc.discover_inputs(adapter_config)
    nominal     = {s["id"]: s["nominal"] for s in input_specs}

    # Slow simulators: a passed nominal smoke run can be recorded in a JSON file
    # (adapter_config.smoke_cache) so later commands don't repeat it serially.
    cache = adapter_config.get("smoke_cache")
    if cache and os.path.exists(cache):
        import json
        with open(cache) as f:
            cached = json.load(f)
        if cached.get("ok"):
            os.unlink(input_proc.process(nominal, adapter_config))  # still checks the adapter builds a spec
            return {"ok": True, "outputs": cached.get("outputs"),
                    "n_inputs": len(input_specs), "cached": cache}

    with tempfile.TemporaryDirectory(prefix="harness_smoke_") as output_dir:
        input_path = None
        try:
            input_path = input_proc.process(nominal, adapter_config)
            result = subprocess.run(
                ["bash", runner_sh, input_path, "smoke", output_dir,
                 sampler_path, str(n_samples)],
                capture_output=True, text=True,
                timeout=int(adapter_config.get("smoke_timeout_s", 600)),
            )
            if result.returncode != 0:
                return {"ok": False, "error": result.stderr.strip()}

            outputs = output_proc.process(output_dir, "smoke")
            metric  = list(outputs.values())[0]
            return {"ok": True, "outputs": outputs, "n_inputs": len(input_specs)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        finally:
            if input_path and os.path.exists(input_path):
                os.unlink(input_path)
