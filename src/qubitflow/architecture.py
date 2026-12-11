"""Explicit patch geometry and side-effect-free SAM primitive planning.

The planner uses legal one-beat slides and empty-path long moves (LSQCA Fig. 4).
Point access paths are deterministic sliding-puzzle routes, not scalar distances.
"""
from __future__ import annotations
from collections import deque, OrderedDict
from dataclasses import dataclass, replace
from copy import deepcopy
from functools import wraps
import math

from .model import Config, Infeasible, ModelError, Plan, Primitive


def bfs(start, goal, neighbors, allowed=lambda _: True):
    queue, prev = deque([start]), {start: None}
    while queue:
        u = queue.popleft()
        if goal(u):
            path = []
            while u is not None:
                path.append(u)
                u = prev[u]
            return path[::-1]
        for v in neighbors(u):
            if v not in prev and allowed(v):
                prev[v] = u
                queue.append(v)
    return None


class Geometry:
    def __init__(self, nqubits: int, config: Config):
        self.config, self.nqubits = config, nqubits
        per = math.ceil(nqubits / config.banks) + config.spare
        if config.bank_shape is not None:
            self.height, self.width = config.bank_shape
        elif config.layout == "point":
            self.width = max(2, math.ceil(math.sqrt(per + 1)))
            self.height = max(3, math.ceil((per + 1) / self.width))
        else:
            self.width = max(2, math.ceil(math.sqrt(per)))
            self.height = max(3, math.ceil(per / self.width) + 1)

        if config.layout == "point":
            self.capacity = self.width * self.height - 1
            self.cr_height = 3
        else:
            self.capacity = self.width * (self.height - 1)
            self.cr_height = self.height * max(1, config.banks // 2)
        if self.capacity < per:
            raise Infeasible("bank shape cannot fit the data and requested spare capacity")
        self.coords, self.bank_of, self.rc = {}, {}, {}
        self.banks = []
        for b in range(config.banks):
            cells = []
            for r in range(self.height):
                for c in range(self.width):
                    cell = f"b{b}:{r}:{c}"
                    y = (r - self.height // 2 + 1 if config.layout == "point"
                         else r + (b // 2) * self.height)
                    x = -self.width + c if b % 2 == 0 else 2 + c
                    self.coords[cell], self.bank_of[cell], self.rc[cell] = (x, y), b, (r, c)
                    cells.append(cell)
            self.banks.append(cells)
        self.cr = []
        for r in range(self.cr_height):
            for c in range(2):
                cell = f"cr:{r}:{c}"
                self.coords[cell] = (c, r)
                self.cr.append(cell)
        self.registers = ["cr:0:1", f"cr:{self.cr_height-1}:1"]
        inverse = {xy: c for c, xy in self.coords.items()}
        self.neighbors = {}
        for cell, (x, y) in self.coords.items():
            self.neighbors[cell] = sorted(inverse[p] for p in [(x-1,y), (x+1,y), (x,y-1), (x,y+1)] if p in inverse)
        self._bank_neighbors = {
            cell: tuple(neighbor for neighbor in self.neighbors[cell] if self.bank_of.get(neighbor) == bank)
            for cell, bank in self.bank_of.items()
        }
        self.ports = {b: [c for c in cells if any(v in self.cr for v in self.neighbors[c])]
                      for b, cells in enumerate(self.banks)}
        self.initial, self.scan = {}, {}
        slots = []
        for b, cells in enumerate(self.banks):
            if config.layout == "point":
                col = self.width-1 if b % 2 == 0 else 0
                scan = f"b{b}:{self.height//2}:{col}"
                self.scan[b] = scan
                slots.append([c for c in cells if c != scan])
            else:
                self.scan[b] = self.height // 2
                slots.append([c for c in cells if self.rc[c][0] != self.scan[b]])
        counts = [0] * config.banks
        for q in range(nqubits):
            b = q % config.banks if config.placement == "round_robin" else min(q // math.ceil(nqubits/config.banks), config.banks-1)
            self.initial[q] = slots[b][counts[b]]
            counts[b] += 1
        budget = self.accounting()
        if config.budget is not None and budget["physical_qubits"] > config.budget:
            raise Infeasible(f"requires {budget['physical_qubits']} physical qubits; budget is {config.budget}")

    def accounting(self):
        cfg = self.config
        sam = cfg.banks * self.width * self.height
        scan = cfg.banks * (1 if cfg.layout == "point" else self.width)
        cr = len(self.cr)
        # Ports and routes within SAM/CR are shared cell identities, counted once.
        components = {"storage": sam-scan, "scan": scan, "registers": 2, "cr_aux_ports_routes": cr-2,
                      "factories": cfg.factory_cells * cfg.factories, "magic_buffers": 2*cfg.factories,
                      "factory_ports": cfg.factories, "delivery_route": 1, "magic_injection_buffer": 1}
        cells = sum(components.values())
        return {"components_cells": components, "total_cells": cells, "physical_qubits": cells * 2*cfg.distance**2,
                "physical_per_cell": 2*cfg.distance**2, "memory_density_factory_excluding": self.nqubits/(sam+cr),
                "allocated_storage_capacity": sam-scan, "spare_storage_actual": sam-scan-self.nqubits,
                "sam_shape_per_bank": [self.height, self.width], "cr_shape": [self.cr_height, 2],
                "physically_budgeted": cfg.supply == "finite"}

    def bank_neighbors(self, cell):
        return self._bank_neighbors[cell]


@dataclass
class Snapshot:
    locations: dict[int, str]
    scan: dict
    orientations: dict[int, int]

    def copy(self):
        return Snapshot(dict(self.locations), dict(self.scan), dict(self.orientations))


def _freeze(value):
    if isinstance(value, (list, tuple, range)):
        return tuple(_freeze(v) for v in value)
    if isinstance(value, dict):
        return tuple(sorted((k, _freeze(v)) for k, v in value.items()))
    return value


def _copy_plan(plan, offset):
    if isinstance(plan, list):
        return [_copy_plan(p, offset) for p in plan]
    primitives = [replace(p, start=p.start+offset, end=p.end+offset,
                          qubits=list(p.qubits), resources=list(p.resources),
                          moves=[list(m) for m in p.moves], path=list(p.path),
                          classical_deps=list(p.classical_deps), meta=deepcopy(p.meta),
                          id=-1, transaction=-1) for p in plan.primitives]
    return replace(plan, primitives=primitives, locks=set(plan.locks))


def cached_plan(now_position):
    """Memoize pure geometry plans at time zero; return owned, shifted copies."""
    def decorate(method):
        @wraps(method)
        def wrapper(self, snapshot, *args, **kwargs):
            if not self.cache_limit:
                return method(self, snapshot, *args, **kwargs)
            args, kwargs = list(args), dict(kwargs)
            if len(args) > now_position:
                now = args[now_position]; args[now_position] = 0
            else:
                now = kwargs['now']; kwargs['now'] = 0
            key = (method.__name__, tuple(sorted(snapshot.locations.items())), tuple(sorted(snapshot.scan.items())),
                   tuple(sorted(snapshot.orientations.items())), _freeze(args), _freeze(kwargs))
            if key in self._cache:
                self.cache_hits += 1
                plan = self._cache.pop(key)
                self._cache[key] = plan
            else:
                self.cache_misses += 1
                plan = method(self, snapshot, *args, **kwargs)
                self._cache[key] = plan
                if len(self._cache) > self.cache_limit:
                    self._cache.popitem(last=False)
            return _copy_plan(plan, now)
        return wrapper
    return decorate


class Planner:
    def __init__(self, geometry: Geometry):
        self.geo, self.cfg = geometry, geometry.config
        self.cache_limit = 2048
        self._cache = OrderedDict()
        self.cache_hits = self.cache_misses = 0

    def builder(self, snapshot, now, parent):
        return Builder(self, snapshot, now, parent)

    @cached_plan(2)
    def load(self, snapshot, q, register, now, parent=None, prefetch=False):
        b = self.geo.bank_of.get(snapshot.locations[q])
        if b is None or register in snapshot.locations.values():
            raise ModelError("load requires a stored state and a free register")
        if self.cfg.layout == "point":
            builder = self.builder(snapshot, now, parent)
            path = builder.empty_path(snapshot.locations[q], register)
            if path is not None:
                builder.move(q, path, "load")
                return builder.plan("load", q, prefetch)
        candidates = []
        for port in ([None] if self.cfg.layout == "line" else self.geo.ports[b]):
            builder = self.builder(snapshot, now, parent)
            if self.cfg.layout == "line":
                builder.line_seek(b, self.geo.rc[snapshot.locations[q]][0])
            else:
                builder.point_route(q, lambda c: c == port,
                                    stop=lambda: builder.empty_path(builder.s.locations[q], register) is not None)
            src = builder.s.locations[q]
            path = builder.empty_path(src, register)
            if path is not None:
                builder.move(q, path, "load")
                candidates.append(builder.plan("load", q, prefetch))
        if not candidates:
            raise ModelError("no empty delivery route")
        return min(candidates, key=lambda p: (p.end, repr(p.primitives)))

    @cached_plan(1)
    def stores(self, snapshot, q, now, parent=None, limit=2, banks=None):
        plans = []
        for b in (range(self.cfg.banks) if banks is None else banks):
            occupied = set(snapshot.locations.values())
            holes = [c for c in self.geo.banks[b] if c not in occupied]
            bank_plans = []
            if self.cfg.layout == "line":
                scan = snapshot.scan[b]
                # A store spends one beat moving, after at most one shift per
                # row between the hole and the scan. Rank by that exact cost.
                ranked_holes = sorted((abs(self.geo.rc[cell][0] - scan), cell)
                                      for cell in holes if self.geo.rc[cell][0] != scan)
            elif len(holes) <= 1:
                continue
            else:
                ranked_holes = [(0, cell) for cell in holes]
            for steps, hole in ranked_holes:
                if (self.cfg.layout == "line" and limit > 0 and len(bank_plans) >= limit
                        and now + steps * self.cfg.move_duration > bank_plans[limit - 1].end):
                    break
                try:
                    if self.cfg.layout == "line":
                        builder = self.builder(snapshot, now, parent)
                        builder.line_seek(b, self.geo.rc[hole][0])
                        path = builder.empty_path(builder.s.locations[q], hole)
                    else:
                        # Preserve the canonical nearest port when reachable.
                        # If another resident patch blocks its CR entrance, route
                        # the hole to the next port before giving up this store.
                        ports = self.geo.ports[b]
                        nearest = bfs(hole, lambda c: c in ports, self.geo.bank_neighbors)
                        if nearest is None:
                            continue
                        def routes():
                            yield nearest
                            yield from sorted(
                                (bfs(hole, lambda c: c == port, self.geo.bank_neighbors)
                                 for port in ports if port != nearest[-1]),
                                key=lambda route: (len(route), route))

                        path = None
                        for route in routes():
                            builder = self.builder(snapshot, now, parent)
                            for src, dst in zip(route, route[1:]):
                                other = builder.occupant(dst)
                                if other is not None:
                                    builder.move(other, [dst, src], "slide")
                            path = builder.empty_path(builder.s.locations[q], route[-1])
                            if path is not None:
                                break
                    if path is None:
                        continue
                    builder.move(q, path, "store")
                    plan = builder.plan("store", q)
                    plan.primitives[-1].meta["store_bank"] = b
                    bank_plans.append(plan)
                except ModelError:
                    continue
            unique = {}
            for p in sorted(bank_plans, key=lambda p: (p.end, repr(p.primitives))):
                key = repr([(x.moves, x.path) for x in p.primitives])
                unique.setdefault(key, p)
            plans.extend(list(unique.values())[:limit])
        return sorted(plans, key=lambda p: (p.end, repr(p.primitives)))

    def access(self, snapshot, q, now, parent):
        builder = self.builder(snapshot, now, parent)
        b = self.geo.bank_of.get(snapshot.locations[q])
        if b is None:
            return builder
        if self.cfg.layout == "line":
            builder.line_seek(b, self.geo.rc[snapshot.locations[q]][0])
        else:
            target = snapshot.locations[q]
            holes = [c for c in self.geo.banks[b] if builder.occupant(c) is None]
            paths = [bfs(h, lambda c: c in self.geo.bank_neighbors(target), self.geo.bank_neighbors,
                         lambda c: c != target) for h in holes]
            path = min((p for p in paths if p), key=lambda p: (len(p), p))
            for a, c in zip(path, path[1:]):
                other = builder.occupant(c)
                if other is not None:
                    builder.move(other, [c, a], "slide")
        return builder

    def prepare_parity(self, snapshot, q, now, parent):
        if self.cfg.layout == "line":
            return self.access(snapshot, q, now, parent)

        builder = self.builder(snapshot, now, parent)
        bank = self.geo.bank_of.get(snapshot.locations[q])
        if bank is not None:
            # Fig. 12(c) permits surgery as soon as the target has an empty
            # path to CR, even when it is still inside the bank.
            ports = self.geo.ports[bank]
            builder.point_route(q, lambda cell: cell in ports,
                                stop=lambda: builder.path_to_cr(q) is not None)
            if builder.path_to_cr(q) is None:
                alternatives = []
                for port in ports:
                    if port == builder.s.locations[q]:
                        continue
                    alternative = self.builder(snapshot, now, parent)
                    alternative.point_route(q, lambda cell: cell == port,
                                            stop=lambda: alternative.path_to_cr(q) is not None)
                    if alternative.path_to_cr(q) is not None:
                        alternatives.append(alternative)
                if not alternatives:
                    raise ModelError("no empty parity route to CR")
                builder = min(alternatives, key=lambda option: option.now)
        return builder

    @cached_plan(1)
    def single(self, snapshot, gate, now, mode="memory"):
        q = gate.qubits[0]
        if gate.name in {"h", "s", "sdg"}:
            builder = self.access(snapshot, q, now, gate.id)
            builder.single_gate(gate)
        else:
            builder = self.builder(snapshot, now, gate.id)
            builder.emit(gate.name, 0, gate.qubits, [snapshot.locations[q]], meta={"logical_end": True})
        return builder.plan("gate", q)

    @cached_plan(1)
    def cx(self, snapshot, gate, now, memory_q=None):
        builder = (self.builder(snapshot, now, gate.id) if memory_q is None
                   else self.prepare_parity(snapshot, memory_q, now, gate.id))
        qs = gate.qubits
        locs = [builder.s.locations[q] for q in qs]
        if memory_q is None and any(c not in self.geo.registers for c in locs):
            raise ModelError("CX operands must be resident or explicitly memory-accessible")
        if memory_q is not None:
            other = qs[0] if qs[1] == memory_q else qs[1]
            if builder.s.locations[other] not in self.geo.registers:
                raise ModelError("in-memory CX requires the other operand in CR")
        # Two parity measurements with a temporary ancilla in an allocated CR auxiliary cell.
        free = [c for c in self.geo.cr if c not in builder.s.locations.values()]
        if not free:
            raise ModelError("no CNOT ancilla")
        chosen = None
        for ancilla in free:
            paths = [builder.empty_path(loc, ancilla) for loc in locs]
            if all(paths):
                chosen = (ancilla, paths)
                break
        if chosen is None:
            raise ModelError("no parity path")
        ancilla, paths = chosen
        resources = set(locs + [ancilla])
        for path in paths:
            resources.update(path)
        # Restore orientation locally before boundary-sensitive parity checks.
        for q in qs:
            if builder.s.orientations[q]:
                builder.rotate(q, resources)
        token = f"g{gate.id}:zz"
        builder.emit("cx_zz", 1, qs, resources, produces=token, meta={"ancilla": ancilla})
        token2 = f"g{gate.id}:xx"
        builder.emit("cx_xx", 1, qs, resources, deps=[token], produces=token2, meta={"ancilla": ancilla})
        builder.emit("cx_correct", self.cfg.reaction, qs, resources, deps=[token2], meta={"logical_end": True})
        return builder.plan("gate")

    @cached_plan(1)
    def t_gate(self, snapshot, gate, now, buffer_index):
        q = gate.qubits[0]
        builder = self.prepare_parity(snapshot, q, now, gate.id)
        if self.cfg.layout == "point":
            route = builder.path_to_cr(q)
        else:
            loc = builder.s.locations[q]
            routes = (builder.empty_path(loc, destination) for destination in self.geo.cr
                      if builder.occupant(destination) is None)
            route = next((path for path in routes if path is not None), None)
        if route is None:
            raise ModelError("no magic parity route")
        # Charged delivery route and injection patch are separate from the two application registers.
        res = set(route + ["magic:injection", "magic:route", f"magic:buffer:{buffer_index}",
                           f"magic:port:{buffer_index//2}"])
        builder.emit("magic_deliver", self.cfg.move_duration, [], res,
                     meta={"consume_magic": buffer_index})
        if builder.s.orientations[q]:
            builder.rotate(q, res)
        token = f"g{gate.id}:magic_mzz"
        builder.emit("t_mzz", 1, [q], res, produces=token)
        builder.emit("reaction", self.cfg.reaction, [q], res, deps=[token])
        builder.emit("t_correct", self.cfg.t_correction_beats, [q], res, deps=[token], meta={"logical_end": True, "gate": gate.name})
        return builder.plan("gate", q)


class Builder:
    def __init__(self, planner, snapshot, now, parent):
        self.planner, self.geo, self.cfg = planner, planner.geo, planner.cfg
        self.s, self.now, self.parent = snapshot.copy(), now, parent
        self.primitives = []
        self.locks = set()
        self.occupants = {cell: q for q, cell in self.s.locations.items()}

    def occupant(self, cell):
        return self.occupants.get(cell)

    def empty_path(self, src, dest):
        return bfs(src, lambda c: c == dest, lambda c: self.geo.neighbors[c],
                   lambda c: c == src or c not in self.occupants)

    def emit(self, kind, duration, qs, resources, moves=None, path=None, deps=None, produces=None, meta=None):
        resources = set(resources)
        for c in list(resources):
            if c in self.geo.bank_of and kind in {"slide", "line_shift", "load", "store"}:
                self.locks.add(f"bank:{self.geo.bank_of[c]}")
        resources.update(f"q:{q}" for q in qs)
        self.locks.update(resources)
        p = Primitive(kind, self.now, self.now+duration, self.parent, list(qs), sorted(resources),
                      moves or [], path or [], deps or [], produces, meta or {})
        self.primitives.append(p)
        self.now += duration
        return p

    def move(self, q, path, kind):
        src, dest = path[0], path[-1]
        if self.s.locations[q] != src or any(self.occupant(c) is not None for c in path[1:]):
            raise ModelError("movement would copy/overwrite a logical state")
        if any(b not in self.geo.neighbors[a] for a, b in zip(path, path[1:])):
            raise ModelError("disconnected movement path")
        p = self.emit(kind, self.cfg.move_duration, [q], path, [[q, src, dest]], path)
        self.s.locations[q] = dest
        del self.occupants[src]
        self.occupants[dest] = q
        if self.cfg.layout == "point":
            for b in {self.geo.bank_of[c] for c in [src, dest] if c in self.geo.bank_of}:
                scan = self.s.scan[b]
                if scan == dest:
                    new = (src if self.geo.bank_of.get(src) == b else
                           min(c for c in self.geo.banks[b] if self.occupant(c) is None))
                    self.s.scan[b] = new
                    p.meta.setdefault("scan_updates", {})[str(b)] = new

    def line_seek(self, b, target_row):
        scan = self.s.scan[b]
        while abs(scan-target_row) > 1:
            row = scan + (1 if target_row > scan else -1)
            moves, cells = [], []
            for col in range(self.geo.width):
                src, dest = f"b{b}:{row}:{col}", f"b{b}:{scan}:{col}"
                cells.extend([src, dest])
                q = self.occupant(src)
                if q is not None:
                    moves.append([q, src, dest])
            self.emit("line_shift", self.cfg.move_duration, [m[0] for m in moves], cells, moves,
                      meta={"bank": b, "from_row": row, "to_row": scan, "scan_updates": {str(b): row}})
            for q, src, dest in moves:
                self.s.locations[q] = dest
                del self.occupants[src]
                self.occupants[dest] = q
            scan = row
            self.s.scan[b] = row

    def path_from_holes(self, destination, excluded):
        if self.occupant(destination) is None:
            return [destination]
        distance = {destination: 0}
        queue = deque([destination])
        holes = []
        while queue:
            cell = queue.popleft()
            if holes and distance[cell] > distance[holes[0]]:
                break
            if self.occupant(cell) is None:
                holes.append(cell)
                continue
            for neighbor in self.geo.bank_neighbors(cell):
                if neighbor != excluded and neighbor not in distance:
                    distance[neighbor] = distance[cell] + 1
                    queue.append(neighbor)
        if not holes:
            return None
        path = [min(holes)]
        while path[-1] != destination:
            current = path[-1]
            path.append(next(neighbor for neighbor in self.geo.bank_neighbors(current)
                             if distance.get(neighbor) == distance[current] - 1))
        return path

    def path_to_cr(self, q):
        start = self.s.locations[q]
        return bfs(start, lambda cell: cell != start and cell in self.geo.cr, self.geo.neighbors.__getitem__,
                   lambda cell: self.occupant(cell) is None)

    def point_route(self, q, goal, stop=None):
        # Distances to the port let the next target step turn a corner when
        # moving the hole around the target is cheaper than continuing straight.
        location = self.s.locations[q]
        route = bfs(location, goal, self.geo.bank_neighbors)
        if not route:
            raise ModelError("no Point-SAM path")
        row, column = self.geo.rc[route[-1]]

        def distance(cell):
            r, c = self.geo.rc[cell]
            return abs(r - row) + abs(c - column)

        while location != route[-1] and not (stop is not None and stop()):
            remaining = distance(location)
            paths = (
                self.path_from_holes(neighbor, location)
                for neighbor in self.geo.bank_neighbors(location)
                if distance(neighbor) < remaining
            )
            path = min((candidate for candidate in paths if candidate), key=lambda p: (len(p), p), default=None)
            if path is None:
                raise ModelError("scan cell cannot reach target neighbor")
            for earlier, later in zip(path, path[1:]):
                other = self.occupant(later)
                if other is not None:
                    self.move(other, [later, earlier], "slide")
            self.move(q, [location, path[-1]], "slide")
            location = path[-1]

    def rotate(self, q, resources):
        self.emit("rotate", 3, [q], resources, meta={"orientation": {str(q): 0}})
        self.s.orientations[q] = 0

    def single_gate(self, gate):
        q = gate.qubits[0]
        loc = self.s.locations[q]
        aux = next((c for c in self.geo.neighbors[loc] if self.occupant(c) is None), None)
        if aux is None:
            raise ModelError("no adjacent auxiliary patch")
        if gate.name in {"s", "sdg"} and self.s.orientations[q]:
            self.rotate(q, [loc, aux])
        # Full 3-beat H includes orientation restoration, as in Fig. 4(c).
        self.emit(gate.name, 3 if gate.name == "h" else 2, [q], [loc, aux],
                  meta={"logical_end": True, "orientation": {str(q): 0}})
        self.s.orientations[q] = 0

    def plan(self, kind, q=None, prefetch=False):
        if not self.primitives:
            raise ModelError("empty primitive plan")
        return Plan(self.primitives, self.locks, kind, self.parent, q, prefetch)
