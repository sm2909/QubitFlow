"""Build the explicitly incomplete November snapshot and its catalogue ledger."""
from pathlib import Path
import csv, json, hashlib, statistics, math
from collections import Counter
from docx import Document
import build_raw_report as raw
import build_insights_report as insights

dest=Path(__file__).resolve().parents[1]/'reports'
data=dest/'data'
root=data/'research'
def rows(p):
    with p.open(newline='') as f: return list(csv.DictReader(f))
def read(p): return json.loads(p.read_text())
def snapshot(root):
    m=read(root/'analysis/analysis_manifest.json')
    audit=read(root/'coverage_audit.json')
    assert not audit['errors'] and audit['frozen_source']==m['source_hash']
    tables={}
    for n,info in m['tables'].items():
        p=root/'analysis'/(n+'.csv')
        assert hashlib.sha256(p.read_bytes()).hexdigest()==info['sha256']
        tables[n]=rows(p)
        assert len(tables[n])==info['rows']
    return m,{'unique_schedules_replayed':audit['unique_completed_run_ids']},tables

registry=read(root/'registered_manifest.json')['catalogue']
observed={}
def add(inst,layout,policy,record,cohort):
    key=(inst,layout,policy)
    assert key not in observed and int(record['runtime_beats'])>0
    observed[key]=(record['run_id'],record['runtime_beats'],cohort)
for p in root.glob('catalogue/*/metrics.csv'):
    for r in rows(p):
        if r['status']=='completed' and r['validated']=='True':add(r['instance'],r['layout'],r['policy'],r,'original')
for size in (4,8):
    for r in rows(data/'ae_recovery'/str(size)/'metrics.csv'):
        assert r['validated']=='True'
        add(r['instance'],r['layout'],r['policy'],r,'AE source export repair')
for r in read(data/'large_recovery/shor18/batch_status.json').values():
    if r['status']=='completed':
        assert r['validation']['valid']
        add('shor_18_s0',r['layout'],r['policy'],dict(r['metrics'],run_id=r['run_id']),'large circuit recovery')
assert len(observed)==1780
cases=[]
for spec in registry:
    name=f"{spec['family']}_{spec['size']}_s{spec['seed']}"
    for layout in ('point','line'):
        for policy in raw.POLICIES:
            v=observed.get((name,layout,policy),('','','unresolved'))
            cases.append((name,layout,policy,*v))
with (data/'catalogue_outcomes.csv').open('w',newline='') as f:
    w=csv.writer(f);w.writerow(('instance','layout','policy','run_id','runtime_beats','cohort'));w.writerows(cases)
assert len(cases)==1860 and sum(not r[3] for r in cases)==80
routes=[r for p in data.glob('route_recovery/*/*/metrics.csv') for r in rows(p)]
horizons=rows(next(data.glob('fixed_prefetch_sweep/*/paired_results.csv')))
assert len(routes)==90 and all(r['validated']=='True' for r in routes)
assert len(horizons)==540 and all(r['status']=='completed' for r in horizons)
for mod in (raw,insights):
    mod.release_data=snapshot
    p=mod.build(root); d=Document(p)
    intro=d.paragraphs[1]
    intro.insert_paragraph_before('Observed results through 22 November 2026. The pilot and synthetic studies are complete. The extended catalogue contains validated timings for 1,780 of 1,860 requests. Each successful simulation passed independent replay at execution. The all-schedules release replay remains pending.')
    for para in d.paragraphs:
        if 'schedule checksum index' in para.text:para.text='The accompanying data supplement includes full-precision per-run metrics, analysis tables, recovery checkpoints and a catalogue ledger containing every requested policy and layout. Empty runtime fields identify unresolved requests.'
        if 'Unique replayed schedules:' in para.text:para.text=para.text.replace('Unique replayed schedules:', 'Distinct schedules validated in the original execution:')
        if 'extended MQT' in para.text: pass
    d.add_page_break()
    d.add_heading('Recovery results and outstanding experiments',1)
    d.add_paragraph('The original run tables retain their original statuses. Three four-bank Line-SAM schedules were rejected because another movement occupied a CNOT parity route. A separate scheduler version tested future route occupancy. Both policies were rerun on every circuit in that stratum. All 90 schedules passed the original validator.')
    raw.table(d,['Catalogue input','Validated / planned','Last observed outcome'],[
        ['Amplitude estimation 16','0 / 20','Two memory failures. Remaining 18 policies and layouts deferred.'],
        ['Grover 16','0 / 20','Two schedules exhausted memory in independent replay. Remaining 18 deferred.'],
        ['Shor 42','0 / 20','Compilation failed under the 36 GiB address-space limit.'],
        ['Shor 58','0 / 20','Compilation failed under the 36 GiB address-space limit.']], [1.55,1.4,4.05])
    d.add_paragraph('The completed catalogue covers all ten policies on both layouts for 89 of 93 registered generator and size combinations. Amplitude estimation at widths 4 and 8 contributed 40 recovery results. Shor 18 contributed 19 additional runs alongside one original validated schedule.')
    raw.table(d,['Recovery input','Layout','Joint beats','Fastest baseline beats','Baseline / joint'],[
      [n,l,format(int(observed[n,l,'joint'][1]),','),format(min(int(observed[n,l,k][1]) for k in raw.POLICIES if k!='joint'),','),f"{min(int(observed[n,l,k][1]) for k in raw.POLICIES if k!='joint')/int(observed[n,l,'joint'][1]):.4f}"] for n in ['ae_4_s0','ae_8_s0','shor_18_s0'] for l in ['point','line']], [1.55,.7,1.45,1.8,1.5])
    d.add_heading('Prefetch horizon and initial placement',2)
    d.add_paragraph('The fixed-order prefetch sweep compared three horizons with the original 4K control. K is the two-register capacity. Each row covers 45 circuits, two layouts and both fixed-order prefetch policies.')
    for_table=[]
    for h in ('1','2','8'):
        z=[int(r['runtime_beats'])-int(r['control_4k_runtime_beats']) for r in horizons if r['multiplier']==h]
        for_table.append([h+'K',len(z),sum(x<0 for x in z),z.count(0),sum(x>0 for x in z),f'{min(z):,} to {max(z):,}'])
    raw.table(d,['Horizon','Pairs','Faster','Tied','Slower','Beat difference range'],for_table,[1,.7,.8,.8,.8,2.9])
    d.add_paragraph('Across the 180 matched initial-placement pairs, round-robin was faster for 109, sequential was faster for 46, and 25 tied. Both placements were measured on the same circuit, layout and policy.')
    if mod==insights:
        d.add_paragraph('The best-of-two placement result is retrospective. A deployable placement rule would have to choose before observing both runtimes. The four missing catalogue inputs also limit scale claims: compilation and replay failed on large circuits, so the measured subset cannot establish performance at those sizes.')
        d.add_paragraph('For the 45-circuit pilot, equal weighting of the six families reduces the estimated advantage from 1.171× to 1.055× on Point-SAM and from 1.068× to 1.039× on Line-SAM. The data support a workload-dependent scheduling advantage at matched hardware, with documented regressions. They do not establish universal dominance or a physical-device speedup.')
    else:
        d.add_paragraph('The fixed-cadence alternative to the full-buffer factory restart rule has no measured comparison in this snapshot. Physical-device execution, expanded four- and eight-register geometries and a numerical reproduction of the published LSQCA workloads are outside the measured results.')
    if mod==insights: d.add_paragraph('Factory backpressure sensitivity remains unmeasured. Expanded four- and eight-register geometries and physical-device experiments were outside the evaluated model.')
    d.save(dest/p.name); p.unlink()
