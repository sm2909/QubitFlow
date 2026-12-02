"""Resumable, fail-closed experiment runner; compile once per instance."""
from __future__ import annotations
from dataclasses import asdict, replace
from contextlib import contextmanager
import csv
import hashlib
import itertools
import json
from pathlib import Path
import platform
import signal
import subprocess
import time

from qiskit import qasm3
from .benchmarks import generate, synthetic, pilot_manifest, catalogue_manifest
from .model import Circuit, Config, Infeasible, ModelError, dump_json, load_json
from .policies import POLICIES
from .simulator import Simulator, Deadlock, RunTimeout
from .validator import validate


@contextmanager
def deadline(seconds):
    def alarm(*_): raise RunTimeout(f'wall deadline of {seconds}s exceeded')
    old=signal.signal(signal.SIGALRM,alarm)
    signal.setitimer(signal.ITIMER_REAL,seconds)
    try: yield
    finally:
        signal.setitimer(signal.ITIMER_REAL,0)
        signal.signal(signal.SIGALRM,old)


def scenarios(suite):
    main=[('main',{}, {})]
    if suite not in {'full','development'}:return main
    out=list(main)
    out += [('factory',{'factories':f},{}) for f in [2,4]]
    out += [('ablation_'+component,{}, {component:False}) for component in ['lookahead','retention','prefetch','placement','reordering','arbitration']]
    for a,b in [('reordering','retention'),('prefetch','eviction'),('placement','arbitration')]:
        for x,y in itertools.product([False,True],repeat=2):
            out.append((f'interaction_{a}_{b}_{int(x)}{int(y)}',{}, {a:x,b:y}))
    out += [('reaction',{'reaction':1},{}),('startup_full',{'initial_magic':2},{}),
            ('idealized',{'supply':'idealized'},{}),('move_sensitivity',{'move_duration':2},{}),
            ('factory_footprint',{'factory_cells':220},{}),('sequential_placement',{'placement':'sequential'}, {})]
    out += [(f'horizon_{h}',{}, {'prefetch_horizon':h}) for h in [1,2,8]]
    out += [('search_larger',{}, {'horizon':16,'beam_width':8})]
    out += [(f'spare_{s}',{'spare':s},{}) for s in [0,4,8]]
    return out


def layout_variants(suite, layout):
    variants = scenarios(suite)
    if suite == 'full':
        variants += [(f'banks_{b}', {'banks': b}, {}) for b in ([1] if layout == 'point' else [1, 4])]
    return variants


def scenario_policies(suite, experiment, policies):
    if experiment == 'main' or (suite == 'full' and experiment == 'factory'):
        return policies
    return [policy for policy in policies if policy in {'joint', 'combined'}]


def specs(suite):
    if suite == "catalogue":return catalogue_manifest()
    if suite in {'smoke','development'}:
        return [{'family':'synthetic','case':s} for s in ['reuse','contention','pressure','serial','magic','overlap','tiny']]
    if suite=='pilot-small':
        return [{'family':f,'size':s,'seed':0} for f,s in [('cdkm',4),('hrs',2),('parallel_cdkm',2),('qft',4),('ghz',16),('graphstate',16)]]
    return pilot_manifest()


def source_digest():
    root=Path(__file__).parent
    return hashlib.sha256(b''.join(p.read_bytes() for p in sorted(root.glob('*.py')))).hexdigest()


def run_suite(output,suite='smoke',timeout=120,policies=None,layouts=None,budget=None,options=None,resume=True,validated_pilot=None):
    if suite == "catalogue":
        if validated_pilot is None:
            raise ModelError("catalogue expansion requires --validated-pilot pointing to a completed pilot output")
        pilot = Path(validated_pilot)
        previous = json.loads((pilot/"manifest.json").read_text())
        previous_rows = list(csv.DictReader((pilot/"metrics.csv").open()))
        if previous["suite"] not in {"pilot","pilot-small"} or not previous_rows or any(r["status"]!="completed" for r in previous_rows):
            raise ModelError("finish and validate the pilot before expanding to the MQT catalogue")
        for r in previous_rows:
            validate(load_json(pilot/r['schedule']))
    output=Path(output);output.mkdir(parents=True,exist_ok=True)
    plans=specs(suite)
    manifest={'suite':suite,'instances':plans,'source_hash':source_digest(),'timeout_seconds':timeout,
              'policies':policies or POLICIES,'layouts':layouts or ['point','line'],'options':options or {},
              'scenarios':[list(x) for x in scenarios(suite)],'python':platform.python_version(),
              'scope':'development synthetic cases' if suite in {'smoke','development'} else 'MQT application pilot',
              'label':'study_model','budget':budget}
    previous_path=output/'manifest.json'
    if previous_path.exists():
        previous=json.loads(previous_path.read_text())
        if previous.get('source_hash')!=manifest['source_hash']:
            raise ModelError('source changed; use a new output directory to preserve the prior cohort')
    dump_json(previous_path,manifest)
    # Preserve exact source bytes behind the recorded hash, not just a moving checkout.
    import zipfile
    source_root=Path(__file__).parent
    with zipfile.ZipFile(output/'source.zip','w',zipfile.ZIP_DEFLATED) as archive:
        for source in sorted(source_root.glob('*.py')):
            archive.write(source,'src/qubitflow/'+source.name)
    # Lock and source table travel with each study output.
    root=Path(__file__).resolve().parents[2]
    for filename in ['requirements.lock','configs/model_parameters.json']:
        p=root/filename
        if p.exists():(output/p.name).write_bytes(p.read_bytes())
    rows=[]
    existing={}
    if resume and (output/'metrics.csv').exists():
        existing={r['run_id']:r for r in csv.DictReader((output/'metrics.csv').open())}
    # Keep unvisited checkpoints intact if a resumed run is interrupted.
    checkpoint=dict(existing)
    def record(row):
        checkpoint[row['run_id']]=row
        write_csv(output/'metrics.csv',list(checkpoint.values()))
    for spec in plans:
        name='synthetic_'+spec['case'] if spec['family']=='synthetic' else f"{spec['family']}_{spec['size']}_s{spec['seed']}"
        cache=output/'circuits'/f'{name}.json'
        compile_signature=hashlib.sha256((Path(__file__).with_name('frontend.py').read_bytes()+Path(__file__).with_name('benchmarks.py').read_bytes())).hexdigest()
        signature_path=cache.with_suffix('.signature')
        try:
            if cache.exists() and signature_path.exists() and signature_path.read_text()==compile_signature:
                circuit=Circuit.from_dict(json.loads(cache.read_text()))
            elif spec['family']=='synthetic':
                circuit=synthetic(spec['case']);dump_json(cache,circuit.to_dict())
            else:
                with deadline(max(timeout,120)):
                    circuit,compiled=generate(spec['family'],spec['size'],spec['seed'])
                dump_json(cache,circuit.to_dict())
                (cache.with_suffix('.qasm')).write_text(qasm3.dumps(compiled))
        except Exception as e:
            rows.append({'run_id':name,'instance':name,'status':'compile_failed','error':f'{type(e).__name__}: {e}'})
            record(rows[-1]);continue
        signature_path.write_text(compile_signature)
        print(f'{name}: {len(circuit.gates)} gates, {circuit.nqubits} qubits',flush=True)
        for layout in manifest['layouts']:
            for experiment,changes,ablations in layout_variants(suite,layout):
                selected=scenario_policies(suite,experiment,manifest['policies'])
                for policy in selected:
                    cfg=Config(layout=layout,budget=budget,**changes)
                    opts={**manifest['options'],**ablations}
                    identity={'circuit':circuit.digest,'config':asdict(cfg),'policy':policy,'options':opts,
                              'experiment':experiment,'source_hash':manifest['source_hash']}
                    run_id=hashlib.sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest()[:20]
                    row={'run_id':run_id,'instance':name,'family':spec['family'],'seed':spec.get('seed',0),
                         'experiment':experiment,'policy':policy,'layout':layout,'factories':cfg.factories,
                         'banks':cfg.banks,'spare':cfg.spare,'label':cfg.label,'circuit_hash':circuit.digest,
                         'config_json':json.dumps(asdict(cfg),sort_keys=True),'options_json':json.dumps(opts,sort_keys=True)}
                    schedule=output/'schedules'/f'{run_id}.json.gz'
                    if run_id in existing and existing[run_id]['status']=='completed' and schedule.exists():
                        try:
                            validate(load_json(schedule))
                            rows.append(existing[run_id]);continue
                        except (ModelError,KeyError):pass
                    started=time.perf_counter()
                    sim=None
                    try:
                        with deadline(timeout):
                            sim=Simulator(circuit,cfg,policy,opts)
                            result=sim.run(timeout=timeout)
                            result['validation']=validate(result)
                        result['experiment']=experiment
                        result['run_id']=run_id
                        dump_json(schedule,result)
                        row.update({k:v for k,v in result['metrics'].items() if not isinstance(v,(dict,list))})
                        row.update(status='completed',validated=True,schedule=str(schedule.relative_to(output)))
                    except Infeasible as e:row.update(status='infeasible',error=str(e))
                    except (RunTimeout,TimeoutError) as e:row.update(status='timeout',error=str(e))
                    except Exception as e:row.update(status='failed',error=f'{type(e).__name__}: {e}')
                    if row['status']!='completed':
                        schedule.unlink(missing_ok=True)
                        if sim is not None:
                            dump_json(output/'failures'/f'{run_id}.json',{'status':row['status'],'error':row['error'],
                                'time':sim.now,'locations':sim.state.locations,'inflight':sim.inflight,'locks':sim.locks,
                                'completed_gates':len(sim.done),'focus':repr(sim.focus)})
                    row['run_wall_seconds']=time.perf_counter()-started
                    rows.append(row)
                    with (output/'attempts.jsonl').open('a') as stream:
                        stream.write(json.dumps(row,sort_keys=True)+'\n')
                    record(row)
                    print(f"  {experiment} {layout} F{cfg.factories} {policy}: {row['status']} {row.get('runtime_beats','')} ({row['run_wall_seconds']:.2f}s)",flush=True)
    write_csv(output/'metrics.csv',rows)
    return rows


def write_csv(path,rows):
    keys=sorted(set().union(*(r.keys() for r in rows))) if rows else ['status']
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_suffix('.tmp')
    with temp.open('w',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=keys);writer.writeheader();writer.writerows(rows)
    temp.replace(path)
