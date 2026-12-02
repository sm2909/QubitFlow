# Frozen study model and evidence boundaries

QubitFlow is a schedule/resource simulator. It does not simulate logical noise,
a decoder, or certify circuit fidelity at distance 15. Every reported schedule
must pass a separate replay implementation. A timeout or failed replay produces
a failure record, never a completed schedule.

## Source extraction

Primary authority: [LSQCA v1](https://arxiv.org/html/2412.20486v1), especially
Table I, Figures 4, 10–12, and Sections IV-C, V and VI-A. The three downloaded
figures in `docs/sources/` were inspected against primitive implementations.
`configs/model_parameters.json` is the machine-readable parameter/source ledger.

The frontend uses the installed sources of Qiskit 2.2.3 and MQT Bench 2.0.1.
Generator signatures, bit indexing, and decomposition behavior are tested. The
rotation synthesizer is [pygridsynth 2.0.0](https://github.com/quantum-programming/pygridsynth).
The frozen dependency resolution is `requirements.lock`.

## Geometry and allocation

All cells are explicit vertices in a nearest-neighbor 2D grid. Every transfer
has a connected path. The two CR registers occupy its top-right and bottom-right
cells. Point-SAM has a 3×2 CR. Line-SAM uses a two-column CR with the height of
its banks. Two banks attach on opposite sides; the four-bank Line-SAM extension
attaches two vertically stacked banks on each side of a taller CR. This extension
is a study geometry, not a reconstruction of a published four-bank layout.

Bank rectangles round up capacity; extra cells are charged and reported as actual
spare capacity. Point-SAM reserves one scan hole per bank; Line-SAM reserves one
whole scan row. Qubits begin round-robin across banks and row-major within a bank,
skipping scan cells. Sequential contiguous bank assignment is a separate profile.
There is no hidden capacity and no expanded register-file geometry.

A Point-SAM transfer explicitly slides states into holes and updates the scan
position. Repeated slides can realize the 5-/6-beat patterns of Figure 11; the
canonical planner uses graph searches for holes and target paths. It does not
claim to reproduce the authors' unpublished path tie-breaking or always select
the best two-hole macro. Line-SAM shifts every state in an adjacent row into the
scan row, then uses the empty scan path for a long move. Stores search actual
free cells; Point-SAM brings an empty location toward a port, whereas Line-SAM
aligns the scan with available storage rows. These are explicit deterministic
locality-store reconstructions, not claimed to be the original controller code.

Full three-beat H restores patch orientation. Orientation is tracked and replayed;
S/parity operations check the normalized frame. The V1 compiler does not expose
unrestored physical-H operations. CNOT uses two parity measurements and a zero-time
Pauli correction, with an allocated CR auxiliary ancilla. T/Tdg uses delivery,
MZZ, reaction delay, and the two-beat conditional phase correction. All outcomes
take the long correction branch. Preparations, reset, measurement, and Pauli-frame
updates cost zero and preserve wire/classical dependencies.

In-memory H/S use an adjacent auxiliary cell; line operations on different columns
can overlap when their cells do not conflict. Parity operations require an explicit
empty route to CR. An inaccessible Point-SAM parity operand is brought to a port
with recorded slides. All policies can use this planner; fixed resident baselines
choose to load both CNOT operands, while mixed-mode policies also exploit the
in-memory second operand. This execution-mode choice is therefore part of the
policy comparison and is exposed by joint alternatives.

## Reservation and concurrency contract

Primitive cells/routes have half-open interval reservations. Destinations, logical
states involved in a transaction, and a bank being moved are leased until the
transaction finishes. This prevents a plan from invalidating a committed scan
sequence. Other banks, disjoint in-memory gates, and available CR routes can work
concurrently. A transaction cannot be interrupted, and an accessing bank remains
leased through any compute instructions attached to its scan. This conservative
bank lease is an explicit study assumption: results are not evidence about a more
permissive controller that replans within a scan. Completions and zero-duration
closure occur before subsequent starts at the same timestamp.

Only application states occupy the two registers. The CNOT auxiliary patch, magic
injection patch, routes, and factory buffers are charged separately or are explicitly
identified shared CR cells. In-flight states leave their sources at primitive start
and arrive at completion; both source and destination remain reserved in between.

## Magic states

Each factory has two assigned buffers, produces one state every 15 beats, begins
empty, and first completes at beat 15. If both buffers are full it stops; consuming
a state restarts a full interval. Per-factory buffer ownership is an assumption
beyond the paper's aggregate `2F` capacity. Delivery has a one-beat empty-path
movement plus charged factory ports, shared delivery route, and injection patch.
Idealized supply refills immediately but retains the delivery path and finite
buffer identities. It is labeled `idealized_diagnostic` and excluded from physical
budget frontiers. Startup-full, reaction-delay, movement-duration, and factory-
footprint sensitivity profiles are available.

## Cost accounting

Each allocated logical cell costs `2*d*d` physical qubits, including padding,
at fixed illustrative `d=15`. This is a uniform area conversion assumption, not
an exact device layout. A factory costs 176 such cells (LSQCA III-B's resource
example), interpreted at the same distance as data; this interpretation is an
assumption because real distillation can use multiple code distances. A 220-cell
sensitivity profile is included. Buffer/port/route/injection cells are additional.

SAM ports already belong to SAM, and CR routes/ancilla/ports already belong to CR:
they are counted once. The reported factory-excluding density is application
qubits divided by SAM+CR cells, separately from total hardware including factories
and all magic infrastructure. Comparisons group identical configurations; the
frontier evaluates both architectures under the same total budget ceiling and
explicitly marks infeasible points.

## What has and has not been reproduced

Implemented: source-derived primitive timing, explicit movement/displacement,
shared layout/planner, a published-policy reconstruction, small circuit-semantic
checks, independent replay, corrupted traces, and new MQT study experiments.

Not claimed: reproducing LSQCA's numerical charts. Their QASMBench/SELECT inputs,
exact controller, and geometric choices are not supplied here. MQT GHZ is a
reverse-indexed chain; it must not be relabeled as the paper's GHZ benchmark.

The joint planner is a bounded prototype. It searches canonical legal access
plans; it does not enumerate every possible sliding-puzzle path. The exact command
reports a global optimum only when a valid schedule meets an admissible lower bound.
Any exhaustive-search certificate is labeled with its narrower canonical-action
scope, and a timeout remains an uncertified feasible upper bound.
