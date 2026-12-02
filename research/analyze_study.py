"""Reproducible analysis of the frozen cohort; no missing-value imputation."""
from __future__ import annotations
import csv
import hashlib
import json
import math
import statistics
import sys
from collections import defaultdict
from pathlib import Path
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from qubitflow.experiments import write_csv
from qubitflow.policies import POLICIES
from audit_coverage import audit, ROOT


def geometric_mean(values):
    return math.exp(statistics.mean(math.log(v) for v in values))


def bootstrap_ratios(values,seed=20261117,resamples=10000):
    """Paired input ratios; percentile interval for the mean log ratio."""
    logs=np.log(np.asarray(values,dtype=float))
    if len(logs)<2: return None,None
    rng=np.random.default_rng(seed)
    means=logs[rng.integers(0,len(logs),size=(resamples,len(logs)))].mean(axis=1)
    lo,hi=np.exp(np.quantile(means,[.025,.975]))
    return float(lo),float(hi)


def collect(root=ROOT):
    by_id={}
    migration_path = root / 'migration_provenance.json'
    migration = json.loads(migration_path.read_text()) if migration_path.exists() else None
    transferred = set(migration['transferred_run_ids']) if migration else set()
    phase_order = ('pilot', 'development', 'full', 'catalogue')
    paths = [path for phase in phase_order for path in sorted((root / phase).glob('*/metrics.csv'))]
    for path in paths:
        phase=path.relative_to(root).parts[0]
        for row in csv.DictReader(path.open()):
            rid=row['run_id']
            if rid not in by_id:
                by_id[rid]={**row,'phases':phase,'batch':str(path.parent.relative_to(root))}
                if migration:
                    by_id[rid]['wall_time_platform'] = (migration['source_platform'] if rid in transferred
                                                       else migration['destination_platform'])
            else:
                saved=by_id[rid]
                if saved['status']!=row['status'] or saved.get('runtime_beats')!=row.get('runtime_beats'):
                    raise ValueError(f'Conflicting duplicate identity: {rid}')
                saved['phases']+=';'+phase
    return list(by_id.values())


def comparisons(rows):
    groups=defaultdict(list)
    for r in rows:
        if r.get('experiment') in {'main','factory'} and 'development' not in r['phases']:
            groups[(r['instance'],r['layout'],r['config_json'])].append(r)
    out=[]
    for (instance,layout,_),group in sorted(groups.items()):
        done={r['policy']:r for r in group if r['status']=='completed' and r['validated']=='True'}
        joint=done.get('joint');base=[r for p,r in done.items() if p!='joint']
        if joint is None or not base:continue
        best=min(base,key=lambda r:(float(r['runtime_beats']),r['policy']))
        j=float(joint['runtime_beats'])
        combined=done.get('combined')
        out.append({'instance':instance,'family':joint['family'],'layout':layout,'seed':joint['seed'],
                    'phases':joint['phases'],'experiment':joint['experiment'],'factories':int(joint['factories']),
                    'physical_qubits':int(joint['physical_qubits']),'complete_policy_set':set(done)==set(POLICIES),
                    'missing_policies':';'.join(p for p in POLICIES if p not in done),
                    'joint_beats':j,'baseline_beats':float(best['runtime_beats']),
                    'strongest_baseline':best['policy'],'baseline_speedup':float(best['runtime_beats'])/j,
                    'combined_speedup':float(combined['runtime_beats'])/j if combined else None,
                    'joint_run_id':joint['run_id'],'baseline_run_id':best['run_id'],
                    'combined_run_id':combined['run_id'] if combined else None})
    return out


def summaries(pairs):
    out=[]
    primary=[r for r in pairs if r['complete_policy_set'] and r['experiment']=='main' and ('pilot' in r['phases'] or 'full' in r['phases'])]
    for layout in ['point','line']:
        selected=[r for r in primary if r['layout']==layout]
        for family in sorted({r['family'] for r in selected})+['pooled','family_balanced']:
            group=selected if family in {'pooled','family_balanced'} else [r for r in selected if r['family']==family]
            if not group:continue
            for comparator in ['baseline','combined']:
                ratios=[r[comparator+'_speedup'] for r in group]
                gm=geometric_mean(ratios)
                if family=='family_balanced':
                    gm=geometric_mean([geometric_mean([r[comparator+'_speedup'] for r in group if r['family']==f]) for f in sorted({r['family'] for r in group})])
                out.append({'layout':layout,'family':family,'comparator':comparator,'n_pairs':len(ratios),
                            'n_families':len({r['family'] for r in group}),'geometric_mean_speedup':gm,
                            'median_speedup':statistics.median(ratios),'min_speedup':min(ratios),'max_speedup':max(ratios),
                            'wins':sum(v>1 for v in ratios),'ties':sum(v==1 for v in ratios),'regressions':sum(v<1 for v in ratios)})
    return out


def graph_statistics(pairs):
    out=[];groups=defaultdict(list)
    for r in pairs:
        if r['family']=='graphstate' and r['experiment']=='main' and r['complete_policy_set'] and ('pilot' in r['phases'] or 'full' in r['phases']):
            groups[(r['instance'].rsplit('_s',1)[0],r['layout'])].append(r)
    for (instance,layout),group in sorted(groups.items()):
        for exclude_zero in [False,True]:
            selected=sorted([r for r in group if not exclude_zero or int(r['seed'])!=0],key=lambda r:int(r['seed']))
            if not selected:continue
            for comparator in ['baseline','combined']:
                values=[r[comparator+'_speedup'] for r in selected];lo,hi=bootstrap_ratios(values)
                out.append({'instance':instance,'layout':layout,'comparator':comparator,'exclude_seed_zero':exclude_zero,
                            'seeds':';'.join(str(r['seed']) for r in selected),'n':len(values),'expected_n':9 if exclude_zero else 10,
                            'geometric_mean_speedup':geometric_mean(values),'median':statistics.median(values),
                            'sample_sd':statistics.stdev(values) if len(values)>1 else None,'min':min(values),'max':max(values),
                            'bootstrap_95_low':lo,'bootstrap_95_high':hi,'resamples':10000,'analysis_seed':20261117})
    return out


def circuit_inventory(root, rows):
    """Link each compiled input and metadata to its first archived batch."""
    distinct = {}
    for row in rows:
        digest = row.get('circuit_hash')
        if digest and digest not in distinct:
            distinct[digest] = row
    out = []
    for digest, row in sorted(distinct.items(), key=lambda item:(item[1]['family'],item[1]['instance'])):
        path = root / row['batch'] / 'circuits' / (row['instance']+'.json')
        circuit = json.loads(path.read_text())
        meta = circuit['metadata']
        out.append({'instance':row['instance'],'family':row['family'],'seed':row['seed'],
                    'circuit_hash':digest,'compiled_circuit':str(path.relative_to(root)),
                    'generator':meta.get('generator','synthetic fixture'),'generator_arguments':json.dumps(meta.get('generator_arguments',{}),sort_keys=True),
                    'source_qasm_sha256':meta.get('source_qasm_sha256'),'compiled_qasm_sha256':meta.get('compiled_qasm_sha256'),
                    'logical_qubits':circuit['nqubits'],'gate_count':len(circuit['gates']),
                    't_count':sum(g['name'] in {'t','tdg'} for g in circuit['gates']),
                    'approximate_rotations':meta.get('approximate_rotations'),'rotation_error_total':meta.get('rotation_error_total'),
                    'error_per_rotation':meta.get('error_per_rotation'),'parameter_binding':json.dumps(meta.get('parameter_binding',{}),sort_keys=True)})
    return out


def bottleneck_groups(rows, pairs):
    """Describe the paired runtime ratio by proximity to the supply lower bound."""
    by_id = {r['run_id']:r for r in rows}
    groups = defaultdict(list)
    for pair in pairs:
        if not pair['complete_policy_set'] or not {'pilot','full'} & set(pair['phases'].split(';')):
            continue
        joint = by_id[pair['joint_run_id']]
        factory_share = int(joint['factory_lower_bound']) / int(joint['runtime_beats'])
        if int(joint['t_count'])==0:
            group = 'Clifford only'
        elif factory_share >= .95:
            group = 'Within five percent of factory limit'
        else:
            group = 'Other T state circuits'
        groups[(pair['layout'],pair['factories'],group)].append(pair)
    out = []
    for (layout, factories, group), pairs in sorted(groups.items()):
        for comparator in ['baseline','combined']:
            ratios = [p[comparator+'_speedup'] for p in pairs]
            out.append({'layout':layout,'factories':factories,'group':group,'comparator':comparator,
                        'n_pairs':len(ratios),'geometric_mean_speedup':geometric_mean(ratios),
                        'wins':sum(r>1 for r in ratios),'ties':sum(r==1 for r in ratios),
                        'regressions':sum(r<1 for r in ratios)})
    return out


def component_tables(rows):
    done=[r for r in rows if r['status']=='completed']
    main={(r['circuit_hash'],r['config_json'],r['policy']):r for r in done if r['experiment']=='main'}
    ablations=[];groups=defaultdict(dict)
    for r in done:
        exp=r['experiment'];key=(r['circuit_hash'],r['config_json'],r['policy'])
        if exp.startswith('ablation_') and key in main:
            b=main[key];ablations.append({'instance':r['instance'],'layout':r['layout'],'policy':r['policy'],
                'component':exp[len('ablation_'):],'ablated_beats':r['runtime_beats'],'full_beats':b['runtime_beats'],
                'ratio':float(r['runtime_beats'])/float(b['runtime_beats']),'ablated_run_id':r['run_id'],'full_run_id':b['run_id']})
        if exp.startswith('interaction_'):
            pair,bits=exp[len('interaction_'):].rsplit('_',1);groups[(key,pair)][bits]=r
    interactions=[]
    for (_,pair),group in sorted(groups.items()):
        if set(group)!={'00','01','10','11'}:continue
        r=group['00'];v={k:float(x['runtime_beats']) for k,x in group.items()}
        interactions.append({'instance':r['instance'],'layout':r['layout'],'policy':r['policy'],'pair':pair,
             **{'T'+k:v[k] for k in v},'extra_savings_beats':v['10']+v['01']-v['00']-v['11'],
             **{'run_id_'+k:group[k]['run_id'] for k in group}})
    return ablations,interactions


def frontiers(rows):
    groups=defaultdict(list)
    for r in rows:
        if r['status']=='completed' and r.get('experiment') in {'main','factory','spare_0','spare_4','spare_8','banks_1','banks_4'}:
            if json.loads(r['config_json'])['supply']=='finite':groups[r['circuit_hash']].append(r)
    out=[]
    for _,group in sorted(groups.items()):
        for budget in sorted({int(r['physical_qubits']) for r in group}):
            for layout in ['point','line']:
                for policy_set in ['all','joint','combined']:
                    feasible=[r for r in group if r['layout']==layout and int(r['physical_qubits'])<=budget and (policy_set=='all' or r['policy']==policy_set)]
                    best=min(feasible,key=lambda r:(float(r['runtime_beats']),int(r['physical_qubits']),r['run_id'])) if feasible else None
                    out.append({'instance':group[0]['instance'],'circuit_hash':group[0]['circuit_hash'],'layout':layout,
                        'policy_set':policy_set,'budget':budget,'feasible':bool(best),'eligible_completed_runs':len(feasible),
                        'runtime_beats':best['runtime_beats'] if best else None,'allocated_physical_qubits':best['physical_qubits'] if best else None,
                        'run_id':best['run_id'] if best else None})
    return out


def sensitivities(rows):
    """Compare each changed scenario with its same-instance default."""
    done = [r for r in rows if r['status'] == 'completed']
    base = {(r['circuit_hash'],r['layout'],r['policy']):r for r in done if r['experiment']=='main'}
    records = []
    for r in done:
        if r['experiment'].startswith(('ablation_', 'interaction_')) or r['experiment']=='main':
            continue
        default = base.get((r['circuit_hash'],r['layout'],r['policy']))
        if default is None:
            continue
        records.append({'instance':r['instance'],'layout':r['layout'],'policy':r['policy'],
            'phases':r['phases'],'experiment':r['experiment'],'factories':r['factories'],
            'runtime_beats':r['runtime_beats'],'default_beats':default['runtime_beats'],
            'default_over_experiment':float(default['runtime_beats'])/float(r['runtime_beats']),
            'physical_qubits':r['physical_qubits'],'default_physical_qubits':default['physical_qubits'],
            'run_id':r['run_id'],'default_run_id':default['run_id']})
    return records


def representatives(rows, pairs):
    """Choose the extremes and closest-to-one pair separately on each layout."""
    by_id = {r['run_id']:r for r in rows}
    metrics = ('loads','stores','primitive_movements','displaced_states','runtime_beats','lower_bound',
               'memory_wait_gate_beats','contention_wait_gate_beats','magic_wait_gate_beats',
               'prefetch_useful','prefetch_unused','candidates_evaluated','candidate_truncations')
    out = []
    for layout in ['point','line']:
        selected = [r for r in pairs if r['experiment']=='main' and r['layout']==layout
                    and r['complete_policy_set'] and 'pilot' in r['phases']]
        if not selected:
            continue
        for label, rank in [('largest ratio',lambda r:-r['baseline_speedup']),
                            ('smallest ratio',lambda r:r['baseline_speedup']),
                            ('closest to parity',lambda r:abs(math.log(r['baseline_speedup'])))]:
            match = min(selected, key=lambda r:(rank(r),r['instance']))
            for key in ('joint_run_id','baseline_run_id'):
                r = by_id[match[key]]
                out.append({'selection_rule':label,'instance':r['instance'],'layout':layout,'policy':r['policy'],
                            'run_id':r['run_id'],'schedule':str(Path(r['batch'])/r['schedule']),
                            **{metric:r.get(metric) for metric in metrics}})
    return out


def analyze(final=False):
    coverage=audit()
    if final and not coverage['complete']:raise RuntimeError('Final reports blocked: registered matrix is incomplete')
    if coverage['errors']:raise RuntimeError(coverage['errors'])
    out=ROOT/'analysis';out.mkdir(exist_ok=True)
    rows=collect();pairs=comparisons(rows);ablations,interactions=component_tables(rows)
    tables={'all_runs':rows,'paired_comparisons':pairs,'family_summary':summaries(pairs),
            'graph_statistics':graph_statistics(pairs),'circuit_inventory':circuit_inventory(ROOT,rows),
            'factory_bound_groups':bottleneck_groups(rows,pairs),'ablations':ablations,'interactions':interactions,
            'matched_budget_frontier':frontiers(rows),'sensitivities':sensitivities(rows),
            'representative_schedules':representatives(rows,pairs)}
    for name,data in tables.items():write_csv(out/(name+'.csv'),data)
    manifest={'release_status':'final' if final else 'interim_not_for_final_inference',
              'source_hash':coverage['frozen_source'],'coverage':coverage['phases'],
              'analysis_code_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              'tables':{name:{'rows':len(data),'sha256':hashlib.sha256((out/(name+'.csv')).read_bytes()).hexdigest()} for name,data in tables.items()}}
    (out/'analysis_manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
    print(json.dumps(manifest,indent=2))

if __name__=='__main__':analyze('--final' in sys.argv)
