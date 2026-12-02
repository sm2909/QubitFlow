# Research reporting execution plan

Reports will not be finalized until the registered experiment matrix has been executed and independently validated. Prior partial batches are retained as pilot evidence, not pooled with a changed implementation.

1. Audit model, policy fidelity, provenance, and replay correctness.
2. Optimize execution without changing scheduling choices; verify trace equivalence.
3. Freeze source, dependencies, workloads, configurations, and all run identities before evaluation.
4. Execute all 45 pilot instances on both layouts with all baselines, then the full hardware and component sensitivity matrix and synthetic development cases.
5. Investigate failures and extend limits for timed-out feasible runs. Preserve every attempt. Do not count censored cases as successful schedules.
6. Gate catalogue expansion on the completed pilot. Record unsupported generators explicitly.
7. Generate a factual results document and a separate inference document. Link all values to immutable run records and include model limitations and scope of certification.
