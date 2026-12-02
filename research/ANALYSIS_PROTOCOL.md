# Analysis protocol for the two research reports

The primary response is execution time in code beats. The reports use one frozen execution-source cohort. Earlier implementation-validation cohorts are described separately and never pooled into a performance estimate. All completed rows must have independently validated schedules. No missing runtime is inferred, filled with a timeout limit, or replaced with another policy's runtime.

## Coverage and denominators

The pilot has 900 policy-layout-instance runs. The full V1 matrix has 8550 rows, including the pilot's 900 main-comparison identities. The development matrix has 952 rows. The initial extended catalogue enumerates 1860 generator-size-policy-layout requests; generator parameter errors and unsupported circuits require explicit investigation, not silent removal. Pilot and full main rows are the same logical runs, not independent observations. The coverage audit records both phase counts and unique completed identities.

A batch is complete only when every registered request has a resolved status. A numerical comparison is complete only when every policy needed for that comparison has a validated completed runtime. Timeout, unsupported input, infeasible hardware, software failure, and unrecorded request are distinct states. Final inference tables must state their denominators. A complete collection of attempted runs does not imply a complete numerical dataset.

## Paired comparisons

For each circuit, layout, and identical hardware configuration, report every policy's runtime and the baseline identity attaining the smallest completed non-joint runtime. A joint speedup is baseline time divided by joint time. Report values below one without filtering. If any applicable baseline has not completed, call the comparison provisional and exclude it from confirmatory aggregate claims. Show joint versus combined separately because both can select in-memory CNOT execution.

Aggregate ratios with geometric means. Do not average raw runtimes across circuit sizes as an overall performance score. Report family-level results alongside pooled results so the 30 graph instances do not silently dominate the 15 other pilot instances. A family-balanced geometric mean first aggregates within each of the six families, then aggregates those six values equally. All deterministic arithmetic, GHZ, parallel-adder and QFT instances are descriptive observations rather than repeated statistical trials.

For each graph size, pair seeds 0 through 9 across policies and layouts. Report all seed-level values, median, range, sample standard deviation, and a paired bootstrap interval on mean log speedup. Use 10000 resamples with a fixed analysis seed of 20261117, then exponentiate interval limits. The interval characterizes this generator and seed sample, not all quantum programs. Also show a sensitivity excluding seed 0, which appeared in implementation checks. Do not select a preferred size or seed after observing speedups.

## Components and interactions

Report ablated runtime divided by the full joint runtime for exactly matched instances/configurations. Preserve the implemented component meanings: placement-off fixes the eviction bank to its original bank; it does not freeze every cell choice. Arbitration-off disables alternative operand transfer ordering; it is not a complete removal of route contention. Prefetch-off removes speculative extra-qubit loads but retains demand scan preparation while waiting for magic states.

For each preregistered pair, show all four absolute runtimes. Extra savings in beats is T10 + T01 - T00 - T11. Positive values indicate more-than-additive savings on that runtime scale. Do not label this as a universal causal interaction: it is a controlled parameter interaction within this deterministic simulator, potentially affected by search truncation. Show regressions and zero interactions.

## Budgets and factory supply

Construct nondominated runtime/allocated-physical-qubit points separately for each workload. Under each common total budget ceiling, select the best feasible configuration for each architecture and retain infeasible entries. Exclude idealized supply from physical-budget frontiers. Factory-count curves use different allocated footprints and do not by themselves establish an improvement at a fixed budget. Memory density excluding factories and total physical hardware are distinct measures.

## Mechanisms and uncertainty

Use primitive traces and counts to explain representative gains, ties, and regressions, selected by a declared extremal rule rather than a favorable example alone. Connect any explanation to changed loads/stores, displaced-state movements, overlap or factory waits. Gate-wait sums overlap and are not elapsed-time components. Scheduler wall time was measured with concurrent workers and must not be presented as an isolated CPU microbenchmark.

Tiny certified optima are global only when a validated schedule meets an admissible lower bound. Certificates over canonical planner actions have a narrower domain; a general heuristic can legitimately be faster than that restricted-domain optimum. Do not use such a restricted optimum as a global lower bound.

## Document separation

The raw-results document contains scope, metric definitions, configurations, provenance, coverage/status tables, observed counts/runtimes, and numerical summaries. It contains no explanatory conclusions, recommendations, or novelty claims. Detailed machine-readable rows accompany the document so all reported values can be traced to run IDs.

The research-insights document distinguishes observations from interpretations and hypotheses. It explicitly limits conclusions to the reconstructed study model, records model assumptions, identifies comparisons with incomplete data, and does not claim numerical LSQCA reproduction. Joint gate ordering and residency alone are not a novelty claim; the relevant question is their coordination with state-dependent SAM movements and contested resources.

Describe near-factory-bound regimes with the ratio of the finite-supply lower bound to joint runtime. Use a fixed threshold of 0.95, separate Clifford-only cases, and report this post-outcome grouping descriptively. The main factory comparison includes all ten policies at each factory count.
