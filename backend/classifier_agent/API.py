"""Stage 1/2 extraction and stage 3 verification; independent of approval writes."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore
from uuid import uuid4
from typing import Literal
from concurrent.futures import ThreadPoolExecutor, CancelledError
from contextlib import asynccontextmanager
from copy import deepcopy
from io import BytesIO
from datetime import date
import logging
import pdfplumber
import os
import re
import httpx

from fastapi import APIRouter, Depends, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from .extraction import ModelError, catalog, extract_application, selected_fields
from .verification import BASE, Evaluation, rules_catalog, verify_application
from .periods import document_period
from . import submissions
from .layout import refine_evidence_boxes
from .review_decision import apply_decision, linked_postponement, prepare_review, require_complete
from .decision_history import actor_name
from user.app.models.user import User
from user.app.services.auth import get_current_user

@asynccontextmanager
async def lifespan(app):
    start_analysis_service()
    try:
        yield
    finally:
        stop_analysis_service()


def start_analysis_service():
    interrupt_analysis_jobs('서버가 재시작되었습니다. 다시 분석해 주세요.')
    if jobs_closed: reset_analysis_executor()


def interrupt_analysis_jobs(message):
    for id in submissions.unfinished_ids():
        def interrupt(row):
            if row.get('analysis_state') in ('queued', 'analyzing'):
                row.update(analysis_state='failed', analysis_error=message)
        submissions.update(id, interrupt)


def stop_analysis_service():
    global jobs_closed
    jobs_closed = True
    interrupt_analysis_jobs('서버가 종료되어 분석이 중단되었습니다. 다시 분석해 주세요.')
    jobs.shutdown(wait=False, cancel_futures=True)


def reset_analysis_executor():
    global jobs, jobs_closed
    jobs = ThreadPoolExecutor(max_workers=1, thread_name_prefix='pdf-analysis')
    jobs_closed = False


router = APIRouter()
busy = BoundedSemaphore(1)
render_busy = BoundedSemaphore(1)
jobs = ThreadPoolExecutor(max_workers=1, thread_name_prefix='pdf-analysis')
jobs_closed = False


def queue_analysis(id):
    try:
        if jobs_closed: raise RuntimeError('Analysis service is stopping')
        jobs.submit(analyze_submission, id)
    except RuntimeError as exc:
        submissions.update(id, lambda row: row.update(analysis_state='failed', analysis_error='서버가 종료 중입니다. 다시 분석해 주세요.'))
        raise HTTPException(503, '분석 서비스를 사용할 수 없습니다. 서버 재시작 후 다시 시도하세요.') from exc


def _sync_verification_geometry(item, previous_evidence):
    """Update display boxes only; never recalculate a persisted verification."""
    verification = item.get('verification')
    if not verification:
        return
    fields = item.get('extraction', {}).get('fields', {})
    definitions = catalog()[0]['fields']

    def origin(proof):
        return {key: value for key, value in proof.items() if key != 'bbox'}

    def boxes(proofs):
        result = []
        for proof in proofs:
            box = proof.get('bbox')
            if box not in result:
                result.append(box)
        return result

    def contains(outer, inner):
        return bool(outer and inner) and (outer[0] - 1.5 <= inner[0] and inner[2] <= outer[2] + 1.5
                                         and outer[1] - 1.5 <= inner[1] and inner[3] <= outer[3] + 1.5)

    def replace(proof, keys):
        candidates = []
        for key in keys:
            originals = [entry for entry in previous_evidence.get(key, []) if origin(entry) == origin(proof)]
            if not originals:
                continue
            updated = [entry for entry in fields.get(key, {}).get('evidence', []) if origin(entry) == origin(proof)]
            if not updated:
                return [proof]
            old_boxes, new_boxes = boxes(originals), boxes(updated)
            if new_boxes == old_boxes:
                # A previously saved verification may already have a narrower box.
                candidates.append([proof.get('bbox')])
                continue
            if len(old_boxes) > 1:
                # Saved line bands may now form one paragraph. Only collapse a
                # known old region when its whole provenance group fits the box.
                if (len(new_boxes) != 1 or proof.get('bbox') not in old_boxes
                        or not all(contains(new_boxes[0], box) for box in old_boxes)):
                    return [proof]
            candidates.append(new_boxes)
        if (not candidates or any(candidate != candidates[0] for candidate in candidates[1:])
                or candidates[0] == [proof.get('bbox')]):
            return [proof]
        return [{**proof, 'bbox': box} for box in candidates[0]]

    def visit(checks):
        for check in checks:
            keys = set(check.get('required_fields') or [])
            pending = list(keys)
            while pending:
                for source in definitions.get(pending.pop(), {}).get('source_fields', []):
                    if source not in keys:
                        keys.add(source)
                        pending.append(source)
            if keys and isinstance(check.get('evidence'), list):
                check['evidence'] = [updated for proof in check['evidence'] for updated in replace(proof, keys)]
            visit(check.get('children') or [])

    visit(verification.get('checks') or [])


def review_item(item):
    item['received_on'] = submissions.received_on(item)
    try:
        fields = (item.get('extraction') or {}).get('fields', {})
        previous_evidence = {key: deepcopy(field.get('evidence', [])) for key, field in fields.items()}
        refine_evidence_boxes(submissions.root()/(item['id']+'.pdf'), fields)
        _sync_verification_geometry(item, previous_evidence)
    except Exception:
        # Coordinate refinement must not prevent review of a damaged original.
        logging.getLogger(__name__).warning('Could not refine PDF evidence positions for %s', item['id'])
    return prepare_review(item)


def _verification_context(item, context):
    # 신청일은 접수 기록에서만 읽는다. 시험 원서 접수일 등 PDF의 날짜는 별도 근거다.
    received = submissions.received_on(item)
    if received:
        context['application_date'] = {'value': received, 'source': f"submission:{item['id']}:received_on"}
    return context


def analyze_submission(id):
    with busy:
        if submissions.analysis_state(id)[0] != 'queued': return
        run_id = None
        def start(row):
            if row.get('analysis_state') != 'queued': raise CancelledError()
            row.update(analysis_state='analyzing', analysis_error=None)
        try:
            item = submissions.update(id, start)
            run_id = item.get('analysis_run')
            def cancelled():
                return submissions.analysis_state(id) != ('analyzing', run_id)
            extraction = extract_application(submissions.root()/(id+'.pdf'), item['application_type'],
                applicant_name=item['applicant_name'] or None,
                cancelled=cancelled)
            verification = verify_application([extraction], _verification_context(item, {}))
            def finish(row):
                if row.get('analysis_state') != 'analyzing' or row.get('analysis_run') != run_id: return
                field = extraction.get('fields', {}).get('subject_name', {})
                name = field.get('value') if field.get('status') == 'observed' else None
                row.update(extraction=extraction, verification=verification, analysis_state='completed',
                           analysis_completed_at=submissions.now(), review_checks={}, review_revision=row.get('review_revision', 0)+1)
                if not row.get('applicant_name') and isinstance(name, str): row['applicant_name'] = name
            finished = submissions.update(id, finish)
            if finished.get('analysis_state') == 'completed' and finished['status'] == 'pending' and finished.get('analysis_run') == run_id:
                try:
                    base = os.getenv('BUSINESS_API_URL', 'http://127.0.0.1:8002').rstrip('/')
                    response = httpx.post(base+'/postponements/resolve-applicant', json={'submission_id': id}, timeout=15)
                    response.raise_for_status()
                    linked = response.json()['submission']
                    if linked.get('military_number'):
                        response = httpx.post(base+'/postponements/verify', json={
                            'person_id': linked['military_number'], 'submission_id': id,
                            'documents': [extraction], 'context': {}}, timeout=30)
                        response.raise_for_status()
                except httpx.HTTPError:
                    logging.getLogger(__name__).warning('Automatic applicant linking unavailable for %s; manual linking remains available', id)
        except CancelledError:
            pass
        except Exception:
            logging.getLogger(__name__).exception('PDF analysis failed: %s', id)
            def fail(row):
                if row.get('analysis_state') in ('queued', 'analyzing') and row.get('analysis_run') == run_id:
                    row.update(analysis_state='failed', analysis_error='PDF 분석에 실패했습니다. 파일과 분석 서버를 확인한 뒤 다시 시도하세요.')
            submissions.update(id, fail)


class ContextFact(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    value: str | bool | int | None
    source: str = Field(min_length=1, max_length=1000)


class VerificationRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    documents: list[dict] = Field(min_length=1, max_length=20)
    context: dict[str, ContextFact] = Field(default_factory=dict)


@router.get('/verification-rules')
def verification_rules():
    return rules_catalog()


@router.get('/verification-sources/{table}')
def verification_source(table: int):
    if table not in (5, 6, 7):
        raise HTTPException(404, '존재하지 않는 기준표입니다.')
    entries = rules_catalog()['types'].values()
    source = next(e['citation'] for e in entries if e['citation']['table'] == table)
    return FileResponse(BASE/source['path'], media_type='application/pdf')


@router.get('/submissions/{id}/training-overlap')
def training_overlap(id: str, start: date, end: date):
    """Read-only date comparison; never replace the persisted training context."""
    if start > end:
        raise HTTPException(422, '훈련 시작일이 종료일보다 늦습니다.')
    item = stored(id)
    require_complete(item)
    entry = rules_catalog()['types'][item['application_type']]
    context = dict(item.get('context', {}))
    context.update(training_start={'value': start.isoformat(), 'source': '화면 비교 날짜'},
                   training_end={'value': end.isoformat(), 'source': '화면 비교 날짜'})
    evaluator = Evaluation([item['extraction']], context)
    def periods(rules):
        for rule in rules:
            if rule.get('op') in ('overlap', 'window', 'point_window', 'date_occurs_in_period') and 'context.training_start' in rule.get('fields', []):
                yield evaluator.evaluate(rule)
            yield from periods(rule.get('children', []))
    checks = list(periods(entry.get('common', []) + entry['checks'] + entry.get('comparison_checks', [])))
    suggestion = document_period(item)
    endpoints = [suggestion['date_evidence'][key] for key in ('start_date', 'end_date')]
    if suggestion['status'] == 'suggested' and all(point['value'] and point['evidence'] for point in endpoints):
        period_start, period_end = (date.fromisoformat(point['value']) for point in endpoints)
        overlaps = period_start <= end and start <= period_end
        checks.append({
            'id': 'suggested_period_overlap', 'label': '문서 근거 기간과 훈련 기간 대조',
            'status': 'pass' if overlaps else 'fail',
            'required_fields': list(dict.fromkeys(field for point in endpoints for field in point['fields'])),
            'evidence': [proof for point in endpoints for proof in point['evidence']],
            'values': {'start_date': period_start.isoformat(), 'end_date': period_end.isoformat(),
                       'context.training_start': start.isoformat(), 'context.training_end': end.isoformat()},
            'message': suggestion['basis'],
        })
    return {'overlaps': any(check['status'] == 'pass' for check in checks), 'checks': checks}


@router.get('/verification-view/{application_type}')
def verification_view(application_type: str):
    entry = rules_catalog()['types'].get(application_type)
    if not entry:
        raise HTTPException(404, '신청 유형을 찾을 수 없습니다.')
    source = entry['citation']
    with render_busy, pdfplumber.open(BASE/source['path']) as pdf:
        page = pdf.pages[source['page']-1]
        boxes = []
        reason_numbers = set()
        tables = page.find_tables()
        normalize = lambda text: re.sub(r'[^가-힣A-Za-z0-9]', '', text).replace('및', '').replace('또는', '')
        title = normalize(source['item'])
        # Only match the item column, not incidental mentions in another rule.
        for table in tables:
            for row, cells in zip(table.rows, table.extract()):
                label = normalize(cells[0] or '')
                if label.isdigit() and len(cells) > 1:
                    label = normalize(cells[1] or '')
                if title and title in label:
                    boxes.append(list(row.bbox))
                    number = normalize(cells[0] or '')
                    if number.isdigit(): reason_numbers.add(number)
        if not boxes:
            pattern = r'\W*'.join(map(re.escape, re.sub(r'\W', '', source['item'])))
            for match in page.search(pattern) if pattern else []:
                boxes.append([match['x0'], match['top'], match['x1'], match['bottom']])
        return {**source, 'reason_number': next(iter(reason_numbers)) if len(reason_numbers) == 1 else None,
                'width': page.width, 'height': page.height, 'boxes': boxes}


@router.get('/verification-sources/{table}/pages/{page_number}/image')
def verification_page_image(table: int, page_number: int):
    entry = next((e for e in rules_catalog()['types'].values() if e['citation']['table'] == table), None)
    if not entry: raise HTTPException(404, '기준표를 찾을 수 없습니다.')
    with render_busy, pdfplumber.open(BASE/entry['citation']['path']) as pdf:
        if not 1 <= page_number <= len(pdf.pages): raise HTTPException(404, '페이지를 찾을 수 없습니다.')
        image = pdf.pages[page_number-1].to_image(resolution=300, antialias=True).original
        output = BytesIO()
        image.save(output, format='PNG')
    return Response(output.getvalue(), media_type='image/png')


@router.post('/verify')
def verify(payload: VerificationRequest):
    try:
        return verify_application(payload.documents, {k: v.model_dump() for k, v in payload.context.items()})
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise HTTPException(422, '검증 입력을 확인하세요: ' + str(exc)) from exc


@router.get('/application-types')
def application_types():
    return list(catalog()[1].values())


@router.get('/field-definitions')
def field_definitions():
    return catalog()[0]['fields']


@router.get('/submissions')
def submission_list(summary: bool = False):
    if summary:
        return submissions.list_summaries()
    return [review_item(item) for item in submissions.list_all() if not item.get('archived')]


def stored(id, *, review=True):
    try:
        item = submissions.get(id)
        return review_item(item) if review else item
    except KeyError as exc: raise HTTPException(404, '제출 건을 찾을 수 없습니다.') from exc


@router.get('/submissions/{id}')
def submission_detail(id: str):
    return stored(id)


@router.get('/submissions/{id}/pdf')
def submission_pdf(id: str, download: bool = False):
    item = stored(id, review=False)
    path = submissions.root() / (item['id'] + '.pdf')
    if not path.is_file(): raise HTTPException(404, '원본 PDF를 찾을 수 없습니다.')
    return FileResponse(path, media_type='application/pdf', filename=item['filename'] if download else None,
                        content_disposition_type='attachment' if download else 'inline')


@router.post('/submissions', status_code=202)
def create_submission(application_type: str = Form(...), military_number: str = Form(''),
                      applicant_name: str = Form(''), file: UploadFile = File(...),
                      received_on: str | None = Form(None)):
    try: application, _ = selected_fields(application_type)
    except ValueError as exc: raise HTTPException(422, str(exc)) from exc
    id = 'qwen_' + uuid4().hex
    path = None
    completed = False
    try:
        created_at = submissions.now()
        received_on = submissions.validate_receipt(received_on, created_at)
        path = submissions.root() / (id + '.pdf')
        write_upload(file, path)
        item = submissions.save({'id': id, 'filename': Path(file.filename or 'document.pdf').name,
            'saved_path': f'/submissions/{id}/pdf', 'military_number': military_number.strip(),
            'applicant_name': applicant_name, 'application_type': application_type,
            'reason_category': application['label'], 'extraction': {'fields': {}, 'application_type': application_type},
            'analysis_state': 'queued', 'analysis_error': None, 'review_checks': {}, 'review_revision': 0,
            'verification': None, 'context': {}, 'status': 'pending', 'note': None,
            'confirmation_requested': False, 'created_at': created_at, 'received_on': received_on,
            'decided_at': None})
        completed = True
        queue_analysis(id)
        return review_item(item)
    except ValueError as exc: raise HTTPException(422, str(exc)) from exc
    except ModelError as exc: raise HTTPException(503, str(exc)) from exc
    finally:
        file.file.close()
        if not completed and path: path.unlink(missing_ok=True)


@router.post('/submissions/{id}/cancel')
def cancel_submission(id: str):
    stored(id)
    def cancel(row):
        if row.get('analysis_state') not in ('queued', 'analyzing'):
            raise HTTPException(409, '현재 분석 중인 문서만 취소할 수 있습니다.')
        row.update(analysis_state='cancelled', cancelled_at=submissions.now())
    return review_item(submissions.update(id, cancel))


@router.post('/submissions/{id}/retry')
def retry_submission(id: str):
    stored(id)
    def retry(row):
        if row.get('analysis_state') != 'failed' and not (row.get('reanalysis') and row.get('analysis_state') == 'cancelled'):
            raise HTTPException(409, '실패하거나 취소된 재검토만 다시 시도할 수 있습니다.')
        row.update(analysis_state='queued', analysis_run=uuid4().hex, analysis_error=None, review_checks={}, review_revision=row.get('review_revision', 0)+1)
    item = submissions.update(id, retry)
    queue_analysis(id)
    return review_item(item)


@router.post('/submissions/{id}/reanalyze', status_code=202)
def reanalyze_submission(id: str):
    stored(id)
    def restart(row):
        require_complete(row)
        if row.get('archived'): raise HTTPException(409, '보관 처리된 문서는 재검토할 수 없습니다.')
        row.update(analysis_state='queued', analysis_run=uuid4().hex, reanalysis=True,
                   analysis_error=None, review_checks={}, review_revision=row.get('review_revision', 0)+1)
    item = submissions.update(id, restart)
    queue_analysis(id)
    return review_item(item)


@router.get('/submissions/{id}/pages/{page}/image')
def page_image(id: str, page: int):
    stored(id, review=False)
    with render_busy, pdfplumber.open(submissions.root()/(id+'.pdf')) as pdf:
        if page < 1 or page > len(pdf.pages): raise HTTPException(404, '해당 페이지가 없습니다.')
        image = pdf.pages[page-1].to_image(resolution=180, antialias=True).original
        output = BytesIO(); image.save(output, format='PNG')
    return Response(output.getvalue(), media_type='image/png', headers={'Cache-Control': 'private, max-age=3600'})


class ReviewChecks(BaseModel):
    checks: dict[str, StrictBool]
    revision: int


@router.patch('/submissions/{id}/review-checks')
def save_review_checks(id: str, payload: ReviewChecks):
    item = stored(id); require_complete(item)
    allowed = {entry['id'] for entry in item['review_items']}
    if not payload.checks.keys() <= allowed: raise HTTPException(422, '알 수 없는 검토 항목입니다.')
    if item['status'] != 'pending' or item.get('review_revision', 0) != payload.revision:
        raise HTTPException(409, '검토 기록이 변경되었습니다. 새로고침 후 다시 확인하세요.')
    # Older clients may still call this endpoint. Return their draft without
    # persisting it; only the final decision request records review checks.
    return {**item, 'review_checks': payload.checks}


class StoredVerification(BaseModel):
    context: dict[str, ContextFact] = Field(default_factory=dict)


class IdentityRequest(BaseModel):
    military_number: str = Field(min_length=1)
    applicant_name: str = Field(min_length=1)


@router.post('/submissions/{id}/identity')
def set_identity(id: str, payload: IdentityRequest):
    require_complete(stored(id))
    def mutate(current):
        if current['status'] != 'pending' or current.get('military_number'):
            raise HTTPException(409, '이미 연결되거나 처리된 신청입니다.')
        current.update(military_number=payload.military_number, applicant_name=payload.applicant_name,
                       verification=None, context={}, review_checks={}, review_revision=current.get('review_revision', 0)+1)
    return submissions.update(id, mutate)


@router.post('/submissions/{id}/verify')
def verify_submission(id: str, payload: StoredVerification):
    context = {k: v.model_dump() for k, v in payload.context.items()}
    def start(current):
        require_complete(current)
        if current['status'] != 'pending': raise HTTPException(409, '처리된 신청은 다시 검증할 수 없습니다.')
        if context.get('applicant_service_number', {}).get('value', '') != current['military_number']:
            raise HTTPException(422, '제출 대상자와 검증 대상자가 다릅니다.')
        # Reserve the existing revision so a later accepted request supersedes this one.
        # Keep the saved result and checks intact if calculation subsequently fails.
        current['review_revision'] = current.get('review_revision', 0)+1
    try:
        item = submissions.update(id, start)
    except KeyError as exc:
        raise HTTPException(404, '제출 건을 찾을 수 없습니다.') from exc
    item = review_item(item)
    context = _verification_context(item, context)
    result = verify_application([item['extraction']], context)
    def mutate(current):
        require_complete(current)
        if current['status'] != 'pending': raise HTTPException(409, '처리된 신청은 다시 검증할 수 없습니다.')
        if (current.get('review_revision', 0) != item['review_revision']
                or current.get('analysis_run') != item.get('analysis_run')):
            raise HTTPException(409, '더 최근의 검증 또는 검토 변경이 있어 이 결과는 저장하지 않았습니다. 최신 내용을 확인하세요.')
        current.update(verification=result, context=context, review_checks={}, review_revision=current.get('review_revision', 0)+1)
    submissions.update(id, mutate)
    return result


class DecisionRequest(BaseModel):
    decision: Literal['approved', 'declined']
    note: str | None = Field(default=None, max_length=2000)
    revision: int | None = Field(default=None, ge=0)
    review_checks: dict[str, StrictBool] = Field(default_factory=dict)


@router.post('/submissions/{id}/decision')
def submission_decision(id: str, payload: DecisionRequest, actor: User = Depends(get_current_user)):
    require_complete(stored(id))
    if payload.decision == 'approved':
        raise HTTPException(409, '적용 기간과 훈련을 지정한 업무 승인 API를 사용하세요.')
    if payload.revision is None:
        raise HTTPException(422, '최신 문서의 검토 버전과 확인 항목을 함께 전송하세요.')
    with submissions.connect() as connection:
        connection.execute('BEGIN IMMEDIATE')
        if linked_postponement(connection, id) is not None:
            raise HTTPException(409, '연결된 신청은 업무 반려 API를 사용하세요.')
        return submissions.update_in_transaction(connection, id,
            lambda current: apply_decision(current, payload.decision, payload.note, payload.revision,
                                           actor=actor_name(actor.username), checks=payload.review_checks))


class ConfirmationRequest(BaseModel):
    note: str = Field(min_length=1, max_length=2000)


@router.post('/submissions/{id}/request-confirmation')
def request_confirmation(id: str, payload: ConfirmationRequest):
    require_complete(stored(id))
    def mutate(current):
        if current['status'] != 'pending': raise HTTPException(409, '이미 처리된 신청입니다.')
        current.update(confirmation_requested=True, note=payload.note)
    return submissions.update(id, mutate)


def write_upload(file, path):
    """Apply the same upload size limit to stored and temporary PDF requests."""
    size = 0
    with path.open('xb') as stream:
        while chunk := file.file.read(1024 * 1024):
            size += len(chunk)
            if size > 20 * 1024 * 1024:
                raise HTTPException(413, 'PDF는 20MB 이하만 지원합니다.')
            stream.write(chunk)


@router.post('/extract-pdf')
def extract_pdf_endpoint(application_type: str = Form(...), file: UploadFile = File(...),
                         applicant_name: str | None = Form(None)):
    try:
        selected_fields(application_type)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if not busy.acquire(blocking=False):
        raise HTTPException(429, '다른 문서를 처리 중입니다. 잠시 후 다시 시도하세요.')
    try:
        with TemporaryDirectory(prefix='qwen-pdf-') as folder:
            path = Path(folder) / 'document.pdf'
            write_upload(file, path)
            return extract_application(path, application_type, applicant_name=applicant_name)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except ModelError as exc:
        raise HTTPException(503, str(exc)) from exc
    finally:
        file.file.close()
        busy.release()


app = FastAPI(title='Qwen PDF extraction', version='1.0', lifespan=lifespan)
app.include_router(router)
