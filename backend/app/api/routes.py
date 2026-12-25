"""API 端点。

每一层单独成端点，便于分层调试与后续单独评测。
"""

from __future__ import annotations

import json
import re
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.config import settings
from app.llm.provider import LLMError
from app.schemas.record import HealthRecord
from app.services import prescription_service, profile_service
from app.services.common import current_versions
from app.services.data_loader import (
    all_students,
    find_student,
    load_saved_result,
    save_student,
    saved_result_ids,
)
from app.services.kb import exercises as kb_exercises
from app.services.kb import rerank, store
from app.services.kb.store import KnowledgeBaseUnavailable
from app.services.screening import check_screening

router = APIRouter(prefix="/api/v1")


class StudentSummary(BaseModel):
    student_id: str
    name: str
    school: str
    grade: str
    gender: str
    age: str
    height_cm: str
    weight_kg: str


class ProfileRequest(BaseModel):
    record: HealthRecord


class PrescriptionRequestBody(BaseModel):
    record: HealthRecord


def _knowledge_base_status() -> dict[str, Any]:
    """知识库（Milvus）当前状态：是否可用、指纹、文档清单、相关性把关方式。"""
    status = store.status()
    status["rerank"] = {
        "model": settings.rerank_model,
        "problem": rerank.problem(),
        "min_score": settings.kb_rerank_min_score,
    }
    return status


@router.get("/meta")
def get_meta() -> dict[str, Any]:
    """前端启动时拉取的元信息：版本、模型、知识库状态。"""
    return {
        "llm_provider": settings.llm_provider,
        "model": settings.active_model,
        "versions": current_versions().model_dump(),
        "student_count": len(all_students()),
        "knowledge_base": _knowledge_base_status(),
    }


_WEEKDAY_RE = re.compile(r"周[一二三四五六日天]")


def _training_days(student: dict[str, Any]) -> int:
    """档案里填的可训练时间提到了一周里的几天；写「每天」算 7 天，看不出来算 0。"""
    text = str((student.get("training_environment") or {}).get("available_time") or "")
    if "每天" in text or "每日" in text:
        return 7
    return len(set(_WEEKDAY_RE.findall(text.replace("周末", "周六周日"))))


@router.get("/students", response_model=list[StudentSummary])
def list_students() -> list[StudentSummary]:
    """学生列表（摘要）。能正常生成处方的排在前面：

    运动前健康筛查通过的在前，其中每周可训练天数多的更靠前（可训练时间少的学生，
    处方每周只有一两个训练日）；筛查不通过的排在后面。条件相同的保持档案文件里的顺序。
    """

    def order(student: dict[str, Any]) -> tuple[bool, int]:
        blocked = check_screening(student) is not None
        return (blocked, 0 if blocked else -_training_days(student))

    students = sorted(all_students(), key=order)
    summaries: list[StudentSummary] = []
    for student in students:
        exam = student.get("physical_exam") or {}
        summaries.append(
            StudentSummary(
                student_id=student["student_id"],
                name=student.get("name", ""),
                school=student.get("school", ""),
                grade=exam.get("SCHOOL_GRADE", ""),
                gender=exam.get("XB", ""),
                age=exam.get("NL", ""),
                height_cm=exam.get("SG", ""),
                weight_kg=exam.get("TZ", ""),
            )
        )
    return summaries


@router.post("/students")
def create_student(record: HealthRecord) -> dict[str, Any]:
    """把前端录入的新档案追加进 students.json，返回带服务端学号的完整档案。

    保存后该学生即出现在 /students 列表中，可直接走画像与处方生成流程。
    """
    return save_student(record.model_dump())


@router.get("/students/{student_id}")
def get_student(student_id: str) -> dict[str, Any]:
    student = find_student(student_id)
    if student is None:
        raise HTTPException(status_code=404, detail=f"未找到档案 {student_id}")
    return student


@router.get("/knowledge-base")
def get_knowledge_base() -> dict[str, Any]:
    """知识库（Milvus）状态与文档清单。处方的评分表、权威资料摘录、动作都来自这里。"""
    return _knowledge_base_status()


@router.get("/exercises")
def list_exercises() -> dict[str, Any]:
    """知识库里的全部动作条目（训练手册的练习），附可选器材清单。"""
    try:
        catalog = kb_exercises.catalog()
    except KnowledgeBaseUnavailable as exc:
        raise HTTPException(status_code=503, detail=f"知识库不可用：{exc}") from exc
    return {
        "source": "knowledge_base",
        "fingerprint": store.info()["fingerprint"],
        "available_equipment": settings.kb_equipment,
        "count": len(catalog),
        "exercises": [
            {**exercise.detail(), "group": exercise.group} for exercise in catalog.values()
        ],
    }


@router.get("/exercises/{exercise_id}")
def get_exercise(exercise_id: str) -> dict[str, Any]:
    try:
        exercise = kb_exercises.catalog().get(exercise_id)
    except KnowledgeBaseUnavailable as exc:
        raise HTTPException(status_code=503, detail=f"知识库不可用：{exc}") from exc
    if exercise is None:
        raise HTTPException(status_code=404, detail=f"未找到动作 {exercise_id}")
    return {**exercise.detail(), "group": exercise.group}


def _saved_view(student_id: str) -> dict[str, Any] | None:
    """一名学生可直接载入的内容：留档的画像与处方，加上按当前档案得出的健康筛查结论。

    筛查不通过时不返回处方，即使磁盘上留有以前生成的处方。
    既没有留档、筛查也通过的学生返回 None。
    """
    student = find_student(student_id)
    if student is None:
        return None
    return saved_view_for(student)


def saved_view_for(student: dict[str, Any]) -> dict[str, Any] | None:
    """报告页和问答使用相同的筛查与留档规则。"""
    student_id = student["student_id"]
    block = check_screening(student)
    saved = load_saved_result(student_id) or {}
    if not saved and block is None:
        return None
    return {
        "student_id": student_id,
        "name": student.get("name", ""),
        "generated_at": saved.get("generated_at", ""),
        "profile": saved.get("profile"),
        "prescription": None if block else saved.get("prescription"),
        "screening": block.model_dump() if block else None,
    }


@router.get("/pregenerated")
def list_saved_results() -> dict[str, Any]:
    """有留档结果可直接载入的学生清单（profiles ∪ prescriptions）。"""
    items = []
    for student_id in saved_result_ids():
        data = _saved_view(student_id)
        if data is None:
            continue
        items.append(
            {
                "student_id": student_id,
                "name": data["name"],
                "generated_at": data["generated_at"],
                "has_profile": data["profile"] is not None,
                "has_prescription": data["prescription"] is not None,
            }
        )
    return {"count": len(items), "items": items}


@router.get("/pregenerated/{student_id}")
def get_saved_result(student_id: str) -> dict[str, Any]:
    """读取留档的画像与处方，连同健康筛查结论，不调用模型。"""
    data = _saved_view(student_id)
    if data is None:
        raise HTTPException(status_code=404, detail=f"{student_id} 还没有生成过结果")
    return data


@router.post("/profile:analyze")
async def analyze_profile(body: ProfileRequest) -> dict[str, Any]:
    """健康档案理解：国标查表 + 体质画像。筛查结论一并返回，但不影响画像生成。"""
    block = check_screening(body.record.model_dump())

    try:
        profile = await profile_service.analyze_profile(body.record)
    except LLMError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return {
        "screening": block.model_dump() if block else None,
        "profile": profile.model_dump(),
    }


def _sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


_SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


@router.post("/profile:analyze:stream")
async def analyze_profile_stream(body: ProfileRequest) -> StreamingResponse:
    """健康档案理解，以 SSE 流式返回模型输出过程。

    事件类型：
      screening  健康筛查不通过时的结论（只是告知，画像照常生成）
      status     进度说明（开始生成、国标查表结果）
      token      模型原始输出片段（phase=profile）
      retry      触发了一次重生成
      result     最终画像 JSON
      error      生成失败（含知识库不可用）
      done       流结束
    """

    async def event_stream():
        block = check_screening(body.record.model_dump())
        if block is not None:
            yield _sse("screening", block.model_dump())

        yield _sse("status", {"message": "正在生成体质画像", "phase": "profile"})
        try:
            async for kind, payload in profile_service.stream_profile(body.record):
                if kind == "status":
                    yield _sse("status", {"message": payload, "phase": "profile"})
                elif kind == "thinking":
                    yield _sse("thinking", {"text": payload, "phase": "profile"})
                elif kind == "token":
                    yield _sse("token", {"text": payload, "phase": "profile"})
                elif kind == "retry":
                    yield _sse("retry", {"problems": payload, "phase": "profile"})
                elif kind == "result":
                    yield _sse("result", payload.model_dump())
                    yield _sse("done", {"ok": True})
                    return
                elif kind == "error":
                    yield _sse("error", {"message": payload})
                    yield _sse("done", {"ok": False})
                    return
        except LLMError as exc:
            yield _sse("error", {"message": str(exc)})

        yield _sse("done", {"ok": False})

    return StreamingResponse(
        event_stream(), media_type="text/event-stream", headers=_SSE_HEADERS
    )


@router.post("/prescription:generate")
async def generate_prescription(body: PrescriptionRequestBody) -> StreamingResponse:
    """一人一策运动处方，以 SSE 流式返回。处方由多个 agent 分步生成。

    事件类型：
      screening  健康筛查不通过：返回筛查结论，不生成处方
      status     进度说明（开始生成、知识库检索结果、组装）
      agent      某个 agent 的状态：start 开始 / retry 输出没通过校验、正在修改 / done 完成 /
                 failed 失败 / skip 这一步不需要调用模型。data 含 key、name、label、state
      thinking   模型的思考片段，data 含 agent（哪个 agent）与 name（展示用标题）
      token      模型输出片段，data 含 agent 与 name（它在写什么）
      result     最终处方 JSON
      error      生成失败（含知识库不可用）
      done       流结束
    """

    async def event_stream():
        try:
            async for kind, payload in prescription_service.stream_prescription(body.record):
                if kind == "screening":
                    yield _sse("screening", payload.model_dump())
                    yield _sse("done", {"ok": False})
                    return
                elif kind == "status":
                    yield _sse("status", {"message": payload, "phase": "prescription"})
                elif kind in ("agent", "thinking", "token"):
                    yield _sse(kind, {**payload, "phase": "prescription"})
                elif kind == "result":
                    yield _sse("result", payload.model_dump())
                    yield _sse("done", {"ok": True})
                    return
                elif kind == "error":
                    yield _sse("error", {"message": payload})
                    yield _sse("done", {"ok": False})
                    return
        except LLMError as exc:
            yield _sse("error", {"message": str(exc)})

        yield _sse("done", {"ok": False})

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
