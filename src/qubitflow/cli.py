from __future__ import annotations
import argparse
import json
from pathlib import Path
import subprocess
import sys
from .model import Config, dump_json, load_json
from .benchmarks import generate, synthetic, pilot_manifest
from .simulator import Simulator
from .validator import validate


def main(argv=None):
    parser=argparse.ArgumentParser(prog='qubitflow',description='SAM scheduling experiments with independent replay')
    sub=parser.add_subparsers(dest='command',required=True)
    v=sub.add_parser('validate',help='run correctness, corruption and circuit-semantic tests')
    v.add_argument('--schedules',type=Path)
    r=sub.add_parser('run',help='compile and run one circuit')
    r.add_argument('--family',default='synthetic');r.add_argument('--case',default='reuse')
    r.add_argument('--size',type=int,default=4);r.add_argument('--seed',type=int,default=0)
    r.add_argument('--qasm',type=Path);r.add_argument('--policy',default='joint')
    r.add_argument('--source-order', action='store_true', help='lower OpenQASM instructions in their declared order')
    r.add_argument('--layout',choices=['point','line','conventional'],default='point')
    r.add_argument('--factories',type=int,default=1);r.add_argument('--config',type=Path)
    r.add_argument('--options',default='{}');r.add_argument('--timeout',type=float,default=120)
    r.add_argument('--output',type=Path,default=Path('artifacts/single.json'))
    e=sub.add_parser('experiments',help='run a resumable suite and regenerate reports')
    e.add_argument('--suite',choices=['smoke','development','pilot-small','pilot','full','catalogue'],default='smoke')
    e.add_argument('--output',type=Path,default=Path('artifacts/smoke'))
    e.add_argument('--timeout',type=float,default=120);e.add_argument('--policies',nargs='+')
    e.add_argument('--layouts',nargs='+',choices=['point','line']);e.add_argument('--budget',type=int)
    e.add_argument('--options',default='{}');e.add_argument('--no-resume',action='store_true')
    e.add_argument('--validated-pilot',type=Path)
    p=sub.add_parser('report');p.add_argument('output',type=Path)
    p=sub.add_parser('replay');p.add_argument('schedule',type=Path)
    p=sub.add_parser('manifest');p.add_argument('--output',type=Path,default=Path('configs/benchmark_manifest.json'))
    p=sub.add_parser('exact');p.add_argument('--case',default='tiny');p.add_argument('--layout',default='point')
    p.add_argument('--timeout',type=float,default=10);p.add_argument('--output',type=Path,default=Path('artifacts/exact.json'))
    args=parser.parse_args(argv)
    if args.command=='validate':
        root=Path(__file__).resolve().parents[2]
        status=subprocess.call([sys.executable,'-m','pytest','-q',str(root/'tests')],cwd=root)
        if status:raise SystemExit(status)
        if args.schedules:
            count=0
            for path in sorted(args.schedules.rglob('*.json*')):
                data=load_json(path)
                if data.get('status')=='completed' and 'primitives' in data:
                    validate(data);count+=1
            print(f'Replayed {count} saved schedules')
    elif args.command=='run':
        if args.source_order and not args.qasm:
            parser.error('--source-order requires --qasm')
        if args.qasm:
            from .frontend import read_qasm
            circuit,_=read_qasm(args.qasm, source_order=args.source_order)
        elif args.family=='synthetic':circuit=synthetic(args.case)
        else:circuit,_=generate(args.family,args.size,args.seed)
        if args.layout == 'conventional':
            if args.config:
                parser.error('the conventional floorplan takes --factories instead of a SAM config')
            from .conventional import simulate_conventional
            result = simulate_conventional(circuit, factories=args.factories, timeout=args.timeout)
            dump_json(args.output, result)
            print(json.dumps({'output': str(args.output), 'runtime_beats': result['metrics']['runtime_beats']}))
            return
        config=Config(**json.loads(args.config.read_text())) if args.config else Config(layout=args.layout,factories=args.factories)
        result=Simulator(circuit,config,args.policy,json.loads(args.options)).run(timeout=args.timeout)
        result['validation']=validate(result);dump_json(args.output,result)
        print(json.dumps({'output':str(args.output),'runtime_beats':result['metrics']['runtime_beats'],'validated':True}))
    elif args.command=='experiments':
        from .experiments import run_suite
        from .report import report
        run_suite(args.output,args.suite,args.timeout,args.policies,args.layouts,args.budget,json.loads(args.options),not args.no_resume,args.validated_pilot)
        print(json.dumps(report(args.output)))
    elif args.command=='report':
        from .report import report
        print(json.dumps(report(args.output)))
    elif args.command=='replay':print(json.dumps(validate(load_json(args.schedule))))
    elif args.command=='manifest':
        dump_json(args.output,pilot_manifest());print(args.output)
    elif args.command=='exact':
        from .exact import solve
        result=solve(synthetic(args.case),Config(layout=args.layout),args.timeout)
        dump_json(args.output,result);print(json.dumps({k:v for k,v in result.items() if k!='schedule'}))


if __name__=='__main__':main()
