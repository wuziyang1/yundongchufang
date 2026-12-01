"""③ 安全审核：独立核对课次设计选出的动作是否适合这名学生，并写出各个动作的风险提示与运动禁忌。

选动作的 agent 只看到每个动作一行摘要；这里把被选中动作的完整说明（起始姿势、练习步骤、
指导提示、安全事项）拿出来，对照学生的情况逐条看。必须修改的条目列进 issues 打回课次设计，
由编排决定打回几轮（见 prescription_service）。

风险提示写在动作名下（item_risks）：只有这名学生做起来确实有风险的动作才写，由 attach_risks
挂到条目的 risk 上，页面在这个动作的卡片里展示；没有风险的动作没有这一项。
"""

from __future__ import annotations

from typing import Any

from app.agents import materials, planner
from app.agents.designer import cautions_block, render_units
from app.agents.rules import (
    BLOCK_PHASES,
    RISK_LEVELS,
    START_MAX_SETS,
    Check,
    internal_terms,
    item_refs,
    keep_valid_ids,
    restriction,
    sort_ids,
    text,
)
from app.agents.runtime import Agent
from app.services.kb.context import KnowledgeContext

# 安全审核要判断动作的风险与防护，拿这些主题的摘录
TOPICS = ("safety", "environment", "health", "weight", "resistance")

_DETAIL_SECTIONS = (
    ("purpose", "练习功能"),
    ("start", "起始姿势"),
    ("steps", "练习步骤"),
    ("tips", "指导提示"),
    ("safety", "安全事项"),
)

_ROLE = """你是青少年运动处方团队里的「安全审核」，服务对象是中国中小学生（6 至 18 岁）。
团队要为一名学生制定为期 4 周、循序渐进的个性化运动处方。「课次设计」已经为每个训练单元选好了动作和起步剂量，这套动作会连续练 4 周。你负责第三步：独立审核这些内容是否适合这名学生，然后写出各个动作的风险提示与这份处方的运动禁忌。选动作的同事只看过每个动作的一行摘要，你看得到完整说明（起始姿势、练习步骤、指导提示、安全事项），所以要逐条认真看。"""

_RULES = f"""审核时逐个条目对照：
- 学生的情况：体重指数评定（超重、肥胖、低体重）、脊柱筛查、视力、年龄、力量训练经历，以及档案里填写的锻炼场景、活动空间、可用器材与陪同人；
- 「需要避开的内容」；
- 起步要求：以自重、轻阻力、低复杂度的动作为主，任何条目不超过 {START_MAX_SETS} 组；不安排冲刺、高强度间歇、做到力竭的练习和连续大冲击跳跃；12 岁以下禁止最大力量训练；强度不超过该单元起步那一周的强度档位；
- 可行性：按动作说明，一个人在学生的场地里能不能做、需不需要学生没有的器械。

你要写的内容：

1. issues：只列必须修改的条目——动作、剂量或备注确实与学生情况或上述要求冲突、照做有安全隐患或做不了的。可以接受的安排不要列，没有就给空数组；不要为了显得严格而挑剔。issues 会交回「课次设计」修改，所以处方里任何你认为写得不妥的地方都放在这里，不要写进 item_risks。
   - ref：照抄条目前方括号里的代号（如 A3）。
   - problem：冲突在哪，不超过 60 字。
   - suggestion：修改方向（换成哪一类动作，或怎样调整剂量），不超过 60 字。
   problem 与 suggestion 里用动作名称称呼，不写代号。

2. item_risks：这名学生做某个动作（或活动）时要特别留意的风险，写在这个动作自己名下。学生和家长点开这个动作时会看到它；没有列出的动作不显示任何风险。
   - 只列确实有风险的条目。把这名学生的情况（年龄、体重指数评定、脊柱筛查、视力、力量训练经历、锻炼场景、陪同人）和这个动作的特点（完整说明里的安全事项、落地冲击、对关节与腰背的负荷、对场地与环境的要求）放在一起看：可以照常安排，但做法不对或条件不合适时这名学生可能受伤或不适的，才列。
   - 没有特别风险的条目不要列，全都没有就给空数组。每个动作都挂一条提醒，真正要紧的那几条反而没人看，所以不要为了显得周全而凑数；对哪个动作都成立的话（充分热身、穿运动鞋、不适就停）页面上另有通用提示，不要写在这里。
   - 每个条目至多一条；已经列进 issues 的条目不用再列。同一种风险涉及好几个条目时，在各自名下分别写。
   - ref：照抄条目前方括号里的代号。
   - level：只能是{'、'.join(RISK_LEVELS)}之一。
   - reason：这名学生做这个动作风险在哪，不超过 60 字。
   - action：怎么做能避免，不超过 60 字。有摘录依据的在 evidence_ids 写上编号，没有的留空数组。
   这是给学生和家长的提醒，不要在里面评价处方本身写得好不好；reason 与 action 里用动作名称称呼，不写代号。

3. forbidden_or_limited：这名学生应当禁止或限制的动作类别，在「需要避开的内容」的基础上定稿（可以保留、合并或补充）。restriction 只能是"禁止"或"限制"两个词之一，不得附加任何其他文字；替代方案、生效期限等说明一律写进 reason（不超过 60 字）。"""

_STRUCTURE = """输出结构：
{
  "issues": [{"ref": "", "problem": "", "suggestion": ""}],
  "item_risks": [{"ref": "", "level": "", "reason": "", "action": "", "evidence_ids": []}],
  "forbidden_or_limited": [{"target": "", "restriction": "", "reason": "", "evidence_ids": []}]
}"""

AGENT = Agent(
    key="reviewer",
    name="安全审核",
    product="审核意见",
    system="\n\n".join(
        [_ROLE, materials.KNOWLEDGE_RULES, materials.RECORD_GUIDE, _RULES, materials.OUTPUT_RULES, _STRUCTURE]
    ),
)


def _details_block(units: list[dict[str, Any]], context: KnowledgeContext) -> str:
    """被选中的目录动作的完整说明（取自训练手册的动作条目）。"""
    codes = dict.fromkeys(
        item["exercise_id"] for unit in units for block in unit["blocks"] for item in block["items"] if item["exercise_id"]
    )
    catalog = context.candidate_index
    lines = ["【动作说明】（被选中的目录动作在训练手册里的完整说明；没有编号的是常规活动，没有手册说明）"]
    for code in codes:
        if code not in catalog:
            continue
        detail = catalog[code].detail()
        equipment = "、".join(detail["equipment"]) or "无"
        lines.append(f"[{code}] {detail['name']}｜{detail['category']}类｜器材 {equipment}")
        for key, label in _DETAIL_SECTIONS:
            if detail[key]:
                lines.append(f"  {label}：{detail[key]}")
    if len(lines) == 1:
        lines.append("本次没有选用目录动作。")
    return "\n".join(lines)


def _arrangement_block(units: list[dict[str, Any]], week_frames: list[dict[str, Any]]) -> str:
    first = planner.first_frames(week_frames)
    lines = ["【训练安排】"]
    for unit in units:
        frame = first[unit["key"]]
        days = "、".join(planner.unit_days(frame, unit["key"]))
        lines.append(
            f"- 单元 {unit['key']}「{unit['theme']}」：从第 {frame['week']} 周开始练（{days}），"
            f"起步那一周的强度是「{frame['intensity_level']}」"
        )
    pace = "；".join(
        f"第 {frame['week']} 周 {len(frame['schedule'])} 个训练日、{frame['intensity_level']}（{frame['progress']}）"
        for frame in week_frames
    )
    lines.append(f"4 周的节奏：{pace}。")
    return "\n".join(lines)


def build_prompt(
    *,
    units: list[dict[str, Any]],
    week_frames: list[dict[str, Any]],
    cautions: list[dict[str, Any]],
    record: dict[str, Any],
    age: int | None,
    context: KnowledgeContext,
    revised: list[str] | None = None,
) -> str:
    """revised：复审时，上一轮指出、已交课次设计修改的问题。"""
    blocks = ["【待审核的训练内容】（方括号里是条目代号）\n" + render_units(units)]
    if revised:
        blocks.append(
            "这是按你上一轮意见修改后的版本。上一轮指出的问题：\n"
            + "\n".join(f"- {line}" for line in revised)
            + "\n请确认这些问题是否已经解决；已经解决的不要再列，仍然存在或新出现的必须修改的问题列进 issues。"
        )
    blocks += [
        _arrangement_block(units, week_frames),
        _details_block(units, context),
        cautions_block(cautions),
        materials.knowledge(context, TOPICS),
        materials.student_line(age, context),
        materials.record_block(record),
        "请按系统指令输出审核意见 JSON。",
    ]
    return "\n\n".join(blocks)


def _ref(raw: dict[str, Any]) -> str:
    return text(raw.get("ref")).upper().strip("[]【】")


def check(payload: dict[str, Any], *, units: list[dict[str, Any]], valid_ids: set[str]) -> Check:
    problems: list[str] = []
    refs = item_refs(units)

    issues: list[dict[str, Any]] = []
    unknown_refs: list[str] = []
    for raw in payload.get("issues") or []:
        if not isinstance(raw, dict):
            continue
        ref = _ref(raw)
        issue = {"ref": ref, "problem": text(raw.get("problem")), "suggestion": text(raw.get("suggestion"))}
        if ref not in refs:
            unknown_refs.append(ref or "（空）")
        elif issue["problem"] and all(ref != other["ref"] for other in issues):
            issues.append(issue)
    payload["issues"] = issues
    if unknown_refs:
        problems.append(f"issues 的 ref 要照抄条目前方括号里的代号，以下代号不存在：{'、'.join(unknown_refs)}")

    # 列进 issues 的条目会被修改或去掉，它名下的风险不留；同一个条目只留第一条
    taken = {issue["ref"] for issue in issues}
    risks: list[dict[str, Any]] = []
    unknown_refs = []
    for raw in payload.get("item_risks") or []:
        if not isinstance(raw, dict):
            continue
        ref = _ref(raw)
        risk = {
            "ref": ref,
            "level": text(raw.get("level")),
            "reason": text(raw.get("reason")),
            "action": text(raw.get("action")),
            "evidence_ids": raw.get("evidence_ids"),
        }
        if not risk["reason"] and not risk["action"]:
            continue  # 什么都没写：当作这个条目没有风险
        if ref not in refs:
            unknown_refs.append(ref or "（空）")
        elif ref not in taken:
            taken.add(ref)
            risks.append(risk)
    payload["item_risks"] = risks
    if unknown_refs:
        problems.append(f"item_risks 的 ref 要照抄条目前方括号里的代号，以下代号不存在：{'、'.join(unknown_refs)}")

    def names(found: list[dict[str, Any]]) -> str:
        return "、".join(dict.fromkeys(refs[risk["ref"]][1]["name"] for risk in found))

    if incomplete := [risk for risk in risks if not (risk["reason"] and risk["action"])]:
        problems.append(f"item_risks 每条都要写清风险在哪（reason）和怎么避免（action）：{names(incomplete)}")
    if bad_levels := [risk for risk in risks if risk["level"] not in RISK_LEVELS]:
        problems.append(f"item_risks 的 level 只能是{'、'.join(RISK_LEVELS)}之一：{names(bad_levels)}")

    limits: list[dict[str, Any]] = []
    for raw in payload.get("forbidden_or_limited") or []:
        if isinstance(raw, dict) and text(raw.get("target")):
            limits.append(
                {
                    "target": text(raw.get("target")),
                    "restriction": restriction(raw.get("restriction")),
                    "reason": text(raw.get("reason")),
                    "source": "安全",
                    "evidence_ids": raw.get("evidence_ids"),
                }
            )
    payload["forbidden_or_limited"] = limits

    unknown = [token for element in [*risks, *limits] for token in keep_valid_ids(element, valid_ids)]
    if unknown:
        problems.append(f"evidence_ids 引用了没有交给你的编号：{'、'.join(sort_ids(unknown))}")

    words = [risk[name] for risk in risks for name in ("reason", "action")]
    words += [limit[name] for limit in limits for name in ("target", "reason")]
    words += [issue[name] for issue in issues for name in ("problem", "suggestion")]
    if leaked := internal_terms(words):
        problems.append(
            f"文字里出现了系统内部的叫法（{'、'.join(leaked)}）：请改用动作名称、训练主题或星期几来称呼，不要提材料来源"
        )
    return Check(problems)


def attach_risks(units: list[dict[str, Any]], risks: list[dict[str, Any]]) -> None:
    """把审核写的风险挂到对应条目的 risk 上。条目代号按位置编号，所以要在去掉任何条目之前调用。"""
    refs = item_refs(units)
    for risk in risks:
        refs[risk["ref"]][1]["risk"] = {name: risk[name] for name in ("level", "reason", "action", "evidence_ids")}


def mock(units: list[dict[str, Any]], cautions: list[dict[str, Any]], context: KnowledgeContext) -> dict[str, Any]:
    """占位意见：只给第一个单元主体部分的第一个条目挂一条风险，其余条目没有风险。"""
    refs = {id(item): ref for ref, (_unit, item) in item_refs(units).items()}
    risky = next(block for block in units[0]["blocks"] if block["phase"] == BLOCK_PHASES[1])["items"][0]
    return {
        "issues": [],
        "item_risks": [
            {"ref": refs[id(risky)], "level": "中", "reason": "[MOCK] 离线占位风险", "action": "配置真实模型后重新生成",
             "evidence_ids": materials.first_ids(context, TOPICS, "safety")}
        ],
        "forbidden_or_limited": [
            {"target": item["target"], "restriction": item["restriction"], "reason": item["reason"], "evidence_ids": []}
            for item in cautions
        ],
    }
