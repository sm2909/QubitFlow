"""Diagnose and rerun the four-bank Line-SAM CNOT route sensitivity.

On graphstate_32_s6, the frozen combined scheduler admitted store 154 at
beat 57. Its patch arrived at b0:2:2 at beat 58, after transaction 153 had
reserved a route via that cell for its first parity measurement at beat 58.
The original validator rejected the disconnected route. The recovery class
checks future occupancy on admission, including in joint search rollouts.

The command-line diagnostic uses the frozen simulator. Run it from the
project root with PYTHONPATH=src. It only prints a diagnostic record.
"""
import argparse
from collections import defaultdict
from dataclasses import asdict
import json
from pathlib import Path

from qubitflow.model import Circuit, Config, load_json
from qubitflow.simulator import Simulator
from qubitflow.validator import ValidationError, validate


def connected(geometry, check, locations):
    """Can both present operands use empty reserved cells to reach the ancilla?"""
    ancilla = check.meta['ancilla']
    empty = set(check.resources).difference(locations.values())
    if ancilla not in empty:
        return False
    reached = {ancilla}
    pending = [ancilla]
    while pending:
        cell = pending.pop()
        for neighbor in geometry.neighbors[cell]:
            if neighbor in empty and neighbor not in reached:
                reached.add(neighbor)
                pending.append(neighbor)
    return all(q in locations and locations[q] in check.resources
               and any(cell in reached for cell in geometry.neighbors[locations[q]])
               for q in check.qubits)


class RouteRecoverySimulator(Simulator):
    """Supplemental scheduler for the four-bank Line-SAM sensitivity.

    An in-flight patch is absent from the planning snapshot. A transaction
    can also hold shifts that have yet to start. Project the committed and
    candidate moves onto each future CNOT parity start before accepting an
    overlap. Both admission orders (move then CNOT, or CNOT then move) matter.
    The frozen independent validator remains the authority on emitted traces.
    """
    def __init__(self, circuit, config, policy, options=None):
        if (config.layout, config.banks) != ('line', 4):
            raise ValueError('Route recovery is scoped to four-bank Line-SAM')
        super().__init__(circuit, config, policy, options)

    def free(self, plan):
        if not super().free(plan):
            return False
        if not self.active:
            return True
        ongoing = [(primitive, index in transaction['started'])
                   for transaction in self.active
                   for index, primitive in enumerate(transaction['plan'].primitives)
                   if index not in transaction['finished']]
        parity = {'cx_zz', 'cx_xx'}
        if not ((any(p.kind in parity for p in plan.primitives) and any(p.moves for p, _ in ongoing))
                or (any(p.kind in parity and not started for p, started in ongoing)
                    and any(p.moves for p in plan.primitives))):
            return True
        arrivals, departures, checks = defaultdict(list), defaultdict(list), defaultdict(list)
        for primitive, started in [*ongoing, *((p, False) for p in plan.primitives)]:
            if primitive.moves:
                arrivals[primitive.end].extend(primitive.moves)
                if not started:
                    departures[primitive.start].extend(primitive.moves)
            if primitive.kind in parity and not started:
                checks[primitive.start].append(primitive)
        locations = dict(self.state.locations)
        for time in sorted(set(arrivals) | set(departures) | set(checks)):
            for q, _, destination in arrivals[time]:
                locations[q] = destination
            # An arriving patch occupies its destination even when the movement
            # reservation ended at this beat. Simultaneous positive-duration
            # uses of a departure cell are already excluded by the calendar.
            if any(not connected(self.geo, check, locations) for check in checks[time]):
                return False
            for q, _, _ in departures[time]:
                locations.pop(q, None)
        return True


def departure_history(result, cells, now, tx):
    return [
        {key: primitive[key] for key in ('id', 'transaction', 'kind', 'start', 'end', 'moves')}
        for primitive in result['primitives']
        if primitive['transaction'] != tx['id']
        and primitive['start'] <= now and primitive['end'] >= tx['start']
        and any(src in cells or dst in cells for _, src, dst in primitive['moves'])
    ]


def failure_context(result, error):
    tb = error.__traceback__
    while tb is not None:
        if tb.tb_frame.f_code.co_name == '_validate':
            state = tb.tb_frame.f_locals
            p, tx = state['p'], state['tx']
            cells = set(p['resources']) & set(state['geo'].coords)
            return {'error': str(error), 'time': state['now'], 'primitive': p,
                    'transaction': tx, 'checked_operand': state.get('q'),
                    'occupants': {q:c for q,c in state['locations'].items() if c in cells},
                    'reachable': sorted(state.get('reachable', ())),
                    'other_moves': departure_history(result, cells, state['now'], tx),
                    'own_moves': [prim['moves'] for prim in result['primitives']
                                  if prim['transaction']==tx['id'] and prim['moves']]}
        tb = tb.tb_next
    raise error


def diagnose(circuit_path):
    circuit = Circuit.from_dict(load_json(circuit_path))
    config = Config(layout='line', banks=4)
    result = Simulator(circuit, config, 'combined').run(timeout=14400)
    try:
        validate(result)
    except ValidationError as error:
        print(json.dumps({'circuit': str(circuit_path), 'config': asdict(config),
                          'diagnostic': failure_context(result, error)}, indent=2), flush=True)
        return
    print(json.dumps({'circuit':str(circuit_path),'status':'replay_passed'}))


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('circuits', type=Path, nargs='+')
    for path in parser.parse_args().circuits:
        diagnose(path)
