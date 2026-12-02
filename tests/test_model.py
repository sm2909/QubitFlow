from copy import deepcopy
import json
import pytest
from qubitflow.model import Circuit, Config, Gate, Infeasible, ModelError
from qubitflow.architecture import Geometry, Planner, Snapshot
from qubitflow.benchmarks import synthetic
from qubitflow.simulator import Simulator
from qubitflow.validator import validate, ValidationError
from qubitflow.policies import POLICIES


@pytest.mark.parametrize('layout',['point','line'])
@pytest.mark.parametrize('policy',POLICIES)
def test_reuse_every_policy(layout,policy):
    result=Simulator(synthetic('reuse'),Config(layout=layout),policy).run()
    assert validate(json.loads(json.dumps(result)))['valid']


@pytest.mark.parametrize('layout',['point','line'])
@pytest.mark.parametrize('case',['contention','pressure','serial','magic','overlap','tiny'])
@pytest.mark.parametrize('policy',['lsqca','prefetch_fnu','combined','joint'])
def test_stress(layout,case,policy):
    result=Simulator(synthetic(case),Config(layout=layout),policy,{'candidate_limit':8,'depth':1}).run()
    validate(result)
    assert result['metrics']['runtime_beats']>=result['metrics']['lower_bound']


def test_budget_and_geometry():
    with pytest.raises(Infeasible): Config(registers=4)
    with pytest.raises(Infeasible): Config(layout='point',banks=4)
    with pytest.raises(Infeasible): Geometry(16,Config(budget=10))
    for layout,banks in [('point',1),('point',2),('line',1),('line',2),('line',4)]:
        geo=Geometry(34,Config(layout=layout,banks=banks))
        a=geo.accounting()
        assert a['physical_qubits']==sum(a['components_cells'].values())*450
        assert a['allocated_storage_capacity']>=34
        assert len(set(geo.coords.values()))==len(geo.coords)
        assert len(geo.initial)==len(set(geo.initial.values()))==34


def test_planner_is_pure():
    geo=Geometry(6,Config())
    state=Snapshot(geo.initial.copy(),geo.scan.copy(),dict.fromkeys(range(6),0))
    before=deepcopy(state)
    plan=Planner(geo).load(state,0,geo.registers[0],0)
    assert plan.primitives and state==before
    with pytest.raises(ModelError): Planner(geo).load(state,0,geo.initial[1],0)
    assert state==before


def test_hand_point_five_beat_translation():
    # Fig. 11(b): target at (1,0), hole just below; one target step, three
    # surrounding displacements, then another target step: 5 primitive beats.
    geo=Geometry(7,Config(banks=1,spare=0))
    cells=geo.banks[0]
    hole='b0:1:0'; target='b0:0:0'
    locations={0:target}
    for c in cells:
        if c not in {hole,target}:
            locations[len(locations)]=c
    state=Snapshot(locations,{0:hole},dict.fromkeys(locations,0))
    builder=Planner(geo).builder(state,0,0)
    builder.point_route(0,lambda c:c=='b0:1:0')
    assert builder.now==1
    # Restore a larger grid to verify a repeated vertical translation exactly.
    builder.point_route(0,lambda c:c=='b0:2:0')
    assert builder.s.locations[0]=='b0:2:0'
    assert len(set(builder.s.locations.values()))==len(locations)
    assert builder.now==6  # a 5-beat subsequent vertical translation


def test_hand_line_shift_all_displacements():
    geo=Geometry(20,Config(layout='line',banks=1,spare=0))
    state=Snapshot(geo.initial.copy(),geo.scan.copy(),dict.fromkeys(geo.initial,0))
    builder=Planner(geo).builder(state,0,0)
    initial_scan=state.scan[0]
    builder.line_seek(0,0)
    assert builder.now==initial_scan-1
    for p in builder.primitives:
        assert p.kind=='line_shift'
        assert len(p.moves)==geo.width
        for q,src,dst in p.moves:
            assert geo.rc[src][1]==geo.rc[dst][1]
            assert abs(geo.rc[src][0]-geo.rc[dst][0])==1
    assert len(set(builder.s.locations.values()))==20


@pytest.mark.parametrize('mutation',['duration','route','operand','duplicate','missing','overlap','factory','scan','classical'])
def test_corrupt_schedules_rejected(mutation):
    result=Simulator(synthetic('magic' if mutation in {'factory','classical'} else 'pressure'),Config(),'demand_lru').run()
    bad=deepcopy(result)
    if mutation=='duration': bad['primitives'][0]['end']+=1
    elif mutation=='route': next(p for p in bad['primitives'] if p['path'])['path']=['not_a_cell']
    elif mutation=='operand': next(p for p in bad['primitives'] if p['kind']=='cx_zz')['qubits']=[5,4]
    elif mutation=='duplicate': bad['primitives'].append(deepcopy(bad['primitives'][0]))
    elif mutation=='missing': bad['primitives'].pop()
    elif mutation=='overlap': bad['transactions'][1]['start']=0
    elif mutation=='factory': next(p for p in bad['primitives'] if p['kind']=='factory')['meta']['buffer']=99
    elif mutation=='scan': bad['final_scan'][0]='not_a_cell'
    elif mutation=='classical': next(p for p in bad['primitives'] if p['kind']=='t_correct')['classical_deps']=[]
    with pytest.raises((ValidationError,KeyError)): validate(bad)


@pytest.mark.parametrize('factories',[1,2,4])
@pytest.mark.parametrize('initial',[False,True])
def test_factories(factories,initial):
    cfg=Config(factories=factories,initial_magic=2*factories if initial else 0)
    r=Simulator(synthetic('magic'),cfg,'combined').run()
    validate(r)
    assert r['metrics']['max_buffer_occupancy']<=2*factories
    if not initial:
        assert min(p['end'] for p in r['primitives'] if p['kind']=='factory')==15


def test_idealized_keeps_hardware():
    finite=Simulator(synthetic('magic'),Config(),'combined').run()
    ideal=Simulator(synthetic('magic'),Config(supply='idealized'),'combined').run()
    validate(ideal)
    assert ideal['label']=='idealized_diagnostic'
    assert ideal['metrics']['physical_qubits']==finite['metrics']['physical_qubits']
    assert ideal['metrics']['runtime_beats']<=finite['metrics']['runtime_beats']


def test_zero_duration_closure_and_classical_delay():
    gates=[Gate(0,'prepare_z',(0,)),Gate(1,'x',(0,),(0,)),Gate(2,'measure',(0,),(1,),(0,))]
    r=Simulator(Circuit('zero',1,gates),Config(),'demand_lru').run()
    assert validate(r)['runtime_beats']==0
    a=Simulator(synthetic('magic'),Config(reaction=0),'combined').run()
    b=Simulator(synthetic('magic'),Config(reaction=1),'combined').run()
    validate(b)
    assert b['metrics']['runtime_beats']>=a['metrics']['runtime_beats']


def test_retention_and_parallel_banks():
    a=Simulator(synthetic('reuse'),Config(),'lsqca').run()
    b=Simulator(synthetic('reuse'),Config(),'joint',{'depth':1,'candidate_limit':8}).run()
    assert b['metrics']['stores']<a['metrics']['stores']
    c=Circuit('parallel',2,[Gate(0,'h',(0,)),Gate(1,'h',(1,))])
    r=Simulator(c,Config(),'combined').run()
    assert validate(r)['runtime_beats']==3


def test_deterministic_schedule():
    a=Simulator(synthetic('contention'),Config(),'joint',{'depth':1,'candidate_limit':8}).run()
    b=Simulator(synthetic('contention'),Config(),'joint',{'depth':1,'candidate_limit':8}).run()
    assert a['primitives']==b['primitives']


def test_in_memory_line_column_parallelism():
    # Two H gates face different cells of the same empty scan row.
    cfg=Config(layout='line',banks=1,spare=0)
    c=Circuit('line_parallel',2,[Gate(0,'h',(0,)),Gate(1,'h',(1,))])
    r=Simulator(c,cfg,'combined').run()
    assert validate(r)['runtime_beats']==3


def test_four_line_banks_and_zero_spare():
    for banks in [1,2,4]:
        r=Simulator(synthetic('pressure'),Config(layout='line',banks=banks,spare=0),'combined').run()
        validate(r)


def test_admissible_bound_certificate():
    from qubitflow.exact import solve
    c=Circuit('parallel_clifford',2,[Gate(0,'h',(0,)),Gate(1,'s',(1,))])
    result=solve(c,Config(),timeout=2)
    assert result['status']=='certified_optimal'
    assert result['optimum_beats']==3
    validate(result['schedule'])


def test_statistics_corruption():
    r=Simulator(synthetic('reuse'),Config(),'combined').run()
    r['metrics']['loads']+=1
    with pytest.raises(ValidationError,match='metric'):validate(r)


def test_joint_prefetch_admission_limit():
    r=Simulator(synthetic('overlap'),Config(),'joint',{'depth':1,'candidate_limit':8}).run()
    validate(r)
    count=0
    for tx in r['transactions']:
        if tx['kind']=='gate':count=0
        if tx['prefetch']:
            count+=1
            assert count<=1


def test_magic_scan_overlaps_production_and_matches_bound():
    from qubitflow.exact import solve
    c=Circuit('one_t',7,[Gate(0,'t',(0,))])
    r=Simulator(c,Config(),'joint').run()
    validate(r)
    assert r['metrics']['runtime_beats']==19
    assert r['metrics']['lower_bound']==19
    assert any(tx['kind']=='scan' and tx['end']<15 for tx in r['transactions'])
    tiny = Circuit('one_t', 1, c.gates)
    assert solve(tiny,Config(),timeout=3)['status']=='certified_optimal'


def test_factory_resource_corruption():
    r=Simulator(synthetic('magic'),Config(factories=2),'combined').run()
    next(p for p in r['primitives'] if p['kind']=='factory')['resources']=['factory:99']
    with pytest.raises(ValidationError,match='factory reservation'):validate(r)


def test_t_route_corruption():
    r=Simulator(Circuit('t',1,[Gate(0,'t',(0,))]),Config(),'combined').run()
    for p in r['primitives']:
        if p['kind']=='t_mzz':p['resources'].remove('magic:injection')
    with pytest.raises(ValidationError):validate(r)


def test_hand_point_six_beat_diagonal_macro():
    # LSQCA Fig. 11(a), including the final two displacements that leave the
    # scan hole below the diagonally translated target.
    geo=Geometry(15,Config(banks=1,spare=0))
    hole,target='b0:2:1','b0:1:1'
    locations={0:target}
    for cell in geo.banks[0]:
        if cell not in {hole,target}:locations[len(locations)]=cell
    builder=Planner(geo).builder(Snapshot(locations,{0:hole},dict.fromkeys(locations,0)),0,0)
    for src,dst in [('b0:1:1','b0:2:1'),('b0:1:2','b0:1:1'),('b0:2:2','b0:1:2'),
                    ('b0:2:1','b0:2:2'),('b0:3:1','b0:2:1'),('b0:3:2','b0:3:1')]:
        builder.move(builder.occupant(src),[src,dst],'slide')
    assert builder.now==6
    assert builder.s.locations[0]=='b0:2:2'
    assert builder.s.scan[0]=='b0:3:2'
    assert len(builder.s.locations)==len(set(builder.s.locations.values()))==15


def test_hand_line_load_store_roundtrip():
    sim=Simulator(Circuit('movement_fixture',7,[]),Config(layout='line',banks=1,spare=0),'combined')
    before=dict(sim.state.locations)
    plan=sim.planner.load(sim.state,0,sim.geo.registers[0],0)
    assert [p.kind for p in plan.primitives]==['line_shift','load']
    assert plan.end==2
    sim.commit(plan)
    while sim.active:sim.advance()
    for q in [3,4,5]:
        assert sim.state.locations[q]==before[q].replace(':1:',':2:')
    store=sim.planner.stores(sim.state,0,sim.now)[0]
    assert store.end==3 and store.primitives[-1].moves[0][2]==before[0]
    sim.commit(store)
    while sim.active:sim.advance()
    assert validate(sim.result())['valid']


def test_exact_macro_incumbent_belongs_to_its_action_domain():
    from qubitflow.exact import solve
    circuit = Circuit('one_cx', 2, [Gate(0, 'cx', (0, 1))])
    r=solve(circuit,Config(banks=1),timeout=3)
    assert r['status']=='certified_macro_optimal'
    assert not any(tx['prefetch'] for tx in r['schedule']['transactions'])
    assert r['optimum_beats']==r['schedule']['metrics']['runtime_beats']
    validate(r['schedule'])


def test_rollout_timeout_fails_run_instead_of_changing_choices(monkeypatch):
    from qubitflow.simulator import RunTimeout
    original=Simulator.run
    def timeout_in_rollout(self,*args,**kwargs):
        if kwargs.get('window') is not None:
            raise RunTimeout('deliberate rollout timeout')
        return original(self,*args,**kwargs)
    monkeypatch.setattr(Simulator,'run',timeout_in_rollout)
    with pytest.raises(RunTimeout,match='deliberate'):
        Simulator(synthetic('reuse'),Config(),'joint').run()


@pytest.mark.parametrize('layout',['point','line'])
def test_plan_cache_owns_results_and_translates_time(layout):
    geo=Geometry(6,Config(layout=layout))
    state=Snapshot(dict(geo.initial),dict(geo.scan),dict.fromkeys(geo.initial,0))
    planner=Planner(geo)
    first=planner.load(state,0,geo.registers[0],0)
    expected=deepcopy(first)
    first.primitives[0].moves[0][0]=999
    first.primitives[0].resources.clear()
    first.primitives[0].meta['bad']=True
    again=planner.load(state,0,geo.registers[0],100)
    for p in again.primitives:p.start-=100;p.end-=100
    assert again==expected
    assert planner.cache_hits==1


@pytest.mark.parametrize('layout',['point','line'])
@pytest.mark.parametrize('case',['pressure','contention','magic'])
def test_plan_cache_preserves_complete_joint_trace(layout,case):
    cached=Simulator(synthetic(case),Config(layout=layout),'joint',{'depth':1,'candidate_limit':8})
    uncached=Simulator(synthetic(case),Config(layout=layout),'joint',{'depth':1,'candidate_limit':8})
    uncached.planner.cache_limit=0
    a=cached.run();b=uncached.run()
    assert a['primitives']==b['primitives']
    validate(a)


def test_point_store_uses_reachable_port_when_nearest_is_blocked():
    geo = Geometry(21, Config(layout='point', spare=0))
    left_hole = 'b0:1:3'
    right_holes = {f'b1:2:{c}' for c in range(geo.width)}
    occupied = [cell for bank in geo.banks for cell in bank
                if cell != left_hole and cell not in right_holes] + geo.registers
    locations = dict(enumerate(occupied))
    assert len(locations) == geo.nqubits
    state = Snapshot(locations,{0:left_hole,1:'b1:2:0'},dict.fromkeys(locations,0))
    q = occupied.index(geo.registers[0])
    plans = Planner(geo).stores(state,q,0,banks=[1])
    assert plans
    store = plans[0].primitives[-1]
    assert store.kind == 'store'
    assert store.path[-1] in {'b1:0:0','b1:1:0'}
    assert 'cr:2:1' not in store.path


def test_demand_target_survives_its_transfer_completion():
    sim = Simulator(synthetic('reuse'), Config(), 'joint')
    gate = sim.circuit.gates[0]
    sim.focus = sim.policy.default_choice(sim, gate)
    chosen = sim.focus
    plan = sim.policy.demand(sim, chosen)
    assert plan.kind == 'load'
    assert sim.commit(plan)
    while sim.active:
        sim.advance()
    assert sim.focus == chosen
    assert sim.admitted_gate == gate.id
    result = sim.run()
    assert validate(result)['valid']
    assert sim.admitted_gate is None



def test_point_parity_stops_at_an_existing_route():
    geo = Geometry(15, Config(banks=1, spare=0))
    state = Snapshot(geo.initial.copy(), geo.scan.copy(), dict.fromkeys(geo.initial, 0))
    scan = geo.scan[0]
    row, column = geo.rc[scan]
    source = f"b0:{row}:{column - 1}"
    target = next(q for q, cell in state.locations.items() if cell == source)

    builder = Planner(geo).prepare_parity(state, target, 0, 0)

    assert not builder.primitives
    assert builder.s.locations[target] == source
    assert builder.path_to_cr(target)[:2] == [source, scan]



def test_conventional_runs_independent_gates_in_parallel():
    from qubitflow.conventional import simulate_conventional

    circuit = Circuit('conventional_parallel', 2, [
        Gate(0, 'h', (0,)),
        Gate(1, 'h', (1,)),
        Gate(2, 'cx', (0, 1), (0, 1)),
    ])
    metrics = simulate_conventional(circuit)['metrics']

    assert metrics['runtime_beats'] == 5
    assert metrics['timed_logical_instructions'] == 3
    assert metrics['memory_density_factory_excluding'] == 0.5


@pytest.mark.parametrize(('factories', 'beats'), [(1, 33), (2, 18)])
def test_conventional_consumes_one_magic_state_per_t_gate(factories, beats):
    from qubitflow.conventional import simulate_conventional

    circuit = Circuit('conventional_magic', 2, [Gate(0, 't', (0,)), Gate(1, 't', (1,))])
    metrics = simulate_conventional(circuit, factories=factories)['metrics']

    assert metrics['runtime_beats'] == beats
    assert metrics['max_buffer_occupancy'] <= 2 * factories



def test_point_route_uses_diagonal_translation():
    geo = Geometry(15, Config(banks=1, spare=0))
    target = 'b0:1:1'
    hole = 'b0:2:1'
    locations = {0: target}
    for cell in geo.banks[0]:
        if cell not in (target, hole):
            locations[len(locations)] = cell
    state = Snapshot(locations, {0: hole}, dict.fromkeys(locations, 0))
    builder = Planner(geo).builder(state, 0, 0)

    builder.point_route(0, lambda cell: cell == 'b0:2:2')

    assert builder.s.locations[0] == 'b0:2:2'
    assert builder.now == 4
    assert len(set(builder.s.locations.values())) == len(locations)



def test_point_load_uses_an_existing_long_move_path():
    geo = Geometry(15, Config(banks=1, spare=0))
    state = Snapshot(geo.initial.copy(), geo.scan.copy(), dict.fromkeys(geo.initial, 0))
    row, column = geo.rc[geo.scan[0]]
    start = f"b0:{row}:{column - 1}"
    target = next(q for q, cell in state.locations.items() if cell == start)
    register = geo.registers[0]

    plan = Planner(geo).load(state, target, register, 0)

    assert [primitive.kind for primitive in plan.primitives] == ['load']
    assert plan.primitives[0].moves == [[target, start, register]]
    assert geo.scan[0] in plan.primitives[0].path



def test_explicit_bank_shape_is_accounted_for_and_replayable():
    config = Config(layout='line', banks=2, spare=0, bank_shape=[5, 3])
    with pytest.raises(Infeasible, match='cannot fit'):
        Geometry(25, config)
    geometry = Geometry(24, config)
    assert geometry.accounting()['sam_shape_per_bank'] == [5, 3]
    assert geometry.accounting()['memory_density_factory_excluding'] == 24 / 40

    result = Simulator(synthetic('reuse'), config, 'lsqca').run()
    assert validate(json.loads(json.dumps(result)))['valid']
