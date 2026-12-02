"""Tables and static research figures regenerated exclusively from saved CSV/JSON."""
from __future__ import annotations
from collections import Counter, defaultdict
import csv
import json
import math
from pathlib import Path
import statistics
import os
os.environ.setdefault('MPLCONFIGDIR','/tmp/qubitflow-matplotlib')
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from .experiments import write_csv
from .model import load_json


def report(output):
    output=Path(output)
    rows=list(csv.DictReader((output/'metrics.csv').open()))
    complete=[r for r in rows if r['status']=='completed' and r.get('validated') in {'True','true'}]
    figures=output/'figures';figures.mkdir(exist_ok=True)
    main=[r for r in complete if r['experiment']=='main']
    grouped=defaultdict(list)
    for r in main:grouped[(r['instance'],r['layout'],r['config_json'])].append(r)
    comparisons=[]
    for (instance,layout,_), group in sorted(grouped.items()):
        baselines=[r for r in group if r['policy']!='joint']
        if not baselines:continue
        strongest=min(baselines,key=lambda r:float(r['runtime_beats']))
        for r in group:
            comparisons.append({'instance':instance,'layout':layout,'policy':r['policy'],
                'runtime_beats':r['runtime_beats'],'physical_qubits':r['physical_qubits'],
                'strongest_baseline':strongest['policy'],'speedup':float(strongest['runtime_beats'])/max(1,float(r['runtime_beats'])),
                'regression':float(r['runtime_beats'])>float(strongest['runtime_beats'])})
    write_csv(output/'policy_comparison.csv',comparisons)
    # Compare both architectures under exactly the same budget ceiling for each instance.
    frontier=[]
    finite=[r for r in complete if r['label']=='study_model']
    for instance in sorted({r['instance'] for r in finite}):
        data=[r for r in finite if r['instance']==instance and r['experiment'] in {'main','factory','spare_0','spare_4','spare_8','banks_1','banks_4'}]
        budgets=sorted({int(r['physical_qubits']) for r in data})
        for budget in budgets:
            for layout in ['point','line']:
                feasible=[r for r in data if r['layout']==layout and int(r['physical_qubits'])<=budget]
                best=min(feasible,key=lambda r:float(r['runtime_beats'])) if feasible else None
                frontier.append({'instance':instance,'budget':budget,'layout':layout,'feasible':bool(best),
                                 'runtime_beats':best['runtime_beats'] if best else '',
                                 'allocated_physical_qubits':best['physical_qubits'] if best else '',
                                 'run_id':best['run_id'] if best else ''})
    write_csv(output/'matched_budget_frontier.csv',frontier)
    def save(name):
        plt.tight_layout();plt.savefig(figures/(name+'.png'),dpi=160);plt.savefig(figures/(name+'.pdf'));plt.close()
    joint=[r for r in comparisons if r['policy']=='joint']
    if joint:
        plt.figure(figsize=(max(8,min(20,len(joint)*.28)),4))
        plt.bar(range(len(joint)),[r['speedup'] for r in joint],color=['#347f78' if r['speedup']>=1 else '#b7564d' for r in joint])
        plt.axhline(1,color='black',lw=.8)
        plt.xticks(range(len(joint)),[r['instance']+' / '+r['layout'] for r in joint],rotation=90,fontsize=6)
        plt.ylabel('Strongest baseline time / joint time');plt.title('Per-instance results; values below 1 are regressions');save('policy_speedup')
    if frontier:
        instances=sorted({r['instance'] for r in frontier})[:6]
        fig,axs=plt.subplots(len(instances),1,figsize=(7,2.5*len(instances)),squeeze=False)
        for ax,instance in zip(axs[:,0],instances):
            for layout in ['point','line']:
                points=[r for r in frontier if r['instance']==instance and r['layout']==layout and r['feasible']]
                ax.step([r['budget'] for r in points],[float(r['runtime_beats']) for r in points],where='post',label=layout)
            ax.set_title(instance);ax.set_ylabel('Code beats');ax.legend()
        axs[-1,0].set_xlabel('Matched total physical-qubit budget');save('runtime_budget_frontier')
    factory=[r for r in finite if r['experiment'] in {'main','factory'} and r['policy'] in {'combined','joint'}]
    if factory:
        plt.figure(figsize=(8,5))
        keys=sorted({(r['instance'],r['layout'],r['policy']) for r in factory})
        for instance,layout,policy in keys[:24]:
            points=sorted([r for r in factory if (r['instance'],r['layout'],r['policy'])==(instance,layout,policy)],key=lambda r:int(r['factories']))
            plt.plot([int(r['factories']) for r in points],[float(r['runtime_beats']) for r in points],marker='o',label=f'{instance}/{layout}/{policy}')
        plt.xlabel('Factories');plt.ylabel('Code beats');plt.title('Finite supply; each configuration has its own charged footprint')
        plt.legend(fontsize=5,ncol=2);save('factory_sensitivity')
    ablations=[r for r in complete if r['experiment'].startswith(('ablation_','interaction_'))]
    write_csv(output/'ablations.csv',ablations)
    if ablations:
        groups=defaultdict(list)
        baseline={(r['instance'],r['layout'],r['policy']):float(r['runtime_beats']) for r in main}
        for r in ablations:
            key=(r['instance'],r['layout'],r['policy'])
            if key in baseline and baseline[key]>0:groups[(r['experiment'],r['policy'])].append(float(r['runtime_beats'])/baseline[key])
        plt.figure(figsize=(max(9,len(groups)*.25),5))
        labels=list(sorted(groups));means=[statistics.geometric_mean(groups[k]) for k in labels]
        plt.bar(range(len(labels)),means,color='#526b91');plt.axhline(1,color='black',lw=.8)
        plt.xticks(range(len(labels)),['/'.join(k) for k in labels],rotation=90,fontsize=6)
        plt.ylabel('Geometric mean time / full policy time');save('component_interactions')
    interactions=[]
    for a,b in [('reordering','retention'),('prefetch','eviction'),('placement','arbitration')]:
        groups=defaultdict(dict)
        prefix=f'interaction_{a}_{b}_'
        for r in complete:
            if r['experiment'].startswith(prefix):groups[(r['instance'],r['layout'],r['policy'])][r['experiment'][-2:]]=float(r['runtime_beats'])
        for key,v in groups.items():
            if set(v)=={'00','01','10','11'}:
                interactions.append({'instance':key[0],'layout':key[1],'policy':key[2],'pair':f'{a}/{b}',
                    'neither':v['00'],'a_only':v['10'],'b_only':v['01'],'both':v['11'],
                    'extra_savings_beats':v['10']+v['01']-v['00']-v['11']})
    write_csv(output/'interaction_effects.csv',interactions)
    variability=[]
    group_seed=defaultdict(list)
    for r in main:
        if r['family']=='graphstate':group_seed[(r['instance'].rsplit('_s',1)[0],r['layout'],r['policy'])].append(float(r['runtime_beats']))
    for key,values in group_seed.items():
        variability.append({'instance_family':key[0],'layout':key[1],'policy':key[2],'n_seeds':len(values),
                            'mean':statistics.mean(values),'std_across_seeds':statistics.stdev(values) if len(values)>1 else '',
                            'min':min(values),'max':max(values)})
    write_csv(output/'seed_variability.csv',variability)
    # Representative trace: fastest/slowest joint ratios, including regressions when present.
    representatives=[]
    for c in sorted(joint,key=lambda r:r['speedup'])[:1]+sorted(joint,key=lambda r:-r['speedup'])[:1]:
        for r in main:
            if r['instance']==c['instance'] and r['layout']==c['layout'] and r['policy'] in {'joint',c['strongest_baseline']}:
                if r['run_id'] not in representatives:
                    trace_plot(output/r['schedule'],figures/f"trace_{r['run_id']}.png")
                    representatives.append(r['run_id'])
    counts=Counter(r['status'] for r in rows)
    lines=['# QubitFlow experiment report','',f'Runs: {dict(counts)}. Only independently replay-validated completed runs enter performance tables.',
           '', 'These are study-model results, not a numerical reproduction of LSQCA. See `docs/MODEL.md` for geometric assumptions and conservative reservations.',
           '', 'Idealized supply is excluded from physical-budget frontiers. Seed variation is measured across graph instances; deterministic reruns are not uncertainty samples.',
           '', '| Instance | Layout | Joint beats | Strongest completed baseline | Speedup |', '|---|---|---:|---|---:|']
    for r in joint:lines.append(f"| {r['instance']} | {r['layout']} | {r['runtime_beats']} | {r['strongest_baseline']} | {r['speedup']:.3f} |")
    lines+=['','A strongest-completed-baseline comparison is provisional if another baseline timed out or failed. Detailed statuses are retained in `metrics.csv`.',
            '', 'Wait metrics are sums over ready, undispatched gates and can overlap across gates. They must not be added to elapsed runtime.',
            '', 'Interaction extra savings = T(A only) + T(B only) − T(neither) − T(both); positive values indicate more-than-additive runtime savings.',
            '', f'Representative trace run IDs: {", ".join(representatives)}. Loads/stores and state displacement in the schedule JSON explain changes in transfer work; the diagrams show overlap.']
    (output/'REPORT.md').write_text('\n'.join(lines)+'\n')
    return {'runs':len(rows),'completed':len(complete),'report':str(output/'REPORT.md')}


def trace_plot(schedule,path):
    result=load_json(schedule)
    txs=result['transactions'][:150]
    fig,ax=plt.subplots(figsize=(12,5))
    lanes={'load':0,'store':1,'gate':2,'scan':3}
    colors={'load':'#377eab','store':'#c78c43','gate':'#448b65','scan':'#776094'}
    for tx in txs:
        lane=lanes[tx['kind']]
        ax.broken_barh([(tx['start'],max(.15,tx['end']-tx['start']))],(lane-.35,.7),facecolors=colors[tx['kind']],alpha=.65)
        if len(txs)<50:ax.text(tx['start'],lane,str(tx['parent']),fontsize=5)
    ax.set_yticks(list(lanes.values()),list(lanes));ax.set_xlabel('Code beats')
    ax.set_title(f"{result['circuit']['name']} · {result['config']['layout']} · {result['policy']} (first 150 transactions)")
    fig.tight_layout();fig.savefig(path,dpi=160);plt.close(fig)
