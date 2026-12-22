"""④ 周进阶：把某一周的进阶落到具体剂量上。

只在这一周的进阶方式需要改内容时调用（延长时长、提高强度、增加剂量）；
维持与加训练日由编排直接沿用已有内容，不调模型。

动作清单四周不变，所以这里的输出是一份补丁：改哪几个条目的剂量与备注。没提到的条目
由代码原样沿用，不会被改写走样。延长时长时增加的分钟数由代码加到主体部分，模型只需
相应延长个别条目。
"""

from __future__ import annotations

import copy
import re
from typing import Any

from app.agents import materials, planner
from app.agents.designer import render_units
from app.agents.rules import (
    BLOCK_PHASES,
    HARDER,
    LONGER,
    MAX_ITEM_CHANGES,
    MAX_SETS_STEP,
    MORE,
    WEEK_PHASES,
    Check,
    internal_terms,
    item_refs,
    sets,
    text,
)
from app.agents.runtime import Agent
from app.services.kb.context import KnowledgeContext

# 周进阶要定加多少、怎么加，拿这些主题的摘录
TOPICS = ("progression", "resistance", "session")

_MAIN = BLOCK_PHASES[1]

_ROLE = """你是青少年运动处方团队里的「周进阶」，服务对象是中国中小学生（6 至 18 岁）。
团队要为一名学生制定为期 4 周、循序渐进的个性化运动处方。4 周的骨架（每周练几天、每次多长、什么强度、用哪一种进阶方式）和每次训练的动作都已经定好。你负责把某一周的进阶落到具体剂量上：动作清单不变，只调整个别条目的剂量与备注。"""

_RULES = f"""规则：
1. 本周的进阶方式已经定好，只按它来调整：
   「{LONGER}」：指定训练的时长已经加长，增加的分钟数由系统加在{_MAIN}部分。你把{_MAIN}部分个别条目的时间或次数相应延长，把加出来的时间用上。
   「{HARDER}」：时长不变。通过加快节奏、缩短间歇、提高动作要求等方式把强度提到本周给定的档位，写进 dosage 或 notes；用学生能感受到的说法，不写心率公式。
   「{MORE}」：时长与强度不变，小幅增加个别动作的组数或次数。
2. 小步调整：每次训练最多调整 {MAX_ITEM_CHANGES} 个条目，没有调整的条目不要写进 adjustments，系统会原样沿用。同一个动作的组数一周最多加 {MAX_SETS_STEP} 组；组数、次数、时间、难度每次只调其中一个。
3. 不能换动作、加动作或删动作。
4. 中小学生一律按初学者处理：不安排做到力竭的练习；12 岁以下禁止最大力量训练；遵守随附的「运动禁忌」。
5. adjustments 每条写：
   - ref：照抄条目前方括号里的代号（如 A3）。
   - dosage：调整后的完整剂量，沿用原来的写法（原来写"2 组 × 8 次"，调整后写"2 组 × 10 次"，不要丢掉组数）。不超过 60 字。
   - notes：这个条目的备注要改就写新的，不改就留空串。不超过 60 字。
6. change：一句话写清这一周相对上一周具体调整了什么（如"周一、周五的平板支撑每组延长 5 秒"）。这句话给学生和家长看：用训练主题或星期几称呼训练，不写代号。不超过 60 字。"""

_STRUCTURE = """输出结构：
{
  "change": "",
  "adjustments": [{"ref": "", "dosage": "", "notes": ""}]
}"""

AGENT = Agent(
    key="progression",
    name="周进阶",
    product="本周调整",
    system="\n\n".join([_ROLE, materials.KNOWLEDGE_RULES, materials.HEALTH_OBSERVATION_GUIDE, _RULES, materials.OUTPUT_RULES, _STRUCTURE]),
)


def scheduled_units(units: dict[str, dict[str, Any]], frame: dict[str, Any]) -> list[dict[str, Any]]:
    """这一周排了训练的单元，按 key 顺序。"""
    return [units[key] for key in sorted(set(frame["schedule"].values()))]


def lengthen(units: dict[str, dict[str, Any]], frame: dict[str, Any], previous: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """把本周加长的分钟数加到相应单元的主体部分，返回新的一份单元内容（不改原来的）。"""
    result = copy.deepcopy(units)
    for key, minutes in frame["minutes"].items():
        delta = minutes - previous["minutes"].get(key, minutes)
        if delta > 0:
            block = next(block for block in result[key]["blocks"] if block["phase"] == _MAIN)
            block["minutes"] += delta
    return result


def _limits_block(limits: list[dict[str, Any]]) -> str:
    if not limits:
        return "【运动禁忌】\n没有针对这名学生的特别限制。"
    lines = ["【运动禁忌】（针对这名学生定的，调整剂量时遵守）"]
    lines += [f"- {item['restriction']}：{item['target']}。{item['reason']}" for item in limits]
    return "\n".join(lines)


def build_prompt(
    *,
    frame: dict[str, Any],
    previous: dict[str, Any],
    units: dict[str, dict[str, Any]],
    limits: list[dict[str, Any]],
    age: int | None,
    context: KnowledgeContext,
    record: dict[str, Any] | None = None,
) -> str:
    """units 是上一周为止各单元的内容；本周加长的分钟数已经加进主体部分（lengthen）。"""
    level = frame["intensity_level"]
    level_line = (
        f"强度档位：{level}（与上一周相同）"
        if level == previous["intensity_level"]
        else f"强度档位：由「{previous['intensity_level']}」升到「{level}」"
    )
    lines = [
        f"【本周】第 {frame['week']} 周（{WEEK_PHASES[frame['week']]}期）。进阶方式：「{frame['progress']}」。{level_line}。",
        f"本周重点：{frame['focus']}",
        f"方案规划对本周调整的设想：{frame['change']}",
        "本周各次训练：",
    ]
    for unit in scheduled_units(units, frame):
        key = unit["key"]
        days = "、".join(planner.unit_days(frame, key))
        before, now = previous["minutes"][key], frame["minutes"][key]
        duration = f"{now} 分钟" if now == before else f"上一周 {before} 分钟，本周加长到 {now} 分钟，增加的 {now - before} 分钟已加在{_MAIN}部分"
        lines.append(f"- 单元 {key}「{unit['theme']}」：{days}；{duration}")
    return "\n\n".join(
        [
            "\n".join(lines),
            "【上一周各次训练的内容】（方括号里是条目代号；分钟数已是本周的）\n" + render_units(scheduled_units(units, frame)),
            _limits_block(limits),
            materials.knowledge(context, TOPICS, assessment=False),
            materials.student_line(age, context),
            materials.observation_block(record or {}),
            "请按系统指令输出本周的调整 JSON。",
        ]
    )


def check(
    payload: dict[str, Any],
    *,
    frame: dict[str, Any],
    previous: dict[str, Any],
    units: dict[str, dict[str, Any]],
) -> Check:
    problems: list[str] = []
    current = scheduled_units(units, frame)
    refs = item_refs(current)

    payload["change"] = text(payload.get("change"))
    if not payload["change"]:
        problems.append("change 要用一句话写清这一周相对上一周具体调整了什么")

    adjustments: list[dict[str, Any]] = []
    unknown: list[str] = []
    for raw in payload.get("adjustments") or []:
        if not isinstance(raw, dict):
            continue
        ref = text(raw.get("ref")).upper().strip("[]【】")
        if ref not in refs:
            unknown.append(ref or "（空）")
            continue
        if any(ref == other["ref"] for other in adjustments):
            continue
        item = refs[ref][1]
        dosage = text(raw.get("dosage")) or item["dosage"]
        notes = text(raw.get("notes"))
        if dosage == item["dosage"] and notes in ("", item["notes"]):
            continue  # 与上一周一样，不算调整
        adjustments.append({"ref": ref, "dosage": dosage, "notes": notes})
    payload["adjustments"] = adjustments

    if unknown:
        problems.append(
            f"adjustments 的 ref 要照抄本周训练内容里条目前方括号的代号，以下代号不存在：{'、'.join(unknown)}"
        )
    if not adjustments:
        problems.append(f"本周的进阶方式是「{frame['progress']}」，adjustments 至少要调整 1 个条目")

    changed: dict[str, list[str]] = {}
    for adjustment in adjustments:
        unit, item = refs[adjustment["ref"]]
        changed.setdefault(unit["key"], []).append(item["name"])
        before, after = sets(item["dosage"]), sets(adjustment["dosage"])
        if before is not None and after is None:
            problems.append(
                f"「{item['name']}」原来的剂量是「{item['dosage']}」，调整后写成了「{adjustment['dosage']}」："
                "沿用原来的写法，不要丢掉组数"
            )
        elif before is not None and after - before > MAX_SETS_STEP:
            problems.append(
                f"「{item['name']}」从 {before} 组加到了 {after} 组：同一个动作的组数一周最多加 {MAX_SETS_STEP} 组"
            )
    for unit in current:
        names = changed.get(unit["key"], [])
        if len(names) > MAX_ITEM_CHANGES:
            problems.append(
                f"「{unit['theme']}」这次训练调整了 {len(names)} 个条目（{'、'.join(names)}），"
                f"每次训练最多调整 {MAX_ITEM_CHANGES} 个，其余保持与上一周相同"
            )
        longer = frame["minutes"][unit["key"]] - previous["minutes"].get(unit["key"], frame["minutes"][unit["key"]])
        if frame["progress"] == LONGER and longer > 0 and not names:
            problems.append(f"「{unit['theme']}」这次训练加长了 {longer} 分钟，要相应延长{_MAIN}部分个别条目的时间或次数")

    words = [payload["change"]] + [adjustment[name] for adjustment in adjustments for name in ("dosage", "notes")]
    if leaked := internal_terms(words):
        problems.append(
            f"文字里出现了系统内部的叫法（{'、'.join(leaked)}）：请改用动作名称、训练主题或星期几来称呼，不要提材料来源"
        )
    return Check(problems)


def apply(units: dict[str, dict[str, Any]], payload: dict[str, Any], frame: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """把补丁落到单元内容上，返回新的一份。"""
    result = copy.deepcopy(units)
    refs = item_refs(scheduled_units(result, frame))
    for adjustment in payload["adjustments"]:
        item = refs[adjustment["ref"]][1]
        item["dosage"] = adjustment["dosage"]
        if adjustment["notes"]:
            item["notes"] = adjustment["notes"]
    return result


# ---------------------------------------------------------------------------
# 离线占位
# ---------------------------------------------------------------------------

_LAST_NUMBER_RE = re.compile(r"(\d+)(?!.*\d)")


def mock(frame: dict[str, Any], units: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """占位补丁：每次训练主体部分的第一个条目，剂量里最后一个数字加 2。"""
    adjustments = []
    for unit in scheduled_units(units, frame):
        refs = {id(item): ref for ref, (_unit, item) in item_refs([unit]).items()}
        item = next(block for block in unit["blocks"] if block["phase"] == _MAIN)["items"][0]
        bumped = _LAST_NUMBER_RE.sub(lambda match: str(int(match.group(1)) + 2), item["dosage"])
        adjustments.append({"ref": refs[id(item)], "dosage": bumped, "notes": ""})
    return {"change": f"[MOCK] 占位示例：{frame['progress']}，各次训练的第一个主体练习小幅加量", "adjustments": adjustments}
