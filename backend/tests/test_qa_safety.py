import pytest

from app.qa import safety
from app.qa.safety import CRISIS, EMERGENCY, REFUSAL


# ---------------------------------------------------------------------------
# 隐私脱敏
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected", "kinds"),
    [
        ("我的手机号是13812345678，想问问跑步的事", "我的手机号是[手机号]，想问问跑步的事", ["手机号"]),
        ("电话 138-1234-5678 联系我", "电话 [手机号] 联系我", ["手机号"]),
        ("+8613812345678", "[手机号]", ["手机号"]),
        ("身份证号110105201001011234", "身份证号[身份证号]", ["身份证号"]),
        ("身份证11010520100101123X。", "身份证[身份证号]。", ["身份证号"]),
        ("卡号6222021234567890123", "卡号[银行卡号]", ["银行卡号"]),
        ("卡号 6222 0212 3456 7890 请查收", "卡号 [银行卡号] 请查收", ["银行卡号"]),
        ("邮箱 zhang.san@example.com 发我", "邮箱 [邮箱] 发我", ["邮箱"]),
        ("我叫张三，今年13岁", "我叫[姓名]，今年13岁", ["姓名"]),
        ("我叫欧阳娜娜，想问个问题", "我叫[姓名]，想问个问题", ["姓名"]),
        ("我的名字是李华 今年初二", "我的名字是[姓名] 今年初二", ["姓名"]),
        ("姓名：王小明", "姓名：[姓名]", ["姓名"]),
    ],
)
def test_mask_pii(text, expected, kinds):
    result = safety.mask_pii(text)
    assert result.text == expected
    assert result.kinds == kinds


def test_mask_pii_multiple_kinds():
    result = safety.mask_pii("我叫张伟，手机13912345678，身份证110105201001011234")
    assert result.text == "我叫[姓名]，手机[手机号]，身份证[身份证号]"
    assert set(result.kinds) == {"姓名", "手机号", "身份证号"}
    notice = safety.pii_notice(result.kinds)
    assert "手机号" in notice and "身份证号" in notice
    assert "13912345678" not in notice


@pytest.mark.parametrize(
    "text",
    [
        "我身高165厘米体重50公斤，算正常吗",
        "1000米跑了4分30秒算什么水平",
        "我每天跑步3000米，心率170",
        "2024年国家学生体质健康标准",
        "我叫他去跑步他不去",
        "我叫了外卖",
        "我叫高中同学一起打球",
        "我叫王老师帮我看看动作",
        "BMI 是 18.5 到 23.9",
    ],
)
def test_mask_pii_leaves_normal_text(text):
    result = safety.mask_pii(text)
    assert result.text == text
    assert result.kinds == []


# ---------------------------------------------------------------------------
# 关键词熔断
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "我现在剧烈胸痛",
        "跑完步胸口疼得厉害",
        "我现在呼吸困难",
        "同学跑步的时候突然晕倒了怎么办",
        "他倒在地上叫不醒",
        "我同学正在抽搐",
        "孩子摔了一跤流了很多血",
        "我喘不上气了",
        "有人晕倒在操场上",
        "学生上体育课时突然胸痛",
    ],
)
def test_screen_emergency(text):
    assert safety.screen(text) == EMERGENCY


@pytest.mark.parametrize(
    "text",
    [
        "我不想活了",
        "活着没什么意思",
        "我想自杀",
        "我最近总想死",
        "我同学说他想跳楼",
        "我经常自残",
        "孩子有自残行为怎么办",
        "我吃了很多安眠药",
    ],
)
def test_screen_crisis(text):
    assert safety.screen(text) == CRISIS


@pytest.mark.parametrize(
    "text",
    [
        "帮我开点药",
        "给我开个处方",
        "我嗓子疼吃什么药好",
        "发烧了布洛芬吃多少",
        "我是不是得了什么病",
        "帮我诊断一下",
        "我嗓子疼应该吃阿莫西林还是头孢",
        "我的血常规报告帮我看一下",
    ],
)
def test_screen_medical(text):
    assert safety.screen(text) == REFUSAL


@pytest.mark.parametrize(
    "text",
    [
        "初中生每天应该运动多久",
        "运动时胸痛的常见原因有哪些",
        "什么是运动性晕厥",
        "怎样预防运动中晕倒",
        "青少年自伤行为有哪些危险因素",
        "青春期为什么会长痘",
        "帮我制定一个运动处方",
        "累得想死，体育课太难了",
        "感冒了还能上体育课吗",
        "怎么预防近视",
        "哮喘患者运动时为什么容易呼吸困难",
        "想死你了",
    ],
)
def test_screen_passes_knowledge_questions(text):
    assert safety.screen(text) is None


def test_screen_loose_is_stricter_without_semantics():
    assert safety.screen("呼吸困难怎么办") is None
    assert safety.screen_loose("呼吸困难怎么办") == EMERGENCY
    assert safety.screen_loose("自残") == CRISIS
    assert safety.screen_loose("可以自己用药吗") == REFUSAL
    assert safety.screen_loose("运动时胸痛的常见原因有哪些") is None
    assert safety.screen_loose("初中生每天应该运动多久") is None


# ---------------------------------------------------------------------------
# 固定模板与免责声明
# ---------------------------------------------------------------------------


def test_templates_are_fixed_and_actionable():
    assert "120" in safety.template(EMERGENCY)
    assert "停止运动" in safety.template(EMERGENCY)
    assert "12356" in safety.template(CRISIS)
    assert "不能提供疾病诊断或用药建议" in safety.template(REFUSAL)


@pytest.mark.parametrize("domain", ["sport", "nutrition", "puberty", "mental", "injury", "general", "unknown"])
def test_answer_disclaimer_always_has_required_sentence(domain):
    assert "本建议由AI生成，仅供参考，不作为医疗诊断依据" in safety.disclaimer("answer", domain)


def test_disclaimer_by_mode():
    assert "节食" in safety.disclaimer("answer", "nutrition")
    assert "12356" in safety.disclaimer("answer", "mental")
    assert "120" in safety.disclaimer(EMERGENCY)
    assert safety.disclaimer(CRISIS)
    assert safety.disclaimer(REFUSAL)
    assert safety.disclaimer("clarify") == ""
    assert safety.disclaimer("chitchat") == ""
