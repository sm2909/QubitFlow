# QubitFlow scheduling policies

This document describes the registered policies and their uses in the coordination experiment, the conventional-layout comparator, and the tiny-instance solver. The registration table gives the default policy behavior. The coordination experiment adds settings recorded in its run manifest.

## 1. Registered policies

CR is the computation region, SAM is scan-access memory, and K is the number of application registers in CR. The current geometry supports K = 2. “Resident CX” requires both operands in CR registers. “Mixed-first CX” tries surgery with one resident and one banked operand when exactly one is resident. Every policy supports banked single-qubit operations and magic-state preparation.

| Policy | Gate order | Residency and eviction | CX | Speculation |
|---|---|---|---|---|
| `lsqca` | Declared | Immediate writeback, LRU if an eviction is needed | Mixed-first, cheaper initial operand load first | None |
| `demand_lru` | Declared | Retain, LRU | Resident | None |
| `demand_fnu` | Declared | Retain, farthest next use | Resident | None |
| `prefetch_lru` | Declared | Retain, LRU | Resident | Earliest, 4K |
| `prefetch_fnu` | Declared | Retain, farthest next use | Resident | Earliest, 4K |
| `dag_lru` | Weighted critical path | Retain, LRU | Resident | None |
| `dag_fnu` | Weighted critical path | Retain, farthest next use | Resident | None |
| `max_unlock` | Ready gates enabled, load estimate, critical path, gate ID | Retain, LRU | Resident | None |
| `combined` | Weighted critical path | Retain, farthest next use | Mixed-first | Earliest, 4K |
| `joint` | Bounded search with critical-path ranking and fallback | Farthest-next-use victim priority, searches placement and writeback for CX | Searches mixed-first and resident | Off, earliest, or JIT for CX, up to one load between gate dispatches |

Source: [Policy registry and implementation](../src/qubitflow/policies.py).

### Gate ranking

- **Declared order.** Consider only the lowest-ID undispatched gate in scope. It must be dependency-ready. Earlier independent gates may still be executing. Gate IDs normally follow the frontend's lowered DAG topological order. The source-order reproduction path instead preserves the lowered source sequence.
- **Weighted critical path.** Compute `critical[g] = duration[g] + max(critical[s] for successors s)` in reverse topological order, with zero for the empty maximum. Use the model's logical durations. Rank ready gates by descending criticality and ascending gate ID.
- **Max unlock.** For each ready gate, union its missing operands with the currently resident qubits. Count the ready gates whose complete operand sets fit in that union, including gates already resident. Rank by descending count, ascending sum of estimated loads for missing operands, descending criticality, then ascending ID. Each load estimate is the cheapest planner load into an unoccupied register, ignoring calendar contention. Missing estimates use a large sentinel.
- **Greedy selection.** With no focus, try ranked ready gates and take the first with a legal demand plan. If every demand is blocked, keep the first ranked gate as focus while waiting or prefetching. A fixed-order policy has at most one ranked gate to try.

Sources: [Ranking and selection](../src/qubitflow/policies.py), [criticality](../src/qubitflow/model.py), [frontend ordering](../src/qubitflow/frontend.py).

## 2. Shared execution and transfer logic

```text
repeat at the current event time:
    process scheduled primitive starts and completions
    make successors ready when their logical predecessors complete
    if a completed gate has pending writeback:
        store its first resident operand with a legal store plan
        if all its operands have left CR, remove the entry and continue the check
        if resident operands remain but every store is blocked, wait for an event
    otherwise:
        choose or reuse the focused gate
        try one demand plan
        if no demand plan is admissible, try policy-enabled prefetch
    if a plan was selected, commit it and decide again at the same time
    otherwise advance to the next primitive or factory event
```

The simulator checks leases on qubits, registers, and banks and checks positive-duration intervals on reserved resources. Primitives in each plan execute sequentially. Independent plans may overlap. A whole run drains active plans and queued writebacks. A blocked simulator with no future event raises a structural deadlock. Runtime limits are handled separately.

### Demand plans

```text
if predecessors are incomplete or an operand is absent or locked: wait
if gate is T or T†:
    choose the first available unreserved magic slot
    if none is available and the operand is banked: try parity-route preparation
    if a slot is available: try the injection and correction plan
else if gate is not CX:
    execute locally, seeking SAM access for banked H, S, or S†
else if both operands are resident:
    attempt resident CX
else:
    when exactly one operand is resident and mode is mixed:
        try mixed CX and return it if admissible
    if no register is free and unreserved:
        try eviction while protecting both CX operands
    else:
        try missing operands in choice order
        for the first operand with a legal load:
            pick its earliest-finishing free-register plan
```

LSQCA orders two missing CX operands by estimated load cost, then qubit ID, when it has a free register. Other policies normally try input operand order, subject to joint reversal or the research reuse-first rule. Mixed CX can fall back to loading when the parity route is blocked. Line-SAM access shifts the scan row. Point-SAM uses hole-based moves and, for parity, tries to expose an empty route to CR. The CX planner takes the first empty CR ancilla reachable from both operands in its prepared snapshot, and emits ZZ, XX, and correction primitives.

Factory production can run alongside operand access. Each finite LSQCA factory reserves a destination slot before starting a production cycle. Capacity is two slots per factory, dedicated by default, with a shared-slot variant. A T plan reserves its selected state at commitment and consumes it at delivery start. Idealized supply keeps slots stocked.

### Retention, eviction, placement, and writeback

- **LRU.** Sort eligible resident victims by last logical dispatch beat, oldest first, then qubit ID. Never-used states start at beat minus one. Prefetch admission leaves this timestamp alone.
- **Farthest next use (FNU).** Sort by descending next declared use ID, then ascending qubit ID. A qubit with no remaining use ranks as infinity. Per-qubit use cursors advance on gate dispatch. The calculation spans the whole remaining declared use list, including uses beyond a rollout or prefetch window.
- **Eviction.** Exclude current gate operands and locked qubits or registers. Try victims in priority order until one has an admissible canonical store. The planner generates up to two distinct plans per bank and sorts by completion time, then primitive representation. The selected bank can restrict the pool. Store rank selects the first or second available plan, clamped to the last available plan.
- **Writeback.** LSQCA queues the dispatched gate's operands for store after logical completion. A joint choice can also request writeback. Completed writebacks take priority over fresh demand. Stores use the first admissible planner plan in operand order. The placement ablation constrains demand evictions to the original bank and leaves this writeback path unchanged.
- **Placement.** Initial banks use `q mod banks` by default, or contiguous blocks of `ceil(nqubits / banks)` under sequential placement. Within each bank, assign in stable cell order, excluding the scan cell or scan row. Stores choose among available landing routes. Line-SAM prioritizes nearby holes. Point-SAM routes a hole to a reachable port while preserving a spare hole. `research/placement_choices.py` also implements an offline selector over matched, replay-validated placements at equal circuit hash and footprint. Pick the faster schedule and break ties in favor of round-robin.

### Prefetch

```text
if enabled for this decision and below the per-dispatch cap:
    free = registers that are empty and unreserved
    need = missing focused-gate operands with no transfer in flight
    if free count exceeds need:
        visit the first prefetch_horizon × K undispatched gates in ID order
        for each distinct eligible banked operand in gate operand order:
            skip focused-gate operands and already-prefetched operands
            commit its first admissible load into a free register
```

If no gate is ready and the policy enables prefetch, scan ahead without a protected demand target. Prefetch never evicts. The default horizon multiplier is four. A JIT choice shifts the selected plan to finish at the latest active committed gate end if that is later than the load's earliest finish. With no such gate, it uses earliest timing. The shifted plan must still pass admission at commitment. A speculative load reserves leases upon commitment, including a delayed JIT load. Joint and its rollout controller allow at most one prefetch between gate dispatches. The simulator marks completed prefetches as used on logical dispatch or unused on eviction.

Sources: [Demand, eviction, and prefetch](../src/qubitflow/policies.py), [geometry and canonical plans](../src/qubitflow/architecture.py), [event loop and factory](../src/qubitflow/simulator.py), [offline placement selection](../research/placement_choices.py).

## 3. Joint bounded lookahead

Combined applies the greedy rules above directly. Joint uses those rules as a continuation model while evaluating alternative gate commitments. The default search bounds are a window of 8K gates, beam width four, depth two **gate commitments**, and at most 32 choices per expansion.

```text
window = first 8K gate IDs among undispatched and active unfinished gates
beam = [(live simulator, no first choice)]
for each search depth:
    for each node in the beam:
        enumerate distinct choices for its ranked ready gates in the window
        preserve default gate and explicit-bank coverage up to the cap
        fill remaining slots by earliest next demand-plan finish, then choice key
        for each retained choice:
            clone the node
            keep that choice in focus until its gate is dispatched
            use combined as the controller, capped at one prefetch per dispatch
            clone the resulting state and run combined to window completion
            score by final beat, cumulative primitive movement count,
                first choice key, then current choice key
    retain the best beam-width post-dispatch states
    remember the first choice of the best branch at this depth
return the deepest successful first choice, or the default choice on failure
```

Every ready gate supplies its default choice. Only CX expands the cross-product of mixed/resident mode, original/reverse operand order, bank, first/second store, retention/writeback, and off/earliest/JIT prefetch. Eviction-related alternatives depend on the presence of a resident nonoperand. Disabled options remove their variants. Candidate keys compare gate, mode, reversal, store rank, bank, writeback, prefetch, and JIT, in that order. Truncation is counted. A sole enumerated choice bypasses rollout. The simulator also bypasses search when the top-ranked operation is prepare, reset, measure, X/Y/Z, or identity. Invalid rollouts are discarded, with a progress guard on reaching dispatch. A rollout timeout propagates to the run.

Live execution commits one transaction at a time. Once a demand load, eviction store, or scan commits for the chosen gate, the gate stays in focus through dispatch. Before demand admission, the scheduler can select a different gate at the next event. Committed primitives stay on the calendar. Rollout scoring stops when the window's gates are complete. A full run also drains queued movement and writeback. Joint at depth one still evaluates and scores alternatives with a continuation, whereas combined uses the first admissible greedy plan.

| Option | Effect |
|---|---|
| `reordering=false` | Gate eligibility follows declared dispatch order. |
| `retention=false` | Queue writeback for every dispatched gate. |
| `prefetch=false` | Disable speculative loads. |
| `eviction=false` | Use LRU victim ordering in place of FNU. |
| `placement=false` | Restrict demand eviction to the victim's initial bank. |
| `arbitration=false` | Hold joint operand transfer order fixed. |
| `lookahead=false` | Run joint's default greedy choices, keeping joint's live focus and prefetch-cap rules. |
| `prefetch_horizon`, `horizon`, `beam_width`, `depth`, `candidate_limit` | Control the speculative window and search budget. |

The experiment driver crosses reordering with retention, prefetch with eviction, and placement with arbitration. Hardware variants include movement-only bank leases, which release a bank at its last movement in a plan, and shared factory buffers. The research four-bank Line-SAM route-recovery controller also projects committed and candidate movements onto future CX parity starts. It admits a candidate only when both operands retain an empty reserved path to the ancilla, checking arriving patches before same-beat departures.

Sources: [Joint search](../src/qubitflow/policies.py), [live commitment](../src/qubitflow/simulator.py), [experiment variants](../src/qubitflow/experiments.py), [route recovery](../research/route_recovery.py).

### LSQCA scheduling as dynamic programming

At an event boundary, let $s$ contain the completed and dispatched gates,
qubit locations and patch orientations, CR occupancy and SAM scan positions,
in-flight operations and reservations, and the factory and buffer states.
The feasible actions $A(s)$ dispatch gates in a legal mode, move or prefetch
qubits, choose the next memory request or advance to the next event. Let
$T(s,a)$ be the successor state and $\Delta t(s,a)$ the beats elapsed.

```math
J^*(s) = \min_{a \in A(s)} \bigl(\Delta t(s,a) + J^*(T(s,a))\bigr).
```

$J^*(s)=0$ when all logical gates and required application transactions
have finished. Committing work can cost zero elapsed beats when it overlaps
existing work. The event advance accounts for time once across concurrent
operations. For $m$ gates, a wide DAG can have exponentially many completed
subsets. Placing $n$ labeled qubits in $p$ cells adds up to
$p!/(p-n)!$ assignments before accounting for scan, reservation and factory
states. SAM access can displace other qubits, so placement affects later
actions. Exhaustive state enumeration is impractical at benchmark scale.
The Joint policy searches a bounded number of gate commitments and scores
each branch by completing its planning window with Combined.

### Coordination experiment

`research/run_coordination_study.py` runs the LSQCA heuristic, Combined,
six one-component ablations of Combined, and Joint at depths 1, 2 and 3.
The following table gives the exact intervention behind each ablation. Each
row compares with `combined` at the same circuit and hardware configuration.

| Decision | Raw-data arm | Combined rule | Rule in the ablation |
|---|---|---|---|
| Gate reordering | `combined_no_reordering` | Rank ready gates by remaining weighted critical path | Use declared gate dispatch order |
| Register residency | `combined_no_retention` | Retain operands and evict by farthest next use when space is required | Queue writeback when each gate dispatches and serve it after completion |
| Memory placement | `combined_no_placement` | Choose the earliest admissible canonical store across banks on demand eviction | Restrict demand eviction to the qubit’s initial bank, using the same within-bank store planner |
| Arbitration | `combined_no_arbitration` | When both CX operands need loading, choose the admissible load that finishes first, with declared operand order on ties | Try loads in declared CX operand order and take the first admissible one |
| Prefetching | `combined_no_prefetch` | Scan eight upcoming gates and admit at most one speculative load between dispatches | Issue no speculative loads |
| Execution mode | `combined_no_execution_mode` | Try CR–SAM CX when one operand is resident, with CR–CR fallback | Require CR–CR for CX; the shared single-qubit and T instructions remain available |

Initial placement is sequential in every arm. The placement ablation applies
to demand evictions. The arbitration ablation changes CX operand priority
and still allows the other operand to load when the first request is blocked.
Both Combined and Joint check bank and qubit leases before committing a
transfer. With free registers, they skip load planning if all required source
banks are locked. They skip a queued writeback operand while its qubit is
locked.

`joint_d1`, `joint_d2`, and `joint_d3` compare with `combined` to measure
the effect of adding lookahead. Their greedy continuation uses the same
Combined settings. All three have beam width 4, a 16-gate horizon augmented
with the first admissible greedy gate if it falls outside that horizon, and
12 choices per expansion. Depth counts gate commitments. The search can
vary the gate, CX mode, load order, victim, landing bank and route rank,
writeback, and speculative load. Zero-duration initialization, frame and
measurement operations use greedy dispatch when they lead the ready ranking.

The matrix uses sequential placement and the same compiled DAG per workload
across policies and hardware configurations. The LSQCA inputs preserve the
declared QASM order. MQT Bench cases use the pinned generators, with graph
seed 0 and the existing deterministic parameter bindings. Two tiny synthetic
cases also run the canonical exact solver. The 143-qubit SELECT rows are
reserved for the original gate stream. The machine-readable report is
`raw-experimental-data.jsonl` in the run directory. Each row has its status
and, upon successful independent replay, its metrics and trace location.

Pair rows on `workload`, `layout`, `banks`, and `factories`, and verify that
`circuit_hash` and `config` match. The `lsqca` arm provides the architectural
baseline. The tiny `exact` arm records certificate scope in its
`certificate` field. For completed runs, `metrics.runtime_beats` is simulated
execution time and `metrics.scheduler_wall_seconds` is CPU-host elapsed time
inside scheduling. `total_wall_seconds` also includes input loading, replay,
and trace writing. On a timeout, `partial_beats` and `gates_completed` record
progress at the deadline. Compare makespans only for rows with successful
replay. The adjacent `matrix.json` gives the run’s policy options and
source digest.

## 4. Conventional comparator and exact solver

**Conventional layout.** At each event, complete gates and factory cycles, start every ready non-T gate, then consume available magic for ready T/T† gates in ID order. Restart factories while capacity remains after reserving a slot per in-production state. Jump to the next gate or factory completion. This comparator models a conflict-free conventional floorplan without SAM transfers.

**Tiny-instance solver.** For up to four qubits and twelve gates, replay-validate a joint incumbent and return a full-model certificate if it equals the dependency/factory lower bound. Otherwise seed a restricted search with a validated combined incumbent with prefetch disabled. Visit states in increasing simulated time. Enumerate canonical demand plans from ready choices with retention, deduplicate equivalent primitive sequences, and branch on each admissible plan plus a wait to the next event. Deduplicate simulator states and prune at the incumbent. A finished trace can tighten the upper bound after validation. Frontier exhaustion below the incumbent certifies the canonical demand-action domain. A search limit returns the best feasible trace and lower bound without an optimum certificate for that domain.

Sources: [Conventional comparator](../src/qubitflow/conventional.py), [tiny-instance solver](../src/qubitflow/exact.py).
