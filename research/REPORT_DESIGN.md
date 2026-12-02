# Report design and release gates

Two Word documents are planned. No final document is generated until the registered data collection and validation gates are resolved.

## Raw results

Title: QubitFlow Experimental Results

Opening scope statement contains no research conclusions. Include a run-coverage table, status definitions, frozen source and dependency identifiers, generator parameters and benchmark hashes, hardware and timing definitions, and factual result tables. Organize the main policy matrix by workload family, then by size and seed. Present absolute code-beat runtimes first, with matched hardware counts; movement/wait/occupancy measures follow. Include factory, capacity, bank-count, timing, startup, component and interaction tables. Tiny-case certificates state their domain exactly. Attach the complete per-run CSV and a run-ID-to-schedule index as machine-readable supplements, without treating those rows as independent replications.

Each table states the number of eligible paired runs and identifies absent or unresolved values. Blank data fields do not mean zero. Summary ratios and descriptive statistics are permitted, but the raw document has no explanatory mechanism claims, recommendations, novelty assertions, or concluding interpretation.

## Research insights

Title: QubitFlow Research Findings and Interpretation

Use the same frozen dataset and run identifiers. Distinguish observed results, supported interpretations, and hypotheses that need further testing. Cover comparisons against the strongest applicable baseline and the combined heuristic, component interactions, factory-limited cases, physical-budget frontiers, regressions, schedule mechanisms, search truncation, and sensitivity. Include conditional conclusions and threats to validity. No comparison with a published chart is described as reproduced without matching inputs and parameters.

## Design

Both documents use Letter portrait pages, black titles/headings, restrained typography, repeated table headers, explicit light-gray borders and adequate cell padding. Tables must not force dense narrative into narrow cells. Use numbered figures and cross-referenced run IDs. The raw report may be substantially longer than the interpretation report. Full per-run metric precision remains available in CSV; rounding in prose and display tables is declared.

Create with the bundled document runtime, render with the packaged render_docx.py helper, inspect every rendered page, and fix layout defects before delivery. Page images are QA artifacts rather than deliverables. Do not label a partially executed dataset as complete merely to issue the documents sooner.

## Build and verification

`make research-documents` checks the registered row keys and source cohort,
regenerates the analysis tables, replays every archived schedule and certificate,
creates the scientific figures, and writes both Word documents. The Word builders
check that analysis and replay coverage agree and verify the table checksums before
reading them. Render both documents with the bundled `render_docx.py` and review
all pages before delivering. The local fixture used to test repeating table headers
is separate from the research archive.
