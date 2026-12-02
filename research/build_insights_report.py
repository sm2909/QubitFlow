"""Build the interpretation report using the same verified release as the data report."""
from collections import defaultdict
import math
import statistics

from build_raw_report import ROOT, FAMILIES, decimal, document, figure, integer, release_data, table


def geometric(values):
    return math.exp(statistics.mean(map(math.log,values)))


def build(root=ROOT):
    manifest, checks, tables=release_data(root)
    doc=document('QubitFlow Research Findings and Interpretation')
    summary=tables['family_summary']
    primary=[r for r in summary if r['family']=='pooled' and r['comparator']=='baseline']
    balanced=[r for r in summary if r['family']=='family_balanced' and r['comparator']=='baseline']
    doc.add_paragraph('The study asks whether coordinating gate order, qubit residency, storage placement, and transfers improves execution time with the same allocated hardware. The primary comparison pairs policies on identical compiled circuits and configurations. A separate comparison against the combined heuristic tests the added value of bounded lookahead.')
    doc.add_heading('1 Effect on default execution time',1)
    for r in primary:
        layout=r['layout']
        avg=next(b for b in balanced if b['layout']==layout)
        combined=next(x for x in summary if x['layout']==layout and x['family']=='pooled' and x['comparator']=='combined')
        doc.add_paragraph(
            f"On {layout.title()}-SAM, the joint scheduler beat the fastest applicable baseline on {r['wins']} of "
            f"{r['n_pairs']} instances, tied on {r['ties']}, and ran longer on {r['regressions']}. "
            f"The geometric mean speedup was {decimal(r['geometric_mean_speedup'])}× across instances and "
            f"{decimal(avg['geometric_mean_speedup'])}× with equal weight per workload family. "
            f"The corresponding speedup against the combined heuristic was {decimal(combined['geometric_mean_speedup'])}× "
            f"across instances, with {combined['regressions']} regressions.")
    doc.add_paragraph('The fastest baseline can be a different policy for each instance. It gives an empirical reference for the strongest schedule observed among the nine alternatives. The combined heuristic shares the joint policy’s mixed memory and register execution capability, so it provides a closer comparison for the effect of search.')
    figdir=root/'analysis'/'figures'
    figure(doc,figdir/'paired_speedup.png','Figure 1. Paired speedups at one finite factory. Each point is one circuit and layout.')
    doc.add_heading('2 Workload and seed dependence',1)
    family_rows=[r for r in summary if r['family'] in FAMILIES and r['comparator']=='baseline']
    table(doc,['Workload','SAM','Pairs','Geo mean','Wins','Ties','Losses'],[
        [FAMILIES[r['family']],r['layout'].title(),r['n_pairs'],decimal(r['geometric_mean_speedup']),
         r['wins'],r['ties'],r['regressions']] for r in family_rows], [2.39,.63,.65,.9,.8,.8,.83],range(2,7))
    for layout in ['point','line']:
        group=[r for r in family_rows if r['layout']==layout]
        best=max(group,key=lambda r:float(r['geometric_mean_speedup']))
        worst=min(group,key=lambda r:float(r['geometric_mean_speedup']))
        doc.add_paragraph(f"The family means on {layout.title()}-SAM range from "
            f"{decimal(worst['geometric_mean_speedup'])}× for {FAMILIES[worst['family']]} to "
            f"{decimal(best['geometric_mean_speedup'])}× for {FAMILIES[best['family']]}. "
            "The pooled estimate gives the 30 graph instances twice the total weight of all other pilot circuits combined.")
    graph=[r for r in tables['graph_statistics'] if r['comparator']=='baseline']
    table(doc,['Size','SAM','Seeds','Geo mean','95% low','95% high'],[
        [r['instance'].split('_')[-1],r['layout'].title(),r['n'],decimal(r['geometric_mean_speedup']),
         decimal(r['bootstrap_95_low']),decimal(r['bootstrap_95_high'])] for r in graph],
        [1,1.1,1,1.2,1.35,1.35],range(2,6))
    doc.add_paragraph('Ten-seed rows include all graph draws. Nine-seed rows omit seed zero, which was used during implementation. The intervals characterize variation across this graph generator and these sizes. Arithmetic, QFT, and GHZ results describe specific compiled circuits.')
    doc.add_heading('3 Evidence from the schedules',1)
    representatives=tables['representative_schedules']
    pair_rows=defaultdict(list)
    for r in representatives:
        pair_rows[(r['layout'],r['selection_rule'],r['instance'])].append(r)
    for (layout,rule,instance),rows in pair_rows.items():
        joint=next(r for r in rows if r['policy']=='joint')
        ref=next(r for r in rows if r['policy']!='joint')
        doc.add_heading(f'{layout.title()} SAM {rule}',2)
        doc.add_paragraph(f"{instance} took {integer(joint['runtime_beats'])} beats with joint and "
            f"{integer(ref['runtime_beats'])} beats with {ref['policy']}. The counts below identify changes "
            "in movement and readiness that can be checked against the primitive traces.")
        keys=['loads','stores','displaced_states','contention_wait_gate_beats','magic_wait_gate_beats','prefetch_useful']
        table(doc,['Metric','Joint','Comparator','Joint minus comparator'],[
            [key.replace('_',' ').capitalize(),integer(joint[key]),integer(ref[key]),integer(int(joint[key])-int(ref[key]))]
            for key in keys],[2.9,1.1,1.15,1.85],range(1,4))
        doc.add_paragraph(f"Joint run ID {joint['run_id']}. Comparator run ID {ref['run_id']}.")
        if rule!='closest to parity':
            figure(doc,figdir/f"trace_{joint['run_id']}.png",
                   f"Joint schedule excerpt for {instance} on {layout.title()}-SAM. Time is measured in code beats.")
    doc.add_paragraph('Movement counts establish differences in transfer work. Wait counts identify gate-level exposure to contention and magic shortages. Establishing an elapsed-time mechanism requires checking whether the changed activity lies on a limiting sequence of dependencies or reservations.')
    doc.add_heading('4 Component changes and interactions',1)
    ablations=defaultdict(list)
    interactions=defaultdict(list)
    for r in tables['ablations']:
        if r['policy']=='joint' and not r['instance'].startswith('synthetic_'):
            ablations[(r['component'],r['layout'])].append(float(r['ratio']))
    for r in tables['interactions']:
        if r['policy']=='joint' and not r['instance'].startswith('synthetic_'):
            interactions[(r['pair'],r['layout'])].append(float(r['extra_savings_beats']))
    table(doc,['Ablation','SAM','Pairs','Geo mean','Slower','Same','Faster'],[
        [component,layout.title(),len(group),decimal(geometric(group)),sum(v>1 for v in group),sum(v==1 for v in group),sum(v<1 for v in group)]
        for (component,layout),group in sorted(ablations.items())],[1.67,.67,.7,1,.99,.98,.99],range(2,7))
    doc.add_paragraph('An ablation ratio above one means the component helped on that matched configuration. A ratio below one means that disabling it improved the measured schedule. Placement fixes the eviction bank. Arbitration constrains operand transfer order. Their effects describe these particular controls.')
    table(doc,['Decision pair','SAM','Cases','Median beats','Positive','Zero','Negative'],[
        [pair.replace('_',' '),layout.title(),len(group),decimal(statistics.median(group),1),
         sum(v>0 for v in group),sum(v==0 for v in group),sum(v<0 for v in group)]
        for (pair,layout),group in sorted(interactions.items())],[2.24,.58,.61,.98,.89,.79,.91],range(2,7))
    doc.add_paragraph('The interaction compares the savings from enabling both components with the sum of the separate savings in code beats. Positive and negative values can arise because the components alter the set of available actions and the choices the bounded search evaluates. The four runtimes for each case are available in the interaction table.')
    doc.add_heading('5 Factory limits and hardware ceilings',1)
    figure(doc,figdir/'factory_sensitivity.png','Figure 2. Runtime as factory count changes. Each additional finite factory increases the allocated footprint.')
    figure(doc,figdir/'budget_frontier.png','Figure 3. Best measured runtime under the same budget ceiling for each layout.')
    ratios=defaultdict(list)
    for r in tables['sensitivities']:
        if r['policy']=='joint' and not r['instance'].startswith('synthetic_') and r['experiment'] in {'factory','idealized','reaction','search_larger'}:
            ratios[(r['experiment'],r['factories'],r['layout'])].append(float(r['default_over_experiment']))
    table(doc,['Scenario','Factories','SAM','Pairs','Geo mean','Min','Max'],[
        [scenario.replace('_',' '),factories,layout.title(),len(values),decimal(geometric(values)),decimal(min(values)),decimal(max(values))]
        for (scenario,factories,layout),values in sorted(ratios.items())],[1.67,.83,.64,.73,1.07,1.03,1.03],range(3,7))
    doc.add_paragraph('The table uses default runtime divided by scenario runtime. The idealized supply profile isolates production availability under the same transfer and injection resource rules. Its runtime belongs to a diagnostic model. The budget frontier compares layouts after enforcing a common ceiling on the sampled finite configurations, and inherits the configuration range sampled by this study.')
    bounded=[r for r in tables['factory_bound_groups'] if r['comparator']=='baseline']
    table(doc,['SAM','Factories','Runtime group','Pairs','Geo mean','Losses'],[
        [r['layout'].title(),r['factories'],r['group'],r['n_pairs'],decimal(r['geometric_mean_speedup']),r['regressions']]
        for r in bounded],[.7,.7,2.95,.7,1.04,.91],range(3,6))
    doc.add_paragraph('The factory comparison groups T-state circuits by whether the supply lower bound accounts for at least 95 percent of joint runtime. Near the bound, faster scheduling has little room to improve runtime under the same supply assumptions. The baselines can still leave more slack than the joint schedule. Because group membership uses measured joint runtime, the grouping is descriptive.')
    doc.add_heading('6 What the model can establish',1)
    doc.add_paragraph('The geometry, buffer ownership, factory backpressure, and area conversion are documented modeling choices. Code distance 15 is held fixed. The study measures simulated execution time and allocated area under those choices. Numerical agreement with the LSQCA paper requires matching both the original circuit inputs and the reported configuration.')
    doc.add_paragraph('A replayed schedule that reaches its dependency or finite-factory lower bound certifies an optimum under the full study model. Exhaustion of canonical demand actions certifies that restricted action set. Wider cases can have a loose lower bound because scan movement and conflicting routes are omitted from the bound.')
    doc.add_paragraph('The policy allows bounded search and conservatively reserves shared resources. Coverage of the captured traces includes regressions, candidate truncations, and simulation wall time. Wall time reflects concurrent workers and the study machine. It measures scheduling effort separately from fault-tolerant execution time.')
    doc.add_paragraph(f"The experiment archive contains {checks['unique_schedules_replayed']:,} unique replayed schedules. "
        f"Source SHA-256 {manifest['source_hash']}.")
    out=root/'reports'
    out.mkdir(exist_ok=True)
    path=out/'QubitFlow Research Findings and Interpretation.docx'
    doc.save(path)
    return path


if __name__=='__main__':
    print(build())
