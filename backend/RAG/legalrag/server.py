"""
Web server (FastAPI).

    python -m uvicorn legalrag.server:app --port 8005
    -> open http://127.0.0.1:8005 (optional standalone server)

Endpoints
    GET  /                 web UI (ui/index.html)
    GET  /api/status       is the model loaded? is an LLM configured?
    POST /api/search       {"question": "...", "top_k": 3}  -> retrieved articles only
    POST /api/ask          {"question": "...", "top_k": 3}  -> answer + articles (JSON)
    POST /api/ask/stream   same, streamed as NDJSON lines: {"type":"hits"...} then {"type":"token"...}
"""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Callable, Optional

from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from .pipeline import RagPipeline
from .utils import get_logger

logger = get_logger(__name__)
UI_FILE = Path(__file__).resolve().parent.parent / "ui" / "index.html"

router = APIRouter()
# 서버를 띄우는 쪽(user.app.main)이 실패 기록 함수를 꽂는다. 없으면 기록하지 않는다. 호출: (kind, question, **fields)
failure_hook: Optional[Callable[..., None]] = None
app = FastAPI(title="예비군 법령 챗봇")
_rag: Optional[RagPipeline] = None
_load_error: Optional[str] = None


def _load() -> None:
    global _rag, _load_error
    try:
        _rag = RagPipeline()
    except Exception as e:  # shown in the UI instead of crashing the server
        logger.exception("pipeline load failed")
        _load_error = f"{type(e).__name__}: {e}"


def start_loading() -> None:
    # load models in the background so the page opens immediately
    threading.Thread(target=_load, daemon=True).start()


@app.on_event("startup")
def startup() -> None:
    start_loading()


def _pipeline() -> RagPipeline:
    if _load_error:
        raise HTTPException(500, _load_error)
    if _rag is None:
        raise HTTPException(503, "모델을 불러오는 중입니다. 잠시 후 다시 시도하세요.")
    return _rag


class Query(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    top_k: Optional[int] = Field(default=None, ge=1, le=20)


@router.get("/", include_in_schema=False)
def index():
    return FileResponse(UI_FILE)


@router.get("/api/status")
def status():
    info = {"ready": _rag is not None, "error": _load_error}
    if _rag is not None:
        cfg = _rag.cfg
        info.update(
            llm=cfg.llm_model if _rag.llm else None,
            articles=len(_rag.retriever.articles),
            laws=_rag.retriever.law_names,
            reference_date=_rag.retriever.reference_date(),
        )
    return info


@router.post("/api/search")
def search(q: Query):
    hits = _pipeline().search(q.question, q.top_k)
    return {"question": q.question, "hits": [h.to_dict() for h in hits]}


@router.post("/api/ask")
def ask(q: Query):
    return _pipeline().ask(q.question, q.top_k)


@router.post("/api/ask/stream")
def ask_stream(q: Query):
    rag = _pipeline()

    def fail(kind: str, **fields) -> None:
        if failure_hook is not None:
            failure_hook(kind, q.question, **fields)

    def gen():
        hits: list = []
        try:
            for event in rag.ask_stream(q.question, q.top_k):
                if event.get("type") == "hits":
                    hits = event.get("hits") or []
                    if not hits:
                        fail("no_hits")
                elif event.get("type") == "error":
                    fail("error", reply=event.get("text"), articles=[h["id"] for h in hits],
                         top_score=hits[0]["score"] if hits else None)
                yield json.dumps(event, ensure_ascii=False) + "\n"
        except Exception as e:
            logger.exception("ask_stream failed")
            fail("error", reply=f"{type(e).__name__}: {e}")
            yield json.dumps({"type": "error", "text": f"{type(e).__name__}: {e}"}, ensure_ascii=False) + "\n"

    return StreamingResponse(gen(), media_type="application/x-ndjson")


app.include_router(router)
