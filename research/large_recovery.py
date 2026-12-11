"""Run isolated supplemental large-circuit attempts without changing the frozen study.

The frozen scheduler, event semantics and replay checks are used. Absolute model
time limits are increased for both real schedules and their lookahead branches.
Sharing or streaming immutable data reduces transient copies. Original results
remain in their original cohort; supplemental run IDs include the adapter hash.
"""
import argparse
from array import array
from collections import Counter
from datetime import datetime, timezone
import csv
import fcntl
import gc
import gzip
import hashlib
import json
import os
from pathlib import Path
import resource
import subprocess
import sys
import time
import traceback

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / 'src'))
from qubitflow import validator
from qubitflow.benchmarks import generate
from qubitflow.experiments import source_digest
from qubitflow.model import Circuit, Config, DURATIONS
from qubitflow.policies import POLICIES
from qubitflow.simulator import Simulator, RunTimeout

SOURCE = PROJECT / 'artifacts' / 'research'
OUT = PROJECT / 'artifacts' / 'large_recovery'
GIB = 1024**3
BEAT_LIMIT = 10**12
CASES = {'shor18': ('shor', 18), 'grover16': ('grover', 16),
         'shor42': ('shor', 42), 'shor58': ('shor', 58)}


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + '\n')
    tmp.replace(path)


def file_hash(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


class GateRecords(list):
    """Serialize a validated immutable gate list on demand in standard JSON."""
    def __init__(self, gates):
        self.gates = gates

    def __iter__(self):
        for g in self.gates:
            yield vars(g)

    def __len__(self):
        return len(self.gates)

    def __getitem__(self, i):
        return vars(self.gates[i])


class CompactCircuit(Circuit):
    def to_dict(self):
        return {'gates': GateRecords(self.gates), 'metadata': self.metadata,
                'name': self.name, 'nqubits': self.nqubits}

    @property
    def digest(self):
        if not hasattr(self, '_large_digest'):
            # Byte-identical to json.dumps(self.to_dict(), sort_keys=True)
            # with CPython's default separators and escaping.
            h = hashlib.sha256(b'{"gates": [')
            encode = json.JSONEncoder(sort_keys=True).encode
            for i, gate in enumerate(self.gates):
                if i:
                    h.update(b', ')
                h.update(encode(vars(gate)).encode())
            h.update(b'], "metadata": ' + encode(self.metadata).encode())
            h.update(b', "name": ' + encode(self.name).encode())
            h.update(b', "nqubits": ' + encode(self.nqubits).encode() + b'}')
            self._large_digest = h.hexdigest()
        return self._large_digest

    def stats(self, t_correction_beats=2):
        if t_correction_beats != 2:
            return super().stats(t_correction_beats)
        if not hasattr(self, '_large_stats'):
            depth = array('Q', [0]) * len(self.gates)
            weighted = array('Q', [0]) * len(self.gates)
            counts = Counter()
            for gate in self.gates:
                depth[gate.id] = 1 + max((depth[p] for p in gate.preds), default=0)
                weighted[gate.id] = DURATIONS[gate.name] + max((weighted[p] for p in gate.preds), default=0)
                counts[gate.name] += 1
            self._large_stats = dict(logical_qubits=self.nqubits, gate_count=len(self.gates),
                gate_counts=dict(counts), t_count=counts['t'] + counts['tdg'],
                dependency_depth=max(depth, default=0), dependency_lower_bound=max(weighted, default=0))
        return self._large_stats.copy()


class LargeSimulator(Simulator):
    def run(self, timeout=120, max_beats=BEAT_LIMIT, window=None):
        if window is not None:
            return super().run(timeout=timeout, max_beats=max_beats, window=window)
        # Identical outer stopping condition; avoid building an unnecessary set
        # of every gate ID solely to take its length.
        total = len(self.circuit.gates)
        while len(self.done) != total or self.active or self.writebacks:
            if time.perf_counter() - self.wall_start > timeout or self.now > max_beats:
                raise RunTimeout(f'run exceeded limit at beat {self.now}, {len(self.done)}/{total} gates complete')
            self.step()
        return self.result()

    def result(self):
        # The frozen result method computes four counts from trace and deep
        # copies every primitive. Recover those exact counts in one pass; the
        # original primitive dictionaries can be transferred after scheduling.
        trace, self.trace = self.trace, []
        out = super().result()
        counts = Counter()
        movements = displaced = 0
        # Empty/recurring small lists are widespread. Intern only simple,
        # immutable-after-run lists, using a bounded cache for unique entries.
        lists = {}
        for i, primitive in enumerate(trace):
            row = vars(primitive)
            counts[row['kind']] += 1
            steps = len(row['moves'])
            movements += steps
            if row['kind'] in {'slide', 'line_shift'}:
                displaced += steps
            for field in ('resources', 'qubits', 'path', 'classical_deps'):
                value = row[field]
                key = tuple(value)
                shared = lists.get(key)
                if shared is None:
                    if len(lists) < 32768:
                        lists[key] = value
                else:
                    row[field] = shared
            trace[i] = row
        out['primitives'] = trace
        out['metrics'].update(loads=counts['load'], stores=counts['store'],
                              primitive_movements=movements, displaced_states=displaced)
        return out


def replay(schedule):
    # Use the frozen independent validator with an equivalent Circuit subclass;
    # all its geometry, resource, time, dependency and metric checks still run.
    original = validator.Circuit
    validator.Circuit = CompactCircuit
    try:
        return validator.validate(schedule)
    finally:
        validator.Circuit = original


def write_schedule(path, result):
    encode = json.JSONEncoder(separators=(',', ':'), sort_keys=True).encode
    tmp = path.with_suffix('.partial')
    with gzip.open(tmp, 'wt', compresslevel=1) as stream:
        stream.write('{')
        for i, (key, value) in enumerate(result.items()):
            stream.write((',' if i else '') + encode(key) + ':')
            if key in {'primitives', 'transactions'}:
                stream.write('[')
                for j, record in enumerate(value):
                    stream.write((',' if j else '') + encode(record))
                stream.write(']')
            else:
                json.dump(value, stream, separators=(',', ':'), sort_keys=True)
        stream.write('}\n')
    tmp.replace(path)


def input_batch(instance):
    family, size = CASES[instance]
    manifest = json.loads((SOURCE / 'registered_manifest.json').read_text())['catalogue']
    spec = {'family': family, 'size': size, 'seed': 0}
    return SOURCE / 'catalogue' / f'{manifest.index(spec):03d}'


def frozen_rows(batch):
    path = batch / 'metrics.csv'
    if not path.exists():
        return []
    with path.open(newline='') as stream:
        return list(csv.DictReader(stream))


def available_gib():
    for line in Path('/proc/meminfo').read_text().splitlines():
        if line.startswith('MemAvailable:'):
            return int(line.split()[1]) * 1024 / GIB
    raise RuntimeError('/proc/meminfo has no MemAvailable')


def read_circuit(path):
    # Read the ordinary cached JSON in a separate step so its text buffer is
    # released before the validated circuit is assembled.
    stream = gzip.open(path, 'rt') if path.suffix == '.gz' else path.open()
    with stream:
        raw = json.load(stream)
    return CompactCircuit.from_dict(raw)


def run_child(args):
    instance, layout, policy = args.child
    attempt = Path(args.attempt)
    batch = input_batch(instance)
    family, size = CASES[instance]
    name = f'{family}_{size}_s0'
    output = OUT / instance
    audit = {'instance': instance, 'layout': layout, 'policy': policy,
             'source_hash': source_digest(), 'adapter_sha256': file_hash(Path(__file__)),
             'max_code_beats': BEAT_LIMIT, 'wall_hours': args.wall_hours,
             'memory_gib': args.memory_gib, 'started_utc': timestamp(), 'status': 'running'}
    if audit['source_hash'] != json.loads((SOURCE / 'execution.json').read_text())['source_hash']:
        raise RuntimeError('Frozen source hash disagrees with checkout')
    started = time.monotonic()

    def stage(value):
        audit.update(stage=value, elapsed_seconds=time.monotonic() - started)
        save(attempt / 'status.json', audit)
        print(f'{timestamp()} {instance} {layout} {policy} {value}', flush=True)

    stage('prepare')
    prior_soft, prior_hard = resource.getrlimit(resource.RLIMIT_AS)
    cap = int(args.memory_gib * GIB)
    for limit in (prior_soft, prior_hard):
        if limit != resource.RLIM_INFINITY:
            cap = min(cap, limit)
    resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
    audit['effective_address_limit_bytes'] = cap
    try:
        compiled_path = batch / 'circuits' / f'{name}.json'
        supplemental = output / 'compiled.json'
        if policy == 'compile':
            stage('compile')
            circuit, compiled = generate(family, size, 0)
            del compiled
            circuit.__class__ = CompactCircuit
            stage('save_compiled')
            temp = supplemental.with_suffix('.partial')
            with temp.open('w') as stream:
                json.dump(circuit.to_dict(), stream, separators=(',', ':'), sort_keys=True)
            temp.replace(supplemental)
            audit.update(circuit_hash=circuit.digest, stats=circuit.stats())
        else:
            if not compiled_path.is_file():
                compiled_path = supplemental
            stage('load_circuit')
            circuit = read_circuit(compiled_path)
            digest = circuit.digest
            known = {r['circuit_hash'] for r in frozen_rows(batch) if r.get('circuit_hash')}
            if known and known != {digest}:
                raise RuntimeError(f'Circuit differs from frozen catalogue: {known} vs {digest}')
            config = Config(layout=layout)
            original_options = {'study_max_code_beats': BEAT_LIMIT} if family == 'shor' else {}
            identity = {'instance': name, 'circuit_hash': digest, 'source_hash': audit['source_hash'],
                        'adapter_sha256': audit['adapter_sha256'], 'beat_limit': BEAT_LIMIT,
                        'elapsed_wall_hours_limit': args.wall_hours, 'memory_limit_bytes': cap,
                        'config': vars(config), 'policy': policy, 'policy_options': original_options}
            rid = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:24]
            stage('schedule')
            sim = LargeSimulator(circuit, config, policy, original_options)
            schedule = sim.run(timeout=args.wall_hours * 3600)
            del sim, circuit
            gc.collect()
            stage('independent_replay')
            schedule['validation'] = replay(schedule)
            schedule.update(run_id=rid, experiment='main', supplemental_identity=identity)
            path = attempt / 'schedule.json.gz'
            stage('write_validated_schedule')
            write_schedule(path, schedule)
            audit.update(run_id=rid, circuit_hash=digest, metrics=schedule['metrics'],
                         validation=schedule['validation'], schedule=path.name, schedule_sha256=file_hash(path))
        audit['status'] = 'completed'
    except Exception as exc:
        audit.update(status='failed', error=f'{type(exc).__name__}: {exc}', error_type=type(exc).__name__)
        traceback.print_exc()
    audit.update(ended_utc=timestamp(), elapsed_seconds=time.monotonic() - started,
                 peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    save(attempt / 'status.json', audit)
    return int(audit['status'] != 'completed')


def run_attempt(args, instance, layout, policy):
    root = OUT / instance / f'{layout}_{policy}'
    for path in sorted(root.glob('*/status.json'), reverse=True):
        record = json.loads(path.read_text())
        if record.get('status') != 'completed' or record.get('adapter_sha256') != file_hash(Path(__file__)):
            continue
        if policy == 'compile':
            if (OUT / instance / 'compiled.json').is_file():
                return record
        elif (path.parent / record['schedule']).is_file() and file_hash(path.parent / record['schedule']) == record['schedule_sha256']:
            return record
    available = available_gib()
    cap = min(args.memory_gib, int(available - args.headroom_gib))
    if cap < 24:
        record = {'status':'waiting_for_memory', 'reason':'insufficient available memory for 24 GiB address limit',
                  'available_gib':available,'headroom_gib':args.headroom_gib,'at_utc':timestamp()}
        save(root / 'headroom.json', record)
        return record
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    attempt = root / stamp
    attempt.mkdir(parents=True)
    argv = [sys.executable, '-u', str(Path(__file__).resolve()), '--child', instance, layout, policy,
            '--attempt', str(attempt), '--memory-gib', str(cap), '--wall-hours', str(args.wall_hours)]
    env = os.environ | {k:'1' for k in ('OPENBLAS_NUM_THREADS','OMP_NUM_THREADS','MKL_NUM_THREADS','RAYON_NUM_THREADS')}
    with (attempt / 'execution.log').open('w') as log:
        with subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT, env=env) as child:
            try:
                code = child.wait(timeout=args.wall_hours*3600)
            except subprocess.TimeoutExpired:
                child.terminate()
                try:
                    child.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
                code = 'wall_deadline'
    path = attempt / 'status.json'
    record = json.loads(path.read_text()) if path.exists() else {}
    if code != 0 and record.get('status') != 'failed':
        record.update(instance=instance, layout=layout, policy=policy, status='failed', exit_status=code,
                      error_type='WallDeadline' if code == 'wall_deadline' else 'ChildExit', ended_utc=timestamp())
        save(path,record)
    print(timestamp(), instance, layout, policy, record.get('status'), record.get('stage'), flush=True)
    return record


def driver(args):
    if not sys.platform.startswith('linux'):
        raise RuntimeError('Large recovery runs on the requested Linux login node')
    priority = os.getpriority(os.PRIO_PROCESS, 0)
    if priority < 15:
        os.nice(15-priority)
    OUT.mkdir(parents=True, exist_ok=True)
    summary = {'started_utc':timestamp(), 'requested_instances':args.instances,
               'requested_layouts':args.layouts, 'requested_policies':args.policies,
               'instances':{}, 'status':'running'}
    def progress():
        summary['updated_utc'] = timestamp()
        save(OUT / 'driver_status.json', summary)
    progress()
    for instance in args.instances:
        family, size = CASES[instance]
        batch = input_batch(instance)
        successes = {(r.get('layout'),r.get('policy')) for r in frozen_rows(batch)
                     if r['status']=='completed' and r.get('validated')=='True' and (batch/r['schedule']).is_file()}
        limits = Counter()
        report = {}
        def run_one(layout, policy):
            waiting_since = None
            while True:
                with (PROJECT / 'artifacts' / '.large-case.lock').open('a') as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    record = run_attempt(args, instance, layout, policy)
                if record['status'] != 'waiting_for_memory':
                    summary.pop('waiting', None)
                    return record
                if waiting_since is None:
                    waiting_since = time.monotonic()
                elapsed = time.monotonic() - waiting_since
                remaining = args.headroom_wait_minutes*60 - elapsed
                summary['waiting'] = {**record, 'instance':instance, 'layout':layout,
                                      'policy':policy, 'elapsed_seconds':elapsed}
                if remaining <= 0:
                    summary['status'] = 'paused_for_memory'
                    progress()
                    return record
                progress()
                time.sleep(min(60, remaining))
        source = batch / 'circuits' / f'{family}_{size}_s0.json'
        if not source.exists():
            compiled = run_one('input', 'compile')
            report['compilation'] = compiled
            if compiled['status'] == 'waiting_for_memory':
                return 75
            if compiled['status'] != 'completed':
                report['simulation_status'] = 'deferred pending successful input compilation'
                save(OUT / instance / 'batch_status.json', report)
                summary['instances'][instance] = 'compile_failed'
                progress()
                continue
        for policy in args.policies:
            for layout in args.layouts:
                key = f'{layout}_{policy}'
                if (layout, policy) in successes:
                    report[key] = {'status':'frozen_validated', 'batch':str(batch.relative_to(PROJECT))}
                elif any(n >= 2 for n in limits.values()):
                    report[key] = {'status':'deferred', 'reason':'two memory failures at the same processing stage',
                                   'observed_memory_failures':dict(limits)}
                else:
                    report[key] = run_one(layout, policy)
                    if report[key]['status'] == 'waiting_for_memory':
                        save(OUT / instance / 'batch_status.json', report)
                        return 75
                    if report[key].get('error_type') == 'MemoryError':
                        limits[report[key].get('stage', 'unknown')] += 1
                save(OUT / instance / 'batch_status.json', report)
        finished = {'frozen_validated','completed'}
        summary['instances'][instance] = ('completed' if all(r['status'] in finished for r in report.values())
                                         else 'incomplete')
        progress()
    complete = all(status == 'completed' for status in summary['instances'].values())
    summary['status'] = 'completed' if complete else 'incomplete'
    progress()
    return 0 if complete else 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--instances', nargs='+', choices=CASES, default=list(CASES))
    parser.add_argument('--layouts', nargs='+', choices=['point','line'], default=['point','line'])
    parser.add_argument('--policies', nargs='+', choices=POLICIES, default=POLICIES)
    parser.add_argument('--memory-gib', type=int, default=36)
    parser.add_argument('--headroom-gib', type=int, default=12)
    parser.add_argument('--headroom-wait-minutes', type=float, default=60,
                        help='Wait for host memory before pausing the queue with exit status 75')
    parser.add_argument('--wall-hours', type=float, default=24)
    parser.add_argument('--child', nargs=3, help=argparse.SUPPRESS)
    parser.add_argument('--attempt', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.wall_hours <= 0 or args.headroom_wait_minutes < 0 or not 24 <= args.memory_gib <= 40 or args.headroom_gib < 10:
        parser.error('wall hours must be positive, memory 24–40 GiB and headroom at least 10 GiB')
    if args.child:
        return run_child(args)
    return driver(args)


if __name__ == '__main__':
    sys.exit(main())
