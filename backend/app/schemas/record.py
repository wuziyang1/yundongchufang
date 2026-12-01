"""健康档案输入契约。

physical_exam / fitness_test 沿用体检结果表与体质结果表的原字段名与字符串格式，
字段全部可选且允许空串，以容纳真实系统中的缺考、免测与缺采情况。
health_screening / goals_and_activity / training_environment 由学生与家长在录入表单里填写；
其中 health_screening 决定是否生成处方（见 app/services/screening.py）。
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class PhysicalExam(BaseModel):
    """体检结果表。"""

    model_config = ConfigDict(extra="allow")

    YEARSTART: str = ""
    YEAREND: str = ""
    XB: str = ""
    NL: str = ""
    SG: str = ""
    TZ: str = ""
    FHL: str = ""
    ZYSL: str = ""
    YYSL: str = ""
    ZYJSL: str = ""
    YYJSL: str = ""
    JSLPJ: str = ""
    JZ: str = ""
    UP_TIME: str = ""
    SCHOOL_GRADE: str = ""
    TOWN_ID: str = ""


class FitnessTest(BaseModel):
    """体质结果表。"""

    model_config = ConfigDict(extra="allow")

    YEARSTART: str = ""
    YEAREND: str = ""
    NJ: str = ""
    XB: str = ""
    SGCJ: str = ""
    TZCJ: str = ""
    FHLCJ: str = ""
    WSMCJ: str = ""
    LDTYCJ: str = ""
    ZWTQQCJ: str = ""
    WSMWFPCJ: str = ""
    YFZTSCJ: str = ""
    BBMCJ: str = ""
    YWQZCJ: str = ""
    YQMCJ: str = ""
    YTXSCJ: str = ""


class HealthScreening(BaseModel):
    """运动前健康筛查六项的答案，取值「没有」「有」「不清楚」；空串表示没有回答。"""

    model_config = ConfigDict(extra="allow")

    acute_warning: str = ""
    exercise_cardiac_symptoms: str = ""
    family_cardiac_history: str = ""
    medical_restrictions: str = ""
    injury_pain_concussion: str = ""
    current_illness: str = ""


class GoalsAndActivity(BaseModel):
    """训练目标与已有运动。"""

    model_config = ConfigDict(extra="allow")

    goals: list[str] = Field(default_factory=list)
    pe_classes_per_week: str = ""
    extracurricular: str = ""
    strength_experience: str = ""
    likes: str = ""


class TrainingEnvironment(BaseModel):
    """训练环境与时间。"""

    model_config = ConfigDict(extra="allow")

    scenes: list[str] = Field(default_factory=list)
    space: str = ""
    equipment: list[str] = Field(default_factory=list)
    supervision: str = ""
    weeks: str = ""
    available_time: str = ""


class HealthRecord(BaseModel):
    """完整健康档案。"""

    model_config = ConfigDict(extra="allow")

    student_id: str = ""
    name: str = ""
    school: str = ""
    physical_exam: PhysicalExam = Field(default_factory=PhysicalExam)
    fitness_test: FitnessTest = Field(default_factory=FitnessTest)
    health_screening: HealthScreening = Field(default_factory=HealthScreening)
    goals_and_activity: GoalsAndActivity = Field(default_factory=GoalsAndActivity)
    training_environment: TrainingEnvironment = Field(default_factory=TrainingEnvironment)

    def to_prompt_dict(self) -> dict[str, Any]:
        """送入模型的档案视图，去掉姓名与学校以减少无关个人信息。"""
        data = self.model_dump()
        data.pop("name", None)
        data.pop("school", None)
        # 兼容旧档案：extra="allow" 会把历史数据中的处方需求残留键带出来
        data.pop("prescription_request", None)
        return data
