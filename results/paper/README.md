# Paper tables and figures

The table numbers match *Gate and Memory Scheduling for Scan-Access Fault-Tolerant
Quantum Architectures*. The tables use tidy CSV with one case, policy, or metric per
row. Run `make paper` from the repository root to regenerate the empirical
tables and PDF and PNG plots.

## Tables

| Report | File | Calculation or scope |
| --- | --- | --- |
| I | [Motivation](tables/table-01-motivation.csv) | Percentage change from LSQCA to Combined on two-bank Line-SAM, four factories |
| II–VI | [State](tables/table-02-scheduling-state.csv), [Decisions](tables/table-03-decisions.csv), [Search bounds](tables/table-04-lookahead.csv), [Baseline](tables/table-05-lsqca-baseline.csv), [Policies](tables/table-06-policies.csv) | Scheduler definitions and study configuration |
| VII–IX | [Architecture](tables/table-07-architecture.csv), [Parameters](tables/table-08-parameters.csv), [Workloads](tables/table-09-workloads.csv) | Study configuration and benchmark inventory |
| X | [Factory count](tables/table-10-factory-count.csv) | LSQCA execution beats divided by Combined execution beats, for workloads with T or T† |
| XI | [Execution speedup](tables/table-11-execution-speedup.csv) | The same ratio at four factories for all 11 workloads |
| XII | [Ablations](tables/table-12-ablation.csv), [Matched pairs](tables/ablation-pairs.csv) | Geometric mean of ablated/Combined runtime, converted to percentage overhead |
| XIII–XIV | [Reordering](tables/table-13-reordering.csv), [Displacement](tables/table-14-displacement.csv) | Transfer counts, displacement, and execution speedup for arithmetic workloads at four factories |
| XV | [Execution–compilation trade-off](tables/table-15-tradeoff.csv), [Cohort](tables/table-15-cohort.csv) | Eight workloads completed by all six policies on two-bank Line-SAM with four factories |
| XVI–XVII | [Energy assumptions](tables/table-16-energy-parameters.csv), [Energy estimate](tables/table-17-energy.csv) | Estimated quantum and classical energy summed over the Table XV cohort |
| Coverage | [Run outcomes](tables/run-coverage.csv) | Counts for the input archive and paper subset by status |

Tables II–VI describe the scheduler and policy definitions. See the
[policy documentation](../../docs/SCHEDULING_POLICIES.md) and
[simulator model](../../docs/MODEL.md).

A speedup above 1 favors the evaluated policy. An ablation overhead above 0
means disabling the component increased execution time. Only matched,
replay-validated runs on the same compiled circuit contribute to ratios.
Unavailable estimates remain blank, and the tables retain status or pair
counts. The energy table computes quantum joules as code beats × 16.5 μs ×
25 kW, and classical joules as scheduler wall seconds × 225 W. The powers
are assumptions in the draft's illustrative model.

The archive clarifies two values in the draft. Table VIII gives a
six-cell computation region. That footprint applies to Point-SAM, while
the Line-SAM geometry uses two columns and the height of its banks.
Table XVII lists **1,592.20 kJ** for total depth-2 energy. Summing the two
unrounded components from the archive and then rounding gives **1,592.19 kJ**.

## Figures

| Report | Files | Source |
| --- | --- | --- |
| Figure 1 | [Combined scheduler](diagrams/figure-01-combined-scheduler.png) | Supplied workflow diagram |
| Figure 2 | [Lookahead scheduler](diagrams/figure-02-lookahead-scheduler.png) | Supplied example with illustrative search bounds |
| Figure 3 | [PDF](figures/figure-03-execution-compilation.pdf), [PNG](figures/figure-03-execution-compilation.png), [Plot data](tables/figure-03-data.csv), [Cohort](tables/figure-03-cohort.csv) | 27 workload–configuration pairs completed by all six policies. The timeout denominator includes all 44 planned pairs. The dashed line connects nondominated observations. |
| Figure 4 | [LSQCA Figure 11](https://arxiv.org/html/2412.20486v1) | Original Point-SAM and Line-SAM load diagrams |
| Supplement | [Factory sensitivity PDF](figures/factory-sensitivity.pdf), [PNG](figures/factory-sensitivity.png) | Table X comparisons. Missing series reflect unavailable validated pairs. |
