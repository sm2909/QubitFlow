"""Create paper figures from the released tables and replay-validated traces."""
import csv
import json

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np

from audit_coverage import ROOT
from qubitflow.report import trace_plot


def read(folder, name):
    with (folder / (name + '.csv')).open(newline='') as stream:
        return list(csv.DictReader(stream))


def figures(root=ROOT):
    analysis = root / 'analysis'
    manifest = json.loads((analysis / 'analysis_manifest.json').read_text())
    validation = json.loads((analysis / 'release_validation.json').read_text())
    if manifest['release_status'] != 'final' or validation['source_hash'] != manifest['source_hash']:
        raise RuntimeError('Plots require a verified final dataset')
    folder = analysis / 'figures'
    folder.mkdir(exist_ok=True)
    plt.rcParams.update({'font.size': 9, 'axes.spines.top': False, 'axes.spines.right': False,
                         'figure.constrained_layout.use': True, 'pdf.fonttype': 42})
    colors = {'point': '#244d72', 'line': '#b35637'}

    def save(figure, name):
        for extension in ['png', 'pdf']:
            figure.savefig(folder / f'{name}.{extension}', dpi=240)
        plt.close(figure)

    pairs = [r for r in read(analysis, 'paired_comparisons') if r['experiment']=='main'
             and 'pilot' in r['phases'] and r['complete_policy_set']=='True']
    families = ['cdkm','hrs','parallel_cdkm','qft','ghz','graphstate']
    labels = ['CDKM', 'HRS', 'Parallel CDKM', 'QFT', 'GHZ', 'Graph states']
    fig, axes = plt.subplots(2, 1, figsize=(7, 4.8), sharex=True)
    for ax,(key,title) in zip(axes,[('baseline_speedup','Fastest baseline'),('combined_speedup','Combined heuristic')]):
        for layout,offset in [('point',-.12),('line',.12)]:
            for i,family in enumerate(families):
                values = sorted(float(r[key]) for r in pairs if r['family']==family and r['layout']==layout)
                x = i+offset + np.linspace(-.08,.08,len(values)) if len(values)>1 else [i+offset]
                ax.scatter(x,values,alpha=.62,s=14,c=colors[layout],label=layout.title() if i==0 else None)
        ax.axhline(1,color='.35',lw=.8,linestyle='--')
        ax.set(ylabel='Speedup',title=title,yscale='log')
        ax.legend(frameon=False,loc='best')
    axes[-1].set_xticks(range(len(labels)),labels)
    save(fig,'paired_speedup')

    factory_cases = ['cdkm_16_s0','hrs_3_s0','qft_8_s0','graphstate_32_s0']
    rows = read(analysis,'all_runs')
    fig, axes = plt.subplots(2,2,figsize=(7,4.8))
    for ax,case in zip(axes.flat,factory_cases):
        for layout in ['point','line']:
            for policy,style in [('joint','-'),('combined','--')]:
                selected = [r for r in rows if r.get('instance')==case and r.get('layout')==layout
                            and r.get('policy')==policy and r.get('experiment') in {'main','factory'}
                            and r['status']=='completed']
                points=sorted((int(r['factories']),int(r['runtime_beats'])) for r in selected)
                if points:
                    ax.plot(*zip(*points),color=colors[layout],ls=style,marker='o',ms=3,
                            label=f'{layout.title()} {policy}')
        ax.set(title=case,ylabel='Code beats',xlabel='Factories',xticks=[1,2,4])
    axes[0,0].legend(frameon=False,fontsize=7)
    save(fig,'factory_sensitivity')

    frontiers = read(analysis,'matched_budget_frontier')
    fig,axes=plt.subplots(2,2,figsize=(7,4.8))
    for ax,case in zip(axes.flat,factory_cases):
        for layout in ['point','line']:
            points=sorted((int(r['budget']),int(r['runtime_beats'])) for r in frontiers
                          if r['instance']==case and r['layout']==layout
                          and r['policy_set']=='all' and r['feasible']=='True')
            if points:
                ax.step(*zip(*points),color=colors[layout],where='post',label=layout.title())
        ax.set(title=case,ylabel='Code beats',xlabel='Total physical qubit ceiling')
        ax.ticklabel_format(style='plain',axis='x')
    axes[0,0].legend(frameon=False)
    save(fig,'budget_frontier')

    seen = set()
    for row in read(analysis,'representative_schedules'):
        run_id=row['run_id']
        if run_id not in seen:
            trace_plot(root / row['schedule'], folder / f'trace_{run_id}.png')
            seen.add(run_id)


if __name__=='__main__':
    figures()
