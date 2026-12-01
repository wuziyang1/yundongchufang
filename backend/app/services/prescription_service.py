"""处方生成服务：原始健康档案 → 一人一策运动处方（4 周计划）。

处方由五个 agent 依次完成（见 app/agents），这里是编排：控制流由代码决定，模型调用串行。

    [代码] 运动前健康筛查 → 知识库检索
    ① 方案规划   目标、需要避开的内容、训练单元、4 周骨架
    ② 课次设计   每个训练单元的动作与起步剂量
    ③ 安全审核   对照动作的完整说明逐条核对；必须修改的打回 ② 一次并复审
    ④ 周进阶     第 2—4 周逐周推进：维持、加训练日由代码沿用已有内容，其余由模型出剂量补丁
    ⑤ 处方总述   FITT-VP 六项与强度监测
    [代码] 展开成每日课表、回填依据链路、过总闸

专业依据全部来自知识库（Milvus）：体测成绩由代码按国标评分表查表，频率、强度、时间等决定
依据按主题检索到的权威资料摘录，动作只能从知识库训练手册的练习条目里选。每个 agent 只拿到
与它的决定相关的材料，并在每个决定上写明依据的条目编号，由代码核对。

每一步的输出各自校验、各自修改，不必整份重来：
- 结构不可用（骨架缺周、缺单元内容、拿不到可解析的输出）或模型服务报错：终止并说明原因；
- 某一周的进阶没能落到剂量上：这一周改为「维持」，后面几周接着往下推；
- 复审仍被指出的条目、不在目录里的动作：从计划里去掉；
- 其余试完仍没修好的问题记入 check_notes，随处方交给审核人，页面上给一条内容核对提示。

知识库不可用时不生成处方（mock 模式离线联调除外）：处方必须有依据，不退回只靠模型记忆。
筛查不通过直接返回筛查结论（app/services/screening.py），不检索知识库，也不调用模型。
"""

from __future__ import annotations

import copy
from collections.abc import AsyncIterator
from functools import partial
from typing import Any

from pydantic import ValidationError

from app.agents import assemble, designer, materials, planner, progression, reviewer, rules, summary
from app.agents.runtime import AgentRun, CallBudget
from app.llm.provider import get_provider
from app.schemas.record import HealthRecord
from app.services.data_loader import save_prescription_result
from app.services.kb import context as kb_context
from app.services.kb.context import KnowledgeContext
from app.services.kb.store import KnowledgeBaseUnavailable
from app.services.screening import check_screening

# NL 为空时按年级估算年龄，用于单次时长上限与 prompt 提示
_GRADE_AGE = {
    "初一": 13, "初二": 14, "初三": 15,
    "七年级": 13, "八年级": 14, "九年级": 15,
    "高一": 16, "高二": 17, "高三": 18,
    "一年级": 7, "二年级": 8, "三年级": 9,
    "四年级": 10, "五年级": 11, "六年级": 12,
}


def parse_age(record: HealthRecord) -> int | None:
    """从原始档案解析年龄：NL 字段优先，空值按年级估算。"""
    try:
        return int(float((record.physical_exam.NL or "").strip()))
    except ValueError:
        pass
    grade = (record.physical_exam.SCHOOL_GRADE or record.fitness_test.NJ or "").strip()
    for token, age in _GRADE_AGE.items():
        if token in grade:
            return age
    return None


def _retrieval_summary(context: KnowledgeContext) -> str:
    gaps = len(context.gaps)
    mode = "" if context.retrieval_mode != "dense" else "（重排不可用，已降级为向量相似度把关）"
    return (
        f"知识库检索完成：{len(context.topics)} 个主题，命中 {len(context.evidence)} 条权威资料摘录"
        f"{f'，{gaps} 个主题知识库未覆盖' if gaps else ''}；"
        f"国标评分 {len(context.facts)} 项，可选动作 {len(context.candidates)} 个{mode}"
    )


def _settle_issues(units: list[dict[str, Any]], issues: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """打回修改之后仍被安全审核指出的条目：能去掉的从计划里去掉，返回（风险提示, 留档说明）。

    所在的那一部分只有它一个条目时去不掉，留在计划里并提示先确认。
    """
    refs = rules.item_refs(units)
    risk_notes: list[dict[str, Any]] = []
    notes: list[str] = []
    for issue in issues:
        unit, item = refs[issue["ref"]]
        block = next(block for block in unit["blocks"] if any(entry is item for entry in block["items"]))
        if len(block["items"]) > 1:
            block["items"] = [entry for entry in block["items"] if entry is not item]
            risk_notes.append(
                {"level": "中", "item": f"已去掉「{item['name']}」", "reason": issue["problem"],
                 "action": "这个练习不适合当前情况，已从计划中去掉，其余内容照常进行", "evidence_ids": []}
            )
            notes.append(f"安全审核指出「{item['name']}」不合适（{issue['problem']}），修改后仍未解决，已从「{unit['theme']}」中去掉")
        else:
            risk_notes.append(
                {"level": "中", "item": f"「{item['name']}」需先确认", "reason": issue["problem"],
                 "action": issue["suggestion"] or "执行前请体育教师确认是否适合，或换成同类的其他练习", "evidence_ids": []}
            )
            notes.append(f"安全审核指出「{item['name']}」不合适（{issue['problem']}），修改后仍未解决；它是该部分唯一的条目，未去掉")
    return risk_notes, notes


async def stream_prescription(
    record: HealthRecord,
) -> AsyncIterator[tuple[str, Any]]:
    """流式生成处方。

    筛查不通过时只产出 ("screening", ScreeningBlock) 就结束。否则产出：
    ("status", 说明) 进度；("agent", 状态) 某个 agent 开始 / 修改重试 / 完成 / 失败 / 跳过；
    ("thinking", {agent, name, text}) 与 ("token", {agent, name, text}) 模型的思考与输出片段；
    最后产出 ("result", PrescriptionResult) 或 ("error", 说明)。
    """
    block = check_screening(record.model_dump())
    if block is not None:
        yield ("screening", block)
        return

    yield ("status", "正在生成运动处方")
    provider = get_provider()
    view = record.to_prompt_dict()
    age = parse_age(record)
    limit = rules.max_minutes(age)

    yield ("status", "正在检索知识库")
    try:
        context = await kb_context.load(view)
    except KnowledgeBaseUnavailable as exc:
        if provider.name != "mock":
            yield ("error", f"知识库不可用，无法生成有依据的处方：{exc}")
            return
        # mock 模式只为离线联调页面：没有知识库也放行，结果里不带任何依据
        context = kb_context.offline()
    if context.available:
        yield ("status", _retrieval_summary(context))

    budget = CallBudget()
    trace: list[dict[str, Any]] = []
    notes: list[str] = []  # 各步试完仍没修好的问题：留档，并在页面上给一条内容核对提示
    handled: list[str] = []  # 代码已经处理掉的问题（去掉条目、某一周改为维持）：只留档

    # ① 方案规划 ---------------------------------------------------------
    run = AgentRun(
        planner.AGENT,
        planner.build_prompt(record=view, age=age, context=context, limit_minutes=limit),
        check=partial(planner.check, valid_ids=materials.citable(context, planner.TOPICS), limit_minutes=limit),
        mock=partial(planner.mock, context),
        budget=budget,
    )
    async for event in run.stream():
        yield event
    trace.append(run.trace())
    if run.error:
        yield ("error", f"处方生成失败：{run.error}")
        return
    plan = run.payload
    notes += run.problems
    week_frames = planner.frames(plan, limit)
    unit_specs = planner.used_units(plan, week_frames)

    # ② 课次设计 ---------------------------------------------------------
    design_prompt = designer.build_prompt(plan=plan, week_frames=week_frames, record=view, age=age, context=context)
    design_args: dict[str, Any] = {
        "check": partial(
            designer.check,
            units=unit_specs,
            week_frames=week_frames,
            context=context,
            valid_ids=materials.citable(context, designer.TOPICS),
        ),
        "mock": partial(designer.mock, unit_specs, week_frames, context),
        "budget": budget,
    }
    run = AgentRun(designer.AGENT, design_prompt, **design_args)
    async for event in run.stream():
        yield event
    trace.append(run.trace())
    if run.error:
        yield ("error", f"处方生成失败：{run.error}")
        return
    contents: list[dict[str, Any]] = run.payload["units"]
    design_problems = run.problems

    # ③ 安全审核：必须修改的条目打回课次设计一次，再复审 ---------------------
    review_ids = materials.citable(context, reviewer.TOPICS)

    def review_run(units: list[dict[str, Any]], *, revised: list[str] | None = None) -> AgentRun:
        return AgentRun(
            reviewer.AGENT,
            reviewer.build_prompt(
                units=units, week_frames=week_frames, cautions=plan["cautions"], record=view, age=age,
                context=context, revised=revised,
            ),
            check=partial(reviewer.check, units=units, valid_ids=review_ids),
            mock=partial(reviewer.mock, plan["cautions"], context),
            budget=budget,
            label="复审" if revised else "",
        )

    run = review_run(contents)
    async for event in run.stream():
        yield event
    trace.append(run.trace())
    if run.error:
        yield ("error", f"处方生成失败：{run.error}")
        return
    review = run.payload
    review_problems = run.problems

    extra_risks: list[dict[str, Any]] = []
    if review["issues"]:
        refs = rules.item_refs(contents)
        raised = [f"「{refs[issue['ref']][1]['name']}」：{issue['problem']}" for issue in review["issues"]]
        revise = AgentRun(
            designer.AGENT,
            designer.build_revision_prompt(design_prompt, contents, review["issues"]),
            label="按审核意见修改",
            **design_args,
        )
        async for event in revise.stream():
            yield event
        trace.append(revise.trace())
        if revise.service_error:
            yield ("error", f"处方生成失败：{revise.error}")
            return
        if not revise.error:
            contents = revise.payload["units"]
            design_problems = revise.problems
            run = review_run(contents, revised=raised)
            async for event in run.stream():
                yield event
            trace.append(run.trace())
            if run.error:
                yield ("error", f"处方生成失败：{run.error}")
                return
            review = run.payload
            review_problems = run.problems
        # 修改没有成功时 review 仍是第一轮的意见：其中的条目同样按「仍未解决」处理
        extra_risks, settled = _settle_issues(contents, review["issues"])
        handled += settled
    notes += design_problems + review_problems

    removed = designer.remove_off_list(contents, context)
    if removed:
        handled.append(f"以下动作不在可用动作目录中，已从计划中去掉：{'、'.join(removed)}")

    # ④ 周进阶：逐周往后推 -------------------------------------------------
    units = {unit["key"]: unit for unit in contents}  # 各单元到当前这一周为止的内容
    week_units: list[dict[str, dict[str, Any]]] = []
    changes: dict[int, str] = {}  # 周进阶写的「本周调整」，覆盖方案规划的设想
    while len(week_units) < rules.PLAN_WEEKS:
        frame = week_frames[len(week_units)]
        number = frame["week"]
        label = f"第 {number} 周"
        if frame["progress"] in rules.MODEL_PROGRESS:
            previous = week_frames[number - 2]
            staged = progression.lengthen(units, frame, previous)
            run = AgentRun(
                progression.AGENT,
                progression.build_prompt(
                    frame=frame, previous=previous, units=staged, limits=review["forbidden_or_limited"],
                    age=age, context=context,
                ),
                check=partial(progression.check, frame=frame, previous=previous, units=staged),
                mock=partial(progression.mock, frame, staged),
                budget=budget,
                label=label,
            )
            async for event in run.stream():
                yield event
            trace.append(run.trace())
            if run.service_error:
                yield ("error", f"处方生成失败：{run.error}")
                return
            if run.error or not run.payload["adjustments"]:
                # 这一周的进阶没能落到剂量上：改为「维持」，后面几周从它重新往下推
                planner.degrade(plan, number)
                week_frames = planner.frames(plan, limit)
                handled.append(f"第{number}周的「{frame['progress']}」没能落到具体剂量上，已改为与上一周相同")
                continue
            units = progression.apply(staged, run.payload, frame)
            changes[number] = run.payload["change"]
            notes += run.problems
        elif number > 1:
            message = (
                "新增 1 个训练日，各次训练的内容沿用已有安排"
                if frame["progress"] == rules.ADD_DAY
                else "与上一周相同，沿用上一周的内容"
            )
            yield (
                "agent",
                {"key": progression.AGENT.key, "name": progression.AGENT.name, "label": label, "state": "skip",
                 "message": message},
            )
        week_units.append({key: copy.deepcopy(units[key]) for key in dict.fromkeys(frame["schedule"].values())})
    week_frames = [{**frame, "change": changes.get(frame["week"], frame["change"])} for frame in week_frames]

    # ⑤ 处方总述 ---------------------------------------------------------
    values = summary.fact_values(week_frames, week_units)
    run = AgentRun(
        summary.AGENT,
        summary.build_prompt(week_frames=week_frames, week_units=week_units, values=values, age=age, context=context),
        check=partial(summary.check, values=values, valid_ids=materials.citable(context, summary.TOPICS, facts=False)),
        mock=partial(summary.mock, context),
        budget=budget,
    )
    async for event in run.stream():
        yield event
    trace.append(run.trace())
    if run.error:
        yield ("error", f"处方生成失败：{run.error}")
        return
    notes += run.problems

    # 组装 ---------------------------------------------------------------
    yield ("status", "正在组装处方并核对依据")
    payload = {
        "goals": plan["goals"],
        "fitt_vp": run.payload["fitt_vp"],
        "weekly_plan": assemble.weekly_plan(week_frames, week_units),
        "intensity_control": run.payload["intensity_control"],
        "risk_notes": [*review["risk_notes"], *extra_risks],
        "forbidden_or_limited": review["forbidden_or_limited"],
    }
    try:
        result = assemble.build(
            payload, record=record, context=context, age=age, trace=trace, notes=notes, handled=handled
        )
    except ValidationError as exc:
        yield ("error", f"处方结构校验失败：{exc.errors()[:3]}")
        return

    try:
        # mock 占位结果不落盘，避免覆盖 data/prescriptions 里真实模型生成的处方
        if provider.name != "mock":
            save_prescription_result(result.model_dump())
    except OSError:
        # 落盘只是旁路留档，磁盘问题不应中断处方返回
        pass

    yield ("result", result)
