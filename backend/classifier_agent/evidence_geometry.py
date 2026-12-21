"""Display-only evidence geometry from printed characters and ruled cells."""
from functools import lru_cache
from datetime import date
import re

import pdfplumber


_LABELS = {
    'subject_name': ('성명', '이름'),
    'subject_service_number': ('군번',),
    'subject_birth_date': ('생년월일', '출생일'),
    'patient_resident_number': ('주민등록번호', '주민번호', '생년월일'),
}


def _compact(text):
    return re.sub(r'\s+', '', text)


def _literal(text):
    return r'\s*'.join(re.escape(char) for char in _compact(text))


def _value_pattern(value):
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
        try:
            parsed = date.fromisoformat(value)
        except ValueError:
            pass
        else:
            def component(number):
                return (r'0?\s*' if number < 10 else '') + _literal(str(number))
            return (r'(?<!\d)' + _literal(str(parsed.year)) + r'\s*(?:년|[-./])\s*'
                    + component(parsed.month) + r'\s*(?:월|[-./])\s*'
                    + component(parsed.day) + r'(?!\d)(?:\s*일|\.)?')
    return _literal(value)


@lru_cache(maxsize=16)
def _page_geometry(path, modified, size, page_number):
    # Materialize text and edge data before closing the file. Fields on the same
    # page then share parsing, without retaining an open PDF or changing sources.
    with pdfplumber.open(path, unicode_norm='NFC') as pdf:
        if not 1 <= page_number <= len(pdf.pages):
            return None
        page = pdf.pages[page_number - 1]
        body = page.filter(lambda obj: obj.get('object_type') != 'char' or not (
            abs(obj.get('matrix', (1, 0, 0, 1, 0, 0))[1]) > .01
            or abs(obj.get('matrix', (1, 0, 0, 1, 0, 0))[2]) > .01))
        return {
            'text': body.get_textmap(), 'chars': tuple(body.chars), 'bounds': page.bbox,
            'horizontal': tuple(edge for edge in body.edges if edge.get('orientation') == 'h' and edge['x1'] - edge['x0'] > 5),
            'vertical': tuple(edge for edge in body.edges if edge.get('orientation') == 'v' and edge['bottom'] - edge['top'] > 5),
        }


def _box(match):
    return match['x0'], match['top'], match['x1'], match['bottom']


def _contains(outer, inner, tolerance=1.5):
    return bool(outer) and (outer[0] - tolerance <= inner[0] and inner[2] <= outer[2] + tolerance
                           and outer[1] - tolerance <= inner[1] and inner[3] <= outer[3] + tolerance)


def _cell(geometry, box):
    """Find the smallest ruled cell enclosing the glyphs, including open edges.

    Each horizontal pair must cover this column. A short rule in another column
    therefore cannot cut a merged cell. An open outer edge is inferred only from
    two real horizontal rules and at least one full-height vertical divider.
    """
    x0, top, x1, bottom = box
    cells = []
    uppers = [edge for edge in geometry['horizontal'] if edge['top'] <= top + 1]
    lowers = [edge for edge in geometry['horizontal'] if edge['top'] >= bottom - 1]
    for upper in uppers:
        for lower in lowers:
            a, c = max(upper['x0'], lower['x0']), min(upper['x1'], lower['x1'])
            b, d = upper['top'], lower['top']
            if d - b < 5 or not _contains((a, b, c, d), box):
                continue
            dividers = [edge['x0'] for edge in geometry['vertical']
                        if a - 1 <= edge['x0'] <= c + 1 and edge['top'] <= b + 2 and edge['bottom'] >= d - 2]
            # Snap near-coincident outer rule endpoints to the actual divider.
            boundaries = sorted(dividers + [endpoint for endpoint in (a, c)
                                             if not any(abs(endpoint - x) <= 1 for x in dividers)])
            left = [x for x in boundaries if x <= x0 + 1]
            right = [x for x in boundaries if x >= x1 - 1]
            if not left or not right:
                continue
            a, c = max(left), min(right)
            if c <= a or any(a + 1 < x < c - 1 for x in boundaries):
                continue
            if not any(abs(x - a) <= 1 or abs(x - c) <= 1 for x in dividers):
                continue
            if any(b + 1 < edge['top'] < d - 1 and edge['x0'] <= a + 1 and edge['x1'] >= c - 1
                   for edge in geometry['horizontal']):
                continue
            cells.append((a, b, c, d))
    return min(cells, key=lambda cell: (cell[2] - cell[0]) * (cell[3] - cell[1])) if cells else None


def _line_runs(chars, split_gaps=True):
    rows = []
    for char in sorted((char for char in chars if char['text'].strip()), key=lambda char: (char['top'], char['x0'])):
        row = next((row for row in rows if abs(row[0]['top'] - char['top']) < 3), None)
        if row is None:
            rows.append([char])
        else:
            row.append(char)
    runs = []
    for row in rows:
        run = []
        for char in sorted(row, key=lambda char: char['x0']):
            if split_gaps and run and char['x0'] - run[-1]['x1'] > max(5, char.get('size', 10), run[-1].get('size', 10)):
                runs.append(run)
                run = []
            run.append(char)
        if run:
            runs.append(run)
    return runs


def _run_box(run):
    return (min(char['x0'] for char in run), min(char['top'] for char in run),
            max(char['x1'] for char in run), max(char['bottom'] for char in run))


def _paragraph_start(run):
    text = ''.join(char['text'] for char in run)
    # Enumerated instructions and explicit field labels start a new paragraph.
    return bool(re.match(r'(?:[①-⑳]|\d{1,2}(?:의\d+)?[.)]|[가-힣][.)](?=.)|[•※]|[A-Za-z_가-힣]{1,24}[:：])', text))


def _paragraphs(geometry, runs):
    groups = []
    for run in runs:
        box = _run_box(run)
        size = max(char.get('size', box[3] - box[1]) for char in run)
        cell = _cell(geometry, box)
        connected = []
        for group in groups:
            previous = _run_box(group['runs'][-1])
            gap = box[1] - previous[3]
            same_column = abs(box[0] - group['left']) <= 1.5 * min(size, group['size'])
            indentation_reset = len(group['runs']) > 1 and box[0] < previous[0] - size * .6
            separated = any(previous[3] - 1 <= edge['top'] <= box[1] + 1
                            and edge['x0'] < min(previous[2], box[2]) - 2
                            and edge['x1'] > max(previous[0], box[0]) + 2 for edge in geometry['horizontal'])
            if (-1 <= gap <= .8 * min(size, group['size']) and same_column
                    and abs(size - group['size']) <= min(size, group['size']) * .2
                    and cell == group['cell'] and not indentation_reset and not separated
                    and not _paragraph_start(run)):
                connected.append(group)
        if len(connected) == 1:
            connected[0]['runs'].append(run)
        else:
            groups.append({'runs': [run], 'left': box[0], 'size': size, 'cell': cell})
    return groups


def _text_boxes(geometry, match, padding=2, split_gaps=True, expand_paragraph=True):
    """Bound connected printed lines once, without crossing paragraph or cell gaps."""
    if expand_paragraph:
        if 'paragraphs' not in geometry:
            geometry['paragraphs'] = _paragraphs(geometry, _line_runs(geometry['chars']))
        matched = {_run_box([char]) for char in match['chars'] if char['text'].strip()}
        groups = [group for group in geometry['paragraphs']
                  if any(_run_box([char]) in matched for run in group['runs'] for char in run)]
    else:
        groups = _paragraphs(geometry, _line_runs(match['chars'], split_gaps=split_gaps))
    a, b, c, d = geometry['bounds']
    boxes = []
    for group in groups:
        if expand_paragraph and group['cell']:
            box = group['cell']
        else:
            left, top, right, bottom = _run_box([char for run in group['runs'] for char in run])
            box = (max(a, left - padding), max(b, top - padding), min(c, right + padding), min(d, bottom + padding))
        if box not in boxes:
            boxes.append(box)
    return sorted(boxes, key=lambda box: (box[1], box[0]))


def _unique_match(matches, region):
    if len(matches) == 1:
        return matches[0]
    located = [match for match in matches if _contains(region, _box(match))]
    return located[0] if len(located) == 1 else None


def _adjacent(label, value):
    return (abs(label[2] - value[0]) <= 2 and label[1] <= value[1] + 2 and label[3] >= value[3] - 2)


def display_boxes(path, modified, size, page_number, value, region, key, definition, quote=None):
    geometry = _page_geometry(path, modified, size, page_number)
    if geometry is None:
        return ()
    text = geometry['text']
    has_value = isinstance(value, str) and bool(_compact(value))
    value_pattern = definition.get('value_pattern') if has_value else None
    if value_pattern:
        pattern = re.compile(value_pattern.lstrip('^'), re.MULTILINE)
        if 'value' in pattern.groupindex:
            phrases = [match for match in text.search(pattern)
                       if _compact(match['groups'][pattern.groupindex['value'] - 1]) == _compact(value)]
            phrase = _unique_match(phrases, region)
            if phrase:
                cell = _cell(geometry, _box(phrase))
                if cell is None or cell[3] - cell[1] > 2 * (phrase['bottom'] - phrase['top']) + 8:
                    return tuple(_text_boxes(geometry, phrase, padding=4, split_gaps=False, expand_paragraph=False))

    matches = text.search(_value_pattern(value)) if has_value else []
    quoted = _unique_match(text.search(_literal(quote)), region) if isinstance(quote, str) and _compact(quote) else None
    # A field may cite instructions on another page where its value is absent.
    # Locate that actual quote rather than borrowing a value from another area.
    if quoted:
        supported = [match for match in matches if _contains(_box(quoted), _box(match))]
        if supported:
            matches = supported
        else:
            cell = _cell(geometry, _box(quoted))
            return (cell,) if cell else tuple(_text_boxes(geometry, quoted))
    if not matches:
        return ()
    labels = []
    for label in _LABELS.get(key, (definition.get('label', ''),)):
        if not label:
            continue
        for match in text.search(_literal(label)):
            cell = _cell(geometry, _box(match))
            if cell and cell not in labels:
                labels.append(cell)
    candidates = []
    for match in matches:
        cell = _cell(geometry, _box(match))
        adjacent = [label for label in labels if cell and _adjacent(label, cell)]
        candidates.append((match, cell, adjacent))
    labelled = [candidate for candidate in candidates if candidate[2]]
    chosen = _unique_match([candidate[0] for candidate in labelled or candidates], region)
    if chosen is None:
        return ()
    _, cell, adjacent = next(candidate for candidate in candidates if candidate[0] is chosen)
    if not cell:
        return tuple(_text_boxes(geometry, chosen))
    # Preserve an already correct cell's rounding and existing display bounds.
    if region and max(abs(a - b) for a, b in zip(region, cell)) <= 1:
        return (region,)
    return tuple(sorted([cell] + adjacent, key=lambda box: (round(box[1], 3), round(box[0], 3))))
