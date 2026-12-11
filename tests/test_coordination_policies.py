from pathlib import Path

import pytest

from qubitflow.benchmarks import synthetic
from qubitflow.model import Config
from qubitflow.simulator import Simulator


@pytest.fixture
def study(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "research"))
    import run_coordination_study

    return run_coordination_study


def test_split_arms_toggle_one_combined_decision(study):
    for component in study.COMPONENTS:
        assert study.ARMS[f"combined_no_{component}"] == (
            "combined", {**study.COMBINED, component: False}
        )


@pytest.mark.parametrize("layout", ["point", "line"])
def test_joint_without_search_matches_combined(layout, study):
    config = Config(layout=layout, banks=2, spare=0, placement="sequential")
    circuit = synthetic("pressure")
    combined = Simulator(circuit, config, "combined", study.COMBINED).run()
    joint = Simulator(circuit, config, "joint", {**study.COMBINED, "lookahead": False}).run()
    assert joint["transactions"] == combined["transactions"]
    assert joint["primitives"] == combined["primitives"]


def test_policy_skips_load_planning_when_source_bank_is_locked(monkeypatch, study):
    sim = Simulator(synthetic("reuse"), Config(layout="line", banks=1), "combined", study.COMBINED)
    sim.locks["bank:0"] = 0
    monkeypatch.setattr(sim.planner, "load", lambda *args: pytest.fail("planned a locked load"))
    choice = sim.policy.default_choice(sim, sim.circuit.gates[0])
    assert sim.policy.demand(sim, choice) is None


def test_policy_skips_store_planning_when_writeback_operand_is_locked(monkeypatch):
    sim = Simulator(synthetic("reuse"), Config(layout="line", banks=1), "lsqca")
    sim.done.add(0)
    sim.writebacks.append((0, (0,)))
    sim.state.locations[0] = sim.geo.registers[0]
    sim.locks["q:0"] = 0
    monkeypatch.setattr(sim.planner, "stores", lambda *args: pytest.fail("planned a locked writeback"))
    assert sim.policy.decide(sim) is None
    assert sim.writebacks == [(0, (0,))]
