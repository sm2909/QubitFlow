# QubitFlow

QubitFlow simulates gate scheduling, qubit residency, storage placement, and
transfers on explicit Point-SAM and Line-SAM layouts. An independent validator
replays completed SAM schedules and checks their operations and resource use.

## Run locally

```sh
python3.14 -m venv .venv
make install
make validate
PYTHONPATH=src .venv/bin/python -m qubitflow run --case reuse --policy lsqca --layout point
```

See [the model](docs/MODEL.md) and [experiment settings](docs/EXPERIMENTS.md)
for the scheduler, timing assumptions, input compilation, and CLI options.

## Results

- [Initial LSQCA comparison](reports/lsqca-reproduction/comparison.csv)
- [Comparison after the simulator repairs](reports/lsqca-reproduction/repair-comparison.csv)

The reproduction comparisons evaluate the timing and memory-density differences
against the paper. The repaired simulator still has timing discrepancies and
has not reproduced the full published evaluation.
