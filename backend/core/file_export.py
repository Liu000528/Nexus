# -*- coding: utf-8 -*-
"""core/file_export.py —— Markdown 正文 -> 用户指定格式的真实文件（确定性
转换，零 LLM）。2026-09-30 治「要 Word 却产出 .js 脚本」：文档类技能执行
环境不能运行代码，LLM 只能输出内容文本——由本层把内容转换为真实文件。

- docx：python-docx（标题/段落/列表/引用，与 docgen 同源实现）；
- xlsx：Markdown 表格 -> openpyxl（首个表格，表头加粗）；
- pptx：python-pptx（## 标题为页，段落与 - 列表为要点）。
转换失败返回空路径，绝不抛出、绝不阻断主链路。
"""
import os
import re


def _clean(s):
    """去行内标记（**加粗**/`代码`），供写入 Office 文档。"""
    s = re.sub(r"\*\*(.+?)\*\*", r"\1", str(s))
    s = re.sub(r"`([^`]+)`", r"\1", s)
    return s.strip()


def _is_sep_row(s):
    """Markdown 表格分隔行（如 |---|---|）。"""
    body = s.strip("|")
    return bool(body) and all(set(c) <= set("-: ") for c in body.split("|"))


def _md_tables(markdown):
    """解析 Markdown 表格：返回 [(表头 list, 数据行 list[list])...]。"""
    tables, rows = [], []
    for raw in str(markdown).splitlines():
        s = raw.strip()
        if s.startswith("|") and s.endswith("|") and s.count("|") >= 2:
            if _is_sep_row(s):
                continue                    # 分隔行不入数据
            rows.append([c.strip() for c in s.strip("|").split("|")])
        else:
            if len(rows) >= 2:
                tables.append((rows[0], rows[1:]))
            rows = []
    if len(rows) >= 2:
        tables.append((rows[0], rows[1:]))
    return tables


def _md_to_docx(markdown, out_path):
    from docx import Document
    doc = Document()
    lines = str(markdown).splitlines()
    i = 0
    while i < len(lines):
        raw = lines[i].strip()
        # Markdown 表格块（2026-09-30 补齐：此前表格被当普通段落写成
        # 竖线文本——周报类产物的核心财务数据表全部丢失表格形态）
        if raw.startswith("|") and raw.endswith("|") and raw.count("|") >= 2:
            block = []
            while i < len(lines):
                r = lines[i].strip()
                if r.startswith("|") and r.endswith("|") and r.count("|") >= 2:
                    if not _is_sep_row(r):
                        block.append([c.strip()
                                      for c in r.strip("|").split("|")])
                    i += 1
                    continue
                break
            if block:
                cols = max(len(r) for r in block)
                tbl = doc.add_table(rows=len(block), cols=cols)
                try:
                    tbl.style = "Table Grid"
                except Exception:
                    pass
                for ri, row in enumerate(block):
                    for ci in range(cols):
                        cell = tbl.cell(ri, ci)
                        cell.text = _clean(row[ci]) if ci < len(row) else ""
                        if ri == 0:          # 表头加粗
                            for pr in cell.paragraphs:
                                for rn in pr.runs:
                                    rn.font.bold = True
                continue
            i += 1
            continue
        s = _clean(raw)
        if not s:
            i += 1
            continue
        m = re.match(r"^(#{1,4})\s+(.*)$", s)
        if m:
            doc.add_heading(m.group(2), min(len(m.group(1)), 4))
        elif re.match(r"^[-*]\s+", s):
            doc.add_paragraph(re.sub(r"^[-*]\s+", "", s), style="List Bullet")
        elif re.match(r"^\d+[.、)]\s*", s):
            doc.add_paragraph(re.sub(r"^\d+[.、)]\s*", "", s),
                              style="List Number")
        elif s.startswith(">"):
            doc.add_paragraph(s.lstrip("> "), style="Intense Quote")
        else:
            doc.add_paragraph(s)
        i += 1
    doc.save(out_path)
    return out_path


def _md_to_xlsx(markdown, out_path):
    import openpyxl
    from openpyxl.styles import Font
    tables = _md_tables(markdown)
    if not tables:
        return ""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    header, rows = tables[0]
    ws.append(header)
    for c in ws[1]:
        c.font = Font(bold=True)
    for r in rows:
        ws.append(r)
    wb.save(out_path)
    return out_path


def _md_to_pptx(markdown, out_path):
    from pptx import Presentation
    prs = Presentation()
    slide = None
    for raw in str(markdown).splitlines():
        s = _clean(raw.rstrip())
        if not s:
            continue
        m = re.match(r"^##\s+(?!#)(.*)$", s)        # ## 二级标题 = 新页
        if m:
            slide = prs.slides.add_slide(prs.slide_layouts[1])
            slide.shapes.title.text = m.group(1)
            continue
        h1 = re.match(r"^#\s+(.*)$", s)
        if h1 and slide is None:
            slide = prs.slides.add_slide(prs.slide_layouts[0])
            slide.shapes.title.text = h1.group(1)
            continue
        if slide is None:
            slide = prs.slides.add_slide(prs.slide_layouts[1])
            slide.shapes.title.text = "概览"
        if re.match(r"^[-*]\s+", s):
            slide.placeholders[1].text_frame.add_paragraph().text = \
                re.sub(r"^[-*]\s+", "", s)
        elif re.match(r"^#{3,}\s+", s):
            slide.placeholders[1].text_frame.add_paragraph().text = \
                re.sub(r"^#{3,}\s+", "", s)
        else:
            slide.placeholders[1].text_frame.add_paragraph().text = s
    if slide is None:
        return ""
    prs.save(out_path)
    return out_path


def strip_code_blocks(markdown):
    """剥离 fenced 代码块（脚本不是用户要的文档内容）。"""
    return re.sub(r"```[\s\S]*?```", "", str(markdown))


def export_docx(markdown, md_path):
    """导出 Markdown 为同名 .docx（与 docgen 共用同一实现）。"""
    try:
        return _md_to_docx(markdown, os.path.splitext(md_path)[0] + ".docx")
    except Exception:
        return ""


def export_target(kind, markdown, out_dir, base_name):
    """把 Markdown 正文转换为指定格式真实文件。返回 (path, kind) 或 ("", "")。

    kind: docx | xlsx | pptx（pdf 需渲染引擎暂不支持，返回空并保留正文）。
    """
    kind = str(kind or "").lower()
    if kind not in ("docx", "xlsx", "pptx"):
        return "", ""
    src = str(markdown or "").strip()
    if len(strip_code_blocks(src).strip()) < 80:
        return "", ""               # 内容过薄，不强行生成空文件
    try:
        os.makedirs(out_dir, exist_ok=True)
        out_path = os.path.join(out_dir, "%s.%s" % (base_name, kind))
        if kind == "docx":
            path = _md_to_docx(src, out_path)
        elif kind == "xlsx":
            path = _md_to_xlsx(src, out_path)
        else:
            path = _md_to_pptx(src, out_path)
        return (path, kind) if path else ("", "")
    except Exception:
        return "", ""
