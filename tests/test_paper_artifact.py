import csv
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "research"))

from large_recovery import read_circuit, replay, write_schedule
from paper_results import ARCHIVE, build, read_runs
from qubitflow.model import Config, load_json
from qubitflow.validator import validate
from run_coordination_study import ARMS, select_cases
from trace_history import HistorySimulator


def read_table(output, name):
    with (output / "tables" / f"{name}.csv").open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def test_paper_cohorts_and_energy(tmp_path):
    archive = read_runs(ARCHIVE)
    assert len(select_cases("archive", None, 6)) == len(archive) == 2160
    assert len(select_cases("paper", None, 6)) == 1452
    build(archive, tmp_path)
    line2 = {row["arm"]: row for row in read_table(tmp_path, "table-15-tradeoff")}
    assert line2["combined"]["matched_pairs"] == "8"
    assert line2["combined"]["geomean_speedup"] == "1.471"
    full = {row["arm"]: row for row in read_table(tmp_path, "figure-03-data")}
    assert full["joint_d3"]["matched_pairs"] == "27"
    assert full["joint_d3"]["timeouts"] == "17"
    energy = {row["arm"]: row for row in read_table(tmp_path, "table-17-energy")}
    assert energy["joint_d2"]["total_kj"] == "1592.19"
    assert (tmp_path / "figures" / "figure-03-execution-compilation.pdf").read_bytes().startswith(b"%PDF-")


def test_disk_backed_history_replays_and_matches_archive(tmp_path):
    circuit = read_circuit(ROOT / "data" / "circuits" / "graphstate.json.gz")
    config = Config(layout="line", banks=2, factories=4, spare=0, placement="sequential")
    policy, options = ARMS["combined"]
    simulator = HistorySimulator(circuit, config, tmp_path, policy, options)
    trace = simulator.run()
    assert len(trace["primitives"]) > simulator.records.block_size
    assert replay(trace)["valid"]
    saved = tmp_path / "schedule.json.gz"
    write_schedule(saved, trace)
    assert validate(load_json(saved))["valid"]
    archived = read_runs(ARCHIVE)["graphstate-line2-f4-combined"]
    for key in ("runtime_beats", "loads", "stores", "displaced_states"):
        assert trace["metrics"][key] == int(archived[f"metrics.{key}"])
