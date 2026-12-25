"""每轮从报告服务重新读取，个人资料不写入公共知识库。"""

import hashlib
import json
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.qa import safety
from app.qa.tools import Arguments
from app.services.kb.context import school_stage
from app.services.kb.standards import grade_label, to_int


class Message(BaseModel):
    role: Literal["assistant", "user"]
    content: str = Field(max_length=1500)


QuickAction = Literal["indicator_score", "indicator_impact", "personal_advice", "profile_summary",
                      "prescription_summary", "week_plan", "week_reason", "day_plan", "day_duration",
                      "exercise_detail", "exercise_safety"]


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=500)
    revision: str = Field(min_length=1, max_length=64)
    history: list[Message] = Field(default_factory=list, max_length=6)
    focus: Arguments = Field(default_factory=Arguments)
    quick_action: QuickAction | None = None


@dataclass
class Snapshot:
    student: dict
    view: dict

    @property
    def revision(self) -> str:
        # 两份报告分别覆盖保存，合并时间不足以识别某一份被替换的情况。
        content = json.dumps([self.student, self.view], sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(content.encode()).hexdigest()

    def masked(self, text: str) -> str:
        for key in ("name", "school", "student_id"):
            value = self.student.get(key)
            if value and len(value) >= 2:
                text = text.replace(value, "[已隐藏]")
        return safety.mask_pii(text).text

    @property
    def profile(self) -> dict:
        return self.view.get("profile") or {}

    @property
    def rx(self) -> dict:
        return self.view.get("prescription") or {}

    @property
    def school(self) -> str | None:
        basic = self.profile.get("basic", {})
        exam = self.student.get("physical_exam") or {}
        grade = basic.get("grade") or exam.get("SCHOOL_GRADE") or (self.student.get("fitness_test") or {}).get("NJ")
        age = to_int(basic.get("age") or exam.get("NL"))
        return school_stage(grade_label(grade, age)[0] or "", age)

    @property
    def stage(self) -> str:
        return {"初中": "junior", "高中": "senior"}.get(self.school, "primary")

    def summary(self, focus: Arguments) -> dict:
        dims = self.profile.get("fitness_dimensions", [])
        names = [item.get("name") for item in self.profile.get("assessment", [])]
        related = ""
        for dim in dims:
            items = [i.get("name") for i in dim.get("indicators", [])]
            names.extend([dim.get("dimension"), *items])
            if focus.indicator and focus.indicator in [dim.get("dimension"), *items] and not related:
                related = dim["dimension"]
        goals = (self.student.get("goals_and_activity") or {}).get("goals", [])
        basic = self.profile.get("basic", {})
        exam = self.student.get("physical_exam") or {}
        return {
            "有画像": bool(self.profile), "有处方": bool(self.rx),
            "年龄": basic.get("age") or to_int(exam.get("NL")),
            "性别": basic.get("gender") or exam.get("XB"),
            "学段": self.school, "目标": self.rx.get("goals") or goals,
            "指标": list(dict.fromkeys(filter(None, names))),
            "相关维度": related,
            "页面焦点": focus.model_dump(exclude_defaults=True),
            "筛查": (self.view.get("screening") or {}).get("kind", "通过"),
        }
