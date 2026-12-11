"""Bundle already-generated PDFs without a database, renderer, or live server."""
import asyncio
from io import BytesIO
from unittest.mock import AsyncMock
from urllib.parse import unquote
from zipfile import ZIP_STORED, ZipFile

import pymupdf
import pytest
from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.testclient import TestClient

from user.app.api import prosecution_documents as api
from user.app.database import get_db
from user.app.formation_card import pdf as formation_pdf
from user.app.formation_card import router as formation_router
from user.app.models.user import User
from user.app.services import prosecution_attachments, prosecution_pdf
from user.app.services.auth import get_current_user
from user.app.worklog.events import match_operation


def make_pdf(text: str, pages: int = 1) -> bytes:
    with pymupdf.open() as document:
        for _ in range(pages):
            document.new_page().insert_text((36, 36), text)
        return document.tobytes()


@pytest.fixture
def pdfs():
    return {'complaint': make_pdf('Synthetic complaint'),
            'formation_card': make_pdf('Synthetic formation card', pages=2)}


@pytest.fixture
def bundle_api(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('Bundle download must not access business data or regenerate either PDF.')

    monkeypatch.setattr(api, 'render_document', forbidden)
    monkeypatch.setattr(prosecution_pdf, 'render_document', forbidden)
    monkeypatch.setattr(formation_pdf, 'render_card', forbidden)
    monkeypatch.setattr(formation_router, 'render_card', forbidden)
    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[get_db] = forbidden
    app.dependency_overrides[get_current_user] = lambda: User(
        id=1, username='tester', unit_code='1234', is_active=True,
    )
    with TestClient(app) as client:
        yield client


def upload_bundle(client, pdfs):
    return client.post('/prosecution-documents/download-bundle', files={
        field: ('../../untrusted-name.pdf', content, 'application/pdf')
        for field, content in pdfs.items()
    })


def test_bundle_preserves_both_pdf_bytes_and_uses_fixed_names(bundle_api, pdfs):
    assert match_operation('POST', '/prosecution-documents/download-bundle') is None
    response = upload_bundle(bundle_api, pdfs)
    assert response.status_code == 200, response.text
    assert response.headers['content-type'] == 'application/zip'
    assert response.headers['cache-control'] == 'no-store'
    disposition = response.headers['content-disposition']
    assert disposition.startswith('attachment; filename=prosecution-documents.zip;')
    assert unquote(disposition.split("filename*=UTF-8''")[1]) == '고발장_첨부자료.zip'
    with ZipFile(BytesIO(response.content)) as bundle:
        assert bundle.namelist() == ['고발장.pdf', '예비군 편성카드.pdf']
        assert bundle.read('고발장.pdf') == pdfs['complaint']
        assert bundle.read('예비군 편성카드.pdf') == pdfs['formation_card']
        assert all(item.compress_type == ZIP_STORED for item in bundle.infolist())


@pytest.mark.parametrize('field', ['complaint', 'formation_card'])
@pytest.mark.parametrize('content', [b'', b'not a PDF', b'%PDF-1.7\ninvalid\n%%EOF'])
def test_bundle_rejects_empty_or_invalid_pdf(bundle_api, pdfs, field, content):
    pdfs[field] = content
    response = upload_bundle(bundle_api, pdfs)
    assert response.status_code == 422
    label = '고발장' if field == 'complaint' else '예비군 편성카드'
    assert label in response.json()['detail']


@pytest.mark.parametrize('field', ['complaint', 'formation_card'])
def test_bundle_rejects_truncated_pdf(bundle_api, pdfs, field):
    pdfs[field] = pdfs[field][:len(pdfs[field]) // 2]
    response = upload_bundle(bundle_api, pdfs)
    assert response.status_code == 422
    assert '손상' in response.json()['detail']


@pytest.mark.parametrize('field', ['complaint', 'formation_card'])
def test_bundle_limits_each_upload_and_accepts_exact_limit(bundle_api, pdfs, field, monkeypatch):
    limit = max(map(len, pdfs.values()))
    monkeypatch.setattr(api, 'MAX_BUNDLE_PDF_BYTES', limit)
    assert upload_bundle(bundle_api, pdfs).status_code == 200
    pdfs[field] += b'x' * (limit + 1 - len(pdfs[field]))
    response = upload_bundle(bundle_api, pdfs)
    assert response.status_code == 413
    assert '10 MiB' in response.json()['detail']


def test_bundle_requires_complaint_pdf(bundle_api, pdfs):
    del pdfs['complaint']
    assert upload_bundle(bundle_api, pdfs).status_code == 422


def test_manual_complaint_without_attachments_downloads_as_zip(bundle_api, pdfs):
    response = upload_bundle(bundle_api, {'complaint': pdfs['complaint']})
    assert response.status_code == 200, response.text
    with ZipFile(BytesIO(response.content)) as bundle:
        assert bundle.namelist() == ['고발장.pdf']
        assert bundle.read('고발장.pdf') == pdfs['complaint']


@pytest.mark.parametrize(('actor_id', 'unit_code', 'expected'), [
    (None, '1234', 401), (1, None, 422),
])
def test_bundle_keeps_existing_complaint_authentication(bundle_api, pdfs, actor_id, unit_code, expected):
    bundle_api.app.dependency_overrides[get_current_user] = lambda: User(
        id=actor_id, username='tester', unit_code=unit_code, is_active=True,
    )
    assert upload_bundle(bundle_api, pdfs).status_code == expected


@pytest.mark.parametrize('invalid_field', [None, 'complaint', 'formation_card'])
def test_uploads_are_bounded_and_closed_even_after_validation_failure(pdfs, invalid_field):
    if invalid_field:
        pdfs[invalid_field] = b''
    uploads = {field: UploadFile(file=BytesIO(content), filename=f'{field}.pdf')
               for field, content in pdfs.items()}
    for upload in uploads.values():
        upload.read = AsyncMock(wraps=upload.read)
    if invalid_field:
        with pytest.raises(HTTPException) as error:
            asyncio.run(api.download_bundle(**uploads))
        assert error.value.status_code == 422
    else:
        assert asyncio.run(api.download_bundle(**uploads)).status_code == 200
    for field, upload in uploads.items():
        assert upload.file.closed
        if invalid_field == 'complaint' and field == 'formation_card':
            upload.read.assert_not_awaited()
        else:
            upload.read.assert_awaited_once_with(api.MAX_BUNDLE_PDF_BYTES + 1)


def generic_bundle(client, pdfs, files, *, legacy_card=False):
    uploads = [('complaint', ('complaint.pdf', pdfs['complaint'], 'application/pdf'))]
    if legacy_card:
        uploads.append(('formation_card', ('card.pdf', pdfs['formation_card'], 'application/pdf')))
    uploads.extend(('attachments', item) for item in files)
    return client.post('/prosecution-documents/download-bundle', files=uploads)


def test_bundle_preserves_multiple_generic_files_and_original_names(bundle_api, pdfs):
    files = [('예비군 편성카드.pdf', pdfs['formation_card'], 'application/pdf'),
             ('확인서.hwp', b'original-hwp', 'application/x-hwp'),
             ('증거 사진.png', b'original-image', 'image/png'),
             ('other.zip', b'original-archive', 'application/zip')]
    response = generic_bundle(bundle_api, pdfs, files)
    assert response.status_code == 200, response.text
    with ZipFile(BytesIO(response.content)) as bundle:
        assert bundle.namelist() == ['고발장.pdf', *[item[0] for item in files]]
        assert bundle.read('고발장.pdf') == pdfs['complaint']
        for name, content, _ in files:
            assert bundle.read(name) == content
        assert all(item.compress_type == ZIP_STORED for item in bundle.infolist())


def test_bundle_sanitizes_paths_and_keeps_all_files_when_names_collide(bundle_api, pdfs):
    files = [('..\\sub/고발장.pdf', b'not-overwritten', 'application/pdf'),
             ('../예비군 편성카드.pdf', b'second-card', 'application/pdf'),
             ('../evidence.txt', b'first', 'text/plain'),
             ('evidence (2).txt', b'preexisting-suffix', 'text/plain'),
             ('EVIDENCE.TXT', b'case-collision', 'text/plain'),
             ('../folder/증거:자료.txt', b'safe-name', 'text/plain')]
    response = generic_bundle(bundle_api, pdfs, files, legacy_card=True)
    assert response.status_code == 200, response.text
    with ZipFile(BytesIO(response.content)) as bundle:
        assert bundle.namelist() == ['고발장.pdf', '예비군 편성카드.pdf', '고발장 (2).pdf',
                                     '예비군 편성카드 (2).pdf', 'evidence.txt', 'evidence (2).txt',
                                     'EVIDENCE (3).TXT', '증거_자료.txt']
        assert bundle.read('고발장.pdf') == pdfs['complaint']
        for archived_name, (_, original, _) in zip(bundle.namelist()[2:], files):
            assert bundle.read(archived_name) == original


def test_bundle_handles_duplicate_maximum_length_names(bundle_api, pdfs):
    filename = '가' * 196 + '.txt'
    response = generic_bundle(bundle_api, pdfs, [(filename, b'first', 'text/plain'),
                                                 (filename, b'second', 'text/plain')])
    assert response.status_code == 200, response.text
    with ZipFile(BytesIO(response.content)) as bundle:
        names = bundle.namelist()[1:]
        assert len(names) == len(set(names)) == 2
        assert all(len(name) <= 200 for name in names)
        assert bundle.read(names[0]) == b'first'
        assert bundle.read(names[1]) == b'second'


def test_generic_bundle_bounds_files_total_and_count(bundle_api, pdfs, monkeypatch):
    monkeypatch.setattr(prosecution_attachments, 'MAX_ATTACHMENT_BYTES', 6)
    monkeypatch.setattr(prosecution_attachments, 'MAX_TOTAL_ATTACHMENT_BYTES', 10)
    monkeypatch.setattr(prosecution_attachments, 'MAX_ATTACHMENT_COUNT', 2)
    def file(content):
        return ('data.bin', content, 'application/octet-stream')
    assert generic_bundle(bundle_api, pdfs, [file(b'123456'), file(b'1234')]).status_code == 200
    assert generic_bundle(bundle_api, pdfs, [file(b'1234567')]).status_code == 413
    assert generic_bundle(bundle_api, pdfs, [file(b'123456'), file(b'12345')]).status_code == 413
    assert generic_bundle(bundle_api, pdfs, [file(b'1')] * 3).status_code == 413
    assert generic_bundle(bundle_api, pdfs, [file(b'')]).status_code == 422


def test_legacy_card_counts_toward_attachment_limits(bundle_api, pdfs, monkeypatch):
    files = [('manual.txt', b'x', 'text/plain')]
    monkeypatch.setattr(prosecution_attachments, 'MAX_ATTACHMENT_COUNT', 1)
    assert generic_bundle(bundle_api, pdfs, files, legacy_card=True).status_code == 413
    monkeypatch.setattr(prosecution_attachments, 'MAX_ATTACHMENT_COUNT', 20)
    monkeypatch.setattr(prosecution_attachments, 'MAX_TOTAL_ATTACHMENT_BYTES', len(pdfs['formation_card']))
    assert generic_bundle(bundle_api, pdfs, [], legacy_card=True).status_code == 200
    assert generic_bundle(bundle_api, pdfs, files, legacy_card=True).status_code == 413


@pytest.mark.parametrize('invalid', [None, 'complaint', 'attachment'])
def test_generic_upload_streams_are_bounded_and_closed_after_errors(pdfs, invalid):
    complaint = UploadFile(file=BytesIO(b'' if invalid == 'complaint' else pdfs['complaint']), filename='complaint.pdf')
    attachments = [UploadFile(file=BytesIO(b'' if invalid == 'attachment' else b'first'), filename='first.txt'),
                   UploadFile(file=BytesIO(b'second'), filename='second.txt')]
    for upload in [complaint, *attachments]:
        upload.read = AsyncMock(wraps=upload.read)
    if invalid:
        with pytest.raises(HTTPException) as error:
            asyncio.run(api.download_bundle(complaint=complaint, attachments=attachments))
        assert error.value.status_code == 422
    else:
        assert asyncio.run(api.download_bundle(complaint=complaint, attachments=attachments)).status_code == 200
    assert all(upload.file.closed for upload in [complaint, *attachments])
    complaint.read.assert_awaited_once_with(api.MAX_BUNDLE_PDF_BYTES + 1)
    for position, upload in enumerate(attachments):
        if invalid == 'complaint' or (invalid == 'attachment' and position == 1):
            upload.read.assert_not_awaited()
        else:
            upload.read.assert_awaited_once_with(prosecution_attachments.MAX_ATTACHMENT_BYTES + 1)
