# Nexus · Skill Agent 工作台

Nexus 是一个以本地技能网络（Skill Net）为核心的 Skill Agent 工作台：用户输入需求后，系统依次完成提示词增强、自主规划、子任务级技能检索与绑定、按计划执行，最终汇总回答或产出文件。

仓库采用前后端分离架构，包含两个本地运行的部分：

| 模块 | 目录 | 技术 | 作用 |
| --- | --- | --- | --- |
| 前端 | `frontend/` | Streamlit（v1.1） | 纯展示与交互层：对话、Skill Net 可视化、设置；所有业务都经 HTTP 请求后端 |
| 后端 | `backend/` | FastAPI（v1.0.0） | 业务核心：规划（Planner）、技能执行、向量检索、文档生成、任务隔离 |

前端默认连接 `http://127.0.0.1:8000` 的后端服务；智谱 API Key 只在浏览器会话内存中保存，通过请求头 `X-Zhipu-Key` 逐次传给后端，前后端均不落盘。

---

## 目录

- [功能特性](#功能特性)
- [系统架构](#系统架构)
- [目录结构](#目录结构)
- [快速开始](#快速开始)
- [使用流程](#使用流程)
- [配置说明](#配置说明)
- [数据目录与运行产物](#数据目录与运行产物)
- [后端设计要点](#后端设计要点)
- [前端设计要点](#前端设计要点)
- [后端接口](#后端接口)
- [参与前端开发](#参与前端开发)
- [技术栈](#技术栈)
- [说明与限制](#说明与限制)

---

## 功能特性

- **对话工作台**
  - 多任务管理：新建任务、切换任务、重命名、删除（二次确认弹窗）；聊天历史由后端持久化
  - 附件上传：支持 PDF、Word、Excel、PPT、TXT、Markdown、CSV，单文件上限 50MB，单次最多 3 个
  - 底部悬浮输入 dock（多行输入、草稿保留）、执行锁、一键终止执行、断连与失败可续跑
- **提示词增强**
  - 发送需求后自动生成增强提示词，可编辑后确认再进入规划链路；已上传的附件会注入增强上下文
- **Skill Net 自主规划调度**
  - 两阶段规划：先拆分子任务（不选技能），再按子任务检索候选并绑定技能，最后做确定性校验兜底
  - 任务流转面板：逐步展示每个子任务的状态（待执行 / 执行中 / 已完成 / 失败 / 已跳过）与耗时
  - 波调度执行：无依赖的步骤（同一波）并发执行、有依赖的步骤（跨波）严格接替，单波并发上限 3
  - 失败即停：失败步骤支持「重试当前步骤」或「跳过当前步骤」续跑；未完成任务发送恢复指令即可从断点继续
  - 流式打字机输出、结果指纹缓存（相同需求 + 技能组合直接返回上次结果）、任务级终止
- **技能库与技能自生长**
  - 本地技能以 `skills/` 目录维护（每个技能一个目录：`SKILL.md` + 可选 `resources.zip`）
  - 技能懒加载：执行时才解压 `resources.zip` 到会话临时目录，用完即删（含 Zip Slip 防护）
  - 扫描本地技能并重建向量索引（智谱 embedding-3，2048 维，Chroma 持久化）
  - 没有匹配技能时，可邀请模型生成技能草稿（SKILL.md 结构），确认后才写入技能库并重建索引
  - 支持在 3D 星空中手动挑选若干技能，由模型把所选技能分配给当前任务的子任务
- **Skill Net 3D 可视化**
  - 深空星云背景 + 发光星球节点（按分类着色）+ 力导向布局，支持拖拽旋转与滚轮缩放
  - 执行编排动画：无关节点淡出聚焦 → 路径节点飞入线性流水线 → 连线点亮 → 光点按步骤流转 → 完成触发扩散波纹
  - 三层降级：3D（Three.js）→ ECharts 2D 力导向 → 纯 CSS 流水线，20 秒看门狗兜底
- **多形态产出**
  - 技能产物落盘为真实文件（`nexus_outputs/`），可自动运行生成的 Python 脚本产出图片/图表等文件（120s 超时受控沙箱）
  - Markdown 正文可确定性转换为 Word / Excel / PPT 真实文件
  - 文档生成：意图识别 → 逐节流式生成 → 按指令修订（`nexus_docs/`）
- **安全与会话内配置**
  - 智谱 API Key 仅存于浏览器会话内存（`session_state`），请求头透传，后端不落盘、不写日志
  - CORS 仅放行本地 Streamlit 前端；`task_id` 白名单校验防路径穿越

---

## 系统架构

```text
浏览器（Streamlit 前端 · :8501）
   │  HTTP/JSON  ·  统一前缀 /api  ·  请求头 X-Zhipu-Key
   ▼
FastAPI 后端（uvicorn · :8000）
   ├─ api/       路由层（HTTP 语义只存在于这一层）
   ├─ core/      业务核心（规划 / 技能执行 / 向量检索 / 文档生成 / 缓存 / 终止）
   ├─ models/    Pydantic 请求与响应契约
   └─ 外部依赖：智谱 GLM + embedding-3 · Chroma 本地持久化 · 本地 skills/ 技能库
```

- 前端 `frontend/app.py` 不导入 `chromadb` / `openai`，不直接读写 `skills/`、`tasks/`、`chroma_db/`。
- 后端 `core/` 不导入 `fastapi`，可脱离 HTTP 独立测试；`api/` 只负责参数校验、鉴权头提取与响应。
- 所有数据目录（`skills/`、`tasks/`、`chroma_db/`、`tmp/`、`cache/`）均锚定项目根，与启动时的工作目录无关。

---

## 目录结构

```text
Nexus/
├── README.md
├── .gitattributes                # 统一换行符：仓库内按 LF 存储
├── .gitignore                    # 忽略 Python 缓存与后端运行时数据目录
├── AGENTS.md                     # 仓库级 Agent 入口（指向前端背景书与红线）
├── frontend/                     # ───────── 前端（Streamlit，纯展示与交互层）─────────
│   ├── app.py                    # 主程序：状态初始化、执行链路、消息渲染、三大视图分发
│   ├── config.py                 # 前端配置常量：后端地址、模型清单、上传限制、调度阈值
│   ├── utils.py                  # 后端 API 封装（前端唯一的服务器通信出口，含 NDJSON 流解析）
│   ├── requirements.txt          # 前端依赖：streamlit / requests
│   ├── .gitignore
│   ├── AGENTS.md                 # ★ 前端背景书与改造须知（可动/不可动边界、踩坑清单、PR 规范）
│   └── components/               # UI 组件层（纯展示；业务逻辑在 app.py 与后端）
│       ├── __init__.py
│       ├── styles.py             # 水彩绿主题全局 CSS（侧边栏、卡片、输入 dock、状态条等）
│       ├── cards.py              # 卡片 HTML 渲染（增强词卡 / 技能卡 / 结果卡 / 草稿卡 / 流转面板）
│       ├── sidebar.py            # 侧边栏（全局导航、任务列表、删除/重命名弹窗）
│       ├── skill_net_3d.py       # Skill Net 3D 可视化封装（iframe 组件、数据载荷与事件桥）
│       └── snet_comp/
│           └── index.html        # 3D 星空与流水线编排渲染页面（Three.js + 3d-force-graph）
└── backend/                      # ───────── 后端（FastAPI 业务核心）─────────
    ├── __init__.py
    ├── main.py                   # FastAPI 入口：CORS、lifespan 建目录、挂载 /api 路由
    ├── config.py                 # 配置中心：数据根/目录、模型、阈值、并发、Token 预算、CORS
    ├── requirements.txt          # 后端依赖：fastapi / uvicorn / pydantic / chromadb / openai …
    ├── .gitignore
    ├── api/                      # 路由层（HTTP 语义只存在于本层）
    │   ├── router.py             # 路由汇总（统一前缀 /api）
    │   ├── deps.py               # 共享依赖：X-Zhipu-Key 请求头提取与校验
    │   ├── chat.py               # 对话链路：enhance / upload / search / plan / execute / direct /
    │   │                         #   recommend / verify_key / 任务管理 / pending / abort
    │   ├── skill.py              # 技能链路：scan / skills / generate_skill_draft / save_skill
    │   └── docs.py               # 文档链路：doc/preview / doc/generate / doc/revise / doc/list
    ├── core/                     # 核心业务逻辑层（无 HTTP / 框架依赖，可独立测试）
    │   ├── llm_client.py         # 智谱 GLM 调用封装（增强 / 推荐 / 直答 / 探活 / 流式）
    │   ├── embedding.py          # 智谱 embedding-3 向量化封装（维度校验 2048 + 进程内缓存）
    │   ├── vector_store.py       # Chroma 操作：skill_definitions 全局索引 + 任务记忆存档/检索
    │   ├── skill_loader.py       # skills/ 全生命周期：扫描 / 解压 / 执行 / 清理 / 流水线 / 草稿入库
    │   ├── planner.py            # Planner：两阶段规划（分解 → 子任务检索 → 绑定 → 确定性校验）
    │   ├── runner.py             # 受控脚本运行层：运行生成的 Python 脚本并扫描新产物（120s 超时）
    │   ├── cache_store.py        # 执行结果指纹缓存（question + steps + model + 技能库指纹）
    │   ├── abort_registry.py     # 任务级终止标志（内存态）
    │   ├── file_extract.py       # 上传附件文本预提取（pdf/docx/xlsx/pptx/txt/md/csv）
    │   ├── file_export.py        # Markdown → docx / xlsx / pptx 确定性导出（零 LLM）
    │   ├── docgen.py             # 自主文档生成引擎（意图识别 / 逐节生成 / 修订 / 落盘）
    │   └── task_manager.py       # 任务隔离：任务索引与聊天历史持久化、任务专属向量集合
    └── models/
        ├── __init__.py
        └── schemas.py            # Pydantic 数据模型（API 请求 / 响应统一契约）
```

---

## 快速开始

### 前置条件

1. Python 3.10+（建议单独准备虚拟环境）
2. 可用的智谱 API Key（GLM 对话模型与 embedding-3 共用同一个 Key）
3. 浏览器可访问外网（调用智谱 API；3D 视图的渲染库从 CDN 逐源降级加载）

### 安装依赖

在仓库根目录执行：

```bash
pip install -r backend/requirements.txt
pip install -r frontend/requirements.txt
```

> 可选依赖：`pypdf`、`pdfplumber`、`python-docx`、`openpyxl`、`python-pptx`。缺失时不影响主链路启动，仅对应的附件文本提取 / Office 文件导出能力自动降级。

### 启动后端（终端 1）

在**仓库根目录**执行（`backend` 作为顶层包导入）：

```bash
uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

- 启动时会自动在仓库根创建 `skills/`、`tasks/`、`chroma_db/`、`tmp/`、`tmp/uploads/`、`cache/` 等数据目录；
- 健康检查：浏览器访问 `http://127.0.0.1:8000/` 可看到服务名、版本与端点清单；接口文档：`http://127.0.0.1:8000/docs`。

### 启动前端（终端 2）

在仓库根目录执行：

```bash
streamlit run frontend/app.py
```

默认在浏览器打开 `http://localhost:8501`。如需指向其他后端地址，可用环境变量覆盖：

```bash
# Windows PowerShell
$env:NEXUS_BACKEND_URL = "http://127.0.0.1:8001"
streamlit run frontend/app.py

# macOS / Linux
NEXUS_BACKEND_URL=http://127.0.0.1:8001 streamlit run frontend/app.py
```

> `frontend/app.py` 启动时会把仓库根目录加入 `sys.path`，因此请从仓库根目录以 `streamlit run frontend/app.py` 方式启动。

### 准备技能库

本仓库**不包含**本地技能库 `skills/`。每个技能是 `skills/` 下的一个目录，至少包含一份带 frontmatter 的 `SKILL.md`，可选附带 `resources.zip`（执行时懒加载解压）。准备方式：

- 自行放入已有的技能目录到仓库根 `skills/`；
- 或启动前端后，在对话中触发「创建技能」流程，由模型生成草稿、确认后自动入库。

### 首次使用

1. 打开左侧 **⚙️ 设置**，填入智谱 API Key，选择默认模型，点击「保存设置」；
2. 点击「测试连接」确认 Key 与模型可用；
3. 返回 **💬 对话**，点击左栏「🔄 扫描本地技能」建立向量索引；
4. 在底部输入框描述需求并发送，按引导确认增强提示词，等待 Skill Net 规划并执行。

---

## 使用流程

```text
输入需求（可附附件）
   └─ 上传附件 → 提示词增强 → 用户确认增强提示词
         └─ /api/plan 两阶段规划（分解子任务 → 子任务级检索 → 绑定技能 → 确定性校验）
               └─ Skill Net 挑选动画 → /api/execute 流式执行（波调度）
                     └─ 逐步刷新流转面板 → 汇总为最终回答 / 产出产物文件
```

- 执行中任一步骤失败：面板出现「🔄 重试当前步骤」/「⏭️ 跳过当前步骤」按钮，可继续完成剩余步骤。
- 未完成的任务：在对话框发送「继续执行未完成的任务」即可恢复，从最早未完成的步骤续跑。
- 没有匹配技能时：系统会询问是否创建一个专属技能，生成草稿经确认后写入技能库并自动重建索引。

---

## 配置说明

### 后端配置（`backend/config.py`）

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `PROJECT_ROOT` | `backend/` 的上一级 | 数据根（可用 `NEXUS_DATA_ROOT` 覆盖，仅测试隔离用） |
| `SKILLS_DIR` | `<数据根>/skills` | 技能库目录（可用 `NEXUS_SKILLS_DIR` 覆盖） |
| `TASKS_DIR` | `<数据根>/tasks` | 任务索引与聊天历史（JSON） |
| `CHROMA_PATH` | `<数据根>/chroma_db` | Chroma 本地持久化目录 |
| `TMP_ROOT` / `UPLOADS_DIR` | `<数据根>/tmp`、`tmp/uploads` | 临时目录与任务级附件目录 |
| `CACHE_DIR` | `<数据根>/cache` | 执行结果指纹缓存 |
| `OUTPUTS_DIR` | 项目根同级的 `nexus_outputs/` | 技能产物落盘目录（`NEXUS_OUTPUTS_DIR` 覆盖） |
| `DOCS_OUTPUT_DIR` | 项目根同级的 `nexus_docs/` | 生成文档落盘目录（`NEXUS_DOCS_DIR` 覆盖） |
| `UPLOAD_ALLOWED_EXTS` | `pdf / xlsx / pptx / docx / txt / md / csv` | 允许上传的附件扩展名 |
| `UPLOAD_MAX_SIZE` / `UPLOAD_MAX_COUNT` | `50MB` / `3` | 单文件上限 / 单次最多文件数 |
| `UPLOAD_STALE_HOURS` | `24` | 超过 24h 的残留上传目录兜底清理 |
| `ZHIPU_BASE_URL` | `https://open.bigmodel.cn/api/paas/v4/` | 智谱 OpenAI 兼容端点 |
| `EMBEDDING_MODEL` / `EMBEDDING_DIM` | `embedding-3` / `2048` | 嵌入模型与维度（固定，不随 GLM 模型变化） |
| `AVAILABLE_GLM_MODELS` | `glm-4.5-flash` 等 6 个 | 可选 GLM 模型清单（与前端同步维护） |
| `DEFAULT_GLM_MODEL` | `glm-5.3-flash` | 默认模型 |
| `AUTO_EXECUTE_THRESHOLD` | `0.5` | Top-1 相似度 ≥ 0.5 自动执行 |
| `MANUAL_CONFIRM_THRESHOLD` | `0.3` | 0.3 ~ 0.5 人工确认；< 0.3 通用模型直答 |
| `RELEVANCE_THRESHOLD` | `0.5` | 相关性门槛（低于则在结果中标记 `below_threshold`） |
| `MAX_PARALLEL_STEPS` | `3` | 波调度单波并发上限 |
| `COMPLEXITY_PARAMS` | 四档预算 | 按复杂度分派 `max_tokens` / `reasoning_effort`：`brevity` 4096、`simple` 8192、`rich` 16384（均 low）、`complex` 32768（high） |
| `EXEC_BUDGET_CAP` | `65536` | 空正文兜底重试的预算封顶 |
| `PLAN_MAX_TOKENS` / `PLAN_REASONING_EFFORT` | `8192` / `low` | 规划预算与思考档 |
| `PLAN_SUBTASK_TOP_K` | `4` | 每个子任务检索的候选技能数 |
| `DECOMPOSE_REASONING_EFFORT` / `MATCH_REASONING_EFFORT` | `high` / `low` | 分解阶段高思考保质量；绑定阶段低档提速 |
| `BACKEND_HOST` / `BACKEND_PORT` | `127.0.0.1` / `8000` | 后端监听地址 |
| `CORS_ORIGINS` | `http://localhost:8501`、`http://127.0.0.1:8501` | 仅放行本地 Streamlit 前端 |

### 前端配置（`frontend/config.py`）

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `BACKEND_BASE_URL` | `http://127.0.0.1:8000` | 后端地址，可用环境变量 `NEXUS_BACKEND_URL` 覆盖 |
| `API_PREFIX` | `/api` | 所有业务端点的统一前缀 |
| `AUTO_EXECUTE_THRESHOLD` / `MANUAL_CONFIRM_THRESHOLD` | `0.5` / `0.3` | 与后端对齐保留的常量；当前链路按 `/api/plan` 返回的 `mode` 分流，`app.py` 未直接引用 |
| `AVAILABLE_GLM_MODELS` / `DEFAULT_GLM_MODEL` | 同上 | 设置页模型下拉清单 |
| `UPLOAD_ALLOWED_EXTS` / `UPLOAD_MAX_SIZE` / `UPLOAD_MAX_COUNT` | 同上 | 上传校验规则（与后端一致） |

### 环境变量

| 变量 | 生效方 | 用途 |
| --- | --- | --- |
| `NEXUS_DATA_ROOT` | 后端 | 覆盖数据根（测试隔离用） |
| `NEXUS_SKILLS_DIR` | 后端 | 覆盖技能库目录 |
| `NEXUS_OUTPUTS_DIR` / `NEXUS_DOCS_DIR` | 后端 | 覆盖产物 / 文档输出目录 |
| `NEXUS_BACKEND_URL` | 前端 | 覆盖后端地址（多实例 / 冒烟测试） |

---

## 数据目录与运行产物

| 路径（相对仓库根，除非注明） | 产生方 | 说明 |
| --- | --- | --- |
| `skills/` | 用户自行准备 | 本地技能库（每技能一个目录：`SKILL.md` + 可选 `resources.zip`），**不在仓库内** |
| `tasks/tasks_index.json` | 后端 | 任务元数据（task_id / 名称 / 创建时间） |
| `tasks/task_{task_id}.json` | 后端 | 任务聊天历史（消息结构由前端定义，后端原样存取） |
| `chroma_db/` | 后端 | Chroma 持久化：`skill_definitions`（全局技能索引）与 `task_{task_id}_queries`（任务记忆） |
| `tmp/session_{timestamp}/` | 后端 | 技能资源懒加载解压目录，执行结束即删 |
| `tmp/uploads/{task_id}/` | 后端 | 任务级上传附件及 `.extract.txt` 文本摘录；任务成功后删除，失败 / 终止保留供续跑，超 24h 兜底清理 |
| `cache/` | 后端 | 执行结果指纹缓存（JSON） |
| 项目根同级的 `nexus_outputs/{task_id}/` | 后端 | 技能产物真实文件（代码 / 报告 / 图片 / 文档等） |
| 项目根同级的 `nexus_docs/` | 后端 | 文档生成引擎输出的 Markdown / Word 与修订元数据 |

`.gitignore` 已忽略 `tasks/`、`chroma_db/`、`tmp/`、`cache/` 等运行时目录与 `__pycache__/`；`skills/` 未被忽略，如需将技能库纳入版本管理可自行提交。

---

## 后端设计要点

- **分层与边界**：`api/` 只处理 HTTP 语义（状态码、Header、流式响应）；`core/` 不导入 `fastapi`，可独立测试；`models/schemas.py` 是前后端请求/响应的唯一契约；`config.py` 统一锚定全部数据目录。
- **两阶段规划 + 确定性校验**：阶段一由 GLM 只做任务分解（标注交付物形态，禁止选技能）；阶段二对每个子任务独立做 embedding-3 检索（子任务 ↔ 技能的粒度）；阶段三在检索候选内做绑定与依赖编排；阶段四用代码硬保证交付物形态与技能类别一致、绑定失败时按形态确定性映射，分解失败回退单阶段规划再沿 `single_fallback` / `direct` 降级。单次计划最多 5 步。
- **波调度执行**：同波（互不依赖）步骤线程池并发、跨波（依赖链）严格接替，`MAX_PARALLEL_STEPS = 3`；事件汇总为 NDJSON 流（`start` → `plan` → `progress` / `delta` / `skill_result` → `done`）。
- **断点续跑与终止**：`/api/plan` 是计划存档的唯一发生点；执行时携带 `steps`、`start_index`、`done_context`，重试 / 跳过 / 恢复都沿用原计划编号续跑。`/api/tasks/{id}/abort` 设置内存终止标志，流水线在下一步骤开始前中断，已完成产出保留。
- **动态 Token 预算**：Planner 为每个步骤标注复杂度，按 `brevity` / `simple` / `rich` / `complex` 四档分派 `max_tokens` 与 `reasoning_effort`；对不支持 `reasoning_effort` 的模型由 `llm_client` 自动降级。
- **执行结果指纹缓存**：`question` + 步骤的 `(skill_id, depends_on)` 序列 + `model` + 技能库版本指纹共同决定缓存键；任何技能新增/升级/删除都会使旧缓存自动失效。
- **技能懒加载生命周期**：常驻磁盘的只有 `SKILL.md` 与 `resources.zip`；执行时解压到 `tmp/session_{timestamp}/{skill_id}/`（含 Zip Slip 防护），`finally` 中强制清理，报错也会清理。
- **受控脚本执行**：`runner.py` 用后端同款解释器运行生成的 Python 脚本，工作目录固定为任务产物目录，120 秒超时强杀，并对运行前后的产物目录做快照 diff 以识别新生成的文件；非 Python 脚本跳过并注明。
- **附件预提取与产物导出**：上传落盘时按扩展名把附件提取为 `.extract.txt`（PDF 用 pypdf 主提取、pdfplumber 兜底），执行时注入 Prompt；`file_export.py` 将 Markdown 确定性转换为 docx / xlsx / pptx（零 LLM），转换失败不阻断主链路。
- **任务隔离**：每个任务的聊天历史（`tasks/task_{id}.json`）与向量记忆（Chroma 集合 `task_{id}_queries`）独立；删除任务只清理该任务的记录与专属集合，绝不动 `skills/` 与全局 `skill_definitions` 索引。
- **安全基线**：API Key 仅通过请求头 `X-Zhipu-Key` 按次传入（缺失返回 401），不写盘、不写日志、不随响应返回；CORS 白名单仅本地前端；`task_id` 做白名单正则校验防路径穿越。

---

## 前端设计要点

- **严格的前后端分离**：`frontend/app.py` 不接触 `chromadb` / `openai`，所有业务状态变化都经 `utils.py` 发往 FastAPI 后端。
- **NDJSON 事件流**：`/api/execute` 与 `/api/doc/generate` 每行一个 JSON 事件，前端逐行解析并增量渲染（`progress` → `delta` → `skill_result` → `done`），实现打字机效果与面板实时刷新。
- **消息类型状态机**：聊天记录以 `type` 区分——`text` / `system` / `final` / `enhance` / `recommend` / `skill_net` / `skill_offer` / `skill_draft` / `skill_result` / `docgen`，每种类型有各自的渲染与状态字段。
- **执行锁**：执行期间 `is_executing=True`，输入区、发送按钮与导航全部禁用；终止按钮通过独立 iframe 直接调用 `/api/tasks/{id}/abort`，绕开 Streamlit 同步执行期间事件无法处理的限制。
- **3D 可视化稳定性**：iframe 内不放置同步 `<script src>`，采用逐源降级的异步加载器；20 秒看门狗 + 3D → ECharts 2D → 纯 CSS 流水线三层降级；动画进度保存在 `window.parent`，重跑后可断点续播。
- **卡片渲染与逻辑分离**：`components/` 只负责把数据拼成 HTML，不包含业务判断与网络请求。

---

## 后端接口

统一前缀 `/api`；需要鉴权的端点通过请求头 `X-Zhipu-Key` 传递 API Key（缺失返回 401）。另提供 `GET /` 健康检查与能力清单。

### 任务管理

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/tasks` | 任务列表 |
| POST | `/api/tasks` | 新建任务 |
| PUT | `/api/tasks/{task_id}` | 重命名任务（只改元数据 name） |
| GET | `/api/tasks/{task_id}/history` | 读取任务聊天历史 |
| POST | `/api/tasks/{task_id}/history` | 保存任务聊天历史 |
| GET | `/api/tasks/{task_id}/pending` | 查询最近一个未完成的 Skill Net 计划（恢复续跑） |
| POST | `/api/tasks/{task_id}/abort` | 终止当前执行 |
| DELETE | `/api/tasks/{task_id}` | 删除任务（清理该任务向量集合与聊天记录，不影响 `skills/`） |

### 技能库

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/skills` | 获取本地技能列表与索引数量 |
| POST | `/api/scan` | 扫描 `skills/` 并全量重建 `skill_definitions` 索引 |
| POST | `/api/generate_skill_draft` | 生成新技能的 SKILL.md 草稿（仅返回，不落盘） |
| POST | `/api/save_skill` | 确认保存技能草稿并自动重建索引 |

### 对话与规划

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/verify_key` | 校验 API Key 与所选模型（前端「测试连接」） |
| POST | `/api/enhance` | 生成增强提示词（可携带已上传文件路径） |
| POST | `/api/upload` | multipart 上传附件，落盘至 `tmp/uploads/{task_id}/` 并预提取文本 |
| POST | `/api/search` | 检索 Top-K 技能（兼容端点，响应携带 score 与 below_threshold） |
| POST | `/api/plan` | 同步规划：返回执行计划（`mode` / `steps` / `note` / `answer` / `archived`） |
| POST | `/api/execute` | 流式执行（NDJSON：`start` → `plan` → `progress` / `delta` / `skill_result` → `done`） |
| POST | `/api/direct` | 通用模型直接回答 |
| POST | `/api/recommend` | 技能推荐卡片（遗留流程） |

### 文档生成（兼容保留）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/doc/preview` | 文档意图识别（关键词匹配，零 LLM） |
| POST | `/api/doc/generate` | 逐节流式生成文档（NDJSON：`start` → `stage*` → `section*` → `done`） |
| POST | `/api/doc/revise` | 按指令修订文档（原地覆盖并记录修订历史） |
| GET | `/api/doc/list` | 最近生成的文档列表 |

---

## 参与前端开发

前端由队友通过「分支 + PR」迭代。接手前请先阅读 [`frontend/AGENTS.md`](frontend/AGENTS.md)，其中包含：

- 前端背景书：运行方式、文件地图、三大视图、一次需求的完整链路（发送 → 增强 → 规划 → 挑选动画 → 流式执行 → 失败续跑 → 恢复）、消息类型与 `session_state` 键表、`utils.py` 与后端接口对照；
- 改造须知：绿区（可放心改）/ 黄区（先读代码并自测）/ 红区（禁止或需确认）、Streamlit 平台硬规则、3D 组件约定与历史踩坑清单；
- Git 工作流：分支命名、提交规范、PR 描述模板与提交前冒烟清单。

仓库级入口见 [`AGENTS.md`](AGENTS.md)（供各类 AI 编码智能体自动读取）。

---

## 技术栈

- **语言**：Python 3.10+
- **前端**：Streamlit ≥ 1.41、requests ≥ 2.31（禁用环境代理，保证本地直连）
- **后端**：FastAPI ≥ 0.115、uvicorn[standard] ≥ 0.30、Pydantic ≥ 2.7、chromadb ≥ 1.0、openai ≥ 1.50（智谱 OpenAI 兼容协议）、PyYAML ≥ 6.0、python-multipart（附件上传）、httpx ≥ 0.27（自动化测试用）
- **可选依赖**：pypdf、pdfplumber、python-docx、openpyxl、python-pptx
- **模型与向量**：智谱 GLM 对话模型、embedding-3（2048 维）
- **可视化**：Three.js 0.160.0、3d-force-graph 1.73.5、tween.js 18.6.4，降级方案使用 ECharts
- **样式**：自研水彩绿主题 CSS（侧边栏浅灰绿 `#EAF2EC`、主区近白 `#FBFCFB`、主色灰绿 `#3E7C5B`）

---

## 说明与限制

- 仓库包含前端（`frontend/`）与后端（`backend/`），**不包含**本地技能库 `skills/` 与运行数据，首次使用需自行准备技能目录或通过技能自生长流程创建。
- 后端只运行在单机单进程场景：终止标志、结果缓存与客户端复用均为进程内存态，不支持多 worker 共享。
- 智谱 API Key 仅保存在浏览器会话内存中，刷新页面后需重新填写；Key 不会写入磁盘或日志。
- 首次打开 Skill Net 视图需要联网加载 3D 渲染库；网络不可用时自动降级为 ECharts 2D 或纯 CSS 流水线。
- 产物目录（`nexus_outputs/`、`nexus_docs/`）默认位于项目根的同级目录，请自行管理清理；`tmp/uploads/` 中失败任务的残留附件超过 24 小时后会被兜底清理。
- 附件文本提取与 Office 导出依赖可选库（pypdf、pdfplumber、python-docx、openpyxl、python-pptx），未安装时对应能力静默降级，不影响其余链路。
- 界面中的任务状态图标（🟢 进行中 / ⚪ 已完成）为会话内存标记，仅作视觉提示，刷新后回落为 ⚪，不影响数据。
