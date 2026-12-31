# Nexus · Skill Agent 工作台

Nexus 是一个以本地技能网络（Skill Net）为核心的 Skill Agent 工作台：用户输入需求后，系统依次完成提示词增强、自主规划、子任务级技能检索与绑定、按计划执行，最终汇总回答或产出文件。

本仓库当前包含 Nexus 的**前端**（`frontend/`），基于 Streamlit 构建，定位为纯展示与交互层：不含 `chromadb`、`openai` 等重依赖，不直接读写技能库与任务数据，所有业务都通过 HTTP 请求后端 FastAPI 服务（默认 `http://127.0.0.1:8000`）。

- 当前版本：**v1.1**
- 运行形态：前端（Streamlit，本仓库）+ 后端（FastAPI，独立部署）

---

## 目录

- [功能特性](#功能特性)
- [界面与视图](#界面与视图)
- [目录结构](#目录结构)
- [快速开始](#快速开始)
- [使用流程](#使用流程)
- [配置说明](#配置说明)
- [后端接口](#后端接口)
- [架构与设计要点](#架构与设计要点)
- [技术栈](#技术栈)
- [说明与限制](#说明与限制)

---

## 功能特性

- **对话工作台**
  - 多任务管理：新建任务、切换任务、重命名、删除（二次确认弹窗）
  - 聊天历史由后端持久化，切换任务自动加载；任务之间互不干扰
  - 附件上传：支持 PDF、Word、Excel、PPT、TXT、Markdown、CSV，单文件上限 50MB，单次最多 3 个
  - 底部悬浮输入 dock（多行输入、草稿保留）、执行锁（执行期间输入区禁用）、一键终止执行
- **提示词增强**
  - 发送需求后自动生成增强提示词，可编辑后确认再进入规划链路
- **Skill Net 自主规划调度**
  - 计划先行：`/api/plan` 同步产出执行计划，`/api/execute` 按计划流式执行
  - 任务流转面板：逐步展示每个子任务的状态（待执行 / 执行中 / 已完成 / 失败 / 已跳过）与耗时
  - 失败即停：失败步骤支持「重试当前步骤」或「跳过当前步骤」续跑，已完成步骤产出作为后续步骤的上下文
  - 流式打字机输出、缓存命中提示、恢复意图识别（发送「继续执行未完成的任务」即可续跑）
- **技能库与技能自生长**
  - 技能列表查看、扫描本地技能并重建向量索引
  - 当没有匹配到合适技能时，可邀请模型生成技能草稿（SKILL.md 结构），预览、编辑、确认后才写入技能库并重建索引
  - 支持在 3D 星空中手动挑选若干技能，由模型把所选技能分配给当前任务的子任务
- **Skill Net 3D 可视化**
  - 深空星云背景 + 发光星球节点（按分类着色）+ 力导向布局，支持拖拽旋转与滚轮缩放
  - 执行编排动画：无关节点淡出聚焦 → 路径节点飞入线性流水线 → 连线点亮 → 光点按步骤流转 → 完成触发扩散波纹
  - 三层降级：3D（Three.js）→ ECharts 2D 力导向 → 纯 CSS 流水线，保证任何环境都能出画面
- **文档生成（兼容保留）**
  - 文档意图识别、逐节流式生成 Markdown / Word、按自然语言指令修订
  - 新流程中「生成文件」类需求已作为普通子任务走统一规划，由技能执行并落盘为真实文件
- **会话内安全配置**
  - 智谱 API Key 与模型选择仅保存在当前浏览器会话内存（`session_state`），不落盘，经请求头 `X-Zhipu-Key` 透传给后端

---

## 界面与视图

左侧边栏固定为四个区块：应用标识 / 全局导航 / 任务列表 / 底部工具（扫描本地技能、删除当前任务、API Key 状态）。

主区包含三个视图：

| 视图 | 说明 |
| --- | --- |
| 💬 对话（chat） | 核心工作台：聊天历史、增强提示词确认、Skill Net 流转面板、最终回答与产物文件、底部输入 dock |
| 🌐 Skill Net（skill_net） | 技能空间：3D 技能网络浏览、执行编排动画、手动挑选技能 |
| ⚙️ 设置（settings） | 填写智谱 API Key、选择默认 GLM 模型、测试连接、使用说明 |

---

## 目录结构

```text
frontend/
├── app.py                     # 主程序：状态初始化、执行链路、消息渲染、三大视图分发
├── config.py                  # 前端配置常量：后端地址、模型清单、上传限制、调度阈值
├── utils.py                   # 后端 API 封装（前端唯一的服务器通信出口，含 NDJSON 流解析）
├── requirements.txt           # 依赖清单：streamlit / requests
└── components/                # UI 组件层（纯展示；业务逻辑在 app.py 与后端）
    ├── __init__.py
    ├── styles.py              # 水彩绿主题全局 CSS（侧边栏、卡片、输入 dock、状态条等）
    ├── cards.py               # 卡片 HTML 渲染（增强词卡 / 技能卡 / 结果卡 / 草稿卡 / 流转面板）
    ├── sidebar.py             # 侧边栏（全局导航、任务列表、删除/重命名弹窗）
    ├── skill_net_3d.py        # Skill Net 3D 可视化封装（iframe 组件、数据载荷与事件桥）
    └── snet_comp/
        └── index.html         # 3D 星空与流水线编排渲染页面（Three.js + 3d-force-graph）
```

---

## 快速开始

### 前置条件

1. Python 3.10+
2. 已启动 Nexus 后端服务（FastAPI / uvicorn，默认监听 `http://127.0.0.1:8000`）
3. 可用的智谱 API Key（GLM 对话模型与 embedding 共用同一个 Key）
4. 浏览器可访问外网（3D 视图的渲染库从 CDN 逐源降级加载，离线时自动降级为 2D 流水线）

### 安装与启动

在仓库根目录执行：

```bash
pip install -r frontend/requirements.txt
streamlit run frontend/app.py
```

默认在浏览器打开 `http://localhost:8501`。如需指向其他后端地址，可通过环境变量覆盖：

```bash
# Windows PowerShell
$env:NEXUS_BACKEND_URL = "http://127.0.0.1:8001"
streamlit run frontend/app.py

# macOS / Linux
NEXUS_BACKEND_URL=http://127.0.0.1:8001 streamlit run frontend/app.py
```

> `app.py` 启动时会把仓库根目录加入 `sys.path`，因此请从仓库根目录以 `streamlit run frontend/app.py` 方式启动。

### 首次使用

1. 打开左侧 **⚙️ 设置**，填入智谱 API Key，选择默认模型，点击「保存设置」；
2. 点击「测试连接」确认 Key 与模型可用；
3. 返回 **💬 对话**，如需建立技能索引可点击左栏「🔄 扫描本地技能」；
4. 在底部输入框描述需求并发送，按引导确认增强提示词，等待 Skill Net 规划并执行。

---

## 使用流程

```text
输入需求（可附附件）
   └─ 上传附件 → 提示词增强 → 用户确认增强提示词
         └─ /api/plan 自主规划（分解子任务 → 检索并绑定本地技能）
               └─ Skill Net 挑选动画 → /api/execute 流式执行
                     └─ 逐步刷新流转面板 → 汇总为最终回答 / 产出产物文件
```

- 执行中任一步骤失败：面板出现「🔄 重试当前步骤」/「⏭️ 跳过当前步骤」按钮，可继续完成剩余步骤。
- 未完成的任务：在对话框发送「继续执行未完成的任务」即可恢复，从最早未完成的步骤续跑。
- 没有匹配技能时：系统会询问是否创建一个专属技能，生成草稿经确认后写入技能库并自动重建索引。

---

## 配置说明

`frontend/config.py` 中的常量：

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `BACKEND_BASE_URL` | `http://127.0.0.1:8000` | 后端地址，可用环境变量 `NEXUS_BACKEND_URL` 覆盖 |
| `API_PREFIX` | `/api` | 所有业务端点的统一前缀 |
| `AUTO_EXECUTE_THRESHOLD` | `0.5` | 混合调度阈值：Top-1 相似度 ≥ 0.5 自动执行 |
| `MANUAL_CONFIRM_THRESHOLD` | `0.3` | 0.3 ~ 0.5 进入人工确认；< 0.3 由通用模型直答 |
| `AVAILABLE_GLM_MODELS` | `glm-4.5-flash` 等 6 个 | 设置页模型下拉清单（与后端同步维护） |
| `DEFAULT_GLM_MODEL` | `glm-5.3-flash` | 默认模型 |
| `UPLOAD_ALLOWED_EXTS` | `pdf / xlsx / pptx / docx / txt / md / csv` | 允许上传的附件扩展名 |
| `UPLOAD_MAX_SIZE` | `50MB` | 单文件大小上限 |
| `UPLOAD_MAX_COUNT` | `3` | 单次最多上传附件数 |

---

## 后端接口

前端通过 `frontend/utils.py` 访问后端，统一前缀 `/api`；需要鉴权的端点通过请求头 `X-Zhipu-Key` 传递 API Key。

### 任务管理

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/tasks` | 任务列表 |
| POST | `/api/tasks` | 新建任务 |
| GET | `/api/tasks/{task_id}/history` | 读取任务聊天历史 |
| POST | `/api/tasks/{task_id}/history` | 保存任务聊天历史 |
| PUT | `/api/tasks/{task_id}` | 重命名任务 |
| DELETE | `/api/tasks/{task_id}` | 删除任务（清理该任务的向量记忆与聊天记录，不影响 `skills/`） |
| GET | `/api/tasks/{task_id}/pending` | 查询最近一个未完成的 Skill Net 计划（恢复续跑） |
| POST | `/api/tasks/{task_id}/abort` | 终止当前执行 |

### 技能库

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/skills` | 获取本地技能列表与索引数量 |
| POST | `/api/scan` | 扫描本地技能目录并重建向量索引 |

### 对话与规划

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/verify_key` | 校验 API Key 与所选模型 |
| POST | `/api/enhance` | 生成增强提示词（可携带已上传文件路径） |
| POST | `/api/upload` | multipart 上传附件，落盘至任务专属目录 |
| POST | `/api/plan` | 同步规划：分解子任务、检索技能并绑定，返回执行计划 |
| POST | `/api/direct` | 通用模型直接回答 |
| POST | `/api/generate_skill_draft` | 生成新技能的 SKILL.md 草稿 |
| POST | `/api/save_skill` | 确认保存技能草稿并重建索引 |
| POST | `/api/search` | 技能检索（兼容端点） |
| POST | `/api/recommend` | 技能推荐卡片（遗留流程） |
| POST | `/api/execute` | 流式执行（NDJSON 事件流） |

### 文档生成（兼容保留）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/doc/preview` | 文档意图识别（关键词匹配，零 LLM） |
| POST | `/api/doc/generate` | 逐节流式生成文档（NDJSON） |
| POST | `/api/doc/revise` | 按指令修订文档 |
| GET | `/api/doc/list` | 最近生成的文档列表 |

---

## 架构与设计要点

- **严格的前后端分离**：`app.py` 不导入也不接触 `chromadb` / `openai`，不读写 `skills/`、`tasks/`、`chroma_db/`；所有业务状态变化都经 `utils.py` 发往 FastAPI 后端。
- **NDJSON 事件流**：`/api/execute` 与 `/api/doc/generate` 以「每行一个 JSON 事件」的形式流式返回，前端逐行解析并增量渲染（`progress` → `delta` → `skill_result` → `done`），实现打字机效果与步骤面板的实时刷新。
- **计划先行 + 断点续跑**：规划与执行分离。`/api/plan` 是计划存档的唯一发生点；执行时携带 `steps`、`start_index` 与 `done_context`，因此重试、跳过、恢复都能沿用原计划编号并从断点继续。
- **消息类型状态机**：聊天记录中的消息以 `type` 区分——`text` / `system` / `final` / `enhance` / `recommend` / `skill_net` / `skill_offer` / `skill_draft` / `skill_result` / `docgen`，每种类型有各自的渲染与状态字段，由前端定义、后端原样存取。
- **执行锁**：执行期间 `is_executing=True`，底部输入区、发送按钮与导航全部禁用；终止按钮通过独立的 iframe 直接调用后端 `/api/tasks/{id}/abort` 设置终止标志，绕开 Streamlit 同步执行期间事件无法处理的限制。
- **3D 可视化的稳定性设计**：iframe 内不放置同步 `<script src>`，采用逐源降级的异步加载器；20 秒看门狗兜底，从 3D 到 ECharts 2D 再到纯 CSS 流水线三层降级；动画进度保存在 `window.parent` 上，页面重跑后可从断点续播。
- **卡片渲染与逻辑分离**：`components/` 只负责把数据拼成 HTML，不包含业务判断与网络请求。

---

## 技术栈

- **语言**：Python 3.10+
- **前端框架**：Streamlit ≥ 1.41
- **网络请求**：requests ≥ 2.31（禁用环境代理，保证本地直连）
- **可视化**：Three.js 0.160.0、3d-force-graph 1.73.5、tween.js 18.6.4，降级方案使用 ECharts
- **样式**：自研水彩绿主题 CSS（侧边栏浅灰绿 `#EAF2EC`、主区近白 `#FBFCFB`、主色灰绿 `#3E7C5B`）

---

## 说明与限制

- 本仓库目前仅包含前端代码（`frontend/`）；后端 FastAPI 服务与本地技能库（`skills/`）需另行部署，前端默认连接 `http://127.0.0.1:8000`。
- 智谱 API Key 只保存在浏览器会话内存中，刷新页面后需要重新填写。
- 首次打开 Skill Net 视图需要联网加载 3D 渲染库；网络不可用时自动降级为 2D 流水线（ECharts）或纯 CSS 流水线。
- 界面中的任务状态图标（🟢 进行中 / ⚪ 已完成）为会话内存标记，仅作视觉提示，刷新后回落为 ⚪，不影响数据。
