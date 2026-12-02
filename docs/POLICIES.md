# Scheduling policy contract

All policies see the same compiled DAG, initial placement, geometry, finite factory
state, and primitive planner. Original order means Qiskit's recorded stable
conservative topological order; classical wires are included. Gates become ready
on predecessor completion. A fixed-order gate is dispatched only after all earlier
gates have been dispatched, but transfers and independent work may overlap.

| Policy | Gate priority | Residency / eviction | Prefetch |
|---|---|---|---|
| lsqca | declared order | immediate writeback, locality stores, single-qubit in-memory, mixed CNOT | none |
| demand_lru | declared order | retain, LRU, resident CNOT | none |
| demand_fnu | declared order | retain, farthest next use, resident CNOT | none |
| prefetch_lru | declared order | retain, LRU, resident CNOT | 4K |
| prefetch_fnu | declared order | retain, farthest next use, resident CNOT | 4K |
| dag_lru / dag_fnu | descending weighted remaining critical path, then gate ID | named eviction | none |
| max_unlock | number of ready gates enabled, movement cost, criticality, ID | LRU | none |
| combined | weighted critical path | retain, farthest next use, mixed CNOT, locality stores | 4K |
| joint | bounded event-aware search | alternatives below | at most one additional transfer at a decision |

LRU changes only on logical gate dispatch; prefetch admission is not a use. Unused
states are oldest. Farthest next use examines the complete remaining declared
order, with infinity for no future use. Busy states and reserved registers cannot
be evicted. Demand loading precedes prefetch, and speculative transfers require
unreserved admission space beyond current demand. Stable IDs/coordinates break ties.

The first 8K unfinished gates, including committed unfinished predecessors, define
the common rollout window. Ready-gate alternatives include mixed/resident CNOT,
operand transfer order, each legal eviction bank, two cheapest canonical store
plans per bank, retention/writeback, no prefetch, and earliest/JIT prefetch. JIT is
anchored to an existing committed gate's end; without such a boundary it coincides
with earliest start. A candidate rollout holds its forced gate choice through required transfers.
SAM preparation for a T gate can begin while its magic state is still being
produced.

Each candidate runs on a cloned simulator until that gate is committed; a combined
heuristic continuation finishes the same window at event boundaries. Score is
window makespan, primitive state movements, then stable choice IDs. Beam width is
4, depth is 2 gate commitments, and each expansion keeps at most 32 alternatives.
Baseline, ready-gate, and bank representatives are retained first; remaining slots
are filled by estimated next-plan completion time. Truncated candidate counts are
logged. The cap can suppress some combinations when the window is wide. Larger horizon/beam development runs expose
this limitation. Only the first primitive plan is committed. Once a demand load, store, or
scan starts for a gate, the joint policy retains that demand target through
dispatch. It still plans subsequent transfers against the current resource
calendar. Before demand admission and after dispatch, lookahead can choose a
new target at each decision event. This makes the live commitment rule agree
with the rollout and prevents repeated transfers without a gate commitment.
Primitives already committed are never canceled. A single possible first
action bypasses redundant lookahead.

Ablations control reordering, retention, prefetch, lookahead, placement, arbitration,
and eviction. Placement-disabled evictions use the qubit's original round-robin
bank. Arbitration-disabled joint search fixes operand transfer order. Thus this
ablation isolates transfer-order arbitration, not every possible route controller.
Interaction profiles run all four settings for reordering/retention,
prefetch/eviction, and placement/arbitration.

A structural deadlock has no legal action and no future event. It raises with
locations, locks, and the current choice; the batch runner saves a diagnostic.
Timeouts are separate from deadlocks and never enter completed-run tables.
