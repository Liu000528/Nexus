# frontend/AGENTS.md · Nexus 前端背景书与改造须知

> **读者**：接手 `frontend/` 前端开发的队友，以及协助他的 AI 智能体。
> **目标**：读完这一份就能上手改前端；动手之前一眼看清「哪些能动、哪些不能动」。
> **配套阅读**：仓库根 [README.md](../README.md)（全栈架构、启动方式、全部后端接口）。

**给 AI 智能体的第一条指令**：修改 `frontend/` 下任何文件之前，完整读完本文件。
本文件描述的是现有代码的约定与红线，与代码注释冲突时以代码注释和项目最新指示为准；不确定的地方先问，不要猜。

---

## 0. 黄金法则（TL;DR）

1. **只改 `frontend/`**。`backend/`、根 `README.md`、根配置文件不要「顺手」改；确需变更（例如接口字段、上传限制）先和项目负责人对齐。
2. **后端唯一出口是 `frontend/utils.py`**。禁止在 frontend 里 `import chromadb / openai`，禁止直接读写 `skills/`、`tasks/`、`chroma_db/`、`tmp/`，禁止绕过 utils 直接 `requests`。
3. **API Key 只在会话内存**（`st.session_state["zhipu_api_key"]`）。禁止写文件、写日志、拼进 URL、写进代码或注释；只通过 utils 的请求头 `X-Zhipu-Key` 传给后端。
4. **已有契约只增不改**：`session_state` 键、消息 `type` 与字段、NDJSON 事件名、`/api` 路径与响应字段，都不能删除、重命名或改变已有语义；新增字段必须是可选的，并用 `.get()` + 默认值兼容旧数据。
5. **Streamlit 铁律**：widget 实例化之后不能写它的 key（用回调 / `pending_*` 通道 / 轮换 key）；`@st.dialog` 只能当装饰器用且弹窗在循环外渲染；带 key 的 `selectbox` 必须显式传 `index`；`st.markdown` 里的 `<script>` 不会执行，要 JS 必须走 `components.html` iframe。
6. **渲染顺序与执行锁时序不许改**：chat 视图固定为「标题 → 全部历史 → 防遮挡垫片 → 输入 dock → 消费 `pending_execute` → `st.rerun()`」；置锁必须早于 dock 渲染。
7. **四条不变量**：同一个 Skill Net 面板只允许一条 `final`（`_write_final` 原地更新）；`skill_net` 面板不渲染产出正文；`styles.py` 里 dock 的定位声明冻结；`utils.py` 的 `_SESSION.trust_env = False` 不许删。
8. **3D 组件红线**：iframe 内不同步 `<script src>`；版本锁 `three 0.160.0` + `3d-force-graph 1.73.5` + `tween.js 18.6.4`；三层降级（3D → ECharts 2D → 纯 CSS 流水线）、看门狗与断点续播协议不许破坏。
9. **依赖只有** `streamlit>=1.41`、`requests>=2.31`。要加新依赖先征得同意。
10. **Git**：不直接推 `main`；从最新 `main` 切分支提 PR，一次改动只做一件事。

---

## 1. 项目背景

### 1.1 Nexus 是什么

Nexus 是一个以本地技能网络（Skill Net）为核心的 Skill Agent 工作台：用户输入需求后，系统依次完成提示词增强 → 自主规划（把需求拆成子任务，为每个子任务检索并绑定本地技能）→ 按计划波调度执行技能 → 汇总为最终回答或产出真实文件。

仓库分为两个本地运行的部分：

| 模块 | 目录 | 技术 | 默认地址 | 职责 |
| --- | --- | --- | --- | --- |
| 前端 | `frontend/` | Streamlit（v1.1） | `http://localhost:8501` | 展示与交互：对话、Skill Net 3D 可视化、设置 |
| 后端 | `backend/` | FastAPI（v1.0.0） | `http://127.0.0.1:8000` | 规划、技能执行、向量检索、文档生成、任务持久化 |

### 1.2 前端定位（薄前端）

- 前端是**纯展示与交互层**：不保存业务真相。任务、聊天历史、技能库、向量索引都在后端；`session_state["messages"]` 只是后端原样存取的一份 JSON（消息结构由前端定义）。
- 前端自己只负责 **UI 侧编排**：视图切换、执行锁、消息状态机推进、流式渲染、3D 动画与挑选回传。
- 阈值常量（`AUTO_EXECUTE_THRESHOLD = 0.5` / `MANUAL_CONFIRM_THRESHOLD = 0.3`）保留在 `config.py` 与后端对齐，但当前主链路的路线分支由 `/api/plan` 返回的 `mode` 决定，`app.py` 并未直接引用这两个常量。**不要据此新增分支逻辑**，除非你正在重构整条调度链路。
- 后端不可达时，页面必须能正常打开并在顶部显示错误（`backend_error` → `st.error`），不能白屏。

### 1.3 运行与调试

```bash
# 终端 1 · 后端（在仓库根目录）
uvicorn backend.main:app --host 127.0.0.1 --port 8000

# 终端 2 · 前端（在仓库根目录）
streamlit run frontend/app.py
```

- 必须**从仓库根目录**启动前端：`app.py` 会把仓库根加入 `sys.path`，以 `frontend.xxx` 方式导入（`from frontend import utils` 等）。在 `frontend/` 目录里直接 `streamlit run app.py` 会导入失败。
- 后端地址默认 `http://127.0.0.1:8000`，可用环境变量 `NEXUS_BACKEND_URL` 覆盖（`frontend/config.py`）。
- `utils.py` 的 `_SESSION.trust_env = False` 是刻意设置：系统代理会劫持本机 `127.0.0.1` 请求导致 502。**不要删、不要改回 `True`。**
- 后端接口文档：后端启动后访问 `http://127.0.0.1:8000/docs`；后端健康检查：`GET /`。
- 智谱 API Key 在页面左侧「⚙️ 设置」里填写，只存当前会话内存。

---

## 2. 文件地图

| 文件 | 角色 | 改动自由度 |
| --- | --- | --- |
| `app.py`（约 2000 行） | 主程序：全局状态初始化、执行链路（规划 / 流式执行 / 重试跳过续跑 / 恢复）、消息渲染、输入 dock、三大视图分发 | **谨慎**（核心，改前必读相关函数注释） |
| `config.py` | 前端配置常量：后端地址、模型清单、上传限制、阈值（与 `backend/config.py` 对齐） | 可改值，但须与后端同步 |
| `utils.py` | 后端 API 封装（前端唯一服务器通信出口）、`NexusAPIError`、NDJSON 逐行解析 | **谨慎**（新增接口在这里加封装函数） |
| `requirements.txt` | `streamlit>=1.41`、`requests>=2.31` | 冻结（加依赖先问） |
| `components/__init__.py` | 组件层说明 | 基本不动 |
| `components/styles.py` | 水彩绿主题全局 CSS（侧边栏、卡片、dock、状态条等） | 可改视觉；**dock 定位声明冻结** |
| `components/cards.py` | 卡片 HTML 渲染：纯函数，输入数据返回 HTML 字符串 | **可自由扩展**（只增纯展示函数） |
| `components/sidebar.py` | 侧边栏：导航、任务列表、删除 / 重命名弹窗 | 可改；弹窗与导航通道有硬规则 |
| `components/skill_net_3d.py` | Skill Net 3D 可视化封装：分类配色、数据载荷、iframe 注入与降级 | **谨慎**（协议与降级不许破坏） |
| `components/snet_comp/index.html` | 3D 星空与流水线编排渲染页面（单文件 HTML + JS，Three.js） | **谨慎**（版本锁、加载器、降级、续播） |
| `.gitignore` | 前端忽略规则 | 可增 |

---

## 3. 视图与侧边栏

### 3.1 侧边栏四区块（`components/sidebar.py`）

顺序固定：**应用标识（🌿 Nexus + 版本号）→ 全局导航 → 任务列表 → 底部工具**（🔄 扫描本地技能、🗑️ 删除当前任务、后端地址提示）。

导航映射（三处共用，不要改文案或映射关系）：

| 显示文案（`NAV_OPTIONS`） | 视图值（`NAV_TO_VIEW`） |
| --- | --- |
| 💬 对话 | `chat` |
| 🌐 Skill Net | `skill_net` |
| ⚙️ 设置 | `settings` |

### 3.2 三个视图（`app.py` 末尾分发）

| `current_view` | 渲染函数 | 内容 |
| --- | --- | --- |
| `chat` | `_render_chat_view` | 标题栏、聊天历史、垫片、输入 dock、执行消费段 |
| `skill_net` | `_render_skill_net_view` | 3D 技能网络（浏览态 / 挑选动画态 `select_mode` / 手动挑选态 `manual_pick`） |
| `settings` | `_render_settings_view` | 智谱 API Key、默认 GLM 模型、测试连接、使用说明（Key 只写 `ss["zhipu_api_key"]`，绝不落盘） |

### 3.3 导航切换的合法姿势

- 侧栏 radio 的 key 是 `nav_view`，`on_change=_on_nav_change` 回调里把 `NAV_TO_VIEW["nav_view"]` 写入 `current_view`。
- **程序化跳转只能用 `_goto(view)`**：它同时写 `current_view` 和 `pending_nav`；`pending_nav` 在 `render_sidebar` 渲染（radio 实例化）之前被 `ss.pop("pending_nav")` 消费并写回 `nav_view`。在运行中直接写 `ss["nav_view"]` 会抛「widget 实例化后不可修改」异常。
- 在执行或挑选动画期间（`is_executing` 或 `select_mode`），`render_sidebar(locked=True)` 禁用导航 —— 切视图会中断当前脚本、杀死正在执行的流。**不要解锁这个锁定**。

### 3.4 弹窗（`@st.dialog`）

- `@st.dialog(...)` **只能用作装饰器**（`@st.dialog("标题")` 修饰函数后再调用），不能当 `with` 上下文管理器用。
- 按钮点击只做「置标记 + `st.rerun()`」（`show_rename_{task_id}` / `show_delete_{task_id}`），弹窗统一在任务列表的 `for` 循环**之后**检测并调用渲染函数（`confirm_delete_dialog` / `rename_task_dialog`）。不要改成在循环里直接调弹窗。
- 删除只清后端任务数据（后端保证不动 `skills/`）；重命名只改 name，不得影响 `active_task_id` 与 `messages`。

### 3.5 切换任务（`_switch_task`）

`active_task_id` 更新 → `utils.load_history` 重新加载 `messages` → 清 UI 临时状态（`chat_draft` 等）→ 回到 `chat` 视图 → `st.rerun()`。**绝不删除后端数据**。任务列表的 🟢/⚪ 状态只是会话内存标记（`task_states`），不是后端字段。

---

## 4. 核心链路：一次需求的完整旅程

```text
① 输入 dock 发送
   _on_send_click()（回调，脚本运行前）: 清空输入框、物化附件快照 pending_attachments、
   剥离「已选技能：」标记行、暂存 pending_send / pending_restrict_for_send
        │
② _render_input_dock 检测到 send_clicked
   _handle_send(text, restrict_ids)  →  st.rerun()
   ├─ utils.upload_files()   （有附件时先上传！拿回服务端路径）
   ├─ 恢复意图分流 _is_resume_intent() → _handle_resume_intent()（见 4.4）
   ├─ utils.enhance()        →  new_msg("assistant", "enhance", status="pending", ...)
③ 用户点「确认」增强提示词
   msg.status = "confirmed"; final_text = 编辑后的文本
   handle_confirm(msg)
   ├─ utils.plan(task_id, final_text, original, model, api_key, restrict_ids)
   └─ 按 mode 分派（见 4.1）
④ mode=plan / single_fallback（有步骤）
   ss["pending_plan"] = {mode, steps, note, archived, question, original}
   ss["last_run_path"] / ["last_run_status"] 初始化（3D 状态基线）
   ss["select_mode"] = True → _goto("skill_net")     # 播「圈选技能」动画
⑤ Skill Net 挑选动画播毕（或 18s 看门狗兜底）
   _on_select_done()：select_mode=False; resume_run=True; _goto("chat")
⑥ 回到 chat 视图 _render_chat_view()
   渲染历史 → pop("resume_run")：pop("pending_plan") → begin_executing() 置锁 →
   ss["pending_execute"] = {kind:"net", mode, steps, note, archived, question, original}
   → 垫片 240px → _render_input_dock()（此时 dock 已是禁用态）
   → pop("pending_execute") 消费：run_steps(...) 执行第一段流
⑦ run_steps → _run_steps_impl：utils.execute_stream(...) 逐个消费 NDJSON 事件
   progress → 步骤置 running + 状态条；delta → 打字机；skill_result → done/failed；
   done(ok) → _assemble_net_answer() → _write_final()（唯一 final）→ 渲染最终回答/产物
   → 清空 last_run_path/last_run_status → st.rerun() 以解锁态重绘
```

### 4.1 规划返回的 `mode` 与前端行为（`handle_confirm`）

| `mode` | 含义 | 前端动作 |
| --- | --- | --- |
| `plan` / `single_fallback` | 有技能编排（`steps` 非空） | 暂存 `pending_plan` → `select_mode=True` → 去 Skill Net 播挑选动画 → 回来执行 |
| `direct` | 无匹配 / 库空 / 规划者判定直答 | 追加 `text` 消息（直答内容）+ `skill_offer`（技能自生长邀请）；**不跳转**；就地渲染回答 |
| `error` | 规划与直答兜底均失败 | 追加 `text`（错误说明）+ `skill_offer`，保留需求上下文，绝不卡死 |
| `plan` 但 `steps` 为空 | 防御兜底 | 同 `direct`：追加 `text` + `skill_offer` |

规划网络异常（`utils.NexusAPIError`）时同样写 `text` + `skill_offer`，不留死路。`restrict_ids` 来源：`msg.pop("restrict_ids")` 或遗留的 `ss.pop("pending_restrict")`，传给 `utils.plan(..., restrict_ids=restrict)`（手动挑选技能时的绑定范围限制）。

### 4.2 执行流（`run_steps` / `_run_steps_impl`）

- 入口统一带执行锁：`run_steps` = `begin_executing()` + `_run_steps_impl` + `finally: end_executing()`。
- 每段流发送 `steps`（待执行步骤的 `{skill_id, sub_task, depends_on, complexity, ref_skill_id}`）、`start_index`、`done_context`（已完成步骤的精炼产出）。续跑严格沿用原计划编号。
- 事件处理：
  - `plan`：忽略（面板已建）。
  - `progress`：按 `ev["i"]` 把该步置 `running`，刷新面板（`cards.skill_net_panel_html`），更新 `last_run_status[skill_id]="running"`，刷新全局状态条（有前一步完成时先闪现 0.8s「已交接给下一个技能」）。
  - `delta`：打字机增量（`stream_ph[i]` 追加 + 光标 `▌`）。
  - `skill_result`：按 `result.error` 置 `failed` 或 `done`（记录 `elapsed`、`answer`、`error`），更新 `last_run_status`。
  - `done`：`ok` 决定 `net_msg["status"]`；成功时清空打字机占位、`_assemble_net_answer()` 组装最终回答、`_write_final()` 写唯一 final 并渲染产物列表；`ev.get("cached")` 为真时追加「命中缓存」系统提示；失败时把 `ev["message"]` 写成持久 `system` 消息。
- 网络异常（`NexusAPIError`）：把 `running` 步骤置 `failed` 并写入 `error`，保留已收文本 + 中断提示，面板照常可操作。

### 4.3 失败重试 / 跳过续跑

`render_message` 渲染 `skill_net` 消息且 `status == "failed"` 时，取第一个 `failed` 步骤，提供两个按钮：

- 「🔄 重试当前步骤」：`next_index = failed.step`
- 「⏭️ 跳过当前步骤」：`failed.state = "skipped"`；`next_index = failed.step + 1`

点击后把 `msg["status"]="running"`、`persist_messages()`，再在同一条消息上下文中调用 `run_steps(..., start_index=next_index)` 并 `st.rerun()`。剩余步骤为空时（例如跳过了最后一步）直接把步骤标 `skipped`、组装回答、写 `system` 提示「可发送继续执行未完成的任务恢复」。

### 4.4 恢复链路（「继续执行未完成的任务」）

- `_is_resume_intent(text)`：命中恢复词（`继续 / 接着 / 恢复 / 未完成 / 上次的任务 / 上次任务`）且剥离后剩余内容不足 6 个字 → 判定为裸恢复指令。
- `_handle_resume_intent`：`utils.get_pending_plan(task_id)` 查后端最近未完成计划。
  - 找到：写 `system` 消息 → `begin_executing()` → `pending_execute = {kind:"net", mode:"resume", steps: 待执行步骤, restore_steps: 全量步骤（含已完成状态与产出）, note, archived, question, original, start_index}` → chat 视图消费段用 `restore_steps` 重建面板并续跑。
  - 没找到：只写 `system` 消息引导重新描述，**绝不**把这句话送去增强/匹配技能。

### 4.5 手动挑选技能（`manual_pick`）

1. 输入 dock 的「＋」菜单点「🎯 挑选技能」（或 Skill Net 视图「🎯 手动挑选技能」）→ `ss["manual_pick"]=True` → 去 `skill_net`。
2. 3D 组件以 `pick_mode=True` 渲染，点技能球勾选，点「✅ 确认选用」→ 组件 `pushState` 写 URL `?pick=["id1",...]` 并程序化点击隐藏按钮触发 rerun。
3. `_render_skill_net_view` 读 `st.query_params["pick"]` → `_consume_pick(...)`：写 `ss["input_prefill"] = "已选技能：A、B\n"`、`ss["input_restrict"] = [...]`、`manual_pick=False` → 回到 chat。
4. dock 检测到 `input_prefill` 非空时**轮换输入框 key**（`chat_input_kid += 1`）把预填文本写进 `chat_draft`，新 text_area 首次渲染即生效。
5. 用户可继续补充说明再发送；`_on_send_click` 用 `_split_skill_marker` 剥离「已选技能：」首行并携带 `restrict` → `enhance` 消息挂 `restrict_ids` → `handle_confirm` 传入 `plan`。

### 4.6 技能自生长（`skill_offer` → `skill_draft`）

- `skill_offer`（pending）：两个按钮「✨ 帮我创建这个技能」/「❌ 不用了，只回答这次」。
- 创建：`utils.generate_skill_draft(original, question, model, api_key)` → 新增 `skill_draft`（`draft_ready`，带 `draft`）。
- `skill_draft`：展示 `cards.draft_card_html`；可「📝 修改草稿」（`editing`：改 name/description/when_to_use/tags/body，`skill_id` 只读）或「✅ 确认并保存技能」→ `utils.save_skill(draft, api_key)` → `saved` + 系统消息提示已入库并重建索引。

### 4.7 文档生成（`docgen`，兼容保留）

- `_handle_docgen_intent` 已停用（不再拦截发送链路，「生成文件」类需求走统一规划由技能产出）；`_run_docgen` / `_render_docgen_card` 仅用于渲染历史中的 `docgen` 消息与保留能力。
- `docgen` 卡片状态：`pending`（可改输出格式 / 类型 / 标题 / 大纲后「✅ 生成文档」）→ `generating` → `done`（预览 + 修订指令 `utils.doc_revise`）/ `cancelled` / `failed`。**修改 `render_message` 时不要删掉这个分支**，否则旧历史消息会白块或报错。

### 4.8 输入 dock（`_render_input_dock`）要点

- 结构：行 1「＋ 菜单 + 模型下拉」→ 行 1.5 附件区（`dock_uploader_open` 为真才渲染 `file_uploader`，key=`chat_uploader`）→ 行 2「多行输入 + 发送 / 终止」。
- 锁定态 `locked = is_executing or select_mode`：所有控件 disabled；执行中发送按钮位置切换为 `_render_abort_button()`（独立 iframe，直接 `fetch POST {BACKEND_BASE_URL}/api/tasks/{tid}/abort`，这是唯一不经 utils 的请求，原因是 Streamlit 同步阻塞期间普通按钮点击无效）。
- 发送回调 `_on_send_click` 负责：清空输入（写 `chat_input_text_{kid}` / `chat_input_text`）、清 `chat_draft`、取 `input_restrict` 并剥离标记、暂存 `pending_send`；文本非空时用 `_filter_uploads` 校验并把有效附件**物化成字节快照** `pending_attachments`，随后 `pop("chat_uploader")` 重置 uploader、清空排除表。
- 附件移除：`_on_remove_upload` 只往 `uploaded_excluded` 追加原始索引（回调里不直接改 uploader key）；`_filter_uploads` 在渲染层统一过滤并给出中文报错（类型、大小、数量）。
- 草稿持久化：`_on_draft_change` 把输入同步到普通键 `chat_draft`；切视图回来以 `value=chat_draft` 恢复。

### 4.9 滚动与吸底

- `_stick_to_bottom(task_id)`：进入 chat 页即注入跟随逻辑，状态存在浏览器 `window.parent.__stFollow = {tid, enabled, pos}`；用户上翻自动解除跟随、滚回底部自动恢复；切页返回恢复上次位置（`pendingRestore`）。
- `_scroll_to_bottom()`：每次 chat 渲染末尾调用，仅在跟随态滚动到底部。
- 两者都通过 `components.html` 的 iframe 操作 `window.parent`（`st.markdown` 注入的脚本不会执行）。

---

## 5. 数据契约

### 5.1 消息类型表（`ss["messages"]` 的元素）

每条消息至少有 `id`（8 位 hex）、`role`（`user` / `assistant`）、`type`；`new_msg(role, mtype, **kw)` 追加后立即 `persist_messages()`（`POST /api/tasks/{id}/history` 全量保存，失败静默不阻断）。

| `type` | `status` 取值 | 关键字段 | 渲染 |
| --- | --- | --- | --- |
| `text` | — | `content`、可选 `attachments`（文件名列表）、`archived` | `st.markdown` |
| `system` | — | `content`、可选 `archived` | `cards.system_bubble_html` |
| `final` | — | `content`、`net_id`（关联的 `skill_net` 消息 id）、可选 `artifacts` | `render_message` 内「🧩 最终回答」+ 产物列表 |
| `enhance` | `pending` → `confirmed` \| `cancelled` | `enhanced`、`original`、`model`、`attachments`、`restrict_ids`；确认后写 `final_text` | 可编辑 text_area + 确认/取消 |
| `recommend`（遗留） | `pending` → `answered` | `recommendation`、`cards`、`question`、`choice` | 多选卡片 / 历史灰条 |
| `skill_net` | `running` → `done` \| `failed` | `mode`、`note`、`steps[]`、`question`、`original`、`answer`、`elapsed_total`、`archived`、`net_id` | `cards.skill_net_panel_html`；失败时带重试/跳过按钮；有 `answer` 时追加最终回答 |
| `skill_offer` | `pending` → `drafting` \| `declined` \| `opened` | `question`、`original`、`score`、`model` | 邀请卡 + 两个按钮 / 历史文案 |
| `skill_draft` | `draft_ready` → `editing` → `saved` | `draft{skill_id,name,description,when_to_use,tags,body}`、`offer_id` | `cards.draft_card_html` + 正文展开 + 编辑/保存 |
| `skill_result`（遗留手动模式） | — | `skill`、`question`、`res{skill_id,answer,extracted,files,reason,resource_excerpt,cleaned,error}` | `render_skill_result` |
| `docgen`（遗留） | `pending` → `generating` → `done` \| `cancelled` \| `failed` | `original`、`doc_type`、`title`、`outline`、`revisions`、`needs_source`、`fmt`、`doc_id`、`path`、`markdown`、`docx`、`error` | `_render_docgen_card` |

`skill_net.steps[]` 单步结构：`{step, skill_id, name, sub_task, depends_on[], complexity, state, elapsed, answer, error}`，`state ∈ pending | running | done | failed | skipped`。
`skill_net.mode` 面板文案映射（`cards._NET_MODE`）：`plan` 自主规划 / `single_fallback` 规划降级·单技能 / `direct` 无匹配·直答 / `manual` 手动指定 / `steps` 指定计划 / `resume` 失败续跑。

**修改消息结构的规则**：只加不改；新字段用 `.get()` 兜底；不重命名已有 key；不删除任何 `type` 分支；旧历史（含 `recommend` / `docgen` / 多条遗留 `final`）必须仍能正常渲染。

### 5.2 `session_state` 键表

| 键 | 维护方 | 含义 / 约束 |
| --- | --- | --- |
| `zhipu_api_key` | 设置页 | API Key，仅会话内存；**禁止落盘/日志** |
| `model` | 设置页 / dock 模型下拉 | 当前 GLM 模型名 |
| `tasks` | 全局初始化 / sidebar | `/api/tasks` 返回的任务列表 |
| `active_task_id` | sidebar / 初始化 | 当前任务 id |
| `messages` | `new_msg` / 各链路 | 当前任务消息列表（结构见 5.1） |
| `current_view` | `_goto` / 导航回调 | `chat` / `skill_net` / `settings` |
| `nav_view` | radio（key） | 侧栏导航显示值；**只在回调或实例化前写** |
| `pending_nav` | `_goto` | 程序化跳转通道，radio 实例化前被 pop 消费 |
| `is_executing` | `begin_executing` / `end_executing` | 执行锁；sidebar / dock / 导航据此禁用 |
| `task_states` | `begin_executing` / `end_executing` | `{task_id: "running"|"done"}`，仅会话内存的状态图标 |
| `pending_plan` | `handle_confirm` / `_handle_resume_intent` | 待执行计划（`/api/plan` 结果 + question/original） |
| `pending_execute` | chat 视图 / `_handle_resume_intent` | dock 渲染后由消费段 pop 并启动执行 |
| `resume_run` | `_on_select_done` | 挑选动画结束后触发 chat 续跑的标记 |
| `select_mode` | `handle_confirm` / `_on_select_done` | 挑选动画态（同时用于锁 dock 与侧栏） |
| `manual_pick` | Skill Net 视图 | 手动挑选技能态 |
| `last_run_path` / `last_run_status` | 执行链路 / skill_net 3D | 3D 编排高亮基线；执行结束清空 |
| `chat_draft` | `_on_draft_change` / 回填 | 跨视图存活的输入草稿 |
| `chat_input_kid` | dock 渲染 | 输入框 key 轮换计数（`chat_input_text_{kid}`） |
| `input_prefill` / `input_restrict` | `_consume_pick` / `_on_send_click` | 手动挑选的回填文本与绑定范围 |
| `pending_send` / `pending_restrict_for_send` | `_on_send_click` → dock 发送分支 | 回调与发送分支之间的暂存通道 |
| `pending_attachments` | `_on_send_click` → `_handle_send` | 物化后的附件快照 `[{name,data,type}]` |
| `chat_uploader` | `file_uploader` widget | 只在回调里 `pop` 重置，渲染中不直写 |
| `uploaded_excluded` | `_on_remove_upload` / 发送 | 被手动移除的附件原始索引列表 |
| `dock_uploader_open` | dock「＋」菜单 | 是否展开附件上传区 |
| `show_delete_{task_id}` / `show_rename_{task_id}` | sidebar 按钮 | 弹窗开关标记，循环后统一渲染弹窗并清除 |
| `pending_manual_confirm` / `pending_manual_question` / `pending_manual_original` | （仅 chat 视图消费） | 遗留通道，保留勿删 |
| `known_skills` | `skill_net_3d.render_skill_net_3d` | 新入库技能的 diff 基线（金色圆环提示） |
| `pending_restrict` | （仅 `handle_confirm` 消费） | 遗留直传路径，保留勿删 |

浏览器 `window.parent` 上的全局对象（JS 侧）：`__stFollow`（滚动跟随）、`__skillNetAnim`（3D 续播进度）、`__skillNetSelectDone`（挑选完成标记）、以及手动挑选的 URL `?pick=` 回传。这些是跨 iframe 协议，改名需同步 `snet_comp/index.html` 与 `app.py` 看门狗脚本。

**规则**：新增状态请用新的键名并加注释；已有的键不能重命名、不能改变取值类型（后端/其它组件可能也在读写）。

### 5.3 `utils.py` 函数 → 后端端点（唯一 API 出口）

| `utils.py` 函数 | 方法与路径 | 说明 |
| --- | --- | --- |
| `get_tasks` / `create_task` | `GET /api/tasks`、`POST /api/tasks` | 任务列表 / 新建 |
| `load_history` / `save_history` | `GET` / `POST /api/tasks/{id}/history` | 读 / 全量保存聊天历史 |
| `delete_task` / `rename_task` | `DELETE` / `PUT /api/tasks/{id}` | 删除任务（不动 skills）/ 重命名 |
| `get_pending_plan` | `GET /api/tasks/{id}/pending` | 最近未完成计划（恢复链路） |
| `list_skills` / `scan_skills` | `GET /api/skills`、`POST /api/scan` | 技能清单 / 扫描重建索引 |
| `verify_key` | `POST /api/verify_key` | Key 与模型探活 |
| `enhance` | `POST /api/enhance` | 提示词增强（可带 `uploaded_files`） |
| `upload_files` | `POST /api/upload` | multipart 上传（**不能复用 `_request`**，会让 requests 自己生成 boundary） |
| `plan` | `POST /api/plan` | 同步规划（timeout 600s） |
| `execute_stream` | `POST /api/execute` | NDJSON 流式执行（timeout 900s） |
| `direct` / `recommend` / `search` | `POST /api/direct`、`/recommend`、`/search` | 直答 / 推荐语（遗留）/ 检索（兼容） |
| `generate_skill_draft` / `save_skill` | `POST /api/generate_skill_draft`、`/api/save_skill` | 技能草稿 / 入库 |
| `doc_detect` / `doc_generate_stream` / `doc_revise` / `doc_list` | `/api/doc/preview`、`/doc/generate`、`/doc/revise`、`/doc/list` | 文档生成（兼容保留） |
| （例外）`_render_abort_button` 内 iframe | `POST /api/tasks/{id}/abort` | 唯一不经 utils 的请求：终止执行 |

约定：

- 非 2xx、网络错误统一抛 `utils.NexusAPIError(status, message)`，`message` 是可直接展示的中文；调用方必须 `except utils.NexusAPIError` 并用 `st.error` / 消息气泡给出可见提示，不要让异常冒泡导致整页报错。
- 请求头 `X-Zhipu-Key` 由 `_headers(api_key)` 统一拼接；`upload_files` 单独拼。
- NDJSON 事件（逐行 JSON，忽略解析失败的残行）：
  - `/api/execute`：`start` → `plan` →（`progress` → `delta`* → `skill_result`）* → `done`。`done` 成功时含 `ok`、`elapsed_total`、`cached`、`artifacts`、`message` 等；最终回答由前端 `_assemble_net_answer` 基于面板步骤组装，不依赖 `done.answer`。
  - `/api/doc/generate`：`start` →（`stage` → `stage_done`）* → `section`* → `done`（`ok`、`doc_id`、`path`、`markdown`、`docx`、`message`）。
- 后端 `core/` 不依赖 HTTP，前端不要假设任何后端内部实现；只看 HTTP 契约。完整接口表见根 `README.md`「后端接口」。

---

## 6. 哪些能动、哪些不能动

### 6.1 绿区 —— 可以放心改

- 视觉与文案：主题配色、卡片样式、字号间距、图标、提示语（不改变业务语义与按钮可发现的含义）。
- `components/cards.py`：**新增**纯展示函数（入参数据 → HTML 字符串），或调整已有卡片的 HTML / 样式类。
- `components/styles.py` 的普通样式（**不要动 dock 定位声明**，见 6.3）。
- 新增独立视图 / 弹窗 / 小功能：遵守 5.1–5.3 的契约，通过 `utils.py` 调后端，用新的 `session_state` 键。
- 修 bug、优化渲染性能、改善滚动/吸底体验、补充代码注释。
- 新增静态资源文件（放 `frontend/` 下并在文档中说明来源与许可）。

### 6.2 黄区 —— 先读完相关代码与注释，改完必须自测并说明影响

- `app.py` 执行链路：`run_steps` / `_run_steps_impl` / `handle_confirm` / `_handle_send` / `_handle_resume_intent` / `_render_input_dock` / `_render_chat_view` / `render_message`。
- 修改任何 `session_state` 的读写时序（尤其 `pending_nav`、`resume_run`、`pending_execute`、`pending_plan`、`select_mode`、`chat_input_kid`）。
- 修改消息结构或新增 `type`（必须可选字段 + 兼容旧历史 + 说明迁移）。
- `components/sidebar.py` 的导航与弹窗逻辑；`components/skill_net_3d.py` 与 `snet_comp/index.html` 的载荷字段、事件桥、降级加载链。
- 修改 `config.py` 的上传限制 / 模型清单 / 阈值（须与 `backend/config.py` 同步；**不要单方面改**）。
- 修改 `utils.py` 的现有函数签名或超时值。

### 6.3 红区 —— 禁止（或必须先与项目负责人确认）

1. **禁止引入后端依赖**：`frontend/` 下任何文件不得 `import chromadb`、`import openai`、`import fastapi`、`import backend`；不得直接读写 `skills/`、`tasks/`、`chroma_db/`、`tmp/`、`cache/`。
2. **禁止绕过 `utils.py` 发请求**（唯一例外是 `_render_abort_button` 的终止 iframe）；禁止修改 `_SESSION.trust_env = False`。
3. **禁止单方面变更后端契约**：`/api` 路径、字段名、枚举值、NDJSON 事件名与顺序；需要变更时先写清原因并与后端负责人对齐，前后端同版本发布。
4. **禁止泄露/持久化 API Key**：不写文件、不 `print`/`st.write`、不写日志、不进 URL、不进 git；只在 `ss["zhipu_api_key"]` 与请求头之间流转。
5. **禁止破坏以下不变量**：
   - 同一 Skill Net 面板只允许一条 `final`：`_write_final` 按 `net_id` 原地更新；`skill_net` 面板（`cards.skill_net_panel_html`）不渲染产出正文（否则同屏两份答案）。
   - chat 视图渲染顺序：先 `_render_worktop` + 全部历史 → 防遮挡垫片（240px）→ `_render_input_dock()`（必须最后）→ 消费 `pending_execute` → `st.rerun()`。**不得把 dock 挪到历史消息之前/中间**，否则悬浮定位 CSS 失效。
   - 执行锁时序：置锁（`begin_executing` / 预置 `is_executing`）必须发生在 dock 渲染之前；`pending_execute` 的消费必须在 dock 渲染之后。
   - `styles.py` 中 dock 的**定位声明冻结**：`:has` 双条件 + `position: fixed` + `padding-left: 264px` + 反向复位空壳，这一段注释写着「四次修复定稿版，绝不动定位」，只允许改颜色/阴影等视觉属性。
   - `_handle_send` 内部**不得 `st.rerun()`**（否则浏览器里残留的输入值会在下一轮重复提交，造成历史双写）；`st.rerun()` 只能在外层发送分支 / 确认分支里调。
   - 产物按钮 key 防撞：`_render_artifact_list` 的 `used` 去重 + `render_message(msg, msg_key=...)` 的消息级前缀 + `_render_chat_view` 传入 `_mi`，三者共同防止 `StreamlitDuplicateElementKey` 炸整页，不能简化掉。
6. **Streamlit 平台硬规则**（违反必炸或行为错乱）：
   - **widget 实例化后不能写它的 key**。正确做法：`on_change` 回调（`_on_nav_change`、`_on_draft_change`、`_on_send_click`、`_on_remove_upload`）里写；或使用「先写标志 → 下次 run 实例化前 pop」的 `pending_nav` / `show_rename_*` 模式；或轮换 key（`input_prefill` 触发 `chat_input_kid += 1`）。
   - **`@st.dialog` 是装饰器**，不能 `with dialog_fn():`；弹窗渲染统一在任务列表循环外（先置 `show_*` 标志再 `rerun`）。
   - **带 `key` 的 `selectbox` 必须显式传 `index`**（dock 模型下拉、设置页模型下拉），否则首次渲染显示的是列表第一项而非 `session_state` 预设值。
   - **`st.markdown` 注入的 `<script>` 不会执行**；需要 JS 交互一律 `streamlit.components.v1.components.html`（iframe 内用 `window.parent` 操作主文档），如 `_render_abort_button` / `_scroll_to_bottom` / `_stick_to_bottom` / `_render_select_watchdog`。
   - **文件上传重置**：不要在渲染过程中直接写 `chat_uploader` 的 key；发送时由回调物化字节快照 → `pop("chat_uploader")` 重置 → 清空 `uploaded_excluded`。
   - **不要给同一渲染遍生成重复的 widget key**（尤其循环/列表里的按钮），必要时带序号或消息级前缀。
7. **禁止破坏 3D 组件约定**（`skill_net_3d.py` + `snet_comp/index.html`）：
   - iframe 内不放置同步 `<script src>`，只用异步逐源降级加载器（npmmirror → BootCDN，单源 12s 超时）。
   - 依赖版本锁定：`three 0.160.0`、`3d-force-graph 1.73.5`、`tween.js 18.6.4`（升级前必须实机验证，1.70 与 r160 不兼容）。
   - 保留三层降级（3D → ECharts 2D 力导向 → 纯 CSS 流水线）与 20s 看门狗；保留挑选完成 18s 看门狗（`_render_select_watchdog`）。
   - 保留页内样式地基：`html,body{height:100%!important}` + `#snet3d-wrap{position:fixed;...}`；保留断点续播协议 `window.parent.__skillNetAnim`、挑选完成 `window.parent.__skillNetSelectDone`、手动挑选的 `?pick=` 回传。
   - 深空配色只属于 iframe 内部；外层 Streamlit 页面是水彩绿主题，两者不要混。
   - 保留 `render_skill_net_3d(...)` 的返回语义（新入库技能 id 列表，用于「🆕 新技能已加入网络」提示）。
8. **禁止删除或修改历史回归注释**：代码里大量「2026-09-27 修复……」「铁律」「死命令」注释是踩坑记录与约束来源；修新 bug 时请**追加**注释说明原因，不要删旧注释。
9. **禁止提交运行时产物**：`tasks/`、`chroma_db/`、`tmp/`、`cache/`、`__pycache__/`、`*.pyc`、`.env`、`*.key`、任何包含 API Key 的文件。

---

## 7. 历史踩坑清单（写代码时的回归底线）

| 曾经的现象 | 根因 | 现在的约束 |
| --- | --- | --- |
| 执行中还能继续输入/发送 | 锁生效晚于 dock 渲染 | 置锁必须在 dock 渲染前；`pending_execute` 在 dock 之后才消费 |
| 执行中切视图，执行被杀 | Streamlit 切页中断脚本 | 侧栏 `locked=is_executing or select_mode`；`resume_run`/`pending_execute` 存在即预置 `is_executing=True` |
| 同一问题同屏出现两份最终答案 | 面板渲染了产出 + final 再渲染 | 面板只渲染状态机；`_write_final` 按 `net_id` 原地更新唯一 final |
| `StreamlitDuplicateElementKey` 整页崩溃 | 两条 final 的同名产物按钮 key 相同 | `_render_artifact_list` 去重 + `msg_key` 传 `_mi` |
| 同一提交被处理两遍、历史双写 | `_handle_send` 里 `st.rerun()` 后输入值残留 | `_handle_send` 不 rerun；回调里清空输入；外层分支 rerun |
| `TypeError: "function" 对象不支持上下文管理器` | 把 `@st.dialog` 当 `with` 用 | dialog 只当装饰器，循环外统一调 |
| `widget 实例化后不可修改` 异常 | 运行中直接写 `nav_view` 等 widget key | 走回调或 `pending_nav` / 轮换 key |
| 传了附件但技能读不到文件 | 上传排在恢复/docgen 分流之后被 return 截断；或 UploadedFile 引用失效读到空字节 | 附件**先上传**；发送回调里物化字节快照；上传失败只提示不阻断链路 |
| 「继续执行未完成的任务」被增强/幻觉匹配成技能 | 裸恢复指令进了 enhance | `_is_resume_intent` 分流，直接查 `pending` 恢复 |
| 切视图再回来输入内容消失 | widget key 离开页面被清除 | `chat_draft` 普通键 + `chat_input_kid` 轮换 key |
| 切页返回滚动跳回顶部 / 上翻历史被拉回 | 滚动跟随逻辑冲突 | `__stFollow` 跟随标志 + `pendingRestore`；不要改回无条件吸底 |
| 首次打开模型下拉显示了错误模型 | 带 key 的 selectbox 没传 `index` | 显式传 `index` |
| 3D 视图白屏 | 同步 script / 版本不兼容 / CDN 失败 | 异步逐源加载 + 版本锁 + 三层降级 + 20s 看门狗 |
| 文件上传被代理劫持 502 | 系统代理拦截 `127.0.0.1` | `_SESSION.trust_env = False` |

---

## 8. 提交前自检与冒烟测试

### 8.1 静态检查

```bash
# 语法编译（仓库根目录）
python -m py_compile frontend/app.py frontend/config.py frontend/utils.py frontend/components/*.py
```

```bash
# 确认没有把运行时文件或密钥带进 git
git status --short
git diff --cached --name-only
```

### 8.2 手动冒烟清单（后端 + 前端都启动后）

- [ ] 首屏能打开；后端未启动时顶部有红色错误提示、页面不崩。
- [ ] 设置页：填 Key → 保存 → 测试连接；模型下拉默认显示正确模型。
- [ ] 对话：发一条普通需求 → 出现增强提示词卡 → 确认 → 跳 Skill Net 播挑选动画 → 自动回到对话执行 → 面板状态从待执行到完成 → 出现唯一「🧩 最终回答」。
- [ ] 强制失败场景：面板出现「🔄 重试当前步骤」「⏭️ 跳过当前步骤」，点击可续跑。
- [ ] 新任务里发「继续执行未完成的任务」：能恢复或明确提示未找到，不进入增强。
- [ ] 侧栏：新建 / 切换 / 重命名 / 删除任务（弹窗二次确认），切换后历史正确加载。
- [ ] 附件：选择合法/非法类型与超大文件（校验提示）；发送后能看到附件名。
- [ ] Skill Net 视图：3D 拖拽/缩放；「🎯 手动挑选技能」勾选 → 确认 → 回填输入框带「已选技能：」。
- [ ] 执行期间输入区、发送、导航全部禁用；「⏹ 终止执行」生效。
- [ ] 修改了样式时：dock 仍固定在视口底部、不遮挡最后一条消息、无白条叠层。

### 8.3 代码规范

- 保持现有风格：文件头 `# -*- coding: utf-8 -*-` 与模块 docstring；函数 docstring 用中文说明「做什么 + 为什么 + 边界」。
- UI 文案用简体中文；报错信息可直接展示给用户。
- 不新增全局副作用（模块级只能做常量与 `st.session_state` 的 `setdefault` 初始化，保持与现有代码一致）。
- 不删测试、不降低验收标准（仓库目前未包含前端自动化测试；若后续加入，同样遵守）。

---

## 9. Git 工作流与 PR 规范

队友通过 **分支 + PR** 贡献前端代码，`main` 保持随时可运行。

### 9.1 分支

- 永远不要直接 push 到 `main`。
- 从最新 `main` 切分支，命名：`feat/frontend-<简述>`、`fix/frontend-<简述>`、`style/frontend-<简述>`、`docs/frontend-<简述>`、`refactor/frontend-<简述>`。
- 一个分支只做一件事；改动大时拆成多个小 PR，降低评审成本。

### 9.2 提交（Commit）

- 格式：`type(scope): 摘要`，例如 `feat(frontend): 对话页支持复制最终回答`、`fix(frontend): 修复切换任务后草稿丢失`。
- 小步提交，每个 commit 可独立解释；body 里写清「改了什么 / 为什么 / 影响面」。
- 禁止提交：`.pyc`、`__pycache__`、运行时数据目录、`.env`、密钥、个人本机路径、大体积二进制文件。
- 提交前 `git pull --rebase origin main`（或 merge）保持与 `main` 同步。

### 9.3 PR（Pull Request）

- 标题：与主 commit 同格式。
- 描述必须包含：
  1. **改了什么**（文件/功能）
  2. **为什么**（问题或需求）
  3. **影响面**：是否命中 6.2 黄区 / 6.3 红区；是否涉及消息结构、session_state 键、后端契约
  4. **自测记录**：第 8.2 节清单中实际跑过的项；UI 改动附前后对比截图
  5. **回滚方式**（如有数据/接口风险）
- 至少 1 人 review 后合并；涉及后端契约、依赖变更、3D 加载链的改动需项目负责人确认。
- 合并后删除远端分支。

### 9.4 PR 描述模板

```markdown
## 改了什么
-

## 为什么
-

## 影响面（勾选）
- [ ] 仅样式 / 文案
- [ ] 交互逻辑（已读 6.2 相关代码）
- [ ] 触及消息结构或 session_state 键
- [ ] 需要后端配合（已对齐：是/否）
- [ ] 触及 3D 组件 / 加载链

## 自测
- [ ] py_compile 通过
- [ ] 冒烟：发送 → 增强确认 → 挑选动画 → 执行 → 最终回答
- [ ] 冒烟：失败重试/跳过；继续执行未完成
- [ ] 冒烟：任务切换/重命名/删除；附件上传
- [ ] 其他：

## 截图 / 备注
```

---

## 10. 速查：`app.py` 关键函数一览

| 函数 | 作用 |
| --- | --- |
| `persist_messages` / `new_msg` | 全量保存历史 / 追加一条消息并保存 |
| `begin_executing` / `end_executing` | 执行锁置位 / 复位（try/finally 保证复位） |
| `_assemble_net_answer` / `_net_done_context` | 由面板步骤组装最终回答 / 生成续跑上下文 |
| `_write_final` / `_render_final_answer` | 唯一 final 的原地写 / 渲染 |
| `_render_artifact_list` | 产物文件列表（key 去重 + 📂 打开） |
| `_make_net_msg` / `_net_mark` / `cards.skill_net_panel_html` | 建面板消息 / 更新步骤状态 / 渲染面板 |
| `run_steps` / `_run_steps_impl` | 执行一段计划流（含锁、打字机、状态条、续跑） |
| `plan_and_run` / `run_manual` / `_run_manual_impl` | 兼容直跑 / 手动模式（遗留） |
| `render_message(msg, msg_key)` | 按 `type` 渲染消息（含各状态分支） |
| `handle_confirm` | 增强词确认后的规划入口（`/api/plan` → mode 分派） |
| `_handle_send` / `_on_send_click` | 发送主流程 / 发送回调 |
| `_handle_resume_intent` / `_is_resume_intent` | 恢复链路 |
| `_render_input_dock` / `_render_abort_button` | 底部输入 dock / 执行中终止按钮 iframe |
| `_render_chat_view` / `_render_skill_net_view` / `_render_settings_view` | 三视图 |
| `_goto` / `_on_select_done` / `_consume_pick` / `_split_skill_marker` | 视图跳转 / 挑选完成 / 手动挑选回传 / 标记剥离 |
| `_stick_to_bottom` / `_scroll_to_bottom` | 智能跟随 / 强制滚底 |
| `_render_select_watchdog` | 挑选动画 18s 看门狗 |

`components/skill_net_3d.py`：`classify_skill(skill)`（按名称/描述/标签粗分 `algo / code / interview / default` 四类配色）、`render_skill_net_3d(skills, path=None, status_map=None, height=620, auto_rotate=True, select_mode=False, pick_mode=False)`（返回新入库技能 id 列表）。

---

*文档随代码演进：你新增/修改了前端约定时，请同步更新本文件对应小节，并在 PR 描述里注明。*
