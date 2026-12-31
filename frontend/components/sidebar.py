# -*- coding: utf-8 -*-
"""sidebar.py —— 工作台侧边栏（四区块：应用标识 / 全局导航 / 任务列表 / 底部工具）。

布局（WorkBuddy 风格，2026-09-27）：
1. 应用标识：🌿 Nexus Logo + 副标题版本号；
2. 全局导航：st.radio 切换 ss["current_view"]（chat / skill_net / settings），
   选中项高亮由 radio 自带；[+] 等其他组件也通过写 ss["nav_view"] 跳转；
3. 任务列表：[➕ 新建任务]（POST /api/tasks）+ 任务历史（GET /api/tasks），
   当前任务 primary 高亮，🟢 进行中 / ⚪ 已完成 状态图标（会话内存标记，
   后端任务无状态字段）；点击切换 -> load_history + 清空 UI 状态 + rerun
   （绝不删后端数据）；
4. 底部工具：[🔄 扫描本地技能]（全局重建索引）、[🗑️ 删除当前任务]（二次
   确认弹窗）、API Key 状态与设置入口。

交互动作通过 session_state 传递：
- ss["active_task_id"] / ss["tasks"] / ss["current_view"] 由本模块直接维护；
- ss["zhipu_api_key"] / ss["model"] 的配置入口在主区「设置」视图；
- 删除确认弹窗：点 🗑️ 仅置 ss["show_delete_{task_id}"]=True 并 rerun；
  任务列表循环结束后统一检测并渲染弹窗。**st.dialog 是装饰器**，
  只能用于装饰函数后调用（把 st.dialog(...) 当 with 上下文管理器是误用，
  会抛 TypeError: "function" 对象不支持上下文管理器协议）。
"""
import streamlit as st

from frontend import utils

# 导航项（显示文案 -> 视图值）；app.py 的视图分发与 [+] 跳转共用此映射
NAV_OPTIONS = ["💬 对话", "🌐 Skill Net", "⚙️ 设置"]
NAV_TO_VIEW = {"💬 对话": "chat", "🌐 Skill Net": "skill_net", "⚙️ 设置": "settings"}
VIEW_TO_NAV = {v: k for k, v in NAV_TO_VIEW.items()}


@st.dialog("🗑️ 删除任务")
def confirm_delete_dialog(task_id, name):
    """删除任务二次确认弹窗（后端只清理任务专属记忆，绝不动 skills/）。

    由 render_sidebar 在任务列表循环之后、检测到
    ss["show_delete_{task_id}"] 为 True 时调用（本回合渲染弹窗）；
    确认/取消两个分支都会先清除该状态再 rerun，防止弹窗残留复现。
    """
    ss = st.session_state
    st.warning(
        "将彻底删除任务「%s」：\n\n"
        "- 向量记忆集合：`task_%s_queries`\n"
        "- 聊天记录（后端 tasks/ 目录）\n\n"
        "✅ skills/ 目录与全局技能索引**不受影响**。" % (name, task_id))
    c1, c2 = st.columns(2)
    if c1.button("确认删除", type="primary", use_container_width=True):
        try:
            utils.delete_task(task_id)
        except utils.NexusAPIError as e:
            st.error("删除失败：" + e.message)
            ss.pop("show_delete_%s" % task_id, None)
            return                      # 弹窗随函数返回自动关闭，不 rerun
        ss.pop("show_delete_%s" % task_id, None)
        ss["tasks"] = utils.get_tasks()["tasks"]
        if ss.get("active_task_id") == task_id:
            tasks = ss["tasks"]
            ss["active_task_id"] = (tasks[0]["task_id"] if tasks
                                    else utils.create_task()["task_id"])
            ss["messages"] = utils.load_history(
                ss["active_task_id"])["messages"]
        st.rerun()
    if c2.button("取消", use_container_width=True):
        ss.pop("show_delete_%s" % task_id, None)
        st.rerun()


def _task_icon(task_id):
    """任务状态图标：🟢 进行中（会话内执行过/正在执行）/ ⚪ 已完成。

    后端任务无状态字段，状态为会话内存标记（ss["task_states"]），
    刷新后回落为 ⚪——仅作视觉提示，不影响数据。
    """
    ss = st.session_state
    running = (ss.get("task_states", {}).get(task_id) == "running"
               or (task_id == ss.get("active_task_id")
                   and ss.get("is_executing", False)))
    return "🟢" if running else "⚪"


def _on_nav_change():
    """导航 radio 回调：用户切换导航 -> 更新 current_view。

    （on_change 回调在脚本运行前执行，写其他 session_state 键合法；
    程序化跳转不得在运行中直接写 nav_view——widget 实例化后修改会抛
    「cannot be modified after the widget is instantiated」，须走
    ss["pending_nav"] 通道，由 app.py 在 render_sidebar 之前消费。）
    """
    st.session_state["current_view"] = NAV_TO_VIEW[
        st.session_state["nav_view"]]


@st.dialog("✏️ 重命名任务")
def rename_task_dialog(task_id, name):
    """重命名任务弹窗：默认填入当前名称，💾 保存 / ❌ 取消。

    由 render_sidebar 在任务列表循环之后、检测到
    ss["show_rename_{task_id}"] 为 True 时调用（@st.dialog 装饰器
    铁律同删除弹窗）。边界：
    - 留空/纯空格 -> 不保存，弹窗内提示「任务名称不能为空」；
    - 保存成功 -> 刷新 ss["tasks"] 并 rerun，列表立刻显示新名称；
    - 全程不改 active_task_id / messages —— 右侧对话记录绝不跳变。
    """
    ss = st.session_state
    new_name = st.text_input("任务名称", value=name,
                             key="rename_%s" % task_id, max_chars=50)
    c1, c2 = st.columns(2)
    if c1.button("💾 保存", type="primary", use_container_width=True):
        if not new_name.strip():
            st.error("任务名称不能为空")
            return                      # 留在弹窗内，不 rerun
        try:
            utils.rename_task(task_id, new_name.strip())
        except utils.NexusAPIError as e:
            st.error("重命名失败：" + e.message)
            return
        ss.pop("show_rename_%s" % task_id, None)
        ss["tasks"] = utils.get_tasks()["tasks"]
        st.toast("已重命名为「%s」" % new_name.strip())
        st.rerun()
    if c2.button("❌ 取消", use_container_width=True):
        ss.pop("show_rename_%s" % task_id, None)
        st.rerun()


def render_sidebar(locked=False):
    """渲染工作台侧边栏（四区块）。

    locked：执行中禁用导航 radio（Streamlit 同步模型下执行期间切换视图
    会中断当前脚本、杀死正在进行的执行——2026-09-28 真机采证确认）。
    程序化跳转（_goto 双写 current_view+pending_nav）不受 disabled 影响。
    """
    ss = st.session_state
    with st.sidebar:
        # ---- 区块 1：应用标识 ----
        st.markdown('<div class="sa-brand">🌿 Nexus</div>', unsafe_allow_html=True)
        st.markdown('<div class="sa-brand-sub">Skill Agent 工作台 · v1.1</div>',
                    unsafe_allow_html=True)

        # ---- 区块 2：全局导航（radio 自带选中高亮；current_view 由回调维护） ----
        st.divider()
        st.markdown('<div class="sa-nav-hint">导航</div>', unsafe_allow_html=True)
        st.radio("导航", NAV_OPTIONS, key="nav_view", on_change=_on_nav_change,
                 label_visibility="collapsed", disabled=locked)

        # ---- 区块 3：任务列表（核心） ----
        st.divider()
        st.markdown('<div class="sa-nav-hint">任务</div>', unsafe_allow_html=True)
        if st.button("➕ 新建任务", use_container_width=True, type="primary"):
            t = utils.create_task()["task"]
            ss["tasks"] = utils.get_tasks()["tasks"]
            _switch_task(t["task_id"])
            st.toast("已创建任务「%s」" % t["name"])
            st.rerun()

        for t in ss.get("tasks", []):
            is_active = t["task_id"] == ss.get("active_task_id")
            icon = _task_icon(t["task_id"])
            label = "%s %s" % (icon, t["name"])
            c_name, c_edit = st.columns([5, 0.55])
            if c_name.button(label,
                             key="sw_%s" % t["task_id"],
                             type="primary" if is_active else "secondary",
                             use_container_width=True,
                             help="创建于 %s%s"
                                  % (t["created_at"],
                                     "（当前任务）" if is_active else "")):
                if not is_active:
                    _switch_task(t["task_id"])
                    st.rerun()
            if c_edit.button("✏️", key="ren_%s" % t["task_id"],
                             help="重命名任务"):
                # 只置状态并 rerun：弹窗统一在列表循环之后渲染（@st.dialog 铁律）
                ss["show_rename_%s" % t["task_id"]] = True
                st.rerun()
        if ss.get("active_task_id"):
            st.caption("当前集合：`task_%s_queries`" % ss["active_task_id"])

        # ---- 区块 4：底部工具 ----
        st.divider()
        if st.button("🔄 扫描本地技能", use_container_width=True):
            if not ss.get("zhipu_api_key"):
                st.error("尚未配置智谱 API Key（⚙️ 设置中填写），索引向量化需要它。")
            else:
                with st.spinner("正在扫描 skills/ 并重建索引……"):
                    try:
                        r = utils.scan_skills(ss["zhipu_api_key"])
                        if r["errors"]:
                            st.warning("已索引 %d 个技能；%d 个失败：%s"
                                       % (r["indexed_count"], len(r["errors"]),
                                          "；".join(e["skill_id"]
                                                    for e in r["errors"])))
                        else:
                            st.success("✅ 扫描完成，共索引 %d 个技能"
                                       % r["indexed_count"])
                    except utils.NexusAPIError as e:
                        st.error("扫描索引失败：" + e.message)
        if st.button("🗑️ 删除当前任务", use_container_width=True,
                     disabled=not ss.get("active_task_id")):
            # 只置状态并 rerun：弹窗统一在下方渲染（@st.dialog 装饰器铁律）
            tid = ss["active_task_id"]
            name = next((t["name"] for t in ss.get("tasks", [])
                         if t["task_id"] == tid), tid)
            ss["show_delete_%s" % tid] = True
            st.session_state["_pending_delete_name"] = name
            st.rerun()
        st.divider()
        st.caption("Nexus v1.1 · 后端 %s" % "127.0.0.1:8000")

        # ---- 弹窗统一渲染（列表循环外检测；@st.dialog 装饰器铁律） ----
        # 删除确认：状态残留但任务已不存在时静默清除，不弹窗
        for t in ss.get("tasks", []):
            if ss.get("show_delete_%s" % t["task_id"]) is True:
                confirm_delete_dialog(t["task_id"], t["name"])
        # 重命名：同上，弹窗内默认填入当前名称
        for t in ss.get("tasks", []):
            if ss.get("show_rename_%s" % t["task_id"]) is True:
                rename_task_dialog(t["task_id"], t["name"])


def _switch_task(task_id):
    """切换当前任务：重载历史 + 清空临时 UI 状态（绝不删后端数据）。"""
    ss = st.session_state
    ss["active_task_id"] = task_id
    ss["messages"] = utils.load_history(task_id)["messages"]
    # 清空会话内临时 UI 状态（对话草稿等），任务执行状态标记保留
    ss.pop("chat_draft", None)
    ss["current_view"] = "chat"
    ss["pending_nav"] = "💬 对话"    # 下次 run 的 radio 实例化前消费
