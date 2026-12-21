"""Display geometry only: printed fixture and temporary PDFs, no model calls."""
from copy import deepcopy
import json
from pathlib import Path

import fitz
import pdfplumber
import pytest

from backend.classifier_agent.evidence_geometry import _page_geometry
from backend.classifier_agent.layout import refine_evidence_boxes


ROOT = Path(__file__).resolve().parents[3]


def field(value, bbox=None, page=1):
    return {'value': value, 'status': 'observed', 'errors': [], 'candidates': [], 'evidence': [{
        'document_id': 'synthetic', 'page': page, 'source_id': 'p1s1',
        'quote': 'Preserved original quote, including any neighbouring field.',
        'bbox': bbox, 'table': None, 'row': None, 'column': None,
    }]}


def write_pdf(tmp_path, draw):
    path = tmp_path / 'geometry.pdf'
    with fitz.open() as document:
        page = document.new_page(width=600, height=400)
        draw(page)
        document.save(path)
    return path


def text(page, point, value):
    page.insert_text(point, value, fontname='korea', fontsize=11)


def line(page, start, end):
    page.draw_line(start, end, width=.5)


def boxes(result):
    return [proof['bbox'] for proof in result['evidence']]


def test_saved_firefighter_birth_uses_label_and_value_cells_without_name_or_semantic_changes():
    fixture = json.loads((ROOT / 'backend/demo_data/firefighter_application.json').read_text(encoding='utf-8'))
    path = ROOT / 'frontend/public/pdfs/보류연기자예시' / fixture['filename']
    original = fixture['extraction']['fields']
    fields = deepcopy(original)
    refine_evidence_boxes(path, fields)
    expected = [[357.408, 104.765, 438.364, 165.898], [438.364, 104.765, 538.151, 165.898]]
    for key in ('subject_birth_date', 'patient_resident_number'):
        assert boxes(fields[key]) == expected
        for proof in fields[key]['evidence']:
            assert {k: v for k, v in proof.items() if k != 'bbox'} == {
                k: v for k, v in original[key]['evidence'][0].items() if k != 'bbox'}
    for key in fields:
        assert {k: v for k, v in fields[key].items() if k != 'evidence'} == {
            k: v for k, v in original[key].items() if k != 'evidence'}
    with pdfplumber.open(path) as pdf:
        labels, value = [pdf.pages[0].crop(box).extract_text() for box in expected]
        assert '생년월일' in labels and '주민등록' in labels
        assert '1998.' in value and '24.' in value
        assert '성 명' not in labels + value and '최도윤' not in labels + value
    before_repeat = deepcopy(fields)
    refine_evidence_boxes(path, fields)
    assert fields == before_repeat


def test_partial_rule_in_neighbouring_column_does_not_cut_the_birth_cells(tmp_path):
    def draw(page):
        line(page, (20, 40), (520, 40))
        line(page, (20, 130), (520, 130))
        for x in (20, 140, 260):
            line(page, (x, 40), (x, 130))
        line(page, (20, 95), (140, 95))
        text(page, (40, 80), '성명 가상인원')
        text(page, (155, 70), '생년월일')
        text(page, (280, 90), '1998. 8. 24.')
    path = write_pdf(tmp_path, draw)
    fields = {'subject_birth_date': field('1998-08-24', [20, 70, 390, 95])}
    refine_evidence_boxes(path, fields)
    assert boxes(fields['subject_birth_date']) == [[140, 40, 260, 130], [260, 40, 520, 130]]


@pytest.mark.parametrize('multiline', [False, True])
def test_text_without_a_cell_splits_large_blank_gaps_and_lines(tmp_path, multiline):
    def draw(page):
        page.insert_text((30, 60), 'Alpha', fontsize=11)
        page.insert_text((30 if multiline else 300, 100 if multiline else 60), 'Beta', fontsize=11)
    path = write_pdf(tmp_path, draw)
    fields = {'example': field('Alpha Beta', [0, 0, 590, 350])}
    refine_evidence_boxes(path, fields)
    actual = boxes(fields['example'])
    assert len(actual) == 2
    assert all(box[2] - box[0] < 45 and box[3] - box[1] < 20 for box in actual)
    assert actual[1][1] > actual[0][3] if multiline else actual[1][0] > actual[0][2] + 200


def test_duplicate_dates_stay_unchanged_when_neither_location_nor_label_is_unambiguous(tmp_path):
    def draw(page):
        page.insert_text((30, 60), '1998. 8. 24.', fontsize=11)
        page.insert_text((30, 160), '1998. 8. 24.', fontsize=11)
    path = write_pdf(tmp_path, draw)
    fields = {'subject_birth_date': field('1998-08-24', [0, 0, 590, 350])}
    original = deepcopy(fields)
    refine_evidence_boxes(path, fields)
    assert fields == original


def test_field_label_resolves_duplicate_dates_even_when_old_box_points_to_another_field(tmp_path):
    def draw(page):
        for y in (40, 100, 160):
            line(page, (20, y), (500, y))
        for x in (20, 160, 500):
            line(page, (x, 40), (x, 160))
        text(page, (35, 75), '발급일')
        text(page, (35, 135), '생년월일')
        text(page, (190, 75), '1998. 8. 24.')
        text(page, (190, 135), '1998. 8. 24.')
    path = write_pdf(tmp_path, draw)
    fields = {'subject_birth_date': field('1998-08-24', [160, 40, 500, 100])}
    refine_evidence_boxes(path, fields)
    assert boxes(fields['subject_birth_date']) == [[20, 100, 160, 160], [160, 100, 500, 160]]


def test_multiple_fields_in_one_cell_keep_their_own_labelled_text(tmp_path):
    def draw(page):
        page.draw_rect(fitz.Rect(20, 40, 500, 180), width=.5)
        text(page, (40, 75), '성명: 홍길동')
        text(page, (40, 125), '면허번호 제123456호')
    path = write_pdf(tmp_path, draw)
    fields = {'doctor_name': field('홍길동', [20, 40, 500, 180]),
              'doctor_license': field('제123456호', [20, 40, 500, 180])}
    refine_evidence_boxes(path, fields)
    name, license_number = boxes(fields['doctor_name'])[0], boxes(fields['doctor_license'])[0]
    assert name[3] - name[1] < 25 and license_number[3] - license_number[1] < 25
    assert name[3] < license_number[1]
    with pdfplumber.open(path) as pdf:
        assert '홍길동' in pdf.pages[0].crop(name).extract_text()
        assert '면허번호' in pdf.pages[0].crop(license_number).extract_text()


def test_missing_corrupt_or_unmatched_pdf_preserves_proofs(tmp_path):
    fields = {'subject_birth_date': field('1998-08-24', [1, 2, 3, 4])}
    original = deepcopy(fields)
    refine_evidence_boxes(tmp_path / 'missing.pdf', fields)
    assert fields == original
    corrupt = tmp_path / 'corrupt.pdf'
    corrupt.write_bytes(b'not a pdf')
    refine_evidence_boxes(corrupt, fields)
    assert fields == original
    path = write_pdf(tmp_path, lambda page: page.insert_text((30, 60), 'No matching date'))
    refine_evidence_boxes(path, fields)
    assert fields == original


def test_fields_on_one_page_share_one_pdf_parse(tmp_path, monkeypatch):
    def draw(page):
        page.insert_text((30, 60), 'Alpha', fontsize=11)
        page.insert_text((30, 100), 'Beta', fontsize=11)
    path = write_pdf(tmp_path, draw)
    calls = []
    original_open = pdfplumber.open
    def counted_open(*args, **kwargs):
        calls.append(args[0])
        return original_open(*args, **kwargs)
    _page_geometry.cache_clear()
    monkeypatch.setattr(pdfplumber, 'open', counted_open)
    fields = {'first': field('Alpha'), 'second': field('Beta')}
    refine_evidence_boxes(path, fields)
    refine_evidence_boxes(path, fields)
    assert len(calls) == 1
    assert all(result['evidence'][0]['bbox'] for result in fields.values())


def test_saved_leave_instructions_use_one_box_per_paragraph_for_short_and_null_values():
    fixture = json.loads((ROOT / 'backend/demo_data/parental_leave_application.json').read_text(encoding='utf-8'))
    path = ROOT / 'frontend/public/pdfs/보류연기자예시' / fixture['filename']
    original = fixture['extraction']['fields']
    fields = deepcopy(original)
    refine_evidence_boxes(path, fields)
    family_paragraph = [71.2, 186.469, 534.447, 226.589]
    leave_paragraph = [62.44, 269.149, 534.446, 309.149]
    for key in ('relationship', 'subject_birth_date', 'expected_birth_date', 'birth_date', 'event_kind', 'event_date'):
        page_two = [proof for proof in fields[key]['evidence'] if proof['page'] == 2]
        assert len(page_two) == 1 and page_two[0]['bbox'] == family_paragraph
    for key in ('parental_leave_start', 'parental_leave_end'):
        assert [proof['bbox'] for proof in fields[key]['evidence'] if proof['page'] == 2] == [leave_paragraph]
    other_instructions = [proof['bbox'] for proof in fields['patient_resident_number']['evidence'] if proof['page'] == 2]
    assert len(other_instructions) == 2
    assert family_paragraph[3] < other_instructions[0][1] < other_instructions[0][3] < other_instructions[1][1]
    assert other_instructions[1][3] < leave_paragraph[1]
    for key, result in fields.items():
        assert {k: v for k, v in result.items() if k != 'evidence'} == {
            k: v for k, v in original[key].items() if k != 'evidence'}
        original_proofs = [{k: v for k, v in proof.items() if k != 'bbox'} for proof in original[key]['evidence']]
        assert all({k: v for k, v in proof.items() if k != 'bbox'} in original_proofs for proof in result['evidence'])
    before_repeat = deepcopy(fields)
    refine_evidence_boxes(path, fields)
    assert fields == before_repeat


def test_continuation_lines_make_one_rectangle_with_margin_around_all_characters(tmp_path):
    def draw(page):
        page.insert_text((30, 60), 'First line of the paragraph', fontsize=11)
        page.insert_text((30, 76), 'Second line', fontsize=11)
    path = write_pdf(tmp_path, draw)
    fields = {'example': field('First line of the paragraph Second line')}
    refine_evidence_boxes(path, fields)
    assert len(boxes(fields['example'])) == 1
    box = boxes(fields['example'])[0]
    with pdfplumber.open(path) as pdf:
        printed = pdf.pages[0].chars
        assert box[0] < min(char['x0'] for char in printed)
        assert box[1] < min(char['top'] for char in printed)
        assert box[2] > max(char['x1'] for char in printed)
        assert box[3] > max(char['bottom'] for char in printed)


def test_korean_sentence_ending_wrapped_to_its_own_line_is_not_a_new_list_item():
    fixture = json.loads((ROOT / 'backend/demo_data/parental_leave_application.json').read_text(encoding='utf-8'))
    path = ROOT / 'frontend/public/pdfs/보류연기자예시' / fixture['filename']
    sources = {source['id']: source for source in fixture['extraction']['pdf']['pages'][1]['sources']}
    result = field(None)
    result['evidence'] = [{**result['evidence'][0], 'page': 2, 'source_id': identifier,
                           'quote': sources[identifier]['text'], 'bbox': sources[identifier]['bbox']}
                          for identifier in ('p2s21', 'p2s22')]
    refine_evidence_boxes(path, {'example': result})
    assert boxes(result) == [[62.44, 346.669, 534.446, 373.229]] * 2


def test_distinct_quotes_in_the_same_paragraph_keep_provenance_with_one_shared_rectangle(tmp_path):
    def draw(page):
        page.insert_text((30, 60), 'First instruction line', fontsize=11)
        page.insert_text((40, 76), 'Continued instruction', fontsize=11)
    path = write_pdf(tmp_path, draw)
    result = field(None)
    result['status'] = 'unresolved'
    first = {**result['evidence'][0], 'source_id': 'p1s1', 'quote': 'First instruction line'}
    second = {**result['evidence'][0], 'source_id': 'p1s2', 'quote': 'Continued instruction'}
    result['evidence'] = [first, second]
    fields = {'example': result}
    refine_evidence_boxes(path, fields)
    assert fields['example']['value'] is None and fields['example']['status'] == 'unresolved'
    assert len(result['evidence']) == 2
    assert boxes(result)[0] == boxes(result)[1]
    assert [(proof['source_id'], proof['quote']) for proof in result['evidence']] == [
        ('p1s1', 'First instruction line'), ('p1s2', 'Continued instruction')]


def test_new_numbered_paragraphs_and_separate_columns_do_not_merge(tmp_path):
    def draw(page):
        for x, prefix in ((30, 'Left'), (320, 'Right')):
            page.insert_text((x, 60), f'1. {prefix} paragraph', fontsize=11)
            page.insert_text((x + 10, 76), f'{prefix} continuation', fontsize=11)
            page.insert_text((x, 92), f'2. {prefix} next paragraph', fontsize=11)
    path = write_pdf(tmp_path, draw)
    with pdfplumber.open(path) as pdf:
        quote = pdf.pages[0].extract_text()
    fields = {'example': field(None)}
    fields['example']['evidence'][0]['quote'] = quote
    refine_evidence_boxes(path, fields)
    actual = boxes(fields['example'])
    assert len(actual) == 4
    assert all(box[2] - box[0] < 170 for box in actual)
    assert len([box for box in actual if box[3] - box[1] > 20]) == 2


def test_a_quote_spanning_two_ruled_rows_never_combines_the_cells(tmp_path):
    def draw(page):
        for y in (40, 80, 120):
            line(page, (20, y), (300, y))
        for x in (20, 300):
            line(page, (x, 40), (x, 120))
        page.insert_text((35, 65), 'First field', fontsize=11)
        page.insert_text((35, 105), 'Second field', fontsize=11)
    path = write_pdf(tmp_path, draw)
    fields = {'example': field(None)}
    fields['example']['evidence'][0]['quote'] = 'First field Second field'
    refine_evidence_boxes(path, fields)
    assert boxes(fields['example']) == [[20, 40, 300, 80], [20, 80, 300, 120]]
