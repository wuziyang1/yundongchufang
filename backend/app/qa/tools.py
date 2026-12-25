"""单次请求只读一份经筛查的快照。工具参数中没有用户标识。"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.services.health_observations import OBSERVATION_FIELDS


VISION_FIELDS = OBSERVATION_FIELDS[:4]
VISION_GROUPS = {
    "视力": VISION_FIELDS[:2], "远视力": VISION_FIELDS[:2],
    "近视力": VISION_FIELDS[2:], "视力和近视力": VISION_FIELDS,
    **{label: ((field, raw, label),) for field, raw, label in VISION_FIELDS},
}


def vision_indicator(label: str) -> str | None:
    """把单双眼和远近视力的常用说法映射到报告字段。"""
    if label in VISION_GROUPS:
        return label
    match = re.fullmatch(
        r"(?:(左眼[和与及、]右眼|右眼[和与及、]左眼|左眼|右眼|左右(?:两)?眼|双眼|两(?:只)?眼)的?)?"
        r"(视力|远视力|远距离视力|近视力|近距离视力|近视视力)", label,
    )
    if not match:
        return None
    side, distance = match.groups()
    near = distance.startswith("近")
    if side in ("左眼", "右眼"):
        return f"{side}{'近' if near else ''}视力"
    return "近视力" if near else "视力"


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)
    indicator: str = Field(default="", max_length=60)
    week: int | None = Field(default=None, ge=1, le=4)
    day: str = Field(default="", pattern=r"^(周[一二三四五六日])?$")
    target: str = Field(default="", max_length=40)
    exercise: str = Field(default="", max_length=80)
    report: Literal["profile", "prescription"] | None = None
    ref: str = Field(default="", pattern=r"^([ES][0-9]{1,5})?$")


ALLOWED = {
    "get_profile_detail": {"indicator"},
    "get_prescription_summary": set(),
    "get_training_plan": {"week", "day", "target"},
    "get_exercise_detail": {"week", "day", "exercise"},
    "get_evidence": {"report", "ref"},
}


class Call(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    arguments: Arguments = Field(default_factory=Arguments)

    @model_validator(mode="after")
    def validate_call(self):
        args = self.arguments
        if self.name not in ALLOWED or args.model_fields_set - ALLOWED[self.name]:
            raise ValueError("工具或参数不在白名单")
        if self.name == "get_evidence" and not (args.report and args.ref):
            raise ValueError("请指定报告和依据编号")
        if self.name == "get_exercise_detail" and not args.exercise:
            raise ValueError("请指定动作")
        return self


class Source(BaseModel):
    kind: Literal["profile", "prescription", "knowledge"]
    label: str
    text: str
    week: int | None = None
    day: str = ""
    indicator: str = ""


class Clarify(Exception):
    """用户可以通过补充信息解决的问题。"""


def _score(item: dict) -> str:
    score = item.get("score")
    value = f"{score} 分" if score is not None else "暂无得分"
    return f"{item.get('name', '')} {item.get('raw', '')}{item.get('unit', '')}，{value} {item.get('level', '')}".strip()


def get_profile_detail(profile: dict, args: Arguments, exam: dict | None = None) -> list[Source]:
    key = args.indicator
    key = vision_indicator(key) or key
    if key in VISION_GROUPS:
        basic = profile.get("basic") or {}
        exam = exam or {}
        lines = []
        for field, raw, label in VISION_GROUPS[key]:
            value = basic.get(field)
            if value is None:
                value = exam.get(raw)
            text = "" if value is None else str(value).strip()
            lines.append(f"{label} {text or '未提供'}")
        if key == "视力和近视力" or "近视力" in key:
            lines.append("近视力是看近处的视力记录。近视度数需要另行验光测量。")
        return [Source(kind="profile", label="画像 · " + key, text="\n".join(lines))]
    overall = profile.get("overall", {})
    if not key or key in ("综合", "总分", "整体", "短板", "优势"):
        strengths = "、".join(overall.get("strengths", []))
        weak = "、".join(x["dimension"] for x in overall.get("weaknesses", []) if x.get("dimension"))
        lines = [overall.get("summary"), overall.get("score_basis"),
                 strengths and f"优势：{strengths}", weak and f"关注方向：{weak}"]
        return [Source(kind="profile", label="画像 · 综合评价", text="\n".join(filter(None, lines)))]
    for item in profile.get("assessment", []):
        if key in (item.get("name"), item.get("key"), item.get("id")):
            lines = [_score(item), item.get("basis"), item.get("source")]
            return [Source(kind="profile", label="画像 · " + item["name"], indicator=item["name"],
                           text="\n".join(filter(None, lines)))]
    for dim in profile.get("fitness_dimensions", []):
        indicators = dim.get("indicators", [])
        if key != dim.get("dimension") and not any(x.get("name") == key for x in indicators):
            continue
        lines = [dim["dimension"] + " · " + dim.get("level", "")]
        if dim.get("score") is not None:
            lines.append(f"维度得分 {dim['score']} 分")
        for item in indicators:
            weight = item.get("weight")
            lines.append(_score(item) + (f"（权重 {weight}%）" if weight is not None else ""))
        if dim.get("missing"):
            lines.append("缺测：" + "、".join(dim["missing"]))
        if dim.get("basis"):
            lines.append(dim["basis"])
        return [Source(kind="profile", label="画像 · " + key, indicator=key, text="\n".join(lines))]
    return []


def get_prescription_summary(rx: dict) -> list[Source]:
    lines = ["训练目标：" + "、".join(rx["goals"])] if rx.get("goals") else []
    for key, title in (("frequency", "频率"), ("intensity", "强度"), ("time", "时间"),
                       ("type", "类型"), ("volume", "总量"), ("progression", "进阶")):
        item = rx.get("fitt_vp", {}).get(key, {})
        if item.get("value"):
            lines.append(f"{title}：{item['value']} {item.get('detail', '')}")
    return [Source(kind="prescription", label="处方 · 训练目标与安排", text="\n".join(lines))]


def _item_text(item: dict) -> str:
    if item.get("verified") is False:
        return item["name"] + "（待专业人员核实，暂不执行）"
    risk = item.get("risk") or {}
    return " · ".join(filter(None, [item.get("name"), item.get("dosage"), item.get("notes"),
                                   risk.get("reason"), risk.get("action")]))


def _days(rx: dict, args: Arguments):
    for week in rx.get("weekly_plan", []):
        if args.week and args.week != week.get("week"):
            continue
        for day in week.get("days", []):
            if not args.day or day.get("day") == args.day:
                yield week, day


def get_training_plan(rx: dict, args: Arguments) -> list[Source]:
    if not args.week and (args.day or not args.target):
        raise Clarify("想看第几周的安排？可以选择第 1 至第 4 周。")
    result = []
    for week, day in _days(rx, args):
        number, weekday = week["week"], day["day"]
        blocks = day.get("blocks", [])
        names = [i["name"] for b in blocks for i in b.get("items", [])]
        if args.target and args.target not in " ".join([day.get("theme", ""), *names]):
            continue
        label = f"第 {number} 周{weekday}"
        if not day.get("is_training_day", True):
            lines = [label + "为休息日。"]
        else:
            minutes = day.get("total_minutes")
            lines = [label + (f"共 {minutes} 分钟" if minutes is not None else "时长未记录"), day.get("theme")]
            for block in blocks:
                duration = f" {block['minutes']} 分钟" if block.get("minutes") is not None else ""
                items = block.get("items", [])
                content = "、".join(_item_text(i) if args.day else i["name"] for i in items)
                lines.append(f"{block.get('phase', '')}{duration}：{content}")
            if any(i.get("verified") is False for b in blocks for i in b.get("items", [])):
                lines.append("含待核实动作，执行前需专业人员确认。")
        result.append(Source(kind="prescription", label="处方 · " + label, week=number, day=weekday,
                             text="\n".join(filter(None, lines))))
    if args.week and not args.day and result:
        week = next(w for w in rx["weekly_plan"] if w["week"] == args.week)
        notes = [week.get(key) for key in ("focus", "change", "condition", "rationale")]
        result.insert(0, Source(kind="prescription", label=f"处方 · 第 {args.week} 周说明",
                                week=args.week, text="\n".join(filter(None, notes))))
    return result[:8]


def get_exercise_detail(rx: dict, args: Arguments) -> list[Source]:
    matches = [(w, d, i) for w, d in _days(rx, args) for b in d.get("blocks", [])
               for i in b.get("items", []) if args.exercise in (i.get("name"), i.get("exercise_id"))]
    if not matches:
        return []
    if len(matches) > 1:
        raise Clarify("这个动作在计划中出现了多次，请从对应日期的动作卡片提问。")
    week, day, item = matches[0]
    lines = [_item_text(item)]
    if item.get("verified", True) and item.get("exercise_id"):
        for detail in rx.get("exercise_details", []):
            if detail.get("id") == item["exercise_id"]:
                for k in ("purpose", "start", "steps", "tips", "safety", "source"):
                    val = detail.get(k)
                    if isinstance(val, list):
                        lines.append("；".join(str(x) for x in val if x))
                    elif val:
                        lines.append(str(val))
                break
    return [Source(kind="prescription", week=week["week"], day=day["day"],
                   label=f"处方 · 第 {week['week']} 周{day['day']} · {item['name']}",
                   text="\n".join(filter(None, lines)))]


def get_evidence(report: dict, args: Arguments) -> list[Source]:
    for row in report.get("assessment", []) + report.get("evidence", []):
        if row.get("id") == args.ref:
            title = "画像" if args.report == "profile" else "处方"
            lines = [row.get("source"), row.get("basis"), row.get("content")]
            return [Source(kind=args.report, label=f"{title} · {args.ref}", text="\n".join(filter(None, lines)))]
    return []


def execute(view: dict, call: Call, *, exam: dict | None = None) -> list[Source]:
    args = call.arguments
    kind = "profile" if call.name == "get_profile_detail" else "prescription"
    if call.name == "get_evidence":
        kind = args.report
    report = view.get(kind)
    if not report:
        raise Clarify("当前没有可用的" + ("画像" if kind == "profile" else "运动处方") + "。")
    if call.name == "get_evidence":
        result = get_evidence(report, args)
    elif call.name == "get_profile_detail":
        result = get_profile_detail(report, args, exam)
    elif call.name == "get_prescription_summary":
        result = get_prescription_summary(report)
    elif call.name == "get_training_plan":
        result = get_training_plan(report, args)
    else:
        result = get_exercise_detail(report, args)
    return [s for s in result if s.text]
