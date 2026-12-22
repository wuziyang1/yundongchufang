"""① 方案规划：读档案与知识库材料，定出目标、需要避开的内容、训练单元和 4 周骨架。

骨架只写决定，不写数字的重复：第 1 周写全（哪几天练、各练哪个单元），第 2—4 周每周只写
一种进阶方式和它的参数，每周的训练日、时长、强度由代码从第 1 周逐周推出来（frames）。
这样「每周最多提高一项」「前三周不回落」「第 4 周不加量」不靠模型自觉，是结构本身保证的；
代码只需核对每一步的参数是否在允许的范围内。

参数不合规的那一周按「维持」处理（degrade），后面几周接着从它往下推，不必整份重来。
"""

from __future__ import annotations

from typing import Any

from app.agents import materials
from app.agents.rules import (
    ADD_DAY,
    HARDER,
    INTENSITY_LEVELS,
    KEEP,
    LONGER,
    MAX_MINUTES_STEP,
    MAX_SESSIONS_PER_WEEK,
    MAX_UNITS,
    MORE,
    PLAN_WEEKS,
    PROGRESS,
    RETEST_WORD,
    START,
    WEEK_PHASES,
    WEEKDAYS,
    Check,
    ids,
    internal_terms,
    keep_valid_ids,
    restriction,
    sort_ids,
    text,
    to_int,
)
from app.agents.runtime import Agent
from app.services.kb.context import KnowledgeContext

# 方案规划要定训练量、强度档位、进阶节奏和训练重点，拿这些主题的摘录
TOPICS = ("volume", "intensity", "load", "types", "resistance", "progression", "session", "weight", "weak", "health")

_WEEK_TEXTS = ("focus", "intensity_note", "change", "condition", "rationale")
_SAME_AS_LAST = "与上一周相同"
_RETEST_NOTE = "本周末按体测方法复测"

_ROLE = """你是青少年运动处方团队里的「方案规划」，服务对象是中国中小学生（6 至 18 岁）。
团队要为一名学生制定为期 4 周、循序渐进、可直接执行的个性化运动处方。你负责第一步：读学生的原始健康档案（体检、体测、运动前健康筛查与学生填写的训练信息）和随附的知识库材料，定出处方的目标、需要避开的内容、训练单元和 4 周骨架。具体做哪些动作、每个动作做多少由后面的同事安排，你不用写。学生不提供任何处方需求，目标与训练量全部由你从档案数据推导。"""

_RULES = f"""你要定的内容：

1. goals：2 至 3 个本处方优先改善的方向（如"健康体重管理""心肺耐力提升""体测专项提升:50米跑"），每条不超过 12 字。体质短板以「体质评定」的查表结果为准，得分低的项目优先。

2. cautions：从档案识别需要在运动中留意的情况（体重指数评定为超重、肥胖或低体重，脊柱筛查异常，视力情况，年龄），列出这名学生应当禁止或限制的动作类别，后面选动作时会避开。结合档案中的明确限制与随附资料作出判断，不根据筛查文字自行确诊或套用统一禁忌。12 岁以下禁止最大力量训练。restriction 只能是"禁止"或"限制"两个词之一；理由、替代做法写进 reason（不超过 60 字）。

3. units：训练单元，1 至 {MAX_UNITS} 个，key 依次为 A、B、C、D。一个单元是一次训练课的固定内容（如"力量与核心""有氧耐力"）：四周里反复练同一个单元、动作不换，靠剂量的变化体现进阶，让学生把动作练熟。
   - theme：训练主题，不超过 10 字。
   - focus：这个单元针对哪个短板或目标、练哪几类素质，不超过 40 字。优先针对体测短板设置单元；主题要在「可用动作概况」里有对应类别的动作可选。
   - minutes：单次训练的总时长（分钟，含热身与放松）。依据摘录确定，并结合档案里学生可训练的时间。

4. weeks：恰好 {PLAN_WEEKS} 条，week 依次为 1、2、3、4。每一周写：
   - progress：这一周相对上一周的进阶方式，只能从下面选一个。一周只用一种方式，没有提到的各项都与上一周完全相同，由系统沿用，你不用重复写：
       「{START}」只用于第 1 周：在 schedule 里写这一周哪几天训练、各练哪个单元，如 {{"周一": "A", "周三": "B", "周五": "A"}}，没有列出的日子是休息日。训练日之间尽量隔开，结合档案里每周体育课与课外运动的情况。第 1 周的强度固定为「{INTENSITY_LEVELS[0]}」。
       「{KEEP}」训练日、时长、强度、动作剂量都与上一周完全相同。
       「{ADD_DAY}」比上一周多 1 个训练日，原有训练日不动。在 add_day 里写新增的是星期几、练哪个单元，如 {{"day": "周六", "unit": "B"}}。可以练已有的单元，也可以是这一周才开始练的新单元（新单元的时长不能超过上一周最长的那次训练）。
       「{LONGER}」训练日与强度不变，把一个或几个单元的单次时长加长。在 minutes 里写加长后的分钟数，如 {{"A": 30}}；每个单元一次最多加 {MAX_MINUTES_STEP} 分钟。
       「{HARDER}」训练日与时长不变，强度升一档（{' → '.join(INTENSITY_LEVELS)}）。中小学生一律按初学者处理，最高到「{INTENSITY_LEVELS[-1]}」。
       「{MORE}」训练日、时长、强度都不变，只小幅增加个别动作的组数或次数（加哪个动作由后面的同事定）。
   - focus：本周重点，一句话，不超过 30 字。
   - intensity_note：用学生和家长能观察到的表现描述本周的强度（如"能正常说话，呼吸略加快"），不写心率公式，不超过 30 字。
   - change：相对上一周调整了什么；「{KEEP}」写"{_SAME_AS_LAST}"；第 1 周写起步安排。不超过 60 字。
   - condition：满足什么条件才按本周的安排练（如上一周动作稳定、没有疼痛不适、恢复良好），并写明不满足时继续按上一周练；第 1 周写开始前要确认的事项。不超过 60 字。
   - rationale：一句话说明本周为何这样安排：针对哪个短板或目标、与上一周如何衔接，并在该周的 evidence_ids 写上依据的条目编号（S 条目与 E 条目均可）。不要把条目编号写进这句话里。不超过 60 字。

循序渐进是 4 周计划的核心，不能一开始就上高强度：
- 第 1—2 周是{WEEK_PHASES[1]}期：先把动作做对、养成锻炼习惯，这两周不安排冲刺、高强度间歇、做到力竭的练习和连续大冲击跳跃。第 3—4 周是{WEEK_PHASES[3]}期：在动作稳定的基础上小幅提高。
- 第 2、3 周各选一种进阶方式。可以选「{KEEP}」，不要为了显得有进展而每周加量。
- 第 4 周结束时安排{RETEST_WORD}，这一周不再加量：progress 必须是「{KEEP}」，并在 change 里写明周末按体测方法{RETEST_WORD}哪几项。
- 每周训练日不超过 {MAX_SESSIONS_PER_WEEK} 天，至少留 1 天休息。默认校园与家庭场景，不假设学生拥有特殊器械或场地。"""

_STRUCTURE = """输出结构（add_day 只在「加训练日」时填写，minutes 只在「延长时长」时填写，其余情况写 null）：
{
  "goals": [""],
  "cautions": [{"target": "", "restriction": "限制", "reason": "", "evidence_ids": []}],
  "units": [{"key": "A", "theme": "", "focus": "", "minutes": 0}],
  "weeks": [
    {"week": 1, "progress": "起步", "schedule": {"周一": "A"},
     "focus": "", "intensity_note": "", "change": "", "condition": "", "rationale": "", "evidence_ids": []},
    {"week": 2, "progress": "", "add_day": null, "minutes": null,
     "focus": "", "intensity_note": "", "change": "", "condition": "", "rationale": "", "evidence_ids": []}
  ]
}"""

AGENT = Agent(
    key="planner",
    name="方案规划",
    product="方案骨架",
    system="\n\n".join(
        [_ROLE, materials.KNOWLEDGE_RULES, materials.RECORD_GUIDE, _RULES, materials.OUTPUT_RULES, _STRUCTURE]
    ),
)


def build_prompt(*, record: dict[str, Any], age: int | None, context: KnowledgeContext, limit_minutes: int) -> str:
    return "\n\n".join(
        [
            materials.knowledge(context, TOPICS),
            materials.catalog_overview(context),
            materials.student_line(age, context)
            + f"\n训练量上限：每周训练日不超过 {MAX_SESSIONS_PER_WEEK} 天，单次训练不超过 {limit_minutes} 分钟。",
            materials.record_block(record),
            "请按系统指令输出方案骨架 JSON。",
        ]
    )


# ---------------------------------------------------------------------------
# 骨架 → 每周的训练日、时长、强度
# ---------------------------------------------------------------------------


def _ordered(schedule: dict[str, str]) -> dict[str, str]:
    return {day: schedule[day] for day in WEEKDAYS if day in schedule}


def _walk(plan: dict[str, Any], limit_minutes: int) -> list[tuple[dict[str, Any], list[str]]]:
    """逐周推出每周的训练日、各单元时长与强度：[(这一周的安排, 这一周进阶参数的问题)]。

    某一周的进阶参数不合规时，这一周按「维持」推，后面几周接着往下推。
    """
    schedule = _ordered(plan["weeks"][0]["schedule"])
    minutes = {unit["key"]: unit["minutes"] for unit in plan["units"]}
    level = 0
    result: list[tuple[dict[str, Any], list[str]]] = []

    for week in plan["weeks"]:
        number = week["week"]
        label = f"第{number}周"
        progress = week["progress"]
        problems: list[str] = []

        if number == 1:
            progress = START
        elif week.get("degraded"):
            progress = KEEP
        elif number == PLAN_WEEKS and progress != KEEP:
            problems.append(f"{label}结束时安排{RETEST_WORD}，这一周不再加量：progress 必须是「{KEEP}」")
        elif progress not in PROGRESS or progress == START:
            problems.append(
                f"{label}的 progress 只能是{'、'.join(f'「{name}」' for name in PROGRESS if name != START)}之一"
                f"（当前是「{progress}」）"
            )
        elif progress == ADD_DAY:
            add = week.get("add_day") or {}
            day, key = add.get("day"), add.get("unit")
            used = set(schedule.values())
            if day not in WEEKDAYS or key not in minutes:
                problems.append(f"{label}选了「{ADD_DAY}」，add_day 要写明新增的是星期几（周一到周日）、练哪个已定义的单元")
            elif day in schedule:
                problems.append(f"{label}的 add_day 选的{day}上一周已经是训练日，要选一个休息日")
            elif len(schedule) + 1 > MAX_SESSIONS_PER_WEEK:
                problems.append(f"{label}再加 1 个训练日就超过每周 {MAX_SESSIONS_PER_WEEK} 天的上限了")
            elif key not in used and minutes[key] > max(minutes[name] for name in used):
                longest = max(minutes[name] for name in used)
                problems.append(
                    f"{label}新增的单元 {key} 时长 {minutes[key]} 分钟，超过了上一周最长的一次（{longest} 分钟）："
                    f"加训练日的同时不能加长单次时长，请把单元 {key} 的 minutes 定在 {longest} 分钟以内"
                )
            else:
                schedule = _ordered({**schedule, day: key})
        elif progress == LONGER:
            longer = week.get("longer") or {}
            used = set(schedule.values())
            if not longer:
                problems.append(f"{label}选了「{LONGER}」，minutes 要写明哪个单元加长到多少分钟")
            for key, value in longer.items():
                if key not in used:
                    problems.append(f"{label}的 minutes 里的单元 {key} 这一周没有排训练")
                elif not minutes[key] < value <= minutes[key] + MAX_MINUTES_STEP:
                    problems.append(
                        f"{label}把单元 {key} 的时长从 {minutes[key]} 分钟改成 {value} 分钟："
                        f"加长后要比原来长、且一次最多加 {MAX_MINUTES_STEP} 分钟"
                    )
                elif value > limit_minutes:
                    problems.append(f"{label}把单元 {key} 加长到 {value} 分钟，超过了单次 {limit_minutes} 分钟的上限")
            if not problems:
                minutes = {**minutes, **longer}
        elif progress == HARDER:
            if level + 1 >= len(INTENSITY_LEVELS):
                problems.append(f"{label}选了「{HARDER}」，但上一周已经是最高一档「{INTENSITY_LEVELS[-1]}」")
            else:
                level += 1

        # 这一周写的进阶没有被采用（参数不合规，或后面的步骤没能把它落到内容上）
        rejected = number > 1 and bool(problems or week.get("degraded"))
        frame: dict[str, Any] = {
            "week": number,
            "progress": KEEP if rejected else progress,
            "schedule": dict(schedule),
            "minutes": {unit["key"]: minutes[unit["key"]] for unit in plan["units"] if unit["key"] in schedule.values()},
            "intensity_level": INTENSITY_LEVELS[level],
            "evidence_ids": list(week["evidence_ids"]),
            **{name: week[name] for name in _WEEK_TEXTS},
        }
        if rejected:
            # 说明文字沿用上一周的，免得文字说加量、课表却没变
            previous = result[-1][0]
            frame.update({name: previous[name] for name in ("focus", "intensity_note", "condition", "rationale")})
            frame["evidence_ids"] = list(previous["evidence_ids"])
            frame["change"] = _SAME_AS_LAST
        if number == PLAN_WEEKS and RETEST_WORD not in frame["change"]:
            frame["change"] = f"{frame['change'].rstrip('。；')}；{_RETEST_NOTE}"
        result.append((frame, problems))
    return result


def frames(plan: dict[str, Any], limit_minutes: int) -> list[dict[str, Any]]:
    """4 周每周的安排：progress、schedule（星期 → 单元）、minutes（单元 → 分钟）、intensity_level 与说明文字。"""
    return [frame for frame, _problems in _walk(plan, limit_minutes)]


def degrade(plan: dict[str, Any], week: int) -> None:
    """把某一周改成「维持」（它的进阶没能落到内容上），后面几周重新往下推。"""
    plan["weeks"][week - 1]["degraded"] = True


def used_units(plan: dict[str, Any], week_frames: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """4 周里排进过训练日的单元，按定义顺序。"""
    used = {key for frame in week_frames for key in frame["schedule"].values()}
    return [unit for unit in plan["units"] if unit["key"] in used]


def first_frames(week_frames: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """每个单元第一次出现的那一周：{单元 key: 那一周的安排}。"""
    first: dict[str, dict[str, Any]] = {}
    for frame in week_frames:
        for key in frame["schedule"].values():
            first.setdefault(key, frame)
    return first


def unit_days(frame: dict[str, Any], key: str) -> list[str]:
    return [day for day, unit in frame["schedule"].items() if unit == key]


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------


def _normalize(payload: dict[str, Any], limit_minutes: int) -> list[str]:
    """整理骨架的结构，返回结构性问题（有任何一条，后面的步骤就没法继续）。"""
    problems: list[str] = []

    units: list[dict[str, Any]] = []
    for raw in payload.get("units") or []:
        if isinstance(raw, dict):
            units.append(
                {
                    "key": text(raw.get("key")).upper(),
                    "theme": text(raw.get("theme")),
                    "focus": text(raw.get("focus")),
                    "minutes": to_int(raw.get("minutes")),
                }
            )
    keys = [unit["key"] for unit in units]
    if not 1 <= len(units) <= MAX_UNITS:
        problems.append(f"units 应有 1 至 {MAX_UNITS} 个训练单元（当前 {len(units)} 个）")
    if len(set(keys)) != len(keys) or not all(keys):
        problems.append(f"units 的 key 必须各不相同且不为空（当前是 {keys}）")
    for unit in units:
        if not unit["theme"]:
            problems.append(f"单元 {unit['key']} 缺少 theme")
        if unit["minutes"] is None or not 1 <= unit["minutes"] <= limit_minutes:
            problems.append(f"单元 {unit['key']} 的 minutes 应是 1 到 {limit_minutes} 之间的整数分钟（当前是 {unit['minutes']!r}）")

    weeks = [week for week in payload.get("weeks") or [] if isinstance(week, dict)]
    numbers = [to_int(week.get("week")) for week in weeks]
    if numbers != list(range(1, PLAN_WEEKS + 1)):
        problems.append(f"weeks 必须恰好 {PLAN_WEEKS} 条，week 依次为 1 到 {PLAN_WEEKS}（当前是 {numbers}）")
        return problems

    for number, week in zip(numbers, weeks):
        week["week"] = number
        week["progress"] = text(week.get("progress")).strip("「」")
        for name in _WEEK_TEXTS:
            week[name] = text(week.get(name))
        week["evidence_ids"] = ids(week.get("evidence_ids"))
        add = week.get("add_day")
        week["add_day"] = (
            {"day": text(add.get("day")), "unit": text(add.get("unit")).upper()} if isinstance(add, dict) else None
        )
        # 模型在 minutes 里写「延长时长」加长后的分钟数；整理后放在 longer，与每周推出来的完整时长表区分开
        longer = week.get("minutes")
        week["longer"] = (
            {text(key).upper(): value for key, raw in longer.items() if (value := to_int(raw)) is not None}
            if isinstance(longer, dict)
            else None
        )

    first = weeks[0]
    first["progress"] = START
    raw_schedule = first.get("schedule")
    schedule = (
        {text(day): text(key).upper() for day, key in raw_schedule.items()} if isinstance(raw_schedule, dict) else {}
    )
    bad_days = [day for day in schedule if day not in WEEKDAYS]
    bad_units = sorted({key for key in schedule.values() if key not in keys})
    if not schedule:
        problems.append("第1周的 schedule 要写明哪几天训练、各练哪个单元，如 {\"周一\": \"A\", \"周四\": \"B\"}")
    if bad_days:
        problems.append(f"第1周 schedule 的星期只能写周一到周日（当前有 {bad_days}）")
    if bad_units:
        problems.append(f"第1周 schedule 用到了 units 里没有定义的单元：{'、'.join(bad_units)}")
    if len(schedule) > MAX_SESSIONS_PER_WEEK:
        problems.append(f"第1周有 {len(schedule)} 个训练日，每周不超过 {MAX_SESSIONS_PER_WEEK} 天，至少留 1 天休息")
    first["schedule"] = schedule

    payload["units"], payload["weeks"] = units, weeks
    return problems


def check(payload: dict[str, Any], *, valid_ids: set[str], limit_minutes: int) -> Check:
    structural = _normalize(payload, limit_minutes)
    if structural:
        return Check(structural, fatal=True)

    problems: list[str] = []
    walked = _walk(payload, limit_minutes)
    for _frame, week_problems in walked:
        problems.extend(week_problems)

    last = payload["weeks"][-1]
    if RETEST_WORD not in last["change"]:
        problems.append(f"第{PLAN_WEEKS}周的 change 要写明周末按体测方法{RETEST_WORD}哪几项")
    for week in payload["weeks"]:
        empty = [name for name in _WEEK_TEXTS if not week[name]]
        if empty:
            problems.append(f"第{week['week']}周缺少 {'、'.join(empty)}")

    used = {key for frame, _problems in walked for key in frame["schedule"].values()}
    unused = [unit["key"] for unit in payload["units"] if unit["key"] not in used]
    if unused:
        problems.append(f"单元 {'、'.join(unused)} 四周里都没有排进训练日：排进某一周，或从 units 里去掉")

    payload["goals"] = [goal for item in payload.get("goals") or [] if (goal := text(item))][:3]
    if not payload["goals"]:
        problems.append("goals 要给出 2 至 3 个优先改善的方向")

    cautions: list[dict[str, Any]] = []
    for raw in payload.get("cautions") or []:
        if isinstance(raw, dict) and text(raw.get("target")):
            cautions.append(
                {
                    "target": text(raw.get("target")),
                    "restriction": restriction(raw.get("restriction")),
                    "reason": text(raw.get("reason")),
                    "evidence_ids": raw.get("evidence_ids"),
                }
            )
    payload["cautions"] = cautions

    unknown = [token for element in [*payload["weeks"], *cautions] for token in keep_valid_ids(element, valid_ids)]
    if unknown:
        problems.append(f"evidence_ids 引用了没有交给你的编号：{'、'.join(sort_ids(unknown))}")

    words = [*payload["goals"]]
    words += [unit[name] for unit in payload["units"] for name in ("theme", "focus")]
    words += [week[name] for week in payload["weeks"] for name in _WEEK_TEXTS]
    words += [caution[name] for caution in cautions for name in ("target", "reason")]
    if leaked := internal_terms(words):
        problems.append(
            f"文字里出现了系统内部的叫法（{'、'.join(leaked)}）：这些文字是给学生和家长看的，"
            "训练请用训练主题或星期几来称呼，不要提材料来源"
        )
    return Check(problems)


# ---------------------------------------------------------------------------
# 离线占位
# ---------------------------------------------------------------------------


def mock(context: KnowledgeContext) -> dict[str, Any]:
    """占位骨架：两个单元、每周三练；第 2 周加剂量、第 3 周加时长、第 4 周维持，把周进阶的两条路径都走到。"""
    tag = "[MOCK]"

    def cite(*keys: str) -> list[str]:
        return materials.first_ids(context, TOPICS, *keys)

    steady = "上一周动作稳定、没有疼痛不适、恢复良好；否则继续按上一周练"
    easy = "能正常说话，呼吸略加快"
    return {
        "goals": [f"{tag} 健康体重管理", "心肺耐力提升"],
        "cautions": [{"target": f"{tag} 憋气类动作", "restriction": "禁止", "reason": "占位", "evidence_ids": []}],
        "units": [
            {"key": "A", "theme": "力量与核心", "focus": f"{tag} 占位示例：发展力量与核心稳定", "minutes": 30},
            {"key": "B", "theme": "有氧耐力", "focus": f"{tag} 占位示例：发展心肺耐力", "minutes": 30},
        ],
        "weeks": [
            {"week": 1, "progress": START, "schedule": {"周一": "A", "周三": "B", "周五": "A"},
             "focus": f"{tag} 占位示例：学习动作", "intensity_note": easy,
             "change": "起步安排：每周三练，每个动作从少量起步", "condition": "开始前确认身体无不适，场地平整、有人陪同",
             "rationale": f"{tag} 占位示例：说明本周针对的短板与依据", "evidence_ids": cite("progression", "resistance")},
            {"week": 2, "progress": MORE, "add_day": None, "minutes": None,
             "focus": f"{tag} 占位示例：巩固动作", "intensity_note": easy,
             "change": "个别动作小幅加量，其余与上一周相同", "condition": steady,
             "rationale": f"{tag} 占位示例：动作稳定后小幅加量", "evidence_ids": cite("progression")},
            {"week": 3, "progress": LONGER, "add_day": None, "minutes": {"A": 35, "B": 35},
             "focus": f"{tag} 占位示例：延长主体练习", "intensity_note": easy,
             "change": "每次训练延长 5 分钟", "condition": steady,
             "rationale": f"{tag} 占位示例：逐步增加运动时间", "evidence_ids": cite("progression", "volume")},
            {"week": 4, "progress": KEEP, "add_day": None, "minutes": None,
             "focus": f"{tag} 占位示例：保持并复测", "intensity_note": easy,
             "change": f"{_SAME_AS_LAST}，{_RETEST_NOTE}", "condition": steady,
             "rationale": f"{tag} 占位示例：复测前不再加量", "evidence_ids": cite("progression")},
        ],
    }
