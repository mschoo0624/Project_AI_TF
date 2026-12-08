"""Append bot failures to one JSONL file so they can be collected by hand and used to improve the bots later.

One JSON object per line in ``backend/logs/failures.jsonl`` (override with ``FAILURE_LOG_PATH``).
Names, military numbers, resident-registration numbers and phone numbers are masked before anything is written.
Logging never raises: a broken log must not break an answer.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_LOG_PATH = Path(__file__).resolve().parents[3] / "logs" / "failures.jsonl"
LOG_PATH = Path(os.getenv("FAILURE_LOG_PATH", str(DEFAULT_LOG_PATH)))
MAX_TEXT = 1000

_lock = threading.Lock()
_RRN = re.compile(r"\d{6}\s*-?\s*[1-8]\d{6}")
_PHONE = re.compile(r"01[016789][-.\s]?\d{3,4}[-.\s]?\d{4}")

_known: tuple[float, list[tuple[str, str]]] = (0.0, [])
_KNOWN_TTL = 60.0


def _known_values() -> list[tuple[str, str]]:
	"""(text, placeholder) for every name and military number in the DB, longest first. Cached for a minute."""
	global _known
	loaded_at, values = _known
	if values and time.monotonic() - loaded_at < _KNOWN_TTL:
		return values
	try:
		from sqlalchemy import select

		from user.app.database import SessionLocal
		from user.app.models.person import Person

		with SessionLocal() as db:
			rows = db.execute(select(Person.name, Person.military_number)).all()
		found: dict[str, str] = {}
		for name, number in rows:
			if name and len(name.strip()) >= 2:
				found[name.strip()] = "[이름]"
			if number and len(number.strip()) >= 4:
				found[number.strip()] = "[군번]"
		values = sorted(found.items(), key=lambda item: len(item[0]), reverse=True)
	except Exception:
		logger.exception("실패 로그: 이름 목록을 불러오지 못했습니다")
		return values  # 못 불러오면 직전 목록(없으면 패턴 마스킹만)으로 계속한다.
	_known = (time.monotonic(), values)
	return values


def mask(text: str | None) -> str:
	"""Replace known names/military numbers and number patterns; cut very long text."""
	if not text:
		return ""
	text = _RRN.sub("[주민번호]", text)
	text = _PHONE.sub("[전화번호]", text)
	for value, placeholder in _known_values():
		if value in text:
			text = text.replace(value, placeholder)
	return text[:MAX_TEXT]


def record(bot: str, kind: str, question: str, **fields: Any) -> None:
	"""Append one failure. ``bot`` is 'work' or 'law'; ``kind`` says what went wrong (not_understood, error, no_hits, thumbs_down...)."""
	try:
		entry = {
			"ts": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
			"bot": bot,
			"kind": kind,
			"question": mask(question),
		}
		for key, value in fields.items():
			if value is None or value == "" or value == []:
				continue
			entry[key] = mask(value) if isinstance(value, str) else _mask_nested(value)
		line = json.dumps(entry, ensure_ascii=False)
		with _lock:
			LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
			with LOG_PATH.open("a", encoding="utf-8", newline="\n") as handle:
				handle.write(line + "\n")
	except Exception:
		logger.exception("실패 로그를 쓰지 못했습니다")


def _mask_nested(value: Any) -> Any:
	if isinstance(value, str):
		return mask(value)
	if isinstance(value, list):
		return [_mask_nested(item) for item in value]
	if isinstance(value, dict):
		return {key: _mask_nested(item) for key, item in value.items()}
	return value
