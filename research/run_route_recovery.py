"""Repeat both policies on every circuit in the four-bank Line-SAM stratum."""
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import csv
import fcntl
import hashlib
import json
from pathlib import Path
import shutil
from unittest.mock import patch

from qubitflow import experiments
from qubitflow.model import dump_json
import route_recovery


PROJECT = Path(__file__).resolve().parents[1]
FROZEN = PROJECT / 'artifacts/research'


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path, payload):
    temp = path.with_suffix('.tmp')
    dump_json(temp, payload)
    temp.replace(path)


def run_batch(index, spec, out, adapter_hash, timeout):
    original = FROZEN / 'full' / f'{index:03d}'
    folder = out / f'{index:03d}'
    folder.mkdir(exist_ok=True)
    with (original / 'metrics.csv').open(newline='') as stream:
        old = {r['policy']:r for r in csv.DictReader(stream)
               if r['layout']=='line' and r['experiment']=='banks_4'}
    if set(old) != {'combined','joint'}:
        raise ValueError('Missing original four-bank rows')
    instance = old['combined']['instance']
    (folder / 'circuits').mkdir(exist_ok=True)
    for extension in ('json','signature','qasm'):
        name = f'{instance}.{extension}'
        shutil.copyfile(original / 'circuits' / name, folder / 'circuits' / name)
    options = {'four_bank_route_admission_sha256': adapter_hash}
    variant = [('banks_4', {'banks':4}, {})]
    with (patch.object(experiments, 'Simulator', route_recovery.RouteRecoverySimulator),
          patch.object(experiments, 'specs', return_value=[spec]),
          patch.object(experiments, 'layout_variants', return_value=variant),
          patch.object(experiments, 'scenarios', return_value=variant)):
        rows = experiments.run_suite(folder, suite='full', layouts=['line'],
                                     policies=['combined','joint'], options=options, timeout=timeout)
    if len(rows) != 2 or {r['policy'] for r in rows} != set(old):
        raise ValueError('Unexpected recovery rows')
    matches = []
    for row in rows:
        before = old[row['policy']]
        if (row['run_id']==before['run_id'] or row['config_json']!=before['config_json']
                or row['circuit_hash']!=before['circuit_hash']):
            raise ValueError('Recovery identity or pairing mismatch')
        matches.append({'instance':instance, 'policy':row['policy'], 'original_run_id':before['run_id'],
                        'original_status':before['status'], 'run_id':row['run_id'],
                        'status':row['status'], 'runtime_beats':row.get('runtime_beats')})
    save(folder/'paired_ids.json', matches)
    return matches


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workers',type=int,default=3)
    parser.add_argument('--timeout',type=int,default=14400)
    args = parser.parse_args()
    if min(args.workers, args.timeout) < 1:
        parser.error('Worker count and timeout must be positive')
    frozen = json.loads((FROZEN / 'execution.json').read_text())['source_hash']
    if experiments.source_digest()!=frozen:
        raise ValueError('Simulator differs from frozen execution')
    registry = json.loads((FROZEN/'registered_manifest.json').read_text())['full']
    adapter = Path(route_recovery.__file__)
    adapter_hash = digest(adapter)
    out = PROJECT/'artifacts/route_recovery'/adapter_hash
    out.mkdir(parents=True, exist_ok=True)
    with (out/'driver.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        shutil.copyfile(adapter, out/adapter.name)
        shutil.copyfile(__file__, out/Path(__file__).name)
        save(out/'recovery_manifest.json', {'frozen_source':frozen, 'adapter_sha256':adapter_hash,
             'runner_sha256':digest(Path(__file__)), 'validation':'unchanged qubitflow.validator',
             'instances':registry, 'policies':['combined','joint'], 'layout':'line', 'banks':4,
             'planned':len(registry)*2, 'workers':args.workers, 'timeout_seconds':args.timeout})
        order = sorted(range(len(registry)), key=lambda i:(i not in (8,31,40),i))
        progress = {}
        with ProcessPoolExecutor(max_workers=args.workers) as pool:
            futures = {pool.submit(run_batch,i,registry[i],out,adapter_hash,args.timeout):i for i in order}
            for future in as_completed(futures):
                idx = futures[future]
                try:
                    progress[idx] = future.result()
                except Exception as error:
                    progress[idx] = [{'status':'launcher_failure','error':repr(error)}]
                save(out/'progress.json',progress)
        passed = sum(r['status']=='completed' for pair in progress.values() for r in pair)
        save(out/'summary.json',{'planned':2*len(registry),'validated':passed})
        return 0 if passed==2*len(registry) else 1


if __name__=='__main__':
    raise SystemExit(main())
