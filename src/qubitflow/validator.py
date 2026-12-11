"""Independent trace replay: does not call Planner, Builder, Policy, or Simulator.

Checks geometry, primitive semantics, token dependencies, full state conservation,
transaction reservations, factory backpressure, and logical completion.
"""
from __future__ import annotations
from collections import defaultdict
from heapq import heappop, heappush
from itertools import groupby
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
    count = len(primitives)
    if all(p["id"] == i for i, p in enumerate(primitives)):
        by_id = primitives
    else:
        by_id = sorted(primitives, key=lambda p: p["id"])
        require(all(p["id"] == i for i, p in enumerate(by_id)), "primitive ID corruption")
    transactions = result["transactions"]
    require(all(tx["id"] == i for i, tx in enumerate(transactions)), "transaction ID corruption")
    tx_map = transactions
    runtime = result["metrics"]["runtime_beats"]
    require(isinstance(runtime,int) and runtime >= 0,"invalid runtime")
    resource_intervals = defaultdict(list)
    seen_primitives = bytearray(count)
    gate_txs = {}
    bank_ends = {}
    # Checking transactions by their first beat lets replay retire expired
    # intervals instead of retaining every past reservation for each cell.
    ordered = sorted(range(len(transactions)), key=lambda i: transactions[i]["start"])
    for tid in ordered:
        tx = transactions[tid]
        require(all(type(i) is int and 0 <= i < count for i in tx["primitives"]), "invalid primitive reference")
        intervals = defaultdict(list)
        ps = [by_id[i] for i in tx["primitives"]]
        require(bool(ps),"empty transaction")
        require(tx["start"] == ps[0]["start"] and tx["end"] == ps[-1]["end"],"transaction interval mismatch")
        require(all(a["end"] == b["start"] for a,b in zip(ps,ps[1:])),"non-contiguous transaction")
        locks = set()
        for p in ps:
            require(p["transaction"] == tx["id"] and p["parent"] == tx["parent"],"parent transaction mismatch")
            require(not seen_primitives[p["id"]],"primitive assigned twice")
            seen_primitives[p["id"]] = 1
            locks.update(p["resources"])
            if p["kind"] in {"slide", "line_shift", "load", "store"}:
                locks.update(f"bank:{geo.bank_of[c]}" for c in p["resources"] if c in geo.bank_of)
            for resource in p["resources"]:
                if p["start"] < p["end"]:
                    intervals[resource].append((p["start"],p["end"],tx["id"]))
        allowed = locks | {f"bank:{geo.bank_of[c]}" for p in ps for c in p["resources"] if c in geo.bank_of}
        require(locks <= set(tx["locks"]) <= allowed,"missing or invented transaction reservation")
        if tx["kind"] == "gate":
            gid = tx["parent"]
            require(gid not in gate_txs and 0 <= gid < len(circuit.gates),"duplicate/invalid gate transaction")
            gate_txs[gid] = tx["start"], tx["end"]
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
                end = tx["end"]
                if cfg.bank_lease == "movement" and r.startswith("bank:"):
                    bank = int(r.split(":")[1])
                    end = max((p["end"] for p in ps if p["kind"] in {"slide","line_shift","load","store"}
                               and any(geo.bank_of.get(c) == bank for c in p["resources"])), default=end)
                    bank_ends[tx["id"], r] = end
                intervals[r].append((tx["start"],end,tx["id"]))
        for r, additions in intervals.items():
            previous = [(a, b) for a, b in resource_intervals[r] if b > tx["start"]]
            for start, end, _ in additions:
                require(0 <= start <= end <= runtime, f"invalid interval on {r}")
                require(all(b <= start or end <= a for a, b in previous),
                        f"overlapping resource {r} in transaction {tid}")
            resource_intervals[r] = previous + [(a, b) for a, b, _ in additions]
    require(len(gate_txs) == len(circuit.gates), "missing logical gates")
    require(all(seen_primitives[p["id"]] or p["kind"] == "factory" for p in primitives), "orphan primitive")
    # Factory model is reimplemented as a separate deterministic automaton.
    buffers = [i < cfg.initial_magic or cfg.supply == "idealized" for i in range(2*cfg.factories)]
    factory = [None]*cfg.factories
    expected_factory = []
    def restart(now):
        if cfg.supply == "idealized":
            return
        for f in range(cfg.factories):
            if factory[f] is None:
                slots = range(len(buffers)) if cfg.factory_buffers == "shared" else range(2*f, 2*f+2)
                claimed = {job[2] for job in factory if job is not None}
                slot = next((i for i in slots if not buffers[i] and i not in claimed), None)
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
    for p in primitives:
        require(isinstance(p["start"],int) and isinstance(p["end"],int) and 0 <= p["start"] <= p["end"] <= runtime,"invalid primitive interval")
    active, tokens, done, inflight = {}, set(), set(), {}
    finished = bytearray(count)
    replay_ready = {g.id for g in circuit.gates if not g.preds}
    successors = [[] for _ in circuit.gates]
    remaining_preds = [len(g.preds) for g in circuit.gates]
    for g in circuit.gates:
        for pred in g.preds:
            successors[pred].append(g.id)
    live_transactions = {}
    active_beats = 0
    previous_time = 0
    register_integral = buffer_integral = 0
    replay_waits = {"memory_wait_gate_beats":0,"contention_wait_gate_beats":0,"magic_wait_gate_beats":0}
    # Merge transaction timelines as they become live. Include autonomous
    # factory boundaries even when no application primitive starts there.
    def events():
        heap = [(0, -1, -1)]
        heappush(heap, (runtime, -1, -1))
        for start, end, _, _ in actual_factory:
            heappush(heap, (start, -1, -1))
            heappush(heap, (end, -1, -1))
        for tid in ordered:
            tx = transactions[tid]
            while heap and heap[0][0] < tx["start"]:
                yield heappop(heap)
            predecessor = -1
            for pid in tx["primitives"]:
                primitive = by_id[pid]
                heappush(heap, (primitive["start"], pid, predecessor))
                heappush(heap, (primitive["end"], -1, -1))
                predecessor = pid
        while heap:
            yield heappop(heap)

    for now, group in groupby(events(), key=lambda event: event[0]):
        entries = [(pid, pred) for _, pid, pred in group if pid >= 0]
        dt = now - previous_time
        if active:
            active_beats += dt
        register_integral += dt * sum(c in occupants for c in geo.registers)
        buffer_integral += dt * sum(buffers)
        leases = {r for tx in live_transactions.values() if tx["start"] <= previous_time < tx["end"]
                  for r in tx["locks"] if (r.startswith(("q:","bank:")) or r in geo.registers)
                  and previous_time < bank_ends.get((tx["id"], r), tx["end"])}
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
        pending = [by_id[pid] for pid, _ in entries]
        predecessors = dict(entries)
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
                                scan[b] = (src if geo.bank_of.get(src) == b and src not in occupants
                                           else min(c for c in geo.banks[b] if c not in occupants))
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
                    finished[pid] = 1
                    del active[pid]
            eligible=[p for p in pending if predecessors[p["id"]] < 0 or finished[predecessors[p["id"]]]]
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
                           "cx_correct":cfg.reaction,"reaction":cfg.reaction,"t_correct":cfg.t_correction_beats,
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
    for key,value in circuit.stats(cfg.t_correction_beats).items():
        require(result["metrics"][key] == value, f"incorrect circuit metric {key}")
    counts = {"loads":sum(p["kind"]=="load" for p in primitives),
              "stores":sum(p["kind"]=="store" for p in primitives),
              "primitive_movements":sum(len(p["moves"]) for p in primitives),
              "displaced_states":sum(len(p["moves"]) for p in primitives if p["kind"] in {"slide","line_shift"})}
    for key,value in counts.items():
        require(result["metrics"][key]==value,f"incorrect movement metric {key}")
    metrics = result["metrics"]
    # Older traces predate the elapsed-time partition.
    if result.get("schema", 1) >= 2 or "active_beats" in metrics or "stall_beats" in metrics:
        require(metrics["active_beats"] == active_beats and metrics["stall_beats"] == runtime-active_beats,
                "incorrect active/stall accounting")
    needed = max(0, metrics["t_count"] - cfg.initial_magic)
    batches = (needed + cfg.factories - 1) // cfg.factories if cfg.supply == "finite" else 0
    supply_bound = batches * cfg.factory_period
    if metrics["t_count"]:
        supply_bound += cfg.move_duration + 1 + cfg.reaction + cfg.t_correction_beats
    bound = max(metrics["dependency_lower_bound"], supply_bound)
    require(metrics["factory_lower_bound"] == supply_bound and metrics["lower_bound"] == bound
            and runtime >= bound, "invalid lower-bound certificate")
    for key,value in replay_waits.items():
        require(result["metrics"][key]==value,f"incorrect wait metric {key}: {result['metrics'][key]} vs {value}")
    require(abs(result["metrics"]["register_mean_occupancy"]-register_integral/max(1,runtime))<1e-9,"incorrect register occupancy")
    require(abs(result["metrics"]["buffer_mean_occupancy"]-buffer_integral/max(1,runtime))<1e-9,"incorrect buffer occupancy")
    require(runtime==max((tx["end"] for tx in transactions),default=0),"inflated or truncated makespan")
    for g in circuit.gates:
        require(int(result["gate_start"].get(g.id,result["gate_start"].get(str(g.id),-1)))==gate_txs[g.id][0],"gate start mismatch")
        require(int(result["gate_end"].get(g.id,result["gate_end"].get(str(g.id),-1)))==gate_txs[g.id][1],"gate end mismatch")
    return {"valid":True,"gates":len(done),"primitives":len(primitives),"runtime_beats":runtime}


def validate(result):
    try:
        return _validate(result)
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise ValidationError(f"malformed schedule: {exc}") from exc
