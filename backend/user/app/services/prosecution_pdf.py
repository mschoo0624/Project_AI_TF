"""Fill the supplied complaint PDF without rebuilding its form or adding pages."""

from dataclasses import dataclass
from datetime import date
from functools import lru_cache
import os
from pathlib import Path
import re

from fastapi import HTTPException
import pymupdf


_TEMPLATE_NAME = '[별지 6] 예비군법 위반자 고발장(예비군 조직·편성과 운영에 관한 훈령).pdf'
_FONT_NAME = 'ProsecutionKorean'
_MIN_FONT_SIZE = 7.5


def template_path() -> Path:
    """Locate the untouched form in a source checkout or packaged installation."""
    configured = os.environ.get('PROSECUTION_TEMPLATE_PATH')
    if configured:
        return Path(configured).expanduser().resolve()
    return Path(__file__).resolve().parents[4] / 'frontend' / 'src' / 'assets' / _TEMPLATE_NAME


@lru_cache(maxsize=1)
def _font() -> pymupdf.Font:
    # PyMuPDF bundles this font, so Korean output needs no system font or download.
    return pymupdf.Font('korea')


@dataclass(frozen=True)
class _Field:
    key: str
    label: str
    bounds: tuple[float, float, float, float]
    size: float = 9.5
    multiline: bool = False
    align: int = pymupdf.TEXT_ALIGN_LEFT


# Coordinates are points on the supplied 595 x 841 page. Rectangles only occupy
# empty spaces; the existing role, phone, date and signature labels stay intact.
_FIELDS = (
    _Field('commander', '대표자', (130, 157, 210, 174), align=pymupdf.TEXT_ALIGN_RIGHT),
    _Field('complainant_address', '고발인 주소', (338, 157, 551, 174)),
    _Field('office_phone', '고발인 사무실 전화', (174, 176, 267, 193)),
    _Field('mobile_phone', '고발인 휴대폰', (314, 176, 551, 193)),
    _Field('name', '성명', (146, 228, 267, 242)),
    _Field('birth_digits', '주민번호 앞자리', (360, 228, 552, 242)),
    _Field('address', '현거주지', (146, 243, 331, 259)),
    _Field('phone', '피고발인 휴대폰', (193, 260, 275, 274)),
    _Field('home_phone', '피고발인 자택 전화', (313, 260, 420, 274)),
    _Field('work_phone', '피고발인 사무실 전화', (468, 260, 552, 274)),
    _Field('reserve_unit', '예비군 소속부대', (146, 275, 267, 289)),
    _Field('rank', '예비역 계급', (348, 275, 402, 289)),
    _Field('military_number', '군번', (467, 275, 552, 289)),
    _Field('offense', '범죄명', (133, 405, 261, 424), multiline=True),
    _Field('law', '적용법조', (334, 405, 551, 424), multiline=True),
    _Field('period', '훈련기간', (133, 427, 261, 447), multiline=True),
    _Field('location', '훈련장소', (334, 427, 551, 447), multiline=True),
    _Field('delivered_at', '소집통지서 전달일시', (133, 450, 261, 473), multiline=True),
    _Field('deliverer', '전달자', (334, 450, 410, 473)),
    _Field('recipient', '수령자', (475, 450, 551, 473)),
    _Field('summary', '범죄사실요약', (133, 476, 551, 497), multiline=True),
    _Field('reason', '고발이유', (71, 533, 551, 568), multiline=True),
    _Field('evidence', '증거자료', (71, 614, 551, 638), multiline=True),
)


def _too_long(label: str) -> HTTPException:
    return HTTPException(422, f'{label} 내용이 원본 고발장 칸에 들어가지 않습니다. 내용을 줄여 주세요.')


def _wrap(text: str, width: float, size: float) -> list[str]:
    """Wrap without dropping characters; Korean can break between any characters."""
    lines: list[str] = []
    for paragraph in text.split('\n'):
        line = ''
        for character in paragraph:
            if line and _font().text_length(line + character, fontsize=size) > width:
                lines.append(line)
                line = character
            else:
                line += character
        lines.append(line)
    return lines


def _write(page: pymupdf.Page, field: _Field, text: str) -> None:
    text = text.strip().replace('\r\n', '\n').replace('\r', '\n').replace('\t', '    ')
    if not text:
        return
    if any(not _font().has_glyph(ord(character)) for character in text if character != '\n'):
        raise HTTPException(422, f'{field.label}에 PDF로 표시할 수 없는 문자가 있습니다.')
    if not field.multiline and '\n' in text:
        raise _too_long(field.label)
    rect = pymupdf.Rect(field.bounds)
    # Check actual embedded font metrics before writing any text. Failed sizing
    # attempts never leave partially drawn or clipped text on the page.
    size = field.size
    while size >= _MIN_FONT_SIZE:
        lines = _wrap(text, rect.width, size) if field.multiline else [text]
        height = (_font().ascender - _font().descender) * size
        advance = height + .3
        total_height = height + advance * (len(lines) - 1)
        if total_height <= rect.height and all(_font().text_length(line, fontsize=size) <= rect.width for line in lines):
            top = rect.y0 + (rect.height - total_height) / 2
            for index, line in enumerate(lines):
                width = _font().text_length(line, fontsize=size)
                left = rect.x1 - width if field.align == pymupdf.TEXT_ALIGN_RIGHT else rect.x0
                page.insert_text((left, top + _font().ascender * size + index * advance), line,
                                 fontsize=size, fontname=_FONT_NAME, color=(0, 0, 0), overlay=True)
            return
        size = round(size - .25, 2)
    raise _too_long(field.label)


def _value(fields: dict[str, str], key: str) -> str:
    value = fields.get(key, '').strip()
    # Older saved fields may include these printed labels. Use the form's own
    # labels instead of duplicating them, without modifying stored documents.
    if key == 'commander':
        return re.sub(r'\s*부대장\s*$', '', value).strip()
    labels = {'office_phone': '사무실', 'mobile_phone': '휴대폰', 'phone': '휴대폰',
              'home_phone': '자택', 'work_phone': '사무실'}
    if key in labels:
        return re.sub(r'^\s*\(?\s*' + labels[key] + r'\s*\)?\s*', '', value)
    return value


def _write_date(page: pymupdf.Page, value: str) -> None:
    if not value:
        return
    match = re.fullmatch(r'(\d{4})\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일', value)
    match = match or re.fullmatch(r'(\d{4})[-./](\d{1,2})[-./](\d{1,2})\.?', value)
    if not match:
        raise HTTPException(422, '작성일은 YYYY년 M월 D일 형식으로 입력해 주세요.')
    parts = tuple(map(int, match.groups()))
    try:
        date(*parts)
    except ValueError as error:
        raise HTTPException(422, '작성일을 올바른 날짜로 입력해 주세요.') from error
    for key, value, bounds in zip(('year', 'month', 'day'), parts,
                                   ((191, 704, 230, 723), (252, 704, 282, 723), (307, 704, 342, 723))):
        _write(page, _Field(key, '작성일', bounds, 13, align=pymupdf.TEXT_ALIGN_RIGHT), str(value))


def render_document(fields: dict[str, str]) -> bytes:
    """Return a filled original PDF; reject content that cannot fit legibly."""
    path = template_path()
    if not path.is_file():
        raise HTTPException(503, '원본 고발장 PDF 양식을 찾을 수 없습니다.')
    with pymupdf.open(path) as document:
        if len(document) != 1 or tuple(document[0].rect) != (0, 0, 595, 841):
            raise HTTPException(503, '원본 고발장 PDF 양식의 규격이 올바르지 않습니다.')
        page = document[0]
        # These are example values in the original, not labels. Only these two
        # placeholders are removed; all table lines and fixed text are retained.
        number_placeholder = page.search_for('[0000-00호]')
        police_placeholder = page.search_for('○○')
        if not number_placeholder or len(police_placeholder) != 1:
            raise HTTPException(503, '원본 고발장 PDF 양식을 확인해 주세요.')
        number_bounds = pymupdf.Rect(number_placeholder[0])
        for rect in number_placeholder[1:]:
            number_bounds.include_rect(rect)
        for rect in (number_bounds, police_placeholder[0]):
            page.add_redact_annot(rect, fill=None, cross_out=False)
        page.apply_redactions(images=0, graphics=0)
        page.insert_font(fontname=_FONT_NAME, fontbuffer=_font().buffer)
        for field in _FIELDS:
            _write(page, field, _value(fields, field.key))
        number = _value(fields, 'number')
        if number:
            _write(page, _Field('number', '문서번호', (400, 109, 538, 130), 14,
                               align=pymupdf.TEXT_ALIGN_RIGHT), f'[{number}]')
        _write_date(page, _value(fields, 'date'))
        _write(page, _Field('commander', '고발인', (252, 731, 307, 749), 13,
                           align=pymupdf.TEXT_ALIGN_RIGHT), _value(fields, 'commander'))
        police = re.sub(r'\s*귀중\s*$', '', _value(fields, 'police'))
        police = re.sub(r'\s*경찰서\s*$', '', police).strip()
        _write(page, _Field('police', '수신 경찰서', (110, 765, 272, 785), 14,
                           align=pymupdf.TEXT_ALIGN_RIGHT), police)
        selected = fields.get('repeat', '')
        if selected not in {'', 'first', 'repeat'}:
            raise HTTPException(422, '초범·재범 선택값이 올바르지 않습니다.')
        if selected:
            left = 412 if selected == 'first' else 477
            # Mark inside the existing square; do not replace its printed glyph.
            page.draw_line((left + 1, 649), (left + 3, 652), width=1, overlay=True)
            page.draw_line((left + 3, 652), (left + 7, 646), width=1, overlay=True)
        document.subset_fonts()
        return document.tobytes(garbage=4, deflate=True)
