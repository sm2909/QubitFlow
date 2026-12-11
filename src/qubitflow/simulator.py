"""Event engine. Completions precede starts; reservations use [start, end)."""
from __future__ import annotations
from dataclasses import asdict
from copy import deepcopy
import time

from .architecture import Geometry, Planner, Snapshot
from .model import Circuit, Config, ModelError, Primitive


class Deadlock(RuntimeError):
    pass


class RunTimeout(TimeoutError):
    pass


class _RolloutSet:
    """Add-only view over a paused parent, with changes local to this branch."""
    def __init__(self, parent):
        self.parent = parent
        self.added = set()

    def __contains__(self, key):
        return key in self.added or key in self.parent

    def add(self, key):
        if key not in self.parent:
            self.added.add(key)

    def __len__(self):
        return len(self.parent) + len(self.added)


class _RolloutCounts:
    """Copy only the predecessor counts changed inside the planning window."""
    def __init__(self, parent):
        self.parent = parent
        self.changed = {}

    def __getitem__(self, key):
        if key in self.changed:
            return self.changed[key]
        return self.parent[key]

    def __setitem__(self, key, value):
        self.changed[key] = value


class Simulator:
    def __init__(self, circuit: Circuit, config=Config(), policy="combined", options=None):
        from .policies import Policy
        self.circuit, self.config = circuit, config
        self.geo = Geometry(circuit.nqubits, config)
        self.planner = Planner(self.geo)
        self.state = Snapshot(dict(self.geo.initial), dict(self.geo.scan), dict.fromkeys(range(circuit.nqubits), 0))
        self.policy = Policy(policy, options or {})
        self.now = 0
        self.done, self.dispatched = set(), set()
        self.ready_ids = {g.id for g in circuit.gates if not g.preds}
        self.pred_count = [len(g.preds) for g in circuit.gates]
        self.successors = [[] for _ in circuit.gates]
        self.uses = [[] for _ in range(circuit.nqubits)]
        for g in circuit.gates:
            for p in g.preds:
                self.successors[p].append(g.id)
            for q in g.qubits:
                self.uses[q].append(g.id)
        self.use_index = [0] * circuit.nqubits
        self.next_dispatch = 0
        self.gate_start, self.gate_end = {}, {}
        self.active = []  # transactions with primitive start/completion flags
        self.locks = {}
        self.calendar = {}
        self.trace = []
        self.transactions = []
        self.next_transaction = 0
        self.next_primitive = 0
        self.movement_count = 0
        self.inflight = {}
        self.last_use = dict.fromkeys(range(circuit.nqubits), -1)
        self.writebacks = []
        self.focus = None
        self.admitted_gate = None
        self.prefetched = set()
        self.prefetch_since_commit = 0
        self.used_prefetch = 0
        self.unused_prefetch = 0
        self.buffer = [False] * (2*config.factories)
        for i in range(config.initial_magic):
            self.buffer[i] = True
        if config.supply == "idealized":
            self.buffer = [True] * len(self.buffer)
        self.factory_due = [None] * config.factories
        self.factory_start = [None] * config.factories
        self.factory_dest = [None] * config.factories
        self.reserved_magic = set()
        self.waits = {"memory_wait_gate_beats": 0, "contention_wait_gate_beats": 0, "magic_wait_gate_beats": 0}
        self.register_integral = self.buffer_integral = 0
        self.active_beats = self.stall_beats = 0
        self.max_registers = self.max_buffers = 0
        self.truncations = 0
        self.candidates_evaluated = 0
        self.record_history = True
        self.wall_start = time.perf_counter()
        self._restart_factories()

    def clone(self, keep_history=True):
        # Static circuit and geometry are immutable during a run, so share them.
        memo = {id(self.circuit): self.circuit, id(self.geo): self.geo, id(self.planner): self.planner,
                id(self.successors): self.successors, id(self.uses): self.uses,
                id(self.ready_ids): self.ready_ids.copy()}
        if keep_history:
            if not self.record_history:
                raise ValueError("Cannot record a full schedule from a rollout")
            for name in ("done", "dispatched", "pred_count", "gate_start", "gate_end", "trace", "transactions"):
                value = getattr(self, name)
                memo[id(value)] = value.copy()
        else:
            # Search pauses the parent while expanding children. Siblings share
            # the same read-only base and cannot see each other's updates.
            memo[id(self.done)] = _RolloutSet(self.done)
            memo[id(self.dispatched)] = _RolloutSet(self.dispatched)
            memo[id(self.pred_count)] = _RolloutCounts(self.pred_count)
            for name in ("gate_start", "gate_end", "trace", "transactions"):
                value = getattr(self, name)
                memo[id(value)] = type(value)()
        if self.policy.critical is not None:
            memo[id(self.policy.critical)] = self.policy.critical
        result = deepcopy(self, memo)
        result.record_history = keep_history
        return result

    def ready(self, window=None):
        return [self.circuit.gates[i] for i in sorted(self.ready_ids) if window is None or i in window]

    def unfinished(self, limit=None, window=None):
        out = []
        indices = range(self.next_dispatch, len(self.circuit.gates)) if window is None else sorted(window)
        for index in indices:
            g = self.circuit.gates[index]
            if g.id not in self.dispatched:
                out.append(g)
                if limit is not None and len(out) >= limit:
                    break
        return out

    def is_lease(self, resource):
        return resource.startswith(("bank:", "q:")) or resource in self.geo.registers

    def free(self, plan):
        if any(r in self.locks for r in plan.locks if self.is_lease(r)):
            return False
        for p in plan.primitives:
            if p.start == p.end:
                continue
            for r in p.resources:
                if any(p.start < end and start < p.end for start,end in self.calendar.get(r,())):
                    return False
        return True

    def _restart_factories(self):
        if self.config.supply == "idealized":
            return
        for f in range(self.config.factories):
            if self.factory_due[f] is None:
                slots = range(2*f, 2*f+2)
                if self.config.factory_buffers == "shared":
                    slots = range(len(self.buffer))
                reserved = {slot for slot, due in zip(self.factory_dest, self.factory_due) if due is not None}
                dest = next((i for i in slots if not self.buffer[i] and i not in reserved), None)
                if dest is not None:
                    self.factory_dest[f] = dest
                    self.factory_start[f] = self.now
                    self.factory_due[f] = self.now + self.config.factory_period

    def _record(self, p):
        p.id = self.next_primitive
        self.next_primitive += 1
        if self.record_history:
            self.trace.append(p)
        self.movement_count += len(p.moves)

    def commit(self, plan):
        if not self.free(plan):
            return False
        tid = self.next_transaction
        self.next_transaction += 1
        tx = {"id": tid, "start": plan.start, "end": plan.end, "locks": sorted(plan.locks),
              "kind": plan.kind, "parent": plan.parent, "qubit": plan.qubit, "prefetch": plan.prefetch,
              "primitives": []}
        for p in plan.primitives:
            p.transaction = tid
            self._record(p)
            tx["primitives"].append(p.id)
            if "consume_magic" in p.meta:
                self.reserved_magic.add(p.meta["consume_magic"])
        if self.record_history:
            self.transactions.append(tx)
        for r in plan.locks:
            if self.is_lease(r):
                self.locks[r] = tid
        for p in plan.primitives:
            if p.end > p.start:
                for r in p.resources:
                    self.calendar.setdefault(r, []).append((p.start,p.end))
        bank_ends = {}
        if self.config.bank_lease == "movement":
            for primitive in plan.primitives:
                if primitive.kind in {"slide", "line_shift", "load", "store"}:
                    for cell in primitive.resources:
                        if cell in self.geo.bank_of:
                            bank_ends[f"bank:{self.geo.bank_of[cell]}"] = primitive.end
        self.active.append({"plan": plan, "tid": tid, "started": set(), "finished": set(),
                            "bank_ends": bank_ends})
        if plan.prefetch:
            self.prefetch_since_commit += 1
        elif ((self.policy.name == "joint" or self.policy.options.get("matched_search")) and self.focus is not None
              and plan.parent == self.focus.gate and plan.kind in {"load", "store", "scan"}
              and not any(gid == plan.parent for gid, _ in self.writebacks)):
            # Reserve the admitted demand target until dispatch. Replacing the
            # target at every transfer completion can repeat evict/load cycles.
            self.admitted_gate = plan.parent
        if plan.kind == "gate":
            self.admitted_gate = None
            self.prefetch_since_commit = 0
            self.dispatched.add(plan.parent)
            self.ready_ids.discard(plan.parent)
            while self.next_dispatch in self.dispatched:
                self.next_dispatch += 1
            for q in self.circuit.gates[plan.parent].qubits:
                self.use_index[q] += 1
            if self.record_history:
                self.gate_start[plan.parent] = plan.start
            for q in self.circuit.gates[plan.parent].qubits:
                self.last_use[q] = self.now
                if q in self.prefetched:
                    self.used_prefetch += 1
                    self.prefetched.remove(q)
            if self.policy.immediate_store or (self.focus is not None and self.focus.writeback):
                self.writebacks.append((plan.parent, tuple(self.circuit.gates[plan.parent].qubits)))
            self.focus = None
        if plan.kind == "store" and plan.qubit in self.prefetched:
            self.prefetched.remove(plan.qubit)
            self.unused_prefetch += 1
        self.process()
        return True

    def process(self):
        # Keep draining zero-duration instructions; list order preserves micro-dependencies.
        for f, due in enumerate(self.factory_due):
            if due is not None and due <= self.now:
                idx = self.factory_dest[f]
                if self.buffer[idx]:
                    raise ModelError("factory overflow")
                self.buffer[idx] = True
                self._record(Primitive("factory", self.factory_start[f], due, None,
                                       resources=[f"factory:{f}"], meta={"factory": f, "buffer": idx}))
                self.factory_due[f] = None
        self._restart_factories()
        occupied = set(self.state.locations.values())
        changed = True
        while changed:
            changed = False
            # Finish every previously started primitive before starting any new one.
            for a in self.active:
                for i, p in enumerate(a["plan"].primitives):
                    if i in a["started"] and i not in a["finished"] and p.end <= self.now:
                        for q, src, dst in p.moves:
                            if q not in self.inflight or self.inflight[q] != (src, dst):
                                raise ModelError("invalid in-flight completion")
                            if dst in occupied:
                                raise ModelError("occupied arrival")
                            self.state.locations[q] = dst
                            occupied.add(dst)
                            del self.inflight[q]
                        for b, scan in p.meta.get("scan_updates", {}).items():
                            self.state.scan[int(b)] = scan
                        for q, orientation in p.meta.get("orientation", {}).items():
                            self.state.orientations[int(q)] = orientation
                        if p.meta.get("logical_end"):
                            self.done.add(p.parent)
                            for successor in self.successors[p.parent]:
                                self.pred_count[successor] -= 1
                                if self.pred_count[successor] == 0:
                                    self.ready_ids.add(successor)
                            if self.record_history:
                                self.gate_end[p.parent] = p.end
                        a["finished"].add(i)
                        changed = True
            for a in self.active:
                for i, p in enumerate(a["plan"].primitives):
                    if i not in a["started"] and p.start <= self.now and (i == 0 or i-1 in a["finished"]):
                        for q, src, dst in p.moves:
                            if self.state.locations.get(q) != src:
                                raise ModelError("movement source changed under reservation")
                            del self.state.locations[q]
                            occupied.remove(src)
                            self.inflight[q] = (src, dst)
                        if "consume_magic" in p.meta:
                            idx = p.meta["consume_magic"]
                            if not self.buffer[idx]:
                                raise ModelError("magic underflow")
                            self.buffer[idx] = self.config.supply == "idealized"
                            self.reserved_magic.remove(idx)
                        a["started"].add(i)
                        changed = True
            for a in self.active:
                for bank, end in a["bank_ends"].items():
                    if end <= self.now and self.locks.get(bank) == a["tid"]:
                        del self.locks[bank]
            finished = [a for a in self.active if len(a["finished"]) == len(a["plan"].primitives)]
            for a in finished:
                for r in a["plan"].locks:
                    if self.locks.get(r) == a["tid"]:
                        del self.locks[r]
                if a["plan"].prefetch:
                    self.prefetched.add(a["plan"].qubit)
                self.active.remove(a)
                changed = True
        self._restart_factories()
        self.calendar = {r: [(s,e) for s,e in intervals if e > self.now]
                         for r,intervals in self.calendar.items() if any(e > self.now for s,e in intervals)}
        self.max_registers = max(self.max_registers, sum(register in occupied for register in self.geo.registers))
        self.max_buffers = max(self.max_buffers, sum(self.buffer))

    def next_event(self):
        times = [p.start for a in self.active for i, p in enumerate(a["plan"].primitives) if i not in a["started"] and p.start > self.now]
        times += [p.end for a in self.active for i, p in enumerate(a["plan"].primitives) if i not in a["finished"] and p.end > self.now]
        # Factory events cannot save a structural deadlock in a Clifford-only tail.
        times += [t for t in self.factory_due if t is not None and t > self.now]
        return min(times) if times else None

    def advance(self):
        nxt = self.next_event()
        if nxt is None:
            raise Deadlock(f"no legal progress at {self.now}; locations={self.state.locations}; locks={self.locks}; focus={self.focus}")
        dt = nxt - self.now
        if self.record_history:
            if any(len(a["started"]) > len(a["finished"]) for a in self.active):
                self.active_beats += dt
            else:
                self.stall_beats += dt
            self.register_integral += dt * sum(c in self.geo.registers for c in self.state.locations.values())
            self.buffer_integral += dt * sum(self.buffer)
            for g in self.ready():
                if g.name in {"t", "tdg"} and not any(self.buffer):
                    key = "magic_wait_gate_beats"
                elif any(f"q:{q}" in self.locks or f"bank:{self.geo.bank_of.get(self.state.locations.get(q))}" in self.locks for q in g.qubits):
                    key = "contention_wait_gate_beats"
                else:
                    key = "memory_wait_gate_beats"
                self.waits[key] += dt
        self.now = nxt
        self.process()
        if (self.policy.name == "joint" or self.policy.options.get("matched_search")) and self.admitted_gate is None:
            self.focus = None

    def step(self, window=None, forced=None):
        plan = self.policy.decide(self, window, forced)
        if plan is not None:
            self.commit(plan)
            return True
        complete = len(self.done) == len(self.circuit.gates) if window is None else all(i in self.done for i in window)
        if complete and not self.active and not self.writebacks:
            return False
        self.advance()
        return False

    def run(self, timeout=120, max_beats=10_000_000, window=None):
        goal = set(range(len(self.circuit.gates))) if window is None else set(window)
        while (len(self.done) != len(goal) if window is None else not all(i in self.done for i in goal)) or (window is None and (self.active or self.writebacks)):
            if time.perf_counter() - self.wall_start > timeout or self.now > max_beats:
                raise RunTimeout(f"run exceeded limit at beat {self.now}, {len(self.done)}/{len(goal)} gates complete")
            self.step(window)
        return self.result() if window is None else None

    def result(self):
        from collections import Counter
        kinds = Counter(p.kind for p in self.trace)
        metrics = {"runtime_beats": self.now, "runtime_ec_cycles": self.now*self.config.distance,
                   "loads": kinds["load"], "stores": kinds["store"],
                   "primitive_movements": sum(len(p.moves) for p in self.trace),
                   "displaced_states": sum(len(p.moves) for p in self.trace if p.kind in {"slide", "line_shift"}),
                   "prefetch_useful": self.used_prefetch, "prefetch_unused": self.unused_prefetch+len(self.prefetched),
                   "register_mean_occupancy": self.register_integral/max(1,self.now),
                   "buffer_mean_occupancy": self.buffer_integral/max(1,self.now),
                   "max_register_occupancy": self.max_registers, "max_buffer_occupancy": self.max_buffers,
                   "scheduler_wall_seconds": time.perf_counter()-self.wall_start,
                   "candidate_truncations": self.truncations, "candidates_evaluated": self.candidates_evaluated,
                   "active_beats": self.active_beats, "stall_beats": self.stall_beats,
                   **self.waits, **self.geo.accounting(), **self.circuit.stats(self.config.t_correction_beats)}
        if self.config.supply == "finite":
            t = metrics["t_count"]
            production_lb = max(0, (max(0,t-self.config.initial_magic)+self.config.factories-1)//self.config.factories)*self.config.factory_period
        else:
            production_lb = 0
        if metrics["t_count"]:
            # The last supplied state still needs delivery, parity, reaction, and correction.
            production_lb += self.config.move_duration + 1 + self.config.t_correction_beats + self.config.reaction
        metrics["factory_lower_bound"] = production_lb
        metrics["lower_bound"] = max(production_lb, metrics["dependency_lower_bound"])
        return {"schema": 2, "status": "completed", "label": self.config.label, "config": asdict(self.config),
                "policy": self.policy.name, "policy_options": self.policy.options, "circuit": self.circuit.to_dict(),
                "circuit_hash": self.circuit.digest, "metrics": metrics,
                "initial_locations": self.geo.initial, "final_locations": self.state.locations,
                "final_scan": self.state.scan, "final_orientations": self.state.orientations,
                "transactions": self.transactions, "primitives": [asdict(p) for p in self.trace],
                "gate_start": self.gate_start, "gate_end": self.gate_end}
