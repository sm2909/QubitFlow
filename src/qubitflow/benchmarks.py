from __future__ import annotations
import importlib
import random
import inspect
from qiskit import QuantumCircuit
from .frontend import compile_qiskit
from .model import Circuit, Gate


def pilot_manifest():
    out = []
    for family, sizes in [("cdkm", [4, 8, 16]), ("hrs", [2, 3, 5]), ("parallel_cdkm", [2, 4, 12]),
                          ("qft", [4, 6, 8]), ("ghz", [16, 64, 128]), ("graphstate", [16, 32, 64])]:
        for size in sizes:
            for seed in (range(10) if family == "graphstate" else [0]):
                out.append({"family": family, "size": size, "seed": seed})
    return out


def generate(family, size, seed=0):
    names = {"cdkm": "cdkm_ripple_carry_adder", "hrs": "hrs_cumulative_multiplier",
             "parallel_cdkm": "cdkm_ripple_carry_adder"}
    module = importlib.import_module("mqt.bench.benchmarks." + names.get(family, family))
    width = 2 * size + 2 if family == "cdkm" else 4 * size + 1 if family == "hrs" else size
    meta = {"family": family, "size": size, "seed": seed, "generator": module.__name__ + ".create_circuit",
            "provenance": "MQT Bench (not original QASMBench)"}
    if family == "parallel_cdkm":
        # Each copy has 10 qubits, 4 operand bits, and its own final measurements.
        base = module.create_circuit(10)
        qc = QuantumCircuit(10 * size, base.num_clbits * size)
        for k in range(size):
            qc.compose(base, range(10 * k, 10 * (k + 1)),
                       range(base.num_clbits * k, base.num_clbits * (k + 1)), inplace=True)
        meta.update({"copies": size, "operand_bits_per_copy": 4, "copy_width": 10})
    elif family == "graphstate":
        # MQT 2.0.1 delegates to networkx without a seed argument. Isolate RNG state.
        state = random.getstate()
        try:
            random.seed(seed)
            qc = module.create_circuit(width, degree=3)
        finally:
            random.setstate(state)
        meta.update({"degree": 3, "graph_family": "networkx.random_regular_graph", "rng": "Python random"})
    else:
        qc = module.create_circuit(width)
    parameters=inspect.signature(module.create_circuit).parameters
    arguments={k:v.default for k,v in parameters.items() if v.default is not inspect.Parameter.empty}
    arguments[next(iter(parameters))]=10 if family == "parallel_cdkm" else width
    meta["generator_arguments"] = arguments
    meta["seed_scope"] = "graph generator" if family == "graphstate" else "instance label; generator defaults recorded separately"
    if family == "graphstate":
        meta["generator_arguments"]["degree"] = 3
    if family == "ghz":
        meta["construction"] = "H on n-1, then CX(i,i-1) descending to zero (MQT chain)"
    if qc.parameters:
        # Match MQT Bench 2.0.1 benchmark_generation._get_circuit parameter binding.
        import numpy as np
        rng=np.random.default_rng(10)
        bindings={parameter:float(rng.uniform(0,2*np.pi)) for parameter in qc.parameters}
        meta["parameter_binding"]={"rng":"numpy.default_rng", "seed":10,
                                   "distribution":"uniform [0, 2*pi)",
                                   "values":{str(p):v for p,v in bindings.items()}}
        qc=qc.assign_parameters(bindings)
    qc.name = f"{family}_{size}_s{seed}"
    return compile_qiskit(qc, meta)


def synthetic(name):
    networks = {
        "reuse": (4, [("cx", (0, 1))] * 5 + [("cx", (2, 3))] * 3),
        "contention": (6, [("cx", (0, 2)), ("cx", (1, 3)), ("cx", (2, 4)), ("cx", (3, 5))] * 2),
        "pressure": (6, [("cx", (0, 1)), ("cx", (2, 3)), ("cx", (4, 5)), ("cx", (0, 5))] * 2),
        "serial": (5, [("cx", (i, i+1)) for i in range(4)]),
        "magic": (4, [("t", (i,)) for _ in range(5) for i in range(4)]),
        "overlap": (6, [("h", (0,)), ("cx", (1, 2)), ("h", (3,)), ("cx", (4, 5))]),
        "tiny": (2, [("h", (0,)), ("s", (1,)), ("cx", (0, 1))]),
    }
    n, ops = networks[name]
    last, gates = {}, []
    for i, (op, qs) in enumerate(ops):
        gates.append(Gate(i, op, qs, tuple(sorted({last[q] for q in qs if q in last}))))
        last.update(dict.fromkeys(qs, i))
    return Circuit("synthetic_" + name, n, gates, {"family": "synthetic", "case": name})


def catalogue_manifest():
    from mqt.bench.benchmarks import get_available_benchmark_names
    out = []
    for name in get_available_benchmark_names():
        sizes = {"hrs_cumulative_multiplier":[9,13,21], "half_adder":[3,7,15],
                 "vbe_ripple_carry_adder":[4,7,16], "shor":[18,42,58]}.get(name,[4,8,16])
        for size in sizes:
            out.append({"family":name,"size":size,"seed":0})
    return out
