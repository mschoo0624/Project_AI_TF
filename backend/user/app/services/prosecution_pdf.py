"""Fill the original complaint form, expanding its rows without clipping content."""

from dataclasses import dataclass, replace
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
    min_size: float = _MIN_FONT_SIZE
    extra_height: float = 0.0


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
    _Field('reason', '고발이유', (71, 533, 551, 568), multiline=True,
           min_size=9.5, extra_height=20),
    _Field('evidence', '증거자료', (71, 614, 551, 638), multiline=True),
    _Field('repeat_note', '초범·재범 비고', (71, 664, 551, 693), multiline=True),
)

# Original row ends, including the two unruled narrative areas. Extra space is
# inserted just above these boundaries so labels and horizontal rules stay intact.
_ROW_ENDS = (175.368, 194.547, 242.495, 259.996, 274.740, 289.483,
             425.894, 448.669, 474.441, 498.774, 568.0, 638.0, 694.0)
_PAGE_WIDTH, _PAGE_HEIGHT = 595.0, 841.0
_MARGIN = 42.0
_BOTTOM_MARGIN = 28.0


@dataclass(frozen=True)
class _Expansion:
    at: float
    height: float
    keys: frozenset[str]


def _too_long(label: str) -> HTTPException:
    return HTTPException(422, f'{label} 내용이 원본 고발장 칸에 들어가지 않습니다. 내용을 줄여 주세요.')


def _wrap(text: str, width: float, size: float) -> list[str]:
    """Wrap without dropping characters; Korean can break between any characters."""
    lines: list[str] = []
    for paragraph in text.split('\n'):
        line, length = '', 0.0
        for character in paragraph:
            char_width = _font().text_length(character, fontsize=size)
            if line and length + char_width > width:
                boundary = line.rfind(' ') + 1
                if boundary:
                    lines.append(line[:boundary])
                    line = line[boundary:]
                    length = _font().text_length(line, fontsize=size)
                else:
                    lines.append(line)
                    line, length = '', 0.0
            line += character
            length += char_width
        lines.append(line)
    return lines


def _text(text: str, label: str) -> str:
    text = text.strip().replace('\r\n', '\n').replace('\r', '\n').replace('\t', '    ')
    if any(not _font().has_glyph(ord(character)) for character in text if character != '\n'):
        raise HTTPException(422, f'{label}에 PDF로 표시할 수 없는 문자가 있습니다.')
    return text


def _line_height(size: float) -> float:
    return (_font().ascender - _font().descender) * size


def _height(lines: list[str], size: float) -> float:
    return _line_height(size) + (_line_height(size) + .3) * (len(lines) - 1)


def _fit(field: _Field, text: str) -> tuple[float, list[str]] | None:
    if not field.multiline and '\n' in text:
        return None
    rect = pymupdf.Rect(field.bounds)
    size = field.size
    while size >= field.min_size:
        lines = _wrap(text, rect.width, size) if field.multiline else [text]
        if _height(lines, size) <= rect.height and all(_font().text_length(line, fontsize=size) <= rect.width for line in lines):
            return size, lines
        size = round(size - .25, 2)
    return None


def _write(page: pymupdf.Page, field: _Field, text: str, *, top_align: bool = False) -> None:
    text = _text(text, field.label)
    if not text:
        return
    layout = _fit(field, text)
    if layout is None:
        raise _too_long(field.label)
    size, lines = layout
    rect = pymupdf.Rect(field.bounds)
    top = rect.y0 if top_align else rect.y0 + (rect.height - _height(lines, size)) / 2
    for index, line in enumerate(lines):
        width = _font().text_length(line, fontsize=size)
        left = rect.x0
        if field.align == pymupdf.TEXT_ALIGN_RIGHT:
            left = rect.x1 - width
        elif field.align == pymupdf.TEXT_ALIGN_CENTER:
            left += (rect.width - width) / 2
        page.insert_text((left, top + _font().ascender * size + index * (_line_height(size) + .3)), line,
                         fontsize=size, fontname=_FONT_NAME, color=(0, 0, 0), overlay=True)


def _expansions(fields: dict[str, str]) -> list[_Expansion]:
    rows: dict[float, list[_Field]] = {}
    for field in _FIELDS:
        bottom = next(end for end in _ROW_ENDS if end >= field.bounds[3])
        rows.setdefault(bottom, []).append(field)
    result = []
    for bottom, row in rows.items():
        # Reserved space is identical for blank, short and full default text.
        extra = max(field.extra_height for field in row)
        for field in row:
            text = _text(_value(fields, field.key), field.label)
            rect = pymupdf.Rect(field.bounds)
            reserved = replace(field, bounds=(rect.x0, rect.y0, rect.x1, rect.y1 + extra))
            if text and _fit(reserved, text) is None:
                lines = _wrap(text, rect.width, field.size)
                extra = max(extra, _height(lines, field.size) + 1 - rect.height)
        if extra > 0:
            result.append(_Expansion(bottom - .8, extra, frozenset(field.key for field in row)))
    return result


def _shift(y: float, expansions: list[_Expansion]) -> float:
    return y + sum(item.height for item in expansions if item.at < y)


def _vertical_rules(page: pymupdf.Page, y: float) -> dict[float, dict]:
    rules = {}
    for drawing in page.get_drawings():
        rect = drawing['rect']
        if rect.width < .01 and rect.y0 < y < rect.y1:
            previous = rules.get(rect.x0)
            if previous is None or drawing['width'] > previous['width']:
                rules[rect.x0] = drawing
    return rules


def _copy_band(target: pymupdf.Page, source: pymupdf.Document,
               start: float, end: float, top: float) -> None:
    target.show_pdf_page(pymupdf.Rect(0, top, _PAGE_WIDTH, top + end - start), source, 0,
                         clip=pymupdf.Rect(0, start, _PAGE_WIDTH, end))
    # A Form's BBox alone can leave stroke hairlines at the edge. An explicit
    # PDF clipping path keeps neighboring table borders out of this band.
    stream = target.get_contents()[-1]
    height = end - start
    clip = f'q 0 {target.rect.height - top - height:.6f} {_PAGE_WIDTH:.6f} {height:.6f} re W n\n'
    content = target.parent.xref_stream(stream)
    target.parent.update_stream(stream, clip.encode('ascii') + content + b'\nQ')


def _page_break(limit: float, start: float, blocks: list[tuple[float, float]],
                lines: list[tuple[float, float]]) -> float:
    # Keep a row/section together when it fits on a fresh page. Oversized rows
    # continue between text lines, never through a glyph or its descenders.
    for top, bottom in blocks:
        if start < top < limit < bottom and bottom - top <= _PAGE_HEIGHT - _MARGIN - _BOTTOM_MARGIN:
            limit = top
    while True:
        crossing = [top for top, bottom in lines if top - .05 < limit < bottom + .05]
        if not crossing:
            return limit
        limit = min(crossing) - .1


def _flow(source: pymupdf.Document, fields: dict[str, str], expansions: list[_Expansion]) -> pymupdf.Document:
    """Move original vector bands; grow whitespace and rules, never scale labels."""
    with pymupdf.open() as canvas:
        page = canvas.new_page(width=_PAGE_WIDTH, height=_PAGE_HEIGHT + sum(e.height for e in expansions))
        page.insert_font(fontname=_FONT_NAME, fontbuffer=_font().buffer)
        previous, offset = 0.0, 0.0
        for item in expansions:
            _copy_band(page, source, previous, item.at, previous + offset)
            previous, offset = item.at, offset + item.height
        _copy_band(page, source, previous, _PAGE_HEIGHT, previous + offset)
        offset = 0.0
        for item in expansions:
            top = item.at + offset
            for x, rule in _vertical_rules(source[0], item.at).items():
                page.draw_line((x, top), (x, top + item.height), color=rule['color'], width=rule['width'])
            offset += item.height
        for field in _FIELDS:
            expansion = next((item for item in expansions if field.key in item.keys), None)
            if expansion:
                x0, y0, x1, y1 = field.bounds
                top = _shift(y0, expansions)
                adjusted = replace(field, bounds=(x0, top, x1, top + y1 - y0 + expansion.height), multiline=True)
                _write(page, adjusted, _value(fields, field.key), top_align=True)

        text_lines = [(line['bbox'][1], line['bbox'][3]) for block in page.get_text('dict')['blocks']
                      if 'lines' in block for line in block['lines']]
        end = max(bottom for _, bottom in text_lines) + 1
        original_blocks = [(0, 132), (132, 175.368), (175.368, 194.547),
                           (208, 242.495), (242.495, 259.996), (259.996, 274.740),
                           (274.740, 289.483), (300, 370), (378, 425.894),
                           (425.894, 448.669), (448.669, 474.441), (474.441, 498.774),
                           (511, 568), (571, 638), (640, 786)]
        blocks = [(_shift(top, expansions), _shift(bottom, expansions)) for top, bottom in original_blocks]
        tables = [(_shift(top, expansions), _shift(bottom, expansions), left, right)
                  for top, bottom, left, right in ((156.189, 194.547, 58.049, 554.102),
                                                 (227.751, 289.483, 59.488, 555.541),
                                                 (403.119, 498.774, 58.049, 554.102))]
        document = pymupdf.open()
        start = 0.0
        while start < end:
            top = 0.0 if len(document) == 0 else _MARGIN
            limit = min(start + _PAGE_HEIGHT - _BOTTOM_MARGIN - top, end)
            stop = _page_break(limit, start, blocks, text_lines) if limit < end else end
            target = document.new_page(width=_PAGE_WIDTH, height=_PAGE_HEIGHT)
            _copy_band(target, canvas, start, stop, top)
            for first, last, left, right in tables:
                for boundary in (start, stop):
                    if first < boundary < last:
                        y = top + boundary - start
                        target.draw_line((left, y), (right, y), width=.36)
            start = stop
        return document


def _value(fields: dict[str, str], key: str) -> str:
    value = fields.get(key, '').strip()
    if key == 'repeat_note':
        return f'비고: {value}' if value else ''
    # Older saved fields may include these printed labels. Use the form's own
    # labels instead of duplicating them, without modifying stored documents.
    if key == 'commander':
        return re.sub(r'\s*부대장\s*$', '', value).strip()
    labels = {'office_phone': '사무실', 'mobile_phone': '휴대폰', 'phone': '휴대폰',
              'home_phone': '자택', 'work_phone': '사무실'}
    if key in labels:
        return re.sub(r'^\s*\(?\s*' + labels[key] + r'\s*\)?\s*', '', value)
    return value


def _legal_heading(fields: dict[str, str]) -> tuple[str, str] | None:
    law = _value(fields, 'law') or _value(fields, 'offense')
    if '병역법' not in law:
        return None
    laws = [name for name in ('예비군법', '병역법') if name in law]
    return (
        f"{'·'.join(laws)} 위반자 고발장",
        f"고발인은 피고발인을 {' 및 '.join(laws)} 위반죄로 고발하니 처벌하여 주시기 바랍니다.",
    )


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
    """Return a filled copy, growing rows and continuing on A4 pages as needed."""
    path = template_path()
    if not path.is_file():
        raise HTTPException(503, '원본 고발장 PDF 양식을 찾을 수 없습니다.')
    with pymupdf.open(path) as document:
        if len(document) != 1 or tuple(document[0].rect) != (0, 0, 595, 841):
            raise HTTPException(503, '원본 고발장 PDF 양식의 규격이 올바르지 않습니다.')
        page = document[0]
        # Remove sample values, and adapt the reserve-law form's heading only
        # when the complaint also concerns the Military Service Act.
        number_placeholder = page.search_for('[0000-00호]')
        police_placeholder = page.search_for('○○')
        if not number_placeholder or len(police_placeholder) != 1:
            raise HTTPException(503, '원본 고발장 PDF 양식을 확인해 주세요.')
        number_bounds = pymupdf.Rect(number_placeholder[0])
        for rect in number_placeholder[1:]:
            number_bounds.include_rect(rect)
        for rect in (number_bounds, police_placeholder[0]):
            page.add_redact_annot(rect, fill=None, cross_out=False)
        heading = _legal_heading(fields)
        if heading:
            # This is an adapted complaint, not the official reserve-law form.
            for bounds in ((56, 54, 540, 70), (56, 80, 540, 103), (70, 325, 540, 367)):
                page.add_redact_annot(pymupdf.Rect(bounds), fill=None, cross_out=False)
        page.apply_redactions(images=0, graphics=0)
        page.insert_font(fontname=_FONT_NAME, fontbuffer=_font().buffer)
        if heading:
            _write(page, _Field('title', '고발장 제목', (56, 78, 540, 106), 20,
                               align=pymupdf.TEXT_ALIGN_CENTER), heading[0])
            _write(page, _Field('intent', '고발취지', (71, 325, 551, 368), 14,
                               multiline=True), heading[1])
        expansions = _expansions(fields)
        expanded_keys = {key for item in expansions for key in item.keys}
        for field in _FIELDS:
            if field.key not in expanded_keys:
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
        if expansions:
            with _flow(document, fields, expansions) as expanded:
                expanded.subset_fonts()
                return expanded.tobytes(garbage=4, deflate=True)
        document.subset_fonts()
        return document.tobytes(garbage=4, deflate=True)
