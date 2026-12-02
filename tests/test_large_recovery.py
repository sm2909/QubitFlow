"""Tiny equivalence and limit tests for the supplemental large-case adapter."""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'research'))
from large_recovery import CompactCircuit, LargeSimulator, replay, write_schedule
from qubitflow.benchmarks import synthetic
from qubitflow.model import Circuit, Config, load_json
from qubitflow.simulator import Simulator, RunTimeout
from qubitflow.validator import validate


@pytest.mark.parametrize(('case', 'layout', 'policy'), [
    ('magic', 'point', 'combined'), ('tiny', 'line', 'joint'),
    ('reuse', 'point', 'combined'), ('overlap', 'line', 'lsqca'),
])
def test_identical_schedule_and_independent_replay(case, layout, policy, tmp_path):
    original_circuit = synthetic(case)
    extended_circuit = CompactCircuit.from_dict(original_circuit.to_dict())
    assert extended_circuit.digest == original_circuit.digest
    assert extended_circuit.stats() == original_circuit.stats()
    cfg = Config(layout=layout)
    reference = Simulator(original_circuit, cfg, policy).run()
    observed = LargeSimulator(extended_circuit, cfg, policy).run()
    assert replay(observed) == validate(reference)
    path = tmp_path / 'schedule.json.gz'
    write_schedule(path, observed)
    serialized = load_json(path)
    assert validate(serialized) == validate(reference)
    del reference['metrics']['scheduler_wall_seconds']
    del serialized['metrics']['scheduler_wall_seconds']
    assert serialized == json.loads(json.dumps(reference))


def test_window_can_start_beyond_old_absolute_limit():
    circuit = synthetic('tiny')
    frozen = Simulator(circuit, Config(), 'combined')
    extended = LargeSimulator(circuit, Config(), 'combined')
    for sim in (frozen, extended):
        sim.now = 10_000_001
    with pytest.raises(RunTimeout):
        frozen.run(window={0})
    extended.run(window={0})
    assert 0 in extended.done


def test_streamed_digest_includes_metadata_and_unicode():
    circuit = Circuit('unit θ', 1, [], {'values':['é', 1e-7, {'phase':0.5}]})
    compact = CompactCircuit.from_dict(circuit.to_dict())
    assert compact.digest == circuit.digest


@pytest.mark.parametrize(('statuses','expected_code','expected_state'), [
    (['waiting_for_memory','completed'], 0, 'completed'),
    (['failed'], 2, 'incomplete'),
    (['waiting_for_memory'], 75, 'paused_for_memory'),
])
def test_driver_reports_waits_and_exit_status(tmp_path, monkeypatch, statuses, expected_code, expected_state):
    from types import SimpleNamespace
    import large_recovery as runner
    monkeypatch.setattr(runner.sys, 'platform', 'linux')
    monkeypatch.setattr(runner.os, 'getpriority', lambda *_: 15)
    monkeypatch.setattr(runner, 'PROJECT', tmp_path)
    monkeypatch.setattr(runner, 'OUT', tmp_path / 'artifacts' / 'large_recovery')
    batch = tmp_path / 'batch'
    cache = batch / 'circuits'
    cache.mkdir(parents=True)
    (cache / 'shor_18_s0.json').touch()
    monkeypatch.setattr(runner, 'input_batch', lambda _: batch)
    replies = iter(statuses)
    monkeypatch.setattr(runner, 'run_attempt', lambda *_: {'status':next(replies)})
    monkeypatch.setattr(runner.time, 'sleep', lambda _: None)
    args = SimpleNamespace(instances=['shor18'], policies=['joint'], layouts=['point'],
                           headroom_wait_minutes=0 if expected_code == 75 else 1)
    assert runner.driver(args) == expected_code
    assert json.loads((runner.OUT / 'driver_status.json').read_text())['status'] == expected_state
