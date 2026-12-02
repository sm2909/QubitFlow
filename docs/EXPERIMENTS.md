# Reproducible execution

Use `make validate`, then `make smoke`, then `make pilot`, then `make full`.
The pilot manifest has 45 instances: the specified three sizes for each arithmetic,
parallel-adder, QFT, and GHZ family, plus 30 degree-three graph states (three sizes,
ten seeds). `pilot-small` is a six-instance integration subset, not the full pilot.

`development` uses only synthetic traces and includes factory counts 1/2/4,
component/interaction ablations, storage pressure, timing/startup/placement
sensitivities, and a larger search. `full` applies those profiles to the entire pilot
manifest and adds bank-count sweeps. Expanded CR and hybrid floorplans are rejected.
The full run can take days on a workstation; use its saved statuses, resume support, and per-run
wall deadline. Defaults are not tuned to final graph seeds. Freeze source and
options before treating a run as final evaluation.

Each output contains:

- `manifest.json`: source hash, suite, instances, hardware and policy settings.
- `requirements.lock` and `model_parameters.json`: dependency and model provenance.
- `circuits/*.json` plus QASM: compiled circuit, exact generators/parameters,
  seed, source/compiled hashes, versions, and synthesis allowance.
- `schedules/*.json.gz` (gzip-compressed JSON): only successful replay-validated complete schedules,
  including every primitive, reservation, state displacement and classical token.
- `failures/*.json`: incomplete-run state diagnostics, never usable as schedules.
- `metrics.csv`: statuses, physical accounting, runtime, counts, waits and occupancy.
- `policy_comparison.csv`, `matched_budget_frontier.csv`, `ablations.csv`,
  `interaction_effects.csv`, `seed_variability.csv`, `REPORT.md`, and PNG/PDF figures.

Resume only accepts matching source/config/circuit/option hashes and replays the
saved schedule before reusing it. Compilation is cached once per output directory;
change the output directory after modifying frontend code or dependency locks.

Waits accumulate only for ready, undispatched gates during event advances: magic
wait if T supply is empty; otherwise contention wait if a relevant state/bank is
leased; otherwise memory/dispatch wait. This last category includes fixed-order
and policy delay, not just physical movement. Gate waits overlap and are not elapsed
runtime components. Occupancy counts arrived states (register destinations reserved
for in-flight states are separate reservations). Useful prefetch means a prefetched
state was used before eviction; unused includes evicted and still-unused final states.

The report compares joint scheduling with the fastest completed baseline on the
same instance/hardware. Missing/time-out baselines make this comparison provisional.
It reports regressions, does not manufacture confidence intervals from repeated
deterministic runs, and uses paired graph seeds. Idealized supply is excluded from
physical-budget frontiers. Factory curves compare distinct charged footprints,
while matched-budget tables enforce the same ceiling across architectures.

CNOT's two parity beats and all logical gate costs yield a dependency lower bound.
Finite supply contributes `ceil(max(0,T-initial)/F)*period`, followed by the
last state's delivery, parity, reaction, and correction. These bounds ignore SAM
access and can be loose. The maximum is admissible. A conventional layout is not used as an optimality
bound. `qubitflow exact` never reports a global optimum merely because search timed
out or found a good schedule.

After a completed, replay-validated application pilot, use
`qubitflow experiments --suite catalogue --validated-pilot artifacts/pilot --output artifacts/catalogue`.
This enumerates every generator in the pinned MQT catalogue at several requested
sizes. Unsupported parameters, generators, or dynamic instructions are recorded
as compilation failures; circuits are never silently skipped or replaced. This
extension is deliberately gated on pilot completion and is not part of the first run.

Each new run also saves `source.zip` containing the exact package source bytes.
The simulation/replay deadline excludes output-file serialization.
Compiled caches have frontend/generator signatures and are invalidated automatically
when either changes.

The paper execution driver is `research/run_study.py`. It freezes the package hash,
registers all phase inputs, and runs isolated workers. Catalogue sizes respect
generator constraints: half adders use 3/7/15, VBE adders 4/7/16, HRS multipliers
9/13/21 and Shor 18/42/58. Other catalogue generators use 4/8/16 requested qubits.
Actual generated width is recorded because not every upstream generator returns
the requested width. Parameterized inputs use the pinned MQT parameter-binding
procedure: NumPy default_rng(10), uniform values on [0, 2*pi), in Qiskit parameter
order. Exact bindings and generator defaults are retained in circuit metadata.

Run attempts are appended to `attempts.jsonl`. Checkpoints retain unvisited rows
when a resumed process is interrupted; changing package source requires a new
output directory. Candidate wall timeouts propagate to the whole run, rather
than silently dropping alternatives. Pure geometry plans are cached using full
placement, scan and orientation state; cache results are copied before use.

`research/analyze_study.py` creates auditable tables with explicit incomplete-pair
flags. `--final` rejects an incomplete matrix. `research/verify_release.py` separately
replays every saved schedule, verifies source archives, and cross-checks all
scalar metrics and run identities before document release.

`research/launch_study.py` starts the application matrix and independent
synthetic batches against the same frozen package. The output checkpoint records
the active source, coverage, and errors. The local reporting stage starts after
the experiment process exits and checks the complete registry before reading any
results into a report. It reruns the full replay, verifies CSV values and hashes,
and renders both Word documents for visual review.

The Shor catalogue batches record a separate outer-run ceiling of 10^12 code
beats and retain the same wall deadline and lookahead limits. This avoids the
generic 10^7-beat ceiling, which is lower than the one-factory supply bound even
for the smallest Shor input. Its compilation preflight records this bound
without treating it as a scheduled runtime.
