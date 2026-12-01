"""组装：训练单元 × 每周日历 → 每日课表；把依据链路补全进结果。

各 agent 的产出在这里合成一份处方：
- 每周的训练日历与各单元当周的内容展开成周一到周日的每日安排（休息日由代码填）；
- 每周所处的阶段、训练天数、单次时长从每日安排算出，不由模型填写；
- 被选用动作的完整说明与出处页码、每条摘录被处方哪些位置引用、知识库未覆盖的问题、
  知识库指纹，全部由代码回填；
- 最后过一遍总闸（rules.validate_payload）。各步没能修好的问题、总闸发现的问题、代码已经
  处理掉的问题（去掉的条目、改为维持的周）都记入 check_notes 留档；前两类还在页面上给一条
  面向家长的提示。
"""

from __future__ import annotations

import copy
from typing import Any

from app.agents import rules
from app.schemas.prescription import PrescriptionResult, RiskNote
from app.schemas.record import HealthRecord
from app.services.common import current_versions, now_iso
from app.services.kb.context import KnowledgeContext

DISCLAIMER = (
    "本运动处方由 AI 生成，仅供参考，不作为医疗诊断依据。"
    "执行中出现不适请立即停止并咨询专业人员。"
)


def weekly_plan(
    week_frames: list[dict[str, Any]], week_units: list[dict[str, dict[str, Any]]]
) -> list[dict[str, Any]]:
    """每周的日历与当周各单元的内容 → weekly_plan：每周一条，下面是周一到周日 7 天。"""
    weeks: list[dict[str, Any]] = []
    for frame, units in zip(week_frames, week_units):
        days: list[dict[str, Any]] = []
        for day in rules.WEEKDAYS:
            key = frame["schedule"].get(day)
            if key is None:
                days.append(
                    {"day": day, "unit": "", "theme": rules.REST_THEME, "total_minutes": 0,
                     "is_training_day": False, "blocks": []}
                )
                continue
            unit = units[key]
            days.append(
                {
                    "day": day,
                    "unit": key,
                    "theme": unit["theme"],
                    "total_minutes": rules.unit_minutes(unit),
                    "is_training_day": True,
                    # 每天一份独立的拷贝：回填依据时会逐条改条目
                    "blocks": copy.deepcopy(unit["blocks"]),
                }
            )
        weeks.append(
            {
                "week": frame["week"],
                "progress": frame["progress"],
                "focus": frame["focus"],
                "intensity_level": frame["intensity_level"],
                "intensity_note": frame["intensity_note"],
                "change": frame["change"],
                "condition": frame["condition"],
                "rationale": frame["rationale"],
                "evidence_ids": list(frame["evidence_ids"]),
                "days": days,
            }
        )
    return weeks


def _knowledge_fields(payload: dict[str, Any], context: KnowledgeContext) -> dict[str, Any]:
    """由代码填写的依据链路：评定条目、摘录条目（含被引用位置）、未覆盖问题、知识库状态。"""
    valid_ids = context.evidence_ids | context.fact_ids
    cited_by: dict[str, list[str]] = {}
    for where, element in rules.citing_elements(payload):
        element["evidence_ids"] = [token for token in rules.ids(element.get("evidence_ids")) if token in valid_ids]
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


def build(
    payload: dict[str, Any],
    *,
    record: HealthRecord,
    context: KnowledgeContext,
    age: int | None,
    trace: list[dict[str, Any]],
    notes: list[str],
    handled: list[str],
) -> PrescriptionResult:
    """payload 含 goals、fitt_vp、weekly_plan、intensity_control、risk_notes、forbidden_or_limited。

    notes 是各步试完仍没修好的问题，handled 是代码已经处理掉的问题。
    """
    for week in rules.weeks_of(payload):
        week["phase"] = rules.WEEK_PHASES.get(rules.week_number(week), "")
        week["sessions_per_week"] = len(rules.training_days(week))
        week["session_minutes"] = rules.session_minutes(week)

    candidates = context.candidate_index
    details: list[dict[str, Any]] = []
    unknown: list[str] = []
    for exercise_id in dict.fromkeys(rules.used_exercise_ids(payload)):
        exercise = candidates.get(exercise_id)
        if exercise is None:
            unknown.append(exercise_id)
        else:
            details.append(exercise.detail())

    unverified = list(
        dict.fromkeys(item["name"] for _where, item in rules.plan_items(payload) if item.get("verified") is False)
    )
    unresolved = list(dict.fromkeys([*notes, *rules.validate_payload(payload, context=context, age=age)]))

    payload.update(_knowledge_fields(payload, context))
    payload.update(
        {
            "student_id": record.student_id,
            "name": record.name,
            "generated_at": now_iso(),
            "versions": current_versions(context.fingerprint).model_dump(),
            "exercise_details": details,
            "unknown_exercise_ids": unknown,
            "pipeline": trace,
            "check_notes": [*handled, *unresolved],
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
    if unresolved:
        result.risk_notes.append(
            RiskNote(
                level="低",
                item="内容核对提示",
                reason="个别安排没有通过系统的自动核对",
                action="执行前请体育教师或专业人员确认",
            )
        )
    return result
