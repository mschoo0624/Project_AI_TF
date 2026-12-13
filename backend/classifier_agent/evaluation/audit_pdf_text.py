"""Compare extracted text against preserved demo-PDF fixture values."""
import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = Path(__file__).with_name('fixtures') / 'demo_pdf_fields.json'


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('extraction_dir', type=Path)
    args = parser.parse_args()
    source = FIXTURE
    fixture = json.loads(source.read_text(encoding='utf-8'))
    bodies, default = fixture['bodies'], fixture['default_body']
    results = []
    for path in sorted(args.extraction_dir.glob('*.lines.json')):
        name = path.name.removesuffix('.lines.json')
        text = '\n'.join(p['text'] for p in json.loads(path.read_text(encoding='utf-8'))['pages'])
        expected = bodies.get(name, default)
        fields = [{'label': label, 'value': value, 'label_found': label in text, 'value_found': value in text}
                  for label, value in expected]
        results.append({'file': name+'.pdf', 'body_fields': fields,
                        'matches_generator_fields': all(x['label_found'] and x['value_found'] for x in fields)})
    report = {'source': source.relative_to(ROOT).as_posix(),
              'sha256': hashlib.sha256(source.read_bytes()).hexdigest(),
              'method': 'Literal BODY/default label and value occurrence checks against full page text; not OCR accuracy or full layout validation.',
              'files': len(results), 'matched_files': sum(x['matches_generator_fields'] for x in results),
              'body_fields': sum(len(x['body_fields']) for x in results), 'results': results}
    out = args.extraction_dir/'generator_text_audit.json'
    with out.open('x', encoding='utf-8') as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
    print({k: v for k, v in report.items() if k != 'results'})


if __name__ == '__main__':
    main()
