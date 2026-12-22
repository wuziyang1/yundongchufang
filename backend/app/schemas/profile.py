"""体质画像输出契约（档案理解能力的产物）。

单项得分、等级、学年总分来自国标查表（assessment 里的 S 条目），
身体素质评分使用项目配置权重，符合年级的北京中考赋分按国标总分测算。
模型只写解读文字：各维度的说明、综合评价的文字、优势与短板、健康关注点。
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.common import AssessmentItem, KnowledgeBaseInfo, Versions

__all__ = ["ProfileResult", "Versions"]


class BasicEvaluation(BaseModel):
    model_config = ConfigDict(extra="allow")

    grade: str = ""
    age: int | None = None
    gender: str = ""
    height_cm: float | None = None
    weight_kg: float | None = None
    bmi: float | None = None
    bmi_evaluation: str = ""  # 国标体重指数评分表的等级词：正常 / 低体重 / 超重 / 肥胖
    left_vision: str = ""
    right_vision: str = ""
    left_near_vision: str = ""
    right_near_vision: str = ""
    spine: str = ""
    bmi_ref: str = ""  # 对应的 S 条目编号


class DimensionIndicator(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str = ""
    raw: str = ""
    unit: str = ""
    level: str = ""
    score: int | None = None
    ref: str = ""  # 对应的 S 条目编号；旧版留档没有
    weight: float | None = None  # 该项目在此维度的原始权重（%）


class FitnessDimension(BaseModel):
    model_config = ConfigDict(extra="allow")

    dimension: str
    indicators: list[DimensionIndicator] = Field(default_factory=list)
    level: str = ""
    # 维度得分：按有效项目的权重归一化计算
    score: float | None = None
    coverage: float | None = None  # 有效原始权重之和（%）；旧版留档为空
    missing: list[str] = Field(default_factory=list)  # 该维度必测但没有成绩的项目
    basis: str = ""  # 模型写的解读


class Weakness(BaseModel):
    model_config = ConfigDict(extra="allow")

    rank: int | None = None
    dimension: str = ""
    reason: str = ""


class BeijingExamEstimate(BaseModel):
    score: float | None = None  # 当前国标体质成绩折算，满分10分


class ScoreItem(BaseModel):
    name: str
    score: int | None = None
    weight: float
    contribution: float | None = None
    bonus: int = 0


class OverallEvaluation(BaseModel):
    model_config = ConfigDict(extra="allow")

    level: str = ""  # 综合等级，按学年总分评定；必测项目没测全时为「数据不足」
    score: float | None = None  # 学年总分 = 标准分 + 附加分
    standard_score: float | None = None
    bonus: int = 0
    score_basis: str = ""  # 总分的算式，或不能计算的原因
    score_source: str = ""  # 权重表出处
    score_items: list[ScoreItem] = Field(default_factory=list)  # 国标总分的单项计分明细
    beijing_exam: BeijingExamEstimate | None = None  # 小学、初中参考测算，正式计分仅四、六、八年级统测
    summary: str = ""
    strengths: list[str] = Field(default_factory=list)
    weaknesses: list[Weakness] = Field(default_factory=list)


class HealthFocus(BaseModel):
    model_config = ConfigDict(extra="allow")

    item: str = ""
    type: str = ""
    impact: str = ""
    attention: str = ""


class ProfileResult(BaseModel):
    """画像接口的完整返回体。"""

    model_config = ConfigDict(extra="allow")

    student_id: str = ""
    name: str = ""
    generated_at: str = ""
    versions: Versions = Field(default_factory=Versions)
    basic: BasicEvaluation = Field(default_factory=BasicEvaluation)
    fitness_dimensions: list[FitnessDimension] = Field(default_factory=list)
    overall: OverallEvaluation = Field(default_factory=OverallEvaluation)
    health_focus: list[HealthFocus] = Field(default_factory=list)
    # 以下由代码填写：国标查表结果与所用知识库
    assessment: list[AssessmentItem] = Field(default_factory=list)
    assessment_notes: list[str] = Field(default_factory=list)  # 数据问题：缺测、同一指标两处数值不同
    knowledge_base: KnowledgeBaseInfo = Field(default_factory=KnowledgeBaseInfo)
    disclaimer: str = ""
