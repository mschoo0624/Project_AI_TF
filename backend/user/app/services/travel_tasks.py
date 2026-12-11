"""출입국 기록에서 '처리할 일'을 만들고, 담당자가 확정하면 연기·보류 기록에 반영합니다.

처리할 일은 저장하지 않고 매번 계산합니다. 기록을 정정하면 결과가 바로 달라집니다.
연기·보류는 기존 postponement 테이블에 훈련별로 만들고 education_record_id로 연결합니다.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from user.app.models.education import Education
from user.app.models.person import Person
from user.app.models.postpoment import Postponement
from user.app.models.training_schedule import TrainingSession
from user.app.models.travel import TravelDecision, TravelLink, TravelLog
from user.app.models.travel_record import TravelRecord
from user.app.services import travel as records
from user.app.services import travel_rules as rules
from user.app.services.training import ROUND_HOLD, ROUND_POSTPONED, ROUND_SCHEDULED, UNEXCUSED_ABSENCE
from user.app.services.training_recalculation import recalculate_person

KOREA = ZoneInfo("Asia/Seoul")
TASK_ORDER = {"release": 0, "hold": 1, "hold_apply": 2, "defer": 3, "recheck": 4, "reboard": 5, "review": 6}
# 화면의 '처리할 일' 구역: 보류로 바꾸는 일 / 연기로 바꾸는 일 / 그 밖의 일(해소·재검토·재승선·직접 확인)
TASK_GROUPS = {"hold": "hold", "hold_apply": "hold", "defer": "defer"}


def today_korea() -> date:
    return datetime.now(KOREA).date()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class TravelConflict(Exception):
    """화면을 불러온 뒤 상황이 바뀌었거나 확정할 수 없는 상태."""


@dataclass
class Training:
    record: Education
    first: date
    last: date

    @property
    def open_result(self) -> bool:
        """아직 결과가 확정되지 않아 연기·보류로 바꿀 수 있는 훈련."""
        status = self.record.attendance_status
        if status in ROUND_SCHEDULED or status == "overdue":
            return True
        return status in UNEXCUSED_ABSENCE and not self.record.confirmed_by

    @property
    def already_excused(self) -> bool:
        return self.record.attendance_status in ROUND_POSTPONED | ROUND_HOLD

    def describe(self) -> dict[str, object]:
        return {
            "education_id": self.record.id, "training_type": self.record.training_type,
            "round": self.record.training_round, "start": self.first, "end": self.last,
            "status": self.record.attendance_status,
        }


@dataclass
class State:
    """한 사람의 계산에 필요한 자료."""

    person: Person
    records: list[TravelRecord] = field(default_factory=list)
    decisions: list[TravelDecision] = field(default_factory=list)
    trainings: list[Training] = field(default_factory=list)
    # education_id -> (decision_id, link) : 지금 적용 중인 출입국 처리
    linked: dict[int, tuple[int, TravelLink]] = field(default_factory=dict)
    # 서류 신청 등 다른 경로로 이미 승인된 훈련
    excused_elsewhere: set[int] = field(default_factory=set)
    links: dict[int, list[TravelLink]] = field(default_factory=dict)


def load_states(db: Session, person_ids: list[str] | None = None) -> dict[str, State]:
    if person_ids is None:
        person_ids = list(db.scalars(select(TravelRecord.person_id).distinct()))
    if not person_ids:
        return {}
    states = {person.military_number: State(person) for person in
              db.scalars(select(Person).where(Person.military_number.in_(person_ids)))}
    ids = list(states)
    for row in db.scalars(select(TravelRecord).where(TravelRecord.person_id.in_(ids))
                          .order_by(TravelRecord.start_date, TravelRecord.id)):
        states[row.person_id].records.append(row)
    for row in db.scalars(select(TravelDecision).where(TravelDecision.person_id.in_(ids)).order_by(TravelDecision.id)):
        states[row.person_id].decisions.append(row)

    educations = db.scalars(select(Education).where(Education.person_id.in_(ids))).all()
    schedule_ids = {row.schedule_id for row in educations if row.schedule_id is not None}
    spans: dict[int, list[date]] = {}
    if schedule_ids:
        for schedule_id, day in db.execute(select(TrainingSession.schedule_id, TrainingSession.session_date)
                                           .where(TrainingSession.schedule_id.in_(schedule_ids))):
            spans.setdefault(schedule_id, []).append(day)
    for row in educations:
        # 여러 날짜의 훈련은 전체 일정으로 판정합니다. (Ⅱ형은 하루만 겹쳐도 전체 연기)
        days = spans.get(row.schedule_id) or ([row.scheduled_date] if row.scheduled_date else [])
        if days:
            states[row.person_id].trainings.append(Training(row, min(days), max(days)))
    for state in states.values():
        state.trainings.sort(key=lambda item: (item.first, item.record.id))

    postponements = {row.id: row for row in
                     db.scalars(select(Postponement).where(Postponement.person_id.in_(ids)))}
    decision_owner = {row.id: row for state in states.values() for row in state.decisions}
    travel_postponement_ids = set()
    if decision_owner:
        for link in db.scalars(select(TravelLink).where(TravelLink.decision_id.in_(list(decision_owner)))):
            decision = decision_owner[link.decision_id]
            state = states[decision.person_id]
            state.links.setdefault(decision.id, []).append(link)
            travel_postponement_ids.add(link.postponement_id)
            postponement = postponements.get(link.postponement_id)
            if decision.status != "cancelled" and postponement is not None and postponement.status == "approved":
                state.linked[link.education_id] = (decision.id, link)
    for postponement in postponements.values():
        if (postponement.status == "approved" and postponement.id not in travel_postponement_ids
                and postponement.education_record_id is not None):
            states[postponement.person_id].excused_elsewhere.add(postponement.education_record_id)
    return states


def _task(task_type: str, state: State, chain: rules.Chain, *, title: str, reason: str,
          trainings: list[Training] | None = None, due: date | None = None, action: str | None = None,
          blocked: str = "", warning: str = "", decision_id: int | None = None, extra: str = "") -> dict[str, object]:
    trainings = trainings or []
    key = f"{task_type}:{state.person.military_number}:{chain.anchor_id}:{extra}"
    return {
        "key": key, "type": task_type, "group": TASK_GROUPS.get(task_type, "other"), "kind": chain.kind,
        "title": title, "reason": reason,
        "person_id": state.person.military_number, "name": state.person.name,
        "record_id": chain.records[-1].id, "anchor_id": chain.anchor_id, "due": due, "action": action,
        "blocked": blocked, "warning": warning, "decision_id": decision_id,
        "trainings": [item.describe() for item in trainings],
        # 확정할 때 화면에서 본 내용과 같은지 확인하는 값
        "signature": ",".join(str(item.record.id) for item in trainings) + f"|{chain.end}|{decision_id}",
    }


def _chain_decisions(state: State, chain: rules.Chain, decision_type: str) -> list[TravelDecision]:
    return [row for row in state.decisions
            if row.type == decision_type and row.record_id in chain.record_ids and row.status != "cancelled"]


def _unlinked(state: State, trainings: list[Training]) -> list[Training]:
    return [item for item in trainings
            if item.record.id not in state.linked and item.record.id not in state.excused_elsewhere]


def _hold_targets(state: State, start: date, end: date | None, today: date) -> tuple[list[Training], list[Training]]:
    """보류 대상 훈련과, 자동 처리하지 않고 확인해야 하는 훈련을 나눕니다."""
    targets, manual = [], []
    for item in state.trainings:
        if not rules.overlaps(item.first, item.last, start, end) or item.already_excused:
            continue
        if item.record.id in state.excused_elsewhere or not item.open_result:
            continue
        if item.record.training_round not in rules.HOLD_ROUNDS or item.first.year < today.year:
            manual.append(item)
        else:
            targets.append(item)
    return targets, manual


def _job_periods(chains: list[rules.Chain]) -> list[tuple[date, date | None]]:
    """선원·승무원 직종 보류로 관리하는 기간. 이 기간에는 일반 국외체류 항목을 만들지 않습니다."""
    result = []
    for chain in chains:
        if chain.kind in ("seaman", "aircrew"):
            result.append((chain.start, chain.end))
    return result


def _covered(periods: list[tuple[date, date | None]], start: date, end: date | None) -> bool:
    return any(job_start <= start and (job_end is None or (end is not None and end <= job_end))
               for job_start, job_end in periods)


def person_tasks(state: State, today: date) -> list[dict[str, object]]:
    chains = rules.build_chains(state.records)
    tasks: list[dict[str, object]] = []
    job = _job_periods(chains)
    for chain in chains:
        if chain.kind == "stay":
            tasks += _stay_tasks(state, chain, job, today)
        else:
            tasks += _job_tasks(state, chain, today)
    tasks += _recheck_tasks(state, chains, today)
    return tasks


def _stay_tasks(state: State, chain: rules.Chain, job: list, today: date) -> list[dict[str, object]]:
    if _covered(job, chain.start, chain.end):
        return []
    tasks = []
    days = rules.stay_days(chain, today)
    holds = _chain_decisions(state, chain, "hold")
    hold = holds[-1] if holds else None
    overlaps_job = any(rules.overlaps(chain.start, chain.end or date.max, start, end) for start, end in job)
    if overlaps_job:
        return [_task("review", state, chain, title="직접 확인",
                      reason="선원·승무원 업무 기간과 일반 국외체류가 일부 겹칩니다. 어느 기준을 적용할지 확인하세요.")]
    dual_unchecked = any(row.dual_national and not row.mma_checked for row in chain.records)

    if hold is None and days >= rules.HOLD_MIN_DAYS:
        targets, manual = _hold_targets(state, chain.start, chain.end, today)
        # 이 체류로 이미 연기한 올해 1·2차 훈련도 보류로 바꿉니다.
        deferred = {row.id for row in _chain_decisions(state, chain, "defer")}
        converted = [item for item in state.trainings
                     if state.linked.get(item.record.id, (None, None))[0] in deferred
                     and item.record.training_round in rules.HOLD_ROUNDS and item.first.year == today.year]
        old = [item for item in state.trainings
               if state.linked.get(item.record.id, (None, None))[0] in deferred and item.first.year < today.year]
        # 이미 연결된 훈련은 targets에서 빼고 converted로 한 번만 넣습니다.
        targets = sorted(_unlinked(state, targets) + converted, key=lambda item: (item.first, item.record.id))
        warning = "지난해에 연기한 훈련은 자동으로 바꾸지 않습니다. 직접 확인하세요." if old or any(
            item.first.year < today.year for item in manual) else ""
        tasks.append(_task(
            "hold", state, chain, title="보류 전환", action="보류 전환",
            reason=f"국외 체류 {days}일 (기준 {rules.HOLD_MIN_DAYS}일, 기록 {len(chain.records)}건 합산)",
            trainings=targets, warning=warning,
            blocked="복수국적자입니다. 지방병무청 확인을 기록해야 보류할 수 있습니다." if dual_unchecked else ""))
        return tasks + _stay_review(state, chain, manual, today)

    if hold is not None:
        if hold.status == "released":
            if chain.records[-1].start_date > (hold.end_date or date.max):
                tasks.append(_task("review", state, chain, title="직접 확인",
                                   reason=f"보류해소({hold.end_date}) 후 {rules.REENTRY_MERGE_DAYS}일 이내에 다시 출국했습니다. 보류 적용 여부를 확인하세요."))
            return tasks
        targets, manual = _hold_targets(state, chain.start, chain.end, today)
        targets = _unlinked(state, targets)
        if targets:
            tasks.append(_task("hold_apply", state, chain, title="보류 적용", action="보류 적용",
                               reason="보류 기간에 부과된 훈련이 있습니다.", trainings=targets, decision_id=hold.id,
                               extra=",".join(str(item.record.id) for item in targets)))
        if chain.end is not None:
            tasks.append(_task("release", state, chain, title="보류 해소", action="보류 해소",
                               reason=f"{chain.end} 귀국", due=chain.end + timedelta(days=rules.RELEASE_DUE_DAYS),
                               decision_id=hold.id))
        return tasks + _stay_review(state, chain, manual, today)

    # 365일 미만: 국외 기간과 겹치는 훈련은 연기
    for item in _unlinked(state, state.trainings):
        if item.already_excused or not any(rules.overlaps(item.first, item.last, start, end)
                                           for start, end in rules.periods(chain)):
            continue
        if item.open_result:
            tasks.append(_task("defer", state, chain, title="연기 처리", action="연기 처리",
                               reason=f"{item.first}{'' if item.first == item.last else f' ~ {item.last}'} 훈련이 국외 기간과 겹칩니다.",
                               trainings=[item], due=item.first, extra=str(item.record.id)))
    return tasks + _stay_review(state, chain, [], today)


def _stay_review(state: State, chain: rules.Chain, manual: list[Training], today: date) -> list[dict[str, object]]:
    """결과가 이미 확정됐거나 보류 범위 밖이라 직접 확인해야 하는 훈련."""
    conflicts = [item for item in state.trainings
                 if not item.open_result and not item.already_excused
                 and item.record.id not in state.linked and item.record.id not in state.excused_elsewhere
                 and item.first.year == today.year
                 and any(rules.overlaps(item.first, item.last, start, end) for start, end in rules.periods(chain))]
    items = _unlinked(state, manual) + [item for item in conflicts if item not in manual]
    if not items:
        return []
    return [_task("review", state, chain, title="직접 확인", trainings=items,
                  reason="결과가 이미 입력됐거나, 보류 범위(올해 1·2차) 밖의 훈련이 국외 기간과 겹칩니다.",
                  extra="trainings")]


def _job_tasks(state: State, chain: rules.Chain, today: date) -> list[dict[str, object]]:
    tasks: list[dict[str, object]] = []
    seaman = chain.kind == "seaman"
    label = "선원" if seaman else "조종사·승무원"
    holds = _chain_decisions(state, chain, "hold")
    hold = holds[-1] if holds else None
    if chain.start > today:
        return []
    expired = seaman and chain.end is not None and today > chain.end + timedelta(days=rules.SEAMAN_REBOARD_DAYS)
    gap = len(chain.records) > 1
    gap_warning = ("90일 안에 재승선해 보류를 이어서 적용합니다. 하선 중 부과된 훈련의 처리는 원문 해석을 확인하세요."
                   if gap else "")
    if hold is None:
        targets, manual = _hold_targets(state, chain.start, chain.end, today)
        blocked = ""
        if not seaman and not all(row.intl_confirmed for row in chain.records):
            blocked = "국제선 업무 확인을 체크해야 보류할 수 있습니다."
        tasks.append(_task("hold", state, chain, title="보류 처리", action="보류 처리",
                           reason=f"{label} {'승선' if seaman else '업무'} 확인 ({chain.start}부터)",
                           trainings=targets, blocked=blocked, warning=gap_warning))
        return tasks
    if hold.status == "released":
        # 해소한 선원: 하선 후 90일 동안 부과된 훈련은 연기
        if seaman and hold.end_date is not None:
            window_end = hold.end_date + timedelta(days=rules.SEAMAN_REBOARD_DAYS)
            for item in _unlinked(state, state.trainings):
                if item.open_result and hold.end_date < item.first <= window_end:
                    tasks.append(_task("defer", state, chain, title="연기 처리", action="연기 처리",
                                       reason=f"하선({hold.end_date}) 후 90일 기간에 부과된 훈련입니다.",
                                       trainings=[item], due=item.first, extra=str(item.record.id)))
        return tasks

    targets, _manual = _hold_targets(state, chain.start, None if seaman else chain.end, today)
    targets = _unlinked(state, targets)
    if seaman and expired:
        targets = [item for item in targets if item.first <= chain.end]
    if targets:
        tasks.append(_task("hold_apply", state, chain, title="보류 적용", action="보류 적용",
                           reason=f"{label} 보류 기간에 부과된 훈련이 있습니다.", trainings=targets, decision_id=hold.id,
                           warning=gap_warning, extra=",".join(str(item.record.id) for item in targets)))
    if chain.end is None:
        return tasks
    if not seaman:
        tasks.append(_task("release", state, chain, title="보류 해소", action="보류 해소",
                           reason=f"{label} 업무 종료 ({chain.end})", decision_id=hold.id,
                           due=chain.end + timedelta(days=rules.RELEASE_DUE_DAYS)))
        return tasks
    deadline = chain.end + timedelta(days=rules.SEAMAN_REBOARD_DAYS)
    if expired:
        # 해소하면 하선 후 90일 기간의 훈련을 함께 연기로 바꾸므로 확인창에 보여줍니다.
        tasks.append(_task("release", state, chain, title="보류 해소", action="보류 해소", decision_id=hold.id,
                           trainings=_seaman_window(state, chain.end, hold.id),
                           reason=f"{chain.end} 하선 후 {rules.SEAMAN_REBOARD_DAYS}일({deadline})까지 재승선 기록이 없습니다. 해소일은 하선일로 기록합니다."))
    elif (deadline - today).days <= rules.SEAMAN_NOTICE_DAYS:
        tasks.append(_task("reboard", state, chain, title="재승선 확인", due=deadline, decision_id=hold.id,
                           reason=f"{chain.end} 하선, 하선 후 {(today - chain.end).days}일. 재승선했으면 기록을 추가하세요."))
    return tasks


def _seaman_window(state: State, disembark: date, hold_id: int) -> list[Training]:
    """하선 후 90일 안의 훈련 중 연기로 바꿀 것. 다른 처리나 서류로 이미 연결된 훈련은 제외합니다."""
    last = disembark + timedelta(days=rules.SEAMAN_REBOARD_DAYS)
    return [item for item in state.trainings
            if item.open_result and disembark < item.first <= last
            and item.record.id not in state.excused_elsewhere
            and state.linked.get(item.record.id, (hold_id,))[0] == hold_id]


def _recheck_tasks(state: State, chains: list[rules.Chain], today: date) -> list[dict[str, object]]:
    """기록이 정정되어, 확정한 처리의 근거가 더 이상 맞지 않는 경우."""
    tasks = []
    by_record = {record_id: chain for chain in chains for record_id in chain.record_ids}
    trainings = {item.record.id: item for item in state.trainings}
    for decision in state.decisions:
        if decision.status != "active":
            continue
        chain = by_record.get(decision.record_id)
        if chain is None:
            continue
        problem = ""
        if decision.type == "hold":
            if chain.kind == "stay" and rules.stay_days(chain, today) < rules.HOLD_MIN_DAYS:
                problem = f"기록을 계산하면 체류일이 {rules.HOLD_MIN_DAYS}일 미만입니다."
            elif chain.start != decision.start_date:
                problem = "보류 시작일이 지금 기록과 다릅니다."
        elif chain.kind == "stay":
            for link in state.links.get(decision.id, []):
                item = trainings.get(link.education_id)
                if state.linked.get(link.education_id, (None,))[0] != decision.id:
                    continue
                if item is None or not any(rules.overlaps(item.first, item.last, start, end)
                                           for start, end in rules.periods(chain)):
                    problem = "연기한 훈련이 지금 기록의 국외 기간과 겹치지 않습니다."
        if problem:
            tasks.append(_task("recheck", state, chain, title="재검토", action="처리 취소",
                               reason=problem, decision_id=decision.id, extra=str(decision.id)))
    return tasks


def all_tasks(states: dict[str, State], today: date) -> list[dict[str, object]]:
    tasks = [task for state in states.values() for task in person_tasks(state, today)]
    return sorted(tasks, key=lambda task: (TASK_ORDER[task["type"]], task["due"] or date.max, task["name"]))


def add_log(db: Session, person_id: str, actor: str, summary: str) -> None:
    db.add(TravelLog(person_id=person_id, actor=actor[:100], summary=summary))


def _add_postponement(db: Session, decision: TravelDecision, education: Education, actor: str) -> None:
    hold = decision.type == "hold"
    label = rules.KIND_LABELS[decision.kind]
    postponement = Postponement(
        person_id=decision.person_id, type="hold" if hold else "delay",
        category="travel.hold" if hold else "travel.defer",
        reason=f"출입국 직권 {'보류' if hold else '연기'} ({label})", status="approved",
        training_year=education.training_year, education_record_id=education.id,
        approved_at=_utcnow(), decided_by=actor[:100],
    )
    db.add(postponement)
    db.flush()
    db.add(TravelLink(decision_id=decision.id, education_id=education.id, postponement_id=postponement.id))


def _revoke_link(db: Session, link: TravelLink, actor: str) -> None:
    postponement = db.get(Postponement, link.postponement_id)
    if postponement is not None and postponement.status == "approved":
        postponement.status = "revoked"
        postponement.decided_by = actor[:100]


def _close(decision: TravelDecision, status: str, actor: str) -> None:
    decision.status = status
    decision.closed_by = actor[:100]
    decision.closed_at = _utcnow()


def confirm_task(db: Session, key: str, signature: str, note: str, actor: str, actor_id: int | None,
                 today: date | None = None) -> None:
    """화면에서 확인한 '처리할 일'을 확정합니다. 호출한 쪽에서 commit합니다."""
    today = today or today_korea()
    parts = key.split(":")
    person_id = parts[1] if len(parts) == 4 else ""
    states = load_states(db, [person_id])
    state = states.get(person_id)
    task = next((item for item in person_tasks(state, today) if item["key"] == key), None) if state else None
    if task is None or task["signature"] != signature:
        raise TravelConflict("화면을 불러온 뒤 내용이 바뀌었습니다. 새로고침 후 다시 확인하세요.")
    if task["action"] is None:
        raise TravelConflict("이 항목은 확정할 수 없습니다. 내용을 직접 확인하세요.")
    if task["blocked"]:
        raise TravelConflict(task["blocked"])
    if task["type"] == "recheck":
        cancel_decision(db, task["decision_id"], note or task["reason"], actor, actor_id, today)
        return

    chain = next(item for item in rules.build_chains(state.records) if item.anchor_id == task["anchor_id"])
    before = records.snapshot(state.person, state.records)
    trainings = {item.record.id: item for item in state.trainings}
    targets = [trainings[item["education_id"]] for item in task["trainings"]]

    if task["type"] == "release":
        decision = db.get(TravelDecision, task["decision_id"])
        _release(db, state, chain, decision, actor)
        summary = f"보류 해소 (해소일 {decision.end_date})"
    else:
        if task["type"] == "hold_apply":
            decision = db.get(TravelDecision, task["decision_id"])
        else:
            decision = TravelDecision(
                person_id=person_id, record_id=chain.anchor_id, kind=chain.kind,
                type="defer" if task["type"] == "defer" else "hold",
                start_date=targets[0].first if task["type"] == "defer" else chain.start,
                end_date=targets[0].last if task["type"] == "defer" else None,
                note=note[:300], decided_by=actor[:100],
            )
            db.add(decision)
            db.flush()
        for item in targets:
            previous = state.linked.get(item.record.id)
            if previous is not None:  # 연기를 보류로 바꿀 때는 기존 연기를 해제
                _revoke_link(db, previous[1], actor)
                old = db.get(TravelDecision, previous[0])
                if old.type == "defer":
                    _close(old, "cancelled", actor)
            _add_postponement(db, decision, item.record, actor)
        summary = f"{task['title']} 확정: {task['reason']} / 대상 훈련 {len(targets)}건"
    if task["type"] == "hold":
        # 상태를 골라 바꾸던 방식에서 만든 '결재 대기' 보류 신청은 이번 확정으로 대신합니다.
        for row in chain.records:
            pending = db.get(Postponement, row.hold_postponement_id) if row.hold_postponement_id else None
            if pending is not None and pending.status == "pending":
                pending.status = "revoked"
                pending.decided_by = actor[:100]
    add_log(db, person_id, actor, summary + (f" / 메모: {note}" if note else ""))
    db.flush()
    records.sync_person(db, person_id, today)
    db.flush()
    recalculate_person(db, person_id, 1, f"travel_{task['type']}", actor, actor_user_id=actor_id)
    records.audit(db, person_id, chain.records[-1].id, actor, actor_id, "travel.confirm", before,
                  f"{state.person.name} 출입국 {task['title']} 확정")


def preview_confirm(db: Session, key: str, signature: str, actor: str, actor_id: int | None,
                    today: date | None = None) -> dict[str, object]:
    """확정하면 소속 분대에서 해제되는지 미리 봅니다. 실제 확정을 실행해 보고, 호출한 쪽에서 반드시 rollback합니다.

    편성 해제 판단은 확정 경로와 같은 recalculate_person → reconcile_assignment_eligibility를 그대로 씁니다.
    """
    from user.app.services.organization_labels import squad_labels
    from user.app.services.person_status import assignment_blockers

    parts = key.split(":")
    person = db.get(Person, parts[1]) if len(parts) == 4 else None
    if person is None:
        raise TravelConflict("화면을 불러온 뒤 내용이 바뀌었습니다. 새로고침 후 다시 확인하세요.")
    squad_id = person.squad_id
    squad_label = squad_labels(db, [squad_id], full_path=True).get(squad_id) if squad_id is not None else None
    confirm_task(db, key, signature, "", actor, actor_id, today)
    db.flush()
    released = squad_id is not None and person.squad_id is None
    reason = assignment_blockers(db, [person], today=today).get(person.military_number, "") if released else ""
    return {"person_id": person.military_number, "name": person.name, "squad_id": squad_id,
            "squad_label": squad_label, "will_release": released, "release_reason": reason}


def _release(db: Session, state: State, chain: rules.Chain, decision: TravelDecision, actor: str) -> None:
    release_date = chain.end
    decision.end_date = release_date
    _close(decision, "released", actor)
    trainings = {item.record.id: item for item in state.trainings}
    for link in state.links.get(decision.id, []):
        if state.linked.get(link.education_id, (None,))[0] != decision.id:
            continue
        item = trainings.get(link.education_id)
        # 해소일 뒤의 훈련은 보류에서 빼서 다시 부과합니다. 결과가 확정된 훈련은 건드리지 않습니다.
        if item is None or item.first <= release_date or not item.open_result:
            continue
        _revoke_link(db, link, actor)
    if decision.kind != "seaman":
        return
    for item in _seaman_window(state, release_date, decision.id):
        defer = TravelDecision(person_id=decision.person_id, record_id=chain.anchor_id, kind=decision.kind,
                               type="defer", start_date=item.first, end_date=item.last,
                               note="하선 후 90일 기간의 훈련은 연기", decided_by=actor[:100])
        db.add(defer)
        db.flush()
        _add_postponement(db, defer, item.record, actor)


def cancel_decision(db: Session, decision_id: int, note: str, actor: str, actor_id: int | None,
                    today: date | None = None) -> None:
    """잘못 확정한 처리를 취소합니다. 해소한 보류를 취소하면 보류 전체가 취소됩니다."""
    decision = db.get(TravelDecision, decision_id)
    if decision is None or decision.status == "cancelled":
        raise TravelConflict("이미 취소했거나 없는 처리입니다.")
    person = db.get(Person, decision.person_id)
    before = records.snapshot(person, records.person_records(db, decision.person_id))
    for link in db.scalars(select(TravelLink).where(TravelLink.decision_id == decision.id)):
        _revoke_link(db, link, actor)
    _close(decision, "cancelled", actor)
    add_log(db, decision.person_id, actor,
            f"{'보류' if decision.type == 'hold' else '연기'} 처리 취소" + (f" / 사유: {note}" if note else ""))
    db.flush()
    records.sync_person(db, decision.person_id, today or today_korea())
    db.flush()
    recalculate_person(db, decision.person_id, 1, "travel_cancel", actor, today=today, actor_user_id=actor_id)
    records.audit(db, decision.person_id, decision.record_id, actor, actor_id, "travel.cancel", before,
                  f"{person.name} 출입국 처리 취소")
