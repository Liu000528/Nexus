# -*- coding: utf-8 -*-
"""models/ —— Pydantic 数据模型（API 请求与响应的统一契约）。

字段含义详见《Nexus 前后端接口约定文档》；前端应按本契约解析响应。
"""
from typing import List, Optional

from pydantic import BaseModel, Field

from backend.config import DEFAULT_GLM_MODEL


# ============ 通用 ============
class SkillHit(BaseModel):
    """检索命中的一个技能（score = 1 - cosine_distance，0~1，越高越相关）。"""
    skill_id: str
    name: str
    description: str = ""
    version: str = ""
    score: float
    below_threshold: bool = False


class SkillDraft(BaseModel):
    """技能草稿（generate_skill_draft 的产物；确认前绝不落盘）。"""
    skill_id: str
    name: str
    description: str = ""
    when_to_use: str = ""
    tags: List[str] = []
    body: str = ""


# ============ /api/enhance ============
class EnhanceRequest(BaseModel):
    text: str = Field(min_length=1, description="用户原始输入")
    model: str = DEFAULT_GLM_MODEL
    uploaded_files: Optional[List[str]] = Field(
        default=None,
        description="本次上传附件的绝对路径列表（/api/upload 返回的 files[].path）；"
                    "非空时增强输入附加[用户上传文件]块，让增强提示词覆盖文件任务")


class EnhanceResponse(BaseModel):
    enhanced: str


# ============ /api/search ============
class SearchRequest(BaseModel):
    task_id: str = Field(min_length=1, description="当前任务 ID（记忆隔离与存档）")
    text: str = Field(min_length=1, description="确认后的增强提示词")
    original: str = ""   # 用户原始输入（随存档写入 metadata，可空）
    model: str = DEFAULT_GLM_MODEL
    top_k: int = 3


class SearchResponse(BaseModel):
    results: List[SkillHit]
    archived: bool = False   # 本次查询是否已静默存档至任务专属集合


# ============ /api/plan（同步规划，拆分自 execute 以支持失败重试/跳过） ============
class PlanRequest(BaseModel):
    task_id: str = Field(min_length=1, description="当前任务 ID（记忆隔离与存档）")
    question: str = Field(min_length=1, description="用户请求（增强后文本）")
    original: str = ""    # 用户原始输入（随任务记忆存档写入 metadata）
    model: str = DEFAULT_GLM_MODEL
    uploaded_files: Optional[List[str]] = Field(
        default=None,
        description="上传附件绝对路径列表；缺省时后端自动扫描 "
                    "tmp/uploads/{task_id}/（未终态任务的残留附件），"
                    "规划 question 前注入[用户上传文件]块")
    restrict_ids: Optional[List[str]] = Field(
        default=None,
        description="手动挑选模式：限定技能绑定范围——分解照常，但检索候选"
                    "与绑定只在本列表内的技能中进行；None=全库")


class PlanStepOut(BaseModel):
    """计划步骤（含中文显示名与依赖编号，前端面板直接展示并回传）。"""
    step: int = 0
    skill_id: str = ""
    sub_task: str = ""
    name: str = ""
    depends_on: List[int] = Field(
        default=[],
        description="本步骤依赖的前置步骤编号（原计划编号，空=可并行）；"
                    "前端执行时随 steps 原样回传")
    complexity: str = Field(
        default="simple",
        description="步骤复杂度标签（simple/complex），决定动态 Token 预算与"
                    "推理强度档位（config.COMPLEXITY_PARAMS）；前端执行时随 "
                    "steps 原样回传")
    ref_skill_id: str = Field(
        default="",
        description="领域参考技能（改绑不弃用）：形态纠错改绑时保留的原技能，"
                    "执行时注入[领域参考]块供内容方法论借鉴；前端执行时随 "
                    "steps 原样回传")


class PlanResponse(BaseModel):
    """同步规划结果。

    mode=plan / single_fallback：steps 为执行计划（前端持计划调 /api/execute）；
    mode=direct：answer 为通用模型直答内容（前端短路展示，无需再执行）；
    mode=error：error 为用户可读中文错误（规划 GLM 调用失败）。
    archived：本次查询是否已静默存档（/api/plan 是存档的唯一发生点）。
    """
    mode: str
    steps: List[PlanStepOut] = []
    note: str = ""
    answer: str = ""
    error: str = ""
    archived: bool = False
    top_score: float = Field(
        default=-1.0,
        description="降级检索 Top-1 得分（-1=本次规划未发生检索）；"
                    "mode=direct 时随「待创建技能」状态打包给前端，"
                    "供技能自生长邀请卡使用")


# ============ /api/execute（NDJSON 流式响应） ============
class PlanStepSpec(BaseModel):
    """前端显式回传的执行计划步骤（/api/plan 的产物，或续跑的剩余步骤）。"""
    skill_id: str = Field(min_length=1)
    sub_task: str = ""
    depends_on: List[int] = Field(
        default=[],
        description="本步骤依赖的前置步骤编号（原计划编号，空=可并行）；"
                    "后端据此做拓扑波并行调度")
    complexity: str = Field(
        default="simple",
        description="步骤复杂度标签（simple/complex），决定动态 Token 预算与"
                    "推理强度档位；缺省/非法时后端按子任务语义关键词兜底")
    ref_skill_id: str = Field(
        default="",
        description="领域参考技能 id（改绑不弃用，可含逗号分隔的多个）；"
                    "执行该步时注入[领域参考]块")


class DoneStepSpec(BaseModel):
    """续跑上下文：已完成步骤的产出（回传后注入 [前序产出精炼]）。"""
    step: int = 0
    skill_id: str = ""
    name: str = ""
    sub_task: str = ""
    answer: str = ""


class ExecuteRequest(BaseModel):
    task_id: str = Field(min_length=1)
    question: str = Field(min_length=1, description="用户请求（增强后文本）")
    original: str = ""    # 用户原始输入（随任务记忆存档写入 metadata）
    skill_ids: Optional[List[str]] = Field(
        default=None,
        description="手动模式：显式指定技能与执行顺序（遗留多选卡片路径）；"
                    "为空/缺省时走 Planner 自主规划（Skill Net 模式）")
    steps: Optional[List[PlanStepSpec]] = Field(
        default=None,
        description="前端持计划模式：显式传入执行计划（/api/plan 产物或失败续跑的"
                    "剩余步骤）；显式传入时跳过规划且**不重复存档**（存档已在"
                    "/api/plan 完成）；与 skill_ids 同时存在时本字段优先")
    done_context: Optional[List[DoneStepSpec]] = Field(
        default=None,
        description="续跑上下文：已完成步骤的产出列表（作为 initial pipeline_context "
                    "参与 [前序产出精炼] 注入与最终组装）")
    start_index: int = Field(
        default=1, ge=1,
        description="本次流首步在原计划中的序号（续跑时对齐事件编号，默认 1）")
    uploaded_files: Optional[List[str]] = Field(
        default=None,
        description="上传附件绝对路径列表；缺省时后端自动扫描 "
                    "tmp/uploads/{task_id}/（重试/恢复续跑时前端无需重传，"
                    "只要任务未终态目录仍在即自动注入每步技能 Prompt）")
    model: str = DEFAULT_GLM_MODEL


# ============ /api/upload（multipart 附件上传） ============
class UploadFileOut(BaseModel):
    """已保存的一个上传附件（服务端绝对路径，供技能 Prompt 注入读取）。"""
    name: str
    path: str
    size: int


class UploadResponse(BaseModel):
    """附件上传结果：路径列表随 enhance 请求回传（并驱动自动扫描兜底）。

    warnings（2026-09-29）：文本预提取的非致命提示（加密/扫描件/提取失败），
    逐文件一条；上传本身仍然成功。"""
    ok: bool
    task_id: str
    files: List[UploadFileOut] = []
    message: str = ""
    warnings: List[str] = []


# ============ /api/direct · /api/recommend · /api/verify_key ============
class DirectRequest(BaseModel):
    text: str = Field(min_length=1)
    model: str = DEFAULT_GLM_MODEL


class DirectResponse(BaseModel):
    answer: str


class RecommendRequest(BaseModel):
    question: str = Field(min_length=1, description="用户原始提问")
    hits: List[SkillHit]
    model: str = DEFAULT_GLM_MODEL


class RecommendResponse(BaseModel):
    recommendation: str


class VerifyKeyRequest(BaseModel):
    model: str = DEFAULT_GLM_MODEL


class VerifyKeyResponse(BaseModel):
    ok: bool
    message: str


# ============ /api/generate_skill_draft · /api/save_skill ============
class DraftRequest(BaseModel):
    question: str = Field(min_length=1, description="用户原始问题")
    enhanced_text: str = Field(min_length=1, description="增强提示词")
    model: str = DEFAULT_GLM_MODEL


class DraftResponse(BaseModel):
    draft: SkillDraft


class SaveSkillRequest(BaseModel):
    draft: SkillDraft


class SaveSkillResponse(BaseModel):
    skill_id: str
    skill_dir: str
    indexed_count: int
    errors: List[dict] = []


# ============ /api/scan · /api/skills ============
class ScanResponse(BaseModel):
    indexed_count: int
    errors: List[dict] = []


class SkillSummary(BaseModel):
    skill_id: str
    name: str
    version: str
    description: str = ""
    when_to_use: str = ""
    tags: List[str] = []


class SkillsResponse(BaseModel):
    indexed_count: int
    skills: List[SkillSummary]


# ============ 任务管理（/api/tasks） ============
class TaskCreateRequest(BaseModel):
    name: str = ""


class TaskRenameRequest(BaseModel):
    name: str = Field(min_length=1,
                      description="新的任务名称（纯空格由端点校验拒绝）")


class TaskInfo(BaseModel):
    task_id: str
    name: str
    created_at: str


class TaskListResponse(BaseModel):
    tasks: List[TaskInfo]


class TaskCreatedResponse(BaseModel):
    task: TaskInfo


class HistoryResponse(BaseModel):
    task_id: str
    messages: list


class HistorySaveRequest(BaseModel):
    messages: list = Field(default_factory=list,
                           description="全量聊天历史（前端定义结构，后端原样落盘）")


# ============ /api/tasks/{id}/pending（未完成任务恢复链路，2026-09-28） ============
class PendingStepOut(PlanStepOut):
    """历史计划步骤（含实时状态与产出，前端据此重建面板并续跑）。"""
    state: str = Field(default="pending",
                       description="步骤状态：pending/running/done/failed/skipped")
    elapsed: float | None = None
    answer: str = ""
    error: str = ""


class PendingPlanResponse(BaseModel):
    """任务内最近一个未完成的 Skill Net 计划（「继续执行」恢复链路数据源）。

    found=False 表示当前任务没有未完成计划（前端回系统消息引导重新描述）；
    found=True 时 steps 为**全量步骤**（含已完成步骤的 state/answer，前端
    重建完整面板），start_index 为最早未完成步骤编号（续跑起点，failed
    步骤原位重试语义），question/original 为原任务的增强词与原始输入。
    """
    found: bool = False
    mode: str = ""
    question: str = ""
    original: str = ""
    note: str = ""
    archived: bool | None = None
    start_index: int = 1
    steps: List[PendingStepOut] = []
    total: int = 0


class OkResponse(BaseModel):
    ok: bool
    message: str = ""
