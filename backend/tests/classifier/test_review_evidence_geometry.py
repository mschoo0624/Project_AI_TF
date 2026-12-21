"""Stored review geometry is refreshed in responses without re-verification or writes."""
from copy import deepcopy
import json
from pathlib import Path
import shutil

from fastapi import FastAPI
from fastapi.testclient import TestClient
import fitz
import pdfplumber
import pytest

from backend.classifier_agent import API as api


def proof(source='shared', box=None):
    return {'document_id': 'synthetic-document', 'source_id': source, 'page': 1,
            'quote': 'original source text', 'bbox': box or [10, 20, 500, 300],
            'table': None, 'row': None, 'column': None}


def field(evidence):
    return {'value': 'saved value', 'status': 'observed', 'evidence': deepcopy(evidence),
            'errors': [], 'candidates': [{'value': 'saved candidate'}]}


def check(fields, evidence, **kwargs):
    return {'id': 'saved-check', 'status': 'review', 'message': 'saved judgment',
            'values': {'saved': 'unchanged'}, 'required_fields': fields,
            'evidence': deepcopy(evidence), **kwargs}


def stored(fields, checks):
    return {'id': 'qwen_' + 'a' * 32, 'application_type': 'postponement.illness',
            'filename': 'saved.pdf', 'received_on': '2026-12-14', 'created_at': '2026-12-14T00:00:00+00:00',
            'status': 'pending', 'analysis_state': 'completed', 'review_revision': 17,
            'review_checks': {'identity': True}, 'review_rules_version': api.rules_catalog()['version'],
            'extraction': {'fields': fields},
            'verification': {'result': 'review_required', 'result_label': 'saved result', 'checks': checks}}


def refined(fields, geometries):
    for key, boxes in geometries.items():
        fields[key]['evidence'] = [{**entry, 'bbox': box} for entry in fields[key]['evidence'] for box in boxes]


def read_response(monkeypatch, tmp_path, item, refine=None):
    before = deepcopy(item)
    monkeypatch.setattr(api.submissions, 'root', lambda: tmp_path)
    monkeypatch.setattr(api.submissions, 'get', lambda identifier: deepcopy(item))
    def forbidden(*args, **kwargs):
        pytest.fail('Reading display coordinates must not re-verify or write submission data')
    monkeypatch.setattr(api, 'verify_application', forbidden)
    for name in ('save', 'update', 'update_in_transaction'):
        monkeypatch.setattr(api.submissions, name, forbidden)
    if refine is not None:
        monkeypatch.setattr(api, 'refine_evidence_boxes', refine)
    app = FastAPI()
    app.include_router(api.router)
    with TestClient(app) as client:
        response = client.get(f'/submissions/{item["id"]}')
    assert response.status_code == 200, response.text
    assert item == before
    result = response.json()
    assert result['review_revision'] == before['review_revision']
    assert result['review_checks'] == before['review_checks']
    return result


def test_stored_checks_use_their_fields_and_expand_nested_birth_proof_without_changing_judgments(monkeypatch, tmp_path):
    shared, birth = proof(), proof('birth')
    birthday_boxes = [[310, 100, 390, 120], [390, 100, 510, 120]]
    item = stored({
        'doctor_name': field([shared]), 'medical_institution': field([shared]),
        'subject_birth_date': field([birth]), 'patient_resident_number': field([birth]),
    }, [
        check(['doctor_name'], [shared]), check(['medical_institution'], [shared]),
        check([], [], children=[check(['subject_birth_date'], [birth], id='birth_information_link')]),
    ])
    geometries = {'doctor_name': [[10, 40, 120, 60]], 'medical_institution': [[10, 20, 260, 40]],
                  'subject_birth_date': birthday_boxes, 'patient_resident_number': birthday_boxes}
    result = read_response(monkeypatch, tmp_path, item, lambda path, fields: refined(fields, geometries))
    checks = result['verification']['checks']
    assert checks[0]['evidence'] == [{**shared, 'bbox': geometries['doctor_name'][0]}]
    assert checks[1]['evidence'] == [{**shared, 'bbox': geometries['medical_institution'][0]}]
    nested = checks[2]['children'][0]
    assert nested['evidence'] == [{**birth, 'bbox': box} for box in birthday_boxes]
    assert {key: value for key, value in nested.items() if key != 'evidence'} == {
        key: value for key, value in item['verification']['checks'][2]['children'][0].items() if key != 'evidence'
    }
    assert result['verification']['result'] == item['verification']['result']
    for key in item['extraction']['fields']:
        assert {name: value for name, value in result['extraction']['fields'][key].items() if name != 'evidence'} == {
            name: value for name, value in item['extraction']['fields'][key].items() if name != 'evidence'
        }


@pytest.mark.parametrize('case', ['several_fields', 'several_old_boxes', 'unknown_source', 'no_fields', 'one_unchanged_field'])
def test_ambiguous_or_unmatched_proofs_keep_their_saved_geometry(monkeypatch, tmp_path, case):
    original = proof()
    fields = {'doctor_name': field([original]), 'medical_institution': field([original])}
    required = ['doctor_name']
    geometries = {'doctor_name': [[20, 40, 100, 60]], 'medical_institution': [[20, 20, 280, 40]]}
    evidence = deepcopy(original)
    if case in ('several_fields', 'one_unchanged_field'):
        required.append('medical_institution')
    if case == 'one_unchanged_field':
        del geometries['medical_institution']
    elif case == 'several_old_boxes':
        fields['doctor_name']['evidence'].append(proof(box=[20, 40, 100, 60]))
    elif case == 'unknown_source':
        evidence['source_id'] = 'another-source'
    elif case == 'no_fields':
        required = []
    item = stored(fields, [check(required, [evidence])])
    result = read_response(monkeypatch, tmp_path, item, lambda path, fields: refined(fields, geometries))
    assert result['verification']['checks'][0] == item['verification']['checks'][0]


def test_birth_link_follows_resident_number_source_field_dependency(monkeypatch, tmp_path):
    resident = proof('resident-number')
    item = stored({'subject_birth_date': field([]), 'patient_resident_number': field([resident])},
                  [check(['subject_birth_date'], [resident], id='birth_information_link')])
    boxes = [[10, 20, 100, 40], [100, 20, 200, 40]]
    result = read_response(monkeypatch, tmp_path, item,
                           lambda path, fields: refined(fields, {'patient_resident_number': boxes}))
    assert result['verification']['checks'][0]['evidence'] == [{**resident, 'bbox': box} for box in boxes]


@pytest.mark.parametrize('refine_again', [False, True])
def test_previously_refined_verification_is_not_widened_to_unmodified_raw_evidence(monkeypatch, tmp_path, refine_again):
    original = proof()
    saved_proof = {**original, 'bbox': [20, 40, 100, 60]}
    item = stored({'doctor_name': field([original])}, [check(['doctor_name'], [saved_proof])])
    boxes = [[18, 38, 102, 62]]
    result = read_response(monkeypatch, tmp_path, item, lambda path, fields: refined(
        fields, {'doctor_name': boxes} if refine_again else {},
    ))
    assert result['verification']['checks'][0]['evidence'] == (
        [{**original, 'bbox': boxes[0]}] if refine_again else [saved_proof]
    )


@pytest.mark.parametrize('case', ['paragraph', 'unrelated_region', 'missing_line', 'multiple_new_regions', 'different_source'])
def test_saved_line_regions_collapse_only_to_one_matching_paragraph(monkeypatch, tmp_path, case):
    lines = [proof('paragraph', [20, 30, 180, 42]), proof('paragraph', [20, 46, 160, 58])]
    evidence = deepcopy(lines)
    paragraph = [19, 29, 181, 59]
    new_boxes = [paragraph]
    if case == 'unrelated_region':
        evidence[0]['bbox'] = [20, 200, 180, 212]
    elif case == 'missing_line':
        new_boxes = [[19, 29, 181, 43]]
    elif case == 'multiple_new_regions':
        new_boxes.append([19, 100, 181, 130])
    elif case == 'different_source':
        evidence[0]['source_id'] = 'another-paragraph'
    item = stored({'treatment_plan': field(lines)}, [check(['treatment_plan'], evidence)])
    result = read_response(monkeypatch, tmp_path, item,
                           lambda path, fields: refined(fields, {'treatment_plan': new_boxes}))
    updated = result['verification']['checks'][0]
    expected = deepcopy(item['verification']['checks'][0])
    if case == 'paragraph':
        expected['evidence'] = [{**entry, 'bbox': paragraph} for entry in evidence]
    elif case in ('unrelated_region', 'different_source'):
        expected['evidence'][1]['bbox'] = paragraph
    assert updated == expected


def test_saved_pdf_line_checks_follow_the_single_paragraph_box(monkeypatch, tmp_path):
    item = stored({}, [])
    path = tmp_path / (item['id'] + '.pdf')
    with fitz.open() as document:
        page = document.new_page(width=300, height=200)
        page.insert_text((30, 60), 'First line', fontsize=11)
        page.insert_text((30, 76), 'Second line', fontsize=11)
        document.save(path)
    with pdfplumber.open(path) as document:
        lines = []
        for text in ('First line', 'Second line'):
            match = document.pages[0].search(text)[0]
            lines.append(proof('paragraph', [match['x0'] - 1, match['top'] - 1,
                                              match['x1'] + 1, match['bottom'] + 1]))
    item['extraction']['fields'] = {'treatment_plan': {**field(lines), 'value': 'First line Second line'}}
    item['verification']['checks'] = [check(['treatment_plan'], lines)]
    result = read_response(monkeypatch, tmp_path, item)
    extraction = result['extraction']['fields']['treatment_plan']['evidence']
    assert len(extraction) == 1
    paragraph = extraction[0]['bbox']
    assert paragraph[1] <= lines[0]['bbox'][1] and paragraph[3] >= lines[1]['bbox'][3]
    assert result['verification']['checks'][0]['evidence'] == [{**entry, 'bbox': paragraph} for entry in lines]


def test_saved_firefighter_birth_check_uses_both_refined_pdf_cells_without_reanalysis(monkeypatch, tmp_path):
    root = Path(__file__).resolve().parents[3]
    fixture = json.loads((root / 'backend/demo_data/firefighter_application.json').read_text(encoding='utf-8'))
    extraction = deepcopy(fixture['extraction'])
    verification = api.verify_application([extraction], {})
    item = stored(extraction['fields'], verification['checks'])
    item.update(application_type=fixture['application_type'], extraction=extraction, verification=verification)
    shutil.copyfile(root / 'frontend/public/pdfs/보류연기자예시' / fixture['filename'], tmp_path / (item['id'] + '.pdf'))
    result = read_response(monkeypatch, tmp_path, item)
    birth = result['extraction']['fields']['subject_birth_date']['evidence']
    assert len(birth) == 2
    boxes = {tuple(entry['bbox']) for entry in birth}
    assert len(boxes) == 2
    linked = next(check for check in result['verification']['checks'] if check['id'] == 'birth_information_link')
    original_check = next(check for check in verification['checks'] if check['id'] == 'birth_information_link')
    assert {tuple(entry['bbox']) for entry in linked['evidence']} == boxes
    assert {key: value for key, value in linked.items() if key != 'evidence'} == {
        key: value for key, value in original_check.items() if key != 'evidence'
    }
    for entry in linked['evidence']:
        assert {key: value for key, value in entry.items() if key != 'bbox'} == {
            key: value for key, value in original_check['evidence'][0].items() if key != 'bbox'
        }
