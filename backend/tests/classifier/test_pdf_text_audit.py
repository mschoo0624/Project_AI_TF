import json
from pathlib import Path

from backend.classifier_agent.evaluation import audit_pdf_text


def test_pdf_text_audit_uses_data_fixture_without_legacy_generator(tmp_path, monkeypatch):
    fixture = json.loads(audit_pdf_text.FIXTURE.read_text(encoding='utf-8'))
    for name, fields in [('employment', fixture['bodies']['employment']), ('unknown', fixture['default_body'])]:
        value = {'pages': [{'text': '\n'.join(label + ': ' + value for label, value in fields)}]}
        (tmp_path / f'{name}.lines.json').write_text(json.dumps(value), encoding='utf-8')
    monkeypatch.setattr('sys.argv', ['audit_pdf_text', str(tmp_path)])
    audit_pdf_text.main()
    report = json.loads((tmp_path / 'generator_text_audit.json').read_text(encoding='utf-8'))
    assert report['files'] == report['matched_files'] == 2
    assert Path(report['source']).name == 'demo_pdf_fields.json'
    assert all(row['matches_generator_fields'] for row in report['results'])
