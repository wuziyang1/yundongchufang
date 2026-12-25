"""报告内问答 API。沿用当前档案选择，所有工具绑定同一份服务端快照。"""

import json
import logging
from collections import deque
from time import monotonic

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, StreamingResponse

from app.api.routes import saved_view_for
from app.config import FRONTEND_DIR, settings
from app.qa.context import Question, Snapshot
from app.qa.pipeline import answer, finish
from app.services.data_loader import find_student
from app.services.screening import check_screening

router = APIRouter(prefix="/api/v1/qa")
logger = logging.getLogger(__name__)
_recent: dict[str, deque[float]] = {}
_HEADERS = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}


def _snapshot(student_id: str) -> Snapshot:
    # 首页已有的两个静态演示档案与正式留档隔离，禁止借演示参数读取任意文件。
    if student_id in ("@complete", "@missing"):
        path = FRONTEND_DIR / "examples" / f"profile-{student_id[1:]}.json"
        demo = json.loads(path.read_text(encoding="utf-8"))
        block = check_screening(demo["record"])
        return Snapshot(demo["record"], {"profile": demo["profile"],
                                        "screening": block.model_dump() if block else None})
    student = find_student(student_id)
    if student is None:
        raise HTTPException(404, "无法读取当前档案")
    view = saved_view_for(student) or {}
    for key in ("profile", "prescription"):
        report = view.get(key)
        if report and report.get("student_id") != student_id:
            raise HTTPException(409, "报告与档案不匹配，请重新载入")
    return Snapshot(student, view)


@router.get("/{student_id}/context")
def context(student_id: str):
    snap = _snapshot(student_id)
    return JSONResponse({
        "revision": snap.revision,
        "profile": bool(snap.profile),
        "prescription": bool(snap.rx),
        "screening": bool(snap.view.get("screening")),
        "offline": settings.llm_offline,
        "rag_enabled": settings.qa_rag_enabled,
    }, headers=_HEADERS)


@router.post("/{student_id}/chat")
async def chat(student_id: str, body: Question, request: Request):
    now = monotonic()
    for key in list(_recent):
        if _recent[key][-1] <= now - 60:
            del _recent[key]
    times = _recent.setdefault(request.client.host if request.client else "", deque())
    while times and times[0] <= now - 60:
        times.popleft()
    if len(times) >= 30:
        raise HTTPException(429, "提问频繁，请稍后重试")
    times.append(now)
    snap = await run_in_threadpool(_snapshot, student_id)
    if snap.revision != body.revision:
        raise HTTPException(409, "报告已更新，请重新载入")

    async def stream():
        try:
            async for event in answer(snap, body):
                if event["type"] == "end" and (await run_in_threadpool(_snapshot, student_id)).revision != body.revision:
                    event = finish("资料已更新，请刷新后重新提问。", "stale")
                yield json.dumps(event, ensure_ascii=False) + "\n"
        except Exception as exc:
            logger.warning("报告问答失败：%s", type(exc).__name__)
            yield json.dumps(finish("服务暂时不可用，请重试。", "error"), ensure_ascii=False) + "\n"

    return StreamingResponse(stream(), media_type="application/x-ndjson", headers=_HEADERS)
