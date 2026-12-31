# -*- coding: utf-8 -*-
"""core/docgen.py —— 自主文档生成引擎（2026-09-29）。

链路：用户需求 -> detect_doc_intent（纯关键词零成本识别类型）-> 前端确认卡
（类型/标题/大纲可改）-> iter_generate 分章节 GLM 生成（上下文注入上传
文件摘录，与技能执行同一条「服务端预提取」链路）-> markdown 落盘 +
meta 修订历史 -> revise 指令迭代（原地覆盖 + 历史入档）。

复合模式（2026-09-29 第二轮升级，治「总结文件+生成文档」类任务被吞）：
- detect_doc_intent 返回 needs_source：文本同时要求「总结/提炼上传文件」
  时为 True——「帮我总结文件的主要内容，并生成一份word文档」这类请求
  绝不再被识别成单纯建文档（用户实测暴露：总结半句被丢弃、技能零调用）；
- needs_source=True 时生成前先调用对应技能（pdf/docx/xlsx/pptx，
  execute_skill 真实走技能系统）总结源文件，产出注入各章节——绝不跳过
  总结、绝不绕开技能；技能失败回退服务端摘录（extract.txt），
  两者皆无才 ok=false（有附件可读时绝不静默丢内容）；
- format=docx：python-docx 导出同名 Word 版（生成与修订均同步重导出）。

设计约束：
- 识别绝不调 LLM（preview 瞬时返回，绝不拖慢主链路）；
- 大纲来自 DOC_TYPES 模板（用户确认即最终大纲，逐节生成时由模型展开）；
- 每章节独立一次 GLM 调用——单章失败仅占位标注，绝不整体失败；
- 生成与修订全部落盘 DOCS_OUTPUT_DIR，修订=原地覆盖同一名文件 + 历史
  记入 meta（对齐用户「原地更新、不另存新文件」的文档铁律）；
- 数据真实性：写作规范强制「资料不足处标注【待补充】，绝不编造数据」。
"""
import io
import json
import os
import re
import time
import uuid

from backend.core import llm_client, skill_loader
from backend.core.skill_loader import _load_extract_excerpt

# 输出目录：默认 = nexus 根的上一级（桌面 Skill Agent）/nexus_docs；
# NEXUS_DOCS_DIR 环境变量仅供测试隔离覆盖。
_NEXUS_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCS_OUTPUT_DIR = (os.environ.get("NEXUS_DOCS_DIR")
                   or os.path.join(os.path.dirname(_NEXUS_ROOT), "nexus_docs"))

# 单章生成 token 预算（章节级生成/整档修订都是结构化长文，给足思考+正文）
SECTION_MAX_TOKENS = 32768

# ============ 文档类型注册表（关键词 -> 默认大纲 -> 写作规范） ============
DOC_TYPES = {
    "requirements": {
        "label": "需求文档",
        "keywords": ("需求文档", "需求说明", "需求规格", "PRD", "prd",
                     "功能需求", "用户故事", "需求分析"),
        "sections": ["项目背景与目标", "用户与使用场景", "功能需求清单",
                     "非功能性需求", "验收标准", "风险与待定项"],
        "hints": "需求条目必须可验证（编号 + 优先级）；每个功能点写清"
                 "「输入/行为/输出」；范围之外的内容明确列入「暂不实现」。",
    },
    "design": {
        "label": "设计文档",
        "keywords": ("设计文档", "概要设计", "详细设计", "架构设计",
                     "技术方案", "设计方案"),
        "sections": ["背景与目标", "总体架构", "模块与职责划分",
                     "关键流程与数据流", "接口与数据结构", "异常与边界处理",
                     "实施计划"],
        "hints": "架构分层必须与项目资料中的实际目录/模块对应；关键决策"
                 "写明「备选方案与取舍理由」；引用资料中的模块名时保持原名。",
    },
    "api": {
        "label": "API 文档",
        "keywords": ("api文档", "api 文档", "接口文档", "接口说明",
                     "api说明", "接口列表"),
        "sections": ["接口总览", "通用约定（鉴权/编码/错误码）",
                     "接口明细", "调用示例", "变更记录"],
        "hints": "每个接口固定小节：方法与路径 / 请求参数表 / 响应字段表 /"
                 " 示例；参数表格必须含「类型/必填/说明」三列；示例值取自"
                 "项目资料，资料缺失处标【待补充】。",
    },
    "manual": {
        "label": "使用手册",
        "keywords": ("使用手册", "用户手册", "操作指南", "使用指南",
                     "操作手册", "帮助文档", "上手教程"),
        "sections": ["产品简介", "安装与启动", "功能使用说明",
                     "常见问题 FAQ", "故障排查", "附录（快捷键/术语表）"],
        "hints": "面向最终用户，按「目标 -> 步骤 -> 结果」写操作；每步用"
                 "有序列表；界面元素用原文；避免内部实现细节。",
    },
    "report": {
        "label": "项目报告",
        "keywords": ("项目报告", "总结报告", "进展报告", "项目总结",
                     "汇报材料", "结项报告", "项目汇报"),
        "sections": ["项目概述", "已完成工作", "关键成果与数据",
                     "存在问题与改进", "下一步计划"],
        "hints": "成果与数据必须来自项目资料，绝不虚构指标；未提供的"
                 "数据一律写【待补充】；按时间/模块组织，结论先行。",
    },
}

_TYPE_LABELS = {k: v["label"] for k, v in DOC_TYPES.items()}

# 意图前置触发词：文本必须包含「文档/报告/手册」类词才进一步匹配类型，
# 避免「帮我总结这段代码」这类普通请求被误判为文档任务
_DOC_TRIGGER = ("文档", "报告", "手册", "指南", "教程", "说明书", "方案",
                "prd")
# 标题降噪：从需求文本剥掉这些口语前缀/引导词后取剩余主干做默认标题
_TITLE_STRIP = ("帮我写", "帮我生成", "帮我出", "请写", "请生成", "写一份",
                "写一个", "生成一份", "生成一个", "整理一份", "输出一份",
                "给我写", "帮我整理", "写", "生成", "整理")

# 复合模式触发（2026-09-29）：总结/提炼类动词 + 文件类对象同时出现 ->
# needs_source=True，生成前先走技能系统总结源文件
_SOURCE_VERBS = ("总结", "概括", "提炼", "摘要", "翻译", "解析", "分析",
                 "解读", "审阅", "提取", "梳理")


def default_outline(doc_type):
    """类型默认大纲（确认卡的初始值，用户可自由增删改）。"""
    return list(DOC_TYPES.get(doc_type, {}).get("sections", []))


def _needs_source(text):
    """复合意图判定：总结/提炼类动词 + 文件类对象同时出现 -> True。

    「帮我总结文件的主要内容，并生成一份word文档」-> True；
    「帮我写一份登录模块的设计文档」-> False（无文件对象）；
    「帮我写一份项目报告，总结一下项目进展」-> False（无文件对象）。
    """
    t = str(text or "")
    if not any(v in t for v in _SOURCE_VERBS):
        return False
    return bool(re.search(r"文件|附件|pdf|上传", t, re.I))


def _detect_format(low):
    """输出格式识别：提到 word/docx/.doc -> "docx"（python-docx 导出）。

    用「word + 文档」相邻匹配而非裸 word，避免 keyword 等英文词误伤。
    """
    if ("docx" in low or re.search(r"word\s*文档", low)
            or re.search(r"\.docx?\b", low)):
        return "docx"
    return "md"


def detect_doc_intent(text):
    """纯关键词意图识别（零 LLM，瞬时）：命中返回类型 + 默认大纲。

    返回 {matched, doc_type, label, title, outline, needs_source, format}；
    未命中 matched=False。
    - needs_source：文本同时要求「总结/提炼上传文件」时为 True——生成前
      先调用对应技能（pdf/docx/xlsx/pptx）总结源文件（复合模式）；
    - format：提到 word/docx 时为 "docx"，默认 "md"。
    """
    t = str(text or "").strip()
    low = t.lower()
    if not t or not any(w in low for w in _DOC_TRIGGER):
        return {"matched": False}
    hit = None
    for dt, spec in DOC_TYPES.items():
        for kw in spec["keywords"]:
            if kw in low:
                hit = {"matched": True, "doc_type": dt,
                       "label": spec["label"],
                       "title": _default_title(t, spec["label"]),
                       "outline": default_outline(dt)}
                break
        if hit:
            break
    if hit is None:
        # 有文档触发词但类型不明：按需求文档兜底（确认卡上用户可改类型）
        hit = {"matched": True, "doc_type": "requirements",
               "label": _TYPE_LABELS["requirements"],
               "title": _default_title(t, _TYPE_LABELS["requirements"]),
               "outline": default_outline("requirements")}
    hit["needs_source"] = _needs_source(t)
    hit["format"] = _detect_format(low)
    return hit


def _default_title(text, label):
    """从需求文本剥离口语前缀，取主干拼默认标题（用户可改，启发式即可）。"""
    s = text.strip()
    for w in _TITLE_STRIP:
        if s.startswith(w):
            s = s[len(w):]
            break
    s = s.strip("，。,:：!！?？ 、")
    s = re.sub(r"(需求文档|设计文档|接口文档|API文档|api文档|API 文档|"
               r"使用手册|用户手册|操作指南|项目报告|总结报告|说明书|"
               r"文档|报告|手册|指南)", "", s).strip("的 之 ，。 ")
    return (s or label)[:40]


# ============ 生成（NDJSON 事件流：start -> [stage*] -> section* -> done） ==
def iter_generate(question, doc_type, title, outline, model, api_key,
                  uploaded_files=None, needs_source=False, fmt="md"):
    """逐章节生成文档并落盘，yield 事件 dict（与 /api/execute 同风格）。

    事件序列：
      start      {total, title, doc_type, label}
      stage      {stage:"skill", message}             复合模式：技能总结开始
      stage_done {stage:"skill", skill, chars, ok}   复合模式：技能总结结束
      section    {i, total, title, chars, error}      每章完成
      done       {ok, doc_id, path, markdown, docx?, message}
    单章失败不终止：占位标注原因继续；全部失败才 done(ok=false)。

    needs_source=True（复合模式）：先调用 pdf/docx/xlsx/pptx 技能
    （execute_skill，真实走技能系统）总结源文件，产出作为 [源文件材料]
    注入各章节——「总结文件 + 生成文档」类复合任务绝不跳过总结、绝不
    绕开技能；技能失败回退服务端摘录（extract.txt），两者皆无才失败。
    """
    spec = DOC_TYPES.get(doc_type) or DOC_TYPES["requirements"]
    sections = [str(s).strip() for s in (outline or [])
                if str(s).strip()] or default_outline(doc_type)
    total = len(sections)
    yield {"type": "start", "total": total, "title": title,
           "doc_type": doc_type, "label": spec["label"]}

    files = [str(p).strip() for p in (uploaded_files or []) if str(p).strip()]
    source_block = ""
    if needs_source:
        if not files:
            yield {"type": "done", "ok": False,
                   "message": "该任务需要先读取上传文件：请先上传附件"
                              "（如 PDF）再生成文档"}
            return
        yield {"type": "stage", "stage": "skill",
               "message": "正在调用技能总结源文件……"}
        summary, skill_id = _summarize_via_skill(files, model, api_key)
        yield {"type": "stage_done", "stage": "skill",
               "skill": skill_id, "chars": len(summary),
               "ok": bool(summary)}
        source_block = _source_block(summary, files)
        if not source_block:
            yield {"type": "done", "ok": False,
                   "message": "源文件总结失败且无可用摘录（请检查附件"
                              "格式与内容后重试）"}
            return

    files_block = source_block or _files_block(uploaded_files)
    parts, errs = [], []
    for i, sec in enumerate(sections, 1):
        body, err = _gen_section(question, title, spec, sections, i,
                                 files_block, model, api_key)
        parts.append(body)
        errs.append(bool(err))
        yield {"type": "section", "i": i, "total": total,
               "title": sec, "chars": len(body), "error": err}

    if all(errs):
        yield {"type": "done", "ok": False,
               "message": "全部章节生成失败（请检查 API Key / 网络）"}
        return
    markdown = "# %s\n\n> 由 Nexus 自主生成 · %s · %s\n\n%s\n" % (
        title, spec["label"],
        time.strftime("%Y-%m-%d %H:%M"),
        "\n\n".join(parts))
    doc_id, path = _save_document(title, doc_type, markdown, fmt=fmt)
    done = {"type": "done", "ok": True, "doc_id": doc_id, "path": path,
            "markdown": markdown,
            "message": "已生成 %d 节并保存" % total}
    if fmt == "docx":
        docx_path = export_docx(markdown, path)
        done["docx"] = docx_path
        if docx_path:
            done["message"] = "已生成 %d 节并保存（Word + Markdown）" % total
    yield done


def _gen_section(question, title, spec, sections, idx, files_block,
                 model, api_key):
    """单章生成：失败返回占位段落（绝不抛出、绝不整体失败）。"""
    sec = sections[idx - 1]
    siblings = "、".join("%d.%s" % (j, s) for j, s in enumerate(sections, 1)
                         if j != idx)
    system = (
        "你是资深技术文档作者，正在撰写《%s》（%s）的第 %d 章「%s」。\n"
        "写作规范：%s\n"
        "全文大纲：%s\n"
        "- 只输出本章 Markdown 正文，以「## %s」二级标题开头；\n"
        "- 结构清晰、格式规范：善用小节/列表/表格，重点加粗；\n"
        "- 内容必须与提供的项目资料一致，绝不编造资料中不存在的数据，"
        "资料不足处明确标注【待补充】；\n"
        "- 不要输出其他章节的内容（%s），不要写总结语。"
        % (title, spec["label"], idx, sec, spec["hints"],
           "、".join("%d.%s" % (j, s) for j, s in enumerate(sections, 1)),
           sec, siblings or "无"))
    user = "[用户需求]\n%s\n%s" % (question, files_block)
    try:
        body = llm_client.chat(api_key, model,
                               [{"role": "system", "content": system},
                                {"role": "user", "content": user}],
                               max_tokens=SECTION_MAX_TOKENS)
        body = str(body or "").strip()
        if not body:
            raise ValueError("模型返回空正文")
        if not body.startswith("#"):
            body = "## %s\n\n%s" % (sec, body)
        return body, ""
    except Exception as e:
        return ("## %s\n\n> ⚠️ 本章生成失败（%s）。可在「应用修改」中"
                "下达补写指令。" % (sec, str(e)[:80])), str(e)[:120]


def _files_block(uploaded_files):
    """上传资料摘录块（与技能执行同源：读伴随 *.extract.txt）。"""
    if not uploaded_files:
        return ""
    chunks = []
    for p in uploaded_files:
        sp = str(p).strip()
        if not sp:
            continue
        excerpt = _load_extract_excerpt(sp)
        if excerpt:
            chunks.append("- %s\n【资料摘录】\n%s" % (os.path.basename(sp),
                                                     excerpt))
    if not chunks:
        return ""
    return ("\n\n[项目资料（用户上传，摘录自文件原文）]\n%s"
            % "\n\n".join(chunks))


# ============ 复合模式：源文件总结走技能系统（2026-09-29） ============
_SKILL_BY_EXT = {".pdf": "pdf", ".docx": "docx", ".xlsx": "xlsx",
                 ".pptx": "pptx"}


def _summarize_via_skill(files, model, api_key):
    """按首个附件扩展名选技能（pdf/docx/xlsx/pptx），execute_skill 真实
    调用技能总结源文件；无匹配技能或失败返回 ("", skill_id)——调用方
    回退服务端摘录（extract.txt），绝不静默丢内容。"""
    paths = [os.path.abspath(str(p)) for p in files if str(p).strip()]
    if not paths:
        return "", ""
    skill_id = _SKILL_BY_EXT.get(os.path.splitext(paths[0])[1].lower(), "")
    if not skill_id:
        return "", ""
    question = (
        "请总结以下用户上传文件的主要内容：用中文输出结构化要点"
        "（小标题+要点列表，合计不超过 1000 字），覆盖文档主题、章节"
        "结构与关键结论/数据；资料不足处标注【待补充】，绝不编造：\n%s"
        % "\n".join("- %s" % p for p in paths))
    try:
        ans = skill_loader.execute_skill(skill_id, question, api_key, model,
                                         uploaded_files=paths)
    except Exception:
        return "", skill_id
    if isinstance(ans, (tuple, list)):
        ans = ans[0] if ans else ""
    return str(ans or "").strip(), skill_id


def _source_block(summary, files):
    """复合模式源材料块：技能总结 + 服务端摘录兜底（双层保险）。"""
    chunks = []
    if summary:
        chunks.append("【源文件总结（技能产出）】\n%s" % summary)
    ex = _files_block(files)
    if ex:
        chunks.append(ex.strip())
    if not chunks:
        return ""
    return ("\n\n[源文件材料（用户上传文件的总结与摘录，文档内容必须"
            "以此为事实依据）]\n%s" % "\n\n".join(chunks))


# ============ Word 导出（2026-09-30 实现迁移至 file_export.py，同源转换） ====
def export_docx(markdown, md_path):
    """导出 Markdown 为同名 .docx（实现见 file_export.export_docx）。"""
    from backend.core.file_export import export_docx as _export
    return _export(markdown, md_path)


# ============ 修订迭代（原地覆盖 + 历史入档） ============
def revise(doc_id, instruction, model, api_key):
    """按用户指令修订已生成文档：原地覆盖同一名文件，历史记入 meta。

    返回 {ok, doc_id, path, markdown, revisions, docx}；文档不存在/修订
    失败抛 ValueError（端点层翻译 404/502）。Word 版（meta.format=docx）
    随修订同步重导出。
    """
    path, meta = _load_doc(doc_id)
    with io.open(path, "r", encoding="utf-8") as f:
        current = f.read()
    system = (
        "你是文档修订助手。在保持整体结构、Markdown 格式规范与既有正确"
        "内容的前提下，严格按修改指令更新文档：只改指令涉及的部分，"
        "其余原样保留；新增内容同样遵守「与资料一致、不足处标【待补充】」"
        "的数据真实性要求。直接输出修订后的完整文档 Markdown，不要任何"
        "解释或前后缀。")
    user = "[当前文档]\n%s\n\n[修改指令]\n%s" % (current, instruction)
    out = llm_client.chat(api_key, model,
                          [{"role": "system", "content": system},
                           {"role": "user", "content": user}],
                          max_tokens=SECTION_MAX_TOKENS)
    out = str(out or "").strip()
    if not out:
        raise ValueError("模型返回空正文，修订未生效")
    if not out.startswith("#"):
        out = current.split("\n", 1)[0] + "\n\n" + out   # 保留 H1 标题行
    stamp = time.strftime("%Y-%m-%d %H:%M")
    meta.setdefault("revisions", []).append(
        {"time": stamp, "instruction": str(instruction)[:200]})
    meta["updated"] = stamp
    with io.open(path, "w", encoding="utf-8") as f:
        f.write(out)
    docx_path = ""
    if meta.get("format") == "docx":
        docx_path = export_docx(out, path)
    _save_meta(doc_id, meta)
    return {"ok": True, "doc_id": doc_id, "path": path, "markdown": out,
            "revisions": meta["revisions"], "docx": docx_path}


# ============ 落盘与索引 ============
def _slug(title):
    s = re.sub(r'[\\/:*?"<>|\s]+', "_", str(title)).strip("_")
    return (s or "文档")[:50]


def _meta_path(doc_id):
    return os.path.join(DOCS_OUTPUT_DIR, "%s.meta.json" % doc_id)


def _save_document(title, doc_type, markdown, fmt="md"):
    """保存 markdown + meta（同 doc_id 原地覆盖；返回 (doc_id, path)）。"""
    os.makedirs(DOCS_OUTPUT_DIR, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    doc_id = "doc_%s_%s" % (stamp, uuid.uuid4().hex[:6])   # 纯 ASCII 供修订寻址
    path = os.path.join(DOCS_OUTPUT_DIR, "%s.md" % _slug(title))
    with io.open(path, "w", encoding="utf-8") as f:
        f.write(markdown)
    _save_meta(doc_id, {"doc_id": doc_id, "title": title,
                        "doc_type": doc_type, "path": path,
                        "format": fmt,
                        "created": stamp, "updated": stamp,
                        "revisions": []})
    return doc_id, path


def _save_meta(doc_id, meta):
    with io.open(_meta_path(doc_id), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)


def _load_doc(doc_id):
    """按 doc_id 加载 meta 与正文；不存在抛 ValueError（端点转 404）。"""
    if not re.match(r"^[A-Za-z0-9_\-]{1,120}$", str(doc_id or "")):
        raise ValueError("非法文档 ID")
    mp = _meta_path(doc_id)
    if not os.path.isfile(mp):
        raise ValueError("文档不存在或已删除")
    with io.open(mp, "r", encoding="utf-8") as f:
        meta = json.load(f)
    return meta["path"], meta


def list_docs(limit=20):
    """近期文档列表（新在前）：{doc_id,title,doc_type,updated,revisions}。"""
    if not os.path.isdir(DOCS_OUTPUT_DIR):
        return []
    items = []
    for n in os.listdir(DOCS_OUTPUT_DIR):
        if not n.endswith(".meta.json"):
            continue
        try:
            with io.open(os.path.join(DOCS_OUTPUT_DIR, n),
                         "r", encoding="utf-8") as f:
                m = json.load(f)
            items.append({"doc_id": m.get("doc_id"),
                          "title": m.get("title"),
                          "doc_type": m.get("doc_type"),
                          "updated": m.get("updated"),
                          "revisions": len(m.get("revisions") or [])})
        except Exception:
            continue
    items.sort(key=lambda x: str(x.get("updated") or ""), reverse=True)
    return items[:limit]
