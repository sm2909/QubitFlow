# Study data and circuit inputs

## Archived observations

[raw/runs.csv](raw/runs.csv) contains one row per planned run. It is the supplied
CSV with the original experiment-directory prefix replaced in 46 traceback fields.
The row IDs, statuses and execution runtimes agree with the server JSONL.
[raw/matrix.json](raw/matrix.json) preserves the historical plan and the policy
options with the host name removed. [raw/provenance.json](raw/provenance.json)
records source and released file hashes and the historical environment. The
historical simulator digest also included two AppleDouble files from transfer.
The Python-source-only digest matches the simulator in this checkout.

| Field | Meaning |
| --- | --- |
| `run_id` | Workload, layout and bank count, factory count, and policy arm |
| `status` | `completed`, `timeout`, `failed` (independent replay rejected the schedule), or `input_unavailable` (SELECT) |
| `config.*`, `policy_options.*` | Requested simulator architecture and policy settings |
| `circuit_hash` | Digest of the simulator's compiled circuit and metadata |
| `metrics.runtime_beats` | Simulated makespan in code beats |
| `metrics.scheduler_wall_seconds` | Scheduler wall time. The report calls this compilation time. |
| `total_wall_seconds`, `total_cpu_seconds` | End-to-end host wall and CPU time, including replay when reached |
| `metrics.loads`, `metrics.stores` | Transfers counted by the simulator |
| `metrics.displaced_states` | State movements counted in line shifts and slides |
| `validation.*` | Independent replay status and operation counts |
| `partial_beats`, `gates_completed` | Progress at a timeout or failed run |
| `schedule` | Relative path of the trace in the historical run directory |

The 2,160 archive rows include 1,687 replay-validated completions, 262 timeouts,
46 failed replays, and 165 SELECT placeholders. The paper reports on 1,452
rows after excluding SELECT, the synthetic fixtures, and four-bank Line-SAM.
Blank measurement cells record unavailable values. Historical trace paths are
preserved as provenance. Use the simulation runner to generate fresh traces for
the selected runs.

## Benchmark inputs

[circuits/](circuits/) contains the compressed simulator-ready circuit DAGs,
per-circuit metadata, and available QASM files. They include six QASMBench
workloads used by the LSQCA evaluation, five generated MQT Bench workloads,
and two synthetic fixtures. The metadata records compilation details and
gate counts. [SHA256SUMS](SHA256SUMS) covers the released inputs and the raw
archive files. Run `make paper-verify` from the repository root to verify them.

- The six LSQCA QASM inputs are byte-for-byte identical to the corresponding
  `large/<workload>/<workload>.qasm` paths at QASMBench commit
  `357b942396d5c2b7cbc1c229c585a6ef5ccaebac`. The upstream license applies to
  those files and their derived circuit encodings.
  [QASMBench source](https://github.com/pnnl/QASMBench/tree/357b942396d5c2b7cbc1c229c585a6ef5ccaebac/large) ·
  [Retained license](../licenses/QASMBench.txt)
- The compiled `*.clifford-t.qasm` files and their derived circuit DAGs
  use the MQT Bench 2.0.1 generators. Their metadata includes generator
  arguments, parameter bindings, and frontend versions.
  [MQT Bench source](https://github.com/munich-quantum-toolkit/bench/tree/v2.0.1) ·
  [Retained license](../licenses/MQT-Bench.txt)
