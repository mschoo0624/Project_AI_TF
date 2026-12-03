"""출귀국 → 연기·보류 판정 규칙. DB를 쓰지 않는 계산만 모았습니다.

근거: 예비군 교육훈련 훈령 제23·24조, 별표 7. 원문 해석이 필요한 값은 아래 상수의 주석을 보세요.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Protocol, Sequence

HOLD_MIN_DAYS = int(os.getenv("TRAINING_OVERSEAS_HOLD_MIN_DAYS", "365"))
# 일시 귀국한 국내 체류일이 이 값 이하이면 국외 체류를 합산 (훈령 23조①3라1)
REENTRY_MERGE_DAYS = int(os.getenv("TRAVEL_REENTRY_MERGE_DAYS", "14"))
# [확인 필요] 합산할 때 국내에 머문 날도 365일에 넣는지는 원문에 없습니다. 기본값은 넣지 않음.
COUNT_DOMESTIC_DAYS = os.getenv("TRAVEL_COUNT_DOMESTIC_DAYS", "false").lower() in {"1", "true", "yes"}
HOLD_NOTICE_DAYS = 30  # 365일 도달 전 '임박' 표시
RELEASE_DUE_DAYS = 14  # 귀국 후 보류해소 기한 (23조①4나)
# [확인 필요] 하선 다음 날을 1일째로 보아, 하선일 + 90일까지 재승선할 수 있다고 봅니다. (23조①4사)
SEAMAN_REBOARD_DAYS = 90
SEAMAN_NOTICE_DAYS = 30
HOLD_ROUNDS = (1, 2)  # 보류는 1차·2차 훈련만 (23조①5가)

KIND_LABELS = {"stay": "일반 국외여행·체류", "seaman": "외항선원", "aircrew": "국제선 조종사·승무원"}


class RecordLike(Protocol):
    id: int
    kind: str
    start_date: date
    end_date: date | None


@dataclass(frozen=True)
class Chain:
    """이어서 계산해야 하는 기록 묶음. 첫 기록의 id를 묶음의 식별값으로 씁니다."""

    kind: str
    records: tuple

    @property
    def anchor_id(self) -> int:
        return self.records[0].id

    @property
    def record_ids(self) -> set[int]:
        return {record.id for record in self.records}

    @property
    def start(self) -> date:
        return self.records[0].start_date

    @property
    def end(self) -> date | None:
        return self.records[-1].end_date


def joins(kind: str, previous_end: date, next_start: date) -> bool:
    """앞 기록과 다음 기록을 한 묶음으로 볼지 판단합니다."""
    if kind == "stay":
        # 귀국일과 재출국일은 국외 체류일이므로 국내 체류일에서 뺍니다.
        return (next_start - previous_end).days - 1 <= REENTRY_MERGE_DAYS
    if kind == "seaman":
        return next_start <= previous_end + timedelta(days=SEAMAN_REBOARD_DAYS)
    return False  # 조종사·승무원은 기록마다 따로 판단


def build_chains(records: Sequence[RecordLike]) -> list[Chain]:
    chains: list[list] = []
    for record in sorted(records, key=lambda item: (item.kind, item.start_date, item.id)):
        last = chains[-1][-1] if chains else None
        if (last is not None and last.kind == record.kind and last.end_date is not None
                and joins(record.kind, last.end_date, record.start_date)):
            chains[-1].append(record)
        else:
            chains.append([record])
    return [Chain(items[0].kind, tuple(items)) for items in chains]


def stay_days(chain: Chain, today: date) -> int:
    """국외 체류일. 출국일과 귀국일을 모두 포함하고, 아직 출국 전인 기간은 세지 않습니다."""
    counted: set[date] = set()
    previous_end: date | None = None
    for record in chain.records:
        last = min(record.end_date or today, today)
        first = record.start_date
        if COUNT_DOMESTIC_DAYS and previous_end is not None:
            first = min(first, previous_end + timedelta(days=1))
        day = first
        while day <= last:
            counted.add(day)
            day += timedelta(days=1)
        previous_end = record.end_date
    return len(counted)


def hold_reach_date(chain: Chain, today: date) -> date | None:
    """현재 이어지는 체류가 계속될 때 365일째가 되는 날."""
    if chain.end is not None:
        return None
    start = chain.records[-1].start_date
    days_now = stay_days(chain, today)
    if start > today:
        return start + timedelta(days=HOLD_MIN_DAYS - days_now - 1)
    return today + timedelta(days=HOLD_MIN_DAYS - days_now)


def periods(chain: Chain) -> list[tuple[date, date | None]]:
    return [(record.start_date, record.end_date) for record in chain.records]


def overlaps(first: date, last: date, start: date, end: date | None) -> bool:
    """훈련 기간(first~last)과 국외 기간(start~end, 종료 없으면 계속)이 하루라도 겹치는지."""
    return start <= last and (end is None or end >= first)
