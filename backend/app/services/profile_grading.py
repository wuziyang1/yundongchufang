"""组织体质健康画像：国标单项评分、七项评价及北京中考体质健康赋分测算。

国标综合分仍由 kb/standards.py 计算。身体素质五项使用项目自定义权重，
缺测时按有效项目权重归一化，覆盖率保留原始有效权重之和。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from app.config import settings
from app.services.kb import standards, store
from app.services.kb.context import Fact
from app.services.kb.store import KnowledgeBaseUnavailable

NO_DATA = "数据不足"
DIMENSION_NAMES = ("身体形态", "身体机能", "耐力", "速度", "柔韧", "爆发力", "力量")
BEIJING_EXAM_GRADES = ("四年级", "六年级", "初二")


# 项目自定义身体素质权重（百分比）。来源为运动科学文献支持的主辅指标关系，
# 具体权重是待专家校准的初值；与国标综合分的权重独立。
def _rules(assessment: standards.Assessment) -> dict[str, dict[str, int]]:
    grade, sex = assessment.grade, assessment.sex
    if grade not in standards.GRADES or sex not in ("男", "女"):
        return {}
    primary = grade in standards.PRIMARY
    junior_primary = grade in standards.PRIMARY[:4]
    lower_primary = grade in standards.PRIMARY[:2]
    if junior_primary:
        endurance = {"YFZTSCJ": 100}
    elif primary:
        endurance = {"WSMWFPCJ": 80, "YFZTSCJ": 20}
    else:
        endurance = {"YQMCJ" if sex == "男" else "BBMCJ": 100}
    if lower_primary:
        strength = {"YFZTSCJ": 100}
    elif primary:
        strength = {"YWQZCJ": 80, "YFZTSCJ": 20}
    else:
        strength = {"YTXSCJ" if sex == "男" else "YWQZCJ": 70, "LDTYCJ": 30}
    return {
        "身体形态": {"BMI": 100},
        "身体机能": {"FHLCJ": 100},
        "耐力": endurance,
        "速度": {"WSMCJ": 100},
        "柔韧": {"ZWTQQCJ": 100},
        "爆发力": {"WSMCJ": 60, "YFZTSCJ": 40} if primary else {"LDTYCJ": 80, "WSMCJ": 20},
        "力量": strength,
    }


def beijing_exam(assessment: standards.Assessment) -> dict[str, Any] | None:
    """京教体艺〔2021〕31号：四、六、八年级体质健康考核，每次满分10分。

    小学、初中均按当前完整国标总分测算，仅四、六、八年级统测计入中考。
    """
    if assessment.grade_inferred or assessment.grade not in (*standards.PRIMARY, *standards.SECONDARY[:3]):
        return None
    score = assessment.total
    if score is None:
        return {"score": None}
    for minimum, points in ((80, 10), (75, 8.5), (70, 8), (65, 7.5), (60, 7), (0, 5.5)):
        if score >= minimum:
            return {"score": points}
    return {"score": None}


@dataclass
class Dimension:
    name: str
    facts: list[Fact] = field(default_factory=list)
    missing: list[standards.MissingItem] = field(default_factory=list)
    score: float | None = None
    level: str = NO_DATA
    weights: list[float] = field(default_factory=list)  # 原始权重（%），与 facts 对应
    coverage: float = 0.0  # 有效项目的原始权重之和（%）
    indirect: bool = False  # 仅有间接指标，需在解读中说明


@dataclass
class Grading:
    info: dict[str, Any]
    assessment: standards.Assessment
    facts: list[Fact] = field(default_factory=list)
    dimensions: list[Dimension] = field(default_factory=list)

    @property
    def available(self) -> bool:
        return bool(self.info)

    @property
    def fingerprint(self) -> str:
        return str(self.info.get("fingerprint", ""))

    def not_weak_reason(self, dimension: Dimension) -> str | None:
        """这个维度按查表结果不该列为短板的原因；可以列为短板时返回 None。

        不列为短板：没有成绩的；等级在最高两档（优秀、良好）的；得分达到最高一档起始分的
        （体重指数「正常」是 100 分，等级词不在那套等级里，靠得分判断）。
        """
        if not dimension.facts:
            return f"没有成绩（{dimension.level}）"
        scale = self.assessment.scale
        good_levels = [level for _minimum, level in scale[:2]]
        top_line = scale[0][0] if scale else None
        if dimension.level in good_levels or (
            top_line is not None and dimension.score is not None and dimension.score >= top_line
        ):
            return f"评定为「{dimension.level}」"
        return None

    @property
    def weak_candidates(self) -> list[str]:
        """按查表结果可以列为短板的维度。"""
        return [dimension.name for dimension in self.dimensions if self.not_weak_reason(dimension) is None]

    @property
    def notes(self) -> list[str]:
        """评定里需要说明的数据问题：同一指标两处数值不同、有成绩但没能评分的项目。

        必测却没有得分的项目已经列在各维度与总分的说明里，这里不重复。
        """
        missing = {item.name for item in self.assessment.missing}
        skipped = [text for text in self.assessment.skipped if text.split("：", 1)[0] not in missing]
        return [*self.assessment.notes, *skipped]


def _dimension(name: str, weights: dict[str, int], facts: list[Fact], assessment: standards.Assessment) -> Dimension:
    by_key = {fact.item.key: fact for fact in facts}
    missing_by_key = {item.key: item for item in assessment.missing}
    picked = [by_key[key] for key in weights if key in by_key]
    dimension = Dimension(
        name=name,
        facts=picked,
        missing=[
            missing_by_key.get(key) or standards.MissingItem(key, standards.ITEM_NAMES[key], "")
            for key in weights if key not in by_key
        ],
        weights=[float(weights[fact.item.key]) for fact in picked],
    )
    dimension.coverage = sum(dimension.weights)
    if not picked:
        return dimension
    weighted_sum = sum(fact.item.score * weight for fact, weight in zip(picked, dimension.weights))
    dimension.score = round(weighted_sum / dimension.coverage, 1)
    dimension.level = picked[0].item.level if len(picked) == 1 else assessment.level_of(dimension.score) or NO_DATA
    # 主测指标缺失或本学段只有替代指标时，结果只能作为间接参考。
    direct_keys = {
        "耐力": {"WSMWFPCJ", "YQMCJ", "BBMCJ"},
        "爆发力": {"LDTYCJ"},
        "力量": {"YWQZCJ", "YTXSCJ"},
    }.get(name)
    dimension.indirect = direct_keys is not None and not any(fact.item.key in direct_keys for fact in picked)
    return dimension


def build(record: dict[str, Any]) -> Grading:
    """同步执行，由 load() 放到线程里并加超时。"""
    info = store.info()
    assessment = standards.assess(record)
    facts = [Fact(id=f"S{number}", item=item) for number, item in enumerate(assessment.items, 1)]
    rules = _rules(assessment)
    return Grading(
        info=info,
        assessment=assessment,
        facts=facts,
        dimensions=[_dimension(name, rules.get(name, {}), facts, assessment) for name in DIMENSION_NAMES],
    )


def offline(record: dict[str, Any]) -> Grading:
    """没有知识库时的空评定，仅供 mock 模式离线联调页面：七项全部「数据不足」。"""
    exam = record.get("physical_exam") or {}
    fitness = record.get("fitness_test") or {}
    sex = str(exam.get("XB") or fitness.get("XB") or "").strip()[:1]
    grade, inferred = standards.grade_label(str(exam.get("SCHOOL_GRADE") or fitness.get("NJ") or ""), standards.to_int(exam.get("NL")))
    assessment = standards.Assessment(sex=sex, grade=grade or "", grade_inferred=inferred)
    assessment.height_cm, assessment.weight_kg = standards.body_size(record, assessment.notes)
    return Grading(
        info={},
        assessment=assessment,
        dimensions=[Dimension(name=name) for name in DIMENSION_NAMES],
    )


async def load(record: dict[str, Any]) -> Grading:
    """取一份档案的体质评定；知识库不可用或超时抛 KnowledgeBaseUnavailable。"""
    try:
        return await asyncio.wait_for(asyncio.to_thread(build, record), timeout=settings.kb_timeout)
    except asyncio.TimeoutError as exc:
        raise KnowledgeBaseUnavailable(f"知识库查表超时（>{settings.kb_timeout:g} 秒）") from exc
