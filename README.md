# QubitFlow

**QubitFlow** is a joint gate-and-memory scheduler for fault-tolerant quantum computers using Scan-Access Memory (SAM) architectures.

Read the full technical report in **[QubitFlow_Report.pdf](QubitFlow_Report.pdf)** (*Gate and Memory Scheduling for Scan-Access Fault-Tolerant Quantum Architectures*).

---

## Overview

Load/store fault-tolerant architectures like LSQCA trade memory-access speed for near-100% storage density by splitting a surface-code processor into a small **Computation Region (CR)** and a densely packed **Scan-Access Memory (SAM)** (either Point-SAM or Line-SAM).

Scheduling for SAM is fundamentally different from classical register spilling:
* **Location-dependent latency:** The cost to fetch a logical qubit depends on where it currently sits in memory.
* **State displacement:** Moving a target qubit out of dense memory shifts neighboring logical qubits, altering future access costs across the rest of the circuit.

QubitFlow models lattice surgery, logical-patch movement, auxiliary routing space, and magic-state factory (MSF) constraints in code beats, allowing you to benchmark scheduling policies across Point-SAM and Line-SAM floorplans and verify every run with an independent replay validator.

## Schedulers Implemented

* **Reconstructed LSQCA Baseline:** Immediate store-back with locality-aware stores and in-memory execution.
* **Combined Greedy Heuristic:** Jointly coordinates six interdependent decisions—gate reordering, register residency, memory placement, transfer arbitration, prefetching, and execution-mode selection.
* **Bounded Lookahead Search:** Formulates joint SAM scheduling as a dynamic programming problem and approximates it via beam search (depths 1–3) evaluated with greedy rollouts.

## Key Findings

Evaluated across 11 benchmarks (from LSQCA and MQT Bench) over Point-SAM and Line-SAM configurations:

* **Fewer transfers can slow execution down:** Minimizing loads and stores can backfire in SAM. On two-bank Line-SAM (4 MSFs), `Combined` reduces loads and stores on Adder (−12.1%) and Multiplier (−31.0%) but increases runtime (+6.8% and +4.0%) due to a massive jump in displaced logical states (+411.8% and +635.4%).
* **Combined outperforms Lookahead in practice:** On the eight matched two-bank Line-SAM workloads (4 MSFs), `Combined` achieves a **1.471×** geometric-mean speedup over reconstructed LSQCA (21.32 s vs. 5.30 s median compile time). `Lookahead` (depth 3) raises speedup only slightly to **1.485×** while pushing median compile time to **1,062.97 s** and timing out on 17 of 44 four-factory instances.
* **Energy trade-off:** Under an illustrative hardware model (25 kW quantum system, 225 W host CPU), `Combined` achieves the lowest total energy (**238.74 kJ** vs. **298.21 kJ** for LSQCA), while `Lookahead`'s compilation overhead drives total energy up to **2,043.50 kJ**.
* **Open problem:** Neither classical spilling heuristics nor bounded lookahead handle SAM's displacement dynamics well, leaving fast, displacement-aware scheduling as an open problem.

## Quick Start

Requires **CPython 3.14.7** on Linux or macOS.

### Installation

```sh
python3.14 -m venv .venv
make install

```

### Running a Simulation and Replay

Run a scheduling policy on a workload, then independently replay the output trace to verify logical operations and physical-resource reservations:

```sh
.venv/bin/qubitflow run --case reuse --policy lsqca --layout point \
  --output artifacts/reuse.json
.venv/bin/qubitflow replay artifacts/reuse.json
make validate

```

## Repository Layout

| Path | Contents |
| --- | --- |
| [src/qubitflow](src/qubitflow) | Circuit frontend, floorplan, scheduling policies, event simulator, independent replay, and CLI |
| [docs](docs) | [Architecture and timing model](docs/MODEL.md), [policy definitions](docs/SCHEDULING_POLICIES.md), and [general simulator experiments](docs/EXPERIMENTS.md) |
| [research](research) | Experiment runner and report table/figure generators |
| [data](data) | Archived observations, benchmark inputs, compiled circuits, provenance, and checksums |
| [results/paper](results/paper) | Generated tables, figure inputs, vector plots, PNG previews, and scheduler diagrams |
| [reports/lsqca-reproduction](reports/lsqca-reproduction) | Earlier comparisons with published LSQCA results, including remaining discrepancies |

## Reproducing Report Results

To regenerate the tables and figures from [QubitFlow_Report.pdf](QubitFlow_Report.pdf) and run deterministic smoke tests against the archived data:

```sh
make paper-verify
make paper
make paper-smoke

```

* `make paper` regenerates all report tables and figures from the archived observations (2,160 outcomes across 11 workloads, four SAM configurations, and three factory counts, including timeouts, failed replays, and unavailable inputs).
* `make paper-smoke` runs and replays 12 simulation cases and compares deterministic measurements against the archive.

For full evaluation details and raw evidence, see the [Artifact Evaluation Guide](ARTIFACT.md), [Tables and Figures Index](results/paper/README.md), and [Dataset Guide](data/README.md) (key evidence: [Table I](results/paper/tables/table-01-motivation.csv), [Table XV](results/paper/tables/table-15-tradeoff.csv), and [Figure 3](results/paper/figures/figure-03-execution-compilation.pdf)).

## Citation & Licensing

For citation metadata, see [CITATION.cff](CITATION.cff). Third-party benchmark attributions and license texts are listed in [data/README.md](data/README.md).