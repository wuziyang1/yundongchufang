"""视力与脊柱的原始记录映射及模型使用说明，不进行医学诊断。"""

from typing import Any

OBSERVATION_FIELDS = (
    ("left_vision", "ZYSL", "左眼视力"),
    ("right_vision", "YYSL", "右眼视力"),
    ("left_near_vision", "ZYJSL", "左眼近视力"),
    ("right_near_vision", "YYJSL", "右眼近视力"),
    ("spine", "JZ", "脊柱"),
)

HEALTH_OBSERVATION_GUIDE = """视力与脊柱记录的使用规则：
- 逐项读取 physical_exam 的 ZYSL 左眼视力、YYSL 右眼视力、ZYJSL 左眼近视力、YYJSL 右眼近视力、JZ 脊柱记录，并结合 JSLPJ 原始评价。保留原始值和原报告口径，不自行换算视力制式，不把近视力当成近视度数。
- 空值表示未提供，不表示正常。不得仅凭视力数值推断近视度数或其他眼病，也不得把脊柱筛查描述当作确诊。
- 规划训练、选择动作、安全审核与调整进阶时，结合已记录的情况及随附资料考虑场地辨识、器材和陪同条件、动作负荷与姿势要求。档案中的明确医生限制必须遵守，信息不足时说明需补充，不编造限制，不自动把筛查异常等同于禁止全部运动。
- 视力与脊柱信息用于健康关注和运动安排，不计入国标总分、北京中考体质赋分或身体素质加权得分。不承诺运动可治愈视力或脊柱问题。"""


def observation_values(exam: dict[str, Any]) -> dict[str, str]:
    return {name: str(exam.get(key) or "").strip() for name, key, _label in OBSERVATION_FIELDS}


def observation_block(record: dict[str, Any]) -> str:
    exam = record.get("physical_exam") or {}
    lines = ["【视力与脊柱原始记录】"]
    lines.extend(f"{label}：{str(exam.get(key) or '').strip() or '未提供'}" for _name, key, label in OBSERVATION_FIELDS)
    if exam.get("JSLPJ"):
        lines.append(f"原始视力评价：{exam['JSLPJ']}")
    return "\n".join(lines)
