import argparse
import collections
import hashlib
import json
from pathlib import Path
import time
import traceback

from qubitflow.architecture import Geometry
from qubitflow.frontend import read_qasm
from qubitflow.model import Config, dump_json
from qubitflow.simulator import Simulator, RunTimeout
from qubitflow.validator import validate


def save(path, payload):
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(payload, sort_keys=True, indent=2) + "\n")
    pending.replace(path)


def run_case(args):
    source = Path("inputs") / (args.benchmark + ".qasm")
    destination = Path("results") / f"{args.benchmark}-{args.layout}{args.banks}-f{args.factories}.json"
    config = Config(layout=args.layout, banks=args.banks, factories=args.factories,
                    spare=0, placement="sequential", bank_shape=args.bank_shape)
    manifest = {
        "benchmark": args.benchmark,
        "status": "started",
        "phase": "compile",
        "input_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "layout": args.layout,
        "banks": args.banks,
        "factories": args.factories,
        "geometry": Geometry(args.width, config).accounting(),
        "simulation_timeout_seconds": args.timeout,
    }
    save(destination, manifest)
    sim = None
    start = time.monotonic()
    try:
        circuit, compiled = read_qasm(source, source_order=True)
        del compiled
        assert circuit.nqubits == args.width
        manifest.update(phase="simulate", compilation=circuit.metadata,
                        compilation_seconds=time.monotonic() - start,
                        circuit_stats=circuit.stats())
        save(destination, manifest)
        sim = Simulator(circuit, config, "lsqca")
        result = sim.run(timeout=args.timeout)
        manifest.update(phase="replay", metrics=result["metrics"])
        save(destination, manifest)
        replay = validate(result)
        assert replay["valid"] is True
        gate_transactions = collections.Counter(tx["kind"] for tx in result["transactions"])
        primitive_counts = collections.Counter(p["kind"] for p in result["primitives"])
        manifest.update(status="completed", validation=replay, circuit_hash=result["circuit_hash"],
                        transaction_counts=gate_transactions, primitive_counts=primitive_counts)
        if args.save_trace:
            result["validation"] = replay
            dump_json(destination.with_name(destination.stem + ".trace.json.gz"), result)
    except RunTimeout as exc:
        manifest.update(status="timeout", error=str(exc), completed_gates=len(sim.done),
                        partial_beats=sim.now)
    except Exception as exc:
        manifest.update(status="failed", error=f"{type(exc).__name__}: {exc}"[:2000],
                        traceback=traceback.format_exc(limit=6)[:5000])
        if sim is not None:
            manifest.update(completed_gates=len(sim.done), partial_beats=sim.now)
    manifest["seconds"] = time.monotonic() - start
    save(destination, manifest)
    print(destination.name, manifest["status"], manifest.get("error", ""))


parser = argparse.ArgumentParser()
parser.add_argument("benchmark")
parser.add_argument("width", type=int)
parser.add_argument("layout")
parser.add_argument("banks", type=int)
parser.add_argument("factories", type=int)
parser.add_argument("timeout", type=float)
parser.add_argument("--save-trace", action="store_true")
parser.add_argument("--bank-shape", nargs=2, type=int)
run_case(parser.parse_args())
