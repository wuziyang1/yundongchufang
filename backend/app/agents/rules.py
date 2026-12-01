"""4 周计划的硬规则：常量、各 agent 共用的小工具，以及整份处方的总闸校验。

规则只在这里写一份：各 agent 的提示词用这些常量拼出来，代码校验也用它们，改规则只改这一处。
各 agent 对自己输出的校验在各自的模块里（planner.check、designer.check …）；
这里的 validate_payload 是组装完成后的总闸，对整份处方再核对一遍。
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from app.services.kb.context import KnowledgeContext

# 处方是一份 4 周计划：前两周适应与技术学习，后两周渐进发展，第 4 周结束时复测
PLAN_WEEKS = 4
WEEK_PHASES = {1: "适应与技术学习", 2: "适应与技术学习", 3: "渐进发展", 4: "渐进发展"}
WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
BLOCK_PHASES = ("热身", "主体", "放松")
REST_THEME = "休息"
# 强度档位由低到高。中小学生一律按初学者处理，最高到中等强度
INTENSITY_LEVELS = ("低强度", "中低强度", "中等强度")

# 训练量上限
MAX_SESSIONS_PER_WEEK = 6
MAX_SESSION_MINUTES = 90
MAX_SESSION_MINUTES_UNDER_12 = 60

# 循序渐进：相邻两周之间，每周训练天数、单次时长、强度三项里最多提高一项，且各自最多提高这么多
MAX_SESSIONS_STEP = 1
MAX_MINUTES_STEP = 10
MAX_INTENSITY_STEP = 1
# 起步时抗阻动作的组数上限；之后同一个动作每周最多加 1 组
START_MAX_SETS = 2
MAX_SETS_STEP = 1

# 训练单元：一次训练课的固定内容，四周里反复练，动作清单不变
MAX_UNITS = 4
MAX_UNIT_ITEMS = 6
# 周进阶时每个单元一周最多调整几个条目
MAX_ITEM_CHANGES = 2

# 每周唯一的进阶方式。前三个由代码沿用已有内容，后三个要让模型把进阶落到具体剂量上
START, KEEP, ADD_DAY = "起步", "维持", "加训练日"
LONGER, HARDER, MORE = "延长时长", "提高强度", "增加剂量"
PROGRESS = (START, KEEP, ADD_DAY, LONGER, HARDER, MORE)
MODEL_PROGRESS = (LONGER, HARDER, MORE)

FITT_LABELS = {
    "frequency": "运动频率",
    "intensity": "运动强度",
    "time": "运动时间",
    "type": "运动类型",
    "volume": "周运动总量",
    "progression": "运动进阶",
}

RESTRICTIONS = ("禁止", "限制")
RISK_LEVELS = ("高", "中", "低")

RETEST_WORD = "复测"

_ID_RE = re.compile(r"[ES]\d+")
_SPACE_RE = re.compile(r"\s+")
# 只在系统内部用的叫法：单元代号（单元 A）、条目代号（A3），以及「知识库」「摘录」这类说材料来源的词。
# 面向学生与家长的文字里不该出现
_INTERNAL_RE = re.compile(
    r"单元\s*[A-Da-d]|(?<![A-Za-z0-9])[A-D]\d{1,2}(?![A-Za-z0-9])|骨架|知识库|摘录|检索|针对性资料"
)
# 剂量文字里的组数：「2 组 × 8 次」「10 次 × 2 组」「1—2 组」
_SETS_RE = re.compile(r"(\d+)\s*(?:[-~～–—至到]\s*(\d+)\s*)?组")
# 常规活动名称里的连接词与修饰性后缀：核对时拆开、去掉，只拿活动名本身去摘录里找
_ACTIVITY_SPLIT_RE = re.compile(r"[+＋、，,/／·]|[与和及或]|交替|结合")
_ACTIVITY_SUFFIX_RE = re.compile(r"(?:练习|训练|运动|活动|放松|热身|整理|恢复)$")
_PARENTHESES_RE = re.compile(r"[（(][^）)]*[）)]")


@dataclass
class Check:
    """一次校验的结论。fatal 表示结构不可用，后面的步骤没法在它上面继续。"""

    problems: list[str] = field(default_factory=list)
    fatal: bool = False


# ---------------------------------------------------------------------------
# 各 agent 共用的小工具
# ---------------------------------------------------------------------------


def text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def to_int(value: Any) -> int | None:
    """模型写的数字：容忍 "25"、25.0、"25 分钟" 这类写法。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    match = re.search(r"\d+(?:\.\d+)?", str(value or ""))
    return round(float(match.group())) if match else None


def ids(value: Any) -> list[str]:
    """把模型写的引用编号归一成 ["E2", "S3"]：容忍 "[E2]"、"E2、E3"、小写等写法。"""
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    found: list[str] = []
    for item in value:
        for token in _ID_RE.findall(str(item).upper()):
            if token not in found:
                found.append(token)
    return found


def keep_valid_ids(element: dict[str, Any], valid: set[str]) -> list[str]:
    """把一个元素的 evidence_ids 归一并只留有效编号，返回被去掉的编号。"""
    cited = ids(element.get("evidence_ids"))
    element["evidence_ids"] = [token for token in cited if token in valid]
    return [token for token in cited if token not in valid]


def sort_ids(tokens: Iterable[str]) -> list[str]:
    return sorted(set(tokens), key=lambda token: (token[0], int(token[1:])))


def sets(dosage: Any) -> int | None:
    """剂量文字里的组数（写成范围时取上限）；没有写组数返回 None。"""
    found = [int(number) for match in _SETS_RE.findall(str(dosage or "")) for number in match if number]
    return max(found) if found else None


def max_minutes(age: int | None) -> int:
    return MAX_SESSION_MINUTES_UNDER_12 if age is not None and age < 12 else MAX_SESSION_MINUTES


def internal_terms(values: Iterable[Any]) -> list[str]:
    """一组文字里出现的内部叫法（单元代号、条目代号、说材料来源的词）。"""
    return list(dict.fromkeys(match.group() for value in values for match in _INTERNAL_RE.finditer(text(value))))


def restriction(value: Any) -> str:
    """运动禁忌的取值只有两个词；模型在后面附加了说明文字时取其本意。"""
    return RESTRICTIONS[0] if "禁" in text(value) else RESTRICTIONS[1]


def item_refs(units: Iterable[dict[str, Any]]) -> dict[str, tuple[dict[str, Any], dict[str, Any]]]:
    """训练单元里每个条目的代号 → (单元, 条目)。代号是单元 key 加序号，如 A3，交给模型时写在条目前面。"""
    refs: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
    for unit in units:
        number = 0
        for block in unit["blocks"]:
            for item in block["items"]:
                number += 1
                refs[f"{unit['key']}{number}"] = (unit, item)
    return refs


def unit_minutes(unit: dict[str, Any]) -> int:
    return sum(block["minutes"] or 0 for block in unit["blocks"])


# ---------------------------------------------------------------------------
# 常规活动：目录里没有的日常身体活动，名称要能在摘录原文里找到
# ---------------------------------------------------------------------------


def compact(value: str) -> str:
    return _SPACE_RE.sub("", value)


def activity_terms(name: str) -> list[str]:
    """「快步走与慢跑交替」→ ["快步走", "慢跑"]；「慢跑热身」→ ["慢跑"]；括号里的补充说明不算。"""
    terms: list[str] = []
    for part in _ACTIVITY_SPLIT_RE.split(_PARENTHESES_RE.sub("", compact(name))):
        part = part.strip("：:")
        stripped = _ACTIVITY_SUFFIX_RE.sub("", part)
        term = stripped if len(stripped) >= 2 else part
        if len(term) >= 2:
            terms.append(term)
    return terms


def evidence_texts(context: KnowledgeContext) -> dict[str, str]:
    return {entry.id: compact(entry.hit.content) for entry in context.evidence}


def activity_support(name: str, cited: list[str], texts: dict[str, str]) -> list[str] | None:
    """常规活动的名称在哪几条摘录里找得到：优先看条目自己引用的摘录，再看其余摘录。

    名称拆出的每个活动名都要找得到，返回支持它的摘录编号；有一个找不到就返回 None。
    """
    terms = activity_terms(name)
    supporting: list[str] = []
    for term in terms:
        hit = next(
            (evidence_id for evidence_id in [*cited, *texts] if evidence_id in texts and term in texts[evidence_id]),
            None,
        )
        if hit is None:
            return None
        if hit not in supporting:
            supporting.append(hit)
    return supporting or None


# ---------------------------------------------------------------------------
# 组装后的处方：遍历
# ---------------------------------------------------------------------------


def weeks_of(payload: dict[str, Any]) -> list[dict[str, Any]]:
    return [week for week in payload.get("weekly_plan") or [] if isinstance(week, dict)]


def week_number(week: dict[str, Any]) -> int | None:
    try:
        return int(str(week.get("week", "")).strip())
    except ValueError:
        return None


def week_label(week: dict[str, Any]) -> str:
    return f"第{week_number(week) or '?'}周"


def week_days(week: dict[str, Any]) -> list[dict[str, Any]]:
    return [day for day in week.get("days") or [] if isinstance(day, dict)]


def training_days(week: dict[str, Any]) -> list[dict[str, Any]]:
    return [day for day in week_days(week) if day.get("is_training_day")]


def session_minutes(week: dict[str, Any]) -> int | None:
    """这一周训练日里最长的一次是多少分钟。"""
    minutes = [day["total_minutes"] for day in training_days(week) if isinstance(day.get("total_minutes"), int)]
    return max(minutes) if minutes else None


def day_items(day: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        item
        for block in day.get("blocks") or []
        for item in (block.get("items") if isinstance(block, dict) else None) or []
        if isinstance(item, dict)
    ]


def week_items(week: dict[str, Any]) -> list[dict[str, Any]]:
    return [item for day in week_days(week) for item in day_items(day)]


def plan_items(payload: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """4 周计划里的全部条目：(第几周星期几, 条目)。"""
    return [
        (f"{week_label(week)}{day.get('day', '')}", item)
        for week in weeks_of(payload)
        for day in week_days(week)
        for item in day_items(day)
    ]


def citing_elements(payload: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """处方里所有可以带引用的位置：(位置说明, 元素)。位置说明用于「被哪里引用」的回溯。"""
    elements: list[tuple[str, dict[str, Any]]] = []
    fitt = payload.get("fitt_vp") if isinstance(payload.get("fitt_vp"), dict) else {}
    for key, label in FITT_LABELS.items():
        if isinstance(fitt.get(key), dict):
            elements.append((label, fitt[key]))
    if isinstance(payload.get("intensity_control"), dict):
        elements.append(("强度监测", payload["intensity_control"]))
    for week in weeks_of(payload):
        elements.append((f"{week_label(week)}安排", week))
    for where, item in plan_items(payload):
        elements.append((f"{where}·{item.get('name', '')}", item))
    for note in payload.get("risk_notes") or []:
        if isinstance(note, dict):
            elements.append((f"风险提示：{note.get('item', '')}", note))
    for item in payload.get("forbidden_or_limited") or []:
        if isinstance(item, dict):
            elements.append((f"运动禁忌：{item.get('target', '')}", item))
    return elements


def used_exercise_ids(payload: dict[str, Any]) -> list[str]:
    return [code for _where, item in plan_items(payload) if (code := text(item.get("exercise_id")))]


# ---------------------------------------------------------------------------
# 总闸：对组装好的整份处方再核对一遍
# ---------------------------------------------------------------------------


def _sets_by_exercise(week: dict[str, Any]) -> dict[str, tuple[int, str]]:
    """一周里各动作的组数：{动作编号或名称: (组数, 名称)}，只收写了组数的条目。"""
    result: dict[str, tuple[int, str]] = {}
    for item in week_items(week):
        name = text(item.get("name"))
        key = text(item.get("exercise_id")) or name
        count = sets(item.get("dosage"))
        if key and count is not None and count > result.get(key, (0, ""))[0]:
            result[key] = (count, name or key)
    return result


def plan_problems(weeks: list[dict[str, Any]], limit_minutes: int) -> list[str]:
    """4 周计划的结构与循序渐进：周次与星期齐全、每个训练日时长自洽、起步从轻、逐周小步提高。"""
    numbers = [week_number(week) for week in weeks]
    if numbers != list(range(1, PLAN_WEEKS + 1)):
        return [f"weekly_plan 必须恰好 {PLAN_WEEKS} 条，week 依次为 1 到 {PLAN_WEEKS}（当前是 {numbers}）"]

    problems: list[str] = []
    for week in weeks:
        label = week_label(week)
        names = [str(day.get("day", "")) for day in week_days(week)]
        if names != list(WEEKDAYS):
            problems.append(f"{label}的 days 必须是周一到周日各一条、按顺序排列（当前是 {names}）")
            continue
        training = training_days(week)
        if not 1 <= len(training) <= MAX_SESSIONS_PER_WEEK:
            problems.append(
                f"{label}有 {len(training)} 个训练日，应在 1 到 {MAX_SESSIONS_PER_WEEK} 天之间，每周至少留 1 天休息"
            )
        if week.get("intensity_level") not in INTENSITY_LEVELS:
            problems.append(f"{label}的 intensity_level 只能是{'、'.join(INTENSITY_LEVELS)}之一")
        for day in training:
            where = f"{label}{day['day']}"
            minutes = day.get("total_minutes")
            if not isinstance(minutes, int) or not 1 <= minutes <= limit_minutes:
                problems.append(f"{where}的 total_minutes 应是不超过 {limit_minutes} 的整数分钟（当前是 {minutes!r}）")
            if not day_items(day):
                problems.append(f"{where}是训练日，但没有安排训练内容")
            parts = [block.get("minutes") for block in day.get("blocks") or [] if isinstance(block, dict)]
            if isinstance(minutes, int) and parts and all(isinstance(part, int) for part in parts) and sum(parts) != minutes:
                problems.append(f"{where}各环节分钟数之和是 {sum(parts)}，与 total_minutes {minutes} 不一致")
    if problems:
        return problems

    first = weeks[0]
    if first["intensity_level"] != INTENSITY_LEVELS[0]:
        problems.append(f"第1周是适应期，intensity_level 应是「{INTENSITY_LEVELS[0]}」")
    heavy = list(
        dict.fromkeys(
            f"{item.get('name', '')}（{item.get('dosage', '')}）"
            for item in week_items(first)
            if (sets(item.get("dosage")) or 0) > START_MAX_SETS
        )
    )
    if heavy:
        problems.append(f"第1周是适应期，抗阻动作从 1—{START_MAX_SETS} 组起步，以下条目组数过多：{'、'.join(heavy)}")

    for previous, current in zip(weeks, weeks[1:]):
        label = week_label(current)
        last_week = week_number(current) == PLAN_WEEKS
        steps = {
            "每周训练天数": (len(training_days(current)) - len(training_days(previous)), MAX_SESSIONS_STEP, "天"),
            "单次时长": (session_minutes(current) - session_minutes(previous), MAX_MINUTES_STEP, "分钟"),
            "强度": (
                INTENSITY_LEVELS.index(current["intensity_level"]) - INTENSITY_LEVELS.index(previous["intensity_level"]),
                MAX_INTENSITY_STEP,
                "档",
            ),
        }
        raised = [name for name, (delta, _limit, _unit) in steps.items() if delta > 0]
        if last_week:
            # 第 4 周结束时复测：不再加量
            if raised:
                problems.append(f"{label}结束时安排复测，不应再提高{'、'.join(raised)}，维持上一周")
        else:
            lowered = [name for name, (delta, _limit, _unit) in steps.items() if delta < 0]
            if lowered:
                problems.append(f"{label}的{'、'.join(lowered)}低于上一周：计划应由轻到重，前三周每一周都不低于上一周")
            if len(raised) > 1:
                problems.append(f"{label}相对上一周同时提高了{'、'.join(raised)}，每周最多提高其中一项")
            for name, (delta, limit, unit) in steps.items():
                if delta > limit:
                    problems.append(f"{label}的{name}比上一周提高了 {delta} {unit}，一周最多提高 {limit} {unit}")

        before, after = _sets_by_exercise(previous), _sets_by_exercise(current)
        limit = 0 if last_week else MAX_SETS_STEP
        jumps = [
            f"{name}（{before[key][0]} 组 → {count} 组）"
            for key, (count, name) in after.items()
            if key in before and count - before[key][0] > limit
        ]
        if jumps:
            rule = "不应再加组数" if last_week else f"同一个动作一周最多加 {MAX_SETS_STEP} 组"
            problems.append(f"{label}以下动作的组数增加过多（{rule}）：{'、'.join(jumps)}")
    return problems


def validate_payload(payload: dict[str, Any], *, context: KnowledgeContext, age: int | None = None) -> list[str]:
    """整份处方的问题清单；为空表示通过。"""
    problems: list[str] = []

    if context.available:
        candidates = context.candidate_index
        off_list = sorted({item for item in used_exercise_ids(payload) if item not in candidates})
        if off_list:
            problems.append(f"以下 exercise_id 不在可用动作目录中：{'、'.join(off_list)}")

        valid_ids = context.evidence_ids | context.fact_ids
        cited = [token for _where, element in citing_elements(payload) for token in ids(element.get("evidence_ids"))]
        unknown = sort_ids(token for token in cited if token not in valid_ids)
        if unknown:
            problems.append(f"evidence_ids 引用了本次没有提供的编号：{'、'.join(unknown)}")

        if context.evidence:
            fitt = payload.get("fitt_vp") if isinstance(payload.get("fitt_vp"), dict) else {}
            missing = [
                label
                for key, label in FITT_LABELS.items()
                if not any(
                    token in context.evidence_ids
                    for token in ids((fitt.get(key) or {}).get("evidence_ids") if isinstance(fitt.get(key), dict) else None)
                )
            ]
            if missing:
                problems.append(f"fitt_vp 的以下各项没有引用权威资料摘录：{'、'.join(missing)}")

    problems.extend(plan_problems(weeks_of(payload), max_minutes(age)))
    return problems
