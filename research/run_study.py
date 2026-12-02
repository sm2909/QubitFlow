"""Run the registered study with isolated workers and persistent checkpoints."""
import concurrent.futures
from concurrent.futures.process import BrokenProcessPool
import argparse
import fcntl
import os
import json
import shutil
from pathlib import Path
import sys
from datetime import datetime, timezone
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from qubitflow import experiments
from qubitflow.model import dump_json
from qubitflow.benchmarks import pilot_manifest, catalogue_manifest
from study_controls import ExtendedRunSimulator, execution_options

ROOT=Path(__file__).resolve().parents[1]/'artifacts/research'


def worker(task):
    phase,index,spec,timeout=task
    lock_dir = ROOT / '.batch_locks'
    lock_dir.mkdir(parents=True, exist_ok=True)
    with (lock_dir / f'{phase}-{index:03d}').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return run_batch(phase, index, spec, timeout)


def run_batch(phase, index, spec, timeout):
    expected_source = json.loads((ROOT / 'execution.json').read_text())['source_hash']
    if experiments.source_digest() != expected_source:
        raise RuntimeError('The package changed after the study was frozen')
    folder=ROOT/phase/f'{index:03d}'
    if phase=='full' and not folder.exists():
        source=ROOT/'pilot'/f'{index:03d}'
        if source.exists():shutil.copytree(source,folder)
    experiments.specs=lambda _: [spec]
    suite=phase if phase in {'full','development'} else 'pilot'
    policies=['combined','joint'] if phase=='development' else None
    options = execution_options(phase, spec)
    original_simulator = experiments.Simulator
    if options:
        if sys.platform.startswith('linux'):
            # A single large compiler/simulator runs at a time on the shared node.
            # Keep its virtual address space bounded even if expansion is enormous.
            import resource
            _, hard = resource.getrlimit(resource.RLIMIT_AS)
            ceiling = 24 * 1024**3
            if hard != resource.RLIM_INFINITY:
                ceiling = min(ceiling, hard)
            resource.setrlimit(resource.RLIMIT_AS, (ceiling, hard))
        experiments.Simulator = ExtendedRunSimulator
        folder.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(Path(__file__).with_name('study_controls.py'), folder / 'study_controls.py')
    try:
        rows=experiments.run_suite(folder,suite,timeout=timeout,policies=policies,options=options)
    finally:
        experiments.Simulator = original_simulator
    expected = sum(len(experiments.scenario_policies(suite, name, policies or experiments.POLICIES))
                   for layout in ['point', 'line']
                   for name, _, _ in experiments.layout_variants(suite, layout))
    return index,{'rows':len(rows),'expected':expected,'completed':sum(r['status']=='completed' for r in rows)}


def phase(name,specifications,timeout,workers,progress_path=None):
    statuses={}
    progress_path = progress_path or ROOT / f'{name}_progress.json'
    # Start expensive cases early alongside the smaller jobs to reduce the tail.
    expensive = {'hrs', 'hrs_cumulative_multiplier', 'shor'}
    def order(item):
        index, spec = item
        size = spec.get('size', 0)
        return (spec['family'] not in expensive, -size if spec['family'] in expensive else size, index)
    tasks=sorted(enumerate(specifications),key=order)
    large = [(i,s) for i,s in tasks if name=='catalogue' and s['family']=='shor']
    ordinary = [(i,s) for i,s in tasks if (i,s) not in large]
    with concurrent.futures.ProcessPoolExecutor(max_workers=workers) as pool:
        futures=[pool.submit(worker,(name,i,s,timeout)) for i,s in ordinary]
        for f in concurrent.futures.as_completed(futures):
            i,status=f.result();statuses[i]=status
            dump_json(progress_path,statuses)
    for index, spec in large:
        # Isolate each high-memory input so a fatal native allocation failure
        # cannot prevent the other catalogue requests from being attempted.
        with concurrent.futures.ProcessPoolExecutor(max_workers=1) as pool:
            try:
                _, statuses[index] = pool.submit(worker,(name,index,spec,timeout)).result()
            except BrokenProcessPool as error:
                failure = {'rows':0,'expected':20,'completed':0,'error':str(error)}
                statuses[index] = failure
                dump_json(ROOT / name / f'{index:03d}' / 'launcher_failure.json',failure)
        dump_json(progress_path,statuses)
    return len(statuses)==len(specifications) and all(s['rows']==s['completed']==s['expected'] for s in statuses.values())


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workers',type=int,default=min(6,os.cpu_count() or 1))
    parser.add_argument('--timeout',type=int,default=7200)
    parser.add_argument('--prepare-development', action='store_true',
                        help='Run the independent synthetic batches without changing application phase state')
    args=parser.parse_args()
    if args.workers<1 or args.timeout<1:
        parser.error('workers and timeout must be positive')
    ROOT.mkdir(parents=True,exist_ok=True)
    execution_path=ROOT/'execution.json'
    source=experiments.source_digest()
    if execution_path.exists() and json.loads(execution_path.read_text())['source_hash']!=source:
        raise RuntimeError('Source changed; preserve this cohort and select a new output directory')
    if args.prepare_development:
        if not execution_path.exists():
            parser.error('development preparation requires an initialized study')
        registry = json.loads((ROOT / 'registered_manifest.json').read_text())
        success = phase('development', registry['development'], args.timeout, args.workers,
                        ROOT / 'development_preparation_progress.json')
        return 0 if success else 2
    manifests={'pilot':pilot_manifest(),'development':experiments.specs('development'),
               'full':pilot_manifest(),'catalogue':catalogue_manifest()}
    state={'source_hash':source,'workers':args.workers,'per_run_timeout_seconds':args.timeout,
           'phase_order':list(manifests),'status':'running','started_utc':datetime.now(timezone.utc).isoformat()}
    dump_json(ROOT/'registered_manifest.json',manifests)
    dump_json(execution_path,state)
    try:
        unresolved = []
        for name,manifest in manifests.items():
            if name=='catalogue' and 'pilot' in unresolved:
                unresolved.append('catalogue')
                state['catalogue_gate']='pending successful application pilot'
                continue
            state['active_phase']=name
            dump_json(execution_path,state)
            if not phase(name,manifest,args.timeout,args.workers):
                unresolved.append(name)
                state['unresolved_phases']=unresolved
                dump_json(ROOT/'attention.json',state)
        if unresolved:
            state.update(status='needs_attention',reason='Incomplete or unsuccessful requests',
                         unresolved_phases=unresolved)
            dump_json(ROOT/'attention.json',state)
            return 2
        state['status']='all_registered_runs_completed'
        dump_json(ROOT/'complete.json',state)
        return 0
    except BaseException as exc:
        state.update(status='interrupted',error=f'{type(exc).__name__}: {exc}')
        raise
    finally:
        state['updated_utc']=datetime.now(timezone.utc).isoformat();dump_json(execution_path,state)

if __name__=='__main__':
    raise SystemExit(main())
