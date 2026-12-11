from __future__ import annotations

from dataclasses import asdict, dataclass, field
from collections import Counter
import hashlib
import json
from pathlib import Path


class ModelError(ValueError):
    pass


class Infeasible(ModelError):
    pass


@dataclass(frozen=True)
class Config:
    layout: str = "point"
    banks: int = 2
    registers: int = 2
    spare: int = 2  # per bank, before rectangular rounding
    distance: int = 15
    factories: int = 1
    factory_period: int = 15
    factory_cells: int = 176
    initial_magic: int = 0
    supply: str = "finite"
    reaction: int = 0
    budget: int | None = None
    placement: str = "round_robin"
    move_duration: int = 1
    label: str = "study_model"
    bank_shape: tuple[int, int] | None = None  # (rows, columns), including the scan cells

    bank_lease: str = "transaction"
    factory_buffers: str = "dedicated"
    t_correction_beats: int = 2

    def __post_init__(self):
        if self.bank_lease not in {"transaction", "movement"}:
            raise ModelError("invalid bank lease")
        if self.factory_buffers not in {"dedicated", "shared"}:
            raise ModelError("invalid factory buffer ownership")
        if type(self.t_correction_beats) is not int or self.t_correction_beats not in (1, 2):
            raise ModelError("T correction must be one expected beat or two taken-path beats")
        if self.layout not in {"point", "line"}:
            raise ModelError("layout must be point or line")
        if self.registers != 2:
            raise Infeasible("V1 has exactly two registers; expanded CR geometry is not implemented")
        if self.banks not in ({1, 2} if self.layout == "point" else {1, 2, 4}):
            raise Infeasible("unsupported bank geometry")
        if self.spare < 0 or self.distance < 3 or self.factories < 1:
            raise ModelError("invalid resource count")
        if self.bank_shape is not None:
            if (not isinstance(self.bank_shape, (list, tuple)) or len(self.bank_shape) != 2
                    or any(type(dimension) is not int for dimension in self.bank_shape)
                    or self.bank_shape[0] < 3 or self.bank_shape[1] < 2):
                raise ModelError("bank_shape requires at least three rows and two columns")
            object.__setattr__(self, "bank_shape", tuple(self.bank_shape))
        if self.factory_period < 1 or self.factory_cells < 1 or self.move_duration < 1 or self.reaction < 0:
            raise ModelError("invalid duration or footprint")
        if not 0 <= self.initial_magic <= 2 * self.factories:
            raise ModelError("initial magic exceeds buffer capacity")
        if self.supply not in {"finite", "idealized"} or self.placement not in {"round_robin", "sequential"}:
            raise ModelError("invalid supply or placement")
        if self.label not in {"study_model", "idealized_diagnostic", "reproduction"}:
            raise ModelError("invalid experiment label")
        if self.label == "reproduction":
            raise ModelError("numerical reproduction is not certified; use study_model and provenance metadata")
        if self.supply == "idealized":
            object.__setattr__(self, "label", "idealized_diagnostic")


DURATIONS = {"h": 3, "s": 2, "sdg": 2, "cx": 2, "t": 3, "tdg": 3,
             "x": 0, "y": 0, "z": 0, "id": 0, "reset": 0, "prepare_z": 0,
             "prepare_x": 0, "measure": 0}


@dataclass(frozen=True)
class Gate:
    id: int
    name: str
    qubits: tuple[int, ...]
    preds: tuple[int, ...] = ()
    clbits: tuple[int, ...] = ()


@dataclass
class Circuit:
    name: str
    nqubits: int
    gates: list[Gate]
    metadata: dict = field(default_factory=dict)

    def __post_init__(self):
        for i, g in enumerate(self.gates):
            if g.id != i or g.name not in DURATIONS or any(p >= i or p < 0 for p in g.preds):
                raise ModelError(f"invalid DAG gate {g}")
            if len(set(g.qubits)) != len(g.qubits) or any(q < 0 or q >= self.nqubits for q in g.qubits):
                raise ModelError("invalid operands")
            if len(g.qubits) != (2 if g.name == "cx" else 1):
                raise ModelError("invalid gate arity")
        # Never accept a hand-written DAG that omits conservative wire dependencies.
        last = {}
        for g in self.gates:
            for wire in [("q", q) for q in g.qubits] + [("c", c) for c in g.clbits]:
                if wire in last and last[wire] not in g.preds:
                    raise ModelError(f"missing wire dependency for gate {g.id}")
                last[wire] = g.id

    @property
    def digest(self):
        return hashlib.sha256(json.dumps(self.to_dict(), sort_keys=True).encode()).hexdigest()

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, data):
        return cls(data["name"], data["nqubits"], [Gate(g["id"], g["name"], tuple(g["qubits"]),
                   tuple(g["preds"]), tuple(g.get("clbits", []))) for g in data["gates"]], data.get("metadata", {}))

    def stats(self, t_correction_beats=2):
        depth, weighted = {}, {}
        for g in self.gates:
            depth[g.id] = 1 + max((depth[p] for p in g.preds), default=0)
            duration = 1 + t_correction_beats if g.name in {"t", "tdg"} else DURATIONS[g.name]
            weighted[g.id] = duration + max((weighted[p] for p in g.preds), default=0)
        counts = Counter(g.name for g in self.gates)
        return {"logical_qubits": self.nqubits, "gate_count": len(self.gates), "gate_counts": dict(counts),
                "t_count": counts["t"] + counts["tdg"], "dependency_depth": max(depth.values(), default=0),
                "dependency_lower_bound": max(weighted.values(), default=0)}

    def criticality(self):
        if hasattr(self, "_criticality"):
            return self._criticality
        values = [DURATIONS[g.name] for g in self.gates]
        for g in reversed(self.gates):
            for p in g.preds:
                values[p] = max(values[p], DURATIONS[self.gates[p].name] + values[g.id])
        self._criticality = values
        return values


@dataclass
class Primitive:
    kind: str
    start: int
    end: int
    parent: int | None
    qubits: list[int] = field(default_factory=list)
    resources: list[str] = field(default_factory=list)
    moves: list[list] = field(default_factory=list)  # [logical ID, source, destination]
    path: list[str] = field(default_factory=list)
    classical_deps: list[str] = field(default_factory=list)
    produces: str | None = None
    meta: dict = field(default_factory=dict)
    id: int = -1
    transaction: int = -1


@dataclass
class Plan:
    primitives: list[Primitive]
    locks: set[str]
    kind: str
    parent: int | None
    qubit: int | None = None
    prefetch: bool = False

    @property
    def end(self):
        return max(p.end for p in self.primitives)

    @property
    def start(self):
        return min(p.start for p in self.primitives)


def dump_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix == ".gz":
        import gzip
        with gzip.open(path, "wt") as stream:
            json.dump(data, stream, separators=(",", ":"), sort_keys=True)
            stream.write("\n")
    else:
        path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")


def load_json(path):
    path = Path(path)
    if path.suffix == ".gz":
        import gzip
        with gzip.open(path, "rt") as stream:
            return json.load(stream)
    return json.loads(path.read_text())
