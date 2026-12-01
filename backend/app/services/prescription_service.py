"""处方生成服务：原始健康档案 → 一人一策运动处方（4 周计划）。

专业依据全部来自知识库（Milvus）：体测成绩由代码按国标评分表查表，频率、强度、时间等决定
依据按主题检索到的权威资料摘录，动作只能从知识库训练手册的练习条目里选。模型负责理解档案、
取舍与排期，并在每个决定上写明依据的条目编号；代码负责核对：

- 动作编号必须在候选集内，训练量不超上限；
- 4 周计划循序渐进：4 周、每周周一到周日齐全，每个训练日各环节时长自洽，第 1 周从低强度和少组数起步、逐周小步提高；
- 引用的编号必须真实存在，FITT-VP 六项每项至少引用一条摘录；
  以上任一条不满足，带问题清单重生成一次；
- 目录里没有的常规活动（快步走、慢跑等），名称要能在摘录原文里找到，找不到的标记「待核实」；
- 检索不到针对性资料的问题，原样记入 knowledge_gaps，随处方交给审核人。

知识库不可用时不生成处方（mock 模式离线联调除外）：处方必须有依据，不退回只靠模型记忆。

生成前先过运动前健康筛查（app/services/screening.py）：筛查不通过直接返回筛查结论，
不检索知识库，也不调用模型。
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from typing import Any

from pydantic import ValidationError

from app.llm.provider import LLMError, LLMServiceError, LLMTruncatedError, extract_json, get_provider
from app.prompts import prescription as prompt
from app.schemas.prescription import PrescriptionResult, RiskNote
from app.schemas.record import HealthRecord
from app.services.common import current_versions, now_iso
from app.services.data_loader import save_prescription_result
from app.services.kb import context as kb_context
from app.services.kb.context import KnowledgeContext
from app.services.kb.store import KnowledgeBaseUnavailable
from app.services.screening import check_screening

DISCLAIMER = (
    "本运动处方由 AI 生成，仅供参考，不作为医疗诊断依据。"
    "执行中出现不适请立即停止并咨询专业人员。"
)

# 处方是一份 4 周计划：前两周适应与技术学习，后两周渐进发展，第 4 周结束时复测。
# 每周下面是周一到周日每天的安排
PLAN_WEEKS = 4
WEEK_PHASES = {1: "适应与技术学习", 2: "适应与技术学习", 3: "渐进发展", 4: "渐进发展"}
WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
# 强度档位由低到高。中小学生一律按初学者处理，最高到中等强度
INTENSITY_LEVELS = ("低强度", "中低强度", "中等强度")

# 训练量内置上限：超限触发一次重生成
MAX_SESSIONS_PER_WEEK = 6
MAX_SESSION_MINUTES = 90
MAX_SESSION_MINUTES_UNDER_12 = 60

# 循序渐进：相邻两周之间，每周训练天数、单次时长、强度三项里最多提高一项，且各自最多提高这么多
MAX_SESSIONS_STEP = 1
MAX_MINUTES_STEP = 10
MAX_INTENSITY_STEP = 1
# 第 1 周抗阻动作的组数上限；之后同一个动作每周最多加 1 组
FIRST_WEEK_MAX_SETS = 2
MAX_SETS_STEP = 1

FITT_LABELS = {
    "frequency": "运动频率",
    "intensity": "运动强度",
    "time": "运动时间",
    "type": "运动类型",
    "volume": "周运动总量",
    "progression": "运动进阶",
}

# NL 为空时按年级估算年龄，用于单次时长上限与 prompt 提示
_GRADE_AGE = {
    "初一": 13, "初二": 14, "初三": 15,
    "七年级": 13, "八年级": 14, "九年级": 15,
    "高一": 16, "高二": 17, "高三": 18,
    "一年级": 7, "二年级": 8, "三年级": 9,
    "四年级": 10, "五年级": 11, "六年级": 12,
}

_ID_RE = re.compile(r"[ES]\d+")
_SPACE_RE = re.compile(r"\s+")
# 常规活动名称里的连接词与修饰性后缀：核对时拆开、去掉，只拿活动名本身去摘录里找
_ACTIVITY_SPLIT_RE = re.compile(r"[+＋、，,/／·]|[与和及或]|交替|结合")
_ACTIVITY_SUFFIX_RE = re.compile(r"(?:练习|训练|运动|活动|放松|热身|整理|恢复)$")
_PARENTHESES_RE = re.compile(r"[（(][^）)]*[）)]")
# 剂量文字里的组数：「2 组 × 8 次」「10 次 × 2 组」「1—2 组」
_SETS_RE = re.compile(r"(\d+)\s*(?:[-~～–—至到]\s*(\d+)\s*)?组")


def parse_age(record: HealthRecord) -> int | None:
    """从原始档案解析年龄：NL 字段优先，空值按年级估算。"""
    try:
        return int(float((record.physical_exam.NL or "").strip()))
    except ValueError:
        pass
    grade = (record.physical_exam.SCHOOL_GRADE or record.fitness_test.NJ or "").strip()
    for token, age in _GRADE_AGE.items():
        if token in grade:
            return age
    return None


# ---------------------------------------------------------------------------
# 模型输出的遍历与归一
# ---------------------------------------------------------------------------


def _ids(value: Any) -> list[str]:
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


def _weeks(payload: dict[str, Any]) -> list[dict[str, Any]]:
    return [week for week in payload.get("weekly_plan") or [] if isinstance(week, dict)]


def _week_number(week: dict[str, Any]) -> int | None:
    try:
        return int(str(week.get("week", "")).strip())
    except ValueError:
        return None


def _week_label(week: dict[str, Any]) -> str:
    return f"第{_week_number(week) or '?'}周"


def _week_days(week: dict[str, Any]) -> list[dict[str, Any]]:
    return [day for day in week.get("days") or [] if isinstance(day, dict)]


def _training_days(week: dict[str, Any]) -> list[dict[str, Any]]:
    return [day for day in _week_days(week) if day.get("is_training_day")]


def _session_minutes(week: dict[str, Any]) -> int | None:
    """这一周训练日里最长的一次是多少分钟。"""
    minutes = [day["total_minutes"] for day in _training_days(week) if isinstance(day.get("total_minutes"), int)]
    return max(minutes) if minutes else None


def _day_items(day: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        item
        for block in day.get("blocks") or []
        for item in (block.get("items") if isinstance(block, dict) else None) or []
        if isinstance(item, dict)
    ]


def _week_items(week: dict[str, Any]) -> list[dict[str, Any]]:
    return [item for day in _week_days(week) for item in _day_items(day)]


def _plan_items(payload: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """4 周计划里的全部条目：(第几周星期几, 条目)。"""
    return [
        (f"{_week_label(week)}{day.get('day', '')}", item)
        for week in _weeks(payload)
        for day in _week_days(week)
        for item in _day_items(day)
    ]


def _citing_elements(payload: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """处方里所有可以带引用的位置：(位置说明, 元素)。位置说明用于「被哪里引用」的回溯。"""
    elements: list[tuple[str, dict[str, Any]]] = []
    fitt = payload.get("fitt_vp") if isinstance(payload.get("fitt_vp"), dict) else {}
    for key, label in FITT_LABELS.items():
        if isinstance(fitt.get(key), dict):
            elements.append((label, fitt[key]))
    if isinstance(payload.get("intensity_control"), dict):
        elements.append(("强度监测", payload["intensity_control"]))
    for week in _weeks(payload):
        elements.append((f"{_week_label(week)}安排", week))
    for where, item in _plan_items(payload):
        elements.append((f"{where}·{item.get('name', '')}", item))
    for note in payload.get("risk_notes") or []:
        if isinstance(note, dict):
            elements.append((f"风险提示：{note.get('item', '')}", note))
    for item in payload.get("forbidden_or_limited") or []:
        if isinstance(item, dict):
            elements.append((f"运动禁忌：{item.get('target', '')}", item))
    return elements


def _used_exercise_ids(payload: dict[str, Any]) -> list[str]:
    ids: list[str] = []
    for _week, item in _plan_items(payload):
        exercise_id = str(item.get("exercise_id") or "").strip()
        if exercise_id:
            ids.append(exercise_id)
    return ids


# ---------------------------------------------------------------------------
# 校验：不通过则带问题清单重生成一次
# ---------------------------------------------------------------------------


def _sets(dosage: Any) -> int | None:
    """剂量文字里的组数（写成范围时取上限）；没有写组数返回 None。"""
    found = [int(number) for match in _SETS_RE.findall(str(dosage or "")) for number in match if number]
    return max(found) if found else None


def _sets_by_exercise(week: dict[str, Any]) -> dict[str, tuple[int, str]]:
    """一周里各动作的组数：{动作编号或名称: (组数, 名称)}，只收写了组数的条目。"""
    result: dict[str, tuple[int, str]] = {}
    for item in _week_items(week):
        name = str(item.get("name") or "").strip()
        key = str(item.get("exercise_id") or "").strip() or name
        sets = _sets(item.get("dosage"))
        if key and sets is not None and sets > result.get(key, (0, ""))[0]:
            result[key] = (sets, name or key)
    return result


def _plan_problems(weeks: list[dict[str, Any]], max_minutes: int) -> list[str]:
    """4 周计划的结构与循序渐进：周次与星期齐全、每个训练日时长自洽、起步从轻、逐周小步提高。"""
    numbers = [_week_number(week) for week in weeks]
    if numbers != list(range(1, PLAN_WEEKS + 1)):
        return [f"weekly_plan 必须恰好 {PLAN_WEEKS} 条，week 依次为 1 到 {PLAN_WEEKS}（当前是 {numbers}）"]

    problems: list[str] = []
    for week in weeks:
        label = _week_label(week)
        names = [str(day.get("day", "")) for day in _week_days(week)]
        if names != list(WEEKDAYS):
            problems.append(f"{label}的 days 必须是周一到周日各一条、按顺序排列（当前是 {names}）")
            continue
        training = _training_days(week)
        if not 1 <= len(training) <= MAX_SESSIONS_PER_WEEK:
            problems.append(
                f"{label}有 {len(training)} 个训练日，应在 1 到 {MAX_SESSIONS_PER_WEEK} 天之间，每周至少留 1 天休息"
            )
        if week.get("intensity_level") not in INTENSITY_LEVELS:
            problems.append(f"{label}的 intensity_level 只能是{'、'.join(INTENSITY_LEVELS)}之一")
        for day in training:
            where = f"{label}{day['day']}"
            minutes = day.get("total_minutes")
            if not isinstance(minutes, int) or not 1 <= minutes <= max_minutes:
                problems.append(f"{where}的 total_minutes 应是不超过 {max_minutes} 的整数分钟（当前是 {minutes!r}）")
            if not _day_items(day):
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
            for item in _week_items(first)
            if (_sets(item.get("dosage")) or 0) > FIRST_WEEK_MAX_SETS
        )
    )
    if heavy:
        problems.append(f"第1周是适应期，抗阻动作从 1—{FIRST_WEEK_MAX_SETS} 组起步，以下条目组数过多：{'、'.join(heavy)}")

    for previous, current in zip(weeks, weeks[1:]):
        label = _week_label(current)
        last_week = _week_number(current) == PLAN_WEEKS
        steps = {
            "每周训练天数": (len(_training_days(current)) - len(_training_days(previous)), MAX_SESSIONS_STEP, "天"),
            "单次时长": (_session_minutes(current) - _session_minutes(previous), MAX_MINUTES_STEP, "分钟"),
            "强度": (
                INTENSITY_LEVELS.index(current["intensity_level"]) - INTENSITY_LEVELS.index(previous["intensity_level"]),
                MAX_INTENSITY_STEP,
                "档",
            ),
        }
        raised = [name for name, (delta, _limit, _unit) in steps.items() if delta > 0]
        if last_week:
            # 第 4 周结束时复测：可以维持或略减，不再加量
            if raised:
                problems.append(f"{label}结束时安排复测，不应再提高{'、'.join(raised)}，维持上一周或略减")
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
            f"{name}（{before[key][0]} 组 → {sets} 组）"
            for key, (sets, name) in after.items()
            if key in before and sets - before[key][0] > limit
        ]
        if jumps:
            rule = "不应再加组数" if last_week else f"同一个动作一周最多加 {MAX_SETS_STEP} 组"
            problems.append(f"{label}以下动作的组数增加过多（{rule}）：{'、'.join(jumps)}")
    return problems


def validate_payload(
    payload: dict[str, Any],
    *,
    context: KnowledgeContext,
    age: int | None = None,
) -> list[str]:
    """返回问题清单；为空表示通过。"""
    problems: list[str] = []

    if context.available:
        candidates = context.candidate_index
        off_list = sorted({item for item in _used_exercise_ids(payload) if item not in candidates})
        if off_list:
            problems.append(
                f"以下 exercise_id 不在可用动作目录中：{'、'.join(off_list)}"
                "（目录动作只能用目录里的编号；目录里没有的常规活动 exercise_id 留空）"
            )

        valid_ids = context.evidence_ids | context.fact_ids
        cited = [token for _where, element in _citing_elements(payload) for token in _ids(element.get("evidence_ids"))]
        unknown = sorted({token for token in cited if token not in valid_ids}, key=lambda t: (t[0], int(t[1:])))
        if unknown:
            problems.append(f"evidence_ids 引用了本次没有提供的编号：{'、'.join(unknown)}")

        if context.evidence:
            fitt = payload.get("fitt_vp") if isinstance(payload.get("fitt_vp"), dict) else {}
            missing = [
                label
                for key, label in FITT_LABELS.items()
                if not any(
                    token in context.evidence_ids
                    for token in _ids((fitt.get(key) or {}).get("evidence_ids") if isinstance(fitt.get(key), dict) else None)
                )
            ]
            if missing:
                problems.append(
                    f"fitt_vp 的以下各项没有引用权威资料摘录（evidence_ids 至少写一个 E 条目）：{'、'.join(missing)}"
                )

    max_minutes = MAX_SESSION_MINUTES_UNDER_12 if age is not None and age < 12 else MAX_SESSION_MINUTES
    problems.extend(_plan_problems(_weeks(payload), max_minutes))

    return problems


# ---------------------------------------------------------------------------
# 核对与回填：把依据链路补全进结果
# ---------------------------------------------------------------------------


def _compact(text: str) -> str:
    return _SPACE_RE.sub("", text)


def _activity_terms(name: str) -> list[str]:
    """「快步走与慢跑交替」→ ["快步走", "慢跑"]；「慢跑热身」→ ["慢跑"]；括号里的补充说明不算。"""
    terms: list[str] = []
    for part in _ACTIVITY_SPLIT_RE.split(_PARENTHESES_RE.sub("", _compact(name))):
        part = part.strip("：:")
        stripped = _ACTIVITY_SUFFIX_RE.sub("", part)
        term = stripped if len(stripped) >= 2 else part
        if len(term) >= 2:
            terms.append(term)
    return terms


def _resolve_items(payload: dict[str, Any], context: KnowledgeContext) -> list[str]:
    """逐条核对 4 周计划的条目，返回没有在摘录里找到依据的常规活动名称。

    - 没写编号但名称与目录动作完全一致：补上编号，按目录动作处理；
    - 常规活动：名称（拆掉连接词与修饰后缀）要能在某条摘录原文里找到，找到就把该摘录
      记到条目的 evidence_ids 上；找不到的标记 verified = False。
    """
    by_name = {exercise.name: exercise.code for exercise in context.candidates}
    texts = {entry.id: _compact(entry.hit.content) for entry in context.evidence}
    unverified: list[str] = []

    for _week, item in _plan_items(payload):
        item["evidence_ids"] = [token for token in _ids(item.get("evidence_ids")) if token in texts or token in context.fact_ids]
        exercise_id = str(item.get("exercise_id") or "").strip()
        name = str(item.get("name") or "").strip()
        if not exercise_id and name in by_name:
            exercise_id = by_name[name]
        item["exercise_id"] = exercise_id
        item["verified"] = True
        if exercise_id or not context.available:
            continue

        terms = _activity_terms(name)
        supporting: list[str] = []
        for term in terms:
            hit = next(
                (
                    evidence_id
                    for evidence_id in [*item["evidence_ids"], *texts]
                    if evidence_id in texts and term in texts[evidence_id]
                ),
                None,
            )
            if hit is None:
                supporting = []
                break
            supporting.append(hit)
        if terms and supporting:
            for evidence_id in supporting:
                if evidence_id not in item["evidence_ids"]:
                    item["evidence_ids"].append(evidence_id)
        else:
            item["verified"] = False
            if name and name not in unverified:
                unverified.append(name)
    return unverified


def _knowledge_fields(payload: dict[str, Any], context: KnowledgeContext) -> dict[str, Any]:
    """由代码填写的依据链路：评定条目、摘录条目（含被引用位置）、未覆盖问题、知识库状态。"""
    valid_ids = context.evidence_ids | context.fact_ids
    cited_by: dict[str, list[str]] = {}
    for where, element in _citing_elements(payload):
        element["evidence_ids"] = [token for token in _ids(element.get("evidence_ids")) if token in valid_ids]
        for token in element["evidence_ids"]:
            if where not in cited_by.setdefault(token, []):
                cited_by[token].append(where)

    return {
        "assessment": [fact.to_dict() for fact in context.facts],
        "evidence": [
            {
                "id": entry.id,
                "source": entry.hit.source,
                "doc_title": entry.hit.doc_title,
                "doc_kind": entry.hit.doc_kind,
                "section": entry.hit.section,
                "pages": entry.hit.pages,
                "topics": entry.topics,
                "content": entry.hit.content,
                "score": entry.hit.score,
                "cited_by": cited_by.get(entry.id, []),
            }
            for entry in context.evidence
        ],
        "knowledge_gaps": [{"topic": topic.label, "note": topic.gap_note} for topic in context.gaps],
        "knowledge_base": {
            "available": context.available,
            "fingerprint": context.fingerprint,
            "collection": context.info.get("collection", ""),
            "embedding_model": context.info.get("embedding_model", ""),
            "retrieval_mode": context.retrieval_mode,
            "stage": context.stage or "",
            "documents": [
                {"title": doc["title"], "kind": doc["kind"], "md5": doc["md5"]}
                for doc in context.info.get("documents", [])
            ],
            "topics": [
                {
                    "label": topic.label,
                    "covered": topic.covered,
                    "evidence_ids": topic.evidence_ids,
                    "top_score": topic.top_score,
                }
                for topic in context.topics
            ],
            "candidate_exercises": len(context.candidates),
        },
    }


def _assemble(
    payload: dict[str, Any],
    *,
    record: HealthRecord,
    context: KnowledgeContext,
) -> PrescriptionResult:
    unverified = _resolve_items(payload, context)

    # 每周所处的阶段由周次决定；训练天数与单次时长从每日安排算出，都不由模型填写
    for week in _weeks(payload):
        week["phase"] = WEEK_PHASES.get(_week_number(week), "")
        week["sessions_per_week"] = len(_training_days(week))
        week["session_minutes"] = _session_minutes(week)

    candidates = context.candidate_index
    details: list[dict[str, Any]] = []
    unknown: list[str] = []
    for exercise_id in dict.fromkeys(_used_exercise_ids(payload)):
        exercise = candidates.get(exercise_id)
        if exercise is None:
            unknown.append(exercise_id)
        else:
            details.append(exercise.detail())

    payload.update(_knowledge_fields(payload, context))
    payload.update(
        {
            "student_id": record.student_id,
            "name": record.name,
            "generated_at": now_iso(),
            "versions": current_versions(context.fingerprint).model_dump(),
            "goals": payload.get("goals") or [],
            "exercise_details": details,
            "unknown_exercise_ids": unknown,
            "disclaimer": DISCLAIMER,
        }
    )
    result = PrescriptionResult.model_validate(payload)

    if unverified:
        result.risk_notes.append(
            RiskNote(
                level="低",
                item="常规活动安排",
                reason="以下常规活动按通用运动常识安排：" + "、".join(unverified),
                action="执行时按自身感受调整强度，出现不适降低强度或停止",
            )
        )
    return result


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


def _retrieval_summary(context: KnowledgeContext) -> str:
    gaps = len(context.gaps)
    mode = "" if context.retrieval_mode != "dense" else "（重排不可用，已降级为向量相似度把关）"
    return (
        f"知识库检索完成：{len(context.topics)} 个主题，命中 {len(context.evidence)} 条权威资料摘录"
        f"{f'，{gaps} 个主题知识库未覆盖' if gaps else ''}；"
        f"国标评分 {len(context.facts)} 项，可选动作 {len(context.candidates)} 个{mode}"
    )


async def stream_prescription(
    record: HealthRecord,
) -> AsyncIterator[tuple[str, Any]]:
    """流式生成处方。

    筛查不通过时只产出 ("screening", ScreeningBlock) 就结束。否则产出
    ("status", 说明) / ("thinking", 片段) / ("token", 片段) 供前端展示进度，
    ("retry", 原因) 表示触发了一次重生成，最后产出 ("result", PrescriptionResult) 或 ("error", 说明)。
    """
    block = check_screening(record.model_dump())
    if block is not None:
        yield ("screening", block)
        return

    yield ("status", "正在生成运动处方")
    provider = get_provider()
    record_view = record.to_prompt_dict()
    age = parse_age(record)

    yield ("status", "正在检索知识库")
    try:
        context = await kb_context.load(record_view)
    except KnowledgeBaseUnavailable as exc:
        if provider.name != "mock":
            yield ("error", f"知识库不可用，无法生成有依据的处方：{exc}")
            return
        # mock 模式只为离线联调页面：没有知识库也放行，结果里不带任何依据
        context = kb_context.offline()
    if context.available:
        yield ("status", _retrieval_summary(context))

    base_prompt = prompt.build_user_prompt(record=record_view, age=age, context=context)

    user_prompt = base_prompt
    last_problems: list[str] = []
    truncated = False

    for attempt in range(2):
        if attempt == 1:
            yield ("retry", "；".join(last_problems))
            # 截断与"内容不合规"是两类问题：截断要压缩表述，不合规要带问题清单重做
            user_prompt = (
                prompt.build_concise_prompt(base_prompt)
                if truncated
                else prompt.build_repair_prompt(base_prompt, "\n".join(last_problems))
            )

        buffer: list[str] = []
        truncated = False
        try:
            async for kind, chunk in provider.stream(prompt.SYSTEM, user_prompt):
                if kind == "thinking":
                    yield ("thinking", chunk)
                    continue
                buffer.append(chunk)
                yield ("token", chunk)
        except LLMTruncatedError as exc:
            truncated = True
            last_problems = [str(exc)]
            if attempt == 0:
                continue
            yield ("error", f"处方生成失败：{exc}")
            return
        except LLMServiceError as exc:
            # 模型服务本身报错（限流、额度用尽、鉴权失败、超时）：重试没有意义，直接告知原因
            yield ("error", f"处方生成失败：{exc}")
            return

        raw = "".join(buffer)
        try:
            payload = extract_json(raw)
        except LLMTruncatedError as exc:
            # 上游未报 max_tokens，但 JSON 没写完：同样按"太长"处理，重试要求精简
            truncated = True
            last_problems = [str(exc)]
            if attempt == 0:
                continue
            yield ("error", f"处方生成失败：{exc}")
            return
        except LLMError as exc:
            last_problems = [str(exc)]
            continue

        problems = validate_payload(payload, context=context, age=age)
        if problems and attempt == 0:
            last_problems = problems
            continue

        try:
            result = _assemble(payload, record=record, context=context)
        except ValidationError as exc:
            last_problems = [exc.json()]
            if attempt == 0:
                continue
            yield ("error", f"处方结构校验失败：{exc.errors()[:3]}")
            return

        if problems:
            result.risk_notes.append(
                RiskNote(
                    level="低",
                    item="内容核对提示",
                    reason="个别内容未通过自动核对：" + "；".join(problems),
                    action="相关条目请谨慎执行",
                )
            )

        try:
            # mock 占位结果不落盘，避免覆盖 data/prescriptions 里真实模型生成的处方
            if provider.name != "mock":
                save_prescription_result(result.model_dump())
        except OSError:
            # 落盘只是旁路留档，磁盘问题不应中断处方返回
            pass

        yield ("result", result)
        return

    yield ("error", "处方生成两次均未通过校验：" + "；".join(last_problems))
