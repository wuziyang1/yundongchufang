"""使用合成记录从 FastAPI 主入口走通意图分析、工具、RAG、筛查和跨页追问。"""

import json
from unittest.mock import AsyncMock, Mock

import pytest
import httpx2
from fastapi.testclient import TestClient

from app.api import qa_routes, routes
from app.config import settings
from app.llm import provider
from app.main import app
from app.qa import analysis, pipeline, retriever
from app.services.data_loader import screening_rules
from app.services.kb.store import KnowledgeBaseUnavailable


@pytest.fixture
def records(monkeypatch):
    student = {
        "student_id": "S-TEST", "name": "合成数据", "school": "示例学校",
        "physical_exam": {"SCHOOL_GRADE": "六年级", "NL": "12"},
        "health_screening": {q["key"]: "没有" for q in screening_rules()["questions"]},
    }
    item = {"name": "50米跑", "raw": "9.7", "unit": "秒", "score": 68, "level": "及格"}
    profile = {
        "student_id": "S-TEST", "assessment": [dict(item, id="S3", basis="查表结果")],
        "fitness_dimensions": [{"dimension": "速度", "indicators": [item], "score": 68}],
    }
    rx = {
        "student_id": "S-TEST", "goals": ["速度提升"],
        "weekly_plan": [{"week": 2, "days": [
            {"day": "周三", "is_training_day": False, "total_minutes": 0},
            {"day": "周四", "theme": "速度", "total_minutes": 30, "blocks": [
                {"phase": "主体", "minutes": 20, "items": [
                    {"name": "摆臂练习", "exercise_id": "JK044", "dosage": "2组×30次"}
                ]}
            ]},
        ]}],
        "exercise_details": [{"id": "JK044", "steps": "测试动作说明"}],
        "evidence": [{"id": "E1", "content": "测试资料"}],
        "forbidden_or_limited": [{"target": "测试动作", "restriction": "本人不做"}],
    }
    view = {"profile": profile, "prescription": rx}
    monkeypatch.setattr(qa_routes, "find_student", lambda key: student if key == "S-TEST" else None)
    monkeypatch.setattr(routes, "load_saved_result", lambda key: view)
    monkeypatch.setattr(settings, "llm_provider", "mock")
    monkeypatch.setattr(settings, "qa_rag_enabled", True)
    monkeypatch.setattr(settings, "qa_routing", "json")
    monkeypatch.setattr(qa_routes, "_recent", {})
    return student, view


client = TestClient(app)
URL = "/api/v1/qa/S-TEST"


def ask(question, **kwargs):
    revision = client.get(URL + "/context").json()["revision"]
    response = client.post(URL + "/chat", json=dict(question=question, revision=revision, **kwargs))
    assert response.status_code == 200, response.text
    result = json.loads(response.text.splitlines()[-1])
    assert result["type"] == "end"
    return result


def online(monkeypatch, plan, reply="已有依据 [1]"):
    monkeypatch.setattr(settings, "llm_provider", "anthropic_compatible")
    monkeypatch.setattr(settings, "anthropic_api_key", "test")
    provider = Mock(complete=AsyncMock(side_effect=[json.dumps(plan, ensure_ascii=False), reply]))
    monkeypatch.setattr(analysis, "get_provider", lambda: provider)
    monkeypatch.setattr(pipeline, "get_provider", lambda: provider)
    return provider.complete


def test_offline_focus_and_followup(records):
    result = ask("第2周周四练什么？")
    assert "摆臂练习" in result["text"]
    assert "30 分钟" in ask("那天总共多久？", focus=result["focus"])["text"]
    assert "20 分钟" in ask("主体几分钟？", focus=result["focus"])["text"]
    assert "休息" in ask("周三呢？", focus=result["focus"])["text"]
    assert "68 分" in ask("这个分数怎么算的？", focus={"indicator": "50米跑"})["text"]
    assert "测试动作说明" in ask("这个动作怎么做？", focus=dict(week=2, day="周四", exercise="摆臂练习"))["text"]
    assert ask("周四练什么？")["mode"] == "clarify"
    assert ask("可以加练吗？")["mode"] == "notice"


def test_screening_hides_old_plan(records):
    records[0]["health_screening"] = {}
    assert not client.get(URL + "/context").json()["prescription"]
    for question in ["第2周周四练什么？", "我可以练什么？"]:
        result = ask(question)
        assert result["mode"] == "screening" and not result["sources"]
    assert "68 分" in ask("50米跑多少分？")["text"]
    assert ask("我现在剧烈胸痛")["mode"] == "emergency"


def test_revision_and_student_isolation(records):
    revision = client.get(URL + "/context").json()["revision"]
    records[1]["profile"]["updated"] = True
    body = dict(question="我的安排", revision=revision)
    assert client.post(URL + "/chat", json=body).status_code == 409
    assert client.get("/api/v1/qa/unknown/context").status_code == 404
    assert client.post(URL + "/chat", json=dict(body, student_id="X")).status_code == 422
    records[1]["prescription"]["student_id"] = "X"
    assert client.get(URL + "/context").status_code == 409


def test_recommend_from_profile(records, monkeypatch):
    records[1].pop("prescription")
    model = online(monkeypatch, {
        "intent": "health", "query_type": "exercise_recommendation", "question": "50米跑如何提高？",
        "keywords": "速度 摆臂", "want_exercises": True, "need_rag": True,
        "tools": [{"name": "get_profile_detail", "arguments": {"indicator": "50米跑"}}],
    }, "按画像 [1]，可以了解摆臂练习 [2]。")
    hit = retriever.Hit(1, 20, "手册", "训练手册", "速度", 7, 8, "exercise", "摆臂练习")
    search = AsyncMock(return_value=retriever.Retrieval(hits=[hit]))
    monkeypatch.setattr(retriever, "search", search)
    result = ask("合成数据在示例学校，我可以练什么？", focus={"indicator": "50米跑"})
    assert model.await_count == 2 and search.await_args.kwargs["want_exercises"]
    assert search.await_args.kwargs["stage"] == "小学高年级"
    assert [s["kind"] for s in result["sources"]] == ["profile", "knowledge"]
    assert "9.7秒" in model.await_args.args[1] and "摆臂练习" in model.await_args.args[1]
    for call in model.await_args_list:
        assert all(word not in call.args[1] for word in ["合成数据", "示例学校", "S-TEST"])


def test_both_reports_and_evidence(records, monkeypatch):
    model = online(monkeypatch, {
        "intent": "health", "query_type": "combined_analysis", "question": "速度练习的依据？",
        "need_rag": False, "tools": [
            {"name": "get_profile_detail", "arguments": {"indicator": "50米跑"}},
            {"name": "get_training_plan", "arguments": {"target": "速度"}},
            {"name": "get_evidence", "arguments": {"report": "prescription", "ref": "E1"}},
        ],
    })
    monkeypatch.setattr(retriever, "search", AsyncMock(side_effect=AssertionError("不应触发检索")))
    assert ask("速度练习的依据？")["mode"] == "answer"
    assert all(t in model.await_args.args[1] for t in ("本人不做", "速度提升", "测试资料", "摆臂练习", "9.7秒"))


@pytest.mark.parametrize("call", [
    {"name": "write_prescription"},
    {"name": "get_profile_detail", "arguments": {"student_id": "other"}},
    {"name": "get_training_plan", "arguments": {"week": 5}},
    {"name": "get_evidence", "arguments": {"report": "profile"}},
])
def test_invalid_model_cannot_dispatch(call, records, monkeypatch):
    model = online(monkeypatch, {"intent": "health", "question": "查询", "tools": [call]})
    assert ask("查询")["mode"] == "error"
    assert model.await_count == 1


def test_fact_without_kb_or_generation(records, monkeypatch):
    model = online(monkeypatch, {
        "intent": "health", "query_type": "prescription_query", "question": "第二周周四多久？",
        "need_rag": False, "tools": [{"name": "get_training_plan", "arguments": {"week": 2, "day": "周四"}}],
    })
    assert "30 分钟" in ask("那天多久？", focus={"week": 2, "day": "周四"})["text"]
    assert "摆臂练习" in ask("我的处方第2周周四练什么？")["text"]
    assert "68 分" in ask("我50米跑多少分？")["text"]
    model.assert_not_awaited()


def test_report_shortcuts_do_not_call_model_for_facts(records, monkeypatch):
    analyze = AsyncMock(side_effect=AssertionError("快捷按钮已指定意图"))
    monkeypatch.setattr(settings, "llm_provider", "anthropic_compatible")
    monkeypatch.setattr(settings, "anthropic_api_key", "test")
    monkeypatch.setattr(settings, "qa_routing", "native")
    monkeypatch.setattr(analysis, "analyze_native", analyze)
    assert "68 分" in ask("这个分数怎么算的？", quick_action="indicator_score",
                         focus={"indicator": "50米跑"})["text"]
    focus = {"week": 2, "day": "周四"}
    assert "摆臂练习" in ask("这天练什么？", quick_action="day_plan", focus=focus)["text"]
    assert "30 分钟" in ask("那天总共多久？", quick_action="day_duration", focus=focus)["text"]
    assert "测试动作说明" in ask("这个动作怎么做？", quick_action="exercise_detail",
                                       focus=dict(focus, exercise="摆臂练习"))["text"]
    assert ask("这个分数怎么算的？", quick_action="indicator_score")["mode"] == "clarify"
    analyze.assert_not_awaited()


def test_advice_shortcut_uses_indicator_and_prescription_without_model_routing(records, monkeypatch):
    model = online(monkeypatch, {})
    model.side_effect = None
    model.return_value = "参考画像 [1] 和现有处方 [2]。"
    monkeypatch.setattr(settings, "qa_rag_enabled", False)
    monkeypatch.setattr(settings, "qa_stream", False)
    monkeypatch.setattr(settings, "qa_router_model", "")
    monkeypatch.setattr(provider, "_router_provider", None)
    result = ask("我可以练什么？", quick_action="personal_advice", focus={"indicator": "50米跑"})
    assert result["mode"] == "answer"
    assert {source["kind"] for source in result["sources"]} == {"profile", "prescription"}
    assert model.await_count == 1
    assert "9.7秒" in model.await_args.args[1]


@pytest.mark.parametrize(("question", "labels"), [
    ("我的视力和近视力分别是多少", ("左眼视力", "右眼视力", "左眼近视力", "右眼近视力")),
    ("我的左右眼近视视力是多少", ("左眼近视力", "右眼近视力")),
    ("左眼和右眼的近视力分别是多少", ("左眼近视力", "右眼近视力")),
    ("双眼近距离视力各是多少呀？", ("左眼近视力", "右眼近视力")),
    ("我的左眼近视视力是多少？", ("左眼近视力",)),
    ("右眼近视力呢？", ("右眼近视力",)),
    ("左眼视力、右眼近视力各是多少？", ("左眼视力", "右眼近视力")),
    ("我的视力是多少？", ("左眼视力", "右眼视力")),
])
def test_vision_fact_matches_profile_page_and_skips_model(records, monkeypatch, question, labels):
    student, view = records
    student["physical_exam"].update(ZYSL="4.5", YYSL="4.8", ZYJSL="1.0")
    view["profile"]["basic"] = {"left_vision": "4.6"}
    model = online(monkeypatch, {})
    result = ask(question, focus={"indicator": "体重指数（BMI）"})
    assert result["mode"] == "answer" and result["sources"][0]["kind"] == "profile"
    fields = {"左眼视力": "4.6", "右眼视力": "4.8", "左眼近视力": "1.0", "右眼近视力": "未提供"}
    for label, value in fields.items():
        assert (f"{label} {value}" in result["text"]) == (label in labels)
    model.assert_not_awaited()


def test_vision_degree_and_general_questions_are_distinct(records, monkeypatch):
    model = online(monkeypatch, {
        "intent": "health", "query_type": "general_qa", "question": "近视和近视力有什么区别？", "need_rag": False,
    }, "通用解释。")
    for question in ("我近视多少度", "我的左右眼近视分别是多少度？", "我的近视度数是多少？"):
        result = ask(question)
        assert result["mode"] == "clarify" and "验光结果" in result["text"] and not result["sources"]
    model.assert_not_awaited()
    assert ask("近视和近视力有什么区别？")["mode"] == "answer"
    assert model.await_count == 2


def test_general_qa_kb_unavailable(records, monkeypatch):
    records[1].clear()
    online(monkeypatch, {"intent": "health", "question": "什么是速度？", "tools": [], "need_rag": True}, "速度描述运动的快慢。")
    monkeypatch.setattr(retriever, "search", AsyncMock(side_effect=KnowledgeBaseUnavailable()))
    result = ask("什么是速度？")
    assert "知识库暂时不可用" in result["text"] and "速度描述运动的快慢" in result["text"]
    assert not result["sources"]


def test_filtered_exercise_keeps_a_slot(monkeypatch):
    pool = [Mock(code="OK", equipment=[]), Mock(code="BALL", equipment=["篮球"])]
    monkeypatch.setattr(retriever.exercise_catalog, "candidates", lambda stage, env: pool)
    monkeypatch.setattr(retriever.rerank, "scores", lambda q, docs: None)

    def dense(queries, **options):
        if "exercise" in options["filter"]:
            return [[{"id": n, "score": .85, "chunk_type": "exercise", "meta": {"code": code}}
                     for n, code in enumerate(["UNKNOWN", "BALL", "OK"], 10)]]
        return [[{"id": i, "score": .95, "chunk_type": "text"} for i in range(7)]]

    monkeypatch.setattr(retriever.store, "dense_search", dense)
    hits = retriever.retrieve("速度", stage="小学高年级", want_exercises=True).hits
    assert len(hits) == retriever.MAX_HITS
    assert [hit.chunk_id for hit in hits if hit.chunk_type == "exercise"] == [12]


def test_no_eligible_action_no_invented_recommendation(records, monkeypatch):
    records[1].pop("prescription")
    model = online(monkeypatch, {
        "intent": "health", "query_type": "exercise_recommendation", "question": "速度怎么练？",
        "keywords": "速度", "want_exercises": True,
    })
    monkeypatch.setattr(retriever, "search", AsyncMock(return_value=retriever.Retrieval()))
    result = ask("我可以练什么？", focus={"indicator": "速度"})
    assert "暂时无法推荐" in result["text"]
    assert model.await_count == 1


@pytest.mark.parametrize("case", ["complete", "missing"])
def test_demo_kept_separate(case, records):
    context = client.get(f"/api/v1/qa/@{case}/context").json()
    assert context["profile"] and not context["prescription"]
    assert context["revision"] != client.get(URL + "/context").json()["revision"]


@pytest.mark.parametrize("profile_only", [True, False])
def test_report_only_through_provider(records, monkeypatch, profile_only):
    """走真实 SDK 的序列化和解析，只替换 HTTP 传输。即使模型要求 RAG 也跳过检索。"""
    if profile_only:
        records[1].pop("prescription")
    monkeypatch.setattr(settings, "qa_rag_enabled", False)
    monkeypatch.setattr(settings, "qa_stream", False)
    monkeypatch.setattr(settings, "qa_router_model", "")
    monkeypatch.setattr(provider, "_router_provider", None)
    monkeypatch.setattr(settings, "llm_provider", "anthropic_compatible")
    monkeypatch.setattr(settings, "anthropic_api_key", "test")
    monkeypatch.setattr(settings, "anthropic_model", "glm-5.3")
    monkeypatch.setattr(settings, "anthropic_base_url", "https://example.invalid/api/anthropic")
    monkeypatch.setattr(provider, "_provider", None)
    search = AsyncMock(side_effect=AssertionError("已关闭检索"))
    monkeypatch.setattr(retriever, "search", search)
    requests = []

    async def send(self, request, **kwargs):
        assert request.url.path == "/api/anthropic/v1/messages"
        data = json.loads(request.content)
        assert data["model"] == "glm-5.3"
        requests.append(data["messages"][0]["content"])
        text = "你的速度维度得分为 68 分 [1]。"
        if len(requests) == 1:
            text = json.dumps({
                "intent": "health", "query_type": "personal_advice", "question": "解读速度表现",
                "need_rag": True, "want_exercises": True, "keywords": "速度",
                "tools": [{"name": "get_profile_detail", "arguments": {"indicator": "速度"}}],
            })
        return httpx2.Response(200, request=request, json={
            "type": "message", "id": "msg_test", "role": "assistant", "model": "glm-5.3",
            "content": [{"type": "text", "text": text}], "stop_reason": "end_turn",
            "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 5},
        })

    monkeypatch.setattr(httpx2.AsyncClient, "send", send)
    ctx = client.get(URL + "/context").json()
    assert not ctx["offline"] and not ctx["rag_enabled"]
    result = ask("解读我的速度表现", focus={"indicator": "速度"})
    assert result["mode"] == "answer", result
    assert len(requests) == 2 and "9.7秒" in requests[1]
    assert ("速度提升" in requests[1]) == (not profile_only)
    assert all(s["kind"] != "knowledge" for s in result["sources"])
    search.assert_not_awaited()


@pytest.mark.parametrize("has_reports", [True, False])
def test_general_answer_without_rag(records, monkeypatch, has_reports):
    if not has_reports:
        records[1].clear()
    monkeypatch.setattr(settings, "qa_rag_enabled", False)
    monkeypatch.setattr(settings, "qa_stream", False)
    monkeypatch.setattr(settings, "qa_router_model", "")
    monkeypatch.setattr(provider, "_router_provider", None)
    question = "慢跑需要注意什么？"
    model = online(monkeypatch, {"intent": "health", "question": question, "need_rag": True}, "选择平整的路线。")
    search = AsyncMock(side_effect=AssertionError("已关闭检索"))
    monkeypatch.setattr(retriever, "search", search)
    result = ask(question, focus={"week": 2, "day": "周四"})
    assert result["mode"] == "answer" and "通用说明" in result["text"] and "平整的路线" in result["text"]
    assert not result["sources"]
    assert model.await_count == 2 and model.await_args.args[1] == question
    search.assert_not_awaited()


def test_missing_prescription_does_not_fall_back_to_general_qa(records, monkeypatch):
    records[1].pop("prescription")
    monkeypatch.setattr(settings, "qa_rag_enabled", False)
    monkeypatch.setattr(settings, "qa_stream", False)
    monkeypatch.setattr(settings, "qa_router_model", "")
    monkeypatch.setattr(provider, "_router_provider", None)
    model = online(monkeypatch, {
        "intent": "health", "query_type": "prescription_query", "question": "我的处方周四练什么？",
    })
    assert "没有可用的运动处方" in ask("我的处方周四练什么？")["text"]
    assert model.await_count == 1


def test_general_answer_keeps_safety_routing(records, monkeypatch):
    monkeypatch.setattr(settings, "qa_rag_enabled", False)
    monkeypatch.setattr(settings, "qa_stream", False)
    monkeypatch.setattr(settings, "qa_router_model", "")
    monkeypatch.setattr(provider, "_router_provider", None)
    model = online(monkeypatch, {"intent": "medical", "question": "该用什么药？"})
    assert ask("我现在剧烈胸痛，能继续跑吗？")["mode"] == "emergency"
    model.assert_not_awaited()
    assert ask("医生以前给的那个我现在还能继续用吗？")["mode"] == "refusal"
    assert model.await_count == 1


def test_native_reads_reports_through_provider(records, monkeypatch):
    monkeypatch.setattr(settings, "qa_routing", "native")
    monkeypatch.setattr(settings, "qa_rag_enabled", False)
    monkeypatch.setattr(settings, "qa_stream", False)
    monkeypatch.setattr(settings, "qa_router_model", "")
    monkeypatch.setattr(provider, "_router_provider", None)
    monkeypatch.setattr(settings, "llm_provider", "anthropic_compatible")
    monkeypatch.setattr(settings, "anthropic_api_key", "test")
    monkeypatch.setattr(settings, "anthropic_model", "glm-5.3")
    monkeypatch.setattr(settings, "anthropic_base_url", "https://example.invalid/api/anthropic")
    monkeypatch.setattr(provider, "_provider", None)
    requests = []

    async def send(self, request, **kwargs):
        payload = json.loads(request.content)
        requests.append(payload)
        if len(requests) == 1:
            assert payload["tool_choice"] == {"type": "any"}
            assert {"get_profile_detail", "get_exercise_detail"} <= {t["name"] for t in payload["tools"]}
            content = [
                {"type": "tool_use", "id": "tool_1", "name": "get_profile_detail", "input": {"indicator": "50米跑"}},
                {"type": "tool_use", "id": "tool_2", "name": "get_exercise_detail",
                 "input": {"week": 2, "day": "周四", "exercise": "摆臂练习"}},
            ]
        else:
            assert "9.7秒" in payload["messages"][0]["content"]
            assert "测试动作说明" in payload["messages"][0]["content"]
            content = [{"type": "text", "text": "根据体测 [1] 和动作记录 [2]。"}]
        return httpx2.Response(200, request=request, json={
            "type": "message", "id": "msg_test", "role": "assistant", "model": "glm-5.3",
            "content": content, "stop_reason": "tool_use" if len(requests) == 1 else "end_turn",
            "usage": {"input_tokens": 10, "output_tokens": 5},
        })

    monkeypatch.setattr(httpx2.AsyncClient, "send", send)
    result = ask("这个摆臂动作和我的50米成绩有什么关系？", focus={"week": 2, "day": "周四"})
    assert result["mode"] == "answer"
    assert {s["kind"] for s in result["sources"]} == {"profile", "prescription"}
    assert len(requests) == 2


@pytest.mark.parametrize("calls,mode", [
    ([("get_profile_detail", {"indicator": "50米跑", "student_id": "other"})], "error"),
    ([("write_prescription", {})], "error"),
    ([("route_without_report_tool", {"action": "medical"})], "refusal"),
    ([("route_without_report_tool", {"action": "general_qa", "question": "慢跑如何热身？"})], "answer"),
])
def test_native_guards_and_general_qa(records, monkeypatch, calls, mode):
    monkeypatch.setattr(settings, "qa_routing", "native")
    monkeypatch.setattr(settings, "qa_rag_enabled", False)
    monkeypatch.setattr(settings, "qa_stream", False)
    monkeypatch.setattr(settings, "qa_router_model", "")
    monkeypatch.setattr(provider, "_router_provider", None)
    monkeypatch.setattr(settings, "llm_provider", "anthropic_compatible")
    monkeypatch.setattr(settings, "anthropic_api_key", "test")
    model = Mock(select_tools=AsyncMock(return_value=calls), complete=AsyncMock(return_value="通用说明"))
    monkeypatch.setattr(analysis, "get_provider", lambda: model)
    monkeypatch.setattr(pipeline, "get_provider", lambda: model)
    assert ask("请解释这个问题")["mode"] == mode
    assert model.complete.await_count == (mode == "answer")
