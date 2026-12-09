"""Summary projection, caller-owned transactions and versioned specification caches."""
import json
import os
from pathlib import Path
import sqlite3

import pytest

from backend.classifier_agent import submissions, verification
from backend.classifier_agent.specification_cache import load_json


def test_transaction_helpers_do_not_create_or_commit_schema():
    with sqlite3.connect(':memory:') as connection:
        with pytest.raises(KeyError):
            submissions.get_in_transaction(connection, 'missing')
        assert connection.execute('SELECT name FROM sqlite_master').fetchall() == []
        assert not connection.in_transaction
        connection.execute(submissions.SCHEMA)
        connection.execute('INSERT INTO submissions VALUES (?, ?)', ('one', '{"status":"pending"}'))
        connection.commit()
        connection.execute('BEGIN IMMEDIATE')
        submissions.update_in_transaction(connection, 'one', lambda row: row.update(status='approved'))
        assert connection.in_transaction
        assert submissions.get_in_transaction(connection, 'one')['status'] == 'approved'
        connection.rollback()
        assert submissions.get_in_transaction(connection, 'one')['status'] == 'pending'


def test_summary_projects_only_observed_list_values(monkeypatch):
    row = {
        'id': 'one', 'status': 'pending', 'filename': 'sample.pdf',
        'extraction': {'fields': {
            'document_title': {'status': 'observed', 'value': '재직증명서', 'evidence': [{'bbox': [1, 2, 3, 4]}]},
            'issued_on': {'status': 'invalid', 'value': '2026-02-01'},
            'document_number': {'status': 'observed', 'value': '2026-001'},
            'job_title': {'status': 'observed', 'value': '교사'},
        }, 'pdf': {'pages': [{'text': 'large PDF body'}]}, 'model_responses': ['large model body']},
        'verification': {'checks': ['large verification body']}, 'context': {'private': 'value'},
    }
    submissions.save(row)
    submissions.save({**row, 'id': 'archived', 'archived': True})
    monkeypatch.setattr(submissions, 'list_all', lambda: pytest.fail('Summary must not load full payloads'))
    [summary] = submissions.list_summaries()
    assert summary['id'] == 'one'
    assert summary['document_title'] == '재직증명서'
    assert summary['issued_on'] is None
    assert summary['document_number'] == '2026-001'
    assert summary['occupation'] == '교사'
    assert summary['analysis_state'] == 'completed'
    assert summary['review_revision'] == 0
    assert not {'extraction', 'verification', 'context', 'model_responses', 'pdf'} & summary.keys()
    assert not any(word in json.dumps(summary) for word in ('bbox', 'large', 'private'))
    submissions.update('one', lambda item: item['extraction']['fields']['job_title'].update(status='conflicting'))
    assert submissions.list_summaries()[0]['occupation'] is None


def test_analysis_queries_project_state_without_parsing_document_payloads(monkeypatch):
    submissions.save({'id': 'queued', 'analysis_state': 'queued', 'analysis_run': 'one',
                      'extraction': {'pdf': {'pages': [{'text': 'large document'}]}}})
    submissions.save({'id': 'analyzing', 'analysis_state': 'analyzing', 'analysis_run': 'two'})
    submissions.save({'id': 'finished'})
    submissions.save({'id': 'archived', 'archived': True, 'analysis_state': 'queued'})
    monkeypatch.setattr(submissions.json, 'loads', lambda value: pytest.fail('State queries must not deserialize documents'))
    assert submissions.analysis_state('queued') == ('queued', 'one')
    assert submissions.analysis_state('finished') == ('completed', None)
    assert submissions.unfinished_ids() == ['archived', 'analyzing', 'queued']
    with pytest.raises(KeyError):
        submissions.analysis_state('missing')


def test_json_cache_refreshes_on_file_change_and_never_shares_mutable_values(tmp_path, monkeypatch):
    path = tmp_path/'rules.json'
    path.write_text('{"version":1,"rules":[{"label":"first"}]}', encoding='utf-8')
    original = Path.read_text
    reads = []
    def read(self, *args, **kwargs):
        reads.append(self)
        return original(self, *args, **kwargs)
    monkeypatch.setattr(Path, 'read_text', read)
    first = load_json(path)
    first['rules'][0]['label'] = 'mutated'
    assert load_json(path)['rules'][0]['label'] == 'first'
    assert len(reads) == 1
    modified = path.stat().st_mtime_ns
    path.write_text('{"version":2,"rules":[{"label":"other"}]}', encoding='utf-8')
    os.utime(path, ns=(modified+1_000_000, modified+1_000_000))
    assert load_json(path)['version'] == 2
    assert len(reads) == 2
    monkeypatch.setattr(verification, 'RULES', path)
    assert verification.rules_catalog()['version'] == 2
    assert len(reads) == 2
