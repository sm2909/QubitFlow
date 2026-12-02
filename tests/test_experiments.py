import csv
import json
from pathlib import Path
import pytest
from qubitflow import experiments
from qubitflow.report import report
from qubitflow.model import ModelError


def test_runner_artifacts_resume_and_report(tmp_path,monkeypatch):
    monkeypatch.setattr(experiments,'specs',lambda suite:[{'family':'synthetic','case':'reuse'}])
    rows=experiments.run_suite(tmp_path,policies=['combined','joint'],layouts=['point'],options={'depth':1,'candidate_limit':4})
    assert len(rows)==2 and all(r['status']=='completed' for r in rows)
    assert (tmp_path/'source.zip').exists()
    result=report(tmp_path)
    assert result['completed']==2
    assert (tmp_path/'figures'/'policy_speedup.png').exists()
    again=experiments.run_suite(tmp_path,policies=['combined','joint'],layouts=['point'],options={'depth':1,'candidate_limit':4})
    assert [r['run_id'] for r in rows]==[r['run_id'] for r in again]
    assert (tmp_path/'model_parameters.json').exists()


def test_infeasible_is_not_a_schedule(tmp_path,monkeypatch):
    monkeypatch.setattr(experiments,'specs',lambda suite:[{'family':'synthetic','case':'reuse'}])
    rows=experiments.run_suite(tmp_path,policies=['combined'],layouts=['point'],budget=10)
    assert rows[0]['status']=='infeasible'
    assert not list((tmp_path/'schedules').glob('*.json'))


def test_catalogue_gate(tmp_path):
    with pytest.raises(ModelError,match='validated-pilot'):
        experiments.run_suite(tmp_path,suite='catalogue')


def test_timeout_has_no_schedule(tmp_path,monkeypatch):
    monkeypatch.setattr(experiments,'specs',lambda suite:[{'family':'synthetic','case':'reuse'}])
    rows=experiments.run_suite(tmp_path,policies=['joint'],layouts=['point'],timeout=.00001)
    assert rows[0]['status']=='timeout'
    assert not list((tmp_path/'schedules').glob('*.json'))


def test_changed_source_cannot_overwrite_cohort(tmp_path,monkeypatch):
    monkeypatch.setattr(experiments,'specs',lambda suite:[{'family':'synthetic','case':'reuse'}])
    experiments.run_suite(tmp_path,policies=['combined'],layouts=['point'])
    before=(tmp_path/'manifest.json').read_bytes()
    monkeypatch.setattr(experiments,'source_digest',lambda:'different-source')
    with pytest.raises(ModelError,match='new output directory'):
        experiments.run_suite(tmp_path,policies=['combined'],layouts=['point'])
    assert (tmp_path/'manifest.json').read_bytes()==before


def test_interrupted_resume_preserves_unvisited_rows(tmp_path,monkeypatch):
    monkeypatch.setattr(experiments,'specs',lambda suite:[{'family':'synthetic','case':'reuse'}])
    policies=['combined','demand_lru','demand_fnu']
    rows=experiments.run_suite(tmp_path,policies=policies,layouts=['point'])
    for row in rows:(tmp_path/row['schedule']).unlink()
    original=experiments.Simulator.run
    def interrupted(self,*args,**kwargs):
        if self.policy.name=='demand_lru':raise KeyboardInterrupt('deliberate interruption')
        return original(self,*args,**kwargs)
    monkeypatch.setattr(experiments.Simulator,'run',interrupted)
    with pytest.raises(KeyboardInterrupt):
        experiments.run_suite(tmp_path,policies=policies,layouts=['point'])
    saved=list(csv.DictReader((tmp_path/'metrics.csv').open()))
    assert {r['run_id'] for r in saved}=={r['run_id'] for r in rows}
    assert len((tmp_path/'attempts.jsonl').read_text().splitlines())==4
