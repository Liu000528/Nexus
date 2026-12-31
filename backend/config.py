# -*- coding: utf-8 -*-
"""config.py —— Nexus 生产版后端配置中心（前后端分离架构）。

与旧版（skill-agent 单体）的关键差异：
- API Key 不再落盘：config.json / load_config / save_config 全部移除，
  Key 由前端每次请求通过 HTTP Header（X-Zhipu-Key）临时传入，用完即弃；
- 数据根锚定 nexus/ 项目根（backend 包的上一级），与启动工作目录无关；
- skills/ tasks/ chroma_db/ tmp/ 四个数据目录全部由本模块统一定义，
  core/ 与 api/ 一律引用本模块常量，不自行拼路径。
"""
import os

# 数据根：默认 = backend 包的上一级（nexus/ 项目根）。
# NEXUS_DATA_ROOT 环境变量仅用于自动化测试隔离（把数据根指到临时目录），
# 生产/日常开发不设置，行为恒定。
PROJECT_ROOT = (os.environ.get("NEXUS_DATA_ROOT")
                or os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# 技能目录：默认 nexus/skills/；NEXUS_SKILLS_DIR 仅供测试/高级自定义覆盖。
SKILLS_DIR = os.environ.get("NEXUS_SKILLS_DIR") or os.path.join(PROJECT_ROOT, "skills")

# 其余数据目录（全部锚定数据根，与启动 CWD 无关）
TASKS_DIR = os.path.join(PROJECT_ROOT, "tasks")
CHROMA_PATH = os.path.join(PROJECT_ROOT, "chroma_db")
TMP_ROOT = os.path.join(PROJECT_ROOT, "tmp")
CACHE_DIR = os.path.join(PROJECT_ROOT, "cache")   # 执行结果指纹缓存
UPLOADS_DIR = os.path.join(TMP_ROOT, "uploads")   # 用户上传附件（任务级，用完即清）

# ============ 文件上传（2026-09-29：附件直传技能执行） ============
# 生命周期铁律：上传文件仅供本次任务执行使用——任务 done(ok=true) 后在
# finally 中整目录删除（绝不永久保留用户文件）；失败/终止（ok=false）
# 保留供重试/恢复续跑，另有 UPLOAD_STALE_HOURS 过期兜底清理。
UPLOAD_ALLOWED_EXTS = (".pdf", ".xlsx", ".pptx", ".docx", ".txt", ".md", ".csv")
UPLOAD_MAX_SIZE = 50 * 1024 * 1024      # 单文件上限 50MB
UPLOAD_MAX_COUNT = 3                    # 单次最多 3 个文件
UPLOAD_STALE_HOURS = 24                 # 兜底清理：超过 24h 的残留上传目录

# ============ 智谱 API 常量（GLM 与 embedding-3 共用同一个 Key） ============
ZHIPU_BASE_URL = "https://open.bigmodel.cn/api/paas/v4/"

# 嵌入模型固定 embedding-3，不随 GLM 模型选择变化；维度固定官方默认 2048
EMBEDDING_MODEL = "embedding-3"
EMBEDDING_DIM = 2048

# GLM 模型清单（编码均为全小写，符合智谱官方 API 规范）
AVAILABLE_GLM_MODELS = [
    "glm-4.5-flash",    # 注意：官方已于 2026-01-30 下线，调用会自动路由至 glm-4.7-flash
    "glm-4.7-flash",
    "glm-4-plus",
    "glm-4-air",
    "glm-4-flash",      # 免费，默认兜底
    "glm-5.3-flash",
]
DEFAULT_GLM_MODEL = "glm-5.3-flash"

# ============ 混合调度阈值（前端按 Top-1 相似度分支展示） ============
# >= 0.5        自动执行（前端提示后直接调 /api/execute）
# 0.3 ~ 0.5     人工确认（前端渲染多选卡片 + 调 /api/recommend 取推荐语）
# < 0.3         无匹配（前端调 /api/direct 由通用模型直答）
AUTO_EXECUTE_THRESHOLD = 0.5
MANUAL_CONFIRM_THRESHOLD = 0.3
# 检索相关性绝对门槛（低于该值仅在结果中标记 below_threshold，不强制过滤）
RELEVANCE_THRESHOLD = 0.5

# ============ Skill Net 执行引擎（波调度：串联接替 + 并联同步） ============
# 2026-10-06 用户拍板恢复并行波调度：同波步骤（互不依赖=并联）线程池并发，
# 跨波步骤（依赖链=串联）严格接替；本常量为单波并发上限。
MAX_PARALLEL_STEPS = 3

# ============ 动态 Token 预算（按任务复杂度分档，2026-09-27 用户拍板） ============
# 关键语义：GLM-5.3 系列强制思考，且 max_tokens 是「思考+正文」总预算——
# 统一定低会被思考吃光（正文 0 输出，结果丢失事故），统一定高则简单任务
# 白白拉长耗时。由 Planner 给每个步骤打复杂度标签，按档位分派参数：
#   simple  -> 8192（思考约 4000 + 正文约 4000），reasoning_effort="low"
#   complex -> 32768（深度推理给足预算），reasoning_effort="high"
# （GLM-5.3-flash 仅支持 low/high/max 三档，medium 会被映射为 high，
#   故复杂档直接用 "high"；不支持该参数的模型由 llm_client 自动降级。）
COMPLEXITY_PARAMS = {
    # 四档动态预算（2026-09-29 任务：按问题类型/复杂度/预期长度动态调整）
    # - brevity  4096/low  ：精答卷（问答/翻译/润色/简短总结）——正文短，
    #              低思考省成本，避免「改个措辞」也烧 32768/high；
    # - simple   8192/low  ：标准答（常规问答 + 中小生成）——原默认档；
    # - rich    16384/low  ：长文答（报告/文档/完整代码等长输出但推理直接）
    #              ——低思考把预算留给正文，治 simple 8192 被长正文挤爆；
    # - complex 32768/high ：深思答（多步推理/算法/调试/数学证明）——
    #              思考本身就是质量核心，沿用生产验证值。
    # effort 只用 low/high 两个已验证档位；翻倍重试封顶见 EXEC_BUDGET_CAP。
    "brevity":  {"max_tokens": 4096,  "reasoning_effort": "low"},
    "simple":   {"max_tokens": 8192,  "reasoning_effort": "low"},
    "rich":     {"max_tokens": 16384, "reasoning_effort": "low"},
    "complex":  {"max_tokens": 32768, "reasoning_effort": "high"},
}
# 空正文兜底重试的预算封顶（2026-09-29 任务 3）：翻倍超过此值只可能触发
# API 400 被钳回 8192（重试反而更小），必须配合 reasoning_effort 降 low
# 才能把预算真正留给正文——见 skill_loader.execute_skill 重试策略
EXEC_BUDGET_CAP = 65536

# 技能产物落盘目录（2026-09-29）：任务产出的 HTML/代码等工件保存为真实
# 文件（而非裸代码文本），目录 = 桌面 Skill Agent/nexus_outputs/{task_id}/；
# NEXUS_OUTPUTS_DIR 环境变量供测试隔离覆盖
OUTPUTS_DIR = (os.environ.get("NEXUS_OUTPUTS_DIR")
               or os.path.join(os.path.dirname(os.path.dirname(
                   os.path.dirname(os.path.abspath(__file__)))),
                   "nexus_outputs"))

# 规划阶段预算下限：Planner 必须把复杂需求完整拆解清楚（>= 8192）
PLAN_MAX_TOKENS = 8192
# 规划思考档位（2026-09-29 性能专项）：规划是从有限技能清单中挑选并输出
# 结构化 JSON 的任务，默认档位思考过重（glm-5.3 系列默认 max，规划延迟
# 的最大头）。降到 low 后拆解仍受降级矩阵兜底（幻觉→检索 Top-1→直答），
# 不支持该参数的模型由 llm_client 自动降级，行为透明。
PLAN_REASONING_EFFORT = "low"

# ============ 两阶段规划（2026-09-29 架构重构：分解 -> 检索 -> 绑定 -> 校验） ============
# 旧模式把「拆分子任务 + 选技能 + 编排依赖」压进一次 GLM 调用，职责过载导致
# 偷懒合并（多交付物需求只输出一个技能）。两阶段拆开后各自职责单一：
# - 阶段一「任务分解」：只拆子任务并标注交付物形态，禁止选技能——这是拆分
#   质量的地基，用高思考档（glm-5.3 仅 low/high/max，medium 自动映射 high）；
# - 阶段二「技能绑定」：拿着子任务级检索候选做选择题式绑定，低思考档提速。
PLAN_SUBTASK_TOP_K = 4                 # 每个子任务检索的候选技能数（余弦 Top-K）
DECOMPOSE_REASONING_EFFORT = "high"    # 分解阶段：高思考档保拆分质量
MATCH_REASONING_EFFORT = "low"         # 绑定阶段：候选内选择题，低档提速

# ============ 服务常量 ============
BACKEND_HOST = "127.0.0.1"
BACKEND_PORT = 8000

# 跨域白名单：只允许本地 Streamlit 前端访问
CORS_ORIGINS = [
    "http://localhost:8501",
    "http://127.0.0.1:8501",
]


def ensure_data_dirs():
    """确保六个数据目录存在（幂等；main 启动时调用一次）。"""
    for p in (SKILLS_DIR, TASKS_DIR, CHROMA_PATH, TMP_ROOT, CACHE_DIR,
              UPLOADS_DIR):
        os.makedirs(p, exist_ok=True)
    return PROJECT_ROOT
