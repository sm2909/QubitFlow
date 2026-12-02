"""Release gate: coverage, immutable source archives, all schedules and all metrics."""
from pathlib import Path
import csv
import hashlib
import json
import sys
import zipfile
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from qubitflow.model import load_json
from qubitflow.validator import validate
from qubitflow.experiments import source_digest, write_csv
from audit_coverage import audit, ROOT


def verify_row(folder, row):
    schedule = folder / row['schedule']
    result = load_json(schedule)
    validate(result)
    if (result['run_id'], result['circuit_hash']) != (row['run_id'], row['circuit_hash']):
        raise RuntimeError(f'Identity mismatch: {schedule}')
    if (result['config'] != json.loads(row['config_json'])
            or result['policy_options'] != json.loads(row['options_json'])
            or result['policy'] != row['policy']
            or result['experiment'] != row['experiment']):
        raise RuntimeError(f'Configuration mismatch: {schedule}')
    for key, value in result['metrics'].items():
        if not isinstance(value, (dict, list)) and str(value) != row.get(key):
            raise RuntimeError(f'Metric mismatch {key}: {schedule}')
    with schedule.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    return {'run_id': row['run_id'], 'schedule': str(schedule.relative_to(ROOT)),
            'sha256': digest, 'runtime_beats': result['metrics']['runtime_beats'], 'valid': True}


def verify():
    coverage=audit()
    if not coverage['complete']:raise RuntimeError('Cannot release: registered study is incomplete')
    if source_digest()!=coverage['frozen_source']:raise RuntimeError('Replay code differs from frozen cohort')
    checked={};archives=set();errors=[]
    support_files = {}
    project = ROOT.parents[1]
    for path in (project / 'requirements.lock', project / 'configs' / 'model_parameters.json'):
        support_files[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    for path in sorted(ROOT.rglob('metrics.csv')):
        if 'analysis' in path.parts:continue
        folder=path.parent
        archive=folder/'source.zip'
        with zipfile.ZipFile(archive) as source:
            names=sorted(n for n in source.namelist() if n.endswith('.py'))
            digest=hashlib.sha256(b''.join(source.read(n) for n in names)).hexdigest()
        if digest!=coverage['frozen_source']:errors.append(f'Source archive mismatch: {archive}')
        for filename, digest in support_files.items():
            if hashlib.sha256((folder / filename).read_bytes()).hexdigest() != digest:
                errors.append(f'Provenance file mismatch: {folder / filename}')
        archives.add(str(archive.relative_to(ROOT)))
        for row in csv.DictReader(path.open()):
            if row['status']!='completed':continue
            record = verify_row(folder, row)
            checked.setdefault(row['run_id'], record)
    certificates = sorted((ROOT / 'certificates').glob('*.json'))
    if len(certificates) != 8:
        errors.append(f'Expected eight tiny-case certificates, found {len(certificates)}')
    for path in certificates:
        certificate=load_json(path)
        if certificate['source_hash']!=coverage['frozen_source']:
            errors.append(f'Certificate source mismatch: {path}')
        if certificate['status'] not in {'certified_optimal','certified_macro_optimal'}:
            errors.append(f'Tiny-case optimum not certified: {path}')
        schedule=certificate['schedule']
        validate(schedule)
        if schedule['metrics']['runtime_beats']!=certificate['optimum_beats']:
            errors.append(f'Certificate/runtime mismatch: {path}')
    if errors:raise RuntimeError(errors)
    out=ROOT/'analysis';out.mkdir(exist_ok=True)
    write_csv(out/'schedule_index.csv',list(checked.values()))
    report={'status':'passed','source_hash':coverage['frozen_source'],'unique_schedules_replayed':len(checked),
            'source_archives_checked':len(archives),'certificates_checked':len(certificates),'coverage':coverage['phases'],
            'provenance_files_sha256':support_files,
            'verification_code_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    (out/'release_validation.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report,indent=2))

if __name__=='__main__':verify()
