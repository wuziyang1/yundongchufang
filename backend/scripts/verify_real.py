"""真实模型验证脚本：跑三个关键用例。

用法： uv run python -u scripts/verify_real.py
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.schemas.record import HealthRecord  # noqa: E402
from app.services.data_loader import find_student  # noqa: E402
from app.services.prescription_service import stream_prescription  # noqa: E402
from app.services.profile_service import analyze_profile  # noqa: E402


async def case_prescription(student_id: str) -> None:
    """处方直接从原始档案生成，不经过画像。健康筛查不通过时只打印筛查结论。"""
    rec = HealthRecord.model_validate(find_student(student_id))
    tag = f"[{rec.name} 完整处方]"

    t1 = time.time()
    retries: list[str] = []
    result = None
    async for kind, payload in stream_prescription(rec):
        if kind == "screening":
            print(f"{tag} 健康筛查结论「{payload.conclusion}」，不生成处方", flush=True)
            for item in payload.items:
                print(f"{tag}   {item.question} — {item.answer}：{item.handling}", flush=True)
            return
        elif kind == "retry":
            retries.append(payload)
            print(f"{tag} 触发重生成: {payload}", flush=True)
        elif kind == "result":
            result = payload
        elif kind == "error":
            print(f"{tag} 失败: {payload}", flush=True)
            return
    print(f"{tag} 处方完成 {time.time() - t1:.0f}s  重试 {len(retries)} 次", flush=True)

    if result is None:
        return
    print(f"{tag} 心率区间: {result.intensity_control.target_hr_zone.lower}"
          f"-{result.intensity_control.target_hr_zone.upper}  RPE {result.intensity_control.rpe_range}")
    for key in ("frequency", "intensity", "time", "type", "volume", "progression"):
        item = getattr(result.fitt_vp, key)
        print(f"{tag}   {key:12} {item.value}")
    print(f"{tag} 4 周计划:")
    for week in result.weekly_plan:
        print(f"{tag}   第{week.week}周 [{week.phase}] 训练日 {week.sessions_per_week} 天，最长 {week.session_minutes} 分钟，"
              f"{week.intensity_level}")
        print(f"{tag}     调整：{week.change}　条件：{week.condition}")
        for day in week.days:
            if not day.is_training_day:
                continue
            names = [f"{i.name}[{i.dosage}]({i.exercise_id})" for b in day.blocks for i in b.items]
            print(f"{tag}     {day.day} {day.theme} {day.total_minutes or 0}分  {' / '.join(names)}")
    print(f"{tag} 风险提示:")
    for note in result.risk_notes:
        print(f"{tag}   [{note.level}] {note.item} -> {note.action}")
    print(f"{tag} 禁止与限制:")
    for item in result.forbidden_or_limited:
        print(f"{tag}   [{item.restriction}/{item.source}] {item.target} — {item.reason}")
    print(f"{tag} 未知动作ID: {result.unknown_exercise_ids}", flush=True)


async def case_profile(student_id: str, label: str) -> None:
    rec = HealthRecord.model_validate(find_student(student_id))
    tag = f"[{rec.name} {label}]"
    t0 = time.time()
    profile = await analyze_profile(rec)
    print(f"{tag} 完成 {time.time() - t0:.0f}s")
    print(f"{tag} BMI {profile.basic.bmi} -> {profile.basic.bmi_evaluation}")
    print(f"{tag} 短板={[w.dimension for w in profile.overall.weaknesses]}")
    for focus in profile.health_focus:
        print(f"{tag} 关注[{focus.type}] {focus.item} — {focus.attention}")
    print(flush=True)


CASES = {
    "rx": lambda: case_prescription("BJ2025040243"),        # 孙浩然：健康筛查通过、肥胖，完整处方
    "screening": lambda: case_prescription("BJ2025090314"),  # 李沐阳：筛查第 4 题答「有」，不生成处方
    "conflict": lambda: case_profile("BJ2025170139", "矛盾档案画像"),  # 朱浩宇：身高142 vs 156
}


async def main() -> None:
    names = sys.argv[1:] or list(CASES)
    unknown = [n for n in names if n not in CASES]
    if unknown:
        print(f"未知用例 {unknown}，可选：{list(CASES)}")
        return
    # 串行执行：并发会让单次调用从 4 分钟拖到 14 分钟
    for name in names:
        await CASES[name]()


if __name__ == "__main__":
    asyncio.run(main())
