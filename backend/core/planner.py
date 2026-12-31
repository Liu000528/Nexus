# -*- coding: utf-8 -*-
"""core/planner.py —— Skill Net 规划者（Planner，两阶段架构 2026-09-29）。

职责（用户确认增强提示词后的第一站）——四层架构：

- 阶段一·任务分解（DECOMPOSE_SYSTEM）：GLM 只把增强提示词拆成互不重叠的
  子任务清单并标注交付物形态（doc/sheet/slide/web/chart/code/text），
  **禁止选技能**——拆分与绑定职责分离，杜绝「职责过载→偷懒合并」；
- 阶段二·子任务级检索候选：每个子任务独立 embedding-3 向量化 -> Chroma
  余弦 Top-K（vector_store.search_skills_batch 并行）——把向量检索从
  「整段需求↔单技能」的错误粒度矫正为「子任务↔技能」的正确粒度
  （整段多子任务需求查余弦，数学上永远只能得到与整段话最像的单个技能）；
- 阶段三·技能绑定（MATCH_SYSTEM）：GLM 在各子任务的检索候选 + 全库清单中
  做选择题式绑定与依赖编排，幻觉空间大幅缩小；
- 阶段四·确定性校验（代码硬保证，不依赖模型自觉）：
  * 交付物形态↔技能类别一致性修正（如表格子任务误绑 pdf -> 改绑 xlsx）；
  * 绑定失败/全非法 -> 按 deliverable 形态确定性映射本地技能——机制上
    保证「库里有对应类别技能时，多子任务绝不会被压成单技能」；
  * 分解失败（格式幻觉/GLM 异常）-> 回退旧单阶段规划（PLAN_SYSTEM），
    再沿旧降级矩阵（single_fallback/direct）兜底。

降级矩阵 PlanResult.mode（语义不变）：plan / single_fallback / direct / error。

模块只输出「计划」，不执行；流水线执行见 skill_loader.execute_pipeline。
"""
import json
import re
from typing import List

from pydantic import BaseModel, Field

from backend import config
from backend.core import llm_client, skill_loader, vector_store

# 单次计划的步骤上限（防御性：防止规划者输出失控的长计划）
MAX_PLAN_STEPS = 5

# ============ 无效输入防幻觉（2026-09-28，恢复指令/元指令穿透事故） ============
# 恢复/续跑类指令词——这类输入不含具体任务目标，绝不能拿去检索/匹配技能
_RESUME_HINTS = ("继续", "接着", "恢复", "未完成", "上次的任务", "上次任务")
# 无效内容特征（增强模块把元指令二次加工出的疑问句、系统提示语回灌等）
_INVALID_PATTERNS = (
    r"^请(详细)?(描述|说明|提供|告诉)",    # 「请详细描述您希望……」式反问
    r"未找到",
    r"重新描述",
)
# 剥离恢复关键词后仍需保留的最低实质长度（低于它=裸恢复指令，无任务宾语）
_RESUME_MIN_CONTENT = 6


def is_invalid_task_question(question):
    """校验需求文本是否「不含具体任务目标」（规划器防幻觉第一道闸）。

    无效 → 禁止技能检索/匹配，直接走通用模型直答。三类：
    1. 疑问/反问句式（「请详细描述您希望继续执行的未完成任务？」）；
    2. 系统话术回灌（含「未找到」「重新描述」）；
    3. 裸恢复指令（「继续/接着/恢复/执行未完成」等关键词命中，且剥离
       关键词与口语虚词后无实质内容——「继续优化这段代码」这类带具体
       目标的输入不受影响，仍走正常规划）。
    """
    q = (question or "").strip()
    if not q:
        return True
    for pat in _INVALID_PATTERNS:
        if re.search(pat, q):
            return True
    if any(w in q for w in _RESUME_HINTS):
        residue = q
        for w in _RESUME_HINTS:
            residue = residue.replace(w, "")
        residue = re.sub(r"[\s，。？！,.?!的了吗呢吧呀哦嗯]|执行|任务|步骤", "", residue)
        if len(residue) < _RESUME_MIN_CONTENT:
            return True
    return False

# 规划者系统提示词（严格约束输出格式、交付物强制拆分、合并同类项边界与选技能边界）
PLAN_SYSTEM = (
    "你是 Nexus 技能网络（Skill Net）的任务规划者。根据用户需求，从「可用技能清单」"
    "中挑选技能并编排为流水线执行计划。\n"
    "严格遵守：\n"
    '1. 只输出一个 JSON 对象，禁止任何解释、前后缀或代码块标记，格式：\n'
    '   {"steps": [{"step": 1, "skill_id": "技能标识", "sub_task": "本步骤要完成的子任务",'
    ' "depends_on": [], "complexity": "simple"}]}\n'
    "2. skill_id 只能取自可用技能清单，禁止发明清单之外的技能。\n"
    "3. 交付物类型强制拆分（最高优先级，优先级高于合并同类项）：当用户需求包含多个"
    "【不同形态的交付物】时（如：文字报告/文档、数据表格 Excel、演示文稿 PPT、网页、"
    "图表等），即使这些交付物理论上都能以文字形式写出，也绝对禁止把它们分配给同一个"
    "技能、绝对禁止合并成一个步骤——必须拆分为多个步骤，每个步骤绑定该交付物类型在"
    "可用技能清单中最精准的技能：\n"
    "   - 报告/文章/文档/纪要 -> 文档写作类技能（如 doc-coauthoring、docx、pdf）；\n"
    "   - 数据表格/Excel/统计表/花名册 -> 表格类技能（如 xlsx）；\n"
    "   - 演示文稿/PPT/幻灯片/PPT大纲 -> 演示类技能（如 pptx）。\n"
    "   标准示例：需求为「第一部分：销售报告（文本）；第二部分：核心数据表格（Excel）；"
    "第三部分：PPT大纲（PPT）」时，必须输出三个步骤、各绑一个不同技能：\n"
    '   {"steps": [{"step": 1, "skill_id": "doc-coauthoring", "sub_task": "撰写销售报告",'
    ' "depends_on": [], "complexity": "complex"}, {"step": 2, "skill_id": "xlsx",'
    ' "sub_task": "制作核心数据表格", "depends_on": [], "complexity": "simple"},'
    ' {"step": 3, "skill_id": "pptx", "sub_task": "编写PPT大纲", "depends_on": [],'
    ' "complexity": "simple"}]}\n'
    "   若某个交付物类型在清单中确实没有任何技能适用，该部分才允许并入最接近的"
    "技能步骤，但必须在 note 之外于 sub_task 开头注明「（清单无对应技能，由最接近"
    "技能代做）」。\n"
    "4. 合并同类项：仅当多个要求属于【同一个交付物内部】的同类内容（如讲解任务的"
    "原理、步骤、代码、解释——都是同一段文字/代码输出），必须合并为一个步骤，并在"
    " sub_task 中按用户需求的原始顺序逐条列出各部分，用一次 API 调用全部完成——"
    "宁可让技能在一次回答里写 1500 字，也绝不为每个要求单开一步、反复调用同一个"
    "技能重复贴代码。注意：合并同类项绝不适用于规则 3 的不同交付物场景。\n"
    "5. 拆分门槛：不同交付物类型必须按规则 3 拆分；【同一交付物内部】的不同部分"
    "（如写代码 + 画图解 + 面试考点中同属文字输出的部分）按规则 4 合并，"
    "只有当某部分必须依赖前置步骤的实际产出（如必须先拿到代码才能画图）时，"
    "才允许在同交付物内拆分为多步。\n"
    "6. 顺序保持：steps 数组必须严格保持用户需求中各要求的先后顺序"
    "（如先报告 -> 再表格 -> 最后PPT；先原理 -> 再步骤 -> 再代码），禁止打乱重排。\n"
    "7. depends_on 为本步骤依赖的前置步骤编号数组（引用前序步骤的 step 值）：\n"
    "   - 没有数据依赖、可独立执行的步骤必须输出 []（如「面试准备」不依赖"
    "「代码生成」；「PPT大纲」不依赖「数据表格」）；\n"
    "   - 只有必须使用某前置步骤产出才能执行的步骤才声明依赖"
    "（如「可视化图解」依赖「代码生成」的产出）；\n"
    "   - 禁止依赖后续步骤或自身。\n"
    "8. complexity 为本步骤的复杂度标签，按子任务语义判定：\n"
    '   - "complex"：需要深度逻辑推理、多步验证、复杂推导或调试'
    "（如推导 0-1 背包的动态规划方程、图解红黑树旋转、排查死循环 Bug），"
    "或合并了多个子要求的长文生成；\n"
    '   - "simple"：单步操作、不需深入推导、纯文本生成'
    "（如写一段标准的快速排序代码、总结一段文字）。\n"
    "9. 单个交付物且单个技能足以完成时只输出一个步骤；没有任何技能适用时输出"
    ' {"steps": []}。'
)

# ============ 两阶段规划提示词（2026-09-29 架构重构） ============
# 合法交付物形态标签（阶段一子任务标注用；kind 与 _DELIVERABLE_KINDS 同名对应）
DELIVERABLES = ("doc", "sheet", "slide", "web", "chart", "code", "text")

# 阶段一·任务分解者：职责单一——只拆子任务、标注交付物形态，禁止选技能。
# 职责分离是本架构的根基：旧模式一次调用同时「拆分+选技能+编排」，生成模型
# 在这种复合指令下会走捷径（合并输出/少输出步骤），多交付物需求被压成单技能。
DECOMPOSE_SYSTEM = (
    "你是 Nexus 技能网络的任务分解者。你的唯一职责：把用户需求拆分为互不重叠的"
    "子任务清单，并为每个子任务标注交付物形态。你【不选择技能、不提及任何技能】。\n"
    "严格遵守：\n"
    '1. 只输出一个 JSON 对象，禁止任何解释、前后缀或代码块标记，格式：\n'
    '   {"subtasks": [{"task": "子任务描述（含具体要求）", "deliverable": "doc"}]}\n'
    "2. deliverable 只能取以下值之一（按该子任务最终产出的形态判定）：\n"
    '   - "doc"：文字报告/文档/文章/纪要等成文交付物；\n'
    '   - "sheet"：数据表格/Excel/统计表；\n'
    '   - "slide"：演示文稿/PPT/幻灯片/PPT大纲；\n'
    '   - "web"：网页/前端页面；\n'
    '   - "chart"：图表/可视化图；\n'
    '   - "code"：代码/脚本/程序；\n'
    '   - "text"：纯文字回答（讲解/解释/分析等无固定成文形态）。\n'
    "3. 交付物形态不同的部分必须拆成不同子任务——如「销售报告 + 核心数据表格"
    " + PPT大纲」必须拆为 3 个子任务（doc/sheet/slide），绝不允许合并成一个子任务；\n"
    "4. 同一交付物内部的多个要求（如讲解任务的原理+步骤+代码）才合并为一个子任务，"
    "并在 task 中按原始顺序逐条列出；\n"
    "5. 每个子任务的 task 必须携带完成它所需的全部具体要求（从需求原文抄录关键"
    "约束），后续执行者只能看到本子任务 task 与前序步骤产出；\n"
    "6. 子任务严格保持需求中的原始顺序，最多 %d 个；\n"
    '7. 需求无法拆出任何子任务时输出 {"subtasks": []}。'
) % MAX_PLAN_STEPS

# 阶段二·技能绑定者：拿到子任务清单与各自检索候选，做选择题式绑定。
# 候选由子任务级向量检索给出（相似度分数可见），GLM 只需判断与编排——
# 幻觉空间从「全库自由发挥」缩小到「候选内挑选+清单校对」。
MATCH_SYSTEM = (
    "你是 Nexus 技能网络的技能绑定者。给你一份子任务清单（含交付物形态标签）与"
    "每个子任务的检索候选技能（含余弦相似度分数），你的职责：为每个子任务绑定"
    "最精准的技能并编排依赖。\n"
    "严格遵守：\n"
    '1. 只输出一个 JSON 对象，禁止任何解释、前后缀或代码块标记，格式：\n'
    '   {"steps": [{"step": 1, "skill_id": "技能标识", "sub_task": "本步骤要完成的子任务",'
    ' "depends_on": [], "complexity": "simple"}]}\n'
    "2. skill_id 只能取自「可用技能清单」；绑定优先选择该子任务检索候选中相似度"
    "最高且场景匹配的技能，候选均不合适时才从清单中另选。\n"
    "3. 每个子任务对应一个步骤，步骤顺序严格保持子任务顺序；交付物形态不同的"
    "子任务（如报告 doc/表格 sheet/PPT slide）必须绑定不同技能——绝不允许把"
    "多个不同形态的子任务绑给同一个技能。\n"
    "4. sub_task 直接使用子任务原文（禁止缩写、禁止改写要求）。\n"
    "5. depends_on 为本步骤依赖的前置步骤编号数组：只有必须使用某前置步骤产出"
    "（如数据表格需从报告中提取数据、PPT大纲基于报告内容）才声明，否则输出 []；"
    "禁止依赖后续步骤或自身。\n"
    '6. complexity：需要深度逻辑推理/多步验证/复杂推导为 "complex"，否则 "simple"。\n'
    "7. 某子任务在清单中确实找不到任何适用技能时，跳过该子任务（不输出对应步骤）。\n"
    '8. 无法为任何子任务绑定技能时输出 {"steps": []}。'
)


# ============ 计划数据模型（Pydantic 强校验，防幻觉格式） ============
class PlanStep(BaseModel):
    """执行计划中的一步（step 序号由本模块重排，模型输出值不信任）。

    depends_on：翻译后的依赖编号（本模块重排后的 1..n 序号，严格前向，
    天然无环）；编号引用被剔除/不存在的步骤时丢弃该依赖项。
    模型未输出 depends_on 字段时由 parse_plan 兜底为链式串行
    （每步依赖前一步，与旧严格串行语义一致）。
    """
    step: int = 0
    skill_id: str = ""
    sub_task: str = ""
    depends_on: List[int] = []
    complexity: str = "simple"    # 复杂度标签（simple/complex），动态 Token 预算依据
    ref_skill_id: str = ""        # 领域参考技能（改绑不弃用：形态纠错时原技能
    # 降级为内容视角参考，执行时注入[领域参考]块；多个以英文逗号连接）


class ExecutionPlan(BaseModel):
    """规划者输出的完整执行计划（steps 必填：缺字段即判定格式幻觉）。"""
    steps: List[PlanStep]


class PlanResult(BaseModel):
    """规划结果（api 层据此决定事件流走向）。

    mode:
    - plan             规划成功（含单步骤计划）
    - single_fallback  格式幻觉 -> 降级检索 Top-1 单技能
    - direct           无匹配（规划者判定/技能库为空/降级后仍无可用技能/
                       规划 GLM 异常直答兜底成功），answer 为通用模型直答内容
                       ——前端据此渲染「直答 + 技能自生长邀请」完整闭环，
                       绝不让用户卡在报错界面
    - error            直答兜底也失败（网络/Key 彻底不可用），error 为用户
                       可读中文错误（前端仍会保留需求上下文 + 追加创建邀请）
    top_score: 降级检索的 Top-1 得分（-1 = 本次规划未发生检索），
               随「待创建技能」状态打包给前端。
    """
    mode: str
    steps: List[PlanStep] = []
    note: str = ""      # 降级/剔除说明（前端面板展示）
    answer: str = ""    # mode=direct 时的直答内容
    error: str = ""     # mode=error 时的错误信息
    top_score: float = -1.0


# ============ 计划解析（提取 JSON -> Pydantic 校验 -> 合法性过滤） ============
def parse_plan(raw, valid_ids):
    """模型原始输出 -> (ExecutionPlan | None, dropped, hallucinated_ids)。

    返回 None 表示格式幻觉（提取不到 JSON / 结构校验失败 / 所有 step 引用
    的技能都不在技能库中）。否则返回剔除非法 skill_id 后的计划
    （step 序号重排为 1..n）、被剔除的步骤数与幻觉 skill_id 列表。

    depends_on 翻译规则（并行波调度依据）：
    - 模型声明的依赖编号按「输出数组位置（1-based）」解释（step 字段值不
      可信任，位置才是稳定基准；模型输出规范 1..n 时两者等价）；
    - 剔除幻觉步骤后经 old->new 映射翻译；引用被剔除/不存在/后序步骤的
      依赖项直接丢弃（只保留 < 自身新序号的依赖，天然无环）；
    - 模型完全未输出 depends_on 字段（旧格式）时兜底为链式串行
      （每步依赖前一步），与改造前的严格串行语义一致。
    """
    obj = llm_client.extract_json_object(raw)
    if not obj:
        return None, 0, []
    try:
        plan = ExecutionPlan.model_validate(json.loads(obj))
    except Exception:
        return None, 0, []
    kept, dropped, ghost = [], 0, []     # kept: (sid, sub_task, raw_deps|None, pos, cx)
    any_declared = False
    for pos, s in enumerate(plan.steps, 1):
        sid = str(s.skill_id or "").strip()
        if sid in valid_ids:
            declared = ("depends_on" in s.model_fields_set)
            raw_deps = [int(x) for x in (s.depends_on or [])] if declared else None
            if declared:
                any_declared = True
            cx = (str(s.complexity or "").strip().lower()
                  if "complexity" in s.model_fields_set else "")
            if cx not in ("simple", "complex"):
                # 未声明/标签非法：按子任务语义关键词兜底
                cx = skill_loader.classify_complexity(str(s.sub_task or ""))
            kept.append((sid, str(s.sub_task or "").strip(), raw_deps, pos, cx))
        else:
            dropped += 1
            if sid:
                ghost.append(sid)
    if not kept:
        # steps 本就为空 = 规划者明确判定无匹配（不算幻觉）；
        # 有 step 但全部引用非法技能 = 等价格式幻觉。
        return (None, dropped, ghost) if dropped else (plan, 0, [])
    mapping = {pos: new for new, (_, _, _, pos, _cx) in enumerate(kept, 1)}
    steps = []
    for new, (sid, sub_task, raw_deps, _pos, cx) in enumerate(kept, 1):
        if not any_declared or raw_deps is None:
            deps = [new - 1] if (new > 1 and not any_declared) else []
        else:
            # 只保留可解析且指向有效前序步骤的依赖（丢弃幻觉/后向引用，无环）
            deps = sorted({mapping[d] for d in raw_deps
                           if d in mapping and mapping[d] < new})
        steps.append(PlanStep(step=new, skill_id=sid, sub_task=sub_task,
                              depends_on=deps, complexity=cx))
    return ExecutionPlan(steps=steps), dropped, ghost


# ============ 合并同类项（防过度拆分：相邻同技能步骤合并为单步） ============
# 交付物类型关键词（2026-09-29 交付物拆分事故回归）：相邻同技能步骤若涉及
# 不同形态的交付物（文档/表格/演示/网页），绝不合并——合并会让「报告+表格
# +PPT」被同一个技能一次性包干，违背 PLAN_SYSTEM 规则 3 的强制拆分要求。
# 只用于「阻止合并」（宁可不合并，不错误包干），不用于主动改写 skill_id。
_DELIVERABLE_KINDS = {
    "doc": ("报告", "文档", "文章", "论文", "纪要", "docx", "word", "pdf",
            "documentation", "co-author"),
    "sheet": ("表格", "excel", "xlsx", "电子表格", "数据表", "csv",
              "spreadsheet"),
    "slide": ("ppt", "演示", "幻灯", "slides", "keynote", "presentation"),
    "web": ("网页", "html", "前端页面", "落地页"),
}

# skill_id 字面量 -> 交付物类别（优先于文本关键词判定；本地标准技能库直接命中）
_KIND_ID_MAP = {
    "xlsx": "sheet", "sheet": "sheet", "csv": "sheet",
    "pptx": "slide", "ppt": "slide", "potx": "slide",
    "docx": "doc", "doc": "doc", "pdf": "doc", "word": "doc",
}


def _deliverable_kinds(text):
    """识别子任务文本涉及的交付物类型集合（doc/sheet/slide/web）。

    输入侧辨析（2026-09-30，治「读取 Excel 写代码」被误判成交付表格）：
    交付物词仅作为数据来源被提及（前文紧邻「读取/解析/基于/从/导入」等
    输入动词，如「读取这个 Excel 的数据」）时不计入形态——形态看产出，
    不看输入。
    """
    t = str(text or "").lower()
    kinds = set()
    for kind, words in _DELIVERABLE_KINDS.items():
        for w in words:
            for m in re.finditer(re.escape(w), t, re.I):
                head = t[max(0, m.start() - 14):m.start()]
                if not _INPUT_VERB_RE.search(head):
                    kinds.add(kind)
                    break
            if kind in kinds:
                break
    return kinds


# 输入动词模式：交付物词前 14 字符窗口内以输入动词结尾 = 输入侧提及
_INPUT_VERB_RE = re.compile(
    r"(读取|读出|读这|解析|基于|导入|输入|来自|从该|从此|从这|读取该)"
    r"[^，。；！？]{0,8}$")


def _is_input_side_mention(text, kind):
    """阶段一标注的交付物是否仅为输入侧提及（如「读取这个 Excel」）。"""
    t = str(text or "")
    for w in _DELIVERABLE_KINDS.get(kind, ()):
        for m in re.finditer(re.escape(w), t, re.I):
            head = t[max(0, m.start() - 14):m.start()]
            if _INPUT_VERB_RE.search(head):
                return True
    return False


def _skill_kinds(skill_id, skills_map):
    """判定一个技能服务的交付物类别集合（skill_id 字面量 + 元数据关键词）。

    返回集合而非单值：一个技能可能服务多类形态（如 pdf 既能做文档也能
    被描述为含 "document" 的表格工具），调用方按「目标类别 ∈ 集合」判断，
    避免多类别技能被误判为类别不符而触发错误修正。
    """
    sid = str(skill_id or "").lower()
    kinds = set()
    for token, kind in _KIND_ID_MAP.items():
        if token in sid:
            kinds.add(kind)
    s = skills_map.get(skill_id) or {}
    meta = s.get("meta") or {}
    text = " ".join([sid, str(s.get("name") or ""),
                     str(meta.get("description") or ""),
                     str(meta.get("when_to_use") or "")]).lower()
    for kind, words in _DELIVERABLE_KINDS.items():
        if any(w in text for w in words):
            kinds.add(kind)
    return kinds


# 确定性映射优先级：交付物类别 -> 本地技能 id（库中存在者排最前）
_KIND_SKILL_PRIORITY = {
    "doc": ("doc-coauthoring", "docx", "pdf"),
    "sheet": ("xlsx",),
    "slide": ("pptx",),
    "web": ("web-artifacts-builder", "frontend-design"),
}


def _skills_of_kind(kind, skills_map):
    """本地技能库中服务某交付物类别的技能 id 列表（优先级列表在前）。"""
    prio = [p for p in _KIND_SKILL_PRIORITY.get(kind, ()) if p in skills_map]
    rest = [sid for sid in sorted(skills_map)
            if sid not in prio and kind in _skill_kinds(sid, skills_map)]
    return prio + rest


def merge_same_skill_steps(steps):
    """相邻同技能步骤合并为一个步骤（规划后的确定性兜底，防过度拆分）。

    背景（2026-09-27 用户拍板）：「讲解冒泡排序」的 4 个要求（原理/步骤/
    代码/解释）曾被机械拆成 4 步全交给同一技能，反复贴同样的代码。除
    PLAN_SYSTEM 的提示词约束外，此处再做一道确定性兜底。

    交付物保护（2026-09-29 用户拍板，最高优先级）：相邻同技能步骤段内，
    只要各步 sub_task 检出【不同形态的交付物】（文档/表格/演示/网页，见
    _DELIVERABLE_KINDS），该段绝不合并——例如 GLM 误把「销售报告/数据
    表格/PPT大纲」三部分全绑给 pdf 输出三步时，合并会把三个独立交付物
    塞给一次调用包干；保护后保留三步独立执行，执行侧仍可按步交付。
    （保护只阻止合并、不改写 skill_id；真正把三部分绑到正确技能由
    PLAN_SYSTEM 规则 3 的提示词约束完成。）

    只合并「位置相邻且 skill_id 相同」的连续步骤段——跨技能步骤可能依赖
    中间产出，非相邻的盲合并会引入依赖环；相邻段合并已被证明不引入环：
    - 合并后 sub_task 以 skill_loader.MERGE_MARKER 开头，按原顺序编号列出
      各部分（执行侧据此在系统提示词附加[输出结构强制]约束）；
    - depends_on 取各成员依赖的并集（指向段内成员的依赖在重映射时被
      「严格前向」过滤丢弃，合并后自依消解，天然无环）；
    - complexity 恒为 complex（多部分长文生成，Token 预算宁多勿少）。

    返回 (新步骤列表, 被合并掉的步骤数)；无可合并段时原样返回 (steps, 0)。
    """
    if len(steps) < 2:
        return steps, 0
    runs, i = [], 0                       # runs: 连续同技能段列表
    while i < len(steps):
        j = i
        while j + 1 < len(steps) and steps[j + 1].skill_id == steps[i].skill_id:
            j += 1
        runs.append(steps[i:j + 1])
        i = j + 1
    if len(runs) == len(steps):
        return steps, 0
    old_to_new, merged, merged_count = {}, [], 0
    for run in runs:
        # 交付物保护：段内检出不同形态交付物 -> 保留原步骤不合并
        #（各成员独立分配新编号，依赖重映射保持严格前向无环）
        kinds = set()
        for m in run:
            kinds |= _deliverable_kinds(m.sub_task)
        if len(run) > 1 and len(kinds) > 1:
            for m in run:
                new_no = len(merged) + 1
                old_to_new[m.step] = new_no
                merged.append(PlanStep(step=new_no, skill_id=m.skill_id,
                                       sub_task=m.sub_task,
                                       depends_on=m.depends_on,
                                       complexity=m.complexity,
                                       ref_skill_id=m.ref_skill_id))
            continue
        new_no = len(merged) + 1
        for m in run:
            old_to_new[m.step] = new_no
        if len(run) == 1:
            merged.append(run[0])
            continue
        merged_count += len(run) - 1
        parts = [str(m.sub_task or "").strip() or "（未说明的子任务）"
                 for m in run]
        sub = (skill_loader.MERGE_MARKER
               + "请严格按顺序一次性完成以下各部分（整合为一次回答，不要重复）："
               + "；".join("%d) %s" % (k, t) for k, t in enumerate(parts, 1)))
        deps = set()
        for m in run:
            deps |= set(m.depends_on or [])
        merged.append(PlanStep(step=new_no, skill_id=run[0].skill_id,
                               sub_task=sub, depends_on=sorted(deps),
                               complexity="complex",
                               ref_skill_id=",".join(
                                   dict.fromkeys(m.ref_skill_id
                                                 for m in run
                                                 if m.ref_skill_id))))
    out = []
    for s in merged:
        deps = sorted({old_to_new[d] for d in s.depends_on
                       if d in old_to_new and old_to_new[d] < s.step})
        out.append(PlanStep(step=s.step, skill_id=s.skill_id,
                            sub_task=s.sub_task, depends_on=deps,
                            complexity=s.complexity,
                            ref_skill_id=s.ref_skill_id))
    return out, merged_count


def _skill_listing(skills):
    """技能库 -> 规划者可读的清单文本（简介截断防 token 浪费）。"""
    lines = []
    for i, s in enumerate(sorted(skills, key=lambda x: x["skill_id"]), 1):
        lines.append(
            "%d. skill_id=%s | 名称=%s | 简介=%s | 适用场景=%s"
            % (i, s["skill_id"], s["name"],
               str(s["meta"].get("description", ""))[:80],
               str(s["meta"].get("when_to_use", ""))[:60]))
    return "\n".join(lines)


# ============ 降级路径 ============
def _direct(question, api_key, model, note="", top_score=-1.0):
    """通用模型直答（规划判定无匹配 / 降级后仍无可用技能 / 规划失败兜底）。

    直答失败（网络/Key 彻底不可用）才会返回 mode=error——那是唯一
    无路可走的情况；只要直答成功就绝不 error，技能自生长邀请由
    前端在 mode=direct 时追加。
    """
    try:
        answer = llm_client.direct_answer(question, api_key, model)
    except Exception as e:
        return PlanResult(mode="error", error=llm_client.friendly_error(e),
                          note=note, top_score=top_score)
    return PlanResult(mode="direct", answer=answer, note=note,
                      top_score=top_score)


def _fallback_single(question, api_key, model, note=""):
    """格式幻觉降级：向量检索 Top-1 单技能（score 达人工确认线才采用）。

    检索无命中或 Top-1 得分 < 人工确认线（0.3）时绝不 error：
    直答兜底 + top_score 随「待创建技能」状态打包给前端。
    """
    try:
        hits = vector_store.search_skills(api_key, question, top_k=1)
    except Exception:
        hits = []       # 检索异常按无匹配处理
    top_score = hits[0]["score"] if hits else -1.0
    if hits and hits[0]["score"] >= config.MANUAL_CONFIRM_THRESHOLD:
        return PlanResult(
            mode="single_fallback",
            steps=[PlanStep(step=1, skill_id=hits[0]["skill_id"],
                            sub_task=question,
                            complexity=skill_loader.classify_complexity(question))],
            note=note + "已降级为检索匹配的单技能执行。", top_score=top_score)
    if top_score >= 0:
        detail = ("未检索到可用技能（最高相似度 %.2f，低于 %.2f 门槛），"
                  "已由通用模型直接回答。"
                  % (top_score, config.MANUAL_CONFIRM_THRESHOLD))
    else:
        detail = "未检索到可用技能，已由通用模型直接回答。"
    return _direct(question, api_key, model, note=note + detail,
                   top_score=top_score)


# ============ 两阶段规划核心（2026-09-29 架构重构） ============
def _decompose(question, api_key, model):
    """阶段一·任务分解：GLM 只拆子任务并标注交付物形态，禁止选技能。

    返回子任务列表 [{"task", "deliverable"}]；None = 分解失败（格式幻觉/
    GLM 异常），调用方回退单阶段规划；[] = 分解者判定无可拆子任务（直答）。
    subtasks 字段缺失/非数组视为格式幻觉——宁可回退也不猜。
    """
    try:
        raw = llm_client.chat(
            api_key, model,
            [{"role": "system", "content": DECOMPOSE_SYSTEM},
             {"role": "user", "content": "[用户需求]\n%s" % question}],
            temperature=0.2,
            max_tokens=config.PLAN_MAX_TOKENS,
            reasoning_effort=config.DECOMPOSE_REASONING_EFFORT)
    except Exception:
        return None
    obj = llm_client.extract_json_object(raw)
    if not obj:
        return None
    try:
        data = json.loads(obj)
    except Exception:
        return None
    subs = data.get("subtasks") if isinstance(data, dict) else None
    if not isinstance(subs, list):
        return None
    out = []
    for s in subs[:MAX_PLAN_STEPS]:
        if not isinstance(s, dict):
            continue
        task = str(s.get("task") or "").strip()
        if not task:
            continue
        deliv = str(s.get("deliverable") or "").strip().lower()
        if deliv not in DELIVERABLES:
            deliv = _guess_deliverable(task)
        out.append({"task": task, "deliverable": deliv})
    return out


def _guess_deliverable(task):
    """deliverable 缺失/非法时按子任务文本关键词兜底（无关键词归 text）。"""
    kinds = _deliverable_kinds(task)
    for kind in ("doc", "sheet", "slide", "web"):
        if kind in kinds:
            return kind
    return "text"


def _candidates(api_key, subtasks):
    """阶段二·子任务级检索：每个子任务独立向量检索余弦 Top-K 候选。

    检索异常/索引为空 -> 每子任务空候选（绑定阶段退化为全库清单选择题，
    绝不阻断规划主链路）。
    """
    try:
        return vector_store.search_skills_batch(
            api_key, [s["task"] for s in subtasks],
            top_k=config.PLAN_SUBTASK_TOP_K)
    except Exception:
        return [[] for _ in subtasks]


def _bind(subtasks, cands, api_key, model, skills):
    """阶段三·技能绑定：候选内的选择题式绑定 + 依赖编排。

    复用 parse_plan 全套（Pydantic 校验/幻觉剔除/依赖翻译/复杂度兜底）。
    返回 (steps|None, dropped, ghost)；None = 绑定输出格式幻觉或 GLM 异常
    （调用方走确定性映射兜底，绝不退化为整段需求 Top-1 单技能）。
    """
    lines = []
    for s, cs in zip(subtasks, cands):
        if cs:
            cand = "；".join("%s（相似度 %.2f）" % (c["skill_id"], c["score"])
                             for c in cs)
        else:
            cand = "无检索候选"
        lines.append("- [%s] %s\n  检索候选：%s"
                     % (s["deliverable"], s["task"], cand))
    try:
        raw = llm_client.chat(
            api_key, model,
            [{"role": "system", "content": MATCH_SYSTEM},
             {"role": "user", "content":
              "[子任务清单与检索候选]\n%s\n\n[可用技能清单]\n%s"
              % ("\n".join(lines), _skill_listing(skills))}],
            temperature=0.2,
            max_tokens=config.PLAN_MAX_TOKENS,
            reasoning_effort=config.MATCH_REASONING_EFFORT)
    except Exception:
        return None, 0, []
    plan, dropped, ghost = parse_plan(raw, {s["skill_id"] for s in skills})
    if plan is None:
        return None, dropped, ghost
    return plan.steps, dropped, ghost


def _fix_deliverable_bindings(steps, subtasks, skills_map):
    """阶段四·确定性校验：交付物形态与技能类别不符时改绑本地同类技能。

    代码级硬保证，不依赖模型自觉。形态判定优先级：
    1) sub_task 原文精确对齐阶段一标注的 deliverable（权威信号——子任务
       文本天然会提及依赖的前序交付物如「从报告中提取」，纯文本判定会把
       表格子任务误判成 doc+sheet 双形态而漏修）；
    2) 对不上时按 sub_task 文本关键词判定，且仅当检出唯一形态才采纳。

    仅当当前绑定技能的类别集合不含该形态、且库中存在同类技能时才修正——
    拿不准就不动（保守方向），每次修正都在 note 留痕（前端计划面板可见）。
    """
    task_kind = {st["task"]: st["deliverable"] for st in subtasks}
    fixes, out = [], []
    for s in steps:
        kind = task_kind.get(s.sub_task)
        if kind in ("doc", "sheet", "slide", "web") \
                and _is_input_side_mention(s.sub_task, kind):
            # 阶段一标注被输入侧提及带偏（如「读取 Excel 写代码」被标
            # sheet）——降级为文本重新判定，绝不让输入型提及驱动改绑
            kind = None
        if kind not in ("doc", "sheet", "slide", "web"):
            kinds = _deliverable_kinds(s.sub_task)
            kind = next(iter(kinds)) if len(kinds) == 1 else None
        if kind and kind not in _skill_kinds(s.skill_id, skills_map):
            pool = [p for p in _skills_of_kind(kind, skills_map)
                    if p != s.skill_id]
            if pool:
                fixes.append("%s→%s" % (s.skill_id, pool[0]))
                # 改绑不弃用（2026-10-16 用户拍板）：形态与内容同等重要——
                # 原技能往往是内容视角的正确选择（如 interview 撞上文档形态），
                # 降级保留为领域参考，执行时注入[领域参考]块供内容方法论借鉴
                s = PlanStep(step=s.step, skill_id=pool[0],
                             sub_task=s.sub_task,
                             depends_on=s.depends_on,
                             complexity=s.complexity,
                             ref_skill_id=s.skill_id)
        out.append(s)
    note = ("已修正 %d 处技能绑定（交付物形态与技能类别不符，原技能保留为"
            "领域参考）：%s。" % (len(fixes), "、".join(fixes))) if fixes else ""
    return out, note


def _deterministic_bind(subtasks, skills_map):
    """阶段四·兜底：按 deliverable 形态确定性映射本地技能（完全不经 GLM）。

    机制上保证「库里有对应类别技能时，多子任务绝不会被压成单技能」——
    这是旧降级矩阵 single_fallback（整段需求 Top-1）做不到的。链式依赖
    （每步依赖前一步）：映射场景下多注入前序产出利大于弊。某形态在库中
    无任何同类技能时该子任务剔除；全部剔除返回 []。
    """
    steps = []
    for st in subtasks:
        pool = _skills_of_kind(st["deliverable"], skills_map)
        if not pool:
            continue
        n = len(steps) + 1
        steps.append(PlanStep(
            step=n, skill_id=pool[0], sub_task=st["task"],
            depends_on=[n - 1] if n > 1 else [],
            complexity=skill_loader.classify_complexity(st["task"])))
    return steps


# ============ 规划入口 ============
def _plan_single_stage(question, api_key, model, skills, note_prefix=""):
    """旧单阶段规划（分解失败时的回退路径）：一次 GLM 拆分+绑定+编排。

    保留全部旧防线（PLAN_SYSTEM 交付物强制拆分规则 / 幻觉剔除 /
    single_fallback / direct 直答兜底）。
    """
    try:
        raw = llm_client.chat(api_key, model,
                              [{"role": "system", "content": PLAN_SYSTEM},
                               {"role": "user", "content":
                                "[用户需求]\n%s\n\n[可用技能清单]\n%s"
                                % (question, _skill_listing(skills))}],
                              temperature=0.3,
                              max_tokens=config.PLAN_MAX_TOKENS,
                              reasoning_effort=config.PLAN_REASONING_EFFORT)
    except Exception:
        # 规划失败绝不 error 死路：立刻降级直答（待创建技能邀请由前端追加）
        return _direct(question, api_key, model,
                       note=note_prefix + "技能规划暂时不可用，已由通用模型"
                                            "直接回答；您也可以让我为此创建"
                                            "一个专属技能。")

    plan, dropped, ghost = parse_plan(raw, {s["skill_id"] for s in skills})
    if plan is None:
        note = note_prefix + "规划者输出格式异常（幻觉防护触发）。"
        if ghost:
            note += "引用了不存在的技能：%s。" % "、".join(ghost[:3])
        return _fallback_single(question, api_key, model, note=note)
    if not plan.steps:
        return _direct(question, api_key, model,
                       note=note_prefix
                            + "规划者判定现有技能均不适用，由通用模型直接回答。")

    note = note_prefix
    if dropped:
        note += "已剔除 %d 个引用不存在技能的步骤。" % dropped
    # 合并同类项（2026-09-27 用户拍板）：同技能相邻步骤合并为单步，
    # 「讲解冒泡排序」类需求最终只产生 1~2 步、一次性输出完整内容，
    # 而不是同一技能被反复调用、每次只贴一小段重复代码。
    plan.steps, n_merged = merge_same_skill_steps(plan.steps)
    if n_merged:
        note = (note + "已将 %d 个同技能步骤合并为单步执行。" % n_merged).strip()
    if len(plan.steps) > MAX_PLAN_STEPS:
        plan.steps = plan.steps[:MAX_PLAN_STEPS]
        for i, s in enumerate(plan.steps, 1):
            s.step = i
        note = (note + "计划超过 %d 步，已截断。" % MAX_PLAN_STEPS).strip()
    return PlanResult(mode="plan", steps=plan.steps, note=note)


def _files_context(uploaded_files):
    """用户上传附件 -> 规划上下文块（随 question 流入分解/单阶段回退/直答）。

    注入时机：make_plan 内防幻觉闸**之后**（文件块不参与恢复指令判定）；
    执行阶段 execute_skill 会对每步注入同源路径（[用户上传文件]块），
    两处文案保持一致语义：技能可经绝对路径直接读取文件。
    """
    lines = "\n".join("- %s" % p for p in uploaded_files)
    return ("【用户上传文件】\n用户上传了以下文件，规划时请把对文件的读取与"
            "处理纳入子任务拆解（执行阶段技能将通过这些绝对路径直接读取文件"
            "内容）：\n%s\n\n" % lines)


def make_plan(question, api_key, model, skills_dir=None, uploaded_files=None,
              restrict_ids=None):
    """Skill Net 两阶段规划：任务分解 -> 子任务级检索 -> 技能绑定 -> 确定性校验。

    失败绝不抛异常、也绝不轻易 error（降级矩阵见模块 docstring）：
    - 分解失败 -> 回退单阶段规划（PLAN_SYSTEM，旧降级矩阵全套）；
    - 绑定失败/全非法 -> 按 deliverable 形态确定性映射本地技能
      （绝不退化为整段需求 Top-1 单技能）；映射不出 -> single_fallback/direct；
    - 直答兜底成功就绝不 error，仅当直答也失败（网络/Key 彻底不可用）才
      mode=error。

    用户上传附件（2026-09-29）：uploaded_files 非空时在防幻觉闸之后把
    [用户上传文件]块前缀拼入 question——分解者/单阶段回退/直答兜底全部
    感知文件存在，把「读取/分析上传文件」纳入子任务拆解；路径注入与
    执行侧 execute_skill 保持同源。

    防幻觉第一道闸（2026-09-28）：question 不含具体任务目标（裸恢复
    指令/疑问句式/系统话术回灌）时**禁止检索与技能匹配**，直接直答——
    绝不让「继续执行未完成的任务」被幻觉匹配成某个技能去执行空任务。
    """
    if is_invalid_task_question(question):
        return _direct(question, api_key, model,
                       note="该输入未包含具体任务目标（可能是恢复/追问类指令），"
                            "已跳过技能匹配。")
    if uploaded_files:
        question = "%s%s" % (_files_context(uploaded_files), question)
    try:
        skills = skill_loader.scan_skills(skills_dir)
    except Exception:
        skills = []     # 技能目录异常按空库处理，直答兜底
    # 手动挑选模式（2026-09-30）：限定技能绑定范围——分解照常（子任务由
    # 需求决定），但候选检索与绑定只在本列表内的技能中进行
    if restrict_ids is not None:
        rid = {str(x) for x in restrict_ids}
        skills = [s for s in skills if s["skill_id"] in rid]
    if not skills:
        return _direct(question, api_key, model,
                       note="所选技能集为空或不存在，由通用模型直接回答。"
                            "请返回技能网络重新挑选。")
    skills_map = {s["skill_id"]: s for s in skills}

    # ---- 阶段一：任务分解（职责单一，禁止选技能） ----
    subtasks = _decompose(question, api_key, model)
    if subtasks is None:
        # 分解失败：回退旧单阶段规划（PLAN_SYSTEM + 旧降级矩阵全套）
        return _plan_single_stage(question, api_key, model, skills,
                                  note_prefix="任务分解异常，已回退单阶段规划。")
    if not subtasks:
        return _direct(question, api_key, model,
                       note="规划者判定该需求无需拆分子任务，由通用模型直接回答。")

    # ---- 阶段二：子任务级向量检索候选（粒度矫正：子任务↔技能） ----
    cands = _candidates(api_key, subtasks)
    if restrict_ids is not None:
        # 手动挑选：候选裁剪到选中集合——绑定者只见选中技能，绝不越界
        cands = [[c for c in cs if c["skill_id"] in
                  {str(x) for x in restrict_ids}] for cs in cands]

    # ---- 阶段三：技能绑定（候选内选择题 + 依赖编排） ----
    steps, dropped, ghost = _bind(subtasks, cands, api_key, model, skills)

    # ---- 阶段四：确定性校验与兜底 ----
    if steps:
        steps, fix_note = _fix_deliverable_bindings(steps, subtasks, skills_map)
        note = ("已将需求拆分为 %d 个子任务，逐一执行子任务级向量检索后绑定技能。"
                % len(subtasks))
        if dropped:
            note += "已剔除 %d 个引用不存在技能的步骤。" % dropped
        if ghost:
            note += "引用了不存在的技能：%s。" % "、".join(ghost[:3])
        if fix_note:
            note += fix_note
        # 检索透明化（2026-09-30）：note 展示每个子任务的候选技能与得分
        #（含最终落选者）——「为什么选它 / 为什么没选它」全程可见，
        # 用户可据此判断匹配质量或反馈技能库缺口。
        cand_bits = []
        for st, cs in zip(subtasks, cands):
            if not cs:
                continue
            top = "、".join(
                "%s（%.2f）" % ((skills_map.get(c["skill_id"]) or {})
                                .get("name") or c["skill_id"], c["score"])
                for c in cs[:3])
            cand_bits.append("【%s】候选：%s" % (str(st["task"])[:24], top))
        if cand_bits:
            note += "候选检索结果：" + " ｜ ".join(cand_bits) + "。"
    else:
        # 绑定失败/全非法/绑定者判定无技能：确定性映射兜底——绝不退化为
        # 「整段需求 Top-1 单技能」（那会重回多子任务被压成单技能的老路）
        steps = _deterministic_bind(subtasks, skills_map)
        if steps:
            return PlanResult(
                mode="plan", steps=steps,
                note="技能绑定异常，已按交付物形态确定性映射到本地技能"
                     "（%d/%d 个子任务）。" % (len(steps), len(subtasks)))
        return _fallback_single(
            question, api_key, model,
            note="技能绑定异常且本地无同类形态技能可映射。")

    # 合并同类项 + 截断（沿用旧防线；交付物保护见 merge_same_skill_steps）
    steps, n_merged = merge_same_skill_steps(steps)
    if n_merged:
        note += "已将 %d 个同技能步骤合并为单步执行。" % n_merged
    if len(steps) > MAX_PLAN_STEPS:
        steps = steps[:MAX_PLAN_STEPS]
        for i, s in enumerate(steps, 1):
            s.step = i
        note += "计划超过 %d 步，已截断。" % MAX_PLAN_STEPS
    return PlanResult(mode="plan", steps=steps, note=note)
