"""耗时拆解基准：把一次画像调用、一份处方的各个 agent 的时间花在哪里量出来。

用法： uv run python -u scripts/benchmark.py

画像是一次模型调用，直接量首字时间与 token 数。处方是多 agent 流水线，按 agent 列出
每一步的调用次数、耗时与输出字符数；处方这一部分会像页面上实时生成一样把结果留档
（覆盖 app/data/prescriptions 里该学生的处方）。
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from anthropic import AsyncAnthropic  # noqa: E402

from app.config import settings  # noqa: E402
from app.prompts import profile as pf_prompt  # noqa: E402
from app.schemas.record import HealthRecord  # noqa: E402
from app.services import profile_grading  # noqa: E402
from app.services.data_loader import find_student  # noqa: E402
from app.services.prescription_service import stream_prescription  # noqa: E402

# 孙浩然：健康筛查通过，线上会走完整的画像与处方链路
STUDENT_ID = "BJ2025040243"

# 要对比的思考开关。关思考是最大的延迟杠杆
THINKING = [True, False]


async def build_profile_prompt() -> tuple[str, str]:
    """画像 prompt 由原始档案与国标查表结果构造，与线上链路一致（需要 Milvus 已启动）。"""
    record = HealthRecord.model_validate(find_student(STUDENT_ID))
    record_view = record.to_prompt_dict()
    grading = await profile_grading.load(record_view)
    return pf_prompt.SYSTEM, pf_prompt.build_user_prompt(record_view, grading)


async def run_profile(client: AsyncAnthropic, system: str, user: str, thinking: bool) -> None:
    kwargs: dict = {
        "model": settings.anthropic_model,
        "system": system,
        "messages": [{"role": "user", "content": user}],
        "max_tokens": settings.max_tokens,
    }
    if not thinking:
        kwargs["thinking"] = {"type": "disabled"}
        kwargs["extra_body"] = {"temperature": settings.temperature}
    label = f"{settings.anthropic_model} {'思考开' if thinking else '思考关'}"

    first_token_at = None
    text_chars = 0
    think_chars = 0
    t0 = time.time()
    try:
        async with client.messages.stream(**kwargs) as stream:
            async for event in stream:
                if event.type != "content_block_delta":
                    continue
                kind = getattr(event.delta, "type", "")
                if kind == "thinking_delta":
                    if first_token_at is None:
                        first_token_at = time.time()
                    think_chars += len(getattr(event.delta, "thinking", "") or "")
                elif kind == "text_delta":
                    if first_token_at is None:
                        first_token_at = time.time()
                    text_chars += len(event.delta.text)
            final = await stream.get_final_message()
    except Exception as exc:  # noqa: BLE001
        print(f"  {label:24} 失败: {type(exc).__name__}: {str(exc)[:80]}", flush=True)
        return

    total = time.time() - t0
    ttft = (first_token_at - t0) if first_token_at else total
    usage = final.usage
    out = usage.output_tokens
    think_est = round(out * think_chars / max(think_chars + text_chars, 1))
    speed = out / total if total else 0

    print(
        f"  {label:24} {total:6.1f}s  首字 {ttft:5.1f}s  "
        f"入 {usage.input_tokens:6}  出 {out:6}"
        f"（思考约 {think_est:5} / 正文约 {out - think_est:5}）"
        f"  {speed:5.1f} tok/s  stop={final.stop_reason}",
        flush=True,
    )


async def run_prescription(thinking: bool) -> None:
    """跑一遍处方流水线，按 agent 列出耗时。思考开关在每次调用时读取，直接改配置即可。"""
    settings.thinking_enabled = thinking
    record = HealthRecord.model_validate(find_student(STUDENT_ID))
    print(f"  {settings.anthropic_model} {'思考开' if thinking else '思考关'}", flush=True)

    t0 = time.time()
    result = None
    async for kind, payload in stream_prescription(record):
        if kind == "status":
            print(f"    {payload}（{time.time() - t0:.1f}s）", flush=True)
        elif kind == "result":
            result = payload
        elif kind == "error":
            print(f"    失败：{payload}", flush=True)
            return
    if result is None:
        return
    for step in result.pipeline:
        left = f"  遗留问题 {len(step.problems)}" if step.problems else ""
        print(f"    {step.name:22} {step.seconds:6.1f}s  调用 {step.attempts} 次  输出 {step.output_chars:5} 字符{left}", flush=True)
    calls = sum(step.attempts for step in result.pipeline)
    model_seconds = sum(step.seconds for step in result.pipeline)
    print(f"    合计 {time.time() - t0:.1f}s（模型 {model_seconds:.1f}s，调用 {calls} 次）", flush=True)


async def main() -> None:
    client = AsyncAnthropic(
        base_url=settings.anthropic_base_url,
        api_key=settings.anthropic_api_key,
        timeout=settings.timeout,
    )

    pf_sys, pf_user = await build_profile_prompt()
    print(f"=== 画像（一次调用，prompt 约 {len(pf_sys) + len(pf_user)} 字符）===")
    for thinking in THINKING:
        await run_profile(client, pf_sys, pf_user, thinking)
    print()

    print("=== 处方（多 agent 流水线）===")
    for thinking in THINKING:
        await run_prescription(thinking)
    print()


if __name__ == "__main__":
    asyncio.run(main())
