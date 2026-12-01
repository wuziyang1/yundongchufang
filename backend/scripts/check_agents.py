"""处方流水线自检：不调用模型、不连知识库。

用构造的输入逐条验证三件事：
1. 各 agent 的校验规则（app/agents/*.py 的 check）能发现该发现的问题；
2. 运行器（app/agents/runtime.py）的修改重试、终止与调用次数上限；
3. 编排（app/services/prescription_service.py）的各条分支：审核打回与复审、
   去掉不合适的条目、某一周降级为「维持」、结构不可用或模型服务报错时终止。

改了 app/agents/rules.py 里的规则或某个 agent 的校验之后跑一遍。

用法： uv run python -u scripts/check_agents.py
"""

from __future__ import annotations

import asyncio
import copy
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.agents import assemble, designer, planner, progression, reviewer, rules, runtime, summary  # noqa: E402
from app.llm import provider as llm  # noqa: E402
from app.schemas.record import HealthRecord  # noqa: E402
from app.services import prescription_service  # noqa: E402
from app.services.data_loader import find_student  # noqa: E402
from app.services.kb import context as kb_context  # noqa: E402

# 孙浩然：健康筛查通过
STUDENT_ID = "BJ2025040243"

CONTEXT = kb_context.offline()
FAILED: list[str] = []
PASSED = 0


def case(name: str, ok: bool, detail: Any = "") -> None:
    global PASSED
    if ok:
        PASSED += 1
        print(f"  ✓ {name}")
    else:
        FAILED.append(name)
        print(f"  ✗ {name}　{detail}")


def finds(name: str, check: rules.Check, *needles: str, fatal: bool = False) -> None:
    """校验结论里应包含这些说法；不给说法表示应当通过。"""
    found = "；".join(check.problems)
    ok = all(needle in found for needle in needles) and check.fatal == fatal and bool(needles) == bool(check.problems)
    case(name, ok, f"fatal={check.fatal}　{found}")


# ---------------------------------------------------------------------------
# 1. 各 agent 的校验规则
# ---------------------------------------------------------------------------


def skeleton(**weeks: dict[str, Any]) -> dict[str, Any]:
    """占位骨架（两个单元、每周三练；第 2 周增加剂量、第 3 周延长时长），按 w2={...} 的写法改某一周。"""
    plan = planner.mock(CONTEXT)
    for name, patch in weeks.items():
        plan["weeks"][int(name[1:]) - 1].update(patch)
    return plan


def check_plan(plan: dict[str, Any], limit: int = 90) -> rules.Check:
    return planner.check(plan, valid_ids=set(), limit_minutes=limit)


def check_rules() -> None:
    print("方案规划")
    finds("占位骨架通过", check_plan(skeleton()))
    finds("加训练日通过", check_plan(skeleton(w2={"progress": "加训练日", "add_day": {"day": "周六", "unit": "B"}})))
    finds("加训练日选了已是训练日的一天",
          check_plan(skeleton(w2={"progress": "加训练日", "add_day": {"day": "周一", "unit": "B"}})), "已经是训练日")
    finds("加训练日没写 add_day", check_plan(skeleton(w2={"progress": "加训练日"})), "add_day 要写明")
    finds("延长时长一次加 15 分钟", check_plan(skeleton(w3={"minutes": {"A": 45}})), "一次最多加 10 分钟")
    finds("延长时长反而缩短", check_plan(skeleton(w3={"minutes": {"A": 25}})), "要比原来长")
    finds("延长时长没写 minutes", check_plan(skeleton(w3={"minutes": None})), "minutes 要写明")
    finds("延长后超过单次上限", check_plan(skeleton(), limit=30), "超过了单次 30 分钟的上限")
    finds("第 4 周加量", check_plan(skeleton(w4={"progress": "增加剂量"})), "progress 必须是「维持」")
    finds("第 4 周没写复测", check_plan(skeleton(w4={"change": "与上一周相同"})), "复测")
    finds("progress 不在枚举内", check_plan(skeleton(w2={"progress": "加量"})), "progress 只能是")
    finds("第 2 周又写起步", check_plan(skeleton(w2={"progress": "起步"})), "progress 只能是")
    finds("文字里出现单元与条目代号", check_plan(skeleton(w2={"change": "单元 A 的 A3 加 1 组"})), "单元 A、A3")
    finds("文字里提到材料来源", check_plan(skeleton(w2={"rationale": "摘录建议循序渐进"})), "摘录")

    plan = skeleton(w2={"progress": "提高强度"}, w3={"progress": "提高强度", "minutes": None})
    finds("连升两档到中等强度通过", check_plan(plan))
    case("强度逐周推出", [frame["intensity_level"] for frame in planner.frames(plan, 90)]
         == ["低强度", "中低强度", "中等强度", "中等强度"])

    plan = skeleton()
    plan["units"].append({"key": "C", "theme": "柔韧", "focus": "占位", "minutes": 20})
    finds("单元没排进任何一周", check_plan(plan), "都没有排进训练日")
    plan = skeleton(w2={"progress": "加训练日", "add_day": {"day": "周六", "unit": "C"}})
    plan["units"].append({"key": "C", "theme": "柔韧", "focus": "占位", "minutes": 40})
    finds("新增单元比上周最长的一次还长", check_plan(plan), "超过了上一周最长的一次")
    plan = skeleton()
    plan["weeks"][1]["evidence_ids"] = ["E99"]
    finds("引用了没交给它的编号", check_plan(plan), "没有交给你的编号：E99")

    plan = skeleton()
    plan["weeks"] = plan["weeks"][:3]
    finds("只有 3 周（结构）", check_plan(plan), "恰好 4 条", fatal=True)
    plan = skeleton()
    plan["weeks"][0]["schedule"] = {"周一": "Z"}
    finds("日历用了未定义的单元（结构）", check_plan(plan), "没有定义的单元", fatal=True)
    plan = skeleton()
    plan["weeks"][0]["schedule"] = dict.fromkeys(rules.WEEKDAYS, "A")
    finds("7 天全练（结构）", check_plan(plan), "每周不超过 6 天", fatal=True)
    plan = skeleton()
    plan["units"][0]["minutes"] = 120
    finds("单元时长超上限（结构）", check_plan(plan), "minutes 应是 1 到 90", fatal=True)

    plan = skeleton(w2={"progress": "加训练日", "add_day": None})
    check_plan(plan)
    frames = planner.frames(plan, 90)
    case("参数不合规的一周按「维持」推，后面照常",
         frames[1]["progress"] == "维持" and frames[1]["change"] == "与上一周相同" and frames[2]["progress"] == "延长时长")
    plan = skeleton()
    check_plan(plan)
    planner.degrade(plan, 3)
    frames = planner.frames(plan, 90)
    case("第 3 周降级后第 4 周的时长跟着回落",
         [frame["progress"] for frame in frames] == ["起步", "增加剂量", "维持", "维持"]
         and frames[3]["minutes"] == {"A": 30, "B": 30} and "复测" in frames[3]["change"])

    print("课次设计")
    plan = skeleton()
    check_plan(plan)
    frames = planner.frames(plan, 90)
    specs = planner.used_units(plan, frames)

    def check_design(design: dict[str, Any]) -> rules.Check:
        return designer.check(design, units=specs, week_frames=frames, context=CONTEXT, valid_ids=set())

    good = designer.mock(specs, frames, CONTEXT)
    finds("占位课次通过", check_design(copy.deepcopy(good)))
    design = copy.deepcopy(good)
    design["units"][0]["blocks"][1]["minutes"] = 30
    finds("三部分分钟数之和对不上", check_design(design), "应等于给定的时长 30 分钟")
    design = copy.deepcopy(good)
    design["units"][0]["blocks"][1]["items"][0]["dosage"] = "3 组 × 8 次"
    finds("起步 3 组", check_design(design), "不超过 2 组")
    design = copy.deepcopy(good)
    design["units"][0]["blocks"][1]["items"][0]["dosage"] = ""
    finds("没写剂量", check_design(design), "没有写剂量")
    design = copy.deepcopy(good)
    design["units"][0]["blocks"][1]["items"] = [{"name": f"动作{index}", "dosage": "1 组"} for index in range(7)]
    finds("一个单元的条目超过 6 个", check_design(design), "每个单元不超过 6 个")
    design = copy.deepcopy(good)
    design["units"] = design["units"][:1]
    finds("缺一个单元（结构）", check_design(design), "缺少单元 B", fatal=True)
    design = copy.deepcopy(good)
    design["units"][0]["blocks"] = design["units"][0]["blocks"][1:]
    finds("缺热身（结构）", check_design(design), "必须依次是热身、主体、放松", fatal=True)
    design = copy.deepcopy(good)
    design["units"][0]["blocks"][2]["items"] = []
    finds("放松部分没内容（结构）", check_design(design), "放松部分没有安排内容", fatal=True)

    print("周进阶")
    check_design(good)
    units = {unit["key"]: unit for unit in good["units"]}
    units["A"]["blocks"][1]["items"] = [
        {"exercise_id": "", "name": name, "dosage": "2 组 × 8 次", "notes": "", "evidence_ids": [], "verified": True}
        for name in ("深蹲", "俯卧撑", "卷腹")
    ]
    first, second, third = frames[0], frames[1], frames[2]

    def check_patch(patch: dict[str, Any], frame: dict[str, Any] = second, previous: dict[str, Any] = first,
                    content: dict[str, Any] = units) -> rules.Check:
        return progression.check(patch, frame=frame, previous=previous, units=content)

    def adjust(*pairs: tuple[str, str], change: str = "力量训练的深蹲每组加 2 次") -> dict[str, Any]:
        return {"change": change, "adjustments": [{"ref": ref, "dosage": dosage} for ref, dosage in pairs]}

    finds("占位补丁通过", check_patch(progression.mock(second, units)))
    finds("代号不存在", check_patch(adjust(("Z9", "1 组"))), "代号不存在")
    finds("一次加 2 组", check_patch(adjust(("A2", "4 组 × 8 次"))), "一周最多加 1 组")
    finds("丢了组数写法", check_patch(adjust(("A2", "10 次"))), "不要丢掉组数")
    finds("一次训练改 3 条",
          check_patch(adjust(("A2", "2 组 × 10 次"), ("A3", "2 组 × 10 次"), ("A4", "2 组 × 10 次"))), "最多调整 2 个")
    finds("与上一周一样不算调整", check_patch(adjust(("A2", "2 组 × 8 次"))), "至少要调整 1 个条目")
    finds("change 为空", check_patch(adjust(("A2", "2 组 × 10 次"), change="")), "change 要用一句话")
    finds("文字带代号", check_patch(adjust(("A2", "2 组 × 10 次"), change="A2 加 2 次")), "系统内部的叫法")
    staged = progression.lengthen(units, third, second)
    case("加长的分钟数加在主体部分，不改原来那份",
         rules.unit_minutes(staged["A"]) == 35 and rules.unit_minutes(units["A"]) == 30
         and staged["A"]["blocks"][1]["minutes"] == units["A"]["blocks"][1]["minutes"] + 5)
    finds("加长的训练没有延长任何条目", check_patch(adjust(("B2", "2 组 × 10 次")), third, second, staged), "加长了 5 分钟")
    patch = {"change": "深蹲每组加 2 次", "adjustments": [{"ref": "A2", "dosage": "2 组 × 10 次", "notes": "慢一点"}]}
    check_patch(patch)
    after = progression.apply(units, patch, second)
    item = after["A"]["blocks"][1]["items"][0]
    case("补丁只改指定条目，不动原来那份",
         item["dosage"] == "2 组 × 10 次" and item["notes"] == "慢一点"
         and units["A"]["blocks"][1]["items"][0]["dosage"] == "2 组 × 8 次"
         and after["A"]["blocks"][1]["items"][1] == units["A"]["blocks"][1]["items"][1])

    print("安全审核")
    contents = list(units.values())
    placeholder = reviewer.mock(contents, plan["cautions"], CONTEXT)
    finds("占位意见通过", reviewer.check(copy.deepcopy(placeholder), units=contents, valid_ids=set()))
    case("占位意见只给第一个单元的第一个主体条目挂风险", [risk["ref"] for risk in placeholder["item_risks"]] == ["A2"])
    finds("没有风险的处方可以一条都不写",
          reviewer.check({"issues": [], "item_risks": []}, units=contents, valid_ids=set()))
    finds("代号不存在",
          reviewer.check({"issues": [{"ref": "Q1", "problem": "占位"}],
                          "item_risks": [{"ref": "Q2", "level": "中", "reason": "占位", "action": "占位"}]},
                         units=contents, valid_ids=set()),
          "issues 的 ref", "Q1", "item_risks 的 ref", "Q2")
    review = {
        "issues": [{"ref": "A3", "problem": "占位", "suggestion": "占位"}],
        "item_risks": [
            {"ref": "a2", "level": "严重", "reason": "占位", "action": "占位", "evidence_ids": ["E1", "E7"]},
            {"ref": "A2", "level": "低", "reason": "同一个条目的第二条", "action": "占位"},
            {"ref": "A3", "level": "中", "reason": "已经列进 issues", "action": "占位"},
            {"ref": "A4", "level": "中", "reason": "只写了风险", "action": ""},
            {"ref": "B1", "level": "", "reason": "", "action": ""},
        ],
        "forbidden_or_limited": [{"target": "跳跃", "restriction": "禁止（前两周）", "reason": "占位"}],
    }
    finds("等级不在高中低、缺应对措施、引用了没交给它的编号",
          reviewer.check(review, units=contents, valid_ids={"E1"}), "level 只能是", "怎么避免", "E7")
    limit = review["forbidden_or_limited"][0]
    case("运动禁忌的取值归一", limit["restriction"] == "禁止" and limit["source"] == "安全")
    case("每个条目至多一条风险；列进 issues 的、什么都没写的不留",
         [risk["ref"] for risk in review["item_risks"]] == ["A2", "A4"]
         and review["item_risks"][0]["evidence_ids"] == ["E1"], review["item_risks"])
    reviewed = copy.deepcopy(contents)
    reviewer.attach_risks(reviewed, review["item_risks"])
    items = [item for unit in reviewed for block in unit["blocks"] for item in block["items"]]
    case("风险挂到条目上，其余条目没有",
         items[1]["risk"] == {"level": "严重", "reason": "占位", "action": "占位", "evidence_ids": ["E1"]}
         and [index for index, item in enumerate(items) if "risk" in item] == [1, 3])

    print("处方总述")
    values = {"frequency": "每周 3 天", "time": "单次 30 分钟", "volume": "每周 90 分钟"}
    result = summary.mock(CONTEXT)
    finds("占位总述通过（没有摘录时不要求引用）", summary.check(result, values=values, valid_ids=set()))
    case("频率、时间、总量的取值由代码写入", result["fitt_vp"]["frequency"]["value"] == "每周 3 天")
    finds("有摘录时六项都要引用", summary.check(summary.mock(CONTEXT), values=values, valid_ids={"E1"}), "没有引用摘录")
    result = summary.mock(CONTEXT)
    result["intensity_control"]["target_hr_zone"] = {"lower": 150, "upper": 140}
    finds("心率区间上下限颠倒", summary.check(result, values=values, valid_ids=set()), "lower 小于 upper")
    finds("缺 intensity_control（结构）", summary.check({"fitt_vp": {}}, values=values, valid_ids=set()), "两个对象",
          fatal=True)
    week_units = [{key: copy.deepcopy(units[key]) for key in ("A", "B")} for _ in frames]
    case("频率、时间、总量按周计划算出",
         summary.fact_values(frames, week_units) == {"frequency": "每周 3 天", "time": "单次 30 分钟", "volume": "每周 90 分钟"})

    print("总闸")
    weekly = assemble.weekly_plan(frames, week_units)
    case("组装出的周计划周一到周日齐全",
         all([day["day"] for day in week["days"]] == list(rules.WEEKDAYS) for week in weekly))
    weekly[2]["intensity_level"] = "中等强度"
    weekly[2]["days"][1].update(
        {"is_training_day": True, "total_minutes": 30, "blocks": copy.deepcopy(weekly[2]["days"][0]["blocks"])}
    )
    problems = rules.validate_payload({"weekly_plan": weekly}, context=CONTEXT, age=13)
    case("同一周提高两项、强度一次升两档",
         any("同时提高了" in problem for problem in problems) and any("一周最多提高 1 档" in problem for problem in problems),
         problems)


# ---------------------------------------------------------------------------
# 2. 运行器
# ---------------------------------------------------------------------------


class Replay(llm.BaseProvider):
    """按顺序回放事先写好的输出；条目是异常时抛出它。"""

    name = "mock"

    def __init__(self, outputs: list[Any]) -> None:
        self.outputs = list(outputs)
        self.prompts: list[str] = []

    async def stream(self, system: str, user: str, *, mock: Any = None):
        self.prompts.append(user)
        output = self.outputs.pop(0)
        if isinstance(output, Exception):
            raise output
        yield ("text", output)


def _by_flag(payload: dict[str, Any]) -> rules.Check:
    return rules.Check(payload.get("problems", []), fatal=payload.get("fatal", False))


async def _run(outputs: list[Any], budget: runtime.CallBudget | None = None) -> tuple[runtime.AgentRun, list[str], list[str]]:
    llm._provider = Replay(outputs)
    run = runtime.AgentRun(planner.AGENT, "BASE", check=_by_flag, mock=dict, budget=budget or runtime.CallBudget())
    states = [payload["state"] async for kind, payload in run.stream() if kind == "agent"]
    return run, states, llm._provider.prompts


async def check_runtime() -> None:
    print("运行器")
    run, states, prompts = await _run(['{"problems": ["第3周同时提高两项"]}', '{"ok": 1}'])
    case("校验不过：带着上一次的输出和问题清单重试",
         run.payload == {"ok": 1} and run.attempts == 2 and states == ["start", "retry", "done"]
         and "第3周同时提高两项" in prompts[1] and '{"problems"' in prompts[1])
    run, _states, prompts = await _run(['{"a": [1, 2', '{"ok": 1}'])
    case("输出被截断：要求压缩表述后重试", run.payload == {"ok": 1} and "截断" in prompts[1])
    run, _states, prompts = await _run(["不是 JSON", '{"ok": 1}'])
    case("无法解析：重试", run.payload == {"ok": 1} and "无法解析" in prompts[1])
    run, _states, _prompts = await _run(['{"problems": ["a", "b"]}', '{"problems": ["a"]}', '{"problems": ["a", "b", "c"]}'])
    case("三次都有问题：取问题最少的一次继续", run.payload == {"problems": ["a"]} and run.problems == ["a"] and not run.error)
    run, states, _prompts = await _run(['{"problems": ["缺周"], "fatal": true}'] * 3)
    case("结构不可用：三次后终止", run.payload is None and "缺周" in run.error and states[-1] == "failed")
    run, _states, _prompts = await _run([llm.LLMServiceError("模型服务限流或额度已用尽：429"), '{"ok": 1}'])
    case("模型服务报错：立即终止，不重试", run.service_error and run.attempts == 1 and "429" in run.error)
    budget = runtime.CallBudget(2)
    first, _states, _prompts = await _run(['{"problems": ["a"], "fatal": true}'] * 3, budget)
    second, _states, _prompts = await _run(['{"ok": 1}'], budget)
    case("全流程调用次数上限", first.attempts == 2 and second.attempts == 0 and "调用次数已达上限" in second.error)


# ---------------------------------------------------------------------------
# 3. 编排
# ---------------------------------------------------------------------------

_ROLES = {"方案规划": "planner", "课次设计": "designer", "安全审核": "reviewer", "周进阶": "progression", "处方总述": "summary"}


class Scripted(llm.BaseProvider):
    """默认输出各 agent 的占位结果；script[(agent, 第几次调用)] 可以改写这次的输出或抛出异常。"""

    name = "mock"  # 结果不落盘

    def __init__(self, script: dict[tuple[str, int], Any]) -> None:
        self.script = script
        self.calls: list[str] = []

    async def stream(self, system: str, user: str, *, mock: Any = None):
        agent = next(key for name, key in _ROLES.items() if f"「{name}」" in system.split("\n")[0])
        self.calls.append(agent)
        step = self.script.get((agent, self.calls.count(agent)))
        if isinstance(step, Exception):
            raise step
        output = step(mock()) if step else mock()
        yield ("text", output if isinstance(output, str) else json.dumps(output, ensure_ascii=False))


async def _generate(script: dict[tuple[str, int], Any]) -> tuple[list[str], list[tuple[str, str, str]], Any, str]:
    llm._provider = Scripted(script)
    record = HealthRecord.model_validate(find_student(STUDENT_ID))
    events: list[tuple[str, str, str]] = []
    result, error = None, ""
    async for kind, payload in prescription_service.stream_prescription(record):
        if kind == "agent":
            events.append((payload["key"], payload["label"], payload["state"]))
        elif kind == "result":
            result = payload
        elif kind == "error":
            error = payload
    return llm._provider.calls, events, result, error


def _issue(ref: str):
    def step(payload: dict[str, Any]) -> dict[str, Any]:
        payload["issues"] = [{"ref": ref, "problem": "对膝关节冲击大", "suggestion": "换成低冲击的同类练习"}]
        return payload

    return step


def _main_items(*names: str):
    def step(payload: dict[str, Any]) -> dict[str, Any]:
        minutes = 18 // len(names)
        payload["units"][0]["blocks"][1]["items"] = [
            {"exercise_id": "", "name": name, "dosage": f"{minutes} 分钟", "notes": "", "evidence_ids": []} for name in names
        ]
        return payload

    return step


def _no_adjustments(payload: dict[str, Any]) -> dict[str, Any]:
    payload["adjustments"] = []
    return payload


def _main_names(result: Any) -> list[str]:
    return [item.name for item in result.weekly_plan[0].days[0].blocks[1].items]


def _risky(result: Any, week: int = 0) -> list[str]:
    """某一周里带风险提示的条目名称（按出现顺序，不去重）。"""
    return [item.name for day in result.weekly_plan[week].days for block in day.blocks for item in block.items if item.risk]


async def check_pipeline() -> None:
    print("编排")

    async def offline(_record: dict[str, Any]) -> Any:
        return kb_context.offline()

    prescription_service.kb_context.load = offline  # 不连知识库

    calls, _events, result, error = await _generate({})
    case("正常路径：6 次调用，没有遗留问题",
         calls == ["planner", "designer", "reviewer", "progression", "progression", "summary"] and not result.check_notes
         and not result.check_notice, (calls, error))
    first_day = result.weekly_plan[0].days[0]
    risk = first_day.blocks[1].items[0].risk
    case("审核写的风险挂在动作上，四周都带着；其余动作没有",
         risk is not None and risk.level == "中" and risk.action == "配置真实模型后重新生成"
         and all(item.risk is None for block in (first_day.blocks[0], first_day.blocks[2]) for item in block.items)
         and all(_risky(result, week) and set(_risky(result, week)) == {first_day.blocks[1].items[0].name}
                 for week in range(4)),
         [_risky(result, week) for week in range(4)])

    _calls, _events, result, _error = await _generate({("reviewer", 1): _issue("A2"), ("designer", 2): _main_items("快走")})
    names = [step.name for step in result.pipeline]
    case("审核打回 → 课次设计修改 → 复审通过",
         names[:5] == ["方案规划", "课次设计", "安全审核", "课次设计（按审核意见修改）", "安全审核（复审）"]
         and _main_names(result) == ["快走"] and not result.check_notes, names)
    case("风险以复审的意见为准，挂在修改后的动作上", set(_risky(result)) == {"快走"}, _risky(result))

    script = {("designer", n): _main_items("慢跑", "跳绳") for n in (1, 2)} | {("reviewer", n): _issue("A2") for n in (1, 2)}
    _calls, _events, result, _error = await _generate(script)
    case("复审仍指出同一条目：从计划里去掉并留档，不挂风险、不另给内容核对提示",
         _main_names(result) == ["跳绳"] and not _risky(result)
         and any("已从「力量与核心」中去掉" in note for note in result.check_notes)
         and not result.check_notice, result.check_notes)

    _calls, _events, result, _error = await _generate({("reviewer", n): _issue("A2") for n in (1, 2)})
    risk = result.weekly_plan[0].days[0].blocks[1].items[0].risk
    case("被指出的是该部分唯一的条目：保留，问题写成这个动作的风险提示",
         _main_names(result) == ["慢跑"] and risk is not None
         and (risk.reason, risk.action) == ("对膝关节冲击大", "换成低冲击的同类练习"), risk)

    _calls, events, result, _error = await _generate({("progression", n): _no_adjustments for n in (1, 2, 3)})
    weeks = result.weekly_plan
    case("第 2 周的进阶三次都没给出调整：降级为「维持」，第 3 周照常",
         [week.progress for week in weeks] == ["起步", "维持", "延长时长", "维持"] and weeks[1].change == "与上一周相同"
         and weeks[2].session_minutes == 35 and ("progression", "第 2 周", "skip") in events
         and any("第2周的「增加剂量」没能落到具体剂量上" in note for note in result.check_notes), result.check_notes)

    _calls, _events, result, _error = await _generate({("progression", n): (lambda _payload: "不是 JSON") for n in (2, 3, 4)})
    weeks = result.weekly_plan
    case("第 3 周的进阶拿不到可解析的输出：降级，第 4 周时长与 FITT 取值跟着回落",
         [week.progress for week in weeks] == ["起步", "增加剂量", "维持", "维持"]
         and [week.session_minutes for week in weeks] == [30, 30, 30, 30] and "复测" in weeks[3].change
         and result.fitt_vp.time.value == "单次 30 分钟" and result.fitt_vp.volume.value == "每周 90 分钟")

    def bad_week(payload: dict[str, Any]) -> dict[str, Any]:
        payload["weeks"][1].update({"progress": "加训练日", "add_day": {"day": "周一", "unit": "A"}})
        return payload

    calls, _events, result, _error = await _generate({("planner", n): bad_week for n in (1, 2, 3)})
    case("骨架第 2 周的参数三次都不合规：该周按「维持」，问题留档，页面给一条内容核对提示",
         calls.count("planner") == 3 and result.weekly_plan[1].progress == "维持"
         and result.weekly_plan[2].progress == "延长时长" and any("已经是训练日" in note for note in result.check_notes)
         and "自动核对" in result.check_notice)

    def short(payload: dict[str, Any]) -> dict[str, Any]:
        return {**payload, "weeks": payload["weeks"][:2]}

    calls, _events, result, error = await _generate({("planner", n): short for n in (1, 2, 3)})
    case("骨架结构三次都不可用：终止", result is None and "恰好 4 条" in error and calls == ["planner"] * 3, error)

    calls, _events, result, error = await _generate({("designer", 1): llm.LLMServiceError("模型服务限流或额度已用尽：429")})
    case("模型服务报错：立即终止", result is None and "429" in error and calls == ["planner", "designer"], error)

    _calls, _events, result, error = await _generate({("reviewer", n): (lambda _payload: "坏输出") for n in (1, 2, 3)})
    case("安全审核拿不到可用输出：终止，不放行没审过的处方", result is None and "安全审核" in error, error)


async def main() -> int:
    check_rules()
    await check_runtime()
    await check_pipeline()
    print(f"\n通过 {PASSED} 项，失败 {len(FAILED)} 项" + ("：" + "、".join(FAILED) if FAILED else ""))
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
