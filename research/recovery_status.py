"""Read frozen coverage and on-disk recovery checkpoints without loading schedules."""
from collections import Counter
import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import socket


ROOT = Path(__file__).resolve().parents[1] / 'artifacts'


def read(path):
    return json.loads(path.read_text()) if path.is_file() else {}


def counts(paths):
    counter = Counter()
    for path in paths:
        with path.open(newline='') as stream:
            counter.update(r['status'] for r in csv.DictReader(stream))
    return dict(counter)


def get_status():
    frozen = read(ROOT/'research/coverage_audit.json')
    result = {'observed_utc': datetime.now(timezone.utc).isoformat(), 'host': socket.gethostname(),
              'frozen_source':frozen['frozen_source'], 'original_phases':frozen['phases'],
              'original_unique_passes':frozen['unique_completed_run_ids'],
              'original_audit_errors':frozen['errors']}
    for name, registry in [('route_recovery','recovery_manifest.json'),
                           ('fixed_prefetch_sweep','registered_manifest.json')]:
        cohorts = {}
        for manifest in (ROOT/name).glob('*/'+registry):
            folder = manifest.parent
            cohorts[folder.name] = {'planned':read(manifest)['planned'],
                                    'statuses':counts(folder.glob('[0-9][0-9][0-9]/metrics.csv'))}
        result[name] = cohorts
    result['ae_recovery'] = {}
    for size in ['4','8','16']:
        folder = ROOT/'ae_recovery'/size
        activity = read(folder/'activity.json')
        result['ae_recovery'][size] = {'planned':20, 'activity':activity.get('status','queued'),
                                       'unit':activity.get('unit'), 'statuses':counts(folder.glob('metrics.csv'))}
    result['large_recovery'] = {}
    wrapper = ROOT/'recovery-status-20261121'
    for name in ['shor18','grover16','shor42','shor58']:
        folder = ROOT/'large_recovery'/name
        units = {}
        for path in sorted(folder.glob('*/*/status.json')):
            record = read(path)
            units[path.parent.parent.name] = {'status':record.get('status'),
                'stage':record.get('stage'), 'error':record.get('error') or record.get('error_type')}
        summary = read(folder/'batch_status.json')
        exit_file = wrapper/(name+'.exit')
        result['large_recovery'][name] = {'requested':20, 'completed_attempt_units':dict(Counter(
            row['status'] for unit,row in units.items() if not unit.endswith('_compile'))),
            'last_record_per_unit':units, 'planned_work':{
            key:value['status'] for key,value in summary.items() if isinstance(value,dict) and 'status' in value},
            'wrapper_exit_code':int(exit_file.read_text()) if exit_file.exists() else None,
            'started':(wrapper/(name+'.started')).is_file()}
    placement = read(ROOT/'placement_choices/placement_manifest.json')
    result['placement_pairs'] = {key:placement.get(key) for key in ('expected_pairs','matched_pairs')}
    return result


if __name__=='__main__':
    print(json.dumps(get_status(),indent=2))
