"""离线联调用的画像占位返回。

仅在 LLM_PROVIDER=mock 时使用，用于前端在没有模型密钥的情况下打通页面渲染。
所有文案带 [MOCK] 前缀，避免被误认为真实模型输出。
处方的占位输出在各 agent 自己的模块里（app/agents/*.py 的 mock 函数）。
"""

from __future__ import annotations

import re
from typing import Any

_MOCK = "[MOCK]"

# 画像 prompt 里「体质六维」的写法（见 app/prompts/profile.py）：「- 心肺耐力：及格（71.6 分）— …」
_DIMENSION_LINE_RE = re.compile(r"^- (.+?)：(.+?)(?:（|$)")
_DIMENSIONS = ("身体形态", "心肺耐力", "肌肉力量与耐力", "速度与灵敏", "爆发力", "柔韧性")
# 占位短板只从查表等级偏低的维度里挑，否则会被画像服务的校验打回
_MOCK_WEAK_LEVELS = ("不及格", "肥胖", "及格", "超重", "低体重")


def mock_profile(user: str) -> dict[str, Any]:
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
