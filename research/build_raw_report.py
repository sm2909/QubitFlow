"""Build the factual Word report from a final, independently verified study release."""
from collections import defaultdict
import csv
import hashlib
import json
from pathlib import Path
import statistics

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor

PROJECT = Path(__file__).resolve().parents[1]
ROOT = PROJECT / 'artifacts' / 'research'
POLICIES = {
    'lsqca': 'LSQ', 'demand_lru': 'D LRU', 'demand_fnu': 'D FNU',
    'prefetch_lru': 'P LRU', 'prefetch_fnu': 'P FNU',
    'dag_lru': 'G LRU', 'dag_fnu': 'G FNU', 'max_unlock': 'Unlock',
    'combined': 'Comb', 'joint': 'Joint',
}
FAMILIES = {
    'cdkm':'CDKM adders', 'hrs':'HRS multipliers', 'parallel_cdkm':'Parallel CDKM adders',
    'qft':'Quantum Fourier transform', 'ghz':'GHZ chains', 'graphstate':'Graph states',
}


def read_json(path):
    return json.loads(path.read_text())


def release_data(root):
    analysis = root / 'analysis'
    manifest = read_json(analysis / 'analysis_manifest.json')
    checks = read_json(analysis / 'release_validation.json')
    if (manifest['release_status'] != 'final' or checks['status'] != 'passed'
            or manifest['source_hash'] != checks['source_hash'] or manifest['coverage'] != checks['coverage']):
        raise RuntimeError('The final analysis and validation records do not match')
    tables = {}
    for name, info in manifest['tables'].items():
        path = analysis / f'{name}.csv'
        if hashlib.sha256(path.read_bytes()).hexdigest() != info['sha256']:
            raise RuntimeError(f'Analysis table changed since release: {path}')
        with path.open(newline='') as stream:
            tables[name] = list(csv.DictReader(stream))
        if len(tables[name]) != info['rows']:
            raise RuntimeError(f'Analysis row count changed since release: {path}')
    return manifest, checks, tables


def xml(parent, tag, attrs=None):
    child = OxmlElement(f'w:{tag}')
    for name, value in (attrs or {}).items():
        child.set(qn('w:' + name), str(value))
    parent.append(child)
    return child


def document(title):
    doc = Document()
    doc.core_properties.title = title
    doc.core_properties.author = 'QubitFlow'
    s = doc.sections[0]
    s.page_width, s.page_height = Inches(8.5), Inches(11)
    s.left_margin = s.right_margin = Inches(.75)
    s.top_margin = s.bottom_margin = Inches(.72)
    for name, size in [('Normal',10.5),('Title',25),('Heading 1',16),('Heading 2',12),('Caption',9)]:
        style=doc.styles[name]
        style.font.name='Calibri'
        style.font.size=Pt(size)
        style.font.color.rgb=RGBColor(0,0,0)
        style.paragraph_format.space_after=Pt(6)
        if name=='Title':
            for border in style.element.xpath('.//w:pBdr'):
                border.getparent().remove(border)
        if name=='Caption':
            style.paragraph_format.keep_with_next=True
    doc.add_paragraph(title,style='Title')
    footer=s.footer.paragraphs[0]
    footer.alignment=WD_ALIGN_PARAGRAPH.RIGHT
    footer.add_run('QubitFlow  |  ').font.size=Pt(9)
    xml(footer._p,'fldSimple',{'instr':'PAGE'})
    return doc


def table(doc, headers, records, widths, numeric=()):
    t = doc.add_table(rows=1, cols=len(headers))
    t.autofit=False
    for column, width in zip(t.columns,widths):
        column.width=Inches(width)
    props=t._tbl.tblPr
    borders=xml(props,'tblBorders')
    for edge in ('top','bottom','left','right','insideH','insideV'):
        xml(borders,edge,{'val':'single','sz':4,'color':'CDD3DA'})
    margins=xml(props,'tblCellMar')
    for edge in ('top','bottom','left','right'):
        xml(margins,edge,{'w':62,'type':'dxa'})
    xml(t.rows[0]._tr.get_or_add_trPr(),'tblHeader')
    for i, values in enumerate([headers,*records]):
        row=t.rows[0] if i==0 else t.add_row()
        xml(row._tr.get_or_add_trPr(),'cantSplit')
        for j,(cell,width,value) in enumerate(zip(row.cells,widths,values)):
            cell.width=Inches(width)
            p=cell.paragraphs[0]
            p.paragraph_format.space_after=Pt(0)
            if j in numeric:
                p.alignment=WD_ALIGN_PARAGRAPH.RIGHT
            run=p.add_run(str(value))
            run.font.size=Pt(8.5)
            run.bold=i==0
            if i==0:
                xml(cell._tc.get_or_add_tcPr(),'shd',{'fill':'E9EEF3'})
    doc.add_paragraph().paragraph_format.space_after=Pt(2)
    return t


def integer(value):
    return f'{int(float(value)):,}' if value not in (None,'') else '—'


def decimal(value, places=3):
    return f'{float(value):,.{places}f}' if value not in (None,'') else '—'


def figure(doc, path, caption):
    p=doc.add_paragraph()
    p.paragraph_format.keep_with_next=True
    p.alignment=WD_ALIGN_PARAGRAPH.CENTER
    p.add_run().add_picture(str(path),width=Inches(6.65))
    p=doc.add_paragraph(caption,style='Caption')
    p.paragraph_format.keep_with_next=False


def build(root=ROOT):
    manifest, checks, tables=release_data(root)
    doc=document('QubitFlow Experimental Results')
    doc.add_paragraph('This record covers application circuits, synthetic stress tests, hardware and scheduling sensitivities, and the extended MQT Bench catalogue. Runtime is reported in code beats and allocated hardware in physical qubits.')
    doc.add_heading('1 Run coverage and provenance',1)
    table(doc,['Phase','Requested','Completed','Other recorded','Unrecorded'],[
        (name.title(),integer(info['planned']),integer(info['statuses'].get('completed',0)),
         integer(info['recorded']-info['statuses'].get('completed',0)),integer(info['unrecorded']))
        for name in ['pilot','development','full','catalogue'] for info in [manifest['coverage'][name]]], [1.55,1.25,1.25,1.45,1.5],range(1,5))
    doc.add_paragraph(f"Unique replayed schedules: {checks['unique_schedules_replayed']:,}. The full phase reuses the pilot’s default runs. The run ID identifies the compiled circuit, configuration, policy, options, scenario, and source.")
    doc.add_paragraph('Package source SHA-256\n'+manifest['source_hash'])
    doc.add_paragraph('Qiskit 2.2.3, MQT Bench 2.0.1, and pygridsynth 2.0.0. The archived dependency lock records the full environment. The frontend keeps conservative wire dependencies and uses a Clifford+T gate set with explicit preparation, measurement, and reset. The circuit-wide approximation allowance is 10⁻⁶, divided over the approximate rotations in each circuit.')
    doc.add_heading('2 Units and configuration',1)
    doc.add_paragraph('One code beat is 15 error-correction cycles. Both default layouts have two banks and two computation registers. Finite factories start from empty buffers, produce one state per factory every 15 code beats, and use two buffers per factory. Allocated area includes storage, scan cells, computation registers and auxiliaries, factories, buffers, and delivery resources. The accounting uses 450 physical qubits per cell and 176 cells per factory in the default model.')
    doc.add_paragraph('Wait columns count gate-beats over ready gates awaiting dispatch. A single elapsed beat can count toward several gates. Displaced states count each state moved by a scan primitive. Prefetch is useful if the state is used before eviction. Wall times were measured with concurrent workers.')
    migration = root / 'migration_provenance.json'
    if migration.exists():
        info = read_json(migration)
        doc.add_paragraph(f"{info['transferred_replay_validated_runs']:,} archived runs retain wall-clock times from "
            f"{info['source_platform']}. Subsequent runs used {info['destination_platform']}. "
            "The run table records the wall-time platform for each row.")
    doc.add_heading('3 Default runtime by policy',1)
    doc.add_paragraph('All entries are code beats at one factory. LSQ denotes the reconstructed LSQCA policy. D and P denote fixed order with demand loading and prefetching. G denotes the DAG-aware policy. FNU denotes farthest next use, and Comb denotes the combined heuristic.')
    rows = tables['all_runs']
    pilot=defaultdict(dict)
    for r in rows:
        if 'pilot' in r['phases'] and r['experiment']=='main':
            pilot[(r['family'],r['instance'],r['layout'])][r['policy']]=r
    for family, title in FAMILIES.items():
        doc.add_heading(title,2)
        records=[]
        for (f,instance,layout),policies in sorted(pilot.items()):
            if f!=family:continue
            records.append([instance.removeprefix(family+'_').replace('_s',' / '),layout.title(),
                            *[integer(policies.get(policy,{}).get('runtime_beats')) for policy in POLICIES]])
        table(doc,['Size / seed','SAM',*POLICIES.values()],records,[.84,.52,*([.564]*10)],range(2,12))
    doc.add_heading('4 Pilot circuit and allocation records',1)
    default = {(r['instance'],r['layout']):r for r in rows if 'pilot' in r['phases']
               and r['experiment']=='main' and r['policy']=='joint'}
    inventory = [r for r in tables['circuit_inventory'] if (r['instance'],'point') in default]
    table(doc,['Circuit','Logical qubits','Gates','T gates','Point physical qubits','Line physical qubits'],[
        [r['instance'],integer(r['logical_qubits']),integer(r['gate_count']),integer(r['t_count']),
         integer(default[(r['instance'],'point')]['physical_qubits']),
         integer(default[(r['instance'],'line')]['physical_qubits'])]
        for r in inventory],[1.72,.86,.88,.81,1.36,1.37],range(1,6))
    doc.add_paragraph('The circuit record includes explicit preparation and measurement. The circuit inventory links each row to the compiled DAG and its source and compiled QASM hashes.')
    doc.add_heading('5 Descriptive paired statistics',1)
    summary=tables['family_summary']
    table(doc,['Layout','Group','Comparator','Pairs','Geo mean','Median','Min','Max'],[
        [r['layout'].title(),FAMILIES.get(r['family'],r['family'].replace('_',' ')),r['comparator'],
         integer(r['n_pairs']),*[decimal(r[key]) for key in ['geometric_mean_speedup','median_speedup','min_speedup','max_speedup']]]
        for r in summary],[.62,1.76,1.02,.54,.84,.76,.73,.73],range(3,8))
    doc.add_paragraph('Speedup is comparator runtime divided by joint runtime. The baseline column uses the lowest runtime among the nine non-joint policies. Family-balanced geometric means weight the six family means equally.')
    doc.add_heading('6 Random graph seed variation',1)
    graph=tables['graph_statistics']
    table(doc,['Size','SAM','Comparator','Seeds','Geo mean','SD','95% low','95% high'],[
        [r['instance'].split('_')[-1],r['layout'].title(),r['comparator'],r['n'],
         *[decimal(r[key]) for key in ['geometric_mean_speedup','sample_sd','bootstrap_95_low','bootstrap_95_high']]]
        for r in graph],[.65,.63,1.14,.6,.97,.8,1.11,1.1],range(3,8))
    doc.add_paragraph('Nine-seed rows omit seed zero. Intervals use the percentile bootstrap on mean log speedup, with 10,000 paired resamples and analysis seed 20261117.')
    doc.add_heading('7 Factory and hardware records',1)
    figures=root/'analysis'/'figures'
    figure(doc,figures/'factory_sensitivity.png','Figure 1. Code beats at one, two, and four finite factories for four selected instances.')
    figure(doc,figures/'budget_frontier.png','Figure 2. Lowest observed runtime at each common total-qubit ceiling. Each step uses only feasible sampled configurations.')
    doc.add_heading('8 Scenario and interaction records',1)
    for name,records,group_keys,value_key in [
        ('Configuration sensitivities',tables['sensitivities'],('experiment','factories','policy'),'default_over_experiment'),
        ('Component ablations',tables['ablations'],('component','layout','policy'),'ratio'),
        ('Two component interactions',tables['interactions'],('pair','layout','policy'),'extra_savings_beats'),
    ]:
        doc.add_heading(name,2)
        groups=defaultdict(list)
        for r in records:
            if str(r['instance']).startswith('synthetic_'):continue
            groups[tuple(r[k] for k in group_keys)].append(float(r[value_key]))
        table(doc,[*(k.title() for k in group_keys),'N','Median','Min','Max'],[
            [*keys,len(values),decimal(statistics.median(values)),decimal(min(values)),decimal(max(values))]
            for keys,values in sorted(groups.items())],[2.16,.81,.97,.55,.85,.83,.83],range(3,7))
    doc.add_paragraph('Sensitivity ratios use default divided by changed runtime. Ablation ratios use changed divided by full runtime. The interaction calculation is T10 + T01 − T00 − T11 in code beats.')
    doc.add_heading('9 Synthetic and catalogue records',1)
    synthetic=[r for r in rows if 'development' in r['phases'] and r['experiment']=='main']
    table(doc,['Synthetic case','SAM','Policy','Code beats','Loads','Stores','State moves'],[
        [r['instance'].removeprefix('synthetic_'),r['layout'].title(),r['policy'],
         *[integer(r[key]) for key in ['runtime_beats','loads','stores','primitive_movements']]]
        for r in sorted(synthetic,key=lambda r:(r['instance'],r['layout'],r['policy']))],
        [1.35,.62,1.1,1.16,.89,.89,.99],range(3,7))
    catalogue=defaultdict(list)
    for r in tables['paired_comparisons']:
        if 'catalogue' in r['phases']:
            catalogue[(r['family'],r['layout'])].append(r)
    table(doc,['MQT generator','SAM','Pairs','Joint min beats','Joint max beats','Median speedup'],[
        [family.replace('_',' '),layout.title(),len(group),integer(min(float(r['joint_beats']) for r in group)),
         integer(max(float(r['joint_beats']) for r in group)),
         decimal(statistics.median(float(r['baseline_speedup']) for r in group))]
        for (family,layout),group in sorted(catalogue.items())],[2.24,.63,.61,1.14,1.14,1.24],range(2,6))
    doc.add_paragraph('Catalogue minima and maxima span the requested input sizes for each generator. The complete per-policy absolute runtimes and circuit inventory accompany these rows.')
    doc.add_heading('10 Tiny instance certificates',1)
    certificates=[]
    for path in sorted((root/'certificates').glob('*.json')):
        result=read_json(path)
        certificates.append([path.stem,integer(result['lower_bound']),integer(result['optimum_beats']),
                            'Full model' if result['status']=='certified_optimal' else 'Canonical demand actions',result['expanded_states']])
    table(doc,['Case and layout','Lower bound','Optimum','Certification scope','States expanded'],
          certificates,[1.53,1.06,.86,2.22,1.33],(1,2,4))
    doc.add_heading('11 Machine readable data',1)
    doc.add_paragraph('The analysis directory contains the complete run table, paired comparisons, per-family and graph summaries, individual component and interaction records, configuration sensitivities, budget frontiers, representative schedule IDs, and the schedule checksum index. Each batch contains input circuits, package source, configuration details, and replayable schedules.')
    table(doc,['Data table','Rows'],[(name,integer(info['rows'])) for name,info in manifest['tables'].items()],[5.5,1.5],(1,))
    out=root/'reports'
    out.mkdir(exist_ok=True)
    path=out/'QubitFlow Experimental Results.docx'
    doc.save(path)
    return path


if __name__=='__main__':
    print(build())
