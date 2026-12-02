"""Tiny-instance certificates and bounded exhaustive search.

A matching admissible lower bound certifies a global optimum under the study
model. Enumeration otherwise certifies only the documented canonical planner
macro-action space, never all possible surface-code schedules.
"""
from __future__ import annotations
import heapq
import itertools
import time
from .model import ModelError
from .policies import Policy
from .simulator import Simulator
from .validator import validate


def state_key(sim):
    return (sim.now,tuple(sorted(sim.state.locations.items())),tuple(sorted(sim.state.scan.items())),
            tuple(sorted(sim.done)),tuple(sorted(sim.dispatched)),tuple(sim.buffer),tuple(sim.factory_due),
            tuple((a['plan'].kind,a['plan'].parent,repr(a['plan'].primitives),tuple(sorted(a['started'])),tuple(sorted(a['finished']))) for a in sim.active),
            repr(sim.focus),tuple(sim.writebacks))


def solve(circuit,config,timeout=10,max_states=50000):
    if circuit.nqubits>4 or len(circuit.gates)>12:
        raise ModelError('exact search is limited to four qubits and twelve gates')
    incumbent=Simulator(circuit,config,'joint',{'candidate_limit':32,'depth':2}).run(timeout=timeout)
    validate(incumbent)
    upper=incumbent['metrics']['runtime_beats']
    lower=incumbent['metrics']['lower_bound']
    if upper==lower:
        return {'status':'certified_optimal','optimum_beats':upper,'lower_bound':lower,
                'certificate':'feasible replay-validated schedule equals admissible dependency/factory lower bound',
                'scope':'full study model','expanded_states':0,'schedule':incumbent}
    # The exhaustive domain excludes speculative prefetch/writeback. Its incumbent
    # must itself belong to that domain; a better unrestricted heuristic schedule
    # is not an upper bound on a restricted domain's optimum.
    incumbent=Simulator(circuit,config,'combined',{'prefetch':False}).run(timeout=timeout)
    validate(incumbent)
    upper=incumbent['metrics']['runtime_beats']
    root=Simulator(circuit,config,'combined',{'prefetch':False})
    counter=itertools.count()
    queue=[(0,next(counter),root)]
    seen=set();expanded=0;start=time.perf_counter()
    while queue and expanded<max_states and time.perf_counter()-start<timeout:
        _,_,sim=heapq.heappop(queue)
        if sim.now>=upper:continue
        key=state_key(sim)
        if key in seen:continue
        seen.add(key);expanded+=1
        if len(sim.done)==len(circuit.gates) and not sim.active and not sim.writebacks:
            result=sim.result();validate(result)
            upper=sim.now;incumbent=result
            continue
        policy=Policy('joint',{'candidate_limit':10**6,'lookahead':False})
        choices=[c for c in policy.candidates(sim,set(range(len(circuit.gates)))) if not c.writeback]
        actions=[]
        for choice in choices:
            plan=policy.demand(sim,choice)
            if plan is not None:
                actions.append((repr(plan.primitives),plan,choice))
        unique={}
        for key,plan,choice in actions:unique.setdefault((key,choice.writeback),(plan,choice))
        for plan,choice in unique.values():
            trial=sim.clone();trial.focus=choice
            # Commit a fresh copy because IDs are mutable trace identities.
            import copy
            trial.commit(copy.deepcopy(plan))
            heapq.heappush(queue,(trial.now,next(counter),trial))
        if sim.next_event() is not None:
            trial=sim.clone();trial.advance()
            heapq.heappush(queue,(trial.now,next(counter),trial))
    exhausted=not queue or all(t>=upper for t,_,_ in queue)
    return {'status':'certified_macro_optimal' if exhausted else 'uncertified_upper_bound',
            'optimum_beats':upper if exhausted else None,'best_feasible_beats':upper,'lower_bound':lower,
            'scope':'canonical planner demand actions with retention; no claim over arbitrary paths, explicit writeback, or speculative prefetch',
            'expanded_states':expanded,'frontier_states':len(queue),'schedule':incumbent}
