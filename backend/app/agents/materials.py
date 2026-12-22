"""知识库材料 → 提示词片段，以及各 agent 共用的几段规则。

专业依据全部来自知识库（Milvus），以三类材料交给模型：
- 体质评定（S 条目）：代码按国标评分表查表得到的得分与等级；
- 权威资料摘录（E 条目）：按处方要做的每个决定分别检索、经相关性把关的原文；
- 可用动作目录：训练手册里的练习条目，已按学段、器材、单人可做筛选。

摘录按检索主题分发：每个 agent 只拿到与它要做的决定相关的主题（见各 agent 的 TOPICS），
编号全局不变。模型在输出里写明每个决定依据的是哪几条（evidence_ids），
代码按「交给它的那几条」核对，引用了没给它看过的编号一律不算。
"""

from __future__ import annotations

import json
from typing import Any

from app.services.health_observations import HEALTH_OBSERVATION_GUIDE, observation_block
from app.services.kb.context import KnowledgeContext, Topic
from app.services.kb.exercises import CATEGORY_ORDER

KNOWLEDGE_RULES = """知识来源，这是最重要的规则：
- 专业依据只能来自本次随附的材料，它们全部取自权威资料知识库：
  「体质评定」S 条目 —— 代码按《国家学生体质健康标准》评分表查表得到的得分与等级，是确定的事实，不得改判等级或另行估计分数；
  「权威资料摘录」E 条目 —— 按该学生情况从指南、标准、手册、文献中检索出的原文；
  「可用动作目录」—— 知识库训练手册中的练习条目。
- 你做的决定要能在摘录里找到依据，并在对应位置的 evidence_ids 里写上所依据条目的编号，例如 ["E2", "S3"]。只能引用本次随附给你的编号，不得编造编号，不得提及随附材料以外的指南、文献或标准名称。
- 「知识库未覆盖的问题」里列出的事项，知识库没有针对性资料：按通用运动科学常识与保守原则给出具体的安排与建议，该处 evidence_ids 留空。
- 摘录之间不一致、或与硬性约束冲突时，取更保守的做法。英文摘录按原意理解后用中文表述。
- 你写的所有文字最终都给学生与家长看：不要出现「知识库」「检索」「摘录」「针对性资料」「复核」等系统内部字样，也不要出现单元代号（A、B）和条目代号（A3）——提到某次训练时用它的训练主题或星期几来称呼。"""

RECORD_GUIDE = """档案数据说明：
- physical_exam 来自学生体检结果表，fitness_test 来自学生体质测试结果表，两张表的字段均为字符串，可能出现空串、中文描述（如"免测""缺考"）或单位混写。
- 字段含义：XB 性别、NL 年龄、SG 身高(cm)、TZ 体重(kg)、FHL 肺活量(ml)、ZYSL/YYSL 左右眼远视力、ZYJSL/YYJSL 左右眼近视力、JSLPJ 近视力评价、JZ 脊柱筛查、SCHOOL_GRADE/NJ 年级；SGCJ 身高成绩、TZCJ 体重成绩、FHLCJ 肺活量成绩、WSMCJ 50米跑(秒)、LDTYCJ 立定跳远(cm)、ZWTQQCJ 坐位体前屈(cm)、WSMWFPCJ 50米×8往返跑(秒)、YFZTSCJ 一分钟跳绳(次)、BBMCJ 800米(女)、YWQZCJ 一分钟仰卧起坐、YQMCJ 1000米(男)、YTXSCJ 引体向上(男)。
- 体测项目按学段设置不同：小学一二年级无仰卧起坐，小学三四年级无往返跑，小学阶段无立定跳远与中长跑，初高中无跳绳与往返跑；男生无 800 米与仰卧起坐，女生无 1000 米与引体向上。这些字段为空属于正常。
- health_screening 为运动前健康筛查六项的答案（没有 / 有 / 不清楚）。筛查由系统在生成前把关，能进入处方生成的学生六项均为「没有」，即没有报告疾病、伤病与运动相关的不适。
- goals_and_activity（希望改善的方向、每周体育课节数、课外运动、力量训练经历、喜欢的运动）与 training_environment（锻炼场景、活动空间、器材、陪同人、计划周期、可训练时间）由学生与家长填写。本处方固定为 4 周，不随其中填写的计划周期变化。"""

RECORD_GUIDE += "\n\n" + HEALTH_OBSERVATION_GUIDE

OUTPUT_RULES = """输出要求：
- 只输出一个 JSON 对象，不要输出任何解释文字或代码围栏。
- 严格使用下方给定的字段名与结构，不要增减键。
- 字符串里不要出现英文双引号：动作名称等需要加引号时用中文引号「」。
- 表述务必简洁：信息密度优先，不写铺垫句，不重复别处已经说过的内容。"""

_OFFLINE = "【知识库材料】\n知识库不可用，本次没有可引用的材料，evidence_ids 一律留空数组。"


# ---------------------------------------------------------------------------
# 按检索主题分发
# ---------------------------------------------------------------------------


def topics(context: KnowledgeContext, keys: tuple[str, ...]) -> list[Topic]:
    """keys 写主题 key；"weak"、"health" 这样的前缀匹配「weak:xxx」「health:0」一类按学生情况追加的主题。"""
    return [topic for topic in context.topics if topic.key in keys or topic.key.split(":")[0] in keys]


def citable(context: KnowledgeContext, keys: tuple[str, ...], *, facts: bool = True) -> set[str]:
    """一个 agent 可以引用的编号：分发给它的主题下的摘录，加上体质评定条目（看得到评定的 agent）。"""
    found = {evidence_id for topic in topics(context, keys) for evidence_id in topic.evidence_ids}
    return found | context.fact_ids if facts else found


def first_ids(context: KnowledgeContext, allowed: tuple[str, ...], *keys: str) -> list[str]:
    """（离线占位输出用）这几个主题各取第一条摘录的编号，只在该 agent 拿得到的主题里取。"""
    found: list[str] = []
    for topic in topics(context, tuple(key for key in keys if key in allowed)):
        if topic.evidence_ids and topic.evidence_ids[0] not in found:
            found.append(topic.evidence_ids[0])
    return found


# ---------------------------------------------------------------------------
# 材料块
# ---------------------------------------------------------------------------


def assessment_block(context: KnowledgeContext) -> str:
    assessment = context.assessment
    if not context.facts:
        reasons = "；".join(assessment.skipped) or "档案中没有可评分的体测成绩"
        return f"【体质评定】\n未能按国标评分表评分：{reasons}。体质水平请依据档案原始数值保守判断，不必在输出中说明查表情况。"

    grade = assessment.grade + ("（档案未写年级，按年龄估算）" if assessment.grade_inferred else "")
    lines = [
        "【体质评定】（代码按知识库中的《国家学生体质健康标准》单项指标评分表查表，结论以此为准）",
        f"评分口径：{assessment.sex}生、{grade}。",
    ]
    for fact in context.facts:
        item = fact.item
        lines.append(f"[{fact.id}] {item.name}：{item.raw} → {item.score} 分「{item.level}」。{item.basis}出处：{item.source}")
    weak = assessment.weak_items
    line = f"良好线 {assessment.good_line} 分" if assessment.good_line is not None else "良好线"
    if weak:
        lines.append(
            f"体测短板（低于{line}，由低到高）：" + "、".join(f"{item.name} {item.score} 分" for item in weak) + "。"
        )
    else:
        lines.append(f"体测短板：各项均不低于{line}，没有明显短板。")
    if assessment.skipped:
        lines.append("未评分：" + "；".join(assessment.skipped) + "。")
    return "\n".join(lines)


def evidence_block(context: KnowledgeContext, keys: tuple[str, ...]) -> str:
    covered = [topic for topic in topics(context, keys) if topic.covered]
    wanted = {evidence_id for topic in covered for evidence_id in topic.evidence_ids}
    entries = [entry for entry in context.evidence if entry.id in wanted]
    if not entries:
        return "【权威资料摘录】\n本次没有与这一步相关的摘录，evidence_ids 留空数组。"
    lines = [
        f"【权威资料摘录】（按该学生的学段「{context.stage or '未知'}」与具体情况，从知识库逐个主题检索并做过相关性筛选，"
        f"以下 {len(entries)} 条与你这一步要做的决定相关）",
        "检索主题与对应的摘录编号：",
    ]
    lines += [f"- {topic.label}：{'、'.join(topic.evidence_ids)}" for topic in covered]
    lines.append("")
    for entry in entries:
        lines.append(f"[{entry.id}] 出处：{entry.hit.source}\n{entry.hit.content}")
    return "\n".join(lines)


def gap_block(context: KnowledgeContext, keys: tuple[str, ...]) -> str:
    gaps = [topic for topic in topics(context, keys) if not topic.covered]
    if not gaps:
        return "【知识库未覆盖的问题】\n无。"
    lines = ["【知识库未覆盖的问题】（知识库里没有检索到针对性资料，按系统指令处理）"]
    lines += [f"- {topic.label}" for topic in gaps]
    return "\n".join(lines)


def knowledge(context: KnowledgeContext, keys: tuple[str, ...], *, assessment: bool = True) -> str:
    """一个 agent 拿到的知识库材料：体质评定（可选）、分发给它的摘录、其中未覆盖的问题。"""
    if not context.available:
        # 仅 mock 模式离线联调会走到这里
        return _OFFLINE
    blocks = [assessment_block(context)] if assessment else []
    blocks += [evidence_block(context, keys), gap_block(context, keys)]
    return "\n\n".join(blocks)


def catalog_block(context: KnowledgeContext) -> str:
    """可用动作目录（每个动作一行摘要）与针对短板检索到的动作。"""
    candidates = context.candidates
    if not candidates:
        return "【可用动作目录】\n目录不可用：只安排常规活动，exercise_id 一律留空。"
    titles = list(dict.fromkeys(exercise.doc_title for exercise in candidates))
    source = "、".join(f"《{title}》" for title in titles)
    lines = [
        f"【可用动作目录】（全部来自知识库{source}的练习条目；已筛选：适用该学段、一个人能完成、"
        f"所需器材普遍可得；共 {len(candidates)} 个，目录动作只能从中选择）"
    ]
    grouped: dict[str, list[str]] = {}
    for exercise in candidates:
        grouped.setdefault(exercise.category, []).append(exercise.prompt_line())
    for category in [*CATEGORY_ORDER, *(name for name in grouped if name not in CATEGORY_ORDER)]:
        if category in grouped:
            lines.append(f"{category}类：")
            lines.extend(grouped[category])
    if recommended := recommendation_lines(context):
        lines.append("")
        lines.append("【针对短板检索到的动作】（在目录内按与短板的相关度检索，排课时优先考虑；仍须结合该生的情况取舍）")
        lines.extend(recommended)
    return "\n".join(lines)


def recommendation_lines(context: KnowledgeContext) -> list[str]:
    return [
        f"- {rec.item.name}（{rec.item.score} 分）：" + "、".join(f"{exercise.code} {exercise.name}" for exercise in rec.exercises)
        for rec in context.recommendations
        if rec.exercises
    ]


def catalog_overview(context: KnowledgeContext) -> str:
    """动作目录的概况：各素质类别有多少动作可选。方案规划据此定训练单元的主题，不必看每个动作。"""
    if not context.candidates:
        return "【可用动作概况】\n目录不可用：训练内容只能是步行、慢跑、拉伸等常规活动。"
    counts: dict[str, int] = {}
    for exercise in context.candidates:
        counts[exercise.category] = counts.get(exercise.category, 0) + 1
    ordered = [*CATEGORY_ORDER, *(name for name in counts if name not in CATEGORY_ORDER)]
    lines = [
        "【可用动作概况】（训练手册里适用该学段、一个人能完成、器材普遍可得的动作，按素质类别统计；"
        "具体选哪些动作由后面的同事定）",
        "、".join(f"{name}类 {counts[name]} 个" for name in ordered if name in counts),
    ]
    if recommended := recommendation_lines(context):
        lines.append("针对短板检索到的动作：")
        lines.extend(recommended)
    return "\n".join(lines)


def student_line(age: int | None, context: KnowledgeContext) -> str:
    stage = f"（{context.stage}）" if context.stage else ""
    return f"学生年龄：{age if age is not None else '未知'}{stage}"


def record_block(record: dict[str, Any]) -> str:
    return observation_block(record) + "\n\n学生原始健康档案（体检、体测、健康筛查与训练信息）：\n" + json.dumps(record, ensure_ascii=False, indent=2)


def json_block(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=1)
