"""Launch one local experiment release, including synthetic runs and report rendering."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import time

from audit_coverage import ROOT
from qubitflow.experiments import source_digest

PROJECT = ROOT.parents[1]


def launch(command, logfile):
    with (ROOT / logfile).open('ab') as stream:
        return subprocess.Popen([sys.executable, *command], cwd=PROJECT, stdin=subprocess.DEVNULL,
                                stdout=stream, stderr=subprocess.STDOUT, start_new_session=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--document-python', required=True, type=Path)
    parser.add_argument('--renderer', required=True, type=Path)
    parser.add_argument('--workers', type=int, default=6)
    parser.add_argument('--synthetic-workers', type=int, default=2)
    parser.add_argument('--timeout', type=int, default=14400)
    args = parser.parse_args()
    if min(args.workers, args.synthetic_workers, args.timeout) <= 0:
        parser.error('Worker counts and timeout must be positive')
    if not args.document_python.is_file() or not args.renderer.is_file():
        parser.error('Document runtime and renderer must exist')
    ROOT.mkdir(parents=True, exist_ok=True)
    state_path = ROOT / 'execution.json'
    if state_path.exists():
        parser.error('The study already exists. Resume with run_study.py after confirming it has stopped.')
    source = source_digest()
    study = launch(['research/run_study.py', '--workers', str(args.workers), '--timeout',
                    str(args.timeout)], 'execution.log')
    (ROOT / 'launcher.json').write_text(json.dumps({
        'pid': study.pid, 'source_hash': source, 'started_utc': datetime.now(timezone.utc).isoformat(),
    }, indent=2) + '\n')
    for _ in range(100):
        if study.poll() is not None:
            raise RuntimeError(f'Experiment process exited during initialization: {study.returncode}')
        if state_path.is_file() and (ROOT / 'registered_manifest.json').is_file():
            try:
                state = json.loads(state_path.read_text())
            except json.JSONDecodeError:
                time.sleep(.05)
                continue
            if state['source_hash'] != source:
                raise RuntimeError('Initialized source differs from the launch source')
            break
        time.sleep(.05)
    else:
        raise RuntimeError('Experiment process did not initialize in five seconds')

    development = launch(['research/run_study.py', '--prepare-development', '--workers',
                          str(args.synthetic_workers), '--timeout', str(args.timeout)],
                         'development_preparation.log')
    report = launch(['research/finish_study.py', '--after-pid', str(study.pid), '--document-python',
                    str(args.document_python), '--renderer', str(args.renderer)], 'report_pipeline.log')
    (ROOT / 'development_preparation_launcher.json').write_text(json.dumps({'pid':development.pid}) + '\n')
    (ROOT / 'report_pipeline_launcher.json').write_text(
        json.dumps({'pid':report.pid,'study_pid':study.pid}) + '\n')
    print(f'Application process {study.pid}, synthetic process {development.pid}, report process {report.pid}')


if __name__ == '__main__':
    main()
