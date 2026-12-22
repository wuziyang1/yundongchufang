"""从同目录下的可编辑条目生成入库 PDF。仅编辑手册时需要 reportlab 和中文字体。"""
from pathlib import Path

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parent
BOOKS = {"LP": "下肢爆发力专项训练手册", "BL": "球类专项训练手册"}
WIDTH, HEIGHT = A4
SOURCES = {
    "LP": ("NSCA 青少年抗阻训练立场声明（2009）", "https://pubmed.ncbi.nlm.nih.gov/19620931/"),
    "篮球": ("Jr. NBA  Starter Practice Plans", "https://jr.nba.com/basketball-practice-plans/starter"),
    "足球": ("Irish FA  Skills Development Programme (7-9 Years)",
             "https://www.irishfa.com/media/28727/skills-development-programme-coaching-manual-7-9-years.pdf"),
}


def lines(text, width, size):
    line = ""
    for char in text:
        if pdfmetrics.stringWidth(line + char, "Body", size) > width and char not in "，。、":
            yield line
            line = ""
        line += char
    yield line


def render(prefix, title):
    entries = (ROOT / f"{prefix}.txt").read_text(encoding="utf-8").strip().split("\n\n")
    path = ROOT.parent / "knowledge" / f"{title}.pdf"
    pdf = canvas.Canvas(str(path), pagesize=A4, invariant=1)
    pdf.setTitle(title)
    pdf.setAuthor("运动处方项目组 · 自编补充材料")
    accent = "#087765" if prefix == "LP" else "#24599C"

    def label(x, top, text, size=12, color="#203549", face="Body"):
        pdf.setFillColor(HexColor(color))
        pdf.setFont(face, size)
        pdf.drawString(x, HEIGHT - top, text)

    for page, entry in enumerate(entries, 1):
        heading, *fields = entry.splitlines()
        assert heading.startswith(f"练习{page}：")
        pdf.setFillColor(HexColor(accent))
        pdf.rect(0, HEIGHT - 7, WIDTH, 7, fill=1, stroke=0)
        label(42, 46, f"专项训练补充材料    /    {title}                                          {prefix}{page:03}", 12, accent, "Bold")
        label(42, 107, heading, 26, "#162D42", "Bold")
        y = 159
        for field in fields:
            key, value = field.split("：", 1)
            if key == "安全事项":
                pdf.setFillColor(HexColor("#FFF5E8"))
                pdf.roundRect(30, HEIGHT - y - 52, WIDTH - 60, 73, 7, fill=1, stroke=0)
            label(42, y, key + "：", 13, "#9F4C0C" if key == "安全事项" else accent, "Bold")
            wrapped = list(lines(value, 414, 13))
            assert len(wrapped) <= 3, value
            for i, text in enumerate(wrapped):
                label(108, y + i * 21, text, 13)
            y += 34 if key in ("练习功能", "专项方向", "适用学段", "练习条件", "场地器材") else 85
        source, url = SOURCES["LP" if prefix == "LP" else ("篮球" if page <= 3 else "足球")]
        label(42, 771, "参考依据    " + source + "   /   查看原文", 10, accent)
        pdf.linkURL(url, (40, HEIGHT - 777, 450, HEIGHT - 756))
        label(42, 799, "项目编写    学段和用量为示例，须结合学生情况由专业人员复核。", 10, "#53677B")
        label(508, 799, f"{page:02} / {len(entries):02}", 10, "#53677B")
        pdf.showPage()
    pdf.save()


if __name__ == "__main__":
    for role, weight in (("Body", "Light"), ("Bold", "Medium")):
        pdfmetrics.registerFont(TTFont(role, f"/System/Library/Fonts/STHeiti {weight}.ttc", subfontIndex=1))
    for prefix, title in BOOKS.items():
        render(prefix, title)
