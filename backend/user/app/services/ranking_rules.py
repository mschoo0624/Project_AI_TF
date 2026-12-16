"""Per-동대 전투편성 순위 기준 (1순위·2순위·3순위·기타) used by the shared ranking.

A rule set has one tab per 인원 구분 (병사/부사관/장교). Each tab has four tiers
(1·2·3순위 and 기타) holding 직책 or 주특기 items, each with a sub-order inside its item.
Items that are not listed rank in the "rest" tier: 3순위 in the default rule set (exactly
today's ranking), 기타 once a tab is customized. Fixed rules stay in the shared ranking:
보병 for 병 counts only 병장, 소총수 is last inside its tier, priority 의무병 origin first
inside a 주특기-fit item. Nothing here reads or changes eligibility or placement.
"""

from __future__ import annotations

import json
import logging
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from functools import cached_property
from hashlib import sha256

from sqlalchemy import select
from sqlalchemy.orm import Session

from user.app.models.organization import OrganizationNode
from user.app.models.person import Person
from user.app.services.formation_rules import (
    DRIVER_POSITION, INFANTRY_POSITION, PRIORITY_CRITERIA, saved_cadre_priority,
)

logger = logging.getLogger(__name__)

RULE_GROUPS = ("병사", "부사관", "장교")
GROUP_LABELS = {"병사": "병", "부사관": "부사관", "장교": "장교"}
TIER_LABELS = ("1순위", "2순위", "3순위", "기타")
ETC_TIER = 3
REST_INDEX = 10_000
ITEM_KINDS = ("position", "specialty")
SUB_ORDERS = {
    "fit": "주특기 적합 순",
    "year_desc": "연차 높은 순 (4→1)",
    "year_asc": "연차 낮은 순 (1→4)",
    "license_desc": "면허 대형→중형→소형",
    "license_asc": "면허 소형→중형→대형",
}
MAX_ITEMS_PER_TAB = 400
INFANTRY_SERGEANT_LABEL = f"{INFANTRY_POSITION} (병장만)"
REST_LABEL_DEFAULT = "나머지 전체 (기본)"
REST_LABEL_CUSTOM = "미지정 항목"


@dataclass(frozen=True)
class RuleItem:
    kind: str
    value: str
    sub_order: str = "fit"

    def as_dict(self) -> dict[str, str]:
        return {"kind": self.kind, "value": self.value, "sub_order": self.sub_order}


@dataclass(frozen=True)
class GroupRules:
    tiers: tuple[tuple[RuleItem, ...], ...]
    rest_tier: int

    def as_dict(self) -> dict[str, object]:
        return {"tiers": [[item.as_dict() for item in tier] for tier in self.tiers],
                "rest_tier": self.rest_tier}

    @cached_property
    def index(self) -> dict[tuple[str, str], tuple[int, int, RuleItem]]:
        return {(item.kind, item.value): (tier, position, item)
                for tier, items in enumerate(self.tiers) for position, item in enumerate(items)}


@dataclass(frozen=True)
class RankingRules:
    groups: tuple[tuple[str, GroupRules], ...]
    version: int = 0
    # default | legacy (from the old 부사관·장교 order) | saved | trial
    source: str = "default"
    customized: bool = field(default=False)

    def group(self, key: str) -> GroupRules:
        return dict(self.groups)[key]

    def canonical(self) -> dict[str, object]:
        return {key: rules.as_dict() for key, rules in self.groups}

    @cached_property
    def fingerprint(self) -> str:
        return sha256(json.dumps(self.canonical(), ensure_ascii=False, sort_keys=True,
                                 separators=(",", ":")).encode("utf-8")).hexdigest()

    def summary(self) -> dict[str, object]:
        return {"version": self.version, "source": self.source, "fingerprint": self.fingerprint}


@dataclass(frozen=True)
class RuleMatch:
    tier: int
    index: int
    item: RuleItem | None
    label: str


def _criteria_group(order: Iterable[str]) -> GroupRules:
    tiers: list[list[RuleItem]] = [[], [], [], []]
    rest = 2
    for tier, criterion in enumerate(order):
        if criterion == INFANTRY_POSITION:
            tiers[tier].append(RuleItem("position", INFANTRY_POSITION, "year_desc"))
        elif criterion == DRIVER_POSITION:
            tiers[tier].append(RuleItem("position", DRIVER_POSITION, "license_desc"))
        else:
            rest = tier
    return GroupRules(tuple(tuple(items) for items in tiers), rest)


def default_rules(cadre_order: Iterable[str] | None = None, *, version: int = 0) -> RankingRules:
    """Built-in rules; with a legacy 부사관·장교 order, cadre tabs follow that order."""
    soldier = _criteria_group(PRIORITY_CRITERIA)
    cadre = _criteria_group(cadre_order) if cadre_order is not None else soldier
    return RankingRules(
        (("병사", soldier), ("부사관", cadre), ("장교", cadre)), version,
        "legacy" if cadre_order is not None and tuple(cadre_order) != PRIORITY_CRITERIA else "default",
    )


DEFAULT_RULES = default_rules()


def catalog() -> dict[str, list[dict[str, object]]]:
    """Every 직책 and 주특기 known to the existing catalog (never a hard-coded subset)."""
    from user.app.services.specialties import (
        POSITION_SPECIALTIES, SPECIALTY_CATALOG, TEST_POSITION_SPECIALTIES,
    )

    names = {item.position for item in SPECIALTY_CATALOG.values()}
    names |= set(POSITION_SPECIALTIES) | set(TEST_POSITION_SPECIALTIES)
    names |= {INFANTRY_POSITION, DRIVER_POSITION}
    by_position: dict[str, list[str]] = {}
    for item in SPECIALTY_CATALOG.values():
        by_position.setdefault(item.position, []).append(item.code)
    return {
        "positions": [{"value": name, "specialties": sorted(by_position.get(name, []))}
                      for name in sorted(names, key=_sort_key)],
        "specialties": [
            {"value": item.code, "name": item.name, "position": item.position,
             "category": item.category, "branch": item.branch}
            for item in sorted(SPECIALTY_CATALOG.values(), key=lambda entry: entry.code)
        ],
    }


def _sort_key(value: str) -> str:
    return unicodedata.normalize("NFC", value)


def item_label(item: RuleItem, group: str) -> str:
    if item.kind == "position":
        if item.value == INFANTRY_POSITION and group == "병사":
            return INFANTRY_SERGEANT_LABEL
        return item.value
    from user.app.services.specialties import SPECIALTY_CATALOG

    entry = SPECIALTY_CATALOG.get(item.value)
    return f"{item.value} {entry.name}" if entry else item.value


def _parse_group(raw: object, where: str) -> tuple[tuple[RuleItem, ...], ...]:
    if not isinstance(raw, Mapping) or not isinstance(raw.get("tiers"), list) or len(raw["tiers"]) != 4:
        raise ValueError(f"{where}: 1·2·3순위와 기타 4개 구간이 필요합니다.")
    options = catalog()
    positions = {entry["value"] for entry in options["positions"]}
    specialties = {entry["value"] for entry in options["specialties"]}
    seen: set[tuple[str, str]] = set()
    tiers: list[tuple[RuleItem, ...]] = []
    count = 0
    for tier_index, items in enumerate(raw["tiers"]):
        if not isinstance(items, list):
            raise ValueError(f"{where} {TIER_LABELS[tier_index]}: 항목 목록이 올바르지 않습니다.")
        parsed: list[RuleItem] = []
        for entry in items:
            if not isinstance(entry, Mapping):
                raise ValueError(f"{where} {TIER_LABELS[tier_index]}: 항목 형식이 올바르지 않습니다.")
            kind, value = entry.get("kind"), str(entry.get("value") or "").strip()
            sub_order = entry.get("sub_order") or "fit"
            if kind not in ITEM_KINDS:
                raise ValueError(f"{where}: 항목 종류는 직책 또는 주특기여야 합니다.")
            if kind == "position" and value not in positions:
                raise ValueError(f"{where}: '{value}'은(는) 직책 목록에 없습니다.")
            if kind == "specialty" and value not in specialties:
                raise ValueError(f"{where}: 주특기 '{value}'은(는) 주특기 목록에 없습니다.")
            if sub_order not in SUB_ORDERS:
                raise ValueError(f"{where}: 세부 순서 '{sub_order}'은(는) 지원하지 않습니다.")
            if (kind, value) in seen:
                label = value if kind == "position" else f"주특기 {value}"
                raise ValueError(f"{where}: '{label}'은(는) 한 구간에만 둘 수 있습니다.")
            seen.add((kind, value))
            parsed.append(RuleItem(kind, value, sub_order))
            count += 1
        tiers.append(tuple(parsed))
    if count > MAX_ITEMS_PER_TAB:
        raise ValueError(f"{where}: 항목은 최대 {MAX_ITEMS_PER_TAB}개까지 지정할 수 있습니다.")
    return tuple(tiers)


def validate_rules(payload: object, base: RankingRules | None = None, *, version: int = 0) -> RankingRules:
    """Validate a submitted rule set (all three tabs).

    A tab equal to its current or built-in default tiers keeps that rest tier (so the default
    still reproduces today's ranking); any customized tab ranks unlisted items in 기타.
    """
    if not isinstance(payload, Mapping):
        raise ValueError("순위 기준 형식이 올바르지 않습니다.")
    groups: list[tuple[str, GroupRules]] = []
    customized = False
    for key in RULE_GROUPS:
        if key not in payload:
            raise ValueError(f"{GROUP_LABELS[key]} 순위 기준이 없습니다.")
        tiers = _parse_group(payload[key], GROUP_LABELS[key])
        rest = ETC_TIER
        for reference in (base, DEFAULT_RULES):
            if reference is not None and reference.group(key).tiers == tiers:
                rest = reference.group(key).rest_tier
                break
        customized = customized or rest == ETC_TIER
        groups.append((key, GroupRules(tiers, rest)))
    return RankingRules(tuple(groups), version, "trial", customized)


def stored_version(root: OrganizationNode | None) -> int:
    data = _stored(root)
    return int(data.get("version", 0)) if data else 0


def _stored(root: OrganizationNode | None) -> dict[str, object] | None:
    if root is None or not root.ranking_rules:
        return None
    try:
        data = json.loads(root.ranking_rules)
        return data if isinstance(data, dict) else None
    except (TypeError, ValueError):
        return None


def rules_for_root(root: OrganizationNode | None) -> RankingRules:
    """Saved rules, else the legacy 부사관·장교 order, else the built-in default."""
    data = _stored(root)
    version = int(data.get("version", 0)) if data else 0
    if data and isinstance(data.get("groups"), Mapping):
        try:
            groups = []
            for key in RULE_GROUPS:
                raw = data["groups"][key]
                groups.append((key, GroupRules(_parse_group(raw, GROUP_LABELS[key]), int(raw["rest_tier"]))))
            return RankingRules(tuple(groups), version, "saved",
                                any(rules.rest_tier == ETC_TIER for _, rules in groups))
        except (KeyError, TypeError, ValueError):
            logger.warning("Ignoring unreadable ranking_rules for organization node %s", root.id if root else None)
    if data and data.get("reset"):
        return default_rules(version=version)
    legacy = saved_cadre_priority(root)
    return default_rules(legacy, version=version)


def root_by_name(db: Session, root_name: str | None) -> OrganizationNode | None:
    if root_name is None:
        return None
    return db.scalar(select(OrganizationNode).where(
        OrganizationNode.kind == "root", OrganizationNode.name == root_name,
    ))


def rules_for_root_name(db: Session, root_name: str | None) -> RankingRules:
    return rules_for_root(root_by_name(db, root_name))


def rules_by_unit(db: Session) -> Callable[[Person], RankingRules]:
    """Resolver for mixed-unit lists: each person ranks by their own 동대's rules."""
    roots = {
        _normalized(node.name): rules_for_root(node)
        for node in db.scalars(select(OrganizationNode).where(
            OrganizationNode.kind == "root", OrganizationNode.parent_id.is_(None)))
    }

    def resolve(person: Person) -> RankingRules:
        return roots.get(_normalized(person.unit), DEFAULT_RULES)

    return resolve


def _normalized(value: str | None) -> str:
    return unicodedata.normalize("NFC", value.strip()) if value else ""


def rule_group_for(personnel_category: str) -> str:
    return personnel_category if personnel_category in RULE_GROUPS else "병사"


def match_rule(rules: RankingRules, person: Person, group: str) -> RuleMatch:
    """주특기 item beats 직책 item; unlisted people rank in the rest tier."""
    from user.app.services.assignment import normalize_specialty

    tabs = rules.group(group)
    code = normalize_specialty(person.specialty)
    found = tabs.index.get(("specialty", code)) if code else None
    if found is None:
        position = (person.position or "").strip()
        found = tabs.index.get(("position", position))
        if found is not None and position == INFANTRY_POSITION and group == "병사" and person.rank != "병장":
            found = None
    if found is None:
        return RuleMatch(tabs.rest_tier, REST_INDEX, None,
                         REST_LABEL_CUSTOM if tabs.rest_tier == ETC_TIER else REST_LABEL_DEFAULT)
    tier, index, item = found
    return RuleMatch(tier, index, item, item_label(item, group))


def rule_warnings(rules: RankingRules) -> list[dict[str, str]]:
    """Warn when a 직책 and one of its 주특기 sit in different tiers (the 주특기 item wins)."""
    from user.app.services.specialties import SPECIALTY_CATALOG

    warnings = []
    for group, tabs in rules.groups:
        for (kind, value), (tier, _, item) in tabs.index.items():
            if kind != "specialty":
                continue
            entry = SPECIALTY_CATALOG.get(value)
            if entry is None:
                continue
            position = tabs.index.get(("position", entry.position))
            if position is not None and position[0] != tier:
                warnings.append({
                    "group": group,
                    "message": (f"{GROUP_LABELS[group]}: 주특기 {item_label(item, group)}({TIER_LABELS[tier]})와 "
                                f"직책 {entry.position}({TIER_LABELS[position[0]]})이 다른 구간에 있습니다. "
                                "주특기 항목이 우선합니다."),
                })
    return warnings


def describe(rules: RankingRules) -> dict[str, object]:
    """Editor view of a rule set with labels, rest placement and warnings."""
    tabs = {}
    for group, tab in rules.groups:
        tabs[group] = {
            "label": GROUP_LABELS[group],
            "rest_tier": tab.rest_tier,
            "rest_label": REST_LABEL_CUSTOM if tab.rest_tier == ETC_TIER else REST_LABEL_DEFAULT,
            "tiers": [[{**item.as_dict(), "label": item_label(item, group)} for item in tier]
                      for tier in tab.tiers],
        }
    return {**rules.summary(), "customized": rules.customized, "groups": tabs,
            "warnings": rule_warnings(rules)}


def storage_json(rules: RankingRules) -> str:
    return json.dumps({"version": rules.version, "groups": rules.canonical()},
                      ensure_ascii=False, sort_keys=True)
