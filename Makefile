PYTHON ?= .venv/bin/python
export PYTHONPATH := src
export MPLCONFIGDIR := /tmp/qubitflow-matplotlib

.PHONY: install validate smoke pilot full report
install:
	$(PYTHON) -m pip install -r requirements.lock
	$(PYTHON) -m pip install --no-build-isolation -e .
validate:
	$(PYTHON) -m qubitflow validate
smoke:
	$(PYTHON) -m qubitflow experiments --suite smoke --output artifacts/smoke
pilot:
	$(PYTHON) -m qubitflow experiments --suite pilot --output artifacts/pilot
full:
	$(PYTHON) -m qubitflow validate
	$(PYTHON) -m qubitflow experiments --suite full --output artifacts/full
report:
	$(PYTHON) -m qubitflow report artifacts/pilot

WORKSPACE_DOC_PY ?= $(HOME)/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/bin/python3

.PHONY: research-certificates research-proofs research-documents
research-certificates:
	$(PYTHON) research/run_certificates.py
research-proofs:
	$(PYTHON) research/analyze_study.py --final
	$(PYTHON) research/verify_release.py
	$(PYTHON) research/plot_study.py
research-documents: research-proofs
	$(WORKSPACE_DOC_PY) research/build_raw_report.py
	$(WORKSPACE_DOC_PY) research/build_insights_report.py

.PHONY: paper paper-verify paper-smoke
paper:
	$(PYTHON) research/paper_results.py
paper-verify:
	$(PYTHON) research/paper_results.py --verify-archive
paper-smoke:
	$(PYTHON) research/run_coordination_study.py artifacts/paper-smoke --suite smoke --workers 2 --save-schedules
	$(PYTHON) research/paper_results.py --compare-rerun artifacts/paper-smoke/raw-experimental-data.jsonl
