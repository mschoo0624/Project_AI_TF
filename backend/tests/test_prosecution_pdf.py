import hashlib
from pathlib import Path
import sys

from fastapi import HTTPException
import pymupdf
import pytest


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from user.app.services.prosecution_pdf import render_document, template_path


@pytest.fixture
def fields():
    return {
        'number': '2026-01호', 'date': '2026년 12월 1일', 'police': '광주북부경찰서',
        'commander': '김민준', 'complainant_address': '전남광주 북구 설죽로 447',
        'office_phone': '062-1231-2312', 'mobile_phone': '010-1231-2312',
        'name': '홍길동', 'birth_digits': '900101', 'address': '광주 북구 예시로 1',
        'phone': '010-1111-2222', 'home_phone': '062-222-3333', 'work_phone': '062-333-4444',
        'reserve_unit': '제1대대 2중대', 'rank': '병장', 'military_number': '10-12345678',
        'offense': '예비군 훈련 불참', 'law': '예비군법 제15조제9항제1호', 'period': '2026-10-01, 2026-10-02',
        'location': '예비군훈련장', 'delivered_at': '2026-09-01 10:00', 'deliverer': '홍담당',
        'recipient': '홍길동', 'summary': '2026-10-01 기본훈련 3차 무단불참 확정.',
        'reason': '소집통지서 수령 후 정당한 사유 없이 훈련에 불참하여 고발함.',
        'evidence': '소집통지서 수령증 1부, 예비군편성카드 사본 1부', 'repeat': 'first',
    }


def _reserved_layout_rect(bounds):
    rect = pymupdf.Rect(bounds)
    if rect.y0 >= 568:
        rect += (0, 20, 0, 20)
    return rect


def test_original_page_labels_and_form_lines_are_preserved(fields):
    original_bytes = template_path().read_bytes()
    original_hash = hashlib.sha256(original_bytes).digest()
    with pymupdf.open(stream=original_bytes, filetype='pdf') as original, pymupdf.open(
            stream=render_document(fields), filetype='pdf') as filled:
        assert len(filled) == len(original) == 1
        assert filled[0].rect == original[0].rect
        original_text, filled_text = original[0].get_text(), filled[0].get_text()
        for label in ('부대장', '(사무실)', '(휴대폰)', '(자택)', '(현거주지)', '관인', '□'):
            assert filled_text.count(label) == original_text.count(label)
            expected = [_reserved_layout_rect(rect) for rect in original[0].search_for(label)]
            actual = filled[0].search_for(label)
            assert len(actual) == len(expected)
            for actual_rect, expected_rect in zip(actual, expected):
                assert tuple(actual_rect) == pytest.approx(tuple(expected_rect), abs=.001)
        original_lines = [tuple(item['rect']) for item in original[0].get_drawings()]
        filled_lines = [tuple(item['rect']) for item in filled[0].get_drawings()]
        assert all(any(tuple(_reserved_layout_rect(line)) == pytest.approx(actual, abs=.001)
                       for actual in filled_lines) for line in original_lines)
        assert '[0000-00호]' not in filled_text
        assert '○○' not in filled_text
        assert filled_text.count('김민준') == 2
        assert '[2026-01호]' in filled_text
        assert '(미입력)' not in filled_text
        for value in ('062-1231-2312', '010-1231-2312', '전남광주 북구 설죽로 447', '광주북부'):
            assert value in filled_text
    assert hashlib.sha256(template_path().read_bytes()).digest() == original_hash


def test_values_fill_only_their_original_blank_spaces(fields):
    with pymupdf.open(stream=render_document(fields), filetype='pdf') as document:
        page = document[0]
        for value, bounds in (
            ('김민준', (130, 157, 210, 174)),
            ('전남광주 북구 설죽로 447', (338, 157, 551, 174)),
            ('062-1231-2312', (174, 176, 267, 193)),
            ('010-1231-2312', (314, 176, 551, 193)),
            ('900101', (360, 228, 552, 242)),
            ('10-12345678', (467, 275, 552, 289)),
        ):
            assert any(pymupdf.Rect(bounds).contains(rect) for rect in page.search_for(value))
        # Existing year/month/day text remains, with only digits inserted beside it.
        assert page.get_textbox(_reserved_layout_rect((190, 703, 363, 724))).count('년') == 1
        assert page.search_for('12', clip=_reserved_layout_rect((252, 704, 282, 723)))
        assert page.search_for('1', clip=_reserved_layout_rect((307, 704, 342, 723)))


def test_old_values_do_not_duplicate_printed_labels(fields):
    fields.update(commander='김민준 부대장', office_phone='(사무실) 062-1231-2312',
                  mobile_phone='(휴대폰) 010-1231-2312')
    with pymupdf.open(stream=render_document(fields), filetype='pdf') as document:
        text = document[0].get_text()
        assert text.count('부대장') == 2
        assert text.count('(사무실)') == 2
        assert text.count('(휴대폰)') == 2


def test_blank_fields_stay_blank():
    with pymupdf.open(stream=render_document({}), filetype='pdf') as document:
        text = document[0].get_text()
        assert '김민준' not in text
        assert '0000-00' not in text
        assert '(미입력)' not in text
        assert '년     월      일' in text


def test_generated_three_record_draft_fits_without_extra_pages(fields):
    fields.update(
        reserve_unit='삼각동대 > 2소대 > 1분대',
        period='2026.01.01, 02.01, 03.01',
        summary='2026.01.01 동원훈련Ⅱ형 1차; 2026.02.01 동원훈련Ⅱ형 2차; 2026.03.01 동원훈련Ⅱ형 3차 무단불참.',
        law='예비군법 제15조제9항제1호',
    )
    fields['reason'] = (
        '피고발인은 소집통지서를 수령하고도 동원훈련Ⅱ형 1차(2026. 1. 1.), '
        '2차(2026. 2. 1.), 3차(2026. 3. 1.)에 불참하였음. '
        '보류·연기 승인 내역 없이 개인 일정으로 불참하여 위 적용법조 및 '
        '예비군 교육훈련 훈령 제18조 제4항 제2호에 따라 고발함.'
    )
    with pymupdf.open(stream=render_document(fields), filetype='pdf') as document:
        assert len(document) == 1
        text = document[0].get_text()
        for key in ('reserve_unit', 'period', 'summary', 'law', 'reason'):
            assert ''.join(fields[key].split()) in ''.join(text.split())


def test_specific_laws_and_type_i_training_facts_fit_original_cells(fields):
    fields.update(law='예비군법 제15조제9항제1호, 병역법 제90조제1항제1호',
                  summary='2026.10.05 동원훈련Ⅰ형 1차 무단불참.')
    with pymupdf.open(stream=render_document(fields), filetype='pdf') as document:
        text = document[0].get_text().replace('\n', '').replace(' ', '')
        assert fields['law'].replace(' ', '') in text
        assert fields['summary'].replace(' ', '') in text


@pytest.mark.parametrize(('law', 'offense', 'title', 'intent'), [
    ('병역법 제50조 제3항, 제90조 제1항 제1호', '병역법 위반',
     '병역법 위반자 고발장', '고발인은 피고발인을 병역법 위반죄로 고발하니'),
    ('예비군법 제6조 제1항, 제15조 제9항 제1호, 병역법 제50조 제3항, 제90조 제1항 제1호',
     '예비군법 위반, 병역법 위반', '예비군법·병역법 위반자 고발장',
     '고발인은 피고발인을 예비군법 및 병역법 위반죄로 고발하니'),
])
def test_title_and_intent_match_the_applied_laws(fields, law, offense, title, intent):
    fields.update(law=law, offense=offense)
    original_hash = hashlib.sha256(template_path().read_bytes()).digest()
    with pymupdf.open(stream=render_document(fields), filetype='pdf') as document:
        text = _compact(''.join(page.get_text() for page in document))
        assert _compact(title) in text
        assert _compact(intent) in text
        assert '예비군법제15조위반죄로고발하니' not in text
        assert '[별지제6호서식]' not in text
        assert _compact(law) in text
        assert '광주북부' in text and '경찰서귀중' in text
        _assert_text_inside_pages(document)
    assert hashlib.sha256(template_path().read_bytes()).digest() == original_hash


def test_blank_repeat_note_preserves_footer_with_reserved_reason_space(fields):
    fields['repeat_note'] = ''
    with pymupdf.open(template_path()) as original, pymupdf.open(
            stream=render_document(fields), filetype='pdf') as document:
        assert len(document) == 1
        assert '비고:' not in document[0].get_text()
        for label in ('초범', '관인'):
            actual = document[0].search_for(label)
            expected = [_reserved_layout_rect(rect) for rect in original[0].search_for(label)]
            assert len(actual) == len(expected)
            for actual_rect, expected_rect in zip(actual, expected):
                assert tuple(actual_rect) == pytest.approx(tuple(expected_rect), abs=.001)


@pytest.mark.parametrize('reason', ['', '소집통지서 수령 후 무단불참하였음.',
                                  '첫째 줄의 불참 사실\n둘째 줄의 통지서 수령\n셋째 줄의 불참 사유\n넷째 줄의 고발 근거'])
def test_reason_has_fixed_four_line_space_and_font(fields, reason):
    fields['reason'] = reason
    with pymupdf.open(template_path()) as original, pymupdf.open(
            stream=render_document(fields), filetype='pdf') as document:
        assert len(document) == 1
        page = document[0]
        for label in ('6. 증거자료', '관인'):
            expected = _reserved_layout_rect(original[0].search_for(label)[0])
            assert tuple(page.search_for(label)[0]) == pytest.approx(tuple(expected), abs=.001)
        content = page.get_text('dict', clip=pymupdf.Rect(71, 533, 551, 588))
        spans = [span for block in content['blocks'] for line in block.get('lines', [])
                 for span in line['spans'] if span['text'].strip()]
        assert _compact(''.join(span['text'] for span in spans)) == _compact(reason)
        assert all(span['size'] == 9.5 for span in spans)
        _assert_text_inside_pages(document)


def test_fifth_manual_reason_line_expands_without_reducing_font(fields):
    fields['reason'] = '\n'.join(f'뿔 {number}번째 수동 작성한 고발이유' for number in range(1, 6))
    with pymupdf.open(stream=render_document(fields), filetype='pdf') as document:
        text = _compact(''.join(page.get_text() for page in document))
        assert _compact(fields['reason']) in text
        spans = [span for page in document for block in page.get_text('dict')['blocks']
                 for line in block.get('lines', []) for span in line['spans'] if '뿔' in span['text']]
        assert len(spans) == 5
        assert all(span['size'] == 9.5 for span in spans)
        assert _first_position(document, '6. 증거자료') > (0, 591.895)
        _assert_text_inside_pages(document)


@pytest.mark.parametrize('note', ['기존 문서는 동일 사건의 수정 초안임.', 'START' + '뿔' * 988 + 'END'])
def test_repeat_note_is_printed_before_the_signature_without_losing_text(fields, note):
    fields.update(repeat='repeat', repeat_note=note)
    with pymupdf.open(stream=render_document(fields), filetype='pdf') as document:
        text = _compact(''.join(page.get_text() for page in document))
        assert _compact('비고: ' + note) in text
        assert _first_position(document, '비고:') < _first_position(document, '관인')
        assert _first_position(document, '초범') < _first_position(document, '비고:')
        _assert_text_inside_pages(document)


def test_complaint_narrative_preserves_dates_hours_and_all_absence_rounds(fields):
    fields.update(
        offense='예비군법 위반',
        law='예비군법 제6조 제1항, 제15조 제9항 제1호',
        period='2026. 9. 14. ~ 9. 17. (32시간)',
        location='○○예비군훈련장',
        delivered_at='2026. 8. 28. 14:30', recipient='홍길동(본인)',
        summary='피고발인은 가상동대 소속 예비군대원으로, 2026. 9. 14. ~ 9. 17. 실시하는 '
                '동원훈련Ⅱ형 3차(32시간)의 소집통지서를 수령하였으나 해당 훈련에 불참하였음.',
        reason='피고발인은 가상동대 소속 예비군대원으로, 2026. 3. 9. ~ 3. 12. 실시한 '
               '동원훈련Ⅱ형 1차(32시간), 2026. 6. 8. ~ 6. 11. 실시한 동원훈련Ⅱ형 2차(32시간), '
               '2026. 9. 14. ~ 9. 17. 실시한 동원훈련Ⅱ형 3차(32시간)에 각각 불참하였음.\n'
               '소집통지서를 수령하였으며, 해당 훈련에 대한 보류·연기 승인 내역은 없음. '
               '불참 사유: \n'
               '이에 예비군법 제6조 제1항, 제15조 제9항 제1호 및 '
               '예비군 교육훈련 훈령 제18조 제4항 제2호에 따라 고발함.',
    )
    with pymupdf.open(stream=render_document(fields), filetype='pdf') as document:
        text = _compact(''.join(page.get_text() for page in document))
        for key in ('offense', 'law', 'period', 'delivered_at', 'recipient', 'summary', 'reason'):
            assert _compact(fields[key]) in text, key
        _assert_text_inside_pages(document)


def _compact(text):
    return ''.join(text.split())


def _assert_text_inside_pages(document):
    for page in document:
        assert tuple(page.rect) == (0, 0, 595, 841)
        bounds = pymupdf.Rect(page.rect) + (-.5, -.5, .5, .5)
        for block in page.get_text('dict')['blocks']:
            for line in block.get('lines', []):
                for span in line['spans']:
                    if span['text'].strip():
                        assert bounds.contains(pymupdf.Rect(span['bbox'])), span


def _first_position(document, text):
    for index, page in enumerate(document):
        found = page.search_for(text)
        if found:
            return index, found[0].y0
    pytest.fail(f'Missing PDF text: {text}')


def test_twelve_training_dates_expand_the_row_and_keep_following_sections(fields):
    fields.update(
        period='2026.04.13, 04.14, 04.15, 04.16, 07.13, 07.14, 07.15, 07.16, 10.12, 10.13, 10.14, 10.15',
        summary='2026.04.13~04.16 동원훈련Ⅱ형 1차; 2026.07.13~07.16 동원훈련Ⅱ형 2차; 2026.10.12~10.15 동원훈련Ⅱ형 3차 무단불참.',
    )
    fields['reason'] = (
        f"피고발인 {fields['name']}(군번: {fields['military_number']})은 {fields['reserve_unit']} 소속으로, "
        f"{fields['delivered_at']} 전달자 {fields['deliverer']}가 수령자 {fields['recipient']}에게 전달한 소집통지서에 따른 "
        f"{fields['period']} {fields['location']}에서 실시한 훈련에 무단불참하였습니다.\n"
        f"이에 {fields['law']} 위반({fields['offense']})으로 고발합니다."
    )
    with pymupdf.open(template_path()) as original, pymupdf.open(
            stream=render_document(fields), filetype='pdf') as document:
        text = _compact(''.join(page.get_text() for page in document))
        for key in ('period', 'summary', 'reason', 'delivered_at', 'deliverer', 'recipient', 'evidence'):
            assert _compact(fields[key]) in text
        assert _first_position(document, '소집통지서') > _first_position(original, '소집통지서')
        positions = [_first_position(document, label) for label in
                     ('훈련기간', '소집통지서', '범죄사실요약', '5. 고발이유', '6. 증거자료', '관인')]
        assert positions == sorted(positions)
        _assert_text_inside_pages(document)


def test_moving_footer_to_next_page_leaves_no_neighboring_table_border(fields):
    fields.update(
        period='2026.04.13, 04.14, 04.15, 04.16, 07.13, 07.14, 07.15, 07.16, 10.12, 10.13, 10.14, 10.15',
        summary='2026.04.13~04.16 동원훈련Ⅱ형 1차; 2026.07.13~07.16 동원훈련Ⅱ형 2차; 2026.10.12~10.15 동원훈련Ⅱ형 3차 무단불참.',
        reason='소집통지서 수령 후 정당한 사유 없이 훈련에 불참하였습니다.\n이에 관련 법조에 따라 고발합니다.',
    )
    with pymupdf.open(stream=render_document(fields), filetype='pdf') as document:
        assert len(document) == 2
        first, last = document[0], document[-1]
        assert _compact(fields['evidence']) in _compact(first.get_text())
        assert not first.search_for('초범')
        assert last.search_for('초범') and last.search_for('관인')
        bottom = max(span['bbox'][3] for block in first.get_text('dict')['blocks']
                     for line in block.get('lines', []) for span in line['spans'] if span['text'].strip())
        # Text assertions cannot see a neighboring border leaking through a clipped Form.
        blank = first.get_pixmap(matrix=pymupdf.Matrix(2, 2), colorspace=pymupdf.csGRAY,
                                 alpha=False, clip=pymupdf.Rect(0, bottom + 4, first.rect.width, first.rect.height))
        assert blank.width > 0 and blank.height > 0
        assert min(blank.samples) == 255


@pytest.mark.parametrize(('key', 'limit'), [
    ('summary', 6000), ('reason', 6000), ('evidence', 6000),
    ('reserve_unit', 1500), ('period', 1500),
])
def test_long_fields_continue_on_a4_pages_without_losing_characters(fields, key, limit):
    # Unique payload characters make omissions or duplicate continuation fragments visible.
    markers = ('START', 'MIDDLE', 'END')
    count = limit - sum(map(len, markers))
    fields[key] = markers[0] + '뿔' * (count // 2) + markers[1] + '뿔' * (count - count // 2) + markers[2]
    original_hash = hashlib.sha256(template_path().read_bytes()).digest()
    with pymupdf.open(stream=render_document(fields), filetype='pdf') as document:
        assert len(document) > 1
        text = _compact(''.join(page.get_text() for page in document))
        assert text.count('뿔') == count
        for marker in markers:
            assert marker in text
        assert text.index(markers[0]) < text.index(markers[1]) < text.index(markers[2])
        _assert_text_inside_pages(document)
        last = document[-1]
        for footer in ('관인', '김민준', '광주북부', '2026'):
            assert last.search_for(footer)
        assert '[0000-00호]' not in text and '○○' not in text
    assert hashlib.sha256(template_path().read_bytes()).digest() == original_hash


@pytest.mark.parametrize('value', ['2026년 2월 30일', '작성일 미정'])
def test_invalid_dates_do_not_cover_the_original_date_labels(fields, value):
    fields['date'] = value
    with pytest.raises(HTTPException) as error:
        render_document(fields)
    assert error.value.status_code == 422
    assert '작성일' in error.value.detail


def test_packaged_template_override_and_missing_file(monkeypatch, tmp_path):
    path = tmp_path / 'prosecution.pdf'
    path.write_bytes(template_path().read_bytes())
    monkeypatch.setenv('PROSECUTION_TEMPLATE_PATH', str(path))
    assert template_path() == path.resolve()
    assert render_document({}).startswith(b'%PDF-')
    monkeypatch.setenv('PROSECUTION_TEMPLATE_PATH', str(tmp_path / 'missing.pdf'))
    with pytest.raises(HTTPException) as error:
        render_document({})
    assert error.value.status_code == 503
