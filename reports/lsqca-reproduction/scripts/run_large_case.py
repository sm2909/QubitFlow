"""Run a full QASM with disk-backed history and the normal independent replay."""
import argparse
from pathlib import Path
import hashlib
import json
import sys
import time

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "research"))
from large_recovery import CompactCircuit, replay
from trace_history import HistorySimulator, Records as Records
from qubitflow.frontend import read_qasm
from qubitflow.model import Config


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("layout", choices=("point", "line"))
    parser.add_argument("banks", type=int)
    parser.add_argument("factories", type=int)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    start = time.monotonic()
    circuit, compiled = read_qasm(args.source)
    del compiled
    circuit = CompactCircuit(circuit.name, circuit.nqubits, circuit.gates, circuit.metadata)
    cfg = Config(layout=args.layout, banks=args.banks, factories=args.factories,
                 spare=0, placement="sequential")
    sim = HistorySimulator(circuit, cfg, args.output.parent)
    result = sim.run(timeout=float("inf"))
    print("Replaying", circuit.name, sim.next_primitive, "primitives", flush=True)
    validation = replay(result)
    record = dict(benchmark=args.source.stem, layout=cfg.layout, banks=cfg.banks,
                  factories=cfg.factories, status="completed", validation=validation,
                  circuit_hash=circuit.digest, input_sha256=hashlib.sha256(args.source.read_bytes()).hexdigest(),
                  circuit_stats=circuit.stats(), geometry=sim.geo.accounting(), metrics=result["metrics"],
                  primitive_counts=sim.counts, seconds=time.monotonic()-start)
    tmp = args.output.with_suffix(".tmp")
    tmp.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
    tmp.replace(args.output)


if __name__ == "__main__":
    main()
