"""预生成若干学生的画像与处方并留档，供前端秒开演示。

用法：
    uv run python -u scripts/pregenerate.py              # 生成默认的 5 份
    uv run python -u scripts/pregenerate.py BJ2025090314 # 只生成指定学生
    uv run python -u scripts/pregenerate.py --all        # 全部学生

画像与处方由服务层在生成成功时落盘到 app/data/profiles/<学号>.json 与
app/data/prescriptions/<学号>.json（同一学号覆盖），由 /api/v1/pregenerated 读取，
与线上实时生成共用同一套留档。运动前健康筛查不通过的学生只生成画像，不生成处方。
串行执行：并发会触发上游限流，单次调用会从 1 分钟拖到十几分钟。
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import settings  # noqa: E402
from app.llm.provider import LLMError  # noqa: E402
from app.schemas.record import HealthRecord  # noqa: E402
from app.services.data_loader import all_students, find_student  # noqa: E402
from app.services.prescription_service import stream_prescription  # noqa: E402
from app.services.profile_service import analyze_profile  # noqa: E402

# 默认预生成的 5 份：健康筛查均通过，覆盖不同学段、性别与体能水平
DEFAULT_IDS = [
    "BJ2025070221",  # 陈若溪 高一女 柔韧好但心肺差
    "BJ2025050137",  # 王子轩 小学五年级男
    "BJ2025120331",  # 黄俊豪 高一男 体能优秀
    "BJ2025040243",  # 孙浩然 初一男 肥胖
    "BJ2025030156",  # 周雨桐 小学三年级女
]


async def generate_one(student_id: str) -> bool:
    student = find_student(student_id)
    if student is None:
        print(f"  跳过 {student_id}：档案不存在")
        return False

    record = HealthRecord.model_validate(student)
    name = record.name

    # 画像与处方两个模块各自独立生成，互不传递结果；
    # 各自成功后由服务层覆盖留档到 profiles/ 与 prescriptions/
    t0 = time.time()
    try:
        await analyze_profile(record)
    except LLMError as exc:
        print(f"  {name}：画像生成失败 — {exc}")
        return False
    t_profile = time.time() - t0

    t1 = time.time()
    result = None
    retries = 0
    async for kind, data in stream_prescription(record):
        if kind == "screening":
            print(f"  {name}：画像完成（{t_profile:.0f}s）；健康筛查结论「{data.conclusion}」，不生成处方")
            return True
        elif kind == "agent":
            retries += data["state"] == "retry"
        elif kind == "result":
            result = data
        elif kind == "error":
            print(f"  {name}：处方生成失败 — {data}")
            return False
    t_rx = time.time() - t1

    if result is None:
        print(f"  {name}：处方未产出结果")
        return False

    load = "、".join(f"{w.sessions_per_week}天×{w.session_minutes}分钟" for w in result.weekly_plan)
    calls = sum(step.attempts for step in result.pipeline)
    left = f"，{len(result.check_notes)} 个问题未通过自动核对" if result.check_notes else ""
    print(
        f"  {name}：完成（画像 {t_profile:.0f}s + 处方 {t_rx:.0f}s"
        f"，模型调用 {calls} 次、其中修改重试 {retries} 次，{len(result.weekly_plan)} 周：{load}{left}）"
    )
    return True


async def main() -> None:
    args = sys.argv[1:]
    if args == ["--all"]:
        ids = [s["student_id"] for s in all_students()]
    elif args:
        ids = args
    else:
        ids = DEFAULT_IDS

    print(
        f"模型 {settings.active_model}，思考{'开' if settings.thinking_enabled else '关'}，"
        f"共 {len(ids)} 份，串行执行\n"
    )
    t0 = time.time()
    ok = 0
    for index, student_id in enumerate(ids, 1):
        print(f"[{index}/{len(ids)}] {student_id}", flush=True)
        if await generate_one(student_id):
            ok += 1
    print(f"\n完成 {ok}/{len(ids)}，总耗时 {time.time() - t0:.0f}s")
    print("留档目录：app/data/profiles 与 app/data/prescriptions")


if __name__ == "__main__":
    asyncio.run(main())
