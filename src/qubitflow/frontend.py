"""One deterministic, un-routed Clifford+T compilation shared by every policy."""
from __future__ import annotations
from functools import lru_cache
import hashlib
import importlib.metadata
import math
import re
from pathlib import Path
import warnings

from qiskit import QuantumCircuit, qasm2, qasm3, transpile
from qiskit.converters import circuit_to_dag
from qiskit.dagcircuit import DAGOpNode

from .model import Circuit, Gate, ModelError

BASIS = ["h", "s", "sdg", "t", "tdg", "x", "y", "z", "cx", "id", "rz"]


def canonical_qasm(qc):
    """Remove process-global Qiskit custom-gate counters without changing gates."""
    text = qasm3.dumps(qc)
    names = re.findall(r"^gate\s+([A-Za-z_]\w*)", text, flags=re.MULTILINE)
    mapping = {name: f"__qf_source_gate_{i}" for i,name in enumerate(names)}
    if mapping:
        pattern = r"\b(?:" + "|".join(re.escape(name) for name in sorted(mapping,key=len,reverse=True)) + r")\b"
        text = re.sub(pattern, lambda match: mapping[match.group()], text)
    return text


@lru_cache(maxsize=4096)
def synthesize(theta: float, epsilon: float):
    from pygridsynth import gridsynth_gates
    import mpmath
    # Strings preserve the exact input double and avoid gridsynth's float warnings.
    with mpmath.workdps(60):
        word = gridsynth_gates(mpmath.mpf(str(theta)), mpmath.mpf(str(epsilon)), seed=0)
    qc = QuantumCircuit(1)
    # gridsynth strings are matrix products: the rightmost gate acts first.
    for char in reversed(word):
        if char == "W":
            qc.global_phase += math.pi / 4
        elif char == "I":
            pass
        elif char.lower() in {"h", "t", "s", "x", "z"}:
            getattr(qc, char.lower())(0)
        else:
            raise ModelError(f"unsupported synthesis symbol {char}")
    return qc


def _lower_in_source_order(circuit):
    lowered = circuit.copy_empty_like()
    basis = {*BASIS, "measure", "reset"}

    def append(operation, qubits, clbits):
        if operation.name == "barrier":
            return
        if (hasattr(operation, "blocks") or getattr(operation, "condition", None) is not None
                or operation.name in {"store", "delay"}):
            raise ModelError(f"unsupported dynamic/control instruction: {operation.name}")
        if operation.name in basis:
            lowered.append(operation, qubits, clbits)
            return
        definition = operation.definition
        if definition is None:
            raise ModelError(f"source-order lowering needs a basis definition for {operation.name}")
        lowered.global_phase += definition.global_phase
        for item in definition.data:
            append(item.operation, tuple(qubits[definition.find_bit(q).index] for q in item.qubits),
                   tuple(clbits[definition.find_bit(c).index] for c in item.clbits))

    for item in circuit.data:
        append(item.operation, item.qubits, item.clbits)
    return lowered


def compile_qiskit(qc: QuantumCircuit, metadata=None, error=1e-6, *, source_order=False) -> tuple[Circuit, QuantumCircuit]:
    if qc.parameters:
        raise ModelError("bind all circuit parameters before compilation")
    for instruction in qc.data:
        op = instruction.operation
        if hasattr(op, "blocks") or getattr(op, "condition", None) is not None or op.name in {"store", "delay"}:
            raise ModelError(f"unsupported dynamic/control instruction: {op.name}")
    clean = qc.copy_empty_like()
    for item in qc.data:
        if item.operation.name != "barrier":
            clean.append(item.operation, item.qubits, item.clbits)
    # Level zero preserves arithmetic networks, including operations on known-zero inputs.
    lowered = (_lower_in_source_order(clean) if source_order
               else transpile(clean, basis_gates=BASIS, optimization_level=0, seed_transpiler=0))
    rotations = [item for item in lowered.data if item.operation.name == "rz"]
    approximate = [item for item in rotations if abs(float(item.operation.params[0]) / (math.pi / 4)
                   - round(float(item.operation.params[0]) / (math.pi / 4))) > 1e-12]
    epsilon = error / max(1, len(approximate))
    compiled = lowered.copy_empty_like()
    for item in lowered.data:
        if item.operation.name != "rz":
            compiled.append(item.operation, item.qubits, item.clbits)
            continue
        theta = float(item.operation.params[0])
        k = round(theta / (math.pi / 4))
        q = lowered.find_bit(item.qubits[0]).index
        if abs(theta / (math.pi / 4) - k) <= 1e-12:
            compiled.global_phase -= theta / 2
            exact = {0: (), 1: ("t",), 2: ("s",), 3: ("s","t"),
                     4: ("z",), 5: ("sdg","tdg"), 6: ("sdg",), 7: ("tdg",)}
            for gate_name in exact[k % 8]:
                getattr(compiled, gate_name)(q)
        else:
            compiled.compose(synthesize(theta, epsilon), [q], inplace=True)
    if source_order:
        order = ((item.operation.name, item.qubits, item.clbits, ()) for item in compiled.data)
    else:
        dag = circuit_to_dag(compiled)
        nodes = list(dag.topological_op_nodes())
        ids = {node: i + compiled.num_qubits for i, node in enumerate(nodes)}
        order = ((node.name, node.qargs, node.cargs,
                  [ids[p] for p in dag.predecessors(node) if isinstance(p, DAGOpNode)]) for node in nodes)

    gates = [Gate(q, "prepare_z", (q,)) for q in range(compiled.num_qubits)]
    last_q, last_c = {q: q for q in range(compiled.num_qubits)}, {}
    for name, qubits, clbits, extra_preds in order:
        qs = tuple(compiled.find_bit(q).index for q in qubits)
        cs = tuple(compiled.find_bit(c).index for c in clbits)
        preds = set(extra_preds)
        preds.update(last_q[q] for q in qs)
        preds.update(last_c[c] for c in cs if c in last_c)
        gid = len(gates)
        gates.append(Gate(gid, name, qs, tuple(sorted(preds)), cs))
        last_q.update(dict.fromkeys(qs, gid))
        last_c.update(dict.fromkeys(cs, gid))
    meta = dict(metadata or {})
    meta.update({"qiskit": importlib.metadata.version("qiskit"), "mqt_bench": importlib.metadata.version("mqt.bench"),
                 "pygridsynth": importlib.metadata.version("pygridsynth"), "optimization_level": 0,
                 "basis": BASIS[:-1], "rotation_error_total": error, "approximate_rotations": len(approximate),
                 "error_per_rotation": epsilon, "synthesis_seed": 0,
                 "toffoli": "Qiskit 2.2.3 standard exact decomposition; no arithmetic simplification",
                 "source_qasm_sha256": hashlib.sha256(canonical_qasm(qc).encode()).hexdigest(),
                 "source_hash_normalization": "custom gate identifiers renamed in declaration order",
                 "compiled_qasm_sha256": hashlib.sha256(qasm3.dumps(compiled).encode()).hexdigest()})
    if source_order:
        meta["instruction_order"] = "source"
    return Circuit(qc.name, qc.num_qubits, gates, meta), compiled


def read_qasm(path, *, source_order=False):
    text = Path(path).read_text()
    qc = qasm3.loads(text) if "OPENQASM 3" in text else qasm2.loads(text)
    # Qiskit assigns a process-global counter when a QASM file has no name.
    qc.name = Path(path).stem
    return compile_qiskit(qc, {"source": str(Path(path).resolve()), "family": "external"},
                          source_order=source_order)
