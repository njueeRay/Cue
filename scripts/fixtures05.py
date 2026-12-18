"""生成 Cue 0.5 合成附件。仅造样依赖 python-docx、python-pptx、ReportLab 和 Pillow。
加 --cases 同时生成独立测试样本。应用不依赖 Python 文档库。
安装以上造样依赖后运行 python3 -B scripts/fixtures05.py --cases
"""
import argparse
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile

from docx import Document
from PIL import Image, ImageDraw
from pptx import Presentation
from pptx.util import Inches
from reportlab.lib.pdfencrypt import StandardEncryption
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

ROOT = Path(__file__).resolve().parents[1] / "build" / "fixtures05"


def word():
    d = Document()
    d.add_heading("项目经历（虚构）", 0)
    d.add_heading("板端部署", 1)
    p = d.add_paragraph("在开发板上部署图像分类模型。用")
    p.add_run("分段计时").bold = True
    p.add_run("定位瓶颈，发现耗时主要集中在预处理。")
    d.add_heading("复测方法", 2)
    t = d.add_table(rows=0, cols=2)
    t.style = "Table Grid"
    for a, b in [("步骤", "检查项"), ("固定输入", "复用同一组样本"), ("逐段比对", "预处理、推理与后处理")]:
        left, right = t.add_row().cells
        left.text, right.text = a, b
    d.add_paragraph("复测时保留原始计时记录，检查输出是否一致。")
    d.save(ROOT / "项目经历.docx")


def slides():
    p = Presentation()
    for i, (title, note) in enumerate([
        ("部署路径", "请候选人说明如何固定输入。"),
        ("回归检查", "追问冷启动与稳态的差异。"),
    ]):
        slide = p.slides.add_slide(p.slide_layouts[5])
        slide.shapes.title.text = title
        slide.notes_slide.notes_text_frame.text = note
        if i == 0:
            table = slide.shapes.add_table(2, 2, Inches(1), Inches(2), Inches(8), Inches(2)).table
            for row, pair in enumerate([("环节", "核对内容"), ("预处理", "输入尺寸与通道顺序")]):
                for col, value in enumerate(pair):
                    table.cell(row, col).text = value
        else:
            slide.shapes.add_textbox(Inches(1), Inches(2), Inches(8), Inches(1)).text = "对比板端与参考输出。"
    p.save(ROOT / "面试.pptx")


def job():
    pdfmetrics.registerFont(TTFont("CueCN", "/System/Library/Fonts/STHeiti Light.ttc", subfontIndex=0))
    c = Canvas(str(ROOT / "岗位说明.pdf"), pagesize=(595, 842), invariant=True)
    c.setTitle("岗位说明（虚构面试材料）")
    for index, topic in enumerate(["数据准备", "板端部署", "性能分析", "稳定性", "结果回归", "问题复现"]):
        for task, source in enumerate(["单张图像", "连续视频帧", "多路输入", "边界尺寸", "空输入", "异常帧"]):
            n = index * 6 + task + 1
            c.setFont("CueCN", 17)
            c.drawString(40, 787, f"虚构岗位说明  /  AI SoC 部署工程师  /  {n}")
            c.setFont("CueCN", 13)
            c.drawString(40, 742, f"考查方向：{topic}     场景：{source}")
            for j, condition in enumerate(["首次启动", "持续运行", "负载变化", "设备恢复", "模型切换", "版本回退"]):
                y = 694 - 93 * j
                c.drawString(40, y, f"练习 {n:02}-{j + 1}   {condition}时，如何检查{source}场景中的{topic}？")
                c.drawString(40, y - 23, "请说明如何确定基线、记录测试条件，如何区分输入差异和运行环境变化。")
                c.drawString(40, y - 46, "评价时只参考可复现的证据，允许说明没有对应的实测记录。")
            if n == 36:
                c.drawString(40, 70, "终面验证板的代号是 TULIP-7319。")
            c.showPage()
    c.save()


def variants():
    cases = ROOT / "cases"
    cases.mkdir(exist_ok=True)
    img = Image.new("RGB", (800, 400), "white")
    ImageDraw.Draw(img).text((25, 25), "IMAGE ONLY", fill="black")
    for name in ["mixed", "scan", "locked", "restricted", "blank"]:
        encryption = None
        if name in ("locked", "restricted"):
            encryption = StandardEncryption("sample" if name == "locked" else "",
                                            ownerPassword="synthetic", canCopy=0)
        c = Canvas(str(cases / f"{name}.pdf"), encrypt=encryption, invariant=True)
        if name not in ("scan", "blank"):
            c.drawString(40, 740, "FIRST PAGE")
            c.showPage()
        if name in ("mixed", "scan", "blank"):
            if name != "blank":
                c.drawImage(ImageReader(img), 20, 100, 550, 275)
            c.showPage()
        if name == "mixed":
            c.drawString(40, 740, "LAST PAGE")
            c.showPage()
        c.save()

    def repack(source, dest, changes):
        with ZipFile(ROOT / source) as z:
            content = {k: z.read(k) for k in z.namelist()}
        content.update(changes)
        with ZipFile(cases / dest, "w", ZIP_DEFLATED) as z:
            for key, value in content.items():
                if value is not None:
                    z.writestr(key, value)

    with ZipFile(ROOT / "面试.pptx") as z:
        deck = ET.fromstring(z.read("ppt/presentation.xml"))
        slide_ids = deck.find("{*}sldIdLst")
        slide_ids[:] = list(reversed(slide_ids))
        repack("面试.pptx", "reverse.pptx", {"ppt/presentation.xml": ET.tostring(deck, encoding="utf-8")})
        repack("面试.pptx", "missing.pptx", {"ppt/notesSlides/notesSlide1.xml": None})
        repack("面试.pptx", "badslide.pptx", {"ppt/slides/slide1.xml": b"<broken>"})
        rel = "ppt/slides/_rels/slide1.xml.rels"
        repack("面试.pptx", "swapped.pptx", {
            rel: z.read(rel).replace(b"notesSlide1.xml", b"notesSlide2.xml"),
            rel.replace("slide1", "slide2"): z.read(rel.replace("slide1", "slide2")).replace(
                b"notesSlide2.xml", b"notesSlide1.xml"),
        })
        repack("面试.pptx", "external.pptx", {
            rel: z.read(rel).replace(b'Target="../notesSlides/', b'TargetMode="External" Target="../notesSlides/'),
        })
    with ZipFile(ROOT / "项目经历.docx") as z:
        body = z.read("word/document.xml")
        unsafe = b'<!DOCTYPE x [<!ENTITY e SYSTEM "file:///nonexistent-cue-test">]>'
        omitted = (b'<w:del><w:r><w:t>REMOVED</w:t></w:r></w:del>'
                   b'<w:r><w:rPr><w:vanish/></w:rPr><w:t>HIDDEN</w:t></w:r>'
                   b'<w:r><w:rPr><w:vanish w:val="0"/></w:rPr><w:t>VISIBLE</w:t></w:r>')
        for name, xml in [
            ("revision", body.replace(b"</w:p>", omitted + b"</w:p>", 1)),
            ("entity", body.replace(b"<w:document", unsafe + b"<w:document")),
            ("huge", b"x" * (9 * 1024 * 1024)),
            ("long", body.replace(b"<w:t>", b"<w:t>" + b"x" * 60001, 1)),
            ("broken", b"<w:document>"),
        ]:
            repack("项目经历.docx", name + ".docx", {"word/document.xml": xml})
        repack("项目经历.docx", "path.docx", {"../outside.xml": b"x"})
    for suffix in ("doc", "ppt", "pdf", "pptx", "docx", "xls"):
        (cases / f"invalid.{suffix}").write_bytes(b"invalid")
    (cases / "ole.docx").write_bytes(bytes.fromhex("D0CF11E0A1B11AE1") + bytes(504))
    (cases / "edge.txt").write_text("字" * 59999 + "𠀀", encoding="utf-8")
    (cases / "over.txt").write_text("字" * 59999 + "𠀀超", encoding="utf-8")
    (cases / "blank.md").write_text("\n \t", encoding="utf-8")
    (cases / "binary.txt").write_bytes(b"abc\0def")
    (cases / "bad.txt").write_bytes(b"\xff")
    (cases / "bom.TXT").write_bytes("保留原文\n末段".encode("utf-16"))
    with (cases / "oversize.pdf").open("wb") as f:
        f.truncate(16 * 1024 * 1024 + 1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", action="store_true")
    args = parser.parse_args()
    ROOT.mkdir(parents=True, exist_ok=True)
    word()
    slides()
    job()
    (ROOT / "补充.md").write_text("# 练习目标\n\n先说明如何定位耗时，再练习复测步骤。\n", encoding="utf-8")
    if args.cases:
        variants()
    print(ROOT)
