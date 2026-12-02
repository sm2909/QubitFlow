import hashlib
from unittest.mock import patch

import numpy as np
from mqt.bench.benchmarks import ae
from qiskit.quantum_info import Operator

from qubitflow import benchmarks, frontend
from research.ae_recovery import exportable_ae_source, generate_ae


def test_small_ae_exact_source_and_frozen_compilation(tmp_path):
    source = ae.create_circuit(4)
    exported = exportable_ae_source(source)
    np.testing.assert_allclose(
        Operator(source.remove_final_measurements(inplace=False)).data,
        Operator(exported.remove_final_measurements(inplace=False)).data,
        atol=1e-12, rtol=0,
    )
    # Supply a dummy source fingerprint to expose the exact original lowered
    # gate sequence and stored DAG despite the original exporter's TypeError.
    with patch.object(frontend, "canonical_qasm", return_value="fingerprint-control"):
        original, _ = benchmarks.generate("ae", 4)
    path = tmp_path / "source.qasm"
    recovered, _ = generate_ae("ae", 4, source_qasm_path=path)
    repeated, _ = generate_ae("ae", 4)
    assert recovered.gates == original.gates
    assert recovered.metadata["compiled_qasm_sha256"] == original.metadata["compiled_qasm_sha256"]
    assert recovered.metadata["source_qasm_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert recovered.digest == repeated.digest
