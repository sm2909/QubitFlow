"""Regenerate the tiny-case certificates using the frozen study source."""
import json
from pathlib import Path

from qubitflow.exact import solve
from qubitflow.benchmarks import synthetic
from qubitflow.experiments import source_digest
from qubitflow.model import Circuit, Config, Gate, dump_json
from qubitflow.validator import validate

ROOT = Path(__file__).resolve().parents[1] / 'artifacts' / 'research'


def main():
    source = source_digest()
    state = json.loads((ROOT / 'execution.json').read_text())
    if source != state['source_hash']:
        raise RuntimeError('Certificate source differs from study source')
    circuits = {
        'parallel': Circuit('parallel_clifford', 2, [Gate(0, 'h', (0,)), Gate(1, 's', (1,))]),
        'serial': Circuit('serial_clifford', 1, [Gate(0, 'h', (0,)), Gate(1, 's', (0,), (0,))]),
        'magic': Circuit('one_t', 1, [Gate(0, 't', (0,))]),
        'tiny': synthetic('tiny'),
    }
    for name, circuit in circuits.items():
        for layout in ['point', 'line']:
            result = solve(circuit, Config(layout=layout), timeout=30)
            result['source_hash'] = source
            result['validation'] = validate(result['schedule'])
            dump_json(ROOT / 'certificates' / f'{name}-{layout}.json', result)
            print(name, layout, result['status'], result['optimum_beats'], flush=True)


if __name__ == '__main__':
    main()
