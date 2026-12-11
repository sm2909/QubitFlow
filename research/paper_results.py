"""Regenerate the paper's empirical tables and figures from archived or fresh runs."""
from __future__ import annotations

import argparse
from collections import Counter
import csv
import hashlib
import itertools
import json
import math
from pathlib import Path
import statistics

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "data" / "raw" / "runs.csv"
WORKLOADS = {
    "adder_n433": "Adder", "bv_n280": "Bernstein–Vazirani", "cat_n260": "Cat state",
    "ghz_n127": "GHZ", "multiplier_n400": "Multiplier", "square_root_n60": "Square root",
    "graphstate": "Graph state", "qft": "QFT", "qpeexact": "QPE", "qaoa": "QAOA", "grover": "Grover",
}
CONFIGS = (("point", 1), ("point", 2), ("line", 1), ("line", 2))
FACTORIES = (1, 2, 4)
TRADEOFF_ARMS = ("lsqca", "combined_no_reordering", "combined", "joint_d1", "joint_d2", "joint_d3")
LABELS = dict(zip(TRADEOFF_ARMS, ("LSQCA", "No-Reorder", "Combined", "Lookahead d1", "Lookahead d2", "Lookahead d3")))
COMPONENTS = ("retention", "reordering", "placement", "arbitration", "prefetch", "execution_mode")
ARMS = (*TRADEOFF_ARMS, *(f"combined_no_{component}" for component in COMPONENTS if component != "reordering"))
ENERGY = {
    "quantum_system_power_w": 25_000,
    "classical_cpu_power_proxy_w": 225,
    "surface_code_cycle_us": 1.1,
    "code_distance": 15,
    "code_cycles_per_beat": 15,
    "code_beat_us": 16.5,
}


def flatten(record, prefix=""):
    for name, value in record.items():
        key = prefix + name
        if isinstance(value, dict):
            yield from flatten(value, key + ".")
        else:
            yield key, value


def read_runs(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        if path.suffix == ".jsonl":
            rows = [dict(flatten(json.loads(line))) for line in stream if line.strip()]
        else:
            rows = list(csv.DictReader(stream))
    results = {}
    for row in rows:
        run_id = row["run_id"]
        if run_id in results:
            raise ValueError(f"Duplicate run ID: {run_id}")
        results[run_id] = row
    if not results:
        raise ValueError(f"No runs found in {path}")
    return results


def metric(row, name):
    return int(row[f"metrics.{name}"])


def validated(row):
    if row["status"] != "completed":
        return False
    if str(row.get("validation.valid")).lower() != "true":
        raise ValueError(f"Completed run has no valid replay: {row['run_id']}")
    beats = metric(row, "runtime_beats")
    if beats <= 0 or int(row["validation.runtime_beats"]) != beats:
        raise ValueError(f"Inconsistent runtime in {row['run_id']}")
    return True


def config_label(config):
    return f"{config[0].title()}{config[1]}"


def paper_index(runs):
    index = {}
    for workload, config, factories, arm in itertools.product(WORKLOADS, CONFIGS, FACTORIES, ARMS):
        run_id = f"{workload}-{config_label(config).lower()}-f{factories}-{arm}"
        row = runs.get(run_id)
        if row is None or row["status"] == "pending":
            raise ValueError(f"Missing terminal outcome for {run_id}")
        key = (row["workload"], (row["layout"], int(row["banks"])), int(row["factories"]), row["arm"])
        if key != (workload, config, factories, arm):
            raise ValueError(f"Run identity disagrees with fields: {run_id}")
        validated(row)
        index[key] = row
    return index


def paired_speedup(baseline, policy):
    if not (validated(baseline) and validated(policy)):
        return None
    if baseline["circuit_hash"] != policy["circuit_hash"]:
        raise ValueError(f"Circuit does not match baseline: {policy['run_id']}")
    if any(baseline.get(key) != policy.get(key) for key in baseline.keys() | policy.keys()
           if key.startswith("config.")):
        raise ValueError(f"Architecture does not match baseline: {policy['run_id']}")
    return metric(baseline, "runtime_beats") / metric(policy, "runtime_beats")


def rounded(number, digits):
    return "" if number is None else f"{number:.{digits}f}"


def write_table(folder, name, columns, rows):
    with (folder / f"{name}.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(columns)
        writer.writerows(rows)


def motivations(table_dir, index):
    rows = []
    for workload in ("bv_n280", "adder_n433", "multiplier_n400"):
        baseline = index[workload, ("line", 2), 4, "lsqca"]
        combined = index[workload, ("line", 2), 4, "combined"]
        if paired_speedup(baseline, combined) is None:
            continue
        for name in ("loads", "stores", "displaced_states", "runtime_beats"):
            base_value, combined_value = metric(baseline, name), metric(combined, name)
            change = 100 * (combined_value / base_value - 1) if base_value else None
            rows.append((workload, name, base_value, combined_value, rounded(change, 1),
                         baseline["run_id"], combined["run_id"]))
    write_table(table_dir, "table-01-motivation",
                ("workload", "metric", "lsqca", "combined", "change_pct", "lsqca_run_id", "combined_run_id"), rows)


def methodology(table_dir):
    write_table(table_dir, "table-02-scheduling-state", ("symbol", "component", "information"), (
        ("D", "circuit progress", "Undispatched, active, and completed gates in the dependency DAG"),
        ("P", "physical placement", "Logical-qubit locations, register occupancy, empty cells, and bank scan positions"),
        ("R", "resource state", "Active operations, pending transfers, reservations, and commitment durations"),
        ("F", "factory state", "Available magic states, buffer reservations, and remaining production times"),
    ))
    write_table(table_dir, "table-03-decisions", ("component", "scheduling_decision"), (
        ("reordering", "Choose the next ready gate"),
        ("retention", "Choose which register operands to keep or evict"),
        ("placement", "Choose where to store an evicted qubit"),
        ("arbitration", "Choose the order of competing memory transfers"),
        ("prefetch", "Choose a qubit to load before demand"),
        ("execution_mode", "Choose register-only or mixed register–SAM execution for CX"),
    ))
    write_table(table_dir, "table-04-lookahead", ("parameter", "value", "meaning"), (
        ("depth", "1, 2, 3", "Successive gate commitments to explore"),
        ("beam width", 4, "Maximum retained states per search level"),
        ("candidate limit", 12, "Maximum candidates per expanded state"),
        ("rollout window (gates)", 16, "Gate window evaluated by greedy continuation"),
    ))
    write_table(table_dir, "table-05-lsqca-baseline", ("decision", "behavior"), (
        ("eviction", "Write back resident operands immediately after computation"),
        ("store location", "Use locality-aware stores including Line-SAM scan-row alignment"),
        ("initial assignment", "Assign logical qubits sequentially to banks"),
        ("in-memory execution", "Support single-qubit operations, mixed CX, and T-related parity in memory"),
        ("memory parallelism", "Allow operations in multiple banks subject to reservations"),
        ("factory resources", "Vary factory count and use finite magic-state buffering"),
        ("hybrid placement", "Disabled in the study"),
    ))
    write_table(table_dir, "table-06-policies", ("arm", "label", "decision_making"), (
        ("lsqca", "LSQCA", "Reconstructed architecture baseline"),
        ("combined", "Combined", "First admissible greedy plan"),
        *((f"joint_d{depth}", LABELS[f"joint_d{depth}"],
           f"Explore up to {depth} consecutive gate commitments with greedy rollouts") for depth in (1, 2, 3)),
    ))


def workloads_and_architecture(table_dir, index):
    write_table(table_dir, "table-07-architecture",
                ("configuration", "layout", "banks", "cr_registers", "factories", "included_in_results"),
                ((config_label((layout, banks)), layout, banks, 2, "1;2;4", banks != 4)
                 for layout, banks in (*CONFIGS, ("line", 4))))
    write_table(table_dir, "table-08-parameters", ("parameter", "value"), (
        ("initial_bank_assignment", "sequential"), ("buffer_capacity_per_factory", 2),
        ("initial_magic_states", 0), ("bank_dimensions", "approximately square"),
        ("hybrid_placement", "disabled"), ("surface_code_distance", 15), ("factory_period_beats", 15),
        ("point_computation_region_cells", 6), ("line_computation_region", "two columns by bank height"),
    ))
    rows = []
    for workload, label in WORKLOADS.items():
        reference = index[workload, ("line", 2), 4, "lsqca"]
        rows.append((workload, label, reference["input_family"], reference["logical_qubits"],
                     reference.get("gate_count"), reference.get("t_count"), reference.get("circuit_hash")))
    write_table(table_dir, "table-09-workloads",
                ("workload", "label", "source_family", "logical_qubits", "gates", "t_or_tdg", "circuit_hash"), rows)


def factory_and_execution(table_dir, index):
    rows = []
    for workload, config, factories in itertools.product(WORKLOADS, CONFIGS, FACTORIES):
        baseline = index[workload, config, factories, "lsqca"]
        combined = index[workload, config, factories, "combined"]
        speedup = paired_speedup(baseline, combined)
        rows.append((workload, config_label(config), factories, rounded(speedup, 3),
                     baseline["status"], combined["status"], baseline["run_id"], combined["run_id"],
                     int(baseline.get("t_count") or 0)))
    columns = ("workload", "configuration", "factories", "speedup", "lsqca_status", "combined_status",
               "lsqca_run_id", "combined_run_id", "t_or_tdg")
    write_table(table_dir, "table-10-factory-count", columns, (row for row in rows if row[-1] > 0))
    write_table(table_dir, "table-11-execution-speedup", columns, (row for row in rows if row[2] == 4))


def ablations(table_dir, index):
    rows, pairs = [], []
    for workload, component in itertools.product(WORKLOADS, COMPONENTS):
        ratios = []
        for config in CONFIGS:
            combined = index[workload, config, 4, "combined"]
            ablated = index[workload, config, 4, f"combined_no_{component}"]
            ratio = paired_speedup(ablated, combined)
            if ratio is not None:
                ratios.append(ratio)
            pairs.append((workload, component, config_label(config), rounded(ratio, 9),
                          combined["status"], ablated["status"], combined["run_id"], ablated["run_id"]))
        change = 100 * (statistics.geometric_mean(ratios) - 1) if ratios else None
        rows.append((workload, component, rounded(change, 1), len(ratios), len(CONFIGS)))
    write_table(table_dir, "table-12-ablation",
                ("workload", "removed_component", "overhead_pct", "matched_configurations", "possible_configurations"), rows)
    write_table(table_dir, "ablation-pairs",
                ("workload", "removed_component", "configuration", "ablated_over_combined",
                 "combined_status", "ablated_status", "combined_run_id", "ablated_run_id"), pairs)


def memory(table_dir, index):
    rows = []
    for workload, config, arm in itertools.product(
        ("adder_n433", "multiplier_n400"), CONFIGS, ("lsqca", "combined", "combined_no_reordering")
    ):
        baseline = index[workload, config, 4, "lsqca"]
        run = index[workload, config, 4, arm]
        speedup = paired_speedup(baseline, run)
        memory_metrics = [metric(run, field) if validated(run) else None for field in ("loads", "stores", "displaced_states")]
        rows.append((workload, config_label(config), arm, *memory_metrics, rounded(speedup, 3),
                     run["status"], run["run_id"], baseline["run_id"]))
    columns = ("workload", "configuration", "arm", "loads", "stores", "displaced_states", "speedup",
               "status", "run_id", "lsqca_run_id")
    write_table(table_dir, "table-13-reordering", columns, (row for row in rows if row[2] != "lsqca"))
    examples = {("adder_n433", "Point2"), ("adder_n433", "Line2"), ("multiplier_n400", "Line2")}
    write_table(table_dir, "table-14-displacement", columns, (row for row in rows if row[:2] in examples))


def tradeoff(index, configs):
    candidates = list(itertools.product(WORKLOADS, configs))
    shared = []
    for workload, config in candidates:
        baseline = index[workload, config, 4, "lsqca"]
        if all(paired_speedup(baseline, index[workload, config, 4, arm]) is not None for arm in TRADEOFF_ARMS):
            shared.append((workload, config))
    if not shared:
        raise ValueError("No complete six-policy cohort for the execution–compilation trade-off")
    rows, members = [], []
    for arm in TRADEOFF_ARMS:
        chosen = [index[workload, config, 4, arm] for workload, config in shared]
        times = [float(row["metrics.scheduler_wall_seconds"]) for row in chosen]
        if not all(math.isfinite(time) and time > 0 for time in times):
            raise ValueError(f"Invalid scheduler wall time for {arm}")
        speedups = []
        for (workload, config), row, seconds in zip(shared, chosen, times):
            baseline = index[workload, config, 4, "lsqca"]
            speedup = paired_speedup(baseline, row)
            speedups.append(speedup)
            members.append((workload, config_label(config), arm, row["run_id"], baseline["run_id"],
                            metric(row, "runtime_beats"), seconds, rounded(speedup, 9)))
        counts = Counter(index[workload, config, 4, arm]["status"] for workload, config in candidates)
        rows.append((arm, LABELS[arm], len(shared), len(candidates), counts["completed"], counts["timeout"],
                     statistics.geometric_mean(speedups), statistics.median(times),
                     sum(metric(row, "runtime_beats") for row in chosen), math.fsum(times)))
    return rows, members


def tradeoff_and_energy(table_dir, index):
    paper, members = tradeoff(index, (("line", 2),))
    plot, plot_members = tradeoff(index, CONFIGS)
    median_base = paper[0][7]
    columns = ("arm", "label", "matched_pairs", "possible_pairs", "completed", "timeouts", "geomean_speedup",
               "median_scheduler_wall_seconds", "compile_overhead_pct")
    write_table(table_dir, "table-15-tradeoff", columns,
                ((*row[:6], rounded(row[6], 3), rounded(row[7], 2), rounded(100 * (row[7] / median_base - 1), 1))
                 for row in paper))
    plot_columns = columns[:-1]
    write_table(table_dir, "figure-03-data", plot_columns, ((*row[:6], rounded(row[6], 9), rounded(row[7], 9)) for row in plot))
    member_columns = ("workload", "configuration", "arm", "run_id", "lsqca_run_id", "runtime_beats",
                      "scheduler_wall_seconds", "speedup")
    write_table(table_dir, "table-15-cohort", member_columns, members)
    write_table(table_dir, "figure-03-cohort", member_columns, plot_members)
    write_table(table_dir, "table-16-energy-parameters", ("parameter", "value"), ENERGY.items())
    energy = []
    for arm, label, count, _, _, _, _, _, beats, seconds in paper:
        quantum = ENERGY["quantum_system_power_w"] * ENERGY["code_beat_us"] * 1e-6 * beats / 1e3
        classical = ENERGY["classical_cpu_power_proxy_w"] * seconds / 1e3
        energy.append((arm, label, count, beats, rounded(seconds, 9), rounded(quantum, 2), rounded(classical, 2),
                       rounded(quantum + classical, 2)))
    write_table(table_dir, "table-17-energy",
                ("arm", "label", "matched_workloads", "execution_beats", "scheduler_wall_seconds",
                 "quantum_kj", "classical_kj", "total_kj"), energy)


def build(runs, output):
    index = paper_index(runs)
    tables = output / "tables"
    tables.mkdir(parents=True, exist_ok=True)
    motivations(tables, index)
    methodology(tables)
    workloads_and_architecture(tables, index)
    factory_and_execution(tables, index)
    ablations(tables, index)
    memory(tables, index)
    tradeoff_and_energy(tables, index)
    write_table(tables, "run-coverage", ("scope", "status", "count"),
                ((scope, status, count)
                 for scope, records in (("input", runs.values()), ("paper", index.values()))
                 for status, count in sorted(Counter(run["status"] for run in records).items())))
    from paper_figures import build_figures

    build_figures(output)


def check_archive(runs):
    for line in (ROOT / "data" / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split("  ", 1)
        if hashlib.sha256((ROOT / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f"SHA-256 mismatch: {name}")
    matrix = json.loads((ROOT / "data" / "raw" / "matrix.json").read_text())["matrix"]
    if set(runs) != {row["run_id"] for row in matrix}:
        raise ValueError("Run IDs differ from the archived matrix")
    for plan in matrix:
        run = runs[plan["run_id"]]
        for key, value in plan.items():
            if key == "timeout_seconds":
                matches = float(run[key]) == float(value)
            else:
                matches = str(run[key]) == str(value)
            if not matches:
                raise ValueError(f"Archived run {plan['run_id']} differs from its matrix field {key}")
        validated(run)
    counts = Counter(row["status"] for row in runs.values())
    print(f"Verified {len(runs)} archived runs: {dict(sorted(counts.items()))}")


def check_rerun(archive, rerun):
    failures = []
    for run_id, row in rerun.items():
        baseline = archive.get(run_id)
        if baseline is None:
            failures.append(f"{run_id}: missing from archive")
            continue
        if row["status"] != baseline["status"]:
            failures.append(f"{run_id}: {row['status']} vs archived {baseline['status']}")
            continue
        if validated(row):
            for key in ("circuit_hash", "metrics.runtime_beats", "metrics.loads", "metrics.stores", "metrics.displaced_states"):
                if str(row[key]) != str(baseline[key]):
                    failures.append(f"{run_id}: {key}={row[key]} vs archived {baseline[key]}")
    if failures:
        raise ValueError("\n".join(failures))
    print(f"Matched {len(rerun)} run outcomes and deterministic metrics for completed reruns")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, default=ARCHIVE, help="raw CSV or study runner JSONL used to build results")
    parser.add_argument("--output", type=Path, default=ROOT / "results" / "paper")
    checks = parser.add_mutually_exclusive_group()
    checks.add_argument("--verify-archive", action="store_true")
    checks.add_argument("--compare-rerun", type=Path, metavar="JSONL")
    args = parser.parse_args()
    runs = read_runs(args.runs)
    if args.verify_archive:
        check_archive(runs)
    elif args.compare_rerun:
        check_rerun(runs, read_runs(args.compare_rerun))
    else:
        build(runs, args.output)
        print(f"Wrote paper results to {args.output}")


if __name__ == "__main__":
    main()
