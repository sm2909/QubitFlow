"""Audit each recorded row against the exact registered run matrix."""
import csv
import hashlib
import json
from collections import Counter
from dataclasses import asdict
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from qubitflow.experiments import layout_variants, scenario_policies
from qubitflow.model import Config
from qubitflow.policies import POLICIES
from study_controls import execution_options

ROOT = Path(__file__).resolve().parents[1] / 'artifacts' / 'research'


def read(path):
    return json.loads(path.read_text())


def expected_for(phase, spec):
    suite = phase if phase in {'full', 'development'} else 'pilot'
    instance = ('synthetic_' + spec['case'] if spec['family'] == 'synthetic'
                else f"{spec['family']}_{spec['size']}_s{spec['seed']}")
    policies = ['combined', 'joint'] if phase == 'development' else POLICIES
    expected = {}
    for layout in ['point', 'line']:
        for experiment, overrides, options in layout_variants(suite, layout):
            cfg = asdict(Config(layout=layout, **overrides))
            for policy in scenario_policies(suite, experiment, policies):
                key = (instance, layout, experiment, str(cfg['factories']), policy)
                expected[key] = (cfg, {**execution_options(phase, spec), **options})
    return expected


def audit(root=ROOT):
    execution = read(root / 'execution.json')
    registry = read(root / 'registered_manifest.json')
    frozen = execution['source_hash']
    errors = []
    batches = []
    all_ids = {}
    phases = {}
    planned_paths = set()
    for phase, specs in registry.items():
        counts = Counter()
        total = 0
        for index, spec in enumerate(specs):
            expected = expected_for(phase, spec)
            total += len(expected)
            batch = root / phase / f'{index:03d}'
            path = batch / 'manifest.json'
            planned_paths.add(path)
            if not path.exists():
                continue
            manifest = read(path)
            if manifest.get('source_hash') != frozen or manifest.get('instances') != [spec]:
                errors.append(f'Manifest differs from registered instance or source: {batch}')
            metrics = batch / 'metrics.csv'
            if not metrics.exists():
                continue
            with metrics.open(newline='') as stream:
                rows = list(csv.DictReader(stream))
            ids = set()
            keys = set()
            circuit_hashes = set()
            batch_counts = Counter()
            for row in rows:
                rid = row['run_id']
                status = row['status']
                batch_counts[status] += 1
                if rid in ids:
                    errors.append(f'Duplicate run ID: {batch}/{rid}')
                ids.add(rid)
                if status == 'compile_failed':
                    continue
                key = tuple(row[field] for field in ('instance','layout','experiment','factories','policy'))
                cfg = json.loads(row['config_json'])
                options = json.loads(row['options_json'])
                if key in keys or expected.get(key) != (cfg, options) or row['family'] != spec['family']:
                    errors.append(f'Unexpected or repeated registered run: {batch}/{rid}')
                keys.add(key)
                circuit_hashes.add(row['circuit_hash'])
                identity = {'circuit':row['circuit_hash'],'config':cfg,'policy':row['policy'],'options':options,
                            'experiment':row['experiment'],'source_hash':frozen}
                expected_id = hashlib.sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest()[:20]
                if rid != expected_id:
                    errors.append(f'Run identity mismatch: {batch}/{rid}')
                if status == 'completed':
                    if row.get('validated') != 'True' or not (batch / row['schedule']).is_file():
                        errors.append(f'Missing validated schedule: {batch}/{rid}')
                    if rid in all_ids and all_ids[rid]['runtime_beats'] != row['runtime_beats']:
                        errors.append(f'Non-identical runtime for repeated run ID: {rid}')
                    all_ids[rid] = row
            if len(circuit_hashes) > 1:
                errors.append(f'Multiple circuit hashes for one registered instance: {batch}')
            counts.update(batch_counts)
            batches.append({'batch':str(batch.relative_to(root)),'planned':len(expected),'recorded':len(rows),
                            'statuses':dict(batch_counts),'unrecorded':len(expected)-len(keys)})
        recorded = counts.total()
        phases[phase] = {'planned':total,'recorded':recorded,
                         'unrecorded':total-recorded+counts['compile_failed'],'statuses':dict(counts)}
    for path in root.rglob('manifest.json'):
        if path not in planned_paths:
            errors.append(f'Unregistered batch manifest: {path}')
    result = {'frozen_source':frozen,'phases':phases,'unique_completed_run_ids':len(all_ids),
              'errors':errors,'batches':batches,
              'complete':not errors and all(p['statuses'].get('completed',0)==p['planned'] for p in phases.values())}
    (root / 'coverage_audit.json').write_text(json.dumps(result,indent=2)+'\n')
    return result


if __name__=='__main__':
    result=audit()
    print(json.dumps({key:value for key,value in result.items() if key!='batches'},indent=2))
