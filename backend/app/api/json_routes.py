"""面向数据团队的同步 JSON 接口，复用页面正在使用的生成服务。"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.llm.provider import LLMError
from app.schemas.prescription import PrescriptionResult
from app.schemas.profile import ProfileResult
from app.schemas.record import HealthRecord
from app.schemas.screening import ScreeningBlock
from app.services import prescription_service, profile_service
from app.services.screening import check_screening

router = APIRouter(prefix="/api/v1", tags=["数据对接"])


class GenerateRequest(BaseModel):
    record: HealthRecord


class ProfileResponse(BaseModel):
    screening: ScreeningBlock | None
    profile: ProfileResult


class PrescriptionResponse(BaseModel):
    status: Literal["completed", "screening_required"]
    screening: ScreeningBlock | None = None
    prescription: PrescriptionResult | None = None


def _generation_error(message: str) -> HTTPException:
    if "知识库不可用" in message:
        return HTTPException(
            status_code=503,
            detail={"code": "KNOWLEDGE_BASE_UNAVAILABLE", "message": message},
        )
    return HTTPException(
        status_code=502,
        detail={"code": "GENERATION_FAILED", "message": message},
    )


@router.post(
    "/profile",
    response_model=ProfileResponse,
    responses={502: {"description": "画像生成失败"}, 503: {"description": "知识库不可用"}},
)
async def generate_profile(body: GenerateRequest) -> ProfileResponse:
    """输入体检、体测等档案，返回最终体质画像及筛查结论。"""
    screening = check_screening(body.record.model_dump())
    try:
        profile = await profile_service.analyze_profile(body.record)
    except LLMError as exc:
        raise _generation_error(str(exc)) from exc
    return ProfileResponse(screening=screening, profile=profile)


@router.post(
    "/prescription",
    response_model=PrescriptionResponse,
    responses={502: {"description": "处方生成失败"}, 503: {"description": "知识库不可用"}},
)
async def generate_prescription(body: GenerateRequest) -> PrescriptionResponse:
    """等待原有 SSE 生成流程结束，一次返回最终处方 JSON。"""
    try:
        async for event, payload in prescription_service.stream_prescription(body.record):
            if event == "screening":
                return PrescriptionResponse(status="screening_required", screening=payload)
            if event == "result":
                return PrescriptionResponse(status="completed", prescription=payload)
            if event == "error":
                raise _generation_error(str(payload))
    except LLMError as exc:
        raise _generation_error(str(exc)) from exc
    raise _generation_error("处方生成未返回最终结果")
