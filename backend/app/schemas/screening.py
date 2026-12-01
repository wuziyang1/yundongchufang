"""运动前健康筛查结论：由代码按筛查答案得出，不经过模型。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ScreeningItem(BaseModel):
    """一道没有答「没有」的筛查题。"""

    model_config = ConfigDict(extra="allow")

    key: str = ""
    question: str = ""
    answer: str = ""  # 有 / 不清楚 / 未回答
    handling: str = ""


class ScreeningBlock(BaseModel):
    """筛查不通过时的返回体：结论、触发的题目与处理提示。出现即表示不生成运动处方。"""

    model_config = ConfigDict(extra="allow")

    kind: str = ""  # refer / review / supplement
    conclusion: str = ""  # 暂停运动并转介 / 需专业人员审核 / 补充信息后再生成
    message: str = ""
    items: list[ScreeningItem] = Field(default_factory=list)
    advice: list[str] = Field(default_factory=list)
    next_step: str = ""
    disclaimer: str = ""
