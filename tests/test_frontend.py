import math
import numpy as np
import pytest
from qiskit import QuantumCircuit
from qiskit.quantum_info import Operator
from qubitflow.frontend import compile_qiskit, synthesize
from qubitflow.benchmarks import generate, pilot_manifest
from qubitflow.model import ModelError


def phase_error(a,b):
    phase=np.vdot(a.flatten(),b.flatten())
    return np.linalg.norm(a-b*np.exp(-1j*np.angle(phase)),ord=2)


@pytest.mark.parametrize('angle',[math.pi/8,-math.pi/16,0.2])
def test_synthesis_semantics(angle):
    qc=QuantumCircuit(1);qc.rz(angle,0)
    assert phase_error(Operator(qc).data,Operator(synthesize(angle,1e-8)).data)<1e-8


def test_toffoli_semantics_and_preservation():
    qc=QuantumCircuit(3);qc.ccx(0,1,2)
    c,compiled=compile_qiskit(qc)
    assert Operator(qc).equiv(Operator(compiled))
    assert c.stats()['t_count']==7
    assert c.stats()['gate_count']>3


def test_wire_dependencies_and_classical_writes():
    qc=QuantumCircuit(2,1)
    qc.h(0);qc.measure(0,0);qc.measure(1,0);qc.reset(0);qc.x(0)
    c,_=compile_qiskit(qc)
    measurements=[g for g in c.gates if g.name=='measure']
    assert measurements[0].id in measurements[1].preds
    assert all(g.id>p for g in c.gates for p in g.preds)


def test_dynamic_rejection():
    qc=QuantumCircuit(1,1);qc.measure(0,0)
    with qc.if_test((qc.clbits[0],True)): qc.x(0)
    with pytest.raises(ModelError,match='dynamic'):compile_qiskit(qc)


@pytest.mark.parametrize('family,size,width',[('cdkm',4,10),('hrs',2,9),('parallel_cdkm',2,20),('ghz',16,16),('graphstate',16,16),('qft',4,4)])
def test_mqt_widths_and_provenance(family,size,width):
    circuit,_=generate(family,size)
    assert circuit.nqubits==width
    assert circuit.metadata['mqt_bench']=='2.0.1'
    assert circuit.metadata['source_qasm_sha256']
    assert circuit.metadata['optimization_level']==0


def test_graph_seeds_reproducible():
    a,_=generate('graphstate',16,0);b,_=generate('graphstate',16,0);c,_=generate('graphstate',16,1)
    assert a.digest==b.digest and a.digest!=c.digest


def test_manifest():
    manifest=pilot_manifest()
    assert len(manifest)==45
    assert len([m for m in manifest if m['family']=='graphstate'])==30


def test_exact_clifford_rotations_do_not_consume_magic():
    qc=QuantumCircuit(1)
    qc.rz(math.pi/2,0);qc.rz(-math.pi/2,0);qc.rz(math.pi,0)
    circuit,compiled=compile_qiskit(qc)
    assert circuit.stats()['t_count']==0
    assert Operator(qc).equiv(Operator(compiled))
    assert circuit.stats()['gate_counts']['s']==1
    assert circuit.stats()['gate_counts']['sdg']==1


def test_hrs_reproducibility_ignores_qiskit_gate_name_counters():
    a,_=generate('hrs',2)
    b,_=generate('hrs',2)
    assert a.digest==b.digest


def test_catalogue_parameter_binding_matches_mqt(monkeypatch):
    import numpy as np
    from qubitflow import benchmarks
    from mqt.bench.benchmarks.qaoa import create_circuit
    monkeypatch.setattr(benchmarks,'compile_qiskit',lambda qc,metadata:(metadata,qc))
    a,qc=benchmarks.generate('qaoa',4)
    b,again=benchmarks.generate('qaoa',4)
    assert not qc.parameters and qc==again and a==b
    rng=np.random.default_rng(10)
    expected={str(p):float(rng.uniform(0,2*np.pi)) for p in create_circuit(4).parameters}
    assert a['parameter_binding']['values']==expected
    assert a['generator_arguments']['seed']==10



def test_source_order_preserves_gate_order_and_toffoli_semantics():
    qc = QuantumCircuit(4)
    qc.x(3)
    qc.ccx(0, 1, 2)
    qc.h(3)
    circuit, compiled = compile_qiskit(qc, source_order=True)

    assert circuit.metadata['instruction_order'] == 'source'
    assert circuit.gates[4].name == 'x'
    assert circuit.gates[4].qubits == (3,)
    assert circuit.gates[-1].name == 'h'
    assert circuit.gates[-1].preds == (4,)
    assert circuit.stats()['t_count'] == 7
    assert np.allclose(Operator(qc).data, Operator(compiled).data)
