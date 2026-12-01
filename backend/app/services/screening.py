"""运动前健康筛查门控。

处方生成前唯一的代码安全路径：按档案 health_screening 的六项答案得出筛查结论，不经过模型。
六项全部答「没有」才进入处方生成；否则返回结论与处理提示，不生成处方。

结论有三种，同时命中时取最重的一种：暂停运动并转介 > 需专业人员审核 > 补充信息后再生成。
没有回答的题目按「不清楚」处理 —— 关键健康信息不完整时不能当作没有风险。
题目、各题的处置与结论文案都在 data/screening_rules.json。
"""

from __future__ import annotations

from typing import Any

from app.schemas.screening import ScreeningBlock, ScreeningItem
from app.services.data_loader import screening_rules

# 结论由重到轻
_SEVERITY = ("refer", "review", "supplement")


def check_screening(record: dict[str, Any]) -> ScreeningBlock | None:
    """六项全部答「没有」返回 None；否则返回筛查结论。"""
    rules = screening_rules()
    answers = record.get("health_screening") or {}

    items: list[ScreeningItem] = []
    kinds: set[str] = set()
    for question in rules["questions"]:
        answer = str(answers.get(question["key"]) or "").strip()
        if answer == rules["clear_answer"]:
            continue
        if answer == rules["positive_answer"]:
            kind, handling = question["positive"], question["handling"]
        else:
            kind, handling = "supplement", rules["unknown_handling"]
        kinds.add(kind)
        items.append(
            ScreeningItem(
                key=question["key"],
                question=question["text"],
                answer=answer or "未回答",
                handling=handling,
            )
        )

    if not items:
        return None

    kind = next(kind for kind in _SEVERITY if kind in kinds)
    template = rules["conclusions"][kind]
    return ScreeningBlock(
        kind=kind,
        conclusion=template["conclusion"],
        message=template["message"],
        items=items,
        advice=template["advice"],
        next_step=template["next_step"],
        disclaimer=rules["disclaimer"],
    )
