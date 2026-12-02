"""Enumerate the best of the two measured initial mappings on each V1 application.

The oracle observes both completed runtimes on the same input. This retrospective
result measures the opportunity within the two tested choices; it supplies no
prediction for an unseen input. Ties retain the default round-robin mapping.
"""
import argparse
from collections import Counter, defaultdict
import csv
from dataclasses import asdict
import hashlib
import io
import json
from pathlib import Path
import sys

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / 'src'))
from qubitflow.model import Config

EXPERIMENTS = {'round_robin': 'main', 'sequential': 'sequential_placement'}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_candidate(rows, batch, instance, spec, layout, policy, mapping, source):
    if len(rows) != 1:
        return {'status': 'missing' if not rows else 'duplicate'}
    row = rows[0]
    run_id = row['run_id']
    candidate = {'run_id': run_id, 'circuit_hash': row.get('circuit_hash', '')}
    config = asdict(Config(layout=layout, placement=mapping))
    identity = {'circuit': candidate['circuit_hash'], 'config': config, 'policy': policy,
                'options': {}, 'experiment': EXPERIMENTS[mapping], 'source_hash': source}
    if (row['instance'] != instance or row['family'] != spec['family']
            or row['seed'] != str(spec['seed']) or json.loads(row['config_json']) != config
            or json.loads(row['options_json']) != {}
            or run_id != digest(json.dumps(identity, sort_keys=True).encode())[:20]):
        return {**candidate, 'status': 'identity_mismatch'}
    if row['status'] != 'completed':
        return {**candidate, 'status': row['status']}
    schedule = Path('schedules') / (run_id + '.json.gz')
    if (row.get('validated') != 'True' or row.get('schedule') != str(schedule)
            or not (batch / schedule).is_file()):
        return {**candidate, 'status': 'unverified_schedule'}
    beats, qubits = int(row['runtime_beats']), int(row['physical_qubits'])
    if beats <= 0 or qubits <= 0:
        return {**candidate, 'status': 'invalid_metric'}
    return {**candidate, 'status': 'validated', 'runtime_beats': beats, 'physical_qubits': qubits}


def choose(instance, spec, layout, policy, candidates):
    row = {'family': spec['family'], 'size': spec['size'], 'seed': spec['seed'],
           'instance': instance, 'layout': layout, 'policy': policy}
    for name, candidate in candidates.items():
        for field in ('status', 'run_id', 'circuit_hash', 'runtime_beats', 'physical_qubits'):
            row[f'{name}_{field}'] = candidate.get(field, '')
    row.update(pair_status='incomplete', selected_mapping='', selected_run_id='',
               selected_runtime_beats='', tied='', saved_beats_vs_default='',
               speedup_vs_default='', runtime_reduction_pct='')
    default, alternate = candidates['round_robin'], candidates['sequential']
    if any(c['status'] != 'validated' for c in candidates.values()):
        return row
    if (default['circuit_hash'], default['physical_qubits']) != (alternate['circuit_hash'], alternate['physical_qubits']):
        row['pair_status'] = 'circuit_or_budget_mismatch'
        return row
    entry = default['runtime_beats']
    selected = 'sequential' if alternate['runtime_beats'] < entry else 'round_robin'
    best = candidates[selected]['runtime_beats']
    row.update(pair_status='matched', selected_mapping=selected, selected_run_id=candidates[selected]['run_id'],
               selected_runtime_beats=best, tied=(entry == alternate['runtime_beats']),
               saved_beats_vs_default=entry-best, speedup_vs_default=entry/best,
               runtime_reduction_pct=100*(entry-best)/entry)
    return row


def analyze(root, out):
    registry_path = root / 'registered_manifest.json'
    specs = json.loads(registry_path.read_bytes())['full']
    source = json.loads((root / 'execution.json').read_bytes())['source_hash']
    records, inputs = [], {}
    for index, spec in enumerate(specs):
        batch = root / 'full' / f'{index:03d}'
        instance = f"{spec['family']}_{spec['size']}_s{spec['seed']}"
        groups = defaultdict(list)
        path = batch / 'metrics.csv'
        batch_status = None
        if path.is_file():
            manifest = json.loads((batch / 'manifest.json').read_bytes())
            if manifest['source_hash'] != source or manifest['instances'] != [spec]:
                raise ValueError(f'Batch provenance mismatch: {batch}')
            # Parse and hash the same snapshot if a batch is still checkpointing.
            raw = path.read_bytes()
            inputs[str(path.relative_to(root))] = digest(raw)
            for row in csv.DictReader(io.StringIO(raw.decode(), newline='')):
                if row['status'] == 'compile_failed':
                    batch_status = 'compile_failed'
                elif row['experiment'] in EXPERIMENTS.values():
                    groups[row['experiment'], row['layout'], row['policy']].append(row)
        else:
            batch_status = 'missing_batch_results'
        for layout in ('point', 'line'):
            for policy in ('combined', 'joint'):
                candidates = {}
                for mapping, scenario in EXPERIMENTS.items():
                    rows = groups[scenario, layout, policy]
                    if batch_status and not rows:
                        candidates[mapping] = {'status': batch_status}
                    else:
                        candidates[mapping] = read_candidate(
                            rows, batch, instance, spec, layout, policy, mapping, source)
                records.append(choose(instance, spec, layout, policy, candidates))
    if not records:
        raise ValueError('Empty application registry')
    out.mkdir(parents=True, exist_ok=True)
    table = out / 'placement_choices.csv'
    temporary = table.with_suffix('.tmp')
    with temporary.open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=records[0])
        writer.writeheader()
        writer.writerows(records)
    temporary.replace(table)
    matched = [row for row in records if row['pair_status'] == 'matched']
    summary = {'analysis': 'retrospective per-instance minimum over two initial placements',
               'release_scope': 'full application registry; default finite one-factory hardware',
               'eligibility': 'completed rows marked replay-validated with archived schedule present; release replay is separate',
               'tie_rule': 'round_robin', 'source_hash': source, 'expected_pairs': len(records),
               'matched_pairs': len(matched), 'ties': sum(r['tied'] for r in matched),
               'sequential_faster': sum(r['selected_mapping']=='sequential' for r in matched),
               'round_robin_faster': sum(r['selected_mapping']=='round_robin' and not r['tied'] for r in matched),
               'pair_status_counts': dict(Counter(r['pair_status'] for r in records)),
               'analysis_sha256': digest(Path(__file__).read_bytes()),
               'registry_sha256': digest(registry_path.read_bytes()), 'input_csv_sha256': inputs,
               'output_csv_sha256': digest(table.read_bytes())}
    temp = out / 'placement_manifest.tmp'
    temp.write_text(json.dumps(summary, indent=2) + '\n')
    temp.replace(out / 'placement_manifest.json')
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=PROJECT / 'artifacts/research')
    parser.add_argument('--output', type=Path, default=PROJECT / 'artifacts/placement_choices')
    args = parser.parse_args()
    result = analyze(args.root, args.output)
    print(f"{result['matched_pairs']}/{result['expected_pairs']} matched placement pairs.")
    raise SystemExit(0 if result['matched_pairs'] == result['expected_pairs'] else 2)
