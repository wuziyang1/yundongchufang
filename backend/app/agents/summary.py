"""⑤ 处方总述：把定稿的 4 周安排概括成 FITT-VP 六项，并给出强度监测方法。

放在最后一步：它拿到的是代码从定稿的周计划里算出来的事实表（每周几天、每次多长、
一周合计多少分钟、什么强度），所以不会与周计划对不上。其中运动频率、运动时间、
周运动总量三项的取值是纯事实，直接由代码按事实表写好，模型只补说明与依据。
"""

from __future__ import annotations

from typing import Any

from app.agents import materials
from app.agents.rules import FITT_LABELS, WEEK_PHASES, Check, internal_terms, keep_valid_ids, sort_ids, text, to_int, unit_minutes
from app.agents.runtime import Agent
from app.services.kb.context import KnowledgeContext

# 处方总述要给频率、强度、时间、类型、总量、进阶各找依据，并定心率区间与主观用力等级
TOPICS = ("volume", "intensity", "load", "types", "resistance", "progression", "session", "activity_intensity")

# 取值由代码按事实表写好的三项
FACT_KEYS = ("frequency", "time", "volume")
_MODEL_KEYS = tuple(key for key in FITT_LABELS if key not in FACT_KEYS)

_ROLE = """你是青少年运动处方团队里的「处方总述」，服务对象是中国中小学生（6 至 18 岁）。
团队为一名学生制定的 4 周训练安排已经定稿。你负责最后一步：依据随附的摘录，把整个 4 周周期概括成 FITT-VP 六项，并给出运动中的强度监测方法。"""

_RULES = """规则：
1. fitt_vp 概括整个 4 周周期，内容必须与「4 周安排」里的事实一致，不得另行编排。
   - frequency 运动频率、time 运动时间、volume 周运动总量：取值已由系统按 4 周安排写好（见随附材料），你只写 detail 与 evidence_ids，detail 里不要出现与取值矛盾的数字。
   - intensity 运动强度、type 运动类型、progression 运动进阶：value 与 detail 都由你写。
   - 六项每项都要有 evidence_ids，且至少包含一个 E 条目。
   - value 不超过 30 字，detail 不超过 60 字。
2. 运动强度上限全程遵守：中小学生一律按初学者处理，心率不超过最大心率的 70%、RPE 不超过 6（0-10 级量表）。资料推荐的强度高于此上限时，以此上限为准，并在 intensity 的 detail 里写明强度按初学者的上限执行。
3. target_hr_zone 是整个周期的目标心率区间（次/分，整数），上限即强度上限。算法以摘录给出的最大心率估算方法为准，并在 formula_note 写明所用算法；摘录没有给出算法时，注明这是估算值。
4. rpe_range 只写区间（如"4-6"），rpe_scale 写明所用量表（"0-10 级"或"6-20 级"）；采用摘录中的量表时在 intensity_control 的 evidence_ids 写上该摘录编号。
5. talk_test：用说话的难易描述合适的强度，不超过 40 字。stop_signals：出现哪些情况要立即停止运动，3 至 5 条，每条不超过 12 字。"""

_STRUCTURE = """输出结构：
{
  "fitt_vp": {
    "frequency": {"detail": "", "evidence_ids": []},
    "intensity": {"value": "", "detail": "", "evidence_ids": []},
    "time": {"detail": "", "evidence_ids": []},
    "type": {"value": "", "detail": "", "evidence_ids": []},
    "volume": {"detail": "", "evidence_ids": []},
    "progression": {"value": "", "detail": "", "evidence_ids": []}
  },
  "intensity_control": {
    "target_hr_zone": {"lower": 0, "upper": 0, "formula_note": ""},
    "rpe_range": "", "rpe_scale": "", "talk_test": "", "stop_signals": [], "evidence_ids": []
  }
}"""

AGENT = Agent(
    key="summary",
    name="处方总述",
    product="处方总述",
    system="\n\n".join([_ROLE, materials.KNOWLEDGE_RULES, materials.HEALTH_OBSERVATION_GUIDE, _RULES, materials.OUTPUT_RULES, _STRUCTURE]),
)


# ---------------------------------------------------------------------------
# 4 周事实表：全部由代码从定稿的周计划算出
# ---------------------------------------------------------------------------


def _staged(prefix: str, values: list[str], unit: str) -> str:
    """["3", "3", "4", "4"] → "每周 3 天，第 3 周起 4 天"。"""
    parts = [f"{prefix} {values[0]} {unit}"]
    for index in range(1, len(values)):
        if values[index] != values[index - 1]:
            parts.append(f"第 {index + 1} 周起 {values[index]} {unit}")
    return "，".join(parts)


def _span(values: list[int]) -> str:
    return f"{min(values)}" if min(values) == max(values) else f"{min(values)}–{max(values)}"


def fact_values(week_frames: list[dict[str, Any]], week_units: list[dict[str, dict[str, Any]]]) -> dict[str, str]:
    """运动频率、运动时间、周运动总量三项的取值。"""
    days, sessions, totals = [], [], []
    for frame, units in zip(week_frames, week_units):
        minutes = [unit_minutes(units[key]) for key in frame["schedule"].values()]
        days.append(str(len(minutes)))
        sessions.append(_span(minutes))
        totals.append(str(sum(minutes)))
    return {
        "frequency": _staged("每周", days, "天"),
        "time": _staged("单次", sessions, "分钟"),
        "volume": _staged("每周", totals, "分钟"),
    }


def _facts_block(
    week_frames: list[dict[str, Any]], week_units: list[dict[str, dict[str, Any]]], values: dict[str, str]
) -> str:
    lines = ["【4 周安排】（已经定稿，fitt_vp 必须与它一致）"]
    for frame, units in zip(week_frames, week_units):
        sessions = "、".join(
            f"{day} {units[key]['theme']} {unit_minutes(units[key])} 分钟" for day, key in frame["schedule"].items()
        )
        total = sum(unit_minutes(units[key]) for key in frame["schedule"].values())
        lines.append(
            f"第 {frame['week']} 周（{WEEK_PHASES[frame['week']]}｜{frame['progress']}｜{frame['intensity_level']}："
            f"{frame['intensity_note']}）：{len(frame['schedule'])} 个训练日——{sessions}；本周合计 {total} 分钟。"
            f"调整：{frame['change']}"
        )
    lines.append("")
    lines.append("各次训练的内容（最后一周的剂量）：")
    for unit in week_units[-1].values():
        parts = "；".join(
            f"{block['phase']} " + "、".join(f"{item['name']}（{item['dosage']}）" for item in block["items"])
            for block in unit["blocks"]
        )
        lines.append(f"- {unit['theme']}：{parts}")
    lines.append("")
    lines.append(
        "系统已按上表写好的三项取值："
        + "；".join(f"{FITT_LABELS[key]}「{values[key]}」" for key in FACT_KEYS)
        + "。"
    )
    return "\n".join(lines)


def build_prompt(
    *,
    week_frames: list[dict[str, Any]],
    week_units: list[dict[str, dict[str, Any]]],
    values: dict[str, str],
    age: int | None,
    context: KnowledgeContext,
    record: dict[str, Any] | None = None,
) -> str:
    return "\n\n".join(
        [
            _facts_block(week_frames, week_units, values),
            materials.knowledge(context, TOPICS, assessment=False),
            materials.student_line(age, context),
            materials.observation_block(record or {}),
            "请按系统指令输出 FITT-VP 与强度监测 JSON。",
        ]
    )


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------


def check(payload: dict[str, Any], *, values: dict[str, str], valid_ids: set[str]) -> Check:
    fitt = payload.get("fitt_vp")
    control = payload.get("intensity_control")
    if not isinstance(fitt, dict) or not isinstance(control, dict):
        return Check(["输出必须包含 fitt_vp 与 intensity_control 两个对象"], fatal=True)

    problems: list[str] = []
    unknown: list[str] = []
    uncited: list[str] = []
    empty: list[str] = []
    for key, label in FITT_LABELS.items():
        raw = fitt.get(key) if isinstance(fitt.get(key), dict) else {}
        item = {
            "value": values[key] if key in FACT_KEYS else text(raw.get("value")),
            "detail": text(raw.get("detail")),
            "evidence_ids": raw.get("evidence_ids"),
        }
        unknown += keep_valid_ids(item, valid_ids)
        if valid_ids and not any(token.startswith("E") for token in item["evidence_ids"]):
            uncited.append(label)
        if not item["value"] or not item["detail"]:
            empty.append(label)
        fitt[key] = item
    if empty:
        problems.append(f"fitt_vp 的以下各项内容不完整（{'、'.join(_MODEL_KEYS)} 要写 value，六项都要写 detail）：{'、'.join(empty)}")
    if uncited:
        problems.append(f"fitt_vp 的以下各项没有引用摘录（evidence_ids 至少写一个交给你的 E 条目）：{'、'.join(uncited)}")

    zone = control.get("target_hr_zone") if isinstance(control.get("target_hr_zone"), dict) else {}
    lower, upper = to_int(zone.get("lower")), to_int(zone.get("upper"))
    control["target_hr_zone"] = {"lower": lower, "upper": upper, "formula_note": text(zone.get("formula_note"))}
    if lower is None or upper is None or not 0 < lower < upper:
        problems.append(f"target_hr_zone 的 lower、upper 应是整数心率（次/分）且 lower 小于 upper（当前是 {lower!r}、{upper!r}）")
    for name in ("rpe_range", "rpe_scale", "talk_test"):
        control[name] = text(control.get(name))
    missing = [name for name in ("rpe_range", "rpe_scale", "talk_test") if not control[name]]
    signals = control.get("stop_signals")
    control["stop_signals"] = [signal for item in (signals if isinstance(signals, list) else []) if (signal := text(item))]
    if not control["stop_signals"]:
        missing.append("stop_signals")
    if missing:
        problems.append(f"intensity_control 缺少 {'、'.join(missing)}")
    unknown += keep_valid_ids(control, valid_ids)

    if unknown:
        problems.append(f"evidence_ids 引用了没有交给你的编号：{'、'.join(sort_ids(unknown))}")
    words = [fitt[key][name] for key in _MODEL_KEYS for name in ("value", "detail")]
    words += [fitt[key]["detail"] for key in FACT_KEYS]
    words += [control["talk_test"], control["target_hr_zone"]["formula_note"], *control["stop_signals"]]
    if leaked := internal_terms(words):
        problems.append(f"文字里出现了系统内部的叫法（{'、'.join(leaked)}）：这些文字是给学生和家长看的，请换一种说法")
    return Check(problems)


def mock(context: KnowledgeContext) -> dict[str, Any]:
    tag = "[MOCK]"

    def cite(*keys: str) -> list[str]:
        return materials.first_ids(context, TOPICS, *keys)

    return {
        "fitt_vp": {
            "frequency": {"detail": f"{tag} 训练日之间隔开，留足恢复", "evidence_ids": cite("volume", "resistance")},
            "intensity": {"value": "低强度为主", "detail": f"{tag} 以谈话测试辅助控制", "evidence_ids": cite("intensity")},
            "time": {"detail": f"{tag} 含热身与放松", "evidence_ids": cite("session")},
            "type": {"value": "力量、有氧与柔韧结合", "detail": f"{tag} 离线占位", "evidence_ids": cite("types")},
            "volume": {"detail": f"{tag} 离线占位", "evidence_ids": cite("volume")},
            "progression": {"value": "每周最多提高一项", "detail": f"{tag} 先加剂量，再加时长", "evidence_ids": cite("progression")},
        },
        "intensity_control": {
            "target_hr_zone": {"lower": 120, "upper": 140, "formula_note": f"{tag} 离线占位估算"},
            "rpe_range": "4-6",
            "rpe_scale": "0-10 级",
            "talk_test": f"{tag} 能说完整句子但不能唱歌",
            "stop_signals": ["胸闷胸痛", "呼吸困难", "头晕", "关节锐痛"],
            "evidence_ids": cite("intensity"),
        },
    }
