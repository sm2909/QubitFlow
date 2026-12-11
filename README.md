# QubitFlow

Research artifact for **Gate and Memory Scheduling for Scan-Access Fault-Tolerant Quantum Architectures**.

QubitFlow schedules logical gates and qubit transfers on explicit Point-SAM and
Line-SAM floorplans. It implements a reconstructed LSQCA baseline, a Combined
greedy scheduler, and bounded lookahead with greedy rollouts. An independent
validator replays logical operations and physical-resource reservations.

## Reproduce the results

Use CPython 3.14.7 on Linux or macOS. Run these commands from a checkout of this repository.

```sh
python3.14 -m venv .venv
make install
make paper-verify
make paper
make paper-smoke
```

`make paper` regenerates the paper tables and publication figures from the
archived observations. `make paper-smoke` runs and replays 12 simulation
cases, then compares deterministic measurements with the archive.

[Artifact evaluation guide](ARTIFACT.md) · [Tables and figures](results/paper/README.md) ·
[Dataset and benchmark inputs](data/README.md)

## What the artifact covers

| Result | Evidence |
| --- | --- |
| Combined reaches 1.471× geometric-mean execution speedup over reconstructed LSQCA on the eight matched two-bank Line-SAM workloads. The median scheduler time is 21.32 s versus 5.30 s. | [Table XV](results/paper/tables/table-15-tradeoff.csv) |
| Lookahead depth 3 reaches 1.485× on the same cohort, with a median scheduler time of 1,062.97 s. Across the 44 four-factory workload–configuration pairs, it times out on 17. | [Table XV](results/paper/tables/table-15-tradeoff.csv), [Figure 3](results/paper/figures/figure-03-execution-compilation.pdf) |
| On two-bank Line-SAM, Combined issues fewer loads and stores for Adder and Multiplier while increasing simulated runtime and displacement. | [Table I](results/paper/tables/table-01-motivation.csv) |

The archived matrix contains 2,160 outcomes, including timeouts, failed
replays, and unavailable inputs. The report uses 11 workloads across four
SAM configurations and three factory counts. The energy numbers model an
illustrative scenario using fixed power assumptions.

## Simulator and repository layout

```sh
.venv/bin/qubitflow run --case reuse --policy lsqca --layout point \
  --output artifacts/reuse.json
.venv/bin/qubitflow replay artifacts/reuse.json
make validate
```

| Path | Contents |
| --- | --- |
| [src/qubitflow](src/qubitflow) | Circuit frontend, floorplan, scheduling policies, event simulator, independent replay, and CLI |
| [research](research) | Coordination experiment runner and paper table and figure generators |
| [data](data) | Archived observations, original benchmark inputs, compiled circuits, provenance, and checksums |
| [results/paper](results/paper) | Generated tables, figure inputs, vector plots, PNG previews, and scheduler diagrams |
| [docs](docs) | [Architecture and timing model](docs/MODEL.md), [policy definitions](docs/SCHEDULING_POLICIES.md), and [general simulator experiments](docs/EXPERIMENTS.md) |
| [reports/lsqca-reproduction](reports/lsqca-reproduction) | Earlier comparisons with published LSQCA results, including remaining discrepancies |

For citation metadata, see [CITATION.cff](CITATION.cff). Third-party benchmark
attribution and license texts are linked in the [data guide](data/README.md).
