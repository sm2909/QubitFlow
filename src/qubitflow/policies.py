"""Deterministic baselines and bounded, event-aware receding-horizon search."""
from __future__ import annotations
from dataclasses import dataclass, replace
from itertools import product
import time

from .model import ModelError

POLICIES = ["lsqca", "demand_lru", "demand_fnu", "prefetch_lru", "prefetch_fnu", "dag_lru", "dag_fnu", "max_unlock", "combined", "joint"]


@dataclass(frozen=True)
class Choice:
    gate: int
    mode: str = "resident"
    reverse: bool = False
    store_rank: int = 0
    bank: int | None = None
    writeback: bool = False
    prefetch: bool = False
    jit: bool = False

    @property
    def key(self):
        return (self.gate, self.mode, self.reverse, self.store_rank, -1 if self.bank is None else self.bank,
                self.writeback, self.prefetch, self.jit)


class Policy:
    def __init__(self, name, options=None):
        if name not in POLICIES:
            raise ModelError(f"unknown policy {name}")
        self.name, self.options = name, options or {}
        self.immediate_store = name == "lsqca" or not self.options.get("retention", True)
        self.fnu = name in {"demand_fnu", "prefetch_fnu", "dag_fnu", "combined", "joint"} and self.options.get("eviction", True)
        self.prefetch = name in {"prefetch_lru", "prefetch_fnu", "combined", "joint"} and self.options.get("prefetch", True)
        self.reorder = name in {"dag_lru", "dag_fnu", "max_unlock", "combined", "joint"} and self.options.get("reordering", True)
        self.critical = None

    def ranked(self, sim, window=None):
        if not self.reorder:
            upcoming = sim.unfinished(1, window)
            return upcoming if upcoming and upcoming[0].id in sim.ready_ids else []
        ready = sim.ready(window)
        if self.critical is None:
            self.critical = sim.circuit.criticality()
        if self.name == "max_unlock":
            def key(g):
                missing = [q for q in g.qubits if sim.state.locations.get(q) not in sim.geo.registers]
                unlock = sum(1 for h in ready if set(h.qubits) <= set(missing) | {q for q,c in sim.state.locations.items() if c in sim.geo.registers})
                movement = sum(self.load_cost(sim,q,g.id) for q in missing)
                return (-unlock, movement, -self.critical[g.id], g.id)
            return sorted(ready, key=key)
        return sorted(ready, key=lambda g: (-self.critical[g.id], g.id))

    def load_cost(self, sim, q, parent):
        if q not in sim.state.locations:
            return 10**9
        if sim.state.locations[q] in sim.geo.registers:
            return 0
        costs = []
        for reg in sim.geo.registers:
            if reg in sim.state.locations.values():
                continue
            try:
                costs.append(sim.planner.load(sim.state,q,reg,sim.now,parent).end-sim.now)
            except ModelError:
                pass
        return min(costs, default=10**9)

    def default_choice(self, sim, g):
        # Mixed mode uses a resident operand plus an in-memory operand when possible.
        return Choice(g.id, "mixed" if self.name in {"lsqca", "combined", "joint"} else "resident",
                      prefetch=self.prefetch, writeback=self.immediate_store)

    def safe(self, sim, call):
        try:
            plan = call()
            return plan if sim.free(plan) else None
        except (ModelError, KeyError, ValueError):
            return None

    def evict(self, sim, protected, choice, parent):
        eligible = [q for q,c in sim.state.locations.items() if c in sim.geo.registers and q not in protected
                    and f"q:{q}" not in sim.locks and c not in sim.locks]
        if self.fnu:
            def next_use(q):
                return sim.uses[q][sim.use_index[q]] if sim.use_index[q] < len(sim.uses[q]) else float("inf")
            eligible.sort(key=lambda q: (-next_use(q), q))
        else:
            eligible.sort(key=lambda q: (sim.last_use[q], q))
        for q in eligible:
            plans = sim.planner.stores(sim.state,q,sim.now,parent,
                                      banks=None if choice.bank is None else [choice.bank])
            if not self.options.get("placement", True):
                plans = sim.planner.stores(sim.state,q,sim.now,parent,banks=[sim.geo.bank_of[sim.geo.initial[q]]])
            available = [p for p in plans if sim.free(p)]
            if available:
                return available[min(choice.store_rank,len(available)-1)]
        return None

    def demand(self, sim, choice):
        g = sim.circuit.gates[choice.gate]
        if any(p not in sim.done for p in g.preds) or any(q not in sim.state.locations or f"q:{q}" in sim.locks for q in g.qubits):
            return None
        if g.name in {"t", "tdg"}:
            idx = next((i for i,v in enumerate(sim.buffer) if v and i not in sim.reserved_magic), None)
            if idx is None:
                # Scan preparation is independent of factory production and may overlap it.
                q = g.qubits[0]
                if sim.state.locations[q] in sim.geo.bank_of:
                    def prepare():
                        builder = sim.planner.prepare_parity(sim.state, q, sim.now, g.id)
                        return builder.plan("scan", q)
                    return self.safe(sim,prepare)
                return None
            return self.safe(sim, lambda: sim.planner.t_gate(sim.state,g,sim.now,idx))
        if g.name != "cx":
            return self.safe(sim, lambda: sim.planner.single(sim.state,g,sim.now))
        resident = [q for q in g.qubits if sim.state.locations[q] in sim.geo.registers]
        if len(resident) == 2:
            return self.safe(sim, lambda: sim.planner.cx(sim.state,g,sim.now))
        if len(resident) == 1 and choice.mode == "mixed":
            memory_q = next(q for q in g.qubits if q not in resident)
            plan = self.safe(sim, lambda: sim.planner.cx(sim.state,g,sim.now,memory_q))
            if plan:
                return plan
        missing = [q for q in g.qubits if q not in resident]
        if choice.reverse:
            missing.reverse()
        if self.name == "lsqca" and not resident:
            missing.sort(key=lambda q: (self.load_cost(sim,q,g.id),q))
        free = [r for r in sim.geo.registers if r not in sim.state.locations.values() and r not in sim.locks]
        if not free:
            return self.evict(sim, set(g.qubits),choice,g.id)
        for q in missing:
            plans = [self.safe(sim, lambda r=r: sim.planner.load(sim.state,q,r,sim.now,g.id)) for r in free]
            plans = [p for p in plans if p]
            if plans:
                return min(plans, key=lambda p:(p.end,repr(p.primitives)))
        return None

    def do_prefetch(self, sim, choice, window=None, protect=True):
        if not choice.prefetch:
            return None
        if (self.name == "joint" or self.options.get("max_prefetch_per_commit") == 1) and sim.prefetch_since_commit >= 1:
            return None
        free = [r for r in sim.geo.registers if r not in sim.state.locations.values() and r not in sim.locks]
        if not free:
            return None
        horizon = self.options.get("prefetch_horizon",4)*sim.config.registers
        future = sim.unfinished(horizon,window)
        demand_qs = set(sim.circuit.gates[choice.gate].qubits) if protect else set()
        # Reserve admission space for every still-missing demanded operand.
        need = sum(sim.state.locations.get(q) not in sim.geo.registers and q not in sim.inflight for q in demand_qs)
        if len(free) <= need:
            return None
        seen = set()
        for g in future:
            for q in g.qubits:
                if q in seen or q in demand_qs or q in sim.prefetched or q not in sim.state.locations:
                    continue
                seen.add(q)
                if sim.state.locations[q] in sim.geo.registers:
                    continue
                for r in free:
                    plan = self.safe(sim, lambda: sim.planner.load(sim.state,q,r,sim.now,g.id,True))
                    if plan:
                        if choice.jit:
                            # JIT only when a committed gate gives a concrete predicted-use boundary.
                            due = max((a["plan"].end for a in sim.active if a["plan"].kind == "gate"),default=sim.now)
                            shift = max(0,due-plan.end)
                            for p in plan.primitives:
                                p.start += shift
                                p.end += shift
                        return plan
        return None

    def decide(self, sim, window=None, forced=None):
        # Immediate writeback is a real movement, and can overlap an independent bank.
        for gid, qs in list(sim.writebacks):
            if gid not in sim.done:
                continue
            resident = [q for q in qs if sim.state.locations.get(q) in sim.geo.registers]
            if not resident:
                sim.writebacks.remove((gid,qs))
                continue
            for q in resident:
                plans = sim.planner.stores(sim.state,q,sim.now,gid)
                for p in plans:
                    if sim.free(p):
                        return p
            return None
        if sim.focus is None:
            ranked = self.ranked(sim,window)
            if not ranked:
                future = sim.unfinished(1,window)
                if future and self.prefetch:
                    return self.do_prefetch(sim, Choice(future[0].id, prefetch=True), window, protect=False)
                return None
            if forced is not None:
                sim.focus = forced
            elif self.name == "joint" and self.options.get("lookahead", True) and ranked[0].name not in {"prepare_z", "prepare_x", "reset", "measure", "x", "y", "z", "id"}:
                sim.focus = self.search(sim,window)
            else:
                # Skip temporarily blocked independent gates, preserving declared order when fixed.
                for g in ranked:
                    choice = self.default_choice(sim,g)
                    plan = self.demand(sim, choice)
                    if plan is not None:
                        sim.focus = choice
                        return plan
                sim.focus = self.default_choice(sim, ranked[0])
                return self.do_prefetch(sim, sim.focus, window) if self.prefetch else None
        plan = self.demand(sim,sim.focus)
        if plan:
            return plan
        return self.do_prefetch(sim,sim.focus,window) if self.prefetch else None

    def candidates(self, sim, window):
        ranked = self.ranked(sim,window)
        if not ranked:
            return []
        baseline = self.default_choice(sim,ranked[0])
        choices = [baseline]
        for g in ranked:
            choices.append(self.default_choice(sim,g))
        for g in ranked:
            if g.name != "cx":
                continue
            needs_eviction = any(c in sim.geo.registers and q not in g.qubits for q,c in sim.state.locations.items())
            banks = [None] + list(range(sim.config.banks)) if needs_eviction and self.options.get("placement",True) else [None]
            ranks = [0,1] if needs_eviction else [0]
            for bank in banks:
                choices.append(replace(self.default_choice(sim,g),bank=bank))
            for mode, reverse, rank, bank, wb, pf, jit in product(["mixed","resident"],[False,True] if self.options.get("arbitration",True) else [False],ranks,banks,
                    [False,True] if self.options.get("retention",True) else [True],
                    [False,True] if self.prefetch else [False],[False,True] if self.prefetch else [False]):
                if jit and not pf:
                    continue
                choices.append(Choice(g.id,mode,reverse,rank,bank,wb,pf,jit))
        unique = list(dict.fromkeys(choices))
        limit = self.options.get("candidate_limit",32)
        if len(unique) <= limit:
            return unique
        sim.truncations += len(unique)-limit
        # Preserve the baseline, each ready gate, and each explicit bank first.
        selected = [baseline]
        represented_gates = {baseline.gate}
        represented_banks = set()
        for choice in unique:
            if len(selected) >= limit:
                break
            if choice.gate not in represented_gates or (choice.bank is not None and choice.bank not in represented_banks):
                selected.append(choice)
                represented_gates.add(choice.gate)
                if choice.bank is not None:
                    represented_banks.add(choice.bank)
        estimates = {}
        def estimate(choice):
            key = (choice.gate,choice.mode,choice.reverse,choice.bank,choice.store_rank)
            if key not in estimates:
                plan = self.demand(sim,choice)
                estimates[key] = plan.end if plan is not None else float("inf")
            return estimates[key], choice.key
        remaining = sorted((c for c in unique if c not in selected),key=estimate)
        return selected + remaining[:max(0,limit-len(selected))]

    def search(self, sim, outer_window=None):
        horizon = self.options.get("horizon",8)*sim.config.registers
        window_ids = [g.id for g in sim.unfinished(horizon, outer_window)]
        window_ids += [a["plan"].parent for a in sim.active if a["plan"].kind == "gate"
                       and a["plan"].parent not in sim.done
                       and (outer_window is None or a["plan"].parent in outer_window)]
        window = set(sorted(window_ids)[:horizon])
        if not window:
            return self.default_choice(sim,self.ranked(sim,outer_window)[0])
        initial_candidates = self.candidates(sim,window)
        if len(initial_candidates) == 1:
            return initial_candidates[0]
        beam = [(sim,None)]
        width = self.options.get("beam_width",4)
        depth = self.options.get("depth",2)
        best = None
        for level in range(depth):
            branches = []
            for node, first in beam:
                for choice in self.candidates(node,window):
                    sim.candidates_evaluated += 1
                    trial = node.clone(keep_history=False)
                    trial.policy = Policy("combined",{**self.options,"max_prefetch_per_commit":1})
                    trial.focus = choice
                    trial.wall_start = time.perf_counter()
                    try:
                        steps = 0
                        while choice.gate not in trial.dispatched:
                            trial.step(window)
                            steps += 1
                            if steps > 2000:
                                raise ModelError("candidate made no bounded progress")
                        continuation = trial.clone(keep_history=False)
                        continuation.wall_start = time.perf_counter()
                        continuation.run(timeout=self.options.get("rollout_timeout",float("inf")),window=window)
                        score = (continuation.now, continuation.movement_count, (first or choice).key, choice.key)
                        branches.append((score,trial,first or choice))
                    except TimeoutError:
                        # A runtime limit must fail the run, never alter the candidate set.
                        raise
                    except (ModelError, RuntimeError):
                        continue
            if not branches:
                break
            branches.sort(key=lambda item:item[0])
            best = branches[0][2]
            beam = [(trial,first) for _,trial,first in branches[:width]]
        if best is None:
            return self.default_choice(sim,self.ranked(sim,outer_window)[0])
        return best
