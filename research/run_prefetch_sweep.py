"""Registered fixed-order prefetch lookahead sensitivity for the 45 application inputs."""
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import csv
from dataclasses import asdict
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))
from qubitflow import experiments
from qubitflow.model import Config, load_json
from qubitflow.validator import validate

FROZEN = PROJECT / "artifacts/research"
OUT = PROJECT / "artifacts/fixed_prefetch_sweep"
POLICIES = ["prefetch_lru", "prefetch_fnu"]
LAYOUTS = ["point", "line"]
MULTIPLIERS = [1, 2, 8]
VARIANTS = [(f"horizon_{m}", {}, {"prefetch_horizon": m}) for m in MULTIPLIERS]


def sha(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def save(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")
    tmp.replace(path)


def run_id(circuit, cfg, policy, options, experiment, source):
    identity = dict(circuit=circuit, config=cfg, policy=policy, options=options,
                    experiment=experiment, source_hash=source)
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:20]


def register(instances, frozen):
    migration = load_json(FROZEN / "migration_provenance.json")
    local = set(migration["transferred_run_ids"])
    records = []
    for i, spec in enumerate(instances):
        folder = FROZEN / "pilot" / f"{i:03d}"
        manifest = load_json(folder / "manifest.json")
        if manifest["source_hash"] != frozen or manifest["instances"] != [spec]:
            raise ValueError(f"Frozen source or circuit mismatch in {folder}")
        with (folder / "metrics.csv").open(newline="") as file:
            controls = [r for r in csv.DictReader(file) if r["experiment"] == "main" and r["policy"] in POLICIES]
        if len(controls) != 4 or {(r["layout"],r["policy"]) for r in controls} != {(l,p) for l in LAYOUTS for p in POLICIES}:
            raise ValueError(f"Missing or repeated control in {folder}")
        for control in controls:
            layout, policy = control["layout"], control["policy"]
            cfg = asdict(Config(layout=layout))
            if (control["status"] != "completed" or control["validated"] != "True"
                    or not (folder / control["schedule"]).is_file() or json.loads(control["options_json"]) != {}
                    or json.loads(control["config_json"]) != cfg
                    or control["run_id"] != run_id(control["circuit_hash"], cfg, policy, {}, "main", frozen)):
                raise ValueError(f"Invalid 4K control in {folder}: {control['run_id']}")
            for m in MULTIPLIERS:
                rid = run_id(control["circuit_hash"], cfg, policy, {"prefetch_horizon": m}, f"horizon_{m}", frozen)
                records.append(dict(batch=i, instance=control["instance"], layout=layout, policy=policy,
                    multiplier=m, register_slots=cfg["registers"], lookahead_gates=m*cfg["registers"],
                    circuit_hash=control["circuit_hash"], run_id=rid, control_4k_run_id=control["run_id"],
                    control_4k_runtime_beats=int(control["runtime_beats"]), control_4k_schedule=control["schedule"],
                    control_platform=migration["source_platform" if control["run_id"] in local else "destination_platform"]))
    if len(instances) != 45 or len(records) != 540 or len({r["run_id"] for r in records}) != 540:
        raise ValueError("Expected 540 distinct registered comparisons")
    return records


def run_batch(i, spec, out, planned, timeout):
    original = FROZEN / "pilot" / f"{i:03d}"
    folder = out / f"{i:03d}"
    circuits = folder / "circuits"
    circuits.mkdir(parents=True, exist_ok=True)
    name = planned[0]["instance"]
    for suffix in ("json", "qasm", "signature"):
        filename = f"{name}.{suffix}"
        shutil.copyfile(original / "circuits" / filename, circuits / filename)
    for schedule in {row["control_4k_schedule"] for row in planned}:
        result = load_json(original / schedule)
        validate(result)
        control = next(row for row in planned if row["control_4k_schedule"] == schedule)
        if (result["run_id"] != control["control_4k_run_id"] or result["circuit_hash"] != control["circuit_hash"]
                or result["metrics"]["runtime_beats"] != control["control_4k_runtime_beats"]):
            raise ValueError(f"Control replay disagrees with the frozen record: {schedule}")
    with (patch.object(experiments, "specs", return_value=[spec]),
          patch.object(experiments, "layout_variants", return_value=VARIANTS),
          patch.object(experiments, "scenarios", return_value=VARIANTS),
          patch.object(experiments, "scenario_policies", return_value=POLICIES)):
        rows = experiments.run_suite(folder, "full", timeout=timeout, policies=POLICIES, layouts=LAYOUTS)
    expected = {r["run_id"]:r for r in planned}
    if len(rows) != len(expected) or {r["run_id"] for r in rows} != set(expected):
        raise ValueError(f"Run identity differs from the registered matrix in {folder}")
    pairs = []
    for row in rows:
        pair = dict(expected[row["run_id"]], status=row["status"], error=row.get("error", ""))
        if row["status"] == "completed":
            if str(row["validated"]) != "True":
                raise ValueError(f"Replay validation absent for {row['run_id']}")
            pair.update(runtime_beats=int(row["runtime_beats"]), schedule=f"{i:03d}/" + row["schedule"],
                        schedule_sha256=sha(folder / row["schedule"]))
        pairs.append(pair)
    experiments.write_csv(folder / "paired_results.csv", pairs)
    return pairs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=2, choices=[1, 2])
    parser.add_argument("--timeout", type=int, default=14400)
    args = parser.parse_args()
    if args.timeout < 1:
        parser.error("Timeout must be positive")
    if sys.platform != "linux":
        parser.error("Run this supplemental sweep on the Linux login node")
    for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "RAYON_NUM_THREADS"):
        os.environ[key] = "1"
    if os.getpriority(os.PRIO_PROCESS, 0) < 15:
        os.nice(15 - os.getpriority(os.PRIO_PROCESS, 0))
    frozen = load_json(FROZEN / "execution.json")["source_hash"]
    if frozen != experiments.source_digest():
        raise ValueError("Current package differs from the frozen study")
    instances = load_json(FROZEN / "registered_manifest.json")["pilot"]
    planned = register(instances, frozen)
    here = Path(__file__).resolve()
    out = OUT / sha(here)
    out.mkdir(parents=True, exist_ok=True)
    with (out / "driver.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        manifest = dict(frozen_source=frozen, runner_sha256=sha(here), planned=540, controls=180, instances=instances,
                        workers=args.workers, timeout_seconds=args.timeout, policies=POLICIES, layouts=LAYOUTS,
                        multipliers=MULTIPLIERS, control_multiplier=4, registered_rows=planned,
                        validation="Unchanged frozen qubitflow.validator.validate for controls and new runs")
        registry = out / "registered_manifest.json"
        if registry.exists():
            previous = load_json(registry)
            previous.pop("registered_utc")
            if previous != manifest:
                raise ValueError("Registration changed; preserve prior comparison matrix")
        else:
            save(registry, dict(manifest, registered_utc=datetime.now(timezone.utc).isoformat()))
        shutil.copyfile(here, out / here.name)
        pairs = {}
        failures = {}
        def record():
            n = sum(row["status"] == "completed" for row in pairs.values())
            save(out / "coverage.json", dict(planned=len(planned), recorded=len(pairs), completed=n,
                 pending=len(planned)-len(pairs), worker_errors=failures, complete=n==len(planned) and not failures))
            experiments.write_csv(out / "paired_results.csv", [pairs[r["run_id"]] for r in planned if r["run_id"] in pairs])
        record()
        with ProcessPoolExecutor(max_workers=args.workers) as pool:
            futures = {pool.submit(run_batch, i, spec, out, [r for r in planned if r["batch"]==i], args.timeout):i
                       for i, spec in enumerate(instances)}
            for future in as_completed(futures):
                i = futures[future]
                try:
                    for row in future.result():
                        pairs[row["run_id"]] = row
                except Exception as error:
                    failures[i] = repr(error)
                record()
        return 0 if load_json(out / "coverage.json")["complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
