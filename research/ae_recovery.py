"""Export the MQT amplitude-estimation source fingerprint with its exact wire reversal.

Qiskit 2.2.3's QASM3 exporter tries to print the array argument of a
PermutationGate as a scalar. The frozen study compiler uses that export
only for the original-source fingerprint, after lowering and building the DAG.
Call generate_ae inside a dedicated experiment worker.
"""

import hashlib
from pathlib import Path
from unittest.mock import patch

from qiskit.circuit.library import PermutationGate
from qiskit.synthesis import synth_permutation_basic

from qubitflow import benchmarks, frontend


def exportable_ae_source(circuit):
    """Make a fingerprint-only copy with the AE bit reversal written as SWAPs."""
    output = circuit.copy_empty_like()
    reversals = 0
    for instruction in circuit.data:
        gate = instruction.operation
        if not isinstance(gate, PermutationGate):
            output.append(instruction)
            continue
        pattern = gate.pattern.tolist()
        if pattern != list(reversed(range(circuit.num_qubits - 1))):
            raise ValueError(f"Unexpected amplitude-estimation permutation: {pattern}")
        # This is the same synthesis Qiskit's PermutationGate uses in its
        # own _qasm_decomposition. Verify wire labels in O(n), even for AE16.
        swaps = synth_permutation_basic(gate.pattern)
        labels = list(range(len(pattern)))
        for swap in swaps.data:
            if swap.operation.name != "swap":
                raise ValueError("Permutation synthesis returned a non-SWAP gate")
            a, b = (swaps.find_bit(q).index for q in swap.qubits)
            labels[a], labels[b] = labels[b], labels[a]
        if labels != pattern:
            raise ValueError("Exported SWAPs disagree with the original wire map")
        output.compose(swaps, instruction.qubits, inplace=True)
        reversals += 1
    if reversals != 1:
        raise ValueError(f"Expected one amplitude-estimation reversal, found {reversals}")
    return output


def generate_ae(family, size, seed=0, *, source_qasm_path=None):
    """Use the pinned generator and frozen compiler. Only fingerprint export differs."""
    if family != "ae" or size not in {4, 8, 16} or seed != 0:
        raise ValueError("Recovery only covers the registered MQT amplitude-estimation inputs")
    canonical = frontend.canonical_qasm

    def export_source(source):
        text = canonical(exportable_ae_source(source))
        if source_qasm_path is not None:
            Path(source_qasm_path).write_bytes(text.encode())
        return text

    with patch.object(frontend, "canonical_qasm", export_source):
        circuit, compiled = benchmarks.generate(family, size, seed)
    circuit.metadata["source_hash_normalization"] += (
        "; original MQT AE evaluation-register reversal represented by verified exact "
        "SWAPs for source serialization"
    )
    circuit.metadata["source_export_adapter_sha256"] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    return circuit, compiled
