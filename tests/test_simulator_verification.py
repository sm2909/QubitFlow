"""Freeze gates for the study model and the diagnostic controller settings."""
from pathlib import Path

import pytest

from qubitflow.architecture import Geometry
from qubitflow.benchmarks import synthetic
from qubitflow.experiments import specs
from qubitflow.frontend import read_qasm
from qubitflow.model import Config
from qubitflow.simulator import Simulator
from qubitflow.validator import ValidationError, validate


# Figure 14 reference values, kept exclusively in tests. For Line-2 the
# explicit equal-bank reconstruction has a separate, deliberately visible total.
@pytest.mark.parametrize("width, point1, point2, line1, line2, figure_line2", [
    (433, 447, 456, 506, 512, 506),
    (280, 295, 294, 342, 338, 342),
    (260, 278, 270, 323, 312, 342),
    (127, 138, 150, 168, 162, 182),
    (400, 426, 426, 462, 480, 462),
    (60, 70, 78, 90, 84, 90),
    (143, 150, 168, 182, 180, 182),
])
def test_floorplans(width, point1, point2, line1, line2, figure_line2):
    for layout, banks, expected in [("point", 1, point1), ("point", 2, point2),
                                     ("line", 1, line1), ("line", 2, line2), ("line", 4, None)]:
        g = Geometry(width, Config(layout=layout, banks=banks, spare=0, placement="sequential"))
        area = len(g.coords)
        assert area == len(set(g.coords.values()))
        assert len(set(g.initial.values())) == width
        assert all(g.ports.values())
        if expected is not None:
            assert area == expected
        if layout == "line":
            assert abs(g.width - g.height) <= 1
            assert g.cr_height == g.height * max(1, banks // 2)
            assert area == banks*g.width*g.height + 2*g.cr_height
            assert width <= g.capacity*banks < width + banks*(g.width+1)
    # Figure 12(a) + equal near-square banks contradict this extracted endpoint.
    admissible = [(h, w) for h in range(3, figure_line2 // 2 + 1)
                  for w in (h-1, h, h+1) if 2*w*(h-1) >= width]
    assert all(2*h*(w+1) != figure_line2 for h, w in admissible)


@pytest.mark.parametrize("case", [s["case"] for s in specs("smoke")])
@pytest.mark.parametrize("layout", ["point", "line"])
def test_repeated_smoke_replay_and_elapsed_time(case, layout):
    runs = []
    for _ in range(2):
        result = Simulator(synthetic(case), Config(layout=layout), "lsqca").run()
        assert validate(result)["valid"]
        metrics = result["metrics"]
        assert metrics["active_beats"] + metrics["stall_beats"] == metrics["runtime_beats"]
        assert metrics["runtime_beats"] >= metrics["lower_bound"] >= 15 * metrics["t_count"]
        metrics.pop("scheduler_wall_seconds")
        runs.append(result)
    assert runs[0] == runs[1]


@pytest.mark.parametrize("field", ["lower_bound", "factory_lower_bound", "active_beats", "stall_beats"])
def test_reject_false_certificate(field):
    result = Simulator(synthetic("magic"), Config(), "lsqca").run()
    result["metrics"][field] += 1
    with pytest.raises(ValidationError):
        validate(result)


@pytest.mark.parametrize("correction", [1, 2])
@pytest.mark.parametrize("buffers", ["shared", "dedicated"])
def test_controller_diagnostics(correction, buffers):
    cfg = Config(layout="line", banks=2, factories=2, bank_lease="movement",
                 factory_buffers=buffers, t_correction_beats=correction)
    result = Simulator(synthetic("magic"), cfg, "lsqca").run()
    assert validate(result)["valid"]
    for kind, duration in [("factory", 15), ("t_mzz", 1), ("t_correct", correction)]:
        selected = [p for p in result["primitives"] if p["kind"] == kind]
        assert selected and all(p["end"]-p["start"] == duration for p in selected)


def test_qasm_import_identity(tmp_path):
    path = tmp_path / "single.qasm"
    path.write_text('OPENQASM 2.0; include "qelib1.inc"; qreg q[1]; h q[0];')
    assert read_qasm(path)[0].digest == read_qasm(path)[0].digest


def test_disk_backed_history_matches_memory(tmp_path, monkeypatch):
    scripts = Path(__file__).resolve().parents[1] / "reports" / "lsqca-reproduction" / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    from run_large_case import HistorySimulator, Records, replay

    monkeypatch.setattr(Records, "block_size", 4)
    circuit = synthetic("pressure")
    config = Config(layout="line")
    standard = Simulator(circuit, config, "lsqca").run()
    disk = HistorySimulator(circuit, config, tmp_path).run()
    assert list(disk["transactions"]) == standard["transactions"]
    assert list(disk["primitives"]) == standard["primitives"]
    assert replay(disk) == validate(standard)
