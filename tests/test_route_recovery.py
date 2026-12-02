"""Admission regression for a store arriving just before a reserved CNOT route."""
import importlib.util
from pathlib import Path

import pytest

from qubitflow.model import Circuit, Config, Gate
from qubitflow.simulator import Simulator
from qubitflow.validator import validate

path = Path(__file__).resolve().parents[1] / 'research' / 'route_recovery.py'
spec = importlib.util.spec_from_file_location('route_recovery', path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
RouteRecoverySimulator = module.RouteRecoverySimulator


def plans(simulator, destination):
    config = Config(layout='line', banks=4)
    circuit = Circuit('cross-bank arrival', 3, [Gate(0, 'cx', (0, 1))])
    sim = simulator(circuit, config, 'combined')
    geo = sim.geo
    sim.state.locations = {0:geo.registers[0], 1:'b0:0:0', 2:geo.registers[1]}
    sim.state.scan[3] = 0
    gate = sim.planner.builder(sim.state, 0, 0)
    gate.line_seek(3, 2)
    cells = [geo.registers[0], 'cr:0:0', 'b0:0:1', 'b0:0:0']
    for kind in ('cx_zz', 'cx_xx'):
        gate.emit(kind, 1, [0, 1], cells, meta={'ancilla':'cr:0:0'})
    store = sim.planner.builder(sim.state, 0, 0)
    route = store.empty_path(geo.registers[1], destination)
    assert route is not None
    store.move(2, route, 'store')
    return sim, gate.plan('gate'), store.plan('store', 2)


@pytest.mark.parametrize('move_first', [False, True])
@pytest.mark.parametrize('destination,admissible', [('b0:0:1', False), ('b0:2:1', True)])
def test_store_arrival_before_parity(move_first, destination, admissible):
    # Both legacy intervals are individually legal. The patch occupies its
    # destination after its arrival, exactly when the first parity check starts.
    for simulator, expected in [(Simulator, True), (RouteRecoverySimulator, admissible)]:
        sim, gate, store = plans(simulator, destination)
        first, second = (store, gate) if move_first else (gate, store)
        assert sim.commit(first)
        assert sim.free(second) == expected


def test_independent_replay_on_small_application():
    circuit = Circuit('small parity', 3, [
        Gate(0, 'h', (0,)), Gate(1, 'h', (1,)),
        Gate(2, 'cx', (0, 1), (0, 1)), Gate(3, 'cx', (1, 2), (2,)),
    ])
    sim = RouteRecoverySimulator(circuit, Config(layout='line', banks=4), 'combined')
    assert validate(sim.run())['valid']
