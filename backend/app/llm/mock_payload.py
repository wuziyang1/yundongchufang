"""离线联调用的占位返回。

仅在 LLM_PROVIDER=mock 时使用，用于前端在没有模型密钥的情况下打通页面渲染。
所有文案带 [MOCK] 前缀，避免被误认为真实模型输出。
"""

from __future__ import annotations

import re
from typing import Any

_MOCK = "[MOCK]"


def _is_prescription_task(system: str) -> bool:
    return "运动处方" in system and "weekly_plan" in system


def build_mock_payload(system: str, user: str) -> dict[str, Any]:
    if _is_prescription_task(system):
        return _mock_prescription(user)
    return _mock_profile(user)


# 画像 prompt 里「体质六维」的写法（见 app/prompts/profile.py）：「- 心肺耐力：及格（71.6 分）— …」
_DIMENSION_LINE_RE = re.compile(r"^- (.+?)：(.+?)(?:（|$)")
_DIMENSIONS = ("身体形态", "心肺耐力", "肌肉力量与耐力", "速度与灵敏", "爆发力", "柔韧性")
# 占位短板只从查表等级偏低的维度里挑，否则会被画像服务的校验打回
_MOCK_WEAK_LEVELS = ("不及格", "肥胖", "及格", "超重", "低体重")


def _mock_profile(user: str) -> dict[str, Any]:
    """占位画像：只有解读文字。等级、得分、总分由画像服务按国标查表填写，不在这里。"""
    levels: dict[str, str] = {}
    for line in user.splitlines():
        match = _DIMENSION_LINE_RE.match(line)
        if match and match.group(1) in _DIMENSIONS:
            levels[match.group(1)] = match.group(2)
    weak = sorted(
        (name for name, level in levels.items() if level in _MOCK_WEAK_LEVELS),
        key=lambda name: _MOCK_WEAK_LEVELS.index(levels[name]),
    )[:3]
    return {
        "dimension_notes": [
            {"dimension": name, "basis": f"{_MOCK} 离线占位解读，请配置真实模型后重新生成"} for name in _DIMENSIONS
        ],
        "overall": {
            "summary": f"{_MOCK} 这是离线占位画像，请配置真实模型后重新生成",
            "strengths": [f"{_MOCK} 占位优势"],
            "weaknesses": [
                {"rank": rank, "dimension": name, "reason": f"{_MOCK} 查表等级「{levels[name]}」，占位说明"}
                for rank, name in enumerate(weak, 1)
            ],
        },
        "health_focus": [
            {
                "item": f"{_MOCK} 占位关注点",
                "type": "体检筛查",
                "impact": "离线占位",
                "attention": "配置真实模型后重新生成",
            }
        ],
    }


# 处方 prompt 里知识库材料的写法（见 app/prompts/prescription.py）
_EXERCISE_LINE_RE = re.compile(r"^\[([A-Z]{1,4}\d{3}[A-Z]?)\] ([^｜\n]+)")
_CATEGORY_LINE_RE = re.compile(r"^(\S+)类：$")
_TOPIC_LINE_RE = re.compile(r"^- (.+?)：((?:E\d+、?)+)$")


def _parse_materials(user: str) -> tuple[dict[str, list[tuple[str, str]]], dict[str, list[str]]]:
    """从处方 prompt 里读出可用动作（按素质类别）与各检索主题的摘录编号。"""
    exercises: dict[str, list[tuple[str, str]]] = {}
    topics: dict[str, list[str]] = {}
    category = ""
    for line in user.splitlines():
        if match := _CATEGORY_LINE_RE.match(line):
            category = match.group(1)
        elif match := _EXERCISE_LINE_RE.match(line):
            exercises.setdefault(category, []).append((match.group(1), match.group(2).strip()))
        elif match := _TOPIC_LINE_RE.match(line):
            topics[match.group(1)] = match.group(2).split("、")
    return exercises, topics


def _mock_prescription(user: str) -> dict[str, Any]:
    """占位处方（4 周计划，每周周一到周日）。prompt 里带有知识库材料时，动作编号与引用编号都取自材料，

    这样 mock 模式下也能走通「校验编号 → 回填动作详情 → 生成依据链路」的完整流程；
    没有知识库（纯离线）时只排常规活动，不带任何编号。
    """
    exercises, topics = _parse_materials(user)

    def cite(*labels: str) -> list[str]:
        return [ids[0] for label in labels if (ids := topics.get(label))]

    def activity(name: str, dosage: str, *labels: str) -> dict[str, Any]:
        return {"exercise_id": "", "name": name, "dosage": dosage, "notes": "", "evidence_ids": cite(*labels)}

    def exercise(category: str, index: int, dosage: str) -> list[dict[str, Any]]:
        """目录里该类别的第 index 个动作；各周用同一个下标，就是同一个动作。"""
        pool = exercises.get(category) or []
        if not pool:
            return []
        code, name = pool[index % len(pool)]
        return [{"exercise_id": code, "name": name, "dosage": dosage, "notes": "", "evidence_ids": []}]

    session = "单次锻炼的结构与各部分时长"
    menu = "常见的有氧、抗阻运动项目"
    volume, intensity = "每日活动量与每周频率", "运动强度的评估与控制"
    resistance, progression = "抗阻训练的组数、次数与频率", "进阶与负荷递增"

    def week(number: int, *, level: str, note: str, main_minutes: int, sets: int, reps: int, jog: int,
             change: str, condition: str) -> dict[str, Any]:
        total = 6 + main_minutes + 6

        def training(day: str, theme: str, main: list[dict[str, Any]]) -> dict[str, Any]:
            return {
                "day": day,
                "theme": f"{_MOCK} {theme}",
                "total_minutes": total,
                "is_training_day": True,
                "blocks": [
                    {"phase": "热身", "minutes": 6,
                     "items": [activity("慢跑", "3 分钟", session), *exercise("柔韧", 0, "每侧 20 秒 × 2")]},
                    {"phase": "主体", "minutes": main_minutes, "items": main},
                    {"phase": "放松", "minutes": 6,
                     "items": [*exercise("柔韧", 1, "每侧 30 秒 × 2"), activity("静态拉伸", "3 分钟", session)]},
                ],
            }

        def rest(day: str, theme: str = "休息") -> dict[str, Any]:
            return {"day": day, "theme": theme, "total_minutes": 0, "is_training_day": False, "blocks": []}

        strength = [
            *exercise("力量", 0, f"{sets} 组 × {reps} 次"),
            *exercise("肌肉耐力", 0, f"{sets} 组 × {reps} 次"),
            *exercise("平衡", 0, "每侧 20 秒 × 2"),
        ] or [activity("俯卧撑", f"{sets} 组 × {reps} 次", menu)]
        return {
            "week": number,
            "focus": f"{_MOCK} 占位示例：本周重点",
            "intensity_level": level,
            "intensity_note": note,
            "change": change,
            "condition": condition,
            "rationale": f"{_MOCK} 占位示例：说明本周针对的短板与依据",
            "evidence_ids": cite(progression, resistance),
            "days": [
                training("周一", "力量与核心", strength),
                rest("周二"),
                training("周三", "有氧耐力", [activity("快步走", f"{jog} 分钟", menu),
                                         activity("慢跑", f"{main_minutes - jog} 分钟", menu)]),
                rest("周四", "主动恢复"),
                training("周五", "力量与平衡", strength),
                rest("周六"),
                rest("周日"),
            ],
        }

    steady = "上一周动作稳定、没有疼痛不适、恢复良好；否则继续按上一周练"
    return {
        "goals": [f"{_MOCK} 健康体重管理", "心肺耐力提升", "体测专项提升:50米跑"],
        "fitt_vp": {
            "frequency": {"value": "每周 3 天", "detail": f"{_MOCK} 四周都是周一、周三、周五训练",
                          "evidence_ids": cite(volume, resistance)},
            "intensity": {"value": "四周均为低强度", "detail": f"{_MOCK} 以谈话测试辅助控制",
                          "evidence_ids": cite(intensity)},
            "time": {"value": "单次 30—35 分钟", "detail": f"{_MOCK} 热身 6 + 主体 18—23 + 放松 6",
                     "evidence_ids": cite(session)},
            "type": {"value": "有氧为主，配合力量与柔韧", "detail": f"{_MOCK} 离线占位",
                     "evidence_ids": cite("运动类型的搭配")},
            "volume": {"value": "每周 90—105 分钟", "detail": f"{_MOCK} 离线占位", "evidence_ids": cite(volume)},
            "progression": {"value": "每周最多提高一项", "detail": f"{_MOCK} 先加次数，再加时长，最后升强度",
                            "evidence_ids": cite(progression)},
        },
        "weekly_plan": [
            week(1, level="低强度", note="能正常说话，呼吸略加快", main_minutes=18, sets=2, reps=8, jog=6,
                 change="起步安排：学习动作，每个动作从 2 组起步",
                 condition="开始前确认身体无不适，场地平整、有人陪同"),
            week(2, level="低强度", note="能正常说话，呼吸略加快", main_minutes=18, sets=2, reps=10, jog=6,
                 change="力量动作每组加 2 次，其余与上一周相同", condition=steady),
            week(3, level="低强度", note="能正常说话，呼吸略加快", main_minutes=23, sets=2, reps=10, jog=11,
                 change="每个训练日主体延长 5 分钟，单次时长增至 35 分钟", condition=steady),
            week(4, level="低强度", note="能正常说话，呼吸略加快", main_minutes=23, sets=2, reps=10, jog=11,
                 change="与上一周相同，本周末按同样方法复测", condition=steady),
        ],
        "intensity_control": {
            "target_hr_zone": {"lower": 120, "upper": 140, "formula_note": f"{_MOCK} 离线占位估算"},
            "rpe_range": "11-12",
            "rpe_scale": "6-20 级",
            "talk_test": f"{_MOCK} 能说完整句子但不能唱歌",
            "stop_signals": ["胸闷胸痛", "呼吸困难", "头晕", "关节锐痛"],
            "evidence_ids": cite(intensity),
        },
        "risk_notes": [
            {"level": "中", "item": f"{_MOCK} 离线占位风险项", "reason": "占位", "action": "配置真实模型后重新生成",
             "evidence_ids": cite("运动安全与损伤预防")}
        ],
        "forbidden_or_limited": [
            {"target": f"{_MOCK} 憋气类动作", "restriction": "禁止", "reason": "占位", "source": "安全",
             "evidence_ids": []}
        ],
    }
