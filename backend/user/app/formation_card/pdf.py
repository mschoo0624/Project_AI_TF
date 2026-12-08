"""Fill the official formation card and lay out its variable training history."""

from dataclasses import dataclass
from functools import lru_cache
import os
from pathlib import Path
import re

from fastapi import HTTPException
import pymupdf

from .models import FormationCard, TrainingRecord


_TEMPLATE_NAME = '[별지 제8호서식] 예비군 편성카드(예비군법 시행규칙).pdf'
_FONT_NAME = 'FormationCardKorean'
_MIN_FONT_SIZE = 7.5
_BODY_SIZE = 8.5
_TABLE_TOP = 391.01
_TABLE_BOTTOM = 768.96
_CONTINUATION_TOP = 132.0
_HEADER_HEIGHT = 32.0
_COLUMNS = (58.05, 95.05, 183.05, 250.05, 287.05, 323.05, 359.05, 395.05, 460.05, 535.75)
_RECORD_KEYS = ('training_type', 'dates', 'progress', 'planned_hours', 'completed_hours',
                'remaining_hours', 'result', 'location')
_HEADERS = ('연차', '훈련 유형', '훈련일', '실시/총', '계획\n(시간)', '실시\n(시간)',
            '잔여\n(시간)', '훈련\n결과', '훈련장')


def template_path() -> Path:
    """Locate the untouched source form, with a deployment override/fallback."""
    configured = os.environ.get('FORMATION_CARD_TEMPLATE_PATH')
    if configured:
        return Path(configured).expanduser().resolve()
    source = Path(__file__).resolve().parents[4] / 'frontend' / 'src' / 'assets' / _TEMPLATE_NAME
    if source.is_file():
        return source
    return Path(__file__).resolve().parent / 'templates' / 'formation-card.pdf'


@lru_cache(maxsize=1)
def _font() -> pymupdf.Font:
    # Bundled by PyMuPDF: the server needs no system Korean fonts or downloads.
    return pymupdf.Font('korea')


@dataclass(frozen=True)
class _Field:
    key: str
    label: str
    bounds: tuple[float, float, float, float]
    size: float = 9.5


# Only independently known values belong in these blank original cells. In
# particular, current assignment/specialty is not discharge or mobilization history.
_FIELDS = (
    _Field('name', '성명', (136, 160, 216, 183)),
    _Field('military_number', '군번', (136, 188, 216, 211)),
    _Field('address', '주소', (136, 217, 534, 239)),
    _Field('formation_unit', '편성부대', (136, 302, 215, 324)),
    _Field('position', '주요직책', (293, 302, 367, 324)),
    _Field('assigned_on', '편성일', (451, 302, 534, 324)),
    _Field('callup_unit', '동원소집부대', (136, 330, 215, 353)),
    _Field('branch', '군별', (116, 420, 167, 435)),
    _Field('rank', '계급', (229, 420, 286, 435)),
    _Field('discharge_date', '전역일', (229, 440, 286, 455), 8.5),
    _Field('hold_kind', '교육훈련 보류 구분', (62, 653, 214, 675)),
    _Field('hold_occupation', '교육훈련 보류 직종', (221, 653, 373, 675)),
    _Field('hold_period', '교육훈련 보류 기간', (380, 653, 534, 675)),
    _Field('delay_type', '교육훈련 연기 훈련 구분', (62, 744, 213, 766)),
    _Field('delay_reason', '교육훈련 연기 사유', (220, 744, 372, 766)),
    _Field('delay_period', '교육훈련 연기 기간', (379, 744, 534, 766)),
)


def _too_long(label: str) -> HTTPException:
    return HTTPException(422, f'{label} 내용이 예비군 편성카드 칸에 들어가지 않습니다. 내용을 확인해 주세요.')


def _text(value: str, label: str) -> str:
    text = str(value or '').strip().replace('\r\n', '\n').replace('\r', '\n').replace('\t', '    ')
    if any(not _font().has_glyph(ord(char)) for char in text if char != '\n'):
        raise HTTPException(422, f'{label}에 PDF로 표시할 수 없는 문자가 있습니다.')
    return text


def _wrap(text: str, width: float, size: float) -> list[str]:
    """Break Korean and Latin text without abbreviating or dropping characters."""
    lines = []
    for paragraph in text.split('\n'):
        line, length = '', 0.0
        for char in paragraph:
            char_width = _font().text_length(char, fontsize=size)
            if line and length + char_width > width:
                lines.append(line)
                line, length = '', 0.0
            line += char
            length += char_width
        lines.append(line)
    return lines


def _wrap_dates(text: str, width: float, size: float) -> list[str]:
    # A complete YYYY.MM.DD fits the date column. Break a range before its
    # separator, or a session list after its comma, to keep each date intact.
    text = re.sub(r'\s*([~∼～])\s*', r'\n\1 ', text)
    text = re.sub(r',\s*', ',\n', text)
    return _wrap(text, width, size)


def _height(lines: list[str], size: float) -> float:
    glyph_height = (_font().ascender - _font().descender) * size
    return glyph_height + (glyph_height + .35) * (len(lines) - 1)


def _write_lines(page: pymupdf.Page, rect: pymupdf.Rect, lines: list[str], size: float,
                 *, center: bool = False) -> None:
    top = rect.y0 + (rect.height - _height(lines, size)) / 2
    advance = (_font().ascender - _font().descender) * size + .35
    for index, line in enumerate(lines):
        left = rect.x0
        if center:
            left += (rect.width - _font().text_length(line, fontsize=size)) / 2
        page.insert_text((left, top + _font().ascender * size + index * advance), line,
                         fontname=_FONT_NAME, fontsize=size, color=(0, 0, 0), overlay=True)


def _write(page: pymupdf.Page, field: _Field, value: str, *, center: bool = False) -> None:
    text = _text(value, field.label)
    if not text:
        return
    rect = pymupdf.Rect(field.bounds)
    size = field.size
    while size >= _MIN_FONT_SIZE:
        lines = _wrap(text, rect.width, size)
        if _height(lines, size) <= rect.height and all(
                _font().text_length(line, fontsize=size) <= rect.width for line in lines):
            _write_lines(page, rect, lines, size, center=center)
            return
        size = round(size - .25, 2)
    raise _too_long(field.label)


@dataclass(frozen=True)
class _Row:
    year: int
    cells: tuple[list[str], ...]
    height: float
    size: float


def _row(year: int, record: TrainingRecord) -> _Row:
    values = tuple(_text(getattr(record, key), _HEADERS[index + 1].replace('\n', ' '))
                   for index, key in enumerate(_RECORD_KEYS))
    size = _BODY_SIZE
    # An exceptionally long single record can use the whole continuation page,
    # but never shrink below a readable minimum or lose the end of the record.
    while size >= _MIN_FONT_SIZE:
        cells = tuple((_wrap_dates if index == 1 else _wrap)(
                          value, _COLUMNS[index + 2] - _COLUMNS[index + 1] - 6, size)
                      for index, value in enumerate(values))
        height = max(22.0, max(_height(lines, size) for lines in cells) + 6)
        if height <= _TABLE_BOTTOM - _CONTINUATION_TOP - _HEADER_HEIGHT:
            return _Row(year, cells, height, size)
        size = round(size - .25, 2)
    raise _too_long(f'{year}년차 훈련 기록')


def _rows(card: FormationCard) -> list[_Row]:
    rows = []
    seen = set()
    for year in card.years:
        if year.service_year < 1 or year.service_year in seen:
            raise HTTPException(422, '교육훈련 연차는 1년차부터 중복 없이 제공해야 합니다.')
        seen.add(year.service_year)
        rows.extend(_row(year.service_year, record) for record in (year.records or [TrainingRecord()]))
    return rows


def _table(page: pymupdf.Page, top: float, rows: list[_Row]) -> None:
    """Draw real vector rules and selectable text; no fixed blank filler rows."""
    bottom = top + _HEADER_HEIGHT + sum(row.height for row in rows)
    shape = page.new_shape()
    shape.draw_rect(pymupdf.Rect(_COLUMNS[0], top, _COLUMNS[-1], top + _HEADER_HEIGHT))
    shape.finish(color=None, fill=(.8, .8, .8))
    shape.draw_rect(pymupdf.Rect(_COLUMNS[0], top, _COLUMNS[-1], bottom))
    shape.finish(color=(.35, .35, .35), width=.8)
    for x in _COLUMNS[1:-1]:
        shape.draw_line((x, top), (x, bottom))
    shape.draw_line((_COLUMNS[0], top + _HEADER_HEIGHT), (_COLUMNS[-1], top + _HEADER_HEIGHT))
    y = top + _HEADER_HEIGHT
    group_top = y
    for index, row in enumerate(rows):
        y += row.height
        group_ends = index + 1 == len(rows) or rows[index + 1].year != row.year
        if index + 1 < len(rows):
            shape.draw_line((_COLUMNS[0] if group_ends else _COLUMNS[1], y), (_COLUMNS[-1], y))
        if group_ends:
            _write(page, _Field('year', '연차', (_COLUMNS[0] + 2, group_top, _COLUMNS[1] - 2, y), 9),
                   f'{row.year}년차', center=True)
            group_top = y
    shape.finish(color=(.55, .55, .55), width=.4)
    shape.commit(overlay=False)
    for index, title in enumerate(_HEADERS):
        _write(page, _Field('header', title, (_COLUMNS[index] + 2, top + 2,
                                             _COLUMNS[index + 1] - 2, top + _HEADER_HEIGHT - 2), 8.5),
               title, center=True)
    y = top + _HEADER_HEIGHT
    for row in rows:
        for index, lines in enumerate(row.cells):
            rect = pymupdf.Rect(_COLUMNS[index + 1] + 3, y + 3, _COLUMNS[index + 2] - 3, y + row.height - 3)
            _write_lines(page, rect, lines, row.size, center=index in (2, 3, 4, 5))
        y += row.height


def _continuation(document: pymupdf.Document, card: FormationCard) -> pymupdf.Page:
    page = document.new_page(width=595, height=841)
    page.insert_font(fontname=_FONT_NAME, fontbuffer=_font().buffer)
    _write(page, _Field('title', '제목', (58, 65, 536, 90), 15), '예비군 편성카드', center=True)
    identity = ' · '.join(value for value in (card.fields.get('name', ''), card.fields.get('military_number', '')) if value)
    _write(page, _Field('identity', '성명·군번', (58, 94, 360, 111), 9), identity)
    _write(page, _Field('date', '출력일', (365, 94, 536, 111), 9),
           f'출력일 {card.printed_on:%Y.%m.%d}', center=True)
    _write(page, _Field('section', '표 제목', (58, 114, 536, 130), 10),
           '병력동원 훈련소집 및 교육훈련 기록사항 (계속)')
    _write(page, _Field('page', '쪽 번호', (58, 776, 536, 792), 8), f'제{len(document)}쪽', center=True)
    return page


def _open_template() -> pymupdf.Document:
    path = template_path()
    if not path.is_file():
        raise HTTPException(503, '원본 예비군 편성카드 PDF 양식을 찾을 수 없습니다.')
    try:
        document = pymupdf.open(path)
        valid = (not document.needs_pass and len(document) == 2 and all(
            tuple(page.rect) == (0, 0, 595, 841) for page in document))
        if valid:
            texts = [''.join(page.get_text().split()) for page in document]
            valid = ('예비군편성카드' in texts[0] and '군복무사항' in texts[0]
                     and '병력동원훈련소집및교육훈련기록사항' in texts[1]
                     and document[1].search_for('20', clip=pymupdf.Rect(426, 116, 501, 130)))
        if valid:
            return document
        document.close()
    except (OSError, RuntimeError, ValueError):
        pass
    raise HTTPException(503, '원본 예비군 편성카드 PDF 양식의 규격이나 내용을 확인해 주세요.')


def render_card(card: FormationCard) -> bytes:
    """Return a filled copy; source files and application data are never changed."""
    with _open_template() as document:
        rows = _rows(card)
        first = document[0]
        first.insert_font(fontname=_FONT_NAME, fontbuffer=_font().buffer)
        for field in _FIELDS:
            _write(first, field, card.fields.get(field.key, ''))
        page = document[1]
        # Remove only the date example and the variable training table, including
        # its old vector rules. All other original labels, tables and footer stay.
        page.add_redact_annot(pymupdf.Rect(56, 389, 538, 770), fill=None, cross_out=False)
        page.add_redact_annot(pymupdf.Rect(426, 116, 501, 130), fill=None, cross_out=False)
        page.apply_redactions(images=0, graphics=1)
        page.insert_font(fontname=_FONT_NAME, fontbuffer=_font().buffer)
        _write(page, _Field('printed_on', '출력일', (426, 116, 532, 130), 10),
               f'{card.printed_on:%Y.%m.%d}')
        top, pending = _TABLE_TOP, rows
        while True:
            chunk, used = [], top + _HEADER_HEIGHT
            for row in pending:
                if used + row.height > _TABLE_BOTTOM + .001:
                    break
                chunk.append(row)
                used += row.height
            _table(page, top, chunk)
            pending = pending[len(chunk):]
            if not pending:
                break
            page = _continuation(document, card)
            top = _CONTINUATION_TOP
        document.subset_fonts()
        return document.tobytes(garbage=4, deflate=True)
