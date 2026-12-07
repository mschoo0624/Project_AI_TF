from datetime import date
import hashlib

from fastapi import HTTPException
import pymupdf
import pytest


from user.app.formation_card.models import FormationCard, TrainingRecord, TrainingYear
from user.app.formation_card.pdf import render_card, template_path


def _card(fields=None, years=None):
    return FormationCard(fields or {}, years or [], date(2026, 12, 6))


def _normalized(text):
    return ''.join(text.split())


def test_original_labels_tables_and_unknown_cells_are_preserved():
    original_bytes = template_path().read_bytes()
    original_hash = hashlib.sha256(original_bytes).digest()
    fields = {
        'name': '홍길동', 'military_number': 'TEST-1234', 'address': '광주광역시 북구 예시로 123',
        'formation_unit': '삼각동대 1소대', 'position': '분대원', 'assigned_on': '2026.01.02',
        'callup_unit': '제31보병사단', 'branch': '육군', 'rank': '병장', 'discharge_date': '2022.08.01',
        'hold_kind': '일부보류', 'hold_occupation': '학생', 'hold_period': '2026.03.01 ~ 2026.12.31',
        'delay_type': '기본훈련', 'delay_reason': '자격시험', 'delay_period': '2026.05.01 ~ 2026.05.02',
        # Unknown keys must not populate unverified historical fields.
        'discharge_unit': '임의의과거부대', 'mobilization_position': '임의의동원보직',
    }
    with pymupdf.open(stream=original_bytes, filetype='pdf') as original, pymupdf.open(
            stream=render_card(_card(fields)), filetype='pdf') as filled:
        assert len(filled) == 2
        assert filled[0].rect == original[0].rect
        for index, labels in enumerate((
            ('성명', '생년월일', '동원보직', '군사특기', '전역부대', '교육훈련보류자'),
            ('동원지정복무기록', '소요특기', '복무기간', '진급상훈', '특기사항'),
        )):
            for label in labels:
                assert filled[index].search_for(label) == original[index].search_for(label)
        for index in (0, 1):
            original_lines = [tuple(item['rect']) for item in original[index].get_drawings()
                              if index == 0 or item['rect'].y1 < 389]
            filled_lines = [tuple(item['rect']) for item in filled[index].get_drawings()]
            assert all(line in filled_lines for line in original_lines)
        text = _normalized(filled[0].get_text())
        for key, value in fields.items():
            if key not in ('discharge_unit', 'mobilization_position'):
                assert _normalized(value) in text
        for bounds in ((290, 158, 370, 185), (290, 328, 370, 355), (345, 438, 408, 457),
                       (59, 185, 535, 209)):
            index = 1 if bounds == (59, 185, 535, 209) else 0
            assert not filled[index].get_textbox(pymupdf.Rect(bounds)).strip()
        assert '임의의과거부대' not in text
        assert '임의의동원보직' not in text
        assert '미입력' not in text
        assert '2026.12.06' in filled[1].get_text()
        assert '20  .' not in filled[1].get_text()
        assert all(not page.get_images() for page in filled)
    assert hashlib.sha256(template_path().read_bytes()).digest() == original_hash


def _body_rules(page):
    return [pymupdf.Rect(item[1], item[2]) for drawing in page.get_drawings() for item in drawing['items']
            if item[0] == 'l' and 390 < item[1].y < 770
            and abs(item[1].y - item[2].y) < 1 and item[2].x - item[1].x > 100]


def test_years_have_only_their_actual_rows_and_empty_years_have_one_row():
    card = _card(years=[TrainingYear(1), TrainingYear(2, [TrainingRecord('첫훈련'), TrainingRecord('둘째훈련')]),
                        TrainingYear(3), TrainingYear(4, [TrainingRecord('셋째훈련')])])
    with pymupdf.open(stream=render_card(card), filetype='pdf') as document:
        assert len(document) == 2
        page = document[1]
        text = page.get_text()
        for year in range(1, 5):
            assert text.count(f'{year}년차') == 1
        assert '8년차' not in text and '∼' not in text and '0년차' not in text
        # One empty row + two records + one empty row + one record: five rows.
        # Original footer remains below the now compact table, without old rules.
        rules = _body_rules(page)
        assert len(rules) == 5  # header separator and four interior row separators
        assert max(rect.y1 for rect in rules) < 550
        assert not any(rect.y0 > 550 for rect in rules)
        assert '210mm' in text


def test_zero_year_or_unknown_service_year_has_no_invented_training_rows():
    with pymupdf.open(stream=render_card(_card()), filetype='pdf') as document:
        text = document[1].get_text()
        assert '훈련 유형' in text
        assert all(f'{year}년차' not in text for year in range(9))
        assert '∼' not in text
        assert len(_body_rules(document[1])) == 1


def test_completion_ratio_and_each_absence_are_printed_in_the_correct_columns():
    prior = TrainingRecord(training_type='동원훈련Ⅱ형', dates='2025.06.02 ~ 2025.06.05',
                           progress='32/32', planned_hours='32', completed_hours='32',
                           remaining_hours='0', result='이수')
    absences = [TrainingRecord(training_type='기본훈련', dates=f'2026.{month:02d}.02',
                               progress='0/8', planned_hours='8', completed_hours='0',
                               remaining_hours='8', result='무단불참') for month in (3, 6, 9)]
    with pymupdf.open(stream=render_card(_card(years=[TrainingYear(4, [prior]), TrainingYear(5, absences)])),
                      filetype='pdf') as document:
        page = document[1]
        ratios = page.get_textbox(pymupdf.Rect(250.05, 423.01, 287.05, 768.96)).split()
        results = page.get_textbox(pymupdf.Rect(395.05, 423.01, 460.05, 768.96)).split()
        assert ratios == ['32/32', '0/8', '0/8', '0/8']
        assert results == ['이수', '무단불참', '무단불참', '무단불참']
        assert page.get_text().count('5년차') == 1
        assert page.get_text().count('기본훈련') == 3
        absence_bounds = page.search_for('무단불참')
        for month, bounds in zip((3, 6, 9), absence_bounds, strict=True):
            dates = page.search_for(f'2026.{month:02d}.02')
            assert len(dates) == 1 and abs(dates[0].y0 - bounds.y0) < 1


def test_all_records_and_years_survive_multiple_continuation_pages():
    records = [TrainingRecord(training_type=f'기록{i:03d}', dates='2026.12.01\n2026.12.02',
                              progress='16/16', planned_hours='16', completed_hours='16', remaining_hours='0',
                              result='이수', location=f'훈련장{i:03d}') for i in range(80)]
    card = _card({'name': '홍길동', 'military_number': 'TEST-0001'},
                 [TrainingYear(1), TrainingYear(2, records), TrainingYear(3), TrainingYear(4)])
    with pymupdf.open(stream=render_card(card), filetype='pdf') as document:
        assert len(document) > 3
        text = '\n'.join(page.get_text() for page in document)
        for index in range(80):
            assert text.count(f'기록{index:03d}') == 1
            assert text.count(f'훈련장{index:03d}') == 1
        assert text.count('2026.12.01') == 80
        assert text.count('2026.12.02') == 80
        assert '1년차' in text and '3년차' in text and '4년차' in text
        for index, page in enumerate(document):
            assert page.rect == pymupdf.Rect(0, 0, 595, 841)
            assert not page.get_images()
            if index > 1:
                assert '훈련 유형' in page.get_text()
                assert '2년차' in page.get_text()
            for block in page.get_text('dict')['blocks']:
                for line in block.get('lines', []):
                    for span in line['spans']:
                        if 'Droid Sans Fallback' in span['font']:
                            assert span['size'] >= 7.5
                            assert page.rect.contains(pymupdf.Rect(span['bbox']))


def test_multiline_long_record_expands_its_row_without_losing_text():
    value = '광주광역시 예비군 훈련장 교육관과 지정된 훈련 구역의 상세 위치 안내 ' * 5
    with pymupdf.open(stream=render_card(_card(years=[TrainingYear(1, [TrainingRecord(location=value)])])),
                      filetype='pdf') as document:
        text = _normalized(''.join(page.get_text() for page in document))
        assert _normalized(value) in text
        assert len(document) <= 3


@pytest.mark.parametrize('dates', [
    '2026.10.03 ~ 2026.10.06',
    '2026.10.03, 2026.10.06, 2026.11.01',
    '2026.10.03 ~ 2026.10.06, 2026.11.01',
    '2026.10.03\n2026.10.06',
])
def test_dates_wrap_between_complete_dates_without_losing_range_or_session_separators(dates):
    card = _card(years=[TrainingYear(1, [TrainingRecord(dates=dates)])])
    with pymupdf.open(stream=render_card(card), filetype='pdf') as document:
        text = document[1].get_textbox(pymupdf.Rect(183.05, 423.01, 250.05, 768.96))
        for value in ('2026.10.03', '2026.10.06', '2026.11.01'):
            if value in dates:
                assert value in text
        assert _normalized(text) == _normalized(dates)
        if '~' in dates:
            assert any(line.startswith('~ 2026.10.06') for line in text.splitlines())


@pytest.mark.parametrize(('fields', 'years', 'label'), [
    ({'name': '가' * 1500}, [], '성명'),
    ({'name': '\U0001f9ed'}, [], '문자'),
    ({}, [TrainingYear(1, [TrainingRecord(location='가' * 15000)])], '1년차'),
])
def test_unprintable_or_unfittable_text_is_rejected_not_truncated(fields, years, label):
    with pytest.raises(HTTPException) as error:
        render_card(_card(fields, years))
    assert error.value.status_code == 422
    assert label in error.value.detail


@pytest.mark.parametrize('kind', ['missing', 'broken', 'wrong_size', 'wrong_content'])
def test_invalid_template_returns_a_clear_service_error(monkeypatch, tmp_path, kind):
    path = tmp_path / 'formation.pdf'
    if kind == 'broken':
        path.write_bytes(b'not a PDF')
    elif kind in ('wrong_size', 'wrong_content'):
        with pymupdf.open() as document:
            for _ in range(2):
                document.new_page(width=595 if kind == 'wrong_content' else 600, height=841)
            document.save(path)
    monkeypatch.setenv('FORMATION_CARD_TEMPLATE_PATH', str(path))
    with pytest.raises(HTTPException) as error:
        render_card(_card())
    assert error.value.status_code == 503
    assert '양식' in error.value.detail


def test_template_override_supports_packaged_installations(monkeypatch, tmp_path):
    path = tmp_path / 'formation-card.pdf'
    path.write_bytes(template_path().read_bytes())
    monkeypatch.setenv('FORMATION_CARD_TEMPLATE_PATH', str(path))
    assert template_path() == path.resolve()
    assert render_card(_card()).startswith(b'%PDF-')
