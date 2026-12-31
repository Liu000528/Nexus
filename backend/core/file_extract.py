# -*- coding: utf-8 -*-
"""core/file_extract.py —— 上传附件的本地文本预提取（2026-09-29）。

背景（问题一根因）：技能执行是纯 LLM 提示（execute_skill -> llm_client.chat），
LLM 不执行代码、读不到磁盘文件——只注入文件路径时 LLM 看得到路径但读不到
内容，pdf 技能自然无法「解析」PDF。本模块在上传落盘时按扩展名把附件提取为
纯文本，写成伴随文件 <path>.extract.txt；执行时 skill_loader 读伴随文件把
内容摘录注入 Prompt——LLM 才真正「读到」文件。

设计约束：
- 提取永不抛异常、永不阻断上传：任何失败返回 ("", 原因 warning)；
- 加密 / 扫描件 / 损坏 / 不支持类型 -> warning 提示给前端，不算错误；
- PDF 双通道：pypdf 主提取，空结果时 pdfplumber 兜底（表格/复杂版面），
  仍为空判定为扫描件/图片型 PDF；
- 截断保护：单文件提取文本超过 EXTRACT_MAX_CHARS 截断并注明，
  防超大文件撑爆伴随文件。
"""
import os

# 伴随提取文本后缀（与 chat._resolve_upload_files / skill_loader 约定一致）
EXTRACT_SUFFIX = ".extract.txt"

# 单文件提取文本落盘上限（字符）；执行注入另有每文件摘录上限
EXTRACT_MAX_CHARS = 200000

# ---- 解析库按需导入：缺失时降级为「不提取」，绝不阻断上传 ----
try:
    from pypdf import PdfReader
except Exception:                                  # pragma: no cover
    PdfReader = None
try:
    import pdfplumber
except Exception:                                  # pragma: no cover
    pdfplumber = None
try:
    from docx import Document as _Docx
except Exception:                                  # pragma: no cover
    _Docx = None
try:
    import openpyxl
except Exception:                                  # pragma: no cover
    openpyxl = None
try:
    from pptx import Presentation as _Pptx
except Exception:                                  # pragma: no cover
    _Pptx = None


def extract_text(path):
    """按扩展名提取文件文本。返回 (text, warning)；warning 空串 = 成功。

    - .pdf          pypdf 逐页提取（加密先试空密码），空结果 pdfplumber 兜底，
                    仍为空判扫描件/图片型；
    - .docx         python-docx 段落 + 表格；
    - .xlsx         openpyxl 逐 sheet 逐行（单元格 tab 连接）；
    - .pptx         python-pptx 逐 slide 形状文本框；
    - .txt/.md/.csv 直接读文本（utf-8 失败回退 gbk，再失败按替换模式）；
    - 其他扩展名    返回 ("", "")——不提取、不告警（技能可自行处理）。
    """
    try:
        p = str(path)
        ext = os.path.splitext(p)[1].lower()
        if ext == ".pdf":
            text, warning = _pdf_text(p)
        elif ext == ".docx":
            text, warning = _docx_text(p)
        elif ext == ".xlsx":
            text, warning = _xlsx_text(p)
        elif ext == ".pptx":
            text, warning = _pptx_text(p)
        elif ext in (".txt", ".md", ".csv"):
            text, warning = _plain_text(p)
        else:
            return "", ""
        text = text.strip()
        if len(text) > EXTRACT_MAX_CHARS:
            text = text[:EXTRACT_MAX_CHARS] + (
                "\n\n[提取文本已截断，原始提取长度超过 %d 字符]" % EXTRACT_MAX_CHARS)
        return text, warning
    except Exception as e:                         # 任何意外都不阻断上传
        return "", "文本预提取失败（不影响上传）：%s" % str(e)[:120]


def _pdf_text(path):
    """PDF 文本提取：pypdf 主通道 + pdfplumber 兜底；加密/扫描件给 warning。"""
    if PdfReader is None:
        return "", "未安装 pypdf，无法预提取 PDF 文本"
    try:
        reader = PdfReader(path)
    except Exception as e:
        return "", "PDF 打开失败（文件可能损坏）：%s" % str(e)[:100]
    if reader.is_encrypted:
        try:
            if not reader.decrypt(""):
                return "", "PDF 已加密，无法提取文本"
        except Exception:
            return "", "PDF 已加密，无法提取文本"
    parts = []
    try:
        for pg in reader.pages:
            try:
                parts.append(pg.extract_text() or "")
            except Exception:
                parts.append("")
    except Exception as e:
        return "", "PDF 读取失败：%s" % str(e)[:100]
    text = "\n".join(parts).strip()
    if text:
        return text, ""
    # pypdf 空结果 -> pdfplumber 兜底（表格/复杂版面）
    if pdfplumber is not None:
        try:
            with pdfplumber.open(path) as pdf:
                text = "\n".join((pg.extract_text() or "")
                                 for pg in pdf.pages).strip()
        except Exception:
            text = ""
    if text:
        return text, ""
    return "", "未提取到文本层（可能是扫描件/图片型 PDF）"


def _docx_text(path):
    """Word 段落 + 表格文本。"""
    if _Docx is None:
        return "", "未安装 python-docx，无法预提取 Word 文本"
    doc = _Docx(path)
    parts = [para.text for para in doc.paragraphs if para.text]
    for tbl in doc.tables:
        for row in tbl.rows:
            cells = [c.text.strip() for c in row.cells]
            if any(cells):
                parts.append("\t".join(cells))
    return "\n".join(parts), ""


def _xlsx_text(path):
    """Excel 逐 sheet 逐行（tab 连接，空行跳过）。"""
    if openpyxl is None:
        return "", "未安装 openpyxl，无法预提取 Excel 文本"
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    parts = []
    for ws in wb.worksheets:
        parts.append("## 工作表 %s" % ws.title)
        for row in ws.iter_rows(values_only=True):
            vals = ["" if v is None else str(v) for v in row]
            if any(v.strip() for v in vals):
                parts.append("\t".join(vals))
    return "\n".join(parts), ""


def _pptx_text(path):
    """PPT 逐 slide 形状文本框。"""
    if _Pptx is None:
        return "", "未安装 python-pptx，无法预提取 PPT 文本"
    prs = _Pptx(path)
    parts = []
    for idx, slide in enumerate(prs.slides, 1):
        parts.append("## 幻灯片 %d" % idx)
        for shape in slide.shapes:
            if shape.has_text_frame:
                t = shape.text_frame.text.strip()
                if t:
                    parts.append(t)
    return "\n".join(parts), ""


def _plain_text(path):
    """纯文本：utf-8 -> gbk -> utf-8(replace) 三级回退。"""
    for enc in ("utf-8", "gbk"):
        try:
            with open(path, "r", encoding=enc) as fh:
                return fh.read(), ""
        except UnicodeDecodeError:
            continue
        except OSError as e:
            return "", "文件读取失败：%s" % str(e)[:100]
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read(), ""
    except OSError as e:
        return "", "文件读取失败：%s" % str(e)[:100]
