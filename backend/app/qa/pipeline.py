"""报告问答：安全分流 → 只读查询 → 按需检索 → 生成或直接回答。"""

import asyncio
import json
import logging
import re
import time

from app.config import settings
from app.llm.provider import LLMError, get_provider
from app.qa import analysis, prompts, retriever, safety, tools
from app.qa.context import Question, Snapshot
from app.qa.tools import Arguments, Call, Clarify, Source
from app.services.kb.store import KnowledgeBaseUnavailable

logger = logging.getLogger(__name__)

CHANGE = re.compile(r"改处方|修改.{0,6}(计划|处方)|加练|(?:能|想|帮我|可以).{0,6}加量|换成|改到|替换|多练一|增加一组")
DISCOMFORT = re.compile(r"(我|现在|今天|刚才|运动时|跑完).{0,14}(疼|痛|不舒服|头晕|受伤|不适)")
TRAINING = re.compile(r"怎么练|练什么|怎么做|训练计划|加练|加量|推荐.*动作|可以.*运动|能不能练")
GENERAL_FALLBACK = re.compile(r"注意|怎么|为什么|为啥|好处|热身|拉伸|原理|区别|是什么|有什么用")
EXPLICIT_PLAN = re.compile(r"我的处方|计划里|第\s*[一二三四1-4]\s*周|周[一二三四五六日天]")
SEMANTIC = {"emergency": safety.EMERGENCY, "crisis": safety.CRISIS, "medical": safety.REFUSAL}


def _step(step_id: str, state: str, label: str, ms: int | None = None) -> dict:
    payload: dict = {"type": "step", "id": step_id, "state": state, "label": label}
    if ms is not None:
        payload["ms"] = ms
    return payload


def _describe_call(call: Call) -> str:
    args = call.arguments
    if call.name == "get_profile_detail":
        return f"查询体质画像（{args.indicator}）" if args.indicator else "查询体质画像（综合评价）"
    if call.name == "get_prescription_summary":
        return "查询处方总览"
    if call.name == "get_training_plan":
        parts = [f"第{args.week}周" if args.week else "", args.day, args.target]
        detail = "".join(p for p in parts if p)
        return f"查询训练安排（{detail}）" if detail else "查询训练安排"
    if call.name == "get_exercise_detail":
        return f"查询动作详情（{args.exercise}）"
    if call.name == "get_evidence":
        return f"核对原始依据（{args.ref}）"
    return "查询报告数据"


def _describe_route(plan: analysis.Analysis) -> str:
    if plan.tools:
        return "、".join(_describe_call(c) for c in plan.tools)
    if plan.query_type == "general_qa":
        return "通用健康科普"
    if plan.query_type == "change_request":
        return "修改处方请求"
    if plan.clarify:
        return "需要补充信息"
    return "问题理解完成"


def _filter_cited_sources(reply: str, sources: list[Source]) -> tuple[str, list[Source]]:
    """当存在多个来源且回答中明确引用了编号时，剔除未引用的噪音来源并重排编号。"""
    if len(sources) <= 1:
        return reply, sources
    cited = {int(n) for n in re.findall(r"\[(\d{1,6})\]", reply)}
    if not cited:
        return reply, sources
    kept_indices = [i for i in range(1, len(sources) + 1) if i in cited]
    if len(kept_indices) == len(sources):
        return reply, sources
    remap = {old: new for new, old in enumerate(kept_indices, 1)}
    new_reply = re.sub(r"\[(\d{1,6})\]", lambda m: f"[{remap[int(m[1])]}]", reply)
    return new_reply, [sources[i - 1] for i in kept_indices]


def finish(text: str, mode="answer", *, sources=(), domain="general", focus=None) -> dict:
    return {
        "type": "end", "mode": mode, "text": text,
        "sources": [s.model_dump(exclude_defaults=True) for s in sources],
        "disclaimer": safety.disclaimer(mode, domain),
        "focus": focus.model_dump(exclude_defaults=True) if focus else {},
    }


def _focused(plan: analysis.Analysis, focus: Arguments) -> Arguments:
    for name in ("get_exercise_detail", "get_training_plan", "get_profile_detail"):
        for call in plan.tools:
            if call.name == name and call.arguments.model_dump(exclude_defaults=True):
                return call.arguments
    return focus


def _training_limits(snapshot: Snapshot) -> list[str]:
    notes = [f"{x.get('target', '')} {x.get('restriction', '')}"
             for x in snapshot.rx.get("forbidden_or_limited", [])]
    notes.extend(snapshot.rx.get("intensity_control", {}).get("stop_signals", []))
    notes.append(snapshot.rx.get("check_notice", ""))
    return list(filter(None, notes))


def _records(snapshot: Snapshot, plan: analysis.Analysis, focus: Arguments) -> list[Source]:
    calls = list(plan.tools)
    if plan.query_type in ("personal_advice", "exercise_recommendation", "combined_analysis"):
        if snapshot.profile and not any(c.name == "get_profile_detail" for c in calls):
            calls.append(Call(name="get_profile_detail", arguments=Arguments(indicator=focus.indicator)))
        if snapshot.rx and not any(c.name == "get_prescription_summary" for c in calls):
            calls.append(Call(name="get_prescription_summary"))
    if plan.query_type.startswith("prescription") and not snapshot.rx:
        raise Clarify("目前没有可用的运动处方。可以先查看画像，或回到首页查看生成条件。")
    if plan.query_type == "profile_analysis" and not snapshot.profile:
        raise Clarify("目前没有可用的体质画像。")
    if not calls and plan.query_type in ("profile_analysis", "prescription_query", "prescription_analysis"):
        raise Clarify("请点选要了解的指标、训练日或动作。")
    records = []
    for call in calls:
        records.extend(tools.execute(snapshot.view, call, exam=snapshot.student.get("physical_exam")))
    if calls and not records:
        raise Clarify("当前报告中没有找到对应记录，请确认指标名称、周次或动作。")
    return records


async def _knowledge(snapshot: Snapshot, plan: analysis.Analysis, recommend: bool, related_dim: str = "") -> list[Source]:
    # 个人问题只用通用关键词查询，不将带有个人成绩的完整问句传给检索服务。
    query = plan.question if plan.query_type == "general_qa" and not plan.tools else plan.keywords
    if related_dim and related_dim not in query and related_dim not in plan.keywords:
        query = f"{query} {related_dim}".strip()
    if not snapshot.school or not query:
        return []
    kw = f"{plan.keywords} {related_dim}".strip() if (related_dim and related_dim not in plan.keywords) else plan.keywords
    found = await retriever.search(snapshot.masked(query), stage=snapshot.school,
                                   keywords=snapshot.masked(kw), english=snapshot.masked(plan.english),
                                   want_exercises=recommend, environment=snapshot.student.get("training_environment"))
    sources = []
    for hit in found.hits:
        prefix = "参考动作" if hit.chunk_type == "exercise" else "专业资料"
        label = f"{prefix} · {hit.doc_title} {hit.section} 第{hit.pages}页"
        sources.append(Source(kind="knowledge", label=label, text=hit.content))
    return sources


def _direct(records: list[Source], question: str, plan: analysis.Analysis) -> str:
    if len(records) != 1:
        return ""
    row = records[0]
    if row.day and plan.query_type == "prescription_query" and re.search(r"多久|多长|几分钟|多少分钟", question):
        phase = re.search("热身|主体|放松", question)
        if phase:
            return next((s.split("：")[0] for s in row.text.splitlines()
                         if s.startswith(phase[0]) and "分钟" in s.split("：")[0]), "")
        if not re.search("动作|每项|分别|每个|每组", question):
            return row.text.splitlines()[0]
    if row.indicator and re.search(r"多少分|得了几分|怎么算的|多少秒", question):
        return row.text
    return ""


async def answer(snapshot: Snapshot, body: Question):
    t_start = time.perf_counter()
    route_ms = rag_ms = gen_ms = 0
    question = snapshot.masked(body.question)
    verdict = safety.screen(question)
    if verdict:
        yield finish(safety.template(verdict), verdict)
        return
    summary = snapshot.summary(body.focus)
    summary["可检索专业知识库"] = settings.qa_rag_enabled
    history = [{"role": m.role, "content": snapshot.masked(m.content)} for m in body.history]
    offline = settings.llm_offline
    local_fact = analysis.report_fact(question, body.focus, summary) if not body.quick_action else None
    if body.quick_action:
        plan = analysis.quick_action_plan(body.quick_action, question, body.focus)
    elif local_fact:
        plan = local_fact
    elif offline:
        plan = analysis.offline(question, body.focus, summary)
    else:
        yield _step("route", "running", "正在理解问题…")
        t_route = time.perf_counter()
        try:
            routing_context = dict(summary)
            focus = body.focus
            reference_action = ("indicator_score" if focus.indicator else "exercise_detail" if focus.exercise
                                else "day_plan" if focus.day else "week_plan" if focus.week else None)
            if reference_action:
                try:
                    reference = analysis.quick_action_plan(reference_action, question, focus)
                    rows = _records(snapshot, reference, focus)
                except Clarify:
                    rows = []
                if rows:
                    routing_context["用户引用的报告片段"] = rows[0].text[:300]
            context = snapshot.masked(json.dumps(routing_context, ensure_ascii=False))
            route = analysis.analyze if settings.qa_routing == "json" else analysis.analyze_native
            plan = await route(question, history, snapshot.stage, context)
            route_ms = int((time.perf_counter() - t_route) * 1000)
            yield _step("route", "done", _describe_route(plan), route_ms)
        except (LLMError, TimeoutError, ValueError) as exc:
            route_ms = int((time.perf_counter() - t_route) * 1000)
            verdict = safety.screen_loose(question)
            if verdict:
                yield _step("route", "done", "触发安全提示", route_ms)
                yield finish(safety.template(verdict), verdict)
                return
            fallback = analysis.offline(question, body.focus, summary)
            if fallback.tools or fallback.clarify or fallback.query_type == "change_request":
                plan = fallback
                yield _step("route", "done", _describe_route(plan), route_ms)
            elif not EXPLICIT_PLAN.search(question) and GENERAL_FALLBACK.search(question):
                plan = analysis.Analysis(intent="health", question=question, query_type="general_qa", need_rag=False)
                yield _step("route", "done", "通用健康科普", route_ms)
            elif isinstance(exc, TimeoutError):
                yield _step("route", "error", "理解问题超时", route_ms)
                yield finish("理解问题超时，请重试。查询报告时也可以从具体卡片提问。", "error")
                return
            elif isinstance(exc, LLMError):
                yield _step("route", "error", "模型服务连接失败", route_ms)
                yield finish("暂时无法连接模型，请稍后重试。", "error")
                return
            else:
                yield _step("route", "error", "问题解析失败", route_ms)
                yield finish("暂时无法解析问题，请稍后重试或从报告中点选具体项目。", "error")
                return
    verdict = SEMANTIC.get(plan.intent) or (
        safety.screen_loose(question) if offline or local_fact or body.quick_action or settings.qa_routing != "json" else None
    )
    if verdict:
        yield finish(safety.template(verdict), verdict)
        return
    if plan.intent in ("chitchat", "off_topic"):
        yield finish(safety.CHITCHAT_REPLY if plan.intent == "chitchat" else safety.OFF_TOPIC_REPLY, plan.intent)
        return
    block = snapshot.view.get("screening")
    training = plan.want_exercises or TRAINING.search(question) or plan.query_type in (
        "personal_advice", "exercise_recommendation", "change_request", "prescription_query",
        "prescription_analysis", "combined_analysis")
    if DISCOMFORT.search(question) or (training and any(DISCOMFORT.search(m["content"]) for m in history if m["role"] == "user")):
        yield finish("先暂停训练，告诉家长或老师，请专业人员确认当前情况后再决定是否继续。", "notice")
        return
    if block and (training or any(c.name in ("get_training_plan", "get_exercise_detail") for c in plan.tools)):
        yield finish(block["conclusion"] + "。" + block["next_step"], "screening")
        return
    if plan.query_type == "change_request" or CHANGE.search(question):
        yield finish("问答只能解读已有安排。请把想调整的内容和原因交给老师或专业人员确认。", "notice")
        return
    if plan.clarify:
        yield finish(plan.clarify, "clarify", focus=body.focus)
        return
    general_question = plan.query_type == "general_qa" and not plan.tools
    t_tool = time.perf_counter()
    if not general_question:
        yield _step("tool", "running", "正在查询报告数据…")
    try:
        records = _records(snapshot, plan, body.focus)
        if not general_question:
            yield _step("tool", "done", f"已读取 {len(records)} 条报告记录", int((time.perf_counter() - t_tool) * 1000))
    except Clarify as exc:
        if (not EXPLICIT_PLAN.search(question) and GENERAL_FALLBACK.search(question)
                and not body.quick_action
                and any(c.name == "get_exercise_detail" for c in plan.tools)):
            general_question = True
            plan = analysis.Analysis(intent="health", question=question, query_type="general_qa", need_rag=False)
            records = []
            yield _step("tool", "done", "转为通用健康科普", int((time.perf_counter() - t_tool) * 1000))
        else:
            if not general_question:
                yield _step("tool", "done", "未找到对应记录", int((time.perf_counter() - t_tool) * 1000))
            yield finish(str(exc), "clarify", focus=body.focus)
            return
    focus = _focused(plan, body.focus)
    if any(r.kind == "prescription" for r in records):
        summary["处方限制与停止信号"] = _training_limits(snapshot)
    direct = _direct(records, question, plan)
    if body.quick_action == "day_duration" and records:
        direct = records[0].text.splitlines()[0]
    if body.quick_action == "week_reason" and records:
        direct = records[0].text if records[0].day == "" else "本周没有记录训练安排的说明。"
    if (local_fact or body.quick_action not in (None, "personal_advice", "indicator_impact")) and records and not direct:
        direct = "\n\n".join(record.text for record in records)
    if direct:
        if snapshot.rx.get("check_notice") and training:
            direct += "\n" + snapshot.rx["check_notice"]
        yield finish(direct, sources=records, focus=focus)
        return
    if not offline and not general_question and not records:
        yield finish("目前没有可用于这个问题的画像或处方记录。", "clarify", focus=focus)
        return
    recommend = bool(not general_question and snapshot.profile and not snapshot.rx and not block and
                     (plan.want_exercises or plan.query_type == "exercise_recommendation"))
    knowledge = []
    unavailable = False
    if settings.qa_rag_enabled and not offline and (plan.need_rag or recommend):
        yield _step("rag", "running", "正在检索专业资料…")
        t_rag = time.perf_counter()
        try:
            knowledge = await _knowledge(snapshot, plan, recommend, summary.get("相关维度", ""))
        except KnowledgeBaseUnavailable:
            unavailable = True
        rag_ms = int((time.perf_counter() - t_rag) * 1000)
        rag_label = f"命中 {len(knowledge)} 条专业资料" if knowledge else ("知识库暂不可用" if unavailable else "未命中相关资料")
        yield _step("rag", "done", rag_label, rag_ms)
    sources = records + knowledge
    has_exercise = any(k.label.startswith("参考动作") for k in knowledge)
    general_answer = not offline and general_question and not sources
    if offline or (not sources and not general_answer) or (settings.qa_rag_enabled and recommend and not has_exercise and not knowledge):
        lines = [s.text for s in records[:8]]
        if summary.get("处方限制与停止信号"):
            lines.append("注意事项：" + "；".join(summary["处方限制与停止信号"]))
        if offline:
            lines.append("当前仅展示报告原文，AI 解读与动作检索暂不可用。")
        elif not settings.qa_rag_enabled:
            lines.append("当前仅解读已有报告。这个问题需要补充资料，请在接入知识库后再试。")
        elif unavailable:
            lines.append("专业知识库暂时不可用，请稍后重试。")
        elif recommend:
            lines.append("未检索到符合当前条件的参考动作，暂时无法推荐。")
        else:
            lines.append("当前资料中没有找到足够的依据，暂时无法回答这个问题。")
        yield finish("\n\n".join(lines), "record" if records else "notice", sources=records, focus=focus)
        return
    summary["允许推荐"] = recommend and has_exercise
    if recommend and not has_exercise:
        summary["限制"] = "未检索到可直接推荐的专项参考动作；请结合画像与已有资料（或通用训练原则）说明提升方向与注意事项，不得编造未提供的动作细节或处方剂量。"
    if block or snapshot.rx.get("check_notice"):
        summary["限制"] = "只解读记录，不提供任何训练建议。"
    if general_answer:
        system = prompts.GENERAL_ANSWER_SYSTEM.format(style=prompts.style_of("student", snapshot.stage))
        message = snapshot.masked(plan.question or question)
    else:
        system = prompts.ANSWER_SYSTEM.format(asker=prompts.describe_asker("student", snapshot.stage),
                                             style=prompts.style_of("student", snapshot.stage))
        if not settings.qa_rag_enabled:
            system += "\n个人事实以已有报告为准。不得推荐新动作或虚构引用。个人数据缺失时明确指出。"
            if plan.query_type == "profile_analysis" and body.focus.indicator:
                system += "\n如果用户询问引用指标的通用含义或关系，可以补充简短的通用解释，标明「一般说明」，报告编号只用于真实的报告记录。不得据此诊断个人健康状况。"
            else:
                system += "\n报告解读只使用本轮报告中的事实和原有依据。"
        evidence = "\n\n".join(f"[{i}] {s.label}\n{s.text}" for i, s in enumerate(sources, 1))
        data = json.dumps(summary, ensure_ascii=False)
        message = snapshot.masked(f"本轮状态：{data}\n依据：\n{evidence}\n问题：{question}\n完整问题：{plan.question}")
    yield _step("answer", "running", "正在组织回答…")
    t_gen = time.perf_counter()
    provider = get_provider()
    try:
        async with asyncio.timeout(90):
            if settings.qa_stream and getattr(provider, "supports_stream", False) is True:
                chunks: list[str] = []
                async for kind, piece in provider.stream(system, message):
                    if kind == "text" and piece:
                        chunks.append(piece)
                        yield {"type": "delta", "text": piece}
                reply = "".join(chunks).strip()
            else:
                reply = (await provider.complete(system, message)).strip()
    except (LLMError, TimeoutError):
        reply = ""
    gen_ms = int((time.perf_counter() - t_gen) * 1000)
    if not reply:
        yield _step("answer", "error", "组织回答失败", gen_ms)
        yield finish("生成回答失败，请重试。", "error", focus=focus)
        return
    yield _step("answer", "done", "回答已生成", gen_ms)
    if not general_answer and any(int(n) not in range(1, len(sources) + 1) for n in re.findall(r"\[(\d{1,6})\]", reply)):
        yield finish("回答的引用与现有资料不一致，请核对下方原始记录。", "notice", sources=records, focus=focus)
        return
    if not general_answer:
        reply, sources = _filter_cited_sources(reply, sources)
    if general_answer:
        label = "通用说明 · 未引用专业资料"
        if unavailable:
            label += "（知识库暂时不可用）"
        reply = f"{label}\n\n{reply}"
    elif unavailable:
        reply += "\n\n本轮仅依据已保存的报告，专业知识库暂不可用。"
    if not general_answer and snapshot.rx.get("check_notice") and training:
        reply += "\n\n" + snapshot.rx["check_notice"]
    logger.info("qa_chat query_type=%s general=%s sources=%d route_ms=%d rag_ms=%d gen_ms=%d total_ms=%d",
                plan.query_type, general_answer, len(sources), route_ms, rag_ms, gen_ms,
                int((time.perf_counter() - t_start) * 1000))
    yield finish(reply, domain=plan.domain, sources=sources, focus=focus)
