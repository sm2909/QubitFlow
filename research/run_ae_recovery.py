"""Recover the three registered MQT AE inputs outside the frozen sweep.

Example on Linux: PYTHONPATH=src .venv/bin/python -u research/run_ae_recovery.py 4 8
Each width compiles once, then each layout/policy runs in its own OS process.
"""
import argparse
from contextlib import ExitStack, nullcontext
import csv
from dataclasses import asdict
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import resource
import shutil
import subprocess
import sys
import time
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))
from qubitflow import experiments
from qubitflow.model import dump_json
from ae_recovery import generate_ae

GIB = 1024**3
HEADROOM = 12 * GIB
OUT = PROJECT / "artifacts" / "ae_recovery"
STUDY = PROJECT / "artifacts" / "research"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def save(path, data):
    temporary = path.with_name(path.name + ".tmp")
    dump_json(temporary, data)
    temporary.replace(path)


def now():
    return datetime.now(timezone.utc).isoformat()


def prepare(folder, width):
    from qiskit import qasm3
    name = f"ae_{width}_s0"
    cache = folder / "circuits"
    cache.mkdir(exist_ok=True)
    circuit, compiled = generate_ae("ae", width, source_qasm_path=folder / "source-ae.qasm")
    qasm = cache / (name + ".qasm")
    with qasm.open("w") as dest:
        qasm3.dump(compiled, dest)
    del compiled
    if digest(qasm) != circuit.metadata["compiled_qasm_sha256"]:
        raise RuntimeError("Compiled QASM checksum mismatch")
    if digest(folder / "source-ae.qasm") != circuit.metadata["source_qasm_sha256"]:
        raise RuntimeError("Source QASM checksum mismatch")
    path = cache / (name + ".json")
    temporary = path.with_suffix(".tmp")
    with temporary.open("w") as dest:
        dest.write('{"gates":[')
        for index, gate in enumerate(circuit.gates):
            if index:
                dest.write(",")
            json.dump(asdict(gate), dest, separators=(",", ":"))
        dest.write('],"metadata":')
        json.dump(circuit.metadata, dest)
        dest.write(',"name":')
        json.dump(circuit.name, dest)
        dest.write(',"nqubits":' + str(circuit.nqubits) + '}\n')
    temporary.replace(path)
    src = PROJECT / "src/qubitflow"
    path.with_suffix(".signature").write_text(
        hashlib.sha256((src / "frontend.py").read_bytes() + (src / "benchmarks.py").read_bytes()).hexdigest()
    )
    save(folder / "compiled.json", {"gate_count": len(circuit.gates), "width": width,
         "cache_sha256": digest(path), "metadata": circuit.metadata})
    return {"status": "completed", "gate_count": len(circuit.gates)}


def run_policy(folder, width, layout, policy, timeout):
    batch = folder / layout / policy
    batch.mkdir(parents=True, exist_ok=True)
    link = batch / "circuits"
    if not link.exists():
        link.symlink_to(Path("..", "..", "circuits"), target_is_directory=True)
    spec = {"family": "ae", "size": width, "seed": 0}
    options = {}
    with ExitStack() as stack:
        stack.enter_context(patch.object(experiments, "specs", return_value=[spec]))
        # Refuse accidental recompilation through an incompatible source exporter.
        stack.enter_context(patch.object(experiments, "generate", side_effect=RuntimeError("Missing prepared AE cache")))
        if width == 16:
            from large_recovery import CompactCircuit, LargeSimulator, replay
            stack.enter_context(patch.multiple(experiments, Circuit=CompactCircuit, Simulator=LargeSimulator, validate=replay))
            options = {"study_max_code_beats": 10**12, "study_rollout_max_code_beats": 10**12}
        rows = experiments.run_suite(batch, "pilot", timeout=timeout, policies=[policy], layouts=[layout],
                                     options=options)
    if len(rows) != 1:
        raise RuntimeError("Expected one policy observation")
    row = dict(rows[0])
    if row["status"] == "completed":
        trace = batch / row["schedule"]
        row["schedule"] = str(trace.relative_to(folder))
        row["schedule_sha256"] = digest(trace)
    return row


def child(args):
    folder = OUT / str(args.widths[0])
    unit = args.unit
    if len(args.widths) != 1 or not args.cap or not args.result:
        raise ValueError("Worker requires one width, an address-space cap and result path")
    hard = resource.getrlimit(resource.RLIMIT_AS)[1]
    cap = args.cap if hard == resource.RLIM_INFINITY else min(args.cap, hard)
    resource.setrlimit(resource.RLIMIT_AS, (cap, hard))
    if os.getpriority(os.PRIO_PROCESS, 0) < 15:
        os.nice(15 - os.getpriority(os.PRIO_PROCESS, 0))
    start = time.monotonic()
    try:
        if unit == "compile":
            with experiments.deadline(args.timeout):
                row = prepare(folder, args.widths[0])
        else:
            layout, policy = unit.split("/")
            row = run_policy(folder, args.widths[0], layout, policy, args.timeout)
    except BaseException as error:
        print(f"{type(error).__name__}: {error}", flush=True)
        row = {"status": "failed", "error_type": type(error).__name__, "error": str(error)}
    row.update(wall_seconds=time.monotonic() - start, maxrss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
               address_space_cap_bytes=cap, finished_utc=now())
    save(args.result, row)


def available():
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) * 1024
    raise RuntimeError("MemAvailable unavailable")


def invoke(args, folder, width, unit):
    cap = {4: 4, 8: 12, 16: 36}[width] * GIB
    while available() < cap + HEADROOM:
        save(folder / "activity.json", {"status": "waiting_for_memory", "unit": unit, "utc": now(),
                                        "available_bytes": available(), "required_bytes": cap + HEADROOM})
        time.sleep(60)
    result = folder / "attempts" / (unit.replace("/", "-") + "-" + str(time.time_ns()) + ".json")
    result.parent.mkdir(exist_ok=True)
    save(folder / "activity.json", {"status": "running", "unit": unit, "started_utc": now(), "result": result.name})
    cmd = [sys.executable, "-u", __file__, str(width), "--timeout", str(args.timeout), "--unit", unit,
           "--cap", str(cap), "--result", str(result)]
    try:
        with result.with_suffix(".log").open("w") as log:
            process = subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT, timeout=args.timeout + 600)
        if result.exists() and process.returncode == 0:
            return json.loads(result.read_text())
        failure = {"status": "worker_exit", "returncode": process.returncode}
    except subprocess.TimeoutExpired:
        failure = {"status": "worker_deadline", "wall_deadline_seconds": args.timeout + 600}
    failure.update(finished_utc=now(), address_space_cap_bytes=cap, unit=unit)
    save(result, failure)
    return failure


def recover_width(args, width):
    folder = OUT / str(width)
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / ".worker.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        shared = (PROJECT / "artifacts/.large-case.lock").open("a") if width == 16 else nullcontext()
        with shared as large_lock:
            if large_lock:
                save(folder / "activity.json", {"status": "waiting_for_large_case_lock", "utc": now()})
                fcntl.flock(large_lock, fcntl.LOCK_EX)
            return supervise(args, folder, width)


def supervise(args, folder, width):
    frozen = json.loads((STUDY / "execution.json").read_text())["source_hash"]
    if frozen != experiments.source_digest():
        raise RuntimeError("Frozen package differs from study")
    old = STUDY / "catalogue" / f"{(4, 8, 16).index(width):03}"
    registry = json.loads((STUDY / "registered_manifest.json").read_text())["catalogue"]
    spec = {"family": "ae", "size": width, "seed": 0}
    if registry[(4, 8, 16).index(width)] != spec:
        raise RuntimeError("Amplitude-estimation registry mismatch")
    archived = [Path(__file__), Path(__file__).with_name("ae_recovery.py"), PROJECT / "requirements.lock"]
    if width == 16:
        archived.append(Path(__file__).with_name("large_recovery.py"))
    if width == 16 and not archived[-1].is_file():
        raise RuntimeError("AE16 requires the memory-efficient large_recovery module")
    prov = {"spec": spec, "source_hash": frozen, "original_batch": str(old.relative_to(PROJECT)),
            "original_metrics_sha256": digest(old / "metrics.csv"), "artifacts": {p.name: digest(p) for p in archived},
            "python": sys.version, "timeout_seconds": args.timeout}
    manifest = folder / "recovery_manifest.json"
    if manifest.exists() and json.loads(manifest.read_text()) != prov:
        raise RuntimeError(f"Changed recovery provenance. Preserve prior cohort in {folder}")
    for path in archived:
        shutil.copy2(path, folder / path.name)
    save(manifest, prov)
    shutil.copy2(old / "metrics.csv", folder / "original_metrics.csv")
    compiled = folder / "compiled.json"
    if not compiled.exists():
        result = invoke(args, folder, width, "compile")
        if result["status"] != "completed":
            save(folder / "activity.json", {"status": "compile_failed", "attempt": result, "utc": now()})
            return False
    cache = folder / "circuits" / f"ae_{width}_s0.json"
    if digest(cache) != json.loads(compiled.read_text())["cache_sha256"]:
        raise RuntimeError("Prepared circuit checksum mismatch")
    state_path = folder / "policy_progress.json"
    progress = json.loads(state_path.read_text()) if state_path.exists() else {}
    failures = {}
    units = [(layout, policy) for policy in experiments.POLICIES for layout in ["point", "line"]]
    for layout, policy in units:
        unit = f"{layout}/{policy}"
        row = progress.get(unit, {})
        if row.get("status") == "completed" and (folder / row["schedule"]).is_file() and digest(folder / row["schedule"]) == row["schedule_sha256"]:
            continue
        result = invoke(args, folder, width, unit)
        progress[unit] = dict(result, layout=layout, policy=policy)
        save(state_path, progress)
        experiments.write_csv(folder / "metrics.csv", list(progress.values()))
        print(f"AE{width} {unit}: {result['status']} {result.get('runtime_beats', '')}", flush=True)
        if result["status"] == "worker_exit" or "MemoryError" in (result.get("error_type", "") + result.get("error", "")):
            key = ("worker_exit", result.get("returncode")) if result["status"] == "worker_exit" else ("MemoryError",)
            failures[key] = failures.get(key, 0) + 1
            if failures[key] == 2:
                save(folder / "activity.json", {"status": "repeated_resource_or_process_failure", "utc": now(),
                     "observed_failure": list(key), "units_recorded": len(progress), "planned": len(units)})
                return False
    complete = all(progress[layout + "/" + policy]["status"] == "completed" for layout, policy in units)
    save(folder / "activity.json", {"status": "completed" if complete else "incomplete", "utc": now(),
                                   "successful": sum(row["status"] == "completed" for row in progress.values()),
                                   "planned": len(units)})
    return complete


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("widths", type=int, choices=[4, 8, 16], nargs="+")
    p.add_argument("--timeout", type=int, default=14400)
    p.add_argument("--unit", help=argparse.SUPPRESS)
    p.add_argument("--cap", type=int, help=argparse.SUPPRESS)
    p.add_argument("--result", type=Path, help=argparse.SUPPRESS)
    args = p.parse_args()
    if args.timeout <= 0 or len(set(args.widths)) != len(args.widths):
        p.error("Timeout must be positive and widths must be distinct")
    if sys.platform != "linux":
        p.error("Launch this resource-limited runner on the Linux login node")
    if args.unit:
        child(args)
        return 0
    for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "RAYON_NUM_THREADS"):
        os.environ[key] = "1"
    results = [recover_width(args, width) for width in args.widths]
    return 0 if all(results) else 2


if __name__ == "__main__":
    raise SystemExit(main())
