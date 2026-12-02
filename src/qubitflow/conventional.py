"""Conflict-free conventional floorplan from LSQCA Section VI-A."""

from collections import deque
import heapq
import time

from .model import DURATIONS, Circuit, ModelError
from .simulator import RunTimeout


def simulate_conventional(circuit: Circuit, *, factories: int = 1, factory_period: int = 15,
                          timeout: float = 120) -> dict:
    """Run a dependency-driven schedule with finite magic-state production.

    The conventional floorplan has no routing conflicts. A ready Clifford gate
    starts immediately. A ready T gate starts when a state is available, using
    declared instruction order to break ties among the waiting T gates.
    """
    if factories < 1 or factory_period < 1:
        raise ModelError("positive factory count and period required")

    deadline = time.monotonic() + timeout
    successors = [[] for _ in circuit.gates]
    remaining = [len(gate.preds) for gate in circuit.gates]
    for gate in circuit.gates:
        for predecessor in gate.preds:
            successors[predecessor].append(gate.id)

    ready = deque()
    awaiting_magic = []
    active = []
    factory_completions = [factory_period] * factories
    capacity = 2 * factories
    factory_states = 0
    magic_gates = {"t", "tdg"}
    completed = 0
    beat = 0
    peak_stored = 0

    def admit(gate_id):
        if circuit.gates[gate_id].name in magic_gates:
            heapq.heappush(awaiting_magic, gate_id)
        else:
            ready.append(gate_id)

    for gate in circuit.gates:
        if remaining[gate.id] == 0:
            admit(gate.id)

    while completed < len(circuit.gates):
        if time.monotonic() > deadline:
            raise RunTimeout(f"conventional schedule exceeded limit at beat {beat}")

        while active and active[0][0] == beat:
            _, finished = heapq.heappop(active)
            completed += 1
            for successor in successors[finished]:
                remaining[successor] -= 1
                if remaining[successor] == 0:
                    admit(successor)

        while factory_completions and factory_completions[0] == beat:
            heapq.heappop(factory_completions)
            factory_states += 1
        peak_stored = max(peak_stored, factory_states)

        while ready:
            gate_id = ready.popleft()
            duration = DURATIONS[circuit.gates[gate_id].name]
            heapq.heappush(active, (beat + duration, gate_id))

        while factory_states and awaiting_magic:
            gate_id = heapq.heappop(awaiting_magic)
            factory_states -= 1
            duration = DURATIONS[circuit.gates[gate_id].name]
            heapq.heappush(active, (beat + duration, gate_id))

        # Reserve a buffer slot for every state in production.
        while (len(factory_completions) < factories
               and factory_states + len(factory_completions) < capacity):
            heapq.heappush(factory_completions, beat + factory_period)

        if completed < len(circuit.gates):
            next_gate = active[0][0] if active else float("inf")
            next_factory = factory_completions[0] if factory_completions else float("inf")
            beat = min(next_gate, next_factory)
            if beat == float("inf"):
                raise ModelError("conventional schedule cannot progress")

    stats = circuit.stats()
    instructions = sum(count for name, count in stats["gate_counts"].items() if DURATIONS[name])
    return {
        "schema": 1,
        "status": "completed",
        "layout": "conventional",
        "factory_count": factories,
        "factory_period": factory_period,
        "circuit_hash": circuit.digest,
        "metrics": {
            **stats,
            "runtime_beats": beat,
            "timed_logical_instructions": instructions,
            "cpi": beat / instructions if instructions else None,
            "data_and_aux_cells": 2 * circuit.nqubits,
            "memory_density_factory_excluding": 0.5 if circuit.nqubits else None,
            "max_buffer_occupancy": peak_stored,
        },
    }
