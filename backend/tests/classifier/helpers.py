"""Synthetic extracted fields and verification context; no live documents or services."""

def document(kind, values, id='test-document'):
    text = '\n'.join(f'{k}: {str(v)}' for k, v in values.items())
    return {'document_id': id, 'application_type': kind, 'fields': {
        k: {'value': v, 'status': 'explicit_negative' if v is False else 'observed', 'errors': [],
            'evidence': [{'document_id': id, 'page': 1, 'quote': f'{k}: {str(v)}'}]}
        for k, v in values.items()},
        'pdf': {'status': 'extracted', 'pages': [{'number': 1, 'text': text}]}}


def context(**kwargs):
    base = {'applicant_name': '홍길동', 'applicant_service_number': '22-1',
            'documents_acceptable': True, 'training_scope_applicable': True, 'patient_identity_confirmed': True,
            'training_start': '2026-05-10', 'training_end': '2026-05-10'}
    return {k: {'value': v, 'source': 'synthetic test fixture'} for k, v in (base | kwargs).items()}


def illness(**kwargs):
    return document('postponement.illness', {
        'subject_name': '홍길동', 'subject_service_number': '22-1', 'document_title': '입원확인서',
        'inpatient_status': True, 'admission_date': '2026-05-09', 'discharge_date': '2026-05-10'} | kwargs)
