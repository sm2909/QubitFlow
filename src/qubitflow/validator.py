"""Independent trace replay: does not call Planner, Builder, Policy, or Simulator.

Checks geometry, primitive semantics, token dependencies, full state conservation,
transaction reservations, factory backpressure, and logical completion.
"""
from __future__ import annotations
from collections import defaultdict
from .architecture import Geometry
from .model import Circuit, Config, ModelError


class ValidationError(ModelError):
    pass


def require(test, message):
    if not test:
        raise ValidationError(message)


def _validate(result):
    require(result.get("status") == "completed", "only completed runs can be replayed")
    cfg = Config(**result["config"])
    circuit = Circuit.from_dict(result["circuit"])
    geo = Geometry(circuit.nqubits,cfg)
    require(result["circuit_hash"] == circuit.digest,"circuit hash mismatch")
    locations = dict(geo.initial)
    occupants = {cell: qubit for qubit, cell in locations.items()}
    require({int(k):v for k,v in result["initial_locations"].items()} == locations,"invalid initial placement")
    scan, orientations = dict(geo.scan), dict.fromkeys(range(circuit.nqubits),0)
    primitives = result["primitives"]
    ids = [p["id"] for p in primitives]
    require(len(set(ids)) == len(ids) and set(ids) == set(range(len(ids))),"primitive ID corruption")
    by_id = {p["id"]:p for p in primitives}
    transactions = result["transactions"]
    tx_ids = [tx["id"] for tx in transactions]
    require(tx_ids == list(range(len(transactions))),"transaction ID corruption")
    tx_map = {tx["id"]:tx for tx in transactions}
    runtime = result["metrics"]["runtime_beats"]
    require(isinstance(runtime,int) and runtime >= 0,"invalid runtime")
    resource_intervals = defaultdict(list)
    seen_primitives, gate_txs = set(), {}
    for tx in transactions:
        ps = [by_id[i] for i in tx["primitives"]]
        require(bool(ps),"empty transaction")
        require(tx["start"] == ps[0]["start"] and tx["end"] == ps[-1]["end"],"transaction interval mismatch")
        require(all(a["end"] == b["start"] for a,b in zip(ps,ps[1:])),"non-contiguous transaction")
        locks = set()
        for p in ps:
            require(p["transaction"] == tx["id"] and p["parent"] == tx["parent"],"parent transaction mismatch")
            require(p["id"] not in seen_primitives,"primitive assigned twice")
            seen_primitives.add(p["id"])
            locks.update(p["resources"])
            if p["kind"] in {"slide", "line_shift", "load", "store"}:
                locks.update(f"bank:{geo.bank_of[c]}" for c in p["resources"] if c in geo.bank_of)
            for resource in p["resources"]:
                if p["start"] < p["end"]:
                    resource_intervals[resource].append((p["start"],p["end"],tx["id"]))
        allowed = locks | {f"bank:{geo.bank_of[c]}" for p in ps for c in p["resources"] if c in geo.bank_of}
        require(locks <= set(tx["locks"]) <= allowed,"missing or invented transaction reservation")
        if tx["kind"] == "gate":
            gid = tx["parent"]
            require(gid not in gate_txs and 0 <= gid < len(circuit.gates),"duplicate/invalid gate transaction")
            gate_txs[gid] = tx
            require(ps[-1]["meta"].get("logical_end") and not any(p["meta"].get("logical_end") for p in ps[:-1]),"bad logical completion")
            compute = [p["kind"] for p in ps if p["kind"] not in {"slide","line_shift","rotate"}]
            name = circuit.gates[gid].name
            expected = ["cx_zz","cx_xx","cx_correct"] if name == "cx" else ["magic_deliver","t_mzz","reaction","t_correct"] if name in {"t","tdg"} else [name]
            require(compute == expected,f"incorrect lowering of gate {gid}")
            if name == "cx":
                checks = [p for p in ps if p["kind"] in {"cx_zz","cx_xx","cx_correct"}]
                require(checks[1]["classical_deps"] == [checks[0]["produces"]] and checks[2]["classical_deps"] == [checks[1]["produces"]],"CX correction dependencies missing")
            if name in {"t","tdg"}:
                checks = [p for p in ps if p["kind"] in {"t_mzz","reaction","t_correct"}]
                require(checks[1]["classical_deps"] == checks[2]["classical_deps"] == [checks[0]["produces"]],"T correction dependencies missing")
        else:
            require(tx["kind"] in {"load","store","scan"},"unknown transaction kind")
            require(not any(p["meta"].get("logical_end") for p in ps),"movement falsely completes gate")
        for r in tx["locks"]:
            if r.startswith(("bank:","q:")) or r in geo.registers:
                resource_intervals[r].append((tx["start"],tx["end"],tx["id"]))
    for r, intervals in resource_intervals.items():
        intervals.sort()
        for i,(start,end,tid) in enumerate(intervals):
            require(0 <= start <= end <= runtime,f"invalid interval on {r}")
            for index in range(i+1, len(intervals)):
                s,e,t = intervals[index]
                if s >= end:
                    break
                require(tid == t or not (start < e and s < end),f"overlapping resource {r}: {tid}/{t}")
    require(set(gate_txs) == set(range(len(circuit.gates))),"missing logical gates")
    require(seen_primitives | {p["id"] for p in primitives if p["kind"]=="factory"} == set(ids),"orphan primitive")
    # Factory model is reimplemented as a separate deterministic automaton.
    buffers = [i < cfg.initial_magic or cfg.supply == "idealized" for i in range(2*cfg.factories)]
    factory = [None]*cfg.factories
    expected_factory = []
    def restart(now):
        if cfg.supply == "idealized":
            return
        for f in range(cfg.factories):
            if factory[f] is None:
                slot = next((i for i in [2*f,2*f+1] if not buffers[i]),None)
                if slot is not None:
                    factory[f]=(now,now+cfg.factory_period,slot)
    restart(0)
    for p in primitives:
        if p["kind"] == "factory":
            factory_id = p["meta"].get("factory")
            require(isinstance(factory_id,int) and 0 <= factory_id < cfg.factories,"invalid factory ID")
            require(p["resources"] == [f"factory:{factory_id}"] and p["end"]-p["start"] == cfg.factory_period,
                    "invalid factory reservation or duration")
            require(not p["qubits"] and not p["moves"] and p["parent"] is None,"factory has application operands")
    actual_factory = sorted((p["start"],p["end"],p["meta"].get("factory"),p["meta"].get("buffer")) for p in primitives if p["kind"]=="factory")
    starts = defaultdict(list)
    for p in primitives:
        require(isinstance(p["start"],int) and isinstance(p["end"],int) and 0 <= p["start"] <= p["end"] <= runtime,"invalid primitive interval")
        if p["kind"] != "factory":
            starts[p["start"]].append(p)
    active, finished, tokens, done, inflight = {}, set(), set(), set(), {}
    replay_ready = {g.id for g in circuit.gates if not g.preds}
    successors = [[] for _ in circuit.gates]
    remaining_preds = [len(g.preds) for g in circuit.gates]
    for g in circuit.gates:
        for pred in g.preds:
            successors[pred].append(g.id)
    live_transactions = {}
    previous_time = 0
    register_integral = buffer_integral = 0
    replay_waits = {"memory_wait_gate_beats":0,"contention_wait_gate_beats":0,"magic_wait_gate_beats":0}
    times = sorted({0,runtime} | {p["start"] for p in primitives} | {p["end"] for p in primitives})
    previous_in_tx = {}
    for tx in transactions:
        for a,b in zip(tx["primitives"],tx["primitives"][1:]):
            previous_in_tx[b]=a
    for now in times:
        dt = now - previous_time
        register_integral += dt * sum(c in geo.registers for c in occupants)
        buffer_integral += dt * sum(buffers)
        leases = {r for tx in live_transactions.values() if tx["start"] <= previous_time < tx["end"]
                  for r in tx["locks"] if r.startswith(("q:","bank:")) or r in geo.registers}
        for gid in replay_ready:
            g = circuit.gates[gid]
            if g.name in {"t","tdg"} and not any(buffers):
                category = "magic_wait_gate_beats"
            elif any(f"q:{q}" in leases or f"bank:{geo.bank_of.get(locations.get(q))}" in leases for q in g.qubits):
                category = "contention_wait_gate_beats"
            else:
                category = "memory_wait_gate_beats"
            replay_waits[category] += dt
        previous_time = now
        # Reconstruct all production up to this time even if no primitive is scheduled there.
        while any(f is not None and f[1] <= now for f in factory):
            due = min(f[1] for f in factory if f is not None and f[1] <= now)
            for i,f in enumerate(factory):
                if f is not None and f[1] == due:
                    start,end,slot=f
                    require(not buffers[slot],"factory overwrite")
                    buffers[slot]=True
                    expected_factory.append((start,end,i,slot))
                    factory[i]=None
            restart(due)
        pending = sorted(starts[now],key=lambda p:p["id"])
        while True:
            for pid,p in list(active.items()):
                if p["end"] == now:
                    for q,src,dst in p["moves"]:
                        require(inflight.get(q)==(src,dst),"invalid arrival")
                        require(dst not in occupants,"state collision on arrival")
                        locations[q]=dst
                        occupants[dst] = q
                        del inflight[q]
                    old_scan = dict(scan)
                    if p["kind"] == "line_shift":
                        b=p["meta"]["bank"]
                        scan[b]=p["meta"]["from_row"]
                    elif cfg.layout=="point" and p["moves"]:
                        for q,src,dst in p["moves"]:
                            b=geo.bank_of.get(dst)
                            if b is not None and scan[b]==dst:
                                holes=[c for c in geo.banks[b] if c not in occupants]
                                scan[b]=src if src in holes else min(holes)
                    expected_scan = {str(b):value for b,value in scan.items() if old_scan[b] != value}
                    require(expected_scan == p["meta"].get("scan_updates",{}),"scan position mismatch")
                    if p["kind"] in {"h","rotate"}:
                        orientations[p["qubits"][0]]=0
                    require(all(orientations[int(q)]==v for q,v in p["meta"].get("orientation",{}).items()),"orientation mismatch")
                    if p["produces"]:
                        require(p["produces"] not in tokens,"duplicate classical token")
                        tokens.add(p["produces"])
                    if p["meta"].get("logical_end"):
                        require(p["parent"] not in done,"double completion")
                        done.add(p["parent"])
                        for successor in successors[p["parent"]]:
                            remaining_preds[successor] -= 1
                            if remaining_preds[successor] == 0:
                                replay_ready.add(successor)
                    finished.add(pid)
                    del active[pid]
            eligible=[p for p in pending if p["id"] not in previous_in_tx or previous_in_tx[p["id"]] in finished]
            if not eligible:
                break
            for p in eligible[:1]:
                pending.remove(p)
                kind, qs = p["kind"], p["qubits"]
                resources=set(p["resources"])
                require(set(p["classical_deps"]) <= tokens,"classical dependency not ready")
                require(all(f"q:{q}" in resources for q in qs),"operand reservation missing")
                duration=p["end"]-p["start"]
                durations={"slide":cfg.move_duration,"load":cfg.move_duration,"store":cfg.move_duration,
                           "line_shift":cfg.move_duration,"magic_deliver":cfg.move_duration,
                           "h":3,"s":2,"sdg":2,"rotate":3,"cx_zz":1,"cx_xx":1,"t_mzz":1,
                           "cx_correct":cfg.reaction,"reaction":cfg.reaction,"t_correct":2,
                           "x":0,"y":0,"z":0,"id":0,"reset":0,"prepare_z":0,"prepare_x":0,"measure":0}
                require(kind in durations and duration==durations[kind],f"wrong duration/kind: {kind}")
                tx=tx_map[p["transaction"]]
                live_transactions[tx["id"]] = tx
                if tx["kind"]=="gate" and tx["primitives"][0]==p["id"]:
                    require(set(circuit.gates[p["parent"]].preds)<=done,"gate starts before predecessor completion")
                    replay_ready.discard(p["parent"])
                if p["moves"]:
                    require(kind in {"slide","load","store","line_shift"},"invented state movement")
                    require(qs==[m[0] for m in p["moves"]],"displaced operands omitted")
                    require(len(set(qs))==len(qs),"duplicate state movement")
                    for q,src,dst in p["moves"]:
                        require(locations.get(q)==src and dst not in occupants,"illegal source/destination")
                        require(src in resources and dst in resources,"movement cell reservation missing")
                    if kind=="line_shift":
                        require(cfg.layout=="line","line shift on Point-SAM")
                        b,row,to=p["meta"]["bank"],p["meta"]["from_row"],p["meta"]["to_row"]
                        require(to==scan[b] and abs(row-to)==1,"illegal scan-line step")
                        expected=[]
                        for col in range(geo.width):
                            src,dst=f"b{b}:{row}:{col}",f"b{b}:{to}:{col}"
                            require(src in resources and dst in resources and dst not in occupants,"incomplete row reservation")
                            if src in occupants:
                                expected.append([occupants[src], src, dst])
                        require(p["moves"]==expected,"line shift omits displaced states")
                    else:
                        require(len(p["moves"])==1,"move must have one state")
                        q,src,dst=p["moves"][0]
                        path=p["path"]
                        require(len(path)>=2 and path[0]==src and path[-1]==dst and len(set(path))==len(path),"invalid movement path")
                        require(set(path)<=resources,"route not reserved")
                        require(all(v in geo.neighbors[u] for u,v in zip(path,path[1:])),"nonadjacent path")
                        require(all(c not in occupants for c in path[1:]),"route crosses state")
                        if kind=="slide":
                            require(cfg.layout=="point" and len(path)==2 and geo.bank_of.get(src)==geo.bank_of.get(dst),"illegal Point-SAM slide")
                        if kind=="load":
                            require(src in geo.bank_of and dst in geo.registers,"invalid load endpoint")
                        if kind=="store":
                            require(src in geo.registers and dst in geo.bank_of,"invalid store endpoint")
                            if cfg.layout=="line":
                                require(geo.rc[dst][0]!=scan[geo.bank_of[dst]],"store fills scan line")
                    for q,src,dst in p["moves"]:
                        del locations[q]
                        del occupants[src]
                        inflight[q]=(src,dst)
                elif kind=="line_shift":
                    # An entirely empty row can still move the designated scan line.
                    b,row,to=p["meta"]["bank"],p["meta"]["from_row"],p["meta"]["to_row"]
                    require(cfg.layout=="line" and to==scan[b] and abs(row-to)==1,"invalid empty scan step")
                    require(all(f"b{b}:{r}:{c}" in resources and f"b{b}:{r}:{c}" not in occupants for r in [row,to] for c in range(geo.width)),"empty scan step omits occupied cells")
                else:
                    require(all(q in locations and locations[q] in resources for q in qs),"operand absent or unreserved")
                    if kind in {"h","s","sdg","rotate"}:
                        loc=locations[qs[0]]
                        require(any(c in resources and c not in occupants for c in geo.neighbors[loc]),"missing gate auxiliary cell")
                    if kind in {"cx_zz","cx_xx","cx_correct","t_mzz","reaction","t_correct"}:
                        expected_qs=list(circuit.gates[p["parent"]].qubits)
                        require(qs==expected_qs,"gate operands altered")
                    if kind.startswith("cx_"):
                        require(any(locations[q] in geo.registers for q in qs),"CNOT lacks resident operand")
                        if kind in {"cx_zz","cx_xx"}:
                            anc=p["meta"].get("ancilla")
                            require(anc in geo.cr and anc in resources and anc not in occupants,"missing CNOT ancilla")
                            for q in qs:
                                reachable={locations[q]}
                                queue=list(reachable)
                                for cell in queue:
                                    for other in geo.neighbors[cell]:
                                        if other in resources and other not in occupants and other not in reachable:
                                            reachable.add(other);queue.append(other)
                                require(anc in reachable,"disconnected parity route")
                    if kind in {"t_mzz","reaction","t_correct"}:
                        require({"magic:injection","magic:route"} <= resources,"missing magic injection resources")
                        source = locations[qs[0]]
                        reachable = {source}
                        queue = [source]
                        for cell in queue:
                            for other in geo.neighbors[cell]:
                                if other in resources and other not in occupants and other not in reachable:
                                    reachable.add(other); queue.append(other)
                        require(any(c in geo.cr and c not in occupants for c in reachable),"disconnected magic parity route")
                    if kind=="magic_deliver":
                        idx=p["meta"].get("consume_magic")
                        require(isinstance(idx,int) and 0<=idx<len(buffers) and buffers[idx],"magic underflow")
                        require({"magic:injection","magic:route",f"magic:buffer:{idx}",f"magic:port:{idx//2}"}<=resources,"missing magic delivery resources")
                        buffers[idx]=cfg.supply=="idealized"
                        restart(now)
                    if kind in {"h","s","sdg","x","y","z","id","reset","prepare_z","prepare_x","measure"}:
                        require(qs==list(circuit.gates[p["parent"]].qubits),"single gate operands altered")
                active[p["id"]]=p
            # Continue to complete zero-duration starts at this timestamp.
        live_transactions = {tid:tx for tid,tx in live_transactions.items() if tx["end"] > now}
        require(not pending,"unresolved same-timestamp primitive dependency")
        require(len(locations)+len(inflight)==circuit.nqubits,"state lost or duplicated")
    require(not active and not inflight and len(done)==len(circuit.gates),"incomplete schedule")
    require(sorted(expected_factory)==actual_factory,"factory production/startup/backpressure mismatch")
    require({int(k):v for k,v in result["final_locations"].items()}==locations,"final locations disagree with replay")
    require({int(k):v for k,v in result["final_scan"].items()}==scan,"final scan disagrees with replay")
    require({int(k):v for k,v in result["final_orientations"].items()}==orientations,"final orientation disagrees with replay")
    require(result["metrics"]["physical_qubits"]==geo.accounting()["physical_qubits"],"hardware accounting mismatch")
    for key,value in circuit.stats().items():
        require(result["metrics"][key] == value, f"incorrect circuit metric {key}")
    counts = {"loads":sum(p["kind"]=="load" for p in primitives),
              "stores":sum(p["kind"]=="store" for p in primitives),
              "primitive_movements":sum(len(p["moves"]) for p in primitives),
              "displaced_states":sum(len(p["moves"]) for p in primitives if p["kind"] in {"slide","line_shift"})}
    for key,value in counts.items():
        require(result["metrics"][key]==value,f"incorrect movement metric {key}")
    for key,value in replay_waits.items():
        require(result["metrics"][key]==value,f"incorrect wait metric {key}: {result['metrics'][key]} vs {value}")
    require(abs(result["metrics"]["register_mean_occupancy"]-register_integral/max(1,runtime))<1e-9,"incorrect register occupancy")
    require(abs(result["metrics"]["buffer_mean_occupancy"]-buffer_integral/max(1,runtime))<1e-9,"incorrect buffer occupancy")
    require(runtime==max((tx["end"] for tx in transactions),default=0),"inflated or truncated makespan")
    for g in circuit.gates:
        require(int(result["gate_start"].get(g.id,result["gate_start"].get(str(g.id),-1)))==gate_txs[g.id]["start"],"gate start mismatch")
        require(int(result["gate_end"].get(g.id,result["gate_end"].get(str(g.id),-1)))==gate_txs[g.id]["end"],"gate end mismatch")
    return {"valid":True,"gates":len(done),"primitives":len(primitives),"runtime_beats":runtime}


def validate(result):
    try:
        return _validate(result)
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise ValidationError(f"malformed schedule: {exc}") from exc
