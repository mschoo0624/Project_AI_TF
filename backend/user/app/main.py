import asyncio
import logging
import os
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import inspect, text
# Importing the files from the other folders. 
from user.app.database import SessionLocal, engine, init_db
from user.app.database_setup import seed_debug_accounts, seed_initial_examples, startup_mode, validate_database
from user.app.services import failure_log
from user.app.api.dashboard import router as dashboard_router
from user.app.api.auth import router as auth_router
from user.app.api.postponements import router as postponements_router
from user.app.api.prosecution_documents import router as prosecution_documents_router
from user.app.api.prosecution_attachments import router as prosecution_attachments_router
from user.app.formation_card.router import router as formation_card_router
from user.app.worklog.router import router as worklogs_router
from user.app.worklog.middleware import WorkLogMiddleware
from user.app.worklog.repository import ensure_today
from user.app.api.reservists import persons_router, router as reservists_router
from user.app.api.squads import router as squads_router
from user.app.api.organization import router as organization_router
from prediction_agent.cache import initialize_attendance_cache, initialize_prediction_cache
from user.app.api.training import (
    persons_training_router,
    router as training_router,
)
from user.app.api.training_results import router as training_results_router
from user.app.api.training_planning import router as training_planning_router
from user.app.api.transfers import router as transfers_router
from user.app.api.travel import router as travel_router
from user.app.copilot import llm as copilot_llm
from user.app.api.unit_schedules import router as unit_schedules_router
from user.app.copilot.router import router as copilot_router
from classifier_agent.API import router as classifier_router, start_analysis_service, stop_analysis_service
from RAG.legalrag import server as rag_server
from user.app.services.training_recalculation import reconcile_scheduled_training

logger = logging.getLogger(__name__)
_training_reconciliation_task: asyncio.Task[None] | None = None

app = FastAPI(title="Project AI TF API")
app.add_middleware(WorkLogMiddleware)


@app.middleware("http")
async def assignment_request_id(request: Request, call_next):
    path = request.url.path
    tracked = path.startswith("/reservists/training-schedules/") and path.endswith(
        ("/roster", "/assignment-candidates")
    )
    if not tracked:
        return await call_next(request)
    supplied = request.headers.get("X-Request-ID", "")
    request_id = supplied if len(supplied) == 32 and all(c in "0123456789abcdef" for c in supplied) else uuid4().hex
    try:
        response = await call_next(request)
    except Exception:
        logger.exception("Training assignment request failed request_id=%s", request_id)
        response = JSONResponse(status_code=500, content={"detail": "요청을 처리하지 못했습니다. 다시 시도해 주세요."})
    response.headers["X-Request-ID"] = request_id
    logger.info("Training assignment request_id=%s method=%s path=%s status=%s",
                request_id, request.method, path, response.status_code)
    return response


app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Request-ID"],
)


app.include_router(auth_router)
app.include_router(training_results_router)
app.include_router(training_planning_router)
app.include_router(reservists_router)
app.include_router(persons_router)
app.include_router(squads_router)
app.include_router(organization_router)
app.include_router(dashboard_router)
app.include_router(unit_schedules_router)
app.include_router(postponements_router)
app.include_router(prosecution_documents_router)
app.include_router(prosecution_attachments_router)
app.include_router(formation_card_router)
app.include_router(worklogs_router)
app.include_router(training_router)
app.include_router(persons_training_router)
app.include_router(transfers_router)
app.include_router(travel_router)
app.include_router(copilot_router)
app.include_router(classifier_router, prefix="/classifier-api", tags=["classifier"])
app.include_router(rag_server.router, prefix="/rag-api", tags=["rag"])
rag_server.failure_hook = lambda kind, question, **fields: failure_log.record("law", kind, question, **fields)

def _reconcile_due_training_records() -> None:
    with SessionLocal() as db:
        reconcile_scheduled_training(db)
        db.commit()


async def _training_reconciliation_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(_reconcile_due_training_records)
        except Exception:
            logger.exception("Scheduled training reconciliation failed")
        await asyncio.sleep(60)


@app.on_event("startup")
async def startup() -> None:
    global _training_reconciliation_task
    if startup_mode() == 'initialize':
        repair_legacy_data = os.getenv("DB_REPAIR_LEGACY_DATA", "1")
        if repair_legacy_data not in {"0", "1"}:
            raise RuntimeError("DB_REPAIR_LEGACY_DATA must be 0 or 1")
        init_db(repair_legacy_data=repair_legacy_data == "1")
        seed_debug_accounts(engine)
        seed_initial_examples(engine)
    else:
        validate_database(engine)
    await asyncio.to_thread(ensure_today)
    start_analysis_service()
    initialize_prediction_cache()
    initialize_attendance_cache()
    rag_server.start_loading()
    asyncio.create_task(asyncio.to_thread(copilot_llm.warm_up))  # 첫 LLM 질문이 느리지 않도록 미리 데운다
    if os.environ.get("DISABLE_BACKGROUND_JOBS", "").strip().lower() not in {"1", "true", "yes"}:
        _training_reconciliation_task = asyncio.create_task(_training_reconciliation_loop())
    else:
        logger.info("DISABLE_BACKGROUND_JOBS set: scheduled training reconciliation is off")


@app.on_event("shutdown")
async def shutdown() -> None:
    stop_analysis_service()
    if _training_reconciliation_task is not None:
        _training_reconciliation_task.cancel()
        try:
            await _training_reconciliation_task
        except asyncio.CancelledError:
            pass

@app.get("/")
def read_root() -> dict[str, str]:
    return {"message": "Project AI TF API is running"}


@app.get("/health/db")
def check_database() -> dict[str, str]:
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except Exception as error:
        raise HTTPException(status_code=503, detail="Database unavailable") from error

    return {"status": "ok", "database": "sqlite"}


@app.get("/db/tables")
def list_database_tables() -> dict[str, object]:
    inspector = inspect(engine)
    tables = inspector.get_table_names()

    with engine.connect() as connection:
        row_counts = {
            table: connection.execute(text(f'SELECT COUNT(*) FROM "{table}"')).scalar_one()
            for table in tables
        }

    return {"database": "sqlite", "tables": row_counts}


@app.get("/db/tables/{table_name}")
def read_database_table(table_name: str) -> dict[str, object]:
    inspector = inspect(engine)
    tables = inspector.get_table_names()
    if table_name not in tables:
        raise HTTPException(status_code=404, detail="Table not found")

    columns = [column["name"] for column in inspector.get_columns(table_name)]
    if table_name == "app_user":
        columns = [column for column in columns if column != "password_hash"]

    selected_columns = ", ".join(f'"{column}"' for column in columns)
    query = text(f'SELECT {selected_columns} FROM "{table_name}"')
    with engine.connect() as connection:
        rows = [dict(row._mapping) for row in connection.execute(query)]

    return {"database": "sqlite", "table": table_name, "rows": rows}
