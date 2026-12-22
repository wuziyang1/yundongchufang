"""② 课次设计：为每个训练单元选动作、定起步剂量。

训练单元是一次训练课的固定内容（热身 → 主体 → 放松），四周里反复练、动作不换。这里定的是
每个单元第一次出现那一周的内容；之后各周由周进阶在它上面只改剂量。

可用动作目录只交给这一个 agent。它的输出里，目录动作的编号必须在候选集内，
目录里没有的常规活动（慢跑、拉伸等）名称要能在摘录原文里找到——找不到先打回重选，
试完仍找不到的标记「待核实」。
"""

from __future__ import annotations

from typing import Any

from app.agents import materials, planner
from app.agents.rules import (
    BLOCK_PHASES,
    MAX_UNIT_ITEMS,
    START_MAX_SETS,
    Check,
    activity_support,
    evidence_texts,
    ids,
    internal_terms,
    item_refs,
    sets,
    sort_ids,
    text,
    to_int,
    unit_minutes,
)
from app.agents.runtime import Agent
from app.services.kb.context import KnowledgeContext

# 课次设计要定每次训练的结构、选哪些活动、抗阻做几组几次，拿这些主题的摘录
TOPICS = ("session", "resistance", "activities", "activity_intensity", "types", "weak", "weight", "health")

_ROLE = """你是青少年运动处方团队里的「课次设计」，服务对象是中国中小学生（6 至 18 岁）。
团队要为一名学生制定为期 4 周、循序渐进的个性化运动处方。「方案规划」已经定好训练单元（每个单元是一次训练课的固定内容）和各自的时长。你负责第二步：从可用动作目录里为每个单元选动作、定起步剂量。这套动作会连续练 4 周不更换，之后几周只在你定的剂量上逐步加量。"""

_RULES = f"""硬性约束，优先级高于一切：
1. 每个条目只能是以下两类之一：
   a. 目录动作：exercise_id 必须来自「可用动作目录」，name 照抄目录中的名称，不得自行发明动作或编造编号。
   b. 常规活动：目录里没有的日常身体活动（如摘录中提到的步行、慢跑、跳绳、静态拉伸等）。exercise_id 留空，name 照抄摘录原文里的活动名称，并在该条目的 evidence_ids 写上提到该活动的摘录编号。摘录没有提到的活动不要安排。
2. 不得安排与「需要避开的内容」冲突的动作，也要自行对照档案（体重指数评定、脊柱筛查、视力、年龄、力量训练经历）判断。目录动作的身体负荷根据它的名称、功能、器材与用量说明判断（例如跳跃类动作对膝、踝、小腿的冲击，支撑类动作对肩、腕、腰的负荷）。
3. 12 岁以下禁止最大力量训练。
4. 默认校园与家庭场景：目录已按一个人能完成、器材普遍可得筛选，不得假设学生拥有目录未列出的器械或特殊场地；结合档案里填写的锻炼场景与活动空间。目录里每个动作都标了所需器材：需要器材的动作，只在学生档案的可用器材（training_environment.equipment）里有这件器材时才选；没有就选标「器材 无」的徒手动作。
5. 每个单元按"{' → '.join(BLOCK_PHASES)}"分三块，都不可省略。每块给出分钟数，三块之和必须等于该单元给定的时长。
6. 每个单元热身、主体、放松三部分的条目加起来不超过 {MAX_UNIT_ITEMS} 个，围绕单元的主题与重点，不堆砌。可行的搭配只有这几种或更少：热身 1 + 主体 4 + 放松 1；热身 2 + 主体 3 + 放松 1；热身 1 + 主体 3 + 放松 2；热身 2 + 主体 2 + 放松 2。
7. 每个条目必须给出具体剂量（组数、次数或时长），不能只写名称。目录给出"原书用量"的以其为基础；抗阻类动作的组数、次数参照摘录中的抗阻训练建议，写成"2 组 × 8 次"这样的形式。
8. 你定的是起步剂量，要留有余地：以自重、轻阻力、低复杂度的动作为主，任何条目都不超过 {START_MAX_SETS} 组；不安排冲刺、高强度间歇、做到力竭的练习和连续大冲击跳跃；强度不超过该单元起步那一周的强度档位。
9. 优先针对体测短板安排内容，可优先选用「针对短板检索到的动作」。立定跳远薄弱或有下肢爆发力目标时，可结合基础和安全限制选取对应方向的练习。符合训练目标时，可按学生兴趣选择篮球或足球。专项动作的示例用量仅供参考，须遵守练习条件。

写法：
- dosage、notes 各不超过 60 字。notes 写这个动作对该学生最要紧的一条提醒，没有必要就留空串。
- 目录动作的条目 evidence_ids 留空数组即可；常规活动要写上提到该活动的摘录编号。"""

_STRUCTURE = """输出结构（每个训练单元一条，blocks 依次是热身、主体、放松）：
{
  "units": [
    {"key": "A",
     "blocks": [
       {"phase": "热身", "minutes": 0, "items": [{"exercise_id": "", "name": "", "dosage": "", "notes": "", "evidence_ids": []}]},
       {"phase": "主体", "minutes": 0, "items": []},
       {"phase": "放松", "minutes": 0, "items": []}
     ]}
  ]
}"""

AGENT = Agent(
    key="designer",
    name="课次设计",
    product="课次内容",
    system="\n\n".join(
        [_ROLE, materials.KNOWLEDGE_RULES, materials.RECORD_GUIDE, _RULES, materials.OUTPUT_RULES, _STRUCTURE]
    ),
)


# ---------------------------------------------------------------------------
# 提示词
# ---------------------------------------------------------------------------


def cautions_block(cautions: list[dict[str, Any]]) -> str:
    if not cautions:
        return "【需要避开的内容】\n没有针对这名学生的特别限制，按通用的安全要求安排。"
    lines = ["【需要避开的内容】（针对这名学生的情况定的，选动作与定剂量时遵守）"]
    lines += [f"- {item['restriction']}：{item['target']}。{item['reason']}" for item in cautions]
    return "\n".join(lines)


def render_units(units: list[dict[str, Any]]) -> str:
    """把训练单元的内容写成带条目代号的清单（代号如 A3，供审核与周进阶指明是哪一条）。"""
    refs = {id(item): ref for ref, (_unit, item) in item_refs(units).items()}
    lines: list[str] = []
    for unit in units:
        lines.append(f"单元 {unit['key']}「{unit['theme']}」（共 {unit_minutes(unit)} 分钟）")
        for block in unit["blocks"]:
            lines.append(f"  {block['phase']} {block['minutes']} 分钟")
            for item in block["items"]:
                code = f"（{item['exercise_id']}）" if item["exercise_id"] else "（常规活动）"
                note = f"｜备注：{item['notes']}" if item["notes"] else ""
                lines.append(f"    [{refs[id(item)]}] {item['name']}{code}｜{item['dosage']}{note}")
    return "\n".join(lines)


def _units_block(units: list[dict[str, Any]], week_frames: list[dict[str, Any]]) -> str:
    first = planner.first_frames(week_frames)
    lines = [
        "【训练单元】（由方案规划定好；时长含热身与放松，三部分的分钟数之和必须等于它；"
        f"每个单元三部分合计不超过 {MAX_UNIT_ITEMS} 个条目）"
    ]
    for unit in units:
        frame = first[unit["key"]]
        days = "、".join(planner.unit_days(frame, unit["key"]))
        lines.append(
            f"- 单元 {unit['key']}「{unit['theme']}」：{unit['focus']}；单次 {frame['minutes'][unit['key']]} 分钟；"
            f"从第 {frame['week']} 周开始练（{days}），起步那一周的强度是「{frame['intensity_level']}」"
        )
    pace = "；".join(f"第 {frame['week']} 周 {frame['progress']}" for frame in week_frames)
    lines.append(f"4 周的进阶节奏：{pace}。你定的是起步剂量，之后几周会在它的基础上逐步加量。")
    return "\n".join(lines)


def build_prompt(
    *,
    plan: dict[str, Any],
    week_frames: list[dict[str, Any]],
    record: dict[str, Any],
    age: int | None,
    context: KnowledgeContext,
) -> str:
    return "\n\n".join(
        [
            _units_block(planner.used_units(plan, week_frames), week_frames),
            cautions_block(plan["cautions"]),
            materials.knowledge(context, TOPICS),
            materials.catalog_block(context),
            materials.student_line(age, context),
            materials.record_block(record),
            "请按系统指令输出各训练单元的内容 JSON。",
        ]
    )


def build_revision_prompt(base: str, units: list[dict[str, Any]], issues: list[dict[str, Any]]) -> str:
    """安全审核打回时使用：只改被指出的条目。"""
    refs = item_refs(units)
    lines = []
    for issue in issues:
        unit, item = refs[issue["ref"]]
        phase = next(block["phase"] for block in unit["blocks"] if any(entry is item for entry in block["items"]))
        lines.append(
            f"- 单元 {unit['key']} {phase}部分的「{item['name']}」（{item['dosage']}）：{issue['problem']}"
            + (f" 修改方向：{issue['suggestion']}" if issue["suggestion"] else "")
        )
    previous = [{"key": unit["key"], "blocks": unit["blocks"]} for unit in units]
    return (
        f"{base}\n\n"
        "你上一次的设计：\n"
        f"{materials.json_block({'units': previous})}\n\n"
        "「安全审核」对照动作的完整说明与学生情况，指出以下条目不合适：\n"
        + "\n".join(lines)
        + "\n\n请只修改被指出的条目（换成目录里更合适的动作，或调整剂量），其余条目保持不变，"
        "各部分分钟数之和仍须等于给定时长。重新输出完整 JSON。"
    )


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------


def _item(raw: dict[str, Any], context: KnowledgeContext) -> dict[str, Any]:
    """整理一个条目；目录动作的编号与名称对齐到目录。"""
    item = {
        "exercise_id": text(raw.get("exercise_id")).strip("[]【】"),
        "name": text(raw.get("name")),
        "dosage": text(raw.get("dosage")),
        "notes": text(raw.get("notes")),
        "evidence_ids": ids(raw.get("evidence_ids")),
        "verified": True,
    }
    if context.available:
        by_code = context.candidate_index
        if item["exercise_id"] in by_code:
            item["name"] = by_code[item["exercise_id"]].name
        elif not item["exercise_id"]:
            item["exercise_id"] = next(
                (exercise.code for exercise in context.candidates if exercise.name == item["name"]), ""
            )
    return item


def check(
    payload: dict[str, Any],
    *,
    units: list[dict[str, Any]],
    week_frames: list[dict[str, Any]],
    context: KnowledgeContext,
    valid_ids: set[str],
) -> Check:
    """units 是方案规划定义的、四周里用到的训练单元。通过后 payload["units"] 是整理好的单元内容。"""
    first = planner.first_frames(week_frames)
    given: dict[str, dict[str, Any]] = {}
    for raw in payload.get("units") or []:
        if isinstance(raw, dict):
            given.setdefault(text(raw.get("key")).upper(), raw)

    structural: list[str] = []
    result: list[dict[str, Any]] = []
    for unit in units:
        key = unit["key"]
        raw = given.get(key)
        if raw is None:
            structural.append(f"缺少单元 {key}「{unit['theme']}」的内容")
            continue
        blocks = [block for block in raw.get("blocks") or [] if isinstance(block, dict)]
        phases = [text(block.get("phase")) for block in blocks]
        if phases != list(BLOCK_PHASES):
            structural.append(f"单元 {key} 的 blocks 必须依次是{'、'.join(BLOCK_PHASES)}三块（当前是 {phases}）")
            continue
        content = {"key": key, "theme": unit["theme"], "blocks": []}
        for phase, block in zip(phases, blocks):
            minutes = to_int(block.get("minutes"))
            items = [_item(item, context) for item in block.get("items") or [] if isinstance(item, dict)]
            items = [item for item in items if item["name"] or item["exercise_id"]]
            if minutes is None or minutes < 1:
                structural.append(f"单元 {key} {phase}部分的 minutes 应是正整数分钟（当前是 {block.get('minutes')!r}）")
            if not items:
                structural.append(f"单元 {key} 的{phase}部分没有安排内容")
            content["blocks"].append({"phase": phase, "minutes": minutes, "items": items})
        result.append(content)
    if structural:
        return Check(structural, fatal=True)
    payload["units"] = result

    problems: list[str] = []
    texts = evidence_texts(context)
    off_list: list[str] = []
    unknown: list[str] = []
    unsupported: list[str] = []
    for content in result:
        key = content["key"]
        target = first[key]["minutes"][key]
        if unit_minutes(content) != target:
            problems.append(f"单元 {key} 三部分的分钟数之和是 {unit_minutes(content)}，应等于给定的时长 {target} 分钟")
        items = [item for block in content["blocks"] for item in block["items"]]
        if len(items) > MAX_UNIT_ITEMS:
            problems.append(f"单元 {key} 有 {len(items)} 个条目，每个单元不超过 {MAX_UNIT_ITEMS} 个")
        for item in items:
            label = f"单元 {key} 的「{item['name']}」"
            if not item["dosage"]:
                problems.append(f"{label}没有写剂量（组数、次数或时长）")
            elif (sets(item["dosage"]) or 0) > START_MAX_SETS:
                problems.append(f"{label}起步剂量是「{item['dosage']}」：起步时任何条目都不超过 {START_MAX_SETS} 组")
            cited = item["evidence_ids"]
            item["evidence_ids"] = [token for token in cited if token in valid_ids]
            unknown += [token for token in cited if token not in valid_ids]
            if not context.available:
                continue
            if item["exercise_id"]:
                if item["exercise_id"] not in context.candidate_index:
                    off_list.append(f"{item['exercise_id']}（{item['name']}）")
            elif texts:
                support = activity_support(item["name"], item["evidence_ids"], texts)
                item["verified"] = support is not None
                if support is None:
                    unsupported.append(item["name"])
                else:
                    item["evidence_ids"] += [token for token in support if token not in item["evidence_ids"]]
    if off_list:
        problems.append(
            f"以下 exercise_id 不在可用动作目录中：{'、'.join(dict.fromkeys(off_list))}"
            "（目录动作只能用目录里的编号；目录里没有的常规活动 exercise_id 留空）"
        )
    if unsupported:
        problems.append(
            f"以下常规活动的名称在随附的摘录里找不到：{'、'.join(dict.fromkeys(unsupported))}。"
            "常规活动只能安排摘录原文里提到的活动（name 照抄原文的说法），否则改用目录动作"
        )
    if unknown:
        problems.append(f"evidence_ids 引用了没有交给你的编号：{'、'.join(sort_ids(unknown))}")
    words = [item[name] for content in result for block in content["blocks"] for item in block["items"]
             for name in ("dosage", "notes")]
    if leaked := internal_terms(words):
        problems.append(f"dosage、notes 里出现了系统内部的叫法（{'、'.join(leaked)}）：这些文字是给学生和家长看的，请换一种说法")
    return Check(problems)


def remove_off_list(units: list[dict[str, Any]], context: KnowledgeContext) -> list[str]:
    """去掉试完仍不在目录里的动作（它没有出处，不能留在处方里），返回被去掉的名称。

    所在的那一部分只剩它一个条目时不去掉，留给总闸与内容核对提示。
    """
    if not context.available:
        return []
    removed: list[str] = []
    for unit in units:
        for block in unit["blocks"]:
            for item in list(block["items"]):
                if item["exercise_id"] and item["exercise_id"] not in context.candidate_index and len(block["items"]) > 1:
                    block["items"].remove(item)
                    removed.append(item["name"])
    return removed


# ---------------------------------------------------------------------------
# 离线占位
# ---------------------------------------------------------------------------

# 占位课次的主体内容：按单元顺序轮流取这些素质类别的动作
_MOCK_MAIN = (("力量", "肌肉耐力"), ("心肺耐力", "协调"), ("速度", "平衡"), ("灵敏", "综合"))
_MOCK_ACTIVITIES = ("慢跑", "步行", "快走", "跳绳", "拉伸")


def mock(units: list[dict[str, Any]], week_frames: list[dict[str, Any]], context: KnowledgeContext) -> dict[str, Any]:
    """占位课次。有知识库时动作编号取自候选集、常规活动取摘录里出现过的名称，

    这样 mock 模式下也能走通「校验编号 → 核对常规活动 → 回填动作详情」的完整流程；
    没有知识库（纯离线）时只排常规活动，不带任何编号。
    """
    pools: dict[str, list[Any]] = {}
    for exercise in context.candidates:
        pools.setdefault(exercise.category, []).append(exercise)
    texts = evidence_texts(context)
    activity = next((name for name in _MOCK_ACTIVITIES if any(name in content for content in texts.values())), "慢跑")

    def exercise(category: str, index: int, dosage: str) -> list[dict[str, Any]]:
        pool = pools.get(category) or []
        if not pool:
            return []
        picked = pool[index % len(pool)]
        return [{"exercise_id": picked.code, "name": picked.name, "dosage": dosage, "notes": "", "evidence_ids": []}]

    def common(dosage: str) -> dict[str, Any]:
        return {"exercise_id": "", "name": activity, "dosage": dosage, "notes": "", "evidence_ids": []}

    first = planner.first_frames(week_frames)
    result = []
    for index, unit in enumerate(units):
        total = first[unit["key"]]["minutes"][unit["key"]]
        side = max(1, min(6, (total - 1) // 2))
        main = [
            entry
            for category in _MOCK_MAIN[index % len(_MOCK_MAIN)]
            for entry in exercise(category, index, "2 组 × 8 次")
        ] or [common(f"{total - 2 * side} 分钟")]
        result.append(
            {
                "key": unit["key"],
                "blocks": [
                    {"phase": "热身", "minutes": side, "items": [common("3 分钟"), *exercise("柔韧", 0, "每侧 20 秒 × 2")]},
                    {"phase": "主体", "minutes": total - 2 * side, "items": main},
                    {"phase": "放松", "minutes": side, "items": [*exercise("柔韧", 1, "每侧 30 秒 × 2"), common("3 分钟")]},
                ],
            }
        )
    return {"units": result}
