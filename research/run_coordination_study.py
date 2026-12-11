"""Rerun the QubitFlow scheduling study with independent replay."""
from __future__ import annotations

import argparse
import fcntl
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from dataclasses import asdict
from importlib.metadata import version
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import traceback

from qiskit import qasm3

from qubitflow.benchmarks import generate, synthetic
from qubitflow.exact import solve
from qubitflow.experiments import deadline, source_digest
from qubitflow.frontend import read_qasm
from qubitflow.model import Config, Infeasible, dump_json
from qubitflow.simulator import Deadlock, RunTimeout, Simulator
from qubitflow.validator import validate
from large_recovery import file_hash, read_circuit, replay, save, write_schedule
from trace_history import HistorySimulator

ROOT = Path(__file__).resolve().parents[1]
INPUTS = ROOT / "data" / "circuits"
LARGE_WORKLOADS = {"multiplier_n400", "square_root_n60"}

ORIGINAL = {
    "adder_n433": 433, "bv_n280": 280, "cat_n260": 260, "ghz_n127": 127,
    "multiplier_n400": 400, "square_root_n60": 60, "select_n143": 143,
}
MQT = {"graphstate": 120, "qft": 16, "qpeexact": 16, "qaoa": 16, "grover": 6}
HARDWARE = [(layout, banks, f) for layout, counts in [("point", (1, 2)), ("line", (1, 2, 4))]
            for banks in counts for f in (1, 2, 4)]
COMPONENTS = ("reordering", "retention", "placement", "arbitration", "prefetch", "execution_mode")
COMBINED = {"arbitration": "earliest", "matched_search": True, "max_prefetch_per_commit": 1}
ARMS = {"lsqca": ("lsqca", {}), "combined": ("combined", COMBINED)}
ARMS.update({f"combined_no_{key}": ("combined", {**COMBINED, key: False}) for key in COMPONENTS})
ARMS.update({f"joint_d{depth}": ("joint", {**COMBINED, "depth": depth, "beam_width": 4,
                                        "horizon": 8, "candidate_limit": 12}) for depth in (1, 2, 3)})
TINY_ARMS = ("lsqca", "combined", "joint_d1", "joint_d2", "joint_d3", "exact")


def prepare(spec, root, compile_inputs):
    name, width, family = spec
    if name == "select_n143":
        return {"status": "input_unavailable", "error": "Original LSQCA gate stream unavailable"}
    if compile_inputs:
        return compile_input(spec, root)
    return json.loads((INPUTS / f"{name}.metadata.json").read_text())


def compile_input(spec, root):
    name, width, family = spec
    dest = root / "circuits" / f"{name}.json.gz"
    record = root / "circuits" / f"{name}.metadata.json"
    if dest.exists() and record.exists():
        return json.loads(record.read_text())
    start = time.perf_counter()
    row = {"workload": name, "logical_qubits": width, "input_family": family}
    try:
        if family == "lsqca":
            source = INPUTS / f"{name}.qasm"
            row["input_sha256"] = file_hash(source)
            circuit, compiled = read_qasm(source, source_order=True)
            del compiled
            circuit.metadata["source"] = f"circuits/{source.name}"
        elif family == "mqt":
            circuit, compiled = generate(name, width)
            source = root / "circuits" / f"{name}.clifford-t.qasm"
            source.write_text(qasm3.dumps(compiled))
            row["compiled_qasm_sha256"] = file_hash(source)
            del compiled
        else:
            circuit = synthetic(name.removeprefix("synthetic_"))
        if width != circuit.nqubits:
            raise ValueError(f"Expected {width} qubits, got {circuit.nqubits}")
        dump_json(dest, circuit.to_dict())
        row.update(status="ready", stats=circuit.stats(), metadata=circuit.metadata,
                   compilation_wall_seconds=time.perf_counter() - start)
        save(record, row)
    except Exception as exc:
        row.update(status="input_failed", error=f"{type(exc).__name__}: {exc}",
                   traceback=traceback.format_exc(limit=8))
    return row


def plan_cases():
    inputs = [(name, width, "lsqca") for name, width in ORIGINAL.items()]
    inputs += [(name, width, "mqt") for name, width in MQT.items()]
    inputs += [("synthetic_tiny", 2, "tiny"), ("synthetic_reuse", 4, "tiny")]
    return inputs


def cases_for(spec, large_hours):
    name, width, family = spec
    for layout, banks, factories in HARDWARE:
        for arm in (TINY_ARMS if family == "tiny" else ARMS):
            yield {
                "run_id": f"{name}-{layout}{banks}-f{factories}-{arm}",
                "workload": name, "logical_qubits": width, "input_family": family,
                "arm": arm, "layout": layout, "banks": banks, "factories": factories,
                "timeout_seconds": large_hours * 3600 if name in LARGE_WORKLOADS else 3600,
            }


def read_report(root, matrix):
    counts = {}
    path = root / "raw-experimental-data.jsonl"
    pending = path.with_suffix(".tmp")
    with pending.open("w") as stream:
        for row in matrix:
            completed = root / "results" / (row["run_id"] + ".json")
            data = json.loads(completed.read_text()) if completed.exists() else {**row, "status": "pending"}
            counts[data["status"]] = counts.get(data["status"], 0) + 1
            stream.write(json.dumps(data, sort_keys=True) + "\n")
    pending.replace(path)
    return counts


def run_case(root, row, scratch, input_dir, save_schedules):
    import resource

    name, arm = row["workload"], row["arm"]
    run_id = row["run_id"]
    start = time.perf_counter()
    started_at = time.time()
    cpu_start = time.process_time()
    compiler = json.loads((input_dir / f"{name}.metadata.json").read_text())
    row.update(compiler.get("stats", {}))
    row.update({key: compiler[key] for key in ("input_sha256", "compiled_qasm_sha256") if key in compiler})
    cfg = Config(layout=row["layout"], banks=row["banks"], factories=row["factories"],
                 spare=0, placement="sequential")
    row.update(config=asdict(cfg), started_unix=started_at)
    rss_scale = 1024 if sys.platform == "darwin" else 1
    prog = root / "progress" / f"{run_id}.json"
    sim = None

    def status(phase):
        progress = {"phase": phase, "wall_seconds": time.perf_counter() - start,
                    "cpu_seconds": time.process_time() - cpu_start}
        if sim is not None:
            progress.update(gates_completed=len(sim.done), partial_beats=sim.now,
                            candidates_evaluated=sim.candidates_evaluated)
        save(prog, {**row, **progress})

    try:
        status("loading")
        circuit = read_circuit(input_dir / f"{name}.json.gz")
        large = len(circuit.gates) > 100_000
        row["circuit_hash"] = circuit.digest
        status("scheduling")
        if arm == "exact":
            certificate = solve(circuit, cfg, timeout=120, max_states=50000)
            schedule = certificate.pop("schedule")
            row["certificate"] = certificate
        else:
            policy, options = ARMS[arm]
            row.update(policy=policy, policy_options=options)
            sim = (HistorySimulator(circuit, cfg, scratch, policy=policy, options=options)
                   if large else Simulator(circuit, cfg, policy, options))
            # The watchdog also covers time spent inside a single rollout.
            remaining = time.perf_counter() + 10
            with deadline(row["timeout_seconds"]):
                while len(sim.done) != len(circuit.gates) or sim.active or sim.writebacks:
                    sim.step()
                    if time.perf_counter() >= remaining:
                        status("scheduling")
                        remaining = time.perf_counter() + 10
            schedule = sim.result()
        status("replaying")
        validation = (replay if large else validate)(schedule)
        row.update(validation=validation, metrics=schedule["metrics"])
        if save_schedules:
            status("writing")
            schedule["validation"] = validation
            trace = Path("schedules") / f"{run_id}.json.gz"
            write_schedule(root / trace, schedule)
            row["schedule"] = str(trace)
        row["status"] = "completed"
    except (RunTimeout, Deadlock, Infeasible) as exc:
        row.update(status={RunTimeout: "timeout", Deadlock: "deadlock", Infeasible: "infeasible"}[type(exc)],
                   error=str(exc))
    except Exception as exc:
        row.update(status="failed", error=f"{type(exc).__name__}: {exc}",
                   traceback=traceback.format_exc(limit=10))
    if sim is not None and row["status"] != "completed":
        row.update(gates_completed=len(sim.done), partial_beats=sim.now,
                   candidates_evaluated=sim.candidates_evaluated)
    row.update(total_wall_seconds=time.perf_counter() - start, total_cpu_seconds=time.process_time() - cpu_start,
               process_max_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // rss_scale)
    save(root / "results" / f"{run_id}.json", row)
    return run_id, row["status"]


def select_cases(suite, run_ids, large_hours):
    matrix = [row for spec in plan_cases() for row in cases_for(spec, large_hours)]
    if run_ids:
        unknown = set(run_ids) - {row["run_id"] for row in matrix}
        if unknown:
            raise ValueError("Unknown run IDs: " + ", ".join(sorted(unknown)))
        return [row for row in matrix if row["run_id"] in run_ids]
    if suite == "archive":
        return matrix
    if suite == "paper":
        return [row for row in matrix if row["input_family"] != "tiny"
                and row["workload"] != "select_n143" and row["banks"] != 4]
    return [row for row in matrix if row["workload"] in {"synthetic_reuse", "synthetic_tiny"}
            and (row["layout"], row["banks"], row["factories"]) == ("line", 2, 4)]


def run_study(root, matrix, args, workers):
    input_dir = root / "circuits" if args.compile_inputs else INPUTS
    for subdir in ("progress", "results"):
        (root / subdir).mkdir(exist_ok=True)
    if args.compile_inputs:
        input_dir.mkdir(exist_ok=True)
    if args.save_schedules:
        (root / "schedules").mkdir(exist_ok=True)

    manifest = {
        "source_digest": source_digest(), "runner_sha256": file_hash(Path(__file__)),
        "history_adapter_sha256": file_hash(Path(__file__).with_name("trace_history.py")),
        "large_recovery_sha256": file_hash(Path(__file__).with_name("large_recovery.py")),
        "input_checksums_sha256": file_hash(ROOT / "data/SHA256SUMS"),
        "python": sys.version,
        "software": {name: version(name) for name in ("qiskit", "mqt.bench", "pygridsynth")},
        "compile_inputs": args.compile_inputs, "save_schedules": args.save_schedules,
        "arms": ARMS, "matrix": matrix,
    }
    manifest_file = root / "matrix.json"
    if manifest_file.exists():
        current = json.loads(json.dumps(manifest))
        if json.loads(manifest_file.read_text()) != current:
            raise ValueError("Run manifest differs. Resume with the original selection and options, or use a new output directory.")
    else:
        save(manifest_file, manifest)

    with (root / "launches.jsonl").open("a") as stream:
        stream.write(json.dumps({"workers": workers, "large_workers": args.large_workers,
                                 "started_unix": time.time()}) + "\n")

    pending = [row for row in matrix if not (root / "results" / f"{row['run_id']}.json").exists()]
    pending_names = {row["workload"] for row in pending}
    with ProcessPoolExecutor(max_workers=workers, max_tasks_per_child=1) as pool:
        preparations = {pool.submit(prepare, spec, root, args.compile_inputs): spec
                        for spec in plan_cases() if spec[0] in pending_names}
        ready = set()
        for future, spec in preparations.items():
            prepared = future.result()
            print("INPUT", spec[0], prepared["status"], flush=True)
            if prepared["status"] == "ready":
                ready.add(spec[0])
            else:
                for row in pending:
                    if row["workload"] == spec[0]:
                        save(root / "results" / f"{row['run_id']}.json", {**row, **prepared})
        queued = [row for row in pending if row["workload"] in ready]
        # Interleave large instances with small ones while bounding memory pressure.
        queued.sort(key=lambda row: (
            (row["layout"], row["banks"], row["factories"]) != ("line", 2, 4),
            row["arm"] not in {"lsqca", "combined", "joint_d1", "joint_d2", "joint_d3"},
        ))
        active = {}
        last_report = 0.0
        while queued or active:
            running_large = sum(active.values())
            for row in queued[:]:
                if len(active) == workers:
                    break
                is_large = row["workload"] in LARGE_WORKLOADS
                if is_large and running_large >= args.large_workers:
                    continue
                queued.remove(row)
                active[pool.submit(run_case, root, row, args.scratch, input_dir, args.save_schedules)] = is_large
                running_large += is_large
            done, _ = wait(active, timeout=10, return_when=FIRST_COMPLETED)
            for future in done:
                del active[future]
                print(*future.result(), flush=True)
            if time.monotonic() - last_report >= 45:
                print("REPORT", read_report(root, matrix), "active", len(active), flush=True)
                last_report = time.monotonic()
    print("FINAL", read_report(root, matrix), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="dedicated output directory, reusable for resume")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--suite", choices=("smoke", "paper", "archive"), default="smoke")
    selection.add_argument("--run-id", action="append", help="select one archived run ID; repeat to select more")
    parser.add_argument("--workers", type=int, help="default: up to four available CPUs")
    parser.add_argument("--large-workers", type=int, default=1)
    parser.add_argument("--large-hours", type=float, default=6)
    parser.add_argument("--scratch", type=Path, default=Path(tempfile.gettempdir()))
    parser.add_argument("--compile-inputs", action="store_true", help="recompile archived QASM and regenerate MQT inputs")
    parser.add_argument("--save-schedules", action="store_true", help="write replayable traces (full study: about 50 GB)")
    args = parser.parse_args()
    workers = min(4, os.cpu_count() or 1) if args.workers is None else args.workers
    if min(workers, args.large_workers) < 1 or not 0 < args.large_hours < float("inf"):
        parser.error("worker counts and large-hours must be positive and finite")
    try:
        matrix = select_cases(args.suite, args.run_id, args.large_hours)
    except ValueError as error:
        parser.error(str(error))
    root = args.root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    args.scratch = args.scratch.resolve()
    args.scratch.mkdir(parents=True, exist_ok=True)
    with (root / ".run.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.error(f"Another study process is using {root}")
        run_study(root, matrix, args, workers)


if __name__ == "__main__":
    main()
