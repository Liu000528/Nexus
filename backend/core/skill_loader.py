# -*- coding: utf-8 -*-
"""core/skill_loader.py —— skills/ 目录全生命周期（扫描 / 解压 / 执行 / 清理 / 入库）。

由旧版 skills_manager.py（扫描）与 skill_loader.py（生命周期）合并而来，
一切围绕 skills/ 目录的文件操作集中于此：

- 扫描：    ensure_skills_dir / parse_skill_md / scan_skills / skill_embedding_text
- 解压：    find_resource_zip / lazy_load_skill（Zip Slip 防护）
- 执行：    execute_skill（解压 -> 读指令与资源 -> LLM -> finally 强制清理）
- 流水线：  execute_pipeline（Skill Net 计划执行，逐个 yield 状态事件 + 最终组装）
- 自生长：  validate_skill_id / build_skill_frontmatter / save_skill（草稿确认后入库）

懒加载边界（延续）：常驻磁盘的只有 SKILL.md 与 resources.zip；
解压内容位于 tmp/session_{timestamp}/{skill_id}/，用完即删，即使执行报错也清理。
"""
import logging
import io
import json
import os
import queue
import re
import shutil
import threading
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import yaml

from backend import config
from backend.core import abort_registry, llm_client, runner as code_runner

log = logging.getLogger("nexus.skill")

# skill_id 合法字符（草稿校验）：仅字母/数字/下划线
SKILL_ID_RE = re.compile(r"^[A-Za-z0-9_]+$")

# 单个资源文件读取上限（避免 token 浪费）
RESOURCE_EXCERPT_LIMIT = 500

# 前序产出注入 Prompt 的精炼上限（Skill Net 上下文最小化约束）
CONTEXT_REFINE_LIMIT = 1200

# 每文件注入 Prompt 的内容摘录上限（2026-09-29 附件预提取链路）
FILE_EXCERPT_CHARS = 6000

# 上传附件的伴随提取文本后缀（upload 落盘时由 file_extract 生成；
# 与 chat._resolve_upload_files 的过滤约定一致——伴随文件绝不当附件注入）
_EXTRACT_SUFFIX = ".extract.txt"


def _load_extract_excerpt(path):
    """读取路径的伴随提取文本（<path>.extract.txt），截取前 FILE_EXCERPT_CHARS。

    无伴随文件 / 读取失败一律返回空串——绝不阻断执行（回退为纯路径注入）。
    """
    try:
        with open(str(path) + _EXTRACT_SUFFIX, "r",
                  encoding="utf-8", errors="replace") as fh:
            return fh.read(FILE_EXCERPT_CHARS).strip()
    except OSError:
        return ""

# 合并任务标记（planner 合并同类项后的 sub_task 前缀；执行侧据此在系统
# 提示词附加[输出结构强制]：按编号顺序一次性输出全部部分，禁止拆分/重复）
MERGE_MARKER = "【合并任务】"

# 同技能被连续多次调用时的防重复强制提醒（2026-09-27 用户拍板原文）
REPEAT_REMINDER = (
    "注意：请把所有相关的文字解释、步骤说明都整合到这一次回答中。"
    "如果你是第二次（或更多次）被调用，绝对禁止重复输出上一次已经给出的"
    "代码与段落，只补充新的内容即可。"
)

# ============ 复杂度识别（动态 Token 预算依据，2026-09-27 用户拍板） ============
# 复杂任务语义关键词：深度逻辑推理 / 多步验证 / 复杂推导 / 调试排错。
# 仅作 Planner 未打标签或标签非法时的关键词兜底（planner 已优先让模型
# 在计划中直接输出 complexity 字段，无需额外 API 调用）。
# 注意"复杂"可命中"复杂度"等词：语义模糊时宁可靠向 complex——
# 预算多给只是慢一点，预算不足则正文为空（结果丢失）。
# ============ 工件提取落盘（2026-09-29，治「产物是裸代码不是文件」） ============
# 技能执行是纯 LLM 提示，产出天然是文本——HTML 全文档/长代码块若不落盘，
# 用户只能看到裸代码。本层把「完整工件」从回答中提取出来保存为真实文件，
# 正文原位置替换为占位说明；短代码片段（<600 字符）仍留在正文中。
_ARTIFACT_MIN_CHARS = 600
_ARTIFACT_PLACEHOLDER = ("\n\n> 📎 **产物已保存为文件：`%s`**"
                         "（见最终回答下方产物卡片）\n\n")
_ARTIFACT_EXTS = {"html": "html", "python": "py", "py": "py",
                  "javascript": "js", "js": "js", "css": "css",
                  "json": "json", "csv": "csv", "svg": "svg",
                  "xml": "xml", "markdown": "md", "md": "md",
                  "sql": "sql", "yaml": "yaml", "yml": "yml"}


def _extract_artifacts(answer, task_id, skill_id, step_no,
                       exclude_langs=None, force_langs=None,
                       force_min_chars=120):
    """从回答提取文件工件并落盘。返回 (替换占位后的正文, artifacts 列表)。

    规则（确定性代码，零 LLM）：
    1) fenced 代码块（```lang ...```）语言在白名单且 >= 600 字符 -> 按语言
       扩展名保存为 OUTPUTS_DIR/{task_id}/ 下的真实文件；
    2) 裸 HTML 全文档（<!DOCTYPE html 或 <html 起始、</html> 结束、
       >= 600 字符）-> 保存 .html；
    3) 命中项在正文原位置替换为「产物已保存为文件」占位；
    4) task_id 为空（无任务上下文）不落盘、原样返回——绝不影响测试与
       非任务链路。
    artifacts 每项：{name, path, ext, chars}。
    exclude_langs（2026-09-30）：文档目标格式场景下，脚本类语言（js/py
    等）的代码块不再作为工件落盘——那是 LLM 在纯提示环境下无法执行的
    脚本，不是用户要的文件。
    """
    text = str(answer or "")
    if not task_id or not text.strip():
        return text, []
    artifacts = []
    out_dir = os.path.join(config.OUTPUTS_DIR, str(task_id))
    counter = {"n": 0}

    def _save(body, ext):
        counter["n"] += 1
        name = "%s_step%s_%d.%s" % (skill_id or "artifact",
                                    int(step_no or 0), counter["n"], ext)
        path = os.path.join(out_dir, name)
        try:
            os.makedirs(out_dir, exist_ok=True)
            with io.open(path, "w", encoding="utf-8") as f:
                f.write(body if body.endswith("\n") else body + "\n")
        except OSError:
            return None
        return {"name": name, "path": path, "ext": ext, "chars": len(body)}

    # 1) fenced 代码块（带语言标注的完整工件）
    def _repl(mm):
        lang = (mm.group(1) or "").strip().lower()
        body = mm.group(2)
        ext = _ARTIFACT_EXTS.get(lang)
        if not ext:
            return mm.group(0)
        forced = bool(force_langs and lang in force_langs)
        threshold = force_min_chars if forced else _ARTIFACT_MIN_CHARS
        if len(body) < threshold:
            return mm.group(0)          # 短片段/白名单外：留在正文
        if exclude_langs and lang in exclude_langs and not forced:
            return mm.group(0)          # 脚本类：文档目标场景不算工件
        info = _save(body, ext)
        if not info:
            return mm.group(0)          # 写盘失败：正文保底原样
        artifacts.append(info)
        return _ARTIFACT_PLACEHOLDER % info["name"]

    text = re.sub(r"```([\w+-]*)[ \t]*\n([\s\S]*?)```", _repl, text)

    # 2) 裸 HTML 全文档（LLM 直接输出 HTML 不带 fence 的常见形态）
    m = re.search(r"(<!DOCTYPE\s+html[\s\S]*?</html>|<html[\s\S]*?</html>)",
                  text, re.I)
    if m and len(m.group(1)) >= _ARTIFACT_MIN_CHARS:
        info = _save(m.group(1), "html")
        if info:
            artifacts.append(info)
            text = text.replace(m.group(1),
                                _ARTIFACT_PLACEHOLDER % info["name"])
    return text, artifacts


# ============ 文档目标格式转换（2026-09-30，治「要 Word 却产出 .js」） ====
_SCRIPT_LANGS = {"js", "javascript", "py", "python", "java", "c", "cpp",
                 "go", "rust", "ts", "typescript", "php", "ruby", "sh",
                 "bash", "shell"}


def _target_file_format(text):
    """检测用户明确要求的文件格式。返回 docx/xlsx/pptx/None（优先级
    docx > xlsx > pptx；pdf 需渲染引擎暂不支持，返回 None 保留正文）。"""
    t = str(text or "")
    if re.search(r"word\s*文档|word\s*文件|生成\s*word|docx|word\s*版", t, re.I):
        return "docx"
    if re.search(r"excel|xlsx|电子表格|表格文件", t, re.I):
        return "xlsx"
    if re.search(r"pptx?|幻灯片|演示文稿", t, re.I):
        return "pptx"
    return None


def _convert_target_file(answer, target, task_id, skill_id, step_no):
    """把回答正文（剥离代码块后）确定性转换为用户指定格式的真实文件。

    返回 (追加占位后的正文, artifacts)；内容过薄/转换失败返回原文与
    空列表——绝不阻断、绝不生成空文件。
    """
    from backend.core import file_export
    src = file_export.strip_code_blocks(answer)
    if len(src.strip()) < 80:
        return answer, []
    base = re.sub(r'[\\/:*?"<>|\s]+', "_",
                  str(skill_id))[:30] + "_step%s" % int(step_no or 0)
    out_dir = os.path.join(config.OUTPUTS_DIR, str(task_id))
    path, kind = file_export.export_target(target, src, out_dir, base)
    if not path:
        return answer, []
    info = {"name": os.path.basename(path), "path": path, "ext": kind,
            "chars": len(src)}
    label = {"docx": "Word", "xlsx": "Excel", "pptx": "PPT"}.get(kind, kind)
    placeholder = ("\n\n> 📎 **已按您要求的格式生成文件：`%s`**（%s 真实"
                   "文件，见最终回答下方产物卡片）\n\n"
                   % (info["name"], label))
    return answer.rstrip() + placeholder, [info]


# ============ 四档动态预算判定（2026-09-29，三维信号评分制） ============
# 信号维度：①复杂度（推理深度）②类型（生成型 vs 修改/问答型）③预期长度。
# 取值依据见 config.COMPLEXITY_PARAMS 注释；effort 只用 low/high 两档。
_COMPLEXITY_STRONG = (   # 强复杂度信号（命中即 complex：思考是质量核心）
    "推导", "证明", "调试", "bug", "死循环", "排错", "死锁",
    "边界条件", "动态规划", "红黑树", "多步", "逐步验证", "展开过程",
    "逐层", "算法", "并发",
)
_COMPLEXITY_WEAK = (     # 一般复杂度信号（累计 2 分才升级）
    "递归", "验证", "优化", "复杂", "数学", "架构", "权衡", "方案对比",
    "多轮", "异常处理",
)
_TYPE_GEN = (            # 生成型类型（偏长输出）
    "写一份", "写一个", "生成一份", "生成一个", "编写", "起草", "创作",
    "报告", "文档", "手册", "表格", "演示", "实现", "脚本", "代码", "搭建",
)
_TYPE_EDIT = (           # 修改/问答型（偏短输出）
    "润色", "改写", "调整", "检查", "审查", "翻译", "是什么", "解释",
    "总结一下", "概括", "一句话",
)
_LEN_LONG = (            # 长度信号：预期回答长
    "详细", "完整", "全面", "深入", "一份", "整套", "系统", "长文",
    "万字", "多章节", "大型", "完整项目", "带示例", "逐步讲解",
)
_LEN_SHORT = (           # 长度信号：预期回答短
    "简单", "简短", "快速", "一句话", "简述", "大概", "粗略", "要点即可",
    "一下",
)


def classify_complexity(sub_task):
    """按子任务语义打复杂度标签（三维信号评分制，返回四档之一）。

    判定逻辑（顺序短路，可解释）：
    1) 强复杂度词命中，或一般复杂度词累计 >= 2 -> "complex"
       （推理是质量核心：32768/high，预算与思考优先）；
    2) 长度长信号 >= 2，或（生成型类型词命中且长信号 >= 1）-> "rich"
       （长输出但推理直接：16384/low，预算留给正文）；
    3) 短信号命中且无长信号 -> "brevity"
       （精答卷：4096/low，治「优化一下措辞」误烧 high 档）；
    4) 其余 -> "simple"（标准答：8192/low，原默认档）。
    """
    text = str(sub_task or "").lower()
    strong = sum(1 for w in _COMPLEXITY_STRONG if w in text)
    weak = sum(1 for w in _COMPLEXITY_WEAK if w in text)
    if strong >= 1 or weak >= 2:
        return "complex"
    gen = sum(1 for w in _TYPE_GEN if w in text)
    long_hits = sum(1 for w in _LEN_LONG if w in text)
    if long_hits >= 2 or (gen >= 1 and long_hits >= 1):
        return "rich"
    short_hits = sum(1 for w in _LEN_SHORT if w in text)
    edit = sum(1 for w in _TYPE_EDIT if w in text)
    # brevity 只给「轻量修改/问答」：生成型任务（gen>=1）绝不进 brevity
    # ——「帮我写一下报告」这类口语化长输出请求必须留在 simple/rich
    if short_hits >= 1 and long_hits == 0 and gen == 0:
        return "brevity"
    if edit >= 2 and long_hits == 0:
        return "brevity"      # 多个修改型词 + 无长信号：轻量修改任务
    return "simple"


def _is_auth_error(err):
    """鉴权类错误判定（401/Key）：重试无意义，跳过翻倍重试。"""
    e = str(err or "")
    return "401" in e or "Key" in e

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?", re.S)


# ============ skills/ 目录与 SKILL.md 解析 ============
def ensure_skills_dir(skills_dir=None):
    """确保 skills/ 目录存在（没有就自动创建），返回其路径。"""
    path = skills_dir or config.SKILLS_DIR
    os.makedirs(path, exist_ok=True)
    return path


def parse_skill_md(path):
    """解析 SKILL.md：返回 (frontmatter_dict | None, 正文 str)。"""
    with open(path, "r", encoding="utf-8") as f:
        text = f.read()
    m = _FRONTMATTER_RE.match(text)
    if not m:
        return None, text.strip()
    try:
        meta = yaml.safe_load(m.group(1))
    except yaml.YAMLError:
        return None, text[m.end():].strip()
    if not isinstance(meta, dict):
        return None, text[m.end():].strip()
    return meta, text[m.end():].strip()


# 技能库扫描缓存（2026-09-29 性能专项）：一次请求链路里 scan_skills 会被
# 调用 2~3 次（planner / api 层取 name / execute_pipeline / 指纹缓存），
# 每次都 listdir + 逐技能读 SKILL.md + yaml 解析。按「根目录 mtime +
# 各 SKILL.md mtime」做指纹，未变化直接返回缓存解析结果（深拷贝防调用方
# 原地修改污染缓存）。技能新增/删除会改根目录 mtime，编辑 SKILL.md 改
# 文件 mtime，均能正确失效。
_SCAN_CACHE = {"root": None, "stamp": None, "skills": None}


def _scan_stamp(root):
    """技能库指纹：根目录 mtime 与全部 SKILL.md mtime 的最大值（不存在=-1）。"""
    stamps = [os.path.getmtime(root)]
    try:
        for name in os.listdir(root):
            md_path = os.path.join(root, name, "SKILL.md")
            if os.path.isfile(md_path):
                stamps.append(os.path.getmtime(md_path))
    except OSError:
        pass
    return max(stamps)


def scan_skills(skills_dir=None):
    """遍历 skills/<dir>/SKILL.md，返回技能清单（mtime 指纹缓存）。

    数据规范：frontmatter 强制 skill_id（= 文件夹名，后台定位）与
    name（中文显示名，界面展示/推荐官优先使用）。
    每项：{skill_id, name, version, path, meta, body}；
    frontmatter 缺失或解析失败的技能跳过（不算错误，返回值中无该项）。
    """
    root = ensure_skills_dir(skills_dir)
    stamp = _scan_stamp(root)
    if (_SCAN_CACHE["root"] == root and _SCAN_CACHE["stamp"] == stamp
            and _SCAN_CACHE["skills"] is not None):
        import copy
        return copy.deepcopy(_SCAN_CACHE["skills"])
    skills = []
    for name in sorted(os.listdir(root)):
        skill_dir = os.path.join(root, name)
        md_path = os.path.join(skill_dir, "SKILL.md")
        if not os.path.isfile(md_path):
            continue
        meta, body = parse_skill_md(md_path)
        if meta is None:
            continue
        meta["skill_id"] = name                       # 后台定位恒用文件夹名
        skills.append({
            "skill_id": name,
            "name": str(meta.get("name") or name),    # 中文显示名优先，缺失回退
            "version": str(meta.get("version", "0.0.0")),
            "path": md_path,
            "meta": meta,
            "body": body,
        })
    _SCAN_CACHE.update({"root": root, "stamp": stamp, "skills": skills})
    import copy
    return copy.deepcopy(skills)


def drop_scan_cache():
    """清空技能库扫描缓存（测试隔离用；生产链路 mtime 指纹自动失效）。"""
    _SCAN_CACHE.update({"root": None, "stamp": None, "skills": None})


def skill_embedding_text(meta, body_head=None):
    """拼接 name/description/when_to_use/tags（+正文能力指纹）作为向量化文本。

    body_head（2026-10-01 检索加料）：SKILL.md 正文前 N 字——frontmatter
    四字段是"名片"，正文前缀补充"能力指纹"（工作流涉及的真实能力词），
    召回更准；取前 600 字控制稀释。
    """
    tags = meta.get("tags") or []
    if isinstance(tags, str):
        tags = [tags]
    text = (
        "name: %s\ndescription: %s\nwhen_to_use: %s\ntags: %s"
        % (
            meta.get("name", ""),
            meta.get("description", ""),
            meta.get("when_to_use", ""),
            " ".join(str(t) for t in tags),
        )
    )
    if body_head:
        text += "\n\ncapability_head: %s" % str(body_head).strip()[:600]
    return text


# ============ 解压生命周期（懒加载：用完即清） ============
def find_resource_zip(skill_id, skills_dir=None):
    """查找 skills/{skill_id}/resources.zip；存在返回路径，否则返回 None。"""
    root = skills_dir or config.SKILLS_DIR
    path = os.path.join(root, skill_id, "resources.zip")
    return path if os.path.isfile(path) else None


def _safe_extract(zf, dest):
    """解压（带 Zip Slip 防护：拒绝 zip 内的绝对路径/目录穿越成员）。"""
    real_dest = os.path.realpath(dest)
    for name in zf.namelist():
        target = os.path.realpath(os.path.join(dest, name))
        if not (target == real_dest or target.startswith(real_dest + os.sep)):
            raise ValueError("压缩包内含非法路径，已中止解压：%s" % name)
    zf.extractall(dest)


def lazy_load_skill(skill_id, skills_dir=None, session_ts=None):
    """会话级解压到 tmp/session_{timestamp}/{skill_id}/。

    - 无 resources.zip -> {extracted: False, reason: "该技能纯指令型，无需解压"}，
      不创建任何临时目录；
    - 有 -> 解压并返回第一层文件名列表（只列文件名，不读取内容）。
    """
    ts = session_ts or time.strftime("%Y%m%d_%H%M%S")
    session_dir = os.path.join(config.TMP_ROOT, "session_%s" % ts)
    zip_path = find_resource_zip(skill_id, skills_dir)
    if zip_path is None:
        return {
            "skill_id": skill_id,
            "session_dir": None,
            "files": [],
            "extracted": False,
            "reason": "该技能纯指令型，无需解压",
        }
    dest = os.path.join(session_dir, skill_id)
    os.makedirs(dest, exist_ok=True)
    with zipfile.ZipFile(zip_path) as zf:
        _safe_extract(zf, dest)
    files = sorted(os.listdir(dest))
    return {
        "skill_id": skill_id,
        "session_dir": session_dir,
        "files": files,
        "extracted": True,
        "reason": "",
    }


def read_first_resource(session_dir, skill_id):
    """读取解压出的第一个文本资源文件，返回 (文件名, 内容片段)。"""
    dest = os.path.join(session_dir, skill_id)
    if not os.path.isdir(dest):
        return "", ""
    for name in sorted(os.listdir(dest)):
        path = os.path.join(dest, name)
        if os.path.isfile(path) and name.lower().endswith((".txt", ".md")):
            try:
                with open(path, "r", encoding="utf-8", errors="ignore") as f:
                    return name, f.read()[:RESOURCE_EXCERPT_LIMIT]
            except OSError:
                continue
    return "", ""


def cleanup_session(session_dir):
    """强制删除会话临时目录，返回是否清理干净。"""
    if not session_dir or not os.path.isdir(session_dir):
        return True
    shutil.rmtree(session_dir, ignore_errors=True)
    if os.path.isdir(session_dir):
        # 兜底：逐项删除（应对个别文件删除失败的情况）
        for root, dirs, files in os.walk(session_dir, topdown=False):
            for name in files:
                try:
                    os.remove(os.path.join(root, name))
                except OSError:
                    pass
            for name in dirs:
                try:
                    os.rmdir(os.path.join(root, name))
                except OSError:
                    pass
        try:
            os.rmdir(session_dir)
        except OSError:
            pass
    return not os.path.isdir(session_dir)


# ============ 用户上传附件生命周期（2026-09-29：任务级，用完即清） ============
def uploads_dir(task_id):
    """任务上传附件目录：tmp/uploads/{task_id}/（config.UPLOADS_DIR 之下）。"""
    return os.path.join(config.UPLOADS_DIR, str(task_id or ""))


def cleanup_uploads(task_id):
    """强制删除任务上传目录（与 cleanup_session 同款 rmtree+逐项兜底）。

    调用时机（生命周期铁律）：执行 done(ok=true) 终态后的 finally——
    任务成功完成即用完即清；ok=false（失败/终止）保留供重试/恢复续跑，
    由 cleanup_stale_uploads 过期兜底防泄漏。
    """
    return cleanup_session(uploads_dir(task_id))


def cleanup_stale_uploads(max_age_hours=None):
    """兜底清理过期上传目录（上传端点每次调用时顺手执行，幂等低开销）。

    覆盖残留场景：任务失败/终止后用户放弃重试、直答短路、进程异常中断——
    这些路径不会触发 done(ok=true) 清理，靠 mtime 过期（默认 24h）兜底。
    """
    try:
        age = float(max_age_hours if max_age_hours is not None
                    else config.UPLOAD_STALE_HOURS)
    except (TypeError, ValueError):
        age = 24.0
    root = config.UPLOADS_DIR
    if not os.path.isdir(root):
        return 0
    cutoff = time.time() - age * 3600
    removed = 0
    try:
        for name in os.listdir(root):
            d = os.path.join(root, name)
            if not os.path.isdir(d):
                continue
            try:
                if os.path.getmtime(d) < cutoff:
                    if cleanup_session(d):
                        removed += 1
            except OSError:
                continue
    except OSError:
        pass
    return removed


def execute_skill(skill_id, question, api_key, model=None,
                  skills_dir=None, extra_context="", sub_task="",
                  on_delta=None, max_tokens=None, reasoning_effort=None,
                  repeat_count=1, uploaded_files=None, should_abort=None,
                  task_id=None, step_no=0, ref_skill_ids=None):
    """执行生命周期 = 解压 -> 执行 -> finally 强制清理。

    Skill Net 上下文最小化（核心约束）：
    - extra_context：前序技能产出的「精炼版」文本（调用方负责拼装截断），
      以 [前序产出精炼] 注入；只含产出正文，绝不携带历史消息/系统提示词；
    - sub_task：本步骤子任务（Planner 计划），以 [本步骤任务] 注入；
    - uploaded_files：用户上传附件绝对路径列表（2026-09-29），以
      [用户上传文件] 注入——技能（SKILL.md 脚本）可按绝对路径直接读取
      真实文件；
    - 技能 B 的完整 Prompt = [技能指令] + [资源信息] + [用户原始需求]
      + [用户上传文件] + [前序产出精炼] + [本步骤任务]。

    输出结构约束（2026-09-27 用户拍板，防过度拆分配套）：
    - sub_task 以 MERGE_MARKER 开头（合并同类项产生的多部分任务）时，
      系统提示词附加[输出结构强制]：严格按编号顺序一次性输出全部部分，
      禁止更改顺序、禁止拆成多次回答、禁止重复输出相同代码块；
    - repeat_count > 1（同一技能本次流水线内被再次调用）时，系统提示词
      附加[防重复强制]（REPEAT_REMINDER）：禁止重复输出上一次的代码，
      只补充新内容。

    动态 Token 预算与重试（2026-09-27 用户拍板）：
    - max_tokens / reasoning_effort 由调用方按步骤复杂度档位传入
      （config.COMPLEXITY_PARAMS；GLM-5.3 系列强制思考且 max_tokens 为
      「思考+正文」总预算，故必须分档）；
    - 兜底重试：正文为空（思考耗尽预算）或非鉴权类失败时，max_tokens
      翻倍后自动重试一次（如 8192 -> 16384）；Key 类失败与 max_tokens=None
      不重试（重试无意义）；重试仍失败 -> 错误写入 result.error，由流水线
      记日志并跳过该步骤继续执行，绝不卡死整个任务；
    - on_delta：增量文本回调（打字机实时渲染）。传入时改走
      llm_client.chat_stream 逐 chunk 回调并收集为完整回答；为 None 时
      走 llm.chat() 一次性返回；回调自身抛异常不中断生成。

    返回 dict：{skill_id, extracted, files, reason, resource_excerpt,
                answer, cleaned, error}
    """
    result = {
        "skill_id": skill_id,
        "extracted": False,
        "files": [],
        "reason": "",
        "resource_excerpt": "",
        "answer": "",
        "cleaned": False,
        "error": "",
        "aborted": False,
        "artifacts": [],
    }
    load = lazy_load_skill(skill_id, skills_dir)
    result["extracted"] = load["extracted"]
    result["files"] = load["files"]
    result["reason"] = load["reason"]
    session_dir = load["session_dir"]
    try:
        # 1) 读取 SKILL.md 正文（技能指令）
        md_path = os.path.join(skills_dir or config.SKILLS_DIR, skill_id, "SKILL.md")
        body = ""
        if os.path.isfile(md_path):
            _, body = parse_skill_md(md_path)
        # 2) 读取一个解压资源文件（模拟资源注入）
        resource_name, resource_excerpt = "", ""
        if load["extracted"]:
            resource_name, resource_excerpt = read_first_resource(session_dir, skill_id)
            if resource_name:
                result["resource_excerpt"] = "%s: %s" % (resource_name, resource_excerpt)
        # 3) 上下文注入：前序产出精炼 + 本步骤任务（均为可选块）
        context_block = ""
        if extra_context:
            context_block = ("\n\n[前序产出精炼]\n（请在此基础上继续，"
                             "不要重复已有内容）\n%s"
                             % str(extra_context)[:CONTEXT_REFINE_LIMIT])
        task_block = ""
        if sub_task and sub_task.strip() and sub_task.strip() != question.strip():
            task_block = "\n\n[本步骤任务]\n%s" % sub_task.strip()
        # 3.5) 用户上传附件注入（2026-09-29）：绝对路径 + 服务端预提取的
        # 内容摘录（upload 落盘时由 file_extract 写伴随 <path>.extract.txt）。
        # 技能执行是纯 LLM 提示——LLM 无法真正执行代码读文件，只有把提取
        # 出的文本内容注入 Prompt 才算真正「读到」文件（纯路径注入的缺陷
        # 正是 pdf 技能无法解析 PDF 的结构性根因）。
        files_block = ""
        if uploaded_files:
            plain, excerpts = [], []
            for p in uploaded_files:
                sp = str(p).strip()
                if not sp:
                    continue
                ap = os.path.abspath(sp)
                excerpt = _load_extract_excerpt(ap)
                if excerpt:
                    excerpts.append(
                        "- %s\n  【文件内容摘录（前 %d 字符）】\n%s"
                        % (ap, FILE_EXCERPT_CHARS, excerpt))
                else:
                    plain.append("- %s" % ap)
            if plain or excerpts:
                files_block = ("\n\n[用户上传文件]\n用户上传了以下文件，请针对"
                               "这些文件执行任务：\n%s"
                               % "\n".join(plain + excerpts))
                if excerpts:
                    # 只在有摘录时才声明——绝不在摘录缺失（如加密/扫描件）
                    # 时谎称「已附内容」，误导模型
                    files_block += ("\n\n（以上文件已由服务端提取文本内容摘录，"
                                    "见各文件的【文件内容摘录】块；完整原文见"
                                    "绝对路径。）")
        # 4) 调用 LLM 生成最终回答（合并任务/重复调用附加结构强制约束）
        # 目标文件格式检测（2026-09-30）：用户要求 word/excel/ppt 文件时，
        # 注入环境约束（禁脚本交付）并在执行后做确定性格式转换；
        # 媒体产出意图（2026-09-30 晚扩展）：「做一个 GIF/图片/动画」即使
        # 不含「代码/程序」字样，也是代码任务（要成品文件，代码是手段）——
        # 命中即视为代码意图（脚本强制落盘 + 自动运行）。
        _media_intent = bool(re.search(
            r"gif|png|jpe?g|svg|mp4|图片|图像|动画|视频|图表",
            "%s %s" % (question, str(sub_task or "")), re.I))
        target = _target_file_format(
            "%s %s" % (question, str(sub_task or "")))
        code_intent = bool(re.search(
            r"代码|脚本|骨架|程序|实现|mcp",
            "%s %s" % (question, str(sub_task or "")), re.I)) \
            or _media_intent
        system = (
            "你是技能「%s」的执行器。请结合技能指令与资源信息回答用户问题；"
            "直接输出回答正文，不要解释执行过程。" % skill_id
        )
        if target:
            system += (
                "\n\n[环境约束·重要]\n本执行环境不能运行任何代码，也无法"
                "读写本地文件系统。禁止以「编写并运行脚本」作为交付方式，"
                "禁止声称已运行脚本生成了文件——脚本实际不会被执行，这类"
                "声明属于虚构。请直接在回答正文中输出用户所需文件的完整"
                "内容（Word/表格类用 Markdown 标题、段落与表格；演示文稿"
                "用 ## 页标题加要点），系统会自动把内容转换为用户指定"
                "格式的真实文件并保存。")
        if str(sub_task or "").startswith(MERGE_MARKER):
            system += ("\n\n[输出结构强制]\n本步骤包含多个子要求，必须整合为"
                       "一次完整回答：严格按照[本步骤任务]中列出的编号顺序"
                       "依次输出各部分内容；禁止更改顺序、禁止把不同部分拆成"
                       "多次回答、禁止重复输出相同的代码块或段落。")
        if repeat_count > 1:
            system += "\n\n[防重复强制]\n" + REPEAT_REMINDER
        # 技能库轻量清单（2026-10-01）：治跨技能元问题「技能 X 的定义缺失」
        # ——执行器只注入当前技能指令，看不到其他技能定义；清单让 LLM
        # 知道全库有哪些技能及定位（scan_skills 走指纹缓存，零额外开销）
        skills_block = ""
        try:
            _rows = []
            for s in scan_skills(skills_dir):
                if s.get("skill_id") == skill_id:
                    continue
                meta = s.get("meta") or {}
                _rows.append("- %s｜%s｜%s" % (
                    s.get("skill_id"), s.get("name") or "",
                    str(meta.get("description") or "")[:60]))
            if _rows:
                skills_block = ("\n\n[技能库清单]\n以下是本系统的全部其他技能"
                                "（skill_id｜显示名｜定位简述）。用户问到某个"
                                "技能为何被/未被选用、或要求比较技能能力时，"
                                "基于此清单与任务上下文客观分析；未注入的信息"
                                "（如该技能的完整指令正文）明确说明本次不在"
                                "上下文范围，不得虚构其能力细节：\n%s"
                                % "\n".join(_rows))
        except Exception:
            skills_block = ""
        # 领域参考注入（2026-10-16 改绑不弃用）：形态纠错改绑时保留的原技能，
        # 其方法论要点作为【内容视角参考】进入提示词——内容同等重要（用户
        # 拍板：doc-coauthoring 管产出形式、interview 类领域技能管产出内容）；
        # 产出形式仍按当前技能执行。参考技能缺失/读取失败静默跳过，绝不阻断。
        ref_block = ""
        for rid in dict.fromkeys(str(r).strip() for r in (ref_skill_ids or [])):
            if not rid or rid == skill_id:
                continue
            rmd = os.path.join(skills_dir or config.SKILLS_DIR, rid, "SKILL.md")
            if not os.path.isfile(rmd):
                continue
            try:
                rmeta, rbody = parse_skill_md(rmd)
            except Exception:
                continue
            rname = (rmeta or {}).get("name") or rid
            ref_block += (
                "\n\n[领域参考]\n本子任务在规划检索阶段曾绑定技能「%s（%s）」，"
                "后因交付物形态与技能类别不符改由当前技能执行。以下是该技能"
                "指令的方法论要点摘录，仅作为【内容视角参考】——帮助你把本"
                "步骤的领域内容做得更专业；产出形式仍严格按本技能的[技能指令]"
                "执行，不要照搬参考技能的交付形式：\n%s"
                % (rid, rname, str(rbody or "")[:1200]))
        # 对话记忆检索（2026-10-01）：治跨轮上下文缺失（「上一个问题」类
        # 引用）——检索任务向量记忆注入相关历史需求；失败静默绝不阻断
        memory_block = ""
        try:
            from backend.core import vector_store
            _mem = vector_store.search_task_memory(
                api_key, str(task_id or ""), question, top_k=3)
            if _mem:
                memory_block = ("\n\n[对话记忆检索]\n以下是与本需求最相关的"
                                "历史需求记录（来自本任务此前的对话，按相关性"
                                "排序），可用于理解「上一个问题」等跨轮引用，"
                                "结合上述技能库清单分析：\n%s"
                                % "\n".join("%d. %s" % (
                                    i, (m["text"] or m["original"])[:300])
                                    for i, m in enumerate(_mem, 1)))
        except Exception:
            memory_block = ""
        user_content = (
            "[技能指令]\n%s\n\n[资源信息]\n%s\n\n[用户原始需求]\n%s%s%s%s%s%s%s"
            % (body[:2000], result["resource_excerpt"][:800], question,
               skills_block, ref_block, files_block, context_block, task_block,
               memory_block)
        )
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user_content},
        ]
        # 动态预算兜底重试：正文为空（思考耗尽预算）或非鉴权失败时，
        # max_tokens 翻倍封顶 + 思考档位降 low 重试一次；Key 类失败 /
        # max_tokens=None 不重试
        budget = max_tokens
        effort = reasoning_effort
        attempts = 0
        while True:
            attempts += 1
            if on_delta is not None:
                chunks = []
                for chunk in llm_client.chat_stream(
                        api_key, model, messages, max_tokens=budget,
                        reasoning_effort=effort):
                    # chunk 级终止检查（2026-09-29 任务 4，治「暂停键失效」）：
                    # 原终止检查只在步骤之间——单步计划/最后一步执行中点
                    # 终止完全无效。现在每个 chunk 边界即时响应；不完整
                    # 产出丢弃（部分正文不干净，恢复时该步重跑）。
                    if should_abort is not None and should_abort():
                        result["aborted"] = True
                        chunks = []
                        break
                    chunks.append(chunk)
                    try:
                        on_delta(chunk)
                    except Exception:
                        pass    # 回调异常绝不中断生成
                result["answer"] = "".join(chunks).strip()
            else:
                result["answer"] = llm_client.chat(
                    api_key, model, messages, max_tokens=budget,
                    reasoning_effort=effort)
            if result["answer"] or budget is None or attempts >= 2 \
                    or _is_auth_error(result["error"]):
                break
            # 空正文对症修复（2026-09-29 任务 3）：high effort 下思考长度
            # 随总预算近似无上限膨胀，单纯翻倍 max_tokens 只会让思考更久，
            # 且翻到 65536+ 还可能触发 400 被钳回 8192——重试反而更易空
            # 正文。治本 = 预算翻倍封顶 + 思考档位降 low（把预算真正留给
            # 正文；low+充足预算的产出质量远高于重试后仍为空的零产出）。
            budget = min(budget * 2, config.EXEC_BUDGET_CAP)
            effort = "low"
            log.warning("技能 %s 未返回正文（疑似思考耗尽 token 预算），"
                        "max_tokens 提至 %d、reasoning_effort 降为 low 后"
                        "重试。", skill_id, budget)
        # 工件提取落盘（2026-09-29）：HTML 全文档/长代码块保存为真实文件，
        # 正文替换为占位——治「产物是裸代码/文字而非文件」。
        # 2026-09-30 补充：用户指定文档格式（word/excel/ppt）时，先做
        # 确定性格式转换（真实 .docx/.xlsx/.pptx），且脚本类代码块不再
        # 作为工件落盘——严格按用户要求的文件类型产出。
        if result["answer"] and task_id:
            # 代码类需求（2026-09-30 治「代码只贴对话不落盘」）：用户要
            # 代码/脚本/骨架时，对应语言代码块阈值放宽（>=120 字符即落盘
            # 为真实 .py/.js 文件）——即使在文档目标场景也不被脚本抑制。
            # code_intent 沿用函数前部的合成判定（代码词 或 媒体产出意图），
            # 绝不在此处局部重算——否则媒体意图会被覆盖（曾致「做一个
            # 摸鱼 GIF」不落盘不运行）。
            if target:
                result["answer"], conv_arts = _convert_target_file(
                    result["answer"], target, task_id, skill_id, step_no)
                result["artifacts"].extend(conv_arts)
            result["answer"], ex_arts = _extract_artifacts(
                result["answer"], task_id, skill_id, step_no,
                exclude_langs=_SCRIPT_LANGS if target else None,
                force_langs=({"py", "python", "js", "javascript"}
                             if code_intent else None))
            result["artifacts"].extend(ex_arts)
            # 受控自动运行（2026-09-30 治「生成 GIF 还要手动跑」）：媒体
            # 产出意图 + Python 脚本已落盘 -> 沙箱执行一次，生成的文件
            # 直接进产物卡片；失败透明呈现原因，绝不虚构成功。
            # 触发不要求 code_intent 字样（「做一个摸鱼 GIF」也必须自动
            # 运行）——落盘了 .py 工件 + 媒体意图即运行。
            if _media_intent and any(a["ext"] == "py"
                                     for a in result["artifacts"]):
                _out_dir = os.path.join(config.OUTPUTS_DIR, str(task_id))
                for _a in [a for a in result["artifacts"]
                           if a["ext"] == "py"]:
                    # 技能自带资源目录注入 PYTHONPATH（2026-09-30）：脚本
                    # import 技能随行模块（如 slack-gif-creator 的 core 包）
                    # 时可直接定位，不再误报缺依赖。纯指令型技能
                    # （session_dir=None）无资源可注入——绝不能 join(None)
                    # 抛 TypeError 中断自动运行（曾致静默跳过）。
                    _pydirs = []
                    if session_dir:
                        _pydirs = [session_dir]
                        if skill_id:
                            _pydirs.append(os.path.join(session_dir,
                                                        skill_id))
                    _pydirs = [d for d in _pydirs if os.path.isdir(d)]
                    _rr = code_runner.run_generated_script(
                        _a["path"], _out_dir, pythonpath_dirs=_pydirs)
                    if _rr["generated"]:
                        result["artifacts"].extend(_rr["generated"])
                        result["answer"] = (
                            result["answer"].rstrip()
                            + "\n\n> ▶️ **%s**——生成的文件已附在下方产物"
                              "卡片，无需手动运行。\n\n" % _rr["message"])
                    else:
                        result["answer"] = (
                            result["answer"].rstrip()
                            + "\n\n> ⚠️ **%s**（可手动运行脚本后查看产物："
                              "%s）\n\n" % (_rr["message"], _a["name"]))
                    break
        # 空产出防御（2026-09-27 结果丢失事故）：空正文绝不能静默流入汇总
        # ——必须显式判失败，由流水线记日志跳过该步骤，前端可重试。
        if not result["answer"] and not result["error"] \
                and not result.get("aborted"):
            result["error"] = ("模型未返回正文内容（思考型模型可能耗尽了"
                               "输出预算），请重试；若反复出现请在设置中"
                               "更换模型。")
    except Exception as e:
        result["error"] = str(e)[:200]
    finally:
        # 非常重要：即使执行报错，临时文件也必须被清理
        result["cleaned"] = cleanup_session(session_dir)
    return result


def _refined_context(pipeline_context):
    """把前序各步产出精炼为注入文本（只取产出正文，逐条截断）。

    Skill Net 上下文最小化：只携带产出正文本身，绝不携带前序技能的
    历史消息、系统提示词等无关上下文。
    并行波调度下按步骤编号排序，保证不同 worker 看到的注入顺序确定一致。
    """
    if not pipeline_context:
        return ""
    blocks = ["【步骤%d · %s】%s" % (c["step"], c["name"],
                                    str(c["answer"])[:CONTEXT_REFINE_LIMIT])
              for c in sorted(pipeline_context, key=lambda x: x.get("step", 0))]
    return "\n\n".join(blocks)


def assemble_answer(pipeline_context):
    """组装最终回答——拼接骨架层（组装器第一层，确定性保底）。

    pipeline_context 即「全局产出列表 final_output_list」：每步成功后
    追加一项，此处按步骤编号升序拼接为完整 Markdown——绝不允许后执行
    的步骤覆盖先执行步骤的产出。防御性过滤空产出项（正常情况下空产出
    已在 execute_skill 判失败，不会进入本列表）。

    2026-10-06 起：存在并联关系的多步计划会在本骨架之上追加一次 LLM
    终稿合成（_synthesize_answer），本函数结果作为合成失败/为空时的
    回退答案与单步/纯串联计划的最终答案，永不为空路径兜底。
    """
    ctx = sorted((c for c in pipeline_context
                  if str(c.get("answer", "")).strip()),
                 key=lambda c: c.get("step", 0))
    if not ctx:
        return ""
    if len(ctx) == 1:
        return ctx[0]["answer"]
    parts = ["### 步骤 %d ·【%s】\n**子任务**：%s\n\n%s"
             % (c["step"], c["name"], c["sub_task"], c["answer"])
             for c in ctx]
    return "\n\n---\n\n".join(parts)


def _translate_deps(steps, start_index):
    """把每步的 depends_on（原计划编号）翻译为本地索引依赖，并做拓扑分层（波）。

    - steps 每项可带 depends_on（引用原计划编号，含 done_context 中已完成的
      编号）；键缺失/None 视为「未声明」：任一步骤声明即按声明调度，
      全部未声明时兜底链式（每步依赖前一步，与旧严格串行语义一致）；
    - 引用 < start_index（已完成步骤）视为已满足，忽略；
    - 引用越界/后序/自身的依赖项丢弃（只保留严格前向，天然无环）。

    返回 (deps, waves)：
    - deps[k]: 第 k 步（本地索引）依赖的本地索引列表（严格前向）；
    - waves:   拓扑分层结果（[[k, ...], ...]），波内步骤可并行执行。
    """
    n = len(steps)
    any_declared = any(st.get("depends_on") is not None for st in steps)
    deps = []
    for k, st in enumerate(steps):
        if not any_declared:
            deps.append([k - 1] if k > 0 else [])
            continue
        d = set()
        for x in (st.get("depends_on") or []):
            try:
                x = int(x)
            except (TypeError, ValueError):
                continue
            lk = x - start_index        # 原计划编号 -> 本地索引
            if 0 <= lk < n and lk < k:  # 只保留有效前向依赖（<start_index 已满足）
                d.add(lk)
        deps.append(sorted(d))
    # Kahn 拓扑分层（deps 严格前向必无环；防御性兜底：卡住时取最靠前未放置步骤）
    waves, placed = [], [False] * n
    while not all(placed):
        wave = [k for k in range(n)
                if not placed[k] and all(placed[d] for d in deps[k])]
        if not wave:
            wave = [min(k for k in range(n) if not placed[k])]
        for k in wave:
            placed[k] = True
        waves.append(sorted(wave))
    return deps, waves


def _dep_closure(k, deps):
    """第 k 步的依赖传递闭包（本地索引集合）。

    并行波下每步只注入其依赖链产出的 [前序产出精炼]（无依赖步骤互不
    注入）；链式（全未声明）时闭包 = 全部前序步骤，与旧串行行为一致。
    """
    seen, stack = set(), list(deps[k])
    while stack:
        d = stack.pop()
        if d in seen:
            continue
        seen.add(d)
        stack.extend(deps[d])
    return seen


def execute_pipeline(steps, question, api_key, model=None, skills_dir=None,
                     done_context=None, start_index=1, plan_total=None,
                     task_id=None, uploaded_files=None):
    """Skill net 流水线执行（生成器）：依赖拓扑波并行调度 + 流式事件。

    steps: [{"skill_id": str, "sub_task": str, "depends_on"?: [int],
             "complexity"?: "simple"|"complex"}]
           （Planner 计划 / 手动模式显式顺序 / 前端续跑的剩余步骤；
             depends_on 引用原计划编号，缺省=链式串行；
             complexity 缺省/非法时按 sub_task 语义关键词兜底分类）

    uploaded_files（2026-09-29）：用户上传附件绝对路径列表，逐步透传给
    execute_skill 注入 [用户上传文件] 块——每一步技能都能按绝对路径读取
    真实文件（api 层负责解析：请求体字段缺省时自动扫描 tmp/uploads/
    {task_id}/，重试/恢复续跑时前端无需重传）。

    逐技能精准绑定契约（2026-09-29 用户拍板，核心约束）：
    - 循环内【每一步】都按当前 step 自己的 skill_id 精准调用 execute_skill
      -> lazy_load_skill：执行第 1 步就解压第 1 步的技能包
      （skills/{skill_id}/resources.zip），执行第 2 步就解压第 2 步的技能包；
    - 绝不允许在循环开始前只确定一个技能然后全程复用，绝不允许把多个步骤
      合并给同一个技能包干，绝不在技能缺失时降级复用上一个技能；
    - skill_id 在 skills/ 目录找不到时该步立刻失败（「执行失败：未找到技能
      xxx」），不调 LLM、不发 progress，后续步骤照常调度。

    续跑支持（前端失败重试/跳过，2026-09-27）：
    - done_context: 已完成步骤产出 [{step, skill_id, name, sub_task, answer}]，
      作为 initial pipeline_context 参与 [前序产出精炼] 注入与最终组装；
    - start_index: 本次流首步在原计划中的序号（事件 i 对齐原计划编号，默认 1）；
    - plan_total: 原计划总步数（缺省 = start_index + len(steps) - 1）。

    波调度（2026-10-06 用户拍板，恢复并升级旧并行波引擎）：
    - 先按 depends_on 拓扑分层为「波」（_translate_deps）：同波步骤互不
      依赖=并联关系，线程池并发执行（上限 config.MAX_PARALLEL_STEPS）；
      跨波=串联关系，波间严格接替——下游波开工前上游波全部完成；
    - 全部步骤未声明 depends_on 时兜底链式（每步一波，与旧串行语义一致，
      事件顺序与旧版完全相同，兼容既有前端与测试）；
    - 每步按复杂度档位注入 config.COMPLEXITY_PARAMS（max_tokens/reasoning_effort）；
    - 每步注入 [前序产出精炼] = 依赖闭包内步骤的产出（确定性排序）；
    - 同一技能在本流水线内被再次调用时，系统提示词附加[防重复强制]
      （REPEAT_REMINDER，禁重复输出上一次代码，只补充新内容）；
    - 事件逐个 yield（NDJSON 顺序输出；并发波内各步事件按到达顺序交错，
      每条均携带 i 供前端按步骤分区渲染）：
      {"type": "progress", "i", "total", "skill_id", "name", "sub_task", "message"}
      {"type": "delta", "i", "skill_id", "delta"}        # 增量文本（打字机）
      {"type": "skill_result", "i", "total", "skill_id", "name", "sub_task",
       "elapsed", "result": {...}}
      {"type": "done", "ok", "message", 成功时另带 "answer"/"elapsed_total"/
       "failed_steps"，全部失败时另带 "failed_skill_id"}

    失败跳过继续执行（2026-09-27 动态预算方案，取代旧「失败即停」）：
    - execute_skill 内部已做 max_tokens 翻倍重试；重试仍失败的步骤记入
      日志并跳过，后续步骤照常调度——避免整个任务卡死；
    - 依赖失败步骤产出的后续步骤照常执行（只是拿不到该步产出精炼）；
    - done.ok：至少一步成功 = True（message 注明跳过明细）；全部失败 =
      False（大概率 Key/网络彻底不可用，前端渲染重试入口）。
    """
    total = plan_total or (start_index + len(steps) - 1)
    skills = {s["skill_id"]: s for s in scan_skills(skills_dir)}
    # 全局产出列表（final_output_list 语义）：每步成功后追加，done 时
    # assemble_answer 按步骤编号升序拼接为完整回答——顺序恒定、绝不覆盖；
    # 空产出步骤已在 execute_skill 判失败，绝不进入本列表。
    pipeline_context = [dict(c) for c in (done_context or [])]
    t0 = time.perf_counter()

    # 步骤元信息（事件编号对齐原计划）+ 按复杂度档位分派动态预算
    meta = []
    for idx, step in enumerate(steps):
        sid = str(step.get("skill_id") or "")
        sub = str(step.get("sub_task") or "").strip() or question
        cx = str(step.get("complexity") or "").strip().lower()
        if cx not in config.COMPLEXITY_PARAMS:
            cx = classify_complexity(sub)   # 未打标签/标签非法 -> 关键词兜底
        meta.append({
            "i": start_index + idx,
            "sid": sid,
            "sub_task": sub,
            "name": skills.get(sid, {}).get("name", sid),
            "missing": sid not in skills,
            "params": config.COMPLEXITY_PARAMS[cx],
            # 领域参考技能（改绑不弃用）：逗号连接的 id 串 -> 去重有序列表
            "refs": [r for r in dict.fromkeys(
                str(step.get("ref_skill_id") or "").split(",")) if r],
        })

    ev_queue = queue.Queue()
    _SENTINEL = object()        # 单步完成哨兵（串行泵逐个消费）
    failed = []                 # 重试后仍失败的步骤编号（跳过，继续执行后续步骤）
    # 防重复计数：同一技能在本流水线内被调用的次数（含续跑历史 done_context）；
    # 并发波内多个 worker 同时读写，必须持锁（check-then-set 原子化）
    repeat_counts = {}
    repeat_lock = threading.Lock()
    for c in pipeline_context:
        sid0 = str(c.get("skill_id") or "")
        if sid0:
            repeat_counts[sid0] = repeat_counts.get(sid0, 0) + 1

    def _missing_result(sid):
        # 缺失技能硬拦截（2026-09-29 用户拍板）：错误消息必须显式点名缺失的
        # 技能 ID，绝不静默跳过、绝不降级复用上一个技能代做
        return {"skill_id": sid, "extracted": False, "files": [], "reason": "",
                "resource_excerpt": "", "answer": "", "cleaned": True,
                "error": "执行失败：未找到技能 %s（skills/ 目录中不存在该技能）"
                         % sid}

    def run_step(k):
        """worker：执行单步（按本步 skill_id 精准加载技能包 -> 解压 -> LLM -> 清理）。

        逐技能精准绑定契约（2026-09-29 用户拍板）：每次执行都以【当前步骤
        自己的 skill_id】（m["sid"]）调用 execute_skill -> lazy_load_skill，
        解压 skills/{skill_id}/resources.zip——执行第 1 步就解压第 1 步的
        技能包，执行第 2 步就解压第 2 步的技能包；步骤之间绝不复用、绝不
        降级为上一个技能。skill_id 缺失时直接失败（见 _missing_result）。
        """
        m = meta[k]
        if m["missing"]:
            # 缺失技能硬拦截：该步骤立刻失败（error 点名缺失的技能 ID），
            # 绝不调用 LLM、绝不降级复用上一个技能代做；后续步骤照常调度
            log.warning("步骤 %d 执行失败：未找到技能 %s。", m["i"], m["sid"])
            ev_queue.put({"type": "skill_result", "i": m["i"], "total": total,
                          "skill_id": m["sid"], "name": m["name"],
                          "sub_task": m["sub_task"], "elapsed": 0.0,
                          "result": _missing_result(m["sid"])})
            ev_queue.put(_SENTINEL)
            return
        ev_queue.put({"type": "progress", "i": m["i"], "total": total,
                      "skill_id": m["sid"], "name": m["name"],
                      "sub_task": m["sub_task"],
                      "message": "步骤 %d/%d：正在调用【%s】……"
                                 % (m["i"], total, m["name"])})
        t1 = time.perf_counter()

        def on_delta(text):
            ev_queue.put({"type": "delta", "i": m["i"],
                          "skill_id": m["sid"], "delta": text})

        # 上下文最小化：注入 = 依赖闭包内步骤的产出（本次流）
        #               + 全部 done_context 历史产出（编号 < start_index，
        #                 续跑语义与旧串行版一致：历史前序恒参与注入）
        closure_steps = {start_index + lk for lk in _dep_closure(k, deps)}
        closure_steps |= {c["step"] for c in pipeline_context
                          if c["step"] < start_index}
        ctx = [c for c in pipeline_context if c["step"] in closure_steps]
        with repeat_lock:
            seen = repeat_counts.get(m["sid"], 0)
            repeat_counts[m["sid"]] = seen + 1
        # chunk 级终止回调（2026-09-29 任务 4）：流式生成中即时响应用户终止
        _sa = (lambda: abort_registry.is_aborted(task_id)) if task_id else None
        res = execute_skill(m["sid"], question, api_key, model=model,
                            skills_dir=skills_dir,
                            extra_context=_refined_context(ctx),
                            sub_task=m["sub_task"],
                            on_delta=on_delta,
                            max_tokens=m["params"]["max_tokens"],
                            reasoning_effort=m["params"]["reasoning_effort"],
                            repeat_count=seen + 1,
                            uploaded_files=uploaded_files,
                            should_abort=_sa,
                            task_id=task_id, step_no=m["i"],
                            ref_skill_ids=m.get("refs") or None)
        elapsed = round(time.perf_counter() - t1, 2)
        ev_queue.put({"type": "skill_result", "i": m["i"], "total": total,
                      "skill_id": m["sid"], "name": m["name"],
                      "sub_task": m["sub_task"], "elapsed": elapsed,
                      "result": res})
        ev_queue.put(_SENTINEL)

    deps, waves = _translate_deps(steps, start_index)
    has_parallel = any(len(w) > 1 for w in waves)   # 计划存在并联关系（终稿合成触发条件之一）

    def _run_step_guarded(k):
        """worker 守护：run_step 意外抛错时合成失败事件并补发哨兵，绝不让
        哨兵丢失导致事件泵挂死（失败步骤按既有语义跳过，后续步骤照常）。"""
        try:
            run_step(k)
        except Exception as exc:  # 兜底：execute_skill 内部已捕获常规错误
            m = meta[k]
            log.exception("步骤 %d 执行异常：%s", m["i"], exc)
            ev_queue.put({"type": "skill_result", "i": m["i"], "total": total,
                          "skill_id": m["sid"], "name": m["name"],
                          "sub_task": m["sub_task"], "elapsed": 0.0,
                          "result": {"skill_id": m["sid"], "extracted": False,
                                     "files": [], "reason": "",
                                     "resource_excerpt": "", "answer": "",
                                     "cleaned": True,
                                     "error": "执行异常：%s" % exc}})
            ev_queue.put(_SENTINEL)

    n_prior = len(pipeline_context)      # done_context 历史产出数（终止统计用）
    all_artifacts = []                   # 本次流全部产物文件（done 事件聚合）
    finished = 0                         # 已完成波内步骤数（终止 remain 统计用）
    for wave in waves:
        # 终止检查（2026-09-28）：每波开工前检测终止标志——正在执行的
        # GLM 步骤由 chunk 级 should_abort 即时中断；已完成产出全部保留，
        # 可随时通过恢复链路续跑
        if task_id and abort_registry.is_aborted(task_id):
            yield {"type": "done", "ok": False,
                   "failed_steps": sorted(failed),
                   "remain": len(steps) - finished,
                   "message": "⏹ 已被用户终止：本次完成 %d 步，剩余 %d 步，"
                              "可随时发送「继续执行未完成的任务」恢复。"
                              % (len(pipeline_context) - n_prior,
                                 len(steps) - finished)}
            return
        aborted_now = False
        aborted_in_wave = 0               # 本波被 chunk 级终止的步骤数
        # 单步波：直接执行（事件顺序与旧串行版完全一致）；多步波（并联
        # 关系）：线程池并发执行（上限 config.MAX_PARALLEL_STEPS），事件
        # 按到达顺序交错 yield，每条携带 i 供前端按步骤分区渲染
        pool = (ThreadPoolExecutor(max_workers=min(len(wave),
                                                   max(1, config.MAX_PARALLEL_STEPS)))
                if len(wave) > 1 else None)
        try:
            if pool:
                for k in wave:
                    pool.submit(_run_step_guarded, k)
                pending = len(wave)          # 等齐本波全部哨兵
            else:
                _run_step_guarded(wave[0])
                pending = 1
            while pending:
                ev = ev_queue.get()
                if ev is _SENTINEL:
                    pending -= 1
                    continue
                yield ev
                if ev.get("type") == "skill_result":
                    if ev["result"].get("aborted"):
                        # chunk 级终止（2026-09-29 任务 4）：当前步即时中断，
                        # 不完整产出已丢弃，本波消费完毕后结束流水线
                        aborted_now = True
                        aborted_in_wave += 1
                    elif ev["result"].get("error"):
                        # 重试仍失败：记日志并跳过，绝不中断后续步骤
                        failed.append(ev["i"])
                        log.warning("步骤 %d（%s）重试后仍失败，已跳过：%s",
                                    ev["i"], ev.get("name", ""),
                                    str(ev["result"].get("error", ""))[:150])
                    else:
                        pipeline_context.append({
                            "step": ev["i"], "skill_id": ev["skill_id"],
                            "name": ev["name"], "sub_task": ev["sub_task"],
                            "answer": ev["result"].get("answer", "")})
                        if ev["result"].get("artifacts"):
                            all_artifacts.extend(ev["result"]["artifacts"])
        finally:
            if pool:
                pool.shutdown(wait=True)     # 收割 worker（哨兵已齐，近乎瞬时）
        # 被终止的步骤产出已丢弃，不计入已完成（remain 语义：仍需重跑的步数）
        finished += len(wave) - aborted_in_wave
        # 本波事件全部消费完毕后，才进入下一波（串联接替语义）
        if aborted_now:
            yield {"type": "done", "ok": False,
                   "failed_steps": sorted(failed),
                   "remain": len(steps) - finished,
                   "message": "⏹ 已被用户终止：本次完成 %d 步，剩余 %d 步，"
                              "可随时发送「继续执行未完成的任务」恢复。"
                              % (len(pipeline_context) - n_prior,
                                 len(steps) - finished)}
            return

    if failed and not pipeline_context:
        # 全部步骤失败（大概率 Key/网络彻底不可用）：保留 ok=false 让前端
        # 渲染重试入口，绝不静默返回空回答
        i = failed[0]
        m = meta[i - start_index]
        yield {"type": "done", "ok": False, "failed_skill_id": m["sid"],
               "failed_steps": sorted(failed), "remain": 0,
               "message": "全部步骤重试后仍失败，请检查网络与 API Key 后重试。"}
        return
    message = "本次 %d 个步骤执行完成" % len(steps)
    if failed:
        message = ("本次 %d 个步骤执行完成（%d 个步骤重试后仍失败已跳过：%s）"
                   % (len(steps), len(failed),
                      "、".join("步骤 %d" % i for i in sorted(failed))))
    # 组装器双层（2026-10-06 拍板）：拼接骨架保底 -> 存在并联关系且本次
    # 成功 >=2 步时追加一次 LLM 终稿合成（织连贯、消除并行支割裂感）；
    # 合成失败/为空绝不丢答案，自动回退拼接骨架。纯串联链各步已通过
    # [前序产出精炼] 互相衔接，拼接即连贯，不花这次调用的成本。
    answer = assemble_answer(pipeline_context)
    n_success = len(pipeline_context) - n_prior
    if has_parallel and n_success >= 2:
        answer = _synthesize_answer(skeleton=answer, pipeline_context=pipeline_context,
                                    question=question, api_key=api_key, model=model)
    yield {"type": "done", "ok": True,
           "answer": answer,
           "elapsed_total": round(time.perf_counter() - t0, 2),
           "message": message, "failed_steps": sorted(failed),
           "artifacts": all_artifacts}


# ============ 最终回答合成（波调度组装器第二层，2026-10-06） ============
ASSEMBLE_SYSTEM = (
    "你是最终回答合成者。用户的任务被拆分为多个子任务（部分并行、部分串联）"
    "执行完毕，下面给出原始需求与各步骤的完整产出。请把它们整合为一篇连贯"
    "的最终回答：\n"
    "1. 保留每步产出的全部关键信息——代码、命令、数据、结论一律原样保留，"
    "绝不删减、绝不概括掉细节；\n"
    "2. 为并行分支之间补自然的承接与过渡，串联部分保持因果与先后顺序；\n"
    "3. 统一术语与表述风格，消除各步之间的重复内容；\n"
    "4. 直接输出整合后的 Markdown 正文，不要解释你的整合过程。")
ASSEMBLE_SECTION_LIMIT = 4000      # 每步产出进入合成素材的截断上限（字符）


def _synthesize_answer(skeleton, pipeline_context, question, api_key, model):
    """终稿合成：把各步产出作为素材交给 GLM 织成连贯回答（一次调用，rich 档预算）。

    任何异常/空返回都回退拼接骨架——合成层绝不破坏保底答案。"""
    try:
        material = "\n\n".join(
            "【步骤 %d · %s】（子任务：%s）\n%s"
            % (c.get("step", 0), c.get("name", ""), c.get("sub_task", ""),
               str(c.get("answer", ""))[:ASSEMBLE_SECTION_LIMIT])
            for c in sorted((c for c in pipeline_context
                             if str(c.get("answer", "")).strip()),
                            key=lambda c: c.get("step", 0)))
        prompt = ("[原始需求]\n%s\n\n[各步骤产出]\n%s\n\n请整合为最终回答。"
                  % (question, material))
        params = config.COMPLEXITY_PARAMS["rich"]     # 16384/low：长正文低成本思考
        synth = llm_client.chat(api_key, model, [
            {"role": "system", "content": ASSEMBLE_SYSTEM},
            {"role": "user", "content": prompt}],
            max_tokens=params["max_tokens"],
            reasoning_effort=params["reasoning_effort"])
        if synth and str(synth).strip():
            log.info("终稿合成成功（覆盖拼接骨架，长度 %d -> %d）。",
                     len(skeleton), len(str(synth)))
            return str(synth).strip()
        log.warning("终稿合成为空，回退拼接骨架。")
    except Exception as exc:                          # noqa: BLE001 兜底回退
        log.warning("终稿合成失败，回退拼接骨架：%s", exc)
    return skeleton


# ============ 技能自生长：草稿校验与入库 ============
# ============ 显示名自动汉化（2026-09-30 用户要求：添加/创建的技能
# 都自动通过 SKILL.md 重命名为中文显示名） ============
def _rename_skill_frontmatter(skill_id, cn_name, skills_dir=None):
    """把技能 frontmatter 的 name 行改为 cn_name（无则插入）。成功返回 True。

    skill_id（目录名）绝不变更——计划/缓存/依赖寻址依赖它；
    技能列表与 Skill Net 3D 球名同读 scan_skills 的 name，改一处两处同步。
    """
    md = os.path.join(skills_dir or config.SKILLS_DIR, skill_id, "SKILL.md")
    if not os.path.isfile(md):
        return False
    try:
        text = io.open(md, encoding="utf-8").read()
    except OSError:
        return False
    m = re.search(r"^---\s*\n(.*?)\n---", text, re.S)
    if not m:
        return False
    fm = m.group(1)
    if re.search(r"^name:\s*(.+)$", fm, re.M):
        new_fm = re.sub(r"^name:\s*(.+)$", "name: %s" % cn_name, fm,
                        count=1, flags=re.M)
    else:
        new_fm = "name: %s\n%s" % (cn_name, fm)
    try:
        with io.open(md, "w", encoding="utf-8") as f:
            f.write(text[:m.start(1)] + new_fm + text[m.end(1):])
    except OSError:
        return False
    return True


def _set_when_frontmatter(skill_id, when_text, skills_dir=None):
    """把技能 frontmatter 的 when_to_use 设为 when_text（有则替换/无则
    在 frontmatter 末尾追加）。成功返回 True。"""
    md = os.path.join(skills_dir or config.SKILLS_DIR, skill_id, "SKILL.md")
    if not os.path.isfile(md):
        return False
    try:
        text = io.open(md, encoding="utf-8").read()
    except OSError:
        return False
    m = re.search(r"^---\s*\n(.*?)\n---", text, re.S)
    if not m:
        return False
    fm = m.group(1)
    if re.search(r"^when_to_use:", fm, re.M):
        new_fm = re.sub(r"^when_to_use:.*$", "when_to_use: %s" % when_text,
                        fm, count=1, flags=re.M)
    else:
        new_fm = fm.rstrip("\n") + "\nwhen_to_use: %s" % when_text
    try:
        with io.open(md, "w", encoding="utf-8") as f:
            f.write(text[:m.start(1)] + new_fm + text[m.end(1):])
    except OSError:
        return False
    return True


def sinicize_skill_names(api_key, model=None, skills=None, skills_dir=None):
    """批量汉化显示名 + 补全应用场景（添加/创建技能后的自动元数据完备化）。

    处理对象：显示名非中文 **或** when_to_use 缺失的技能（/api/scan 等入库
    时点触发，一次轻量 GLM 批量完成，low 档省成本）；
    - 中文名写回 frontmatter name 行，应用场景写回 when_to_use 行；
    - skill_id（目录名）绝不变更；已完备的技能跳过；
    - 失败/无 Key/无待处理一律静默返回 []，绝不阻断扫描。
    返回 [(skill_id, 变更说明)]。
    """
    try:
        rows = skills if skills is not None else scan_skills(skills_dir)
        pending = []
        for s in rows:
            meta = s.get("meta") or {}
            need_name = not any("\u4e00" <= c <= "\u9fff"
                                for c in str(s.get("name") or ""))
            need_when = not str(meta.get("when_to_use") or "").strip()
            if need_name or need_when:
                pending.append(s)
        if not pending or not str(api_key or "").strip():
            return []
        listing = "\n".join(
            "%s: %s" % (s["skill_id"],
                        str((s.get("meta") or {}).get("description",
                                                      ""))[:150])
            for s in pending)
        raw = llm_client.chat(
            api_key, model or config.DEFAULT_GLM_MODEL,
            [{"role": "system", "content":
                "为下列技能补全中文元数据：显示名（不超过 8 个汉字，体现核心"
                "用途，避免生硬直译）与应用场景（一句话说明何时触发使用）。"
                "严格输出一个 JSON 对象："
                '{"技能id": {"name": "中文名", "when": "应用场景"}}，'
                "不要任何其他文字或代码块标记。"},
             {"role": "user", "content": listing}],
            max_tokens=2048, reasoning_effort="low")
        obj = llm_client.extract_json_object(raw)
        mapping = json.loads(obj) if obj else {}
        if not isinstance(mapping, dict):
            return []
        changed = []
        for s in pending:
            sid = s["skill_id"]
            info = mapping.get(sid)
            if isinstance(info, str):
                info = {"name": info}
            if not isinstance(info, dict):
                continue
            cn = str(info.get("name") or "").strip()
            when = str(info.get("when") or "").strip()
            meta = s.get("meta") or {}
            need_name = not any("\u4e00" <= c <= "\u9fff"
                                for c in str(s.get("name") or ""))
            need_when = not str(meta.get("when_to_use") or "").strip()
            note_parts = []
            if need_name and cn and any("\u4e00" <= c <= "\u9fff" for c in cn):
                if _rename_skill_frontmatter(sid, cn, skills_dir):
                    note_parts.append("%s->%s" % (s.get("name") or "", cn))
            if need_when and when:
                if _set_when_frontmatter(sid, when, skills_dir):
                    note_parts.append("补全应用场景")
            if note_parts:
                changed.append((sid, "；".join(note_parts)))
        if changed:
            drop_scan_cache()       # 元数据变更后刷新扫描缓存（mtime 也变）
        return changed
    except Exception:
        return []                   # 汉化失败绝不阻断扫描/入库主链路


def validate_skill_id(skill_id, existing_ids):
    """安全校验：仅字母/数字/下划线，且不与已有技能冲突。返回 (合法id, 错误信息)。

    冲突检测优先使用原始 id（清洗前），避免 "data-cleaner" 被清洗成
    "datacleaner" 后漏检与已有 "data-cleaner" 的冲突。
    """
    raw = str(skill_id or "").strip()
    sid = re.sub(r"[^A-Za-z0-9_]", "", raw).strip("_")
    if not sid:
        return None, "技能标识为空，请修改草稿中的 skill_id。"
    if sid[0].isdigit():
        sid = "skill_" + sid
    if not SKILL_ID_RE.match(sid):
        return None, "技能标识只能包含字母、数字与下划线。"
    if raw in existing_ids or sid in existing_ids:
        base = sid
        sid = "%s_%s" % (base, uuid.uuid4().hex[:4])
        if sid in existing_ids:   # 极小概率，双保险
            sid = "%s_%s" % (base, uuid.uuid4().hex[:6])
    return sid, ""


def build_skill_frontmatter(draft):
    """草稿 -> SKILL.md frontmatter 文本（不含正文）。"""
    tags = draft.get("tags") or []
    fm = (
        "---\n"
        "skill_id: %s\n"
        "name: %s\n"
        "version: 1.0.0\n"
        "description: %s\n"
        "when_to_use: %s\n"
        "category: custom\n"
        "tags:\n" % (draft["skill_id"], draft["name"],
                     str(draft["description"]).replace("\n", " "),
                     str(draft["when_to_use"]).replace("\n", " "))
    )
    for t in tags:
        fm += "  - %s\n" % str(t).replace("\n", " ")
    fm += "---\n\n"
    return fm


def save_skill(draft, skills_dir=None):
    """确认后的草稿入库：写 skills/<skill_id>/SKILL.md + 占位 resources.zip。

    仅在用户明确确认后调用（此前草稿只存在于前端状态中，绝不落盘）。
    返回写入的 SKILL.md 路径。索引重建由 api 层负责（需要 Key）。
    """
    sid = draft["skill_id"]
    root = skills_dir or config.SKILLS_DIR
    skill_dir = os.path.join(root, sid)
    os.makedirs(skill_dir, exist_ok=True)
    md_path = os.path.join(skill_dir, "SKILL.md")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(build_skill_frontmatter(draft) + str(draft["body"]))
    # 占位 resources.zip（含默认 readme.txt；已存在则不覆盖）
    zip_path = os.path.join(skill_dir, "resources.zip")
    if not os.path.isfile(zip_path):
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("readme.txt",
                        "%s 技能资源占位文件。\n创建时间：%s\n"
                        % (draft["name"],
                           datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
    return md_path
