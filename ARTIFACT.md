# Artifact evaluation

The artifact supports two checks. The results workflow recalculates the paper's
empirical outputs from archived observations. The simulation workflow rebuilds
selected schedules and checks them by independent replay.

## Environment

The released artifact uses CPython 3.14.7 and [requirements.lock](requirements.lock).
Run the commands from the repository root on Linux or macOS. The experiment
runner uses POSIX process locks and wall-time alarms. The historical experiments
ran on Linux x86-64 with an Intel Core i9-13900 and approximately 62.5 GiB of
RAM. The archive records the software versions, the original launch parameters,
and a subsequent parallel relaunch.

```sh
python3.14 -m venv .venv
make install
```

## Evaluate from the archive

```sh
make paper-verify
make paper
git diff --exit-code -- results/paper/tables
```

This checks data hashes and matrix coverage, then rebuilds the CSVs and the
generated PDF and PNG figures. The table check should produce an empty diff.
Fonts and renderers can affect figure bytes across platforms. See the
[table and figure index](results/paper/README.md) for the report mapping,
cohorts, and formulas.

## Rerun and replay schedules

```sh
make paper-smoke
```

The smoke test runs both synthetic circuits with LSQCA, Combined, lookahead
depths 1–3, and the exact solver on two-bank Line-SAM with four factories.
It compares completion status, circuit hash, execution beats, loads, stores,
and displaced states with the archived rows. The next command independently replays a generated trace.

```sh
.venv/bin/qubitflow replay \
  artifacts/paper-smoke/schedules/synthetic_reuse-line2-f4-combined.json.gz
```

A small check on the paper workloads exercises both input families and the
reordering ablation.

```sh
.venv/bin/python research/run_coordination_study.py artifacts/paper-slice \
  --run-id bv_n280-line1-f4-lsqca \
  --run-id adder_n433-line2-f4-combined_no_reordering \
  --run-id graphstate-line2-f4-combined \
  --save-schedules
.venv/bin/python research/paper_results.py \
  --compare-rerun artifacts/paper-slice/raw-experimental-data.jsonl
```

Pass `--compile-inputs` with a fresh output directory to regenerate inputs
instead of using the released compiled circuits. Original QASM is used in
source order for the six available LSQCA workloads. The five MQT Bench
workloads are generated with the pinned frontend and recorded seeds and
parameters. The default rerun reads the released compiled inputs directly.

## Rerun the paper matrix

```sh
.venv/bin/python research/run_coordination_study.py artifacts/paper-full \
  --suite paper --workers 4 --large-workers 1 --scratch /tmp
.venv/bin/python research/paper_results.py \
  --runs artifacts/paper-full/raw-experimental-data.jsonl \
  --output artifacts/paper-full/analysis
```

The paper suite schedules 1,452 runs covering 11 workloads, 12 hardware
configurations per workload, and 11 policy arms. A case has a 3,600-second
scheduler deadline, or 21,600 seconds for Multiplier and Square root. Circuit
loading, replay, and optional trace writing can add time. The full campaign
can take days depending on CPU speed, contention and worker count. Run fewer
large workers if memory is limited. Large runs use disk-backed scratch storage
during scheduling and replay. Saving all traces can take about 50 GB based on
the historical campaign. Replay runs whether or not traces are retained.

Rerun the same command to resume an interrupted campaign. The output directory
retains completed case records, including terminal failures and timeouts. Use a
fresh directory to change the subset, timeout, software or input options, or to
retry finished cases. `--suite archive` also records the synthetic cases,
SELECT placeholders, and four-bank Line-SAM attempts in the historical matrix.

## Interpret the comparisons

A completed run passed independent replay. The artifact compares deterministic
simulated measures for completed reruns. Scheduler wall time and which runs hit
the deadline can vary across machines and affect the matched cohort. Historical
timing and energy tables use the archived wall times.

The LSQCA comparator reconstructs the policy and floorplan described in the
LSQCA paper. Earlier comparisons in this repository document discrepancies
against published LSQCA timings. The SELECT gate stream was unavailable. All
46 failed replays in this archive were in four-bank Line-SAM, which is outside
the paper's comparisons. The simulator models scheduling and resource
reservation at the logical-operation level.
