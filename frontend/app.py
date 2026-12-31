# -*- coding: utf-8 -*-
"""app.py —— Nexus 前端主程序（纯展示与交互层）。

架构约束（前后端分离）：
- 本文件**不含任何 chromadb / openai 依赖**，不读写 skills/ tasks/ chroma_db/；
- 一切业务（增强/检索/执行/草稿/存档/持久化）通过 utils.py 请求后端 FastAPI；
- 智谱 API Key 仅存于 st.session_state，每次请求经 X-Zhipu-Key 请求头传给后端；
- Skill Net 链路「计划先行」：utils.plan 同步拿计划（/api/plan，存档唯一
  发生点）-> utils.execute_stream 持计划分段流式执行（/api/execute + steps），
  实时渲染「Skill Net 任务流转面板」（纯状态机，最终回答由 final 消息
  唯一承载，面板不重复渲染产出正文）；步骤失败即停，
  面板渲染 [🔄 重试当前步骤] / [⏭️ 跳过当前步骤] 按钮，续跑携带前序产出
  精炼上下文（done_context/start_index 对齐原计划编号）。

消息类型机（st.session_state["messages"]，结构由前端定义、后端原样存取）：
    text / system / enhance(pending|confirmed|cancelled) /
    recommend(pending|answered，遗留卡片，新流程不再产生) /
    skill_net(running|done|failed，Skill Net 流转面板) /
    skill_offer(pending|drafting|declined|opened) /
    skill_draft(draft_ready|editing|saved) / skill_result
"""
import os
import re
import sys
import time
import uuid

# —— 启动引导：把 nexus/ 项目根加入 sys.path（streamlit run 时 sys.path[0]=frontend/） ——
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

import json

import streamlit as st

from frontend import utils
from frontend.components import cards
from frontend.components.sidebar import render_sidebar, VIEW_TO_NAV
from frontend.components.styles import PAGE_CSS
from frontend.config import (AVAILABLE_GLM_MODELS, BACKEND_BASE_URL,
                             DEFAULT_GLM_MODEL, UPLOAD_ALLOWED_EXTS,
                             UPLOAD_MAX_COUNT, UPLOAD_MAX_SIZE)

st.set_page_config(page_title="Nexus", page_icon="🌿", layout="wide")
st.markdown(PAGE_CSS, unsafe_allow_html=True)

ss = st.session_state

# ============ 全局状态初始化 ============
ss.setdefault("zhipu_api_key", "")
ss.setdefault("model", DEFAULT_GLM_MODEL)

backend_error = ""
if "tasks" not in ss:
    try:
        ss["tasks"] = utils.get_tasks()["tasks"]
    except utils.NexusAPIError as e:
        ss["tasks"] = []
        backend_error = e.message
if not ss["tasks"] and not backend_error:
    try:
        ss["tasks"] = utils.get_tasks()["tasks"]
    except utils.NexusAPIError as e:
        ss["tasks"] = []
        backend_error = e.message
if ss.get("active_task_id") not in [t["task_id"] for t in ss["tasks"]]:
    if ss["tasks"]:
        ss["active_task_id"] = ss["tasks"][0]["task_id"]
    elif not backend_error:
        t = utils.create_task()
        ss["tasks"] = utils.get_tasks()["tasks"]
        ss["active_task_id"] = t["task_id"]
if "messages" not in ss and ss.get("active_task_id"):
    try:
        ss["messages"] = utils.load_history(ss["active_task_id"])["messages"]
    except utils.NexusAPIError:
        ss["messages"] = []


def persist_messages():
    """当前任务聊天历史全量推送后端落盘（失败仅提示，不阻断）。"""
    try:
        utils.save_history(ss["active_task_id"], ss["messages"])
    except utils.NexusAPIError:
        pass


def new_msg(role, mtype, **kw):
    """向当前任务追加一条消息（即时持久化）并返回它。"""
    msg = {"id": uuid.uuid4().hex[:8], "role": role, "type": mtype}
    msg.update(kw)
    ss["messages"].append(msg)
    persist_messages()
    return msg


def active_task():
    return next(t for t in ss["tasks"] if t["task_id"] == ss["active_task_id"])


# ============ 工作台全局状态与执行锁（2026-09-27 UI 大改） ============
ss.setdefault("current_view", "chat")     # 当前视图：chat / skill_net / settings
ss.setdefault("nav_view", "💬 对话")       # 侧栏导航 radio 显示值（与 current_view 同步）
ss.setdefault("task_states", {})          # task_id -> running/done（会话内存状态标记）
ss.setdefault("is_executing", False)      # 执行锁：True 时输入区/[+]/发送禁用


def begin_executing():
    """进入执行态：置锁 + 任务标记 + 注入底部锁条。

    **锁生效时序（2026-09-28 重构，修复「执行中还能输入」）**：置锁发生在
    消息渲染循环内（dock 渲染之前）——本轮 run 渲染 dock 时 locked=True，
    Streamlit 按 widget key 将 disabled=True 增量**就地更新**浏览器上
    旧 DOM 的输入区（旧 dock 立即变灰），执行本体（pending_execute 消费）
    在 dock 渲染之后才开始，全程输入区处于禁用态。
    锁条为 fixed 定位覆盖主区底部输入区；执行结束后的 st.rerun() 会以
    is_executing=False 重绘，锁条与禁用态自动消失。
    """
    ss["is_executing"] = True
    ss.setdefault("task_states", {})[ss.get("active_task_id")] = "running"
    st.markdown('<div class="sa-lock-bar"><span class="sa-lock-blink">⏳</span>'
                '技能网络正在全力运转中，请稍候...</div>',
                unsafe_allow_html=True)


def end_executing():
    """退出执行态（try/finally 保证异常中断也复位，绝不残留禁用状态）。"""
    ss["is_executing"] = False
    states = ss.setdefault("task_states", {})
    if states.get(ss.get("active_task_id")) == "running":
        states[ss["active_task_id"]] = "done"


def has_key():
    return bool(ss.get("zhipu_api_key"))


# ============ Skill Net 执行链路（计划先行 + 失败重试/跳过续跑） ============
def _assemble_net_answer(msg):
    """前端组装最终回答（与后端 assemble_answer 分节格式一致）。

    续跑场景后端 done.answer 仅含本次流步骤，故最终回答始终由前端基于
    面板全量步骤组装（只取已完成且有产出的步骤）。
    """
    answered = [s for s in msg["steps"]
                if s.get("state") == "done" and s.get("answer")]
    if not answered:
        return ""
    if len(answered) == 1:
        return answered[0]["answer"]
    parts = ["### 步骤 %d ·【%s】\n**子任务**：%s\n\n%s"
             % (s["step"], s["name"], s["sub_task"], s["answer"])
             for s in answered]
    return "\n\n---\n\n".join(parts)


def _net_done_context(msg):
    """已完成步骤产出 -> 续跑上下文（/api/execute 的 done_context 字段）。"""
    return [{"step": s["step"], "skill_id": s["skill_id"], "name": s["name"],
             "sub_task": s["sub_task"], "answer": s["answer"]}
            for s in msg["steps"] if s.get("state") == "done" and s.get("answer")]


def _render_artifact_list(artifacts, key_prefix="fa"):
    """产物文件列表（📎 文件名 + 路径 + [📂 打开]）。

    key 防撞（2026-10-21 崩溃回归）：StreamlitDuplicateElementKey 会炸掉
    整页渲染（对话框消失）。同名产物文件在不同 idx 本就不同 key；同一
    渲染遍内若仍出现重复 key（调用方复用 prefix 且同名同序号），自动
    追加序号兜底——确定性保证本函数产出的 key 绝不重复。
    """
    used = set()
    for idx, a in enumerate(artifacts or []):
        c1, c2 = st.columns([7, 1])
        c1.markdown(
            "📎 **`%s`**（.%s，%d 字符）<br><small>`%s`</small>"
            % (a.get("name", ""), a.get("ext", ""), a.get("chars", 0),
               a.get("path", "")), unsafe_allow_html=True)
        base = "%s_%d_%s" % (key_prefix, idx, a.get("name", idx))
        key, n = base, 2
        while key in used:
            key = "%s__%d" % (base, n)
            n += 1
        used.add(key)
        if c2.button("📂", key=key,
                     help="用系统默认程序打开该文件"):
            try:
                os.startfile(a.get("path", ""))
            except OSError as e:
                st.error("打开失败：%s" % str(e)[:80])


def _write_final(net_msg, artifacts=None):
    """最终回答唯一化（2026-09-30 治「两份相同答案」根治）。

    同一面板（net_id 关联）的最终回答**原地更新**而非追加——无论续跑/
    重试/跳过触发多少次执行，历史中该面板只有一条 final（内容为最新）。
    """
    for m in ss["messages"]:
        if m.get("type") == "final" and m.get("net_id") == net_msg.get("id"):
            m["content"] = net_msg["answer"]
            if artifacts:
                m["artifacts"] = artifacts
            persist_messages()
            return
    kw = {"content": net_msg["answer"], "net_id": net_msg.get("id")}
    if artifacts:
        kw["artifacts"] = artifacts
    new_msg("assistant", "final", **kw)


def _render_final_answer(answer, artifacts=None):
    with st.chat_message("assistant", avatar="🌿"):
        st.markdown("#### 🧩 最终回答")
        st.markdown(answer)
        if artifacts:
            st.markdown("**📁 本次产物文件**（已保存为真实文件，不再是裸代码）")
            _render_artifact_list(artifacts, key_prefix="fa_final")


def _make_net_msg(plan_ev, question, original=""):
    """plan 响应 -> skill_net 消息（步骤状态机初始化为 pending）。"""
    norm = []
    for s in plan_ev.get("steps", []):
        norm.append({"step": int(s.get("step", 0) or 0),
                     "skill_id": s.get("skill_id", ""),
                     "name": s.get("name") or s.get("skill_id", ""),
                     "sub_task": s.get("sub_task", ""),
                     "depends_on": list(s.get("depends_on") or []),
                     "complexity": s.get("complexity", "simple"),
                     "state": "pending", "elapsed": None,
                     "answer": "", "error": ""})
    return new_msg("assistant", "skill_net", status="running",
                   mode=plan_ev.get("mode", "plan"),
                   note=plan_ev.get("note", ""),
                   steps=norm, question=question, original=original,
                   archived=plan_ev.get("archived"))


def _net_mark(net_msg, i, state, elapsed=None, result=None):
    """按步骤序号更新面板状态机（running/done/failed）。"""
    for s in net_msg["steps"]:
        if s["step"] == i:
            s["state"] = state
            if elapsed is not None:
                s["elapsed"] = elapsed
            if result is not None:
                s["answer"] = result.get("answer", "")
                s["error"] = result.get("error", "")
            return


def _render_net(net_msg, holder):
    holder.markdown(cards.skill_net_panel_html(net_msg), unsafe_allow_html=True)


def run_steps(net_msg, question, original, holder, start_index=1,
              status_ph=None):
    """执行（或续跑）计划的一段 NDJSON 流（含执行锁）。

    执行期间 ss["is_executing"]=True：底部输入区/[＋]/[➤ 发送] 全部禁用，
    锁条覆盖主区底部；try/finally 保证异常中断也复位锁。
    status_ph：全局执行状态条占位（st.empty，可选）——progress 时先闪现
    「已交接给下一个技能」过渡（0.8s）再切「🚀 正在执行（i/N）」脉冲条；
    skill_result/done 同步收尾，关键事件自动滚动跟随。
    """
    begin_executing()
    try:
        return _run_steps_impl(net_msg, question, original, holder,
                               start_index=start_index, status_ph=status_ph)
    finally:
        end_executing()


def _exec_status_html(text, cls=""):
    """全局执行状态条 HTML（沉浸脉冲条，样式见 styles.py .sa-exec-status）。"""
    return ('<div class="sa-exec-status %s"><span class="sa-exec-ico">🚀</span>'
            '<span>%s</span></div>' % (cls, text))


def _run_steps_impl(net_msg, question, original, holder, start_index=1,
                    status_ph=None):
    """执行（或续跑）计划的一段 NDJSON 流，实时刷新 Skill Net 面板。

    - 首跑：start_index=1（面板全 pending，由 plan_and_run 建面板后调用）；
    - 续跑：start_index=失败步骤号（🔄 重试）或失败步骤号+1（⏭️ 跳过）；
      done_context 由面板状态推导（已完成步骤产出），后端注入
      [前序产出精炼] 给剩余步骤，事件编号对齐原计划。

    流式打字机（2026-09-27 性能优化）：后端每步流式产出经 delta 事件推送，
    本函数以独立容器逐字实时渲染（st.empty + markdown 追加 + 光标 ▌），
    步骤完成（skill_result）后以最终产出定稿——用户看着屏幕在动，
    感知等待时间大幅缩短。

    失败即停：失败步骤保持 failed 状态，由 render_message 渲染
    [🔄 重试当前步骤] / [⏭️ 跳过当前步骤] 按钮续跑。
    """
    remain = [s for s in net_msg["steps"] if s["step"] >= start_index]
    if not remain:
        # 无剩余步骤（如跳过最后一步）：直接组装最终回答收尾。
        # 2026-09-30 修复：被跳过的步骤必须标记 ⏭️ 已跳过——否则面板
        # 显示「待执行」却整体「已完成」，用户误以为技能被静默跳过；
        # 并提示可随时恢复续跑。
        for s in net_msg["steps"]:
            if s["step"] < start_index and s.get("state", "pending") in (
                    "pending", "failed"):
                s["state"] = "skipped"
                s.setdefault("error", "")
        net_msg["status"] = "done"
        net_msg["answer"] = _assemble_net_answer(net_msg)
        persist_messages()
        new_msg("assistant", "system",
                content="⏭️ 已跳过未执行的步骤并完成本次回答。如需补做被跳过"
                        "的子任务，可发送「继续执行未完成的任务」恢复续跑。")
        _render_net(net_msg, holder)
        if net_msg["answer"]:
            _write_final(net_msg)
            _render_final_answer(net_msg["answer"])
        return
    steps_payload = [{"skill_id": s["skill_id"], "sub_task": s["sub_task"],
                      "depends_on": list(s.get("depends_on") or []),
                      "complexity": s.get("complexity", "simple"),
                      "ref_skill_id": s.get("ref_skill_id", "")}
                     for s in remain]
    stream_box = st.container()
    stream_ph = {}      # 步骤编号 -> 打字机占位容器
    stream_buf = {}     # 步骤编号 -> 已收到的增量文本
    prev_done = False   # 本段流中是否已有步骤完成（交接闪现判定）
    try:
        for ev in utils.execute_stream(
                ss["active_task_id"], question, ss["model"], ss["zhipu_api_key"],
                original=original, steps=steps_payload,
                done_context=_net_done_context(net_msg), start_index=start_index):
            etype = ev["type"]
            if etype == "plan":
                continue    # 面板已建（plan_and_run 建面板 / 续跑复用），忽略
            if etype == "progress":
                _net_mark(net_msg, ev["i"], "running")
                _render_net(net_msg, holder)
                # 3D 网络状态追踪：正在执行
                if ev.get("skill_id"):
                    ss.setdefault("last_run_status", {})[
                        ev["skill_id"]] = "running"
                # 全局状态条：交接闪现 -> 执行中脉冲条（沉浸感知核心）
                if status_ph is not None:
                    cur = next((s for s in net_msg["steps"]
                                if s["step"] == ev["i"]), {})
                    name = cur.get("name") or cur.get("skill_id", "")
                    total = len(net_msg["steps"])
                    if prev_done:
                        status_ph.markdown(
                            '<div class="sa-exec-status sa-exec-handoff">'
                            '<span class="sa-exec-ico">🔁</span><span>'
                            '已交接给下一个技能：【%s】</span></div>' % name,
                            unsafe_allow_html=True)
                        time.sleep(0.8)     # 交接过渡明确可见
                    status_ph.markdown(
                        _exec_status_html(
                            "技能网络正在执行（%d/%d）：【%s】"
                            "<span class=\"sa-ellip\"></span>"
                            % (ev["i"], total, name)),
                        unsafe_allow_html=True)
                    _scroll_to_bottom()
            elif etype == "delta":
                # 打字机：增量文本实时追加（一个字一个字打印）
                i = ev["i"]
                if i not in stream_ph:
                    stream_ph[i] = stream_box.empty()
                    stream_buf[i] = ""
                stream_buf[i] += str(ev.get("delta", ""))
                stream_ph[i].markdown(stream_buf[i] + " ▌")
            elif etype == "skill_result":
                _net_mark(net_msg, ev["i"],
                          "failed" if ev["result"].get("error") else "done",
                          elapsed=ev.get("elapsed"), result=ev["result"])
                _render_net(net_msg, holder)
                # 3D 网络状态追踪：完成/失败
                if ev.get("skill_id"):
                    ss.setdefault("last_run_status", {})[ev["skill_id"]] = (
                        "failed" if ev["result"].get("error") else "done")
                # 打字机收尾：以最终产出定稿（失败则展示错误说明）
                i = ev["i"]
                if i in stream_ph:
                    if ev["result"].get("error"):
                        stream_ph[i].markdown("⚠️ 本步骤执行失败：%s"
                                              % ev["result"].get("error", ""))
                    else:
                        stream_ph[i].markdown(ev["result"].get("answer", ""))
                # 状态条：本步骤完成/失败定格
                if status_ph is not None:
                    cur = next((s for s in net_msg["steps"]
                                if s["step"] == i), {})
                    name = cur.get("name") or cur.get("skill_id", "")
                    if ev["result"].get("error"):
                        status_ph.markdown(
                            _exec_status_html(
                                "⚠️ 技能【%s】执行失败：%s"
                                % (name, str(ev["result"].get("error", ""))[:60]),
                                "sa-exec-warn"), unsafe_allow_html=True)
                    else:
                        el = ev.get("elapsed")
                        status_ph.markdown(
                            _exec_status_html(
                                "✅ 技能【%s】完成%s，准备交接给下一技能…"
                                % (name, ("（耗时 %ss）" % el) if el is not None
                                   else "")), unsafe_allow_html=True)
                    _scroll_to_bottom()
                prev_done = True
            elif etype == "done":
                ok = ev.get("ok")
                net_msg["status"] = "done" if ok else "failed"
                if ok:
                    # 最终回答唯一由 final 消息承载（2026-09-30 治「两份
                    # 相同答案」）：清空流内打字机定稿——步骤过程已由
                    # 面板状态机承载，内容只留 final 一份
                    for _ph in stream_ph.values():
                        _ph.empty()
                    net_msg["answer"] = _assemble_net_answer(net_msg)
                    if ev.get("elapsed_total") is not None:
                        net_msg["elapsed_total"] = ev.get("elapsed_total")
                persist_messages()
                _render_net(net_msg, holder)
                if ok and ev.get("cached"):
                    holder.markdown(cards.system_bubble_html(
                        "⚡ 命中缓存（相同需求与技能组合），已直接返回上一次"
                        "结果。技能库更新后同需求会重新执行。"),
                        unsafe_allow_html=True)
                # 状态条收尾：全部完成 / 存在失败
                if status_ph is not None:
                    if ok:
                        el = ev.get("elapsed_total")
                        status_ph.markdown(
                            _exec_status_html(
                                "✨ 全部技能执行完成%s"
                                % (("（%d 步 · 总耗时 %.1fs）"
                                    % (len(net_msg["steps"]), float(el)))
                                   if el is not None else "")),
                            unsafe_allow_html=True)
                    else:
                        status_ph.markdown(
                            _exec_status_html(
                                str(ev.get("message") or "⚠️ 执行结束"
                                    "（存在失败步骤，可在面板中🔄 重试 / "
                                    "⏭️ 跳过续跑）"),
                                "sa-exec-warn"), unsafe_allow_html=True)
                    _scroll_to_bottom()
                if not ok and ev.get("message"):
                    # 后端收尾说明（如「⏹ 已被用户终止：本次完成 N 步…」）
                    # 写入持久消息——消费段 rerun 后历史中仍可见（流内临时
                    # 渲染会被 rerun 清空，曾致终止说明闪现即逝）
                    new_msg("assistant", "system", content=str(ev["message"]))
                if ok and net_msg["answer"]:
                    # 最终回答持久化（2026-09-28）：此前只流内渲染一次，
                    # 消费段 rerun 后从界面消失（历史里只剩面板）——写入
                    # 消息历史后任何重渲染都可见
                    arts = ev.get("artifacts") or []
                    _write_final(net_msg, artifacts=arts or None)
                    _render_final_answer(net_msg["answer"], artifacts=arts)
    except utils.NexusAPIError as e:
        # 断连/超时：当前执行中的步骤置失败（可重试），按钮照常渲染
        for s in net_msg["steps"]:
            if s.get("state") == "running":
                s["state"] = "failed"
                s["error"] = str(e.message)[:200]
                # 打字机中断收尾：保留已收文本 + 中断提示
                if s["step"] in stream_ph:
                    stream_ph[s["step"]].markdown(
                        stream_buf.get(s["step"], "")
                        + "\n\n⚠️ 传输中断，可点击「重试当前步骤」续跑。")
        net_msg["status"] = "failed"
        persist_messages()
        _render_net(net_msg, holder)
        if status_ph is not None:
            status_ph.markdown(
                _exec_status_html("❌ 执行中断：%s" % str(e.message)[:80],
                                  "sa-exec-warn"), unsafe_allow_html=True)
        holder.markdown(cards.system_bubble_html("❌ " + e.message),
                        unsafe_allow_html=True)


def plan_and_run(question, original, holder):
    """持计划直跑（跳过挑选动画，供兼容与测试；确认入口已改走 handle_confirm
    的「plan -> 挑选动画 -> 返回续跑」链路）。

    直接进入执行阶段：建 Skill Net 面板消息并执行第一段流。
    """
    plan_ev = {"mode": "plan", "steps": [], "note": "", "archived": None}
    # 从 pending_plan 取计划（若有）；否则无步骤可跑（防御空转）
    pp = ss.get("pending_plan") or {}
    if pp.get("steps"):
        plan_ev = {"mode": pp.get("mode", "plan"), "steps": pp["steps"],
                   "note": pp.get("note", ""), "archived": None}
    if not plan_ev["steps"]:
        return
    ss["last_run_path"] = [s.get("skill_id", "") for s in plan_ev["steps"]]
    ss["last_run_status"] = {s.get("skill_id", ""): "pending"
                             for s in plan_ev["steps"]}
    net_msg = _make_net_msg(plan_ev, question, original=original)
    run_steps(net_msg, question, original, holder)


def run_manual(skill_ids, question, original, holder, status_ph=None):
    """手动模式（含执行锁，语义同 run_steps；路径/状态写入 3D 网络追踪）。"""
    ss["last_run_path"] = list(skill_ids or [])
    ss["last_run_status"] = {sid: "pending" for sid in (skill_ids or [])}
    begin_executing()
    try:
        return _run_manual_impl(skill_ids, question, original, holder,
                                status_ph=status_ph)
    finally:
        end_executing()


def _run_manual_impl(skill_ids, question, original, holder, status_ph=None):
    """手动模式（遗留多选卡片路径）：无面板，系统气泡 + 每步 skill_result 消息。"""
    try:
        seen_done = False
        for ev in utils.execute_stream(ss["active_task_id"], question,
                                       ss["model"], ss["zhipu_api_key"],
                                       skill_ids=skill_ids, original=original):
            etype = ev["type"]
            if etype == "progress":
                holder.markdown(cards.system_bubble_html("▶️ " + ev["message"]),
                                unsafe_allow_html=True)
                if status_ph is not None:
                    if seen_done:
                        status_ph.markdown(
                            '<div class="sa-exec-status sa-exec-handoff">'
                            '<span class="sa-exec-ico">🔁</span><span>'
                            '已交接给下一个技能，正在启动…</span></div>',
                            unsafe_allow_html=True)
                        time.sleep(0.8)
                    status_ph.markdown(
                        _exec_status_html("技能网络正在执行：%s"
                                          % str(ev.get("message", ""))[:60]),
                        unsafe_allow_html=True)
                    _scroll_to_bottom()
            elif etype == "skill_result":
                ss.setdefault("last_run_status", {})[ev.get("skill_id", "")] = (
                    "failed" if ev["result"].get("error") else "done")
                new_msg("assistant", "skill_result", skill=ev["skill_id"],
                        question=question, res=ev["result"])
                with st.chat_message("assistant", avatar="🌿"):
                    render_skill_result(ev["result"], question)
                seen_done = True
            elif etype == "done":
                icon = "✅" if ev.get("ok") else "⚠️"
                holder.markdown(cards.system_bubble_html(
                    icon + " " + ev.get("message", "")), unsafe_allow_html=True)
                if status_ph is not None:
                    status_ph.markdown(
                        _exec_status_html(
                            ("✨ 全部技能执行完成" if ev.get("ok")
                             else "⚠️ 执行结束（存在失败步骤）"),
                            "" if ev.get("ok") else "sa-exec-warn"),
                        unsafe_allow_html=True)
                    _scroll_to_bottom()
    except utils.NexusAPIError as e:
        holder.markdown(cards.system_bubble_html("❌ " + e.message),
                        unsafe_allow_html=True)
        if status_ph is not None:
            status_ph.markdown(
                _exec_status_html("❌ 执行中断：%s" % str(e.message)[:80],
                                  "sa-exec-warn"), unsafe_allow_html=True)


# ============ 消息渲染 ============
def render_skill_result(res, question):
    st.caption("技能「%s」执行结果 · 需求：%s"
               % (res.get("skill_id", ""), str(question)[:60]))
    st.markdown(cards.skill_result_meta_html(res), unsafe_allow_html=True)
    if res.get("answer"):
        st.markdown("**🤖 技能回答**")
        st.markdown(res["answer"])


# ============ 文档生成卡片（2026-09-29 自主文档生成） ============
_DOC_LABELS = {"requirements": "需求文档", "design": "设计文档",
               "api": "API 文档", "manual": "使用手册", "report": "项目报告"}


def _handle_docgen_intent(text):
    """【已停用 2026-09-30】文档生成意图分流。

    用户拍板：文档生成不再拦截发送链路——「生成文件」作为普通子任务
    走统一规划（增强 -> 分解 -> 检索绑定文档类技能 -> 执行 -> 工件
    落盘），全程无人工干预。本函数不再被 _handle_send 调用，仅保留
    供未来手动入口参考；历史 docgen 卡片消息的渲染不受影响。
    """
    try:
        det = utils.doc_detect(text)
    except utils.NexusAPIError:
        return False
    if not det.get("matched"):
        return False
    new_msg("assistant", "docgen", status="pending",
            original=text, doc_type=det.get("doc_type") or "requirements",
            title=det.get("title") or "未命名文档",
            outline=det.get("outline") or [], revisions=[],
            needs_source=bool(det.get("needs_source")),
            fmt=det.get("format") or "md")
    return True


def _run_docgen(msg):
    """流式生成文档：逐节消费 NDJSON 事件（section 进度 -> done 落档）。"""
    holder = st.empty()
    try:
        for ev in utils.doc_generate_stream(
                task_id=ss["active_task_id"], text=msg["original"],
                doc_type=msg["doc_type"], title=msg["title"],
                outline=msg["outline"], model=ss["model"],
                api_key=ss["zhipu_api_key"],
                needs_source=bool(msg.get("needs_source")),
                fmt=msg.get("fmt") or "md"):
            t = ev.get("type")
            if t == "stage":
                holder.info("🧠 " + str(ev.get("message")
                                         or "正在调用技能总结源文件……"))
            elif t == "stage_done":
                if ev.get("ok"):
                    holder.info("🧠 源文件总结完成（%s 技能，%d 字），"
                                "开始逐节生成……"
                                % (ev.get("skill") or "技能",
                                   ev.get("chars", 0)))
                else:
                    holder.warning("⚠️ 技能总结未产出，改用文件摘录继续……")
            elif t == "section":
                holder.info("📄 正在生成第 %d/%d 节：%s"
                            % (ev.get("i", 0), ev.get("total", 0),
                               ev.get("title", "")))
            elif t == "done":
                if ev.get("ok"):
                    msg["status"] = "done"
                    msg["doc_id"] = ev["doc_id"]
                    msg["path"] = ev["path"]
                    msg["markdown"] = ev["markdown"]
                    if ev.get("docx"):
                        msg["docx"] = ev["docx"]
                else:
                    msg["status"] = "failed"
                    msg["error"] = ev.get("message", "生成失败")
    except utils.NexusAPIError as e:
        msg["status"] = "failed"
        msg["error"] = e.message
    holder.empty()
    persist_messages()
    if msg["status"] == "failed":
        new_msg("assistant", "text",
                content="❌ 文档生成失败：" + msg.get("error", ""))


def _render_docgen_card(msg):
    """文档生成卡片：pending 确认（类型/标题/大纲可改）-> 逐节生成 ->
    done（路径 + 预览 + 指令修订迭代）/ failed。"""
    mid = msg["id"]
    if msg["status"] == "pending":
        st.markdown('<span class="sa-tag">📄 文档生成（请确认类型与大纲）</span>',
                    unsafe_allow_html=True)
        st.caption("🗣 " + msg.get("original", ""))
        if msg.get("needs_source"):
            st.warning("🧠 该任务包含「总结/提炼上传文件」步骤：生成前会"
                       "先调用技能（pdf/docx/xlsx/pptx）总结源文件；"
                       "请确认已上传附件，否则无法生成。")
        fmt = st.selectbox(
            "输出格式", ["md", "docx"],
            index=(1 if (msg.get("fmt") or "md") == "docx" else 0),
            format_func=lambda x: {"md": "Markdown（.md）",
                                   "docx": "Word（.docx）"}[x],
            key="dfmt_%s" % mid)
        dtype = st.selectbox(
            "文档类型", list(_DOC_LABELS),
            index=(list(_DOC_LABELS).index(msg["doc_type"])
                   if msg.get("doc_type") in _DOC_LABELS else 0),
            format_func=lambda x: _DOC_LABELS[x], key="dt_%s" % mid)
        title = st.text_input("文档标题", value=msg.get("title", ""),
                              key="dti_%s" % mid)
        outline_txt = st.text_area(
            "大纲（每行一节，可增删改）",
            value="\n".join(msg.get("outline") or []), height=170,
            key="do_%s" % mid)
        c1, c2, _c = st.columns([1.3, 1, 6])
        if c1.button("✅ 生成文档", type="primary", key="dg_%s" % mid):
            outline = [ln.strip().lstrip("-•· ") for ln in
                       (outline_txt or "").splitlines() if ln.strip()]
            msg["doc_type"] = dtype
            msg["fmt"] = fmt
            msg["title"] = (title or "").strip() or msg.get("title", "")
            msg["outline"] = outline or msg.get("outline") or []
            msg["status"] = "generating"
            persist_messages()
            _run_docgen(msg)
            st.rerun()
        if c2.button("取消", key="dc_%s" % mid):
            msg["status"] = "cancelled"
            persist_messages()
            st.rerun()
    elif msg["status"] == "generating":
        st.markdown(cards.system_bubble_html("📄 文档生成中（逐节流式）……"),
                    unsafe_allow_html=True)
    elif msg["status"] == "done":
        n_rev = len(msg.get("revisions") or [])
        st.markdown('<span class="sa-tag">📄 文档已生成%s</span>'
                    % ("（已迭代 %d 次）" % n_rev if n_rev else ""),
                    unsafe_allow_html=True)
        st.caption("📁 已保存：%s" % msg.get("path", ""))
        if msg.get("docx"):
            st.caption("📝 Word 版本：%s" % msg.get("docx", ""))
        with st.expander("📑 查看文档内容", expanded=False):
            st.markdown(msg.get("markdown", ""))
        rev = st.text_input("修改指令（如：第三章补充示例；整体语气更正式）",
                            key="dr_%s" % mid)
        if st.button("📝 应用修改", type="primary", key="drm_%s" % mid,
                     disabled=not (rev or "").strip()):
            with st.spinner("📝 正在按指令修订文档……"):
                try:
                    r = utils.doc_revise(msg["doc_id"], rev,
                                         ss["zhipu_api_key"])
                except utils.NexusAPIError as e:
                    new_msg("assistant", "text",
                            content="❌ 文档修订失败：" + e.message)
                else:
                    msg["markdown"] = r["markdown"]
                    msg["path"] = r["path"]
                    msg["revisions"] = r.get("revisions", [])
                    persist_messages()
                    new_msg("assistant", "system",
                            content="✏️ 已按指令修订文档（第 %d 版）：%s"
                                    % (len(msg.get("revisions", [])) + 1,
                                       rev))
            st.rerun()
        for r_ in reversed(msg.get("revisions") or []):
            st.caption("· %s %s" % (r_.get("time", ""),
                                    r_.get("instruction", "")))
    else:   # cancelled / failed
        st.markdown('<div class="sa-card" style="border-left-color:#D3D1C7;">'
                    '<span class="sa-h-original">（本次文档生成已取消或未'
                    '完成，可重新描述需求再试）</span></div>',
                    unsafe_allow_html=True)


def render_message(msg, msg_key=""):
    """渲染单条消息。msg_key：本消息在历史列表中的唯一标识（用于产物
    按钮 key 前缀——根治两条 final 消息同名产物撞 Streamlit 元素 key）。"""
    avatar = "🧑" if msg["role"] == "user" else "🌿"
    with st.chat_message(msg["role"], avatar=avatar):
        t = msg["type"]

        if t == "text":
            st.markdown(msg["content"])
            atts = msg.get("attachments") or []
            if atts:
                st.caption("📎 附件：" + "、".join(str(a) for a in atts))
            if msg.get("archived") is True:
                st.caption("🗄️ 已存档至本任务向量记忆")
            elif msg.get("archived") is False:
                st.caption("🗄️ 存档失败（已静默跳过，不影响使用）")

        elif t == "final":
            # 持久化的最终回答（执行完成即写入历史，重渲染不消失）
            st.markdown("#### 🧩 最终回答")
            st.markdown(msg.get("content", ""))
            if msg.get("artifacts"):
                st.markdown("**📁 本次产物文件**（已保存为真实文件，不再是裸代码）")
                _render_artifact_list(msg.get("artifacts") or [],
                                      key_prefix="fa_hist_%s" % (msg_key or "x"))

        elif t == "system":
            st.markdown(cards.system_bubble_html(msg["content"]),
                        unsafe_allow_html=True)
            if msg.get("archived") is True:
                st.caption("🗄️ 已存档至本任务向量记忆")
            elif msg.get("archived") is False:
                st.caption("🗄️ 存档失败（已静默跳过，不影响使用）")

        elif t == "docgen":
            _render_docgen_card(msg)

        elif t == "enhance":
            if msg["status"] == "pending":
                st.markdown('<span class="sa-tag">增强提示词（可编辑）</span>',
                            unsafe_allow_html=True)
                edited = st.text_area(
                    "增强提示词", value=msg["enhanced"], height=150,
                    key="edit_%s" % msg["id"], label_visibility="collapsed")
                c_ok, c_cancel, _c = st.columns([1.2, 1, 6])
                if c_cancel.button("取消", key="cancel_%s" % msg["id"]):
                    msg["status"] = "cancelled"
                    persist_messages()
                    st.rerun()
                if c_ok.button("确认", type="primary", key="confirm_%s" % msg["id"]):
                    msg["status"] = "confirmed"
                    msg["final_text"] = (edited or "").strip() or msg["enhanced"]
                    persist_messages()
                    handle_confirm(msg)
                    st.rerun()
            elif msg["status"] == "confirmed":
                st.markdown('<span class="sa-tag">增强提示词 · 已确认</span>',
                            unsafe_allow_html=True)
                st.markdown(cards.enhance_card_html(
                    msg.get("final_text", msg["enhanced"])), unsafe_allow_html=True)
            else:   # cancelled
                st.markdown('<div class="sa-card" style="border-left-color:#D3D1C7;">'
                            '<span class="sa-h-original">（已取消本次增强）</span></div>',
                            unsafe_allow_html=True)

        elif t == "recommend":
            if msg["status"] == "pending":
                st.markdown(cards.system_bubble_html(msg["recommendation"]),
                            unsafe_allow_html=True)
                st.caption("贴合度越高，匹配越精准，建议优先勾选得分高的技能。"
                           "（⭐ = 得分接近自动执行线）")
                checks = []
                for h in msg["cards"]:
                    star = " ⭐" if h["score"] >= 0.4 else ""
                    label = "【%s】（贴合度：%.2f）%s" % (h["name"], h["score"], star)
                    checks.append(st.checkbox(
                        label, key="chk_%s_%s" % (msg["id"], h["skill_id"])))
                selected = [h for h, checked in zip(msg["cards"], checks) if checked]
                btn_label = ("🚀 执行选中的 %d 个技能" % len(selected)
                             if len(selected) > 1 else "🚀 执行选中的技能")
                if st.button(btn_label, key="exec_%s" % msg["id"], type="primary",
                             use_container_width=True):
                    if not selected:
                        st.warning("请先勾选至少一个技能。")
                    else:
                        new_msg("assistant", "system",
                                content="👤 已勾选 %d 个技能，开始按得分顺序串行执行：%s"
                                        % (len(selected),
                                           "、".join("【%s】" % h["name"]
                                                    for h in selected)))
                        msg["status"] = "answered"
                        msg["choice"] = [h["skill_id"] for h in selected]
                        persist_messages()
                        begin_executing()   # 置锁先行：本轮 dock 渲染即禁用
                        ss["pending_execute"] = {
                            "kind": "manual",
                            "skill_ids": [h["skill_id"] for h in selected],
                            "question": msg["question"], "original": ""}
                if st.button("❌ 算了，请 AI 直接回答",
                             key="direct_%s" % msg["id"], use_container_width=True):
                    new_msg("assistant", "system",
                            content="👤 已选择由通用模型直接回答。")
                    with st.spinner("🤖 正在生成回答……"):
                        answer_or_error(msg["question"])
                    msg["status"] = "answered"
                    msg["choice"] = "direct"
                    persist_messages()
                    st.rerun()
            else:   # answered：灰色历史
                choice = msg.get("choice")
                handled = ("已串行执行 %d 个技能" % len(choice)
                           if isinstance(choice, list) else "已由通用模型回答")
                st.markdown(cards.system_bubble_html(
                    "%s（已处理：%s）" % (msg["recommendation"], handled)),
                    unsafe_allow_html=True)

        elif t == "skill_offer":
            if msg["status"] == "pending":
                st.markdown(cards.system_bubble_html(
                    "💡 发现当前技能库中没有与您需求高度匹配的技能。"
                    "您需要我针对这个话题，帮您创建一个专属的个性化技能吗？"
                    "这样以后遇到类似问题，我就能自动帮您搞定啦！"),
                    unsafe_allow_html=True)
                c1, c2 = st.columns(2)
                if c1.button("✨ 帮我创建这个技能", key="mk_%s" % msg["id"],
                             type="primary", use_container_width=True):
                    msg["status"] = "drafting"
                    persist_messages()
                    with st.spinner("✨ 正在为您设计技能草稿……"):
                        try:
                            draft = utils.generate_skill_draft(
                                msg["original"], msg["question"],
                                msg["model"], ss["zhipu_api_key"])["draft"]
                        except utils.NexusAPIError as e:
                            new_msg("assistant", "text",
                                    content="❌ 草稿生成失败：" + e.message)
                        else:
                            new_msg("assistant", "skill_draft", status="draft_ready",
                                    draft=draft, offer_id=msg["id"])
                    st.rerun()
                if c2.button("❌ 不用了，只回答这次", key="skip_%s" % msg["id"],
                             use_container_width=True):
                    msg["status"] = "declined"
                    persist_messages()
                    st.rerun()
            elif msg["status"] == "drafting":
                st.markdown(cards.system_bubble_html("✨ 正在为您设计技能草稿……"),
                            unsafe_allow_html=True)
            elif msg["status"] == "declined":
                st.markdown(cards.system_bubble_html("（已跳过技能创建）"),
                            unsafe_allow_html=True)
            else:
                st.markdown(cards.system_bubble_html(
                    "（已进入技能创建流程，见下方草稿）"), unsafe_allow_html=True)

        elif t == "skill_draft":
            d = msg["draft"]
            st.markdown('<span class="sa-tag">🧬 技能草稿（确认前不会写入技能库）</span>',
                        unsafe_allow_html=True)
            if msg["status"] == "draft_ready":
                st.markdown(cards.draft_card_html(d), unsafe_allow_html=True)
                with st.expander("查看 SKILL.md 正文草稿"):
                    st.markdown(d["body"])
                c1, c2, _c = st.columns([1.6, 1.2, 5])
                if c1.button("✅ 确认并保存技能", key="save_%s" % msg["id"],
                             type="primary"):
                    with st.spinner("💾 正在写入技能库并重建索引……"):
                        try:
                            r = utils.save_skill(d, ss["zhipu_api_key"])
                        except utils.NexusAPIError as e:
                            st.error("保存失败：" + e.message)
                        else:
                            msg["status"] = "saved"
                            persist_messages()
                            new_msg("assistant", "system",
                                    content="🎉 新技能已入库，下次我可以自动调用它了！"
                                            "（已重新索引 %d 个技能，失败 %d 个）"
                                            % (r["indexed_count"], len(r["errors"])))
                            st.rerun()
                if c2.button("📝 修改草稿", key="editd_%s" % msg["id"]):
                    msg["status"] = "editing"
                    persist_messages()
                    st.rerun()
            elif msg["status"] == "editing":
                st.caption("skill_id（已校验唯一，只读）：%s" % d["skill_id"])
                name_e = st.text_input("名称", value=d["name"], key="dn_%s" % msg["id"])
                desc_e = st.text_area("描述", value=d["description"], height=80,
                                      key="dd_%s" % msg["id"])
                wtu_e = st.text_area("触发场景（when_to_use）", value=d["when_to_use"],
                                     height=60, key="dw_%s" % msg["id"])
                tags_e = st.text_input("标签（用顿号或逗号分隔）",
                                       value="、".join(d["tags"]),
                                       key="dt_%s" % msg["id"])
                body_e = st.text_area("SKILL.md 正文", value=d["body"], height=200,
                                      key="db_%s" % msg["id"])
                c1, c2, _c = st.columns([1.4, 1, 5])
                if c1.button("✅ 保存修改", key="dsave_%s" % msg["id"], type="primary"):
                    d["name"] = name_e.strip() or d["name"]
                    d["description"] = desc_e.strip()
                    d["when_to_use"] = wtu_e.strip() or d["when_to_use"]
                    d["tags"] = [x.strip() for x in re.split(r"[、,，]", tags_e)
                                 if x.strip()]
                    d["body"] = body_e
                    msg["status"] = "draft_ready"
                    persist_messages()
                    st.rerun()
                if c2.button("取消编辑", key="dcancel_%s" % msg["id"]):
                    msg["status"] = "draft_ready"
                    persist_messages()
                    st.rerun()
            elif msg["status"] == "saved":
                st.markdown('<div class="sa-card" style="border-left-color:#97C459;">'
                            '<span class="sa-h-enhanced">🎉 技能「%s」已入库'
                            '（skill_id: %s），已被索引，可被自动调度。</span></div>'
                            % (d["name"], d["skill_id"]), unsafe_allow_html=True)

        elif t == "skill_net":
            # Skill Net 任务流转面板（执行中/已完成/失败三种历史形态统一渲染）
            st.markdown(cards.skill_net_panel_html(msg), unsafe_allow_html=True)
            if msg.get("archived") is True:
                st.caption("🗄️ 已存档至本任务向量记忆")
            elif msg.get("archived") is False:
                st.caption("🗄️ 存档失败（已静默跳过，不影响使用）")
            if msg.get("status") == "failed":
                failed = next((s for s in msg.get("steps", [])
                               if s.get("state") == "failed"), None)
                if failed:
                    st.caption("步骤 %d 执行失败，可重试该步骤，或跳过后顺延执行"
                               "后续技能。" % failed["step"])
                    c1, c2 = st.columns(2)
                    retry = c1.button("🔄 重试当前步骤", type="primary",
                                      key="retry_%s_%d" % (msg["id"], failed["step"]),
                                      use_container_width=True)
                    skip = c2.button("⏭️ 跳过当前步骤",
                                     key="skipstep_%s_%d" % (msg["id"], failed["step"]),
                                     use_container_width=True)
                    if retry or skip:
                        if skip:
                            failed["state"] = "skipped"
                            failed["error"] = ""
                        next_index = (failed["step"] if retry
                                      else failed["step"] + 1)
                        msg["status"] = "running"
                        persist_messages()
                        with st.chat_message("assistant", avatar="🌿"):
                            run_steps(msg, msg.get("question", ""),
                                      msg.get("original", ""), st.empty(),
                                      start_index=next_index)
                        st.rerun()
            elif msg.get("answer"):
                st.markdown("#### 🧩 最终回答")
                st.markdown(msg["answer"])

        elif t == "skill_result":
            render_skill_result(msg["res"], msg.get("question", ""))


def answer_or_error(question):
    """通用模型直答（<0.3 / 用户选直答）；失败写错误消息不抛出。"""
    try:
        answer = utils.direct(question, ss["model"], ss["zhipu_api_key"])["answer"]
        new_msg("assistant", "text", content=answer)
    except utils.NexusAPIError as e:
        new_msg("assistant", "text", content="❌ 回答失败：" + e.message)


def handle_confirm(msg):
    """Skill Net 自主规划调度（确认增强词后的唯一入口）。

    计划先行：/api/plan 同步规划（存档唯一发生点）-> mode 分派：
    - plan / single_fallback：暂存 pending_plan + 跳转 Skill Net 播
      「技能挑选动画」（星空逐个圈选本次所需技能，序列=计划 steps，
      与实际执行完全一致）；播毕由隐藏按钮回调自动返回对话续跑；
    - direct：直答短路（text 消息 + skill_offer 技能自生长邀请）——低分/
      规划者判定/库空/规划失败兜底统一走这里，完成「回答 -> 询问 ->
      生成 -> 入库」完整闭环，**不跳转**；
    - error / 规划网络异常：保留需求上下文并追加创建邀请，绝不卡死。
    """
    question = msg["final_text"]
    original = msg.get("original", "")
    # 手动挑选回填（2026-09-30）：restrict 两条来源——enhance 消息挂载
    # （挑选->回填->发送链路）或 pending_restrict（遗留直传路径）
    restrict = msg.pop("restrict_ids", None) or ss.pop("pending_restrict",
                                                       None)
    try:
        with st.spinner("🧠 正在规划任务（Planner 编排执行计划）……"):
            resp = utils.plan(ss["active_task_id"], question, original,
                              ss["model"], ss["zhipu_api_key"],
                              restrict_ids=restrict)
    except utils.NexusAPIError as e:
        # HTTP 层失败（后端不可达/超时）：同样保留需求 + 创建邀请，不留死路
        new_msg("assistant", "text",
                content="⚠️ 暂时无法完成技能规划：%s\n\n"
                        "您也可以先为此需求创建一个专属技能。" % e.message)
        new_msg("assistant", "skill_offer", status="pending",
                question=question, original=original, score=-1.0,
                model=ss["model"])
        return
    mode = resp.get("mode")
    if mode == "error":
        # 规划与直答兜底均失败（网络/Key 彻底不可用）：绝不卡死在报错界面——
        # 保留本次需求上下文并追加技能创建邀请（恢复后可一键生成草稿入库）
        new_msg("assistant", "text",
                content="⚠️ 暂时无法完成技能规划与回答：%s\n\n"
                        "您也可以先为此需求创建一个专属技能，服务恢复后"
                        "即可直接使用。"
                        % (resp.get("error") or "未知错误"))
        new_msg("assistant", "skill_offer", status="pending",
                question=question, original=original,
                score=resp.get("top_score", -1.0), model=ss["model"])
        return
    if mode == "direct":
        # 无匹配技能（低分 / 规划者判定 / 库空 / 规划失败直答兜底）：
        # 完整自生长闭环 = 直答 -> 技能创建邀请 -> 草稿 -> 入库（不跳转）
        new_msg("assistant", "text", content=resp.get("answer", ""),
                archived=resp.get("archived"))
        new_msg("assistant", "skill_offer", status="pending",
                question=question, original=original,
                score=resp.get("top_score", -1.0), model=ss["model"])
        with st.chat_message("assistant", avatar="🌿"):
            st.markdown(resp.get("answer", ""))
        return
    steps = resp.get("steps", [])
    if not steps:
        # 防御兜底：plan 模式但 steps 为空 -> 直答，绝不带着空计划跳转
        new_msg("assistant", "text", content=resp.get("answer", ""))
        new_msg("assistant", "skill_offer", status="pending",
                question=question, original=original,
                score=resp.get("top_score", -1.0), model=ss["model"])
        return
    # 有真实技能编排：暂存计划 + 跳 Skill Net 播挑选动画
    ss["pending_plan"] = {"mode": mode, "steps": steps,
                          "note": resp.get("note", ""),
                          "archived": resp.get("archived"),
                          "question": question, "original": original}
    ss["last_run_path"] = [s.get("skill_id", "") for s in steps]
    ss["last_run_status"] = {s.get("skill_id", ""): "pending"
                             for s in steps}
    ss["select_mode"] = True
    new_msg("assistant", "system",
            content="🎯 已规划 %d 个技能，正在 Skill Net 星空中圈选本次"
                    "所需技能，挑选完成后将自动返回对话开始执行。"
                    % len(steps))
    _goto("skill_net")
    st.rerun()


# ============ 侧边栏 ============
# 程序化跳转（[＋]/[···] 菜单等）的导航同步通道：必须在 radio（key=nav_view）
# 实例化之前写入，否则触发「widget 实例化后不可修改 session_state」异常。
pending_nav = ss.pop("pending_nav", None)
if pending_nav:
    ss["nav_view"] = pending_nav
# 执行锁预置（sidebar 渲染前）：resume_run/pending_execute 存在即处于待执行
# 态——执行入口在消息循环/消费段（晚于 sidebar 渲染），必须本轮就锁导航，
# 否则执行期间用户切换视图会中断脚本、杀死执行（真机采证确认过）
if ss.get("resume_run") or ss.get("pending_execute"):
    ss["is_executing"] = True
# 执行/挑选期间锁侧栏导航（切换视图会中断脚本、杀死执行）
render_sidebar(locked=ss.get("is_executing", False)
               or ss.get("select_mode", False))

# ============ 主区视图分发（工作台：chat / skill_net / settings） ============
if backend_error:
    st.error("⚠️ " + backend_error)


def _goto(view):
    """视图跳转（导航/[＋]/[···] 菜单共用），保留聊天会话状态。

    current_view 直接生效；nav_view（radio 的 key）经 pending_nav 在
    下一次 run 的侧边栏渲染前同步——运行中直写 widget key 是违规的。
    """
    ss["current_view"] = view
    ss["pending_nav"] = VIEW_TO_NAV[view]
    st.rerun()


# ============ 恢复意图识别（2026-09-28，防「继续执行」被增强/幻觉匹配） ============
# 与后端 planner._RESUME_HINTS 保持一致的词表；命中且剥离后无实质内容
# 才视为恢复指令（「继续优化这段代码」带具体目标，仍走正常增强链路）。
_RESUME_HINTS = ("继续", "接着", "恢复", "未完成", "上次的任务", "上次任务")
_RESUME_MIN_CONTENT = 6


def _is_resume_intent(text):
    """「继续执行未完成的任务」类裸恢复指令识别（跳过增强，走恢复链路）。"""
    t = (text or "").strip()
    if not t:
        return False
    if not any(w in t for w in _RESUME_HINTS):
        return False
    residue = t
    for w in _RESUME_HINTS:
        residue = residue.replace(w, "")
    residue = re.sub(r"[\s，。？！,.?!的了吗呢吧呀哦嗯]|执行|任务|步骤", "", residue)
    return len(residue) < _RESUME_MIN_CONTENT


def _handle_resume_intent(text):
    """恢复链路：查后端未完成计划 -> 直接续跑（绝不增强/绝不重新规划）。

    找到 -> 系统消息 + 置锁 + pending_execute（restore_steps 重建历史
    面板，start_index 从最早未完成步骤续跑，复用既有流式/重试/跳过链路）；
    没找到 -> 系统消息「未找到可恢复的任务」，绝不把这句话拿去匹配技能。
    """
    new_msg("assistant", "system",
            content="🔁 检测到恢复指令，正在查找本任务的未完成计划…")
    try:
        pp = utils.get_pending_plan(ss["active_task_id"])
    except utils.NexusAPIError as e:
        new_msg("assistant", "text",
                content="⚠️ 无法查询未完成任务：%s\n\n您也可以直接重新描述需求。"
                        % e.message)
        return
    steps = pp.get("steps") or []
    if pp.get("found") and steps:
        begin_executing()           # 置锁先行：本轮 dock 渲染即禁用
        ss["pending_execute"] = {
            "kind": "net", "mode": "resume",
            # 待执行载荷：只传未完成步骤（start_index 对齐原计划编号）
            "steps": [{"skill_id": s.get("skill_id", ""),
                       "sub_task": s.get("sub_task", ""),
                       "depends_on": list(s.get("depends_on") or []),
                       "complexity": s.get("complexity", "simple")}
                      for s in steps
                      if s.get("state") in ("pending", "running", "failed")],
            # 历史面板重建载荷：全量步骤（含已完成产出），面板状态无缝还原
            "restore_steps": [dict(s) for s in steps],
            "note": pp.get("note", ""), "archived": pp.get("archived"),
            "question": pp.get("question", ""),
            "original": pp.get("original", ""),
            "start_index": int(pp.get("start_index", 1) or 1)}
        new_msg("assistant", "system",
                content="🔁 找到未完成任务《%s》（共 %d 步，从第 %d 步继续），"
                        "正在恢复执行……"
                        % (str(pp.get("question", ""))[:40] or "（原需求）",
                           pp.get("total", len(steps)),
                           int(pp.get("start_index", 1) or 1)))
        return
    new_msg("assistant", "system",
            content="未找到可恢复的任务，请重新描述您的需求。")


def _handle_send(text, restrict_ids=None):
    """发送需求：上传附件 -> 增强 -> 确认卡片 ->（用户确认后）Skill Net 链路。

    restrict_ids（2026-09-30 手动挑选回填）：非空时随 enhance 消息挂载，
    用户点确认后 handle_confirm 读出 -> 规划只在所选技能内绑定。
    **绝不 st.rerun()**：消息渲染循环位于调用方（chat 视图）中本函数
    之后，同一 run 内直接渲染新消息——st.rerun 会让 chat_input 的值
    在浏览器清空前存活到下一 run，造成同一提交被处理两遍（历史双写）。

    附件链路（2026-09-29）：pending_attachments 由 _on_send_click 回调
    暂存（有效附件快照）——发送时先 multipart 上传到 /api/upload 落盘
    tmp/uploads/{task_id}/，拿回绝对路径后随 enhance 请求注入文件上下文
    （增强词自然覆盖「针对上传文件做 XX」）；后续 plan/execute 由后端
    自动扫描同目录逐步注入技能 Prompt（前端确认/执行链路零透传）。
    """
    attachments = ss.pop("pending_attachments", []) or []
    new_msg("user", "text", content=text,
            attachments=[(a["name"] if isinstance(a, dict)
                          else getattr(a, "name", ""))
                         for a in attachments] or None)
    if not has_key():
        new_msg("assistant", "text",
                content="尚未配置智谱 API Key，请到 ⚙️ 设置中填写后再发送需求。")
        return
    # 附件上传前置（2026-09-29 修复）：原顺序在恢复/docgen 分流之后，
    # 命中分流即 return 导致附件从未发出——「上传 PDF 并发送后文档未随
    # 提示词发出」的根因。上传落盘 tmp/uploads/{task_id}/ 后，恢复续跑
    # 与 docgen 复合生成均由后端自动扫描同目录注入，前端零透传。
    uploaded_paths = []
    if attachments:
        with st.spinner("📎 正在上传附件……"):
            try:
                r = utils.upload_files(attachments, ss["active_task_id"],
                                       ss["zhipu_api_key"])
                uploaded_paths = [f["path"] for f in r.get("files", [])]
                # 服务端预提取提示（2026-09-29）：加密/扫描件/损坏等非致命
                # 情况逐条展示——上传仍成功，但用户知道哪些文件内容受限。
                for wn in (r.get("warnings") or []):
                    new_msg("assistant", "text", content="⚠️ 附件提示：" + wn)
            except utils.NexusAPIError as e:
                # 2026-09-30 治「提交文件后无法检索和调用技能」：上传失败
                # 绝不阻断技能链路（原 return 会静默截断整个规划流程）——
                # 显式提示后继续正常增强/规划，附件缺失只是上下文降级
                new_msg("assistant", "text",
                        content="⚠️ 附件上传失败（%s）。本次将不带附件上下文"
                                "继续执行；可重发一次或检查后端服务。"
                                % e.message)
    # 恢复指令分流（2026-09-28）：「继续执行未完成的任务」类输入绝不送
    # 增强（防 GLM 把元指令幻觉成「请详细描述…」再误配技能）——直接查
    # 后端未完成计划续跑；没有可恢复任务则回系统消息引导重新描述。
    if _is_resume_intent(text):
        _handle_resume_intent(text)
        return
    # 文档生成意图分流已停用（2026-09-30 用户拍板）：「生成文件」类需求
    # 不再拦截发送链路（不跳过增强/分解、不弹文档类型确认卡）——作为
    # 普通子任务走统一规划：分解 -> 子任务级检索 -> 绑定文档类技能
    # （doc-coauthoring/docx/pdf）-> 执行 -> 工件层落盘为真实文件，
    # 全程无需用户手动干预。docgen 卡片/端点保留仅供历史消息渲染。
    with st.spinner("正在生成增强提示词……"):
        try:
            enhanced = utils.enhance(text, ss["model"],
                                     ss["zhipu_api_key"],
                                     uploaded_files=uploaded_paths
                                     or None)["enhanced"]
            new_msg("assistant", "enhance", status="pending",
                    enhanced=enhanced, original=text, model=ss["model"],
                    attachments=uploaded_paths or None,
                    restrict_ids=list(restrict_ids) if restrict_ids else None)
        except utils.NexusAPIError as e:
            new_msg("assistant", "text", content="❌ 增强失败：" + e.message)


def _render_worktop(title, subtitle, running):
    """主区顶部标题栏：状态点 + 任务标题 + [···] 更多选项菜单。"""
    dot = "run" if running else "idle"
    c_title, c_more = st.columns([9, 0.55], vertical_alignment="center")
    c_title.markdown(
        '<div class="sa-worktop"><span class="sa-worktop-dot %s"></span>'
        '<span class="sa-worktop-title">🌿 %s</span>'
        '<span class="sa-worktop-sub">%s</span></div>'
        % (dot, title, subtitle), unsafe_allow_html=True)
    with c_more:
        with st.popover("···", use_container_width=True):
            if st.button("🌐 前往技能空间", use_container_width=True):
                _goto("skill_net")
            if st.button("⚙️ 打开设置", use_container_width=True):
                _goto("settings")
            if st.button("🗑️ 删除此任务", use_container_width=True):
                tid = ss.get("active_task_id")
                if tid:
                    ss["show_delete_%s" % tid] = True
                    st.rerun()


def _filter_uploads(ups, excluded=None):
    """附件校验纯函数（dock 渲染层与发送回调共用同一套规则，2026-09-29）。

    返回 (valid, errors)：
    - valid: [(UploadedFile, 原始索引)]（已剔除手动移除项/非法格式/超大项，
      超量时截断到 UPLOAD_MAX_COUNT）；
    - errors: 面向用户的中文提示（「暂不支持 .exe 文件」类）。
    """
    errs, valid = [], []
    excluded = set(excluded or [])
    for i, f in enumerate(ups or []):
        if i in excluded:
            continue
        name = str(getattr(f, "name", "") or "未命名文件")
        ext = os.path.splitext(name)[1].lower().lstrip(".")
        if ext not in UPLOAD_ALLOWED_EXTS:
            errs.append("暂不支持 .%s 文件：%s" % (ext or "?", name))
            continue
        if (getattr(f, "size", 0) or 0) > UPLOAD_MAX_SIZE:
            errs.append("文件超过 %dMB 上限：%s"
                        % (UPLOAD_MAX_SIZE // 1048576, name))
            continue
        valid.append((f, i))
    if len(valid) > UPLOAD_MAX_COUNT:
        errs.append("单次最多上传 %d 个附件，已忽略多余文件" % UPLOAD_MAX_COUNT)
        valid = valid[:UPLOAD_MAX_COUNT]
    return valid, errs


def _on_remove_upload(orig_index):
    """[❌ 移除] 回调：把附件原始索引记入排除表。

    绝不直写 uploader 的 widget key（实例化后不可写铁律）；排除表
    uploaded_excluded 在 dock 渲染层被 _filter_uploads 消费。
    """
    ex = list(ss.get("uploaded_excluded") or [])
    if orig_index not in ex:
        ex.append(int(orig_index))
    ss["uploaded_excluded"] = ex


def _on_send_click():
    """[发送] 回调：暂存输入并清空输入框（+ 附件快照与清空）。

    回调在本次脚本运行之前执行（widget 尚未实例化），此时修改
    ss["chat_input_text"] 合法——渲染分支里直接改会触发 Streamlit
    「widget 实例化后不可修改 session_state」异常。清空在 rerun 前
    完成，输入框不会残留旧文本。

    附件（2026-09-29）：文本非空（将要发送）时，暂存有效附件快照
    pending_attachments（与 dock 渲染同一套 _filter_uploads 规则），
    随后清空 uploader（pop key 即重置 widget，回调中操作合法）与
    排除表；文本为空则不发送也不清空（保留用户已选附件）。

    手动挑选回填（2026-09-30）：文本以「已选技能：」标记行开头时剥离
    标记并携带 input_restrict（-> pending_restrict_for_send -> 确认后
    受限规划）；正文为空则保留选择并提示补充说明。
    """
    kid = st.session_state.get("chat_input_kid", 0)
    ta_key = "chat_input_text_%d" % kid
    text = (st.session_state.get(ta_key)
            or st.session_state.get("chat_input_text") or "").strip()
    if st.session_state.get(ta_key) is not None:
        st.session_state[ta_key] = ""
    else:
        st.session_state["chat_input_text"] = ""
    st.session_state["chat_draft"] = ""      # 发送即清草稿
    restrict = st.session_state.pop("input_restrict", None)
    text, restrict = _split_skill_marker(text, restrict)
    if not text and restrict:
        # 只有标记行、无正文：保留选择，提示补充说明（不发送）
        st.session_state["input_restrict"] = restrict
        st.session_state["pending_send"] = ""
        st.toast("请补充任务说明后发送（技能选择已保留）")
        return
    st.session_state["pending_send"] = text
    if text and restrict:
        st.session_state["pending_restrict_for_send"] = restrict
    if text:
        ups = st.session_state.get("chat_uploader") or []
        valid, _errs = _filter_uploads(
            ups, st.session_state.get("uploaded_excluded"))
        if valid:
            # 物化字节快照（2026-09-30 治「文件无法被扫描」）：回调阶段
            # widget 值仍存活，立即 getvalue() 读取内容——pop uploader key
            # 之后 UploadedFile 引用可能失效，延迟到 _handle_send 再读
            # 有拿到空字节的风险（空文件上传 -> 提取为空 -> 扫描不到）
            st.session_state["pending_attachments"] = [
                {"name": f.name, "data": f.getvalue(),
                 "type": getattr(f, "type", "") or "application/octet-stream"}
                for f, _i in valid]
        st.session_state.pop("chat_uploader", None)
        st.session_state["uploaded_excluded"] = []


def _render_abort_button():
    """执行中「⏹ 终止执行」按钮（iframe 直连后端取消端点）。

    **为什么必须是 components.html iframe**：Streamlit 同步执行期间脚本
    被阻塞，普通 st.button 的点击事件要等本次 run 结束才会被处理（完全
    无效）；iframe 内脚本独立于 Streamlit 运行，点击即 fetch 后端
    /api/tasks/{id}/abort 设置终止标志 -> execute_pipeline 下一步开始前
    中断（当前 GLM 步骤完成后生效）。
    **定位**：iframe 渲染在 dock 的 c_send 列内（dock 本身 fixed 悬浮），
    按钮流内定位即与发送按钮同位——绝不能用 fixed（iframe 内 fixed
    相对自身视口，height 容器下会错位/不可见）。
    """
    import streamlit.components.v1 as components
    tid = ss.get("active_task_id") or ""
    html = (
        '<button id="saAbortBtn" class="sa-abort-btn">⏹ 终止执行</button>'
        '<script>(function(){'
        'var b=document.getElementById("saAbortBtn");'
        'b.onclick=function(){'
        'b.disabled=true;b.textContent="⏹ 终止中…";'
        'fetch("%s/api/tasks/%s/abort",{method:"POST"}).catch(function(){});'
        '};})();</script>'
        % (BACKEND_BASE_URL, tid))
    components.html(html, height=46)


def _on_draft_change():
    """输入框草稿持久化（2026-10-01 治「未发送内容切页消失」）。

    Streamlit widget 离开页面后其 key 的 session_state 会被清除——切到
    Skill Net 等视图再回来，text_area 旧值即丢。on_change 每次编辑把值
    同步到普通 key chat_draft（普通 key 跨视图存活），dock 重渲染时以
    value=chat_draft 恢复。
    """
    kid = st.session_state.get("chat_input_kid", 0)
    st.session_state["chat_draft"] = (
        st.session_state.get("chat_input_text_%d" % kid) or "")


def _render_input_dock():
    """底部悬浮输入 dock（行1 工具 + 行1.5 附件 + 行2 输入，渲染在历史消息与垫片之后）。

    行1：[＋ 技能空间] + [GLM 模型]；行1.5（2026-09-29）：📎 附件上传
    （file_uploader 白名单过滤 + 文件 chip 与 [❌ 移除]，执行/挑选期间
    禁用）；行2：[多行输入] + [发送]。
    两行同处一个 container，经 #input-container 锚点被纯 CSS 固定到
    视口底部（styles.py 双条件 :has 精确命中，绝无白条叠层）。
    发送：on_click 回调清空输入+暂存 -> 分支 _handle_send -> st.rerun()
    渲染新消息（text_area 无值残留双写问题）。
    执行锁：is_executing / select_mode（挑选动画期间跳转防误触）时全部控件 disabled。
    """
    locked = ss.get("is_executing", False) or ss.get("select_mode", False)
    with st.container():
        st.markdown('<div id="fixed-input-area"></div>', unsafe_allow_html=True)
        # 行1：＋弹出菜单（2026-09-30：挑选技能 + 添加文件整合）+ 模型选择
        c_plus, c_model = st.columns([1, 4], vertical_alignment="center")
        with c_plus:
            with st.popover("＋", disabled=locked, use_container_width=True):
                st.markdown("**添加到任务**")
                if st.button("📎 添加文件", use_container_width=True,
                             help="展开底部附件上传区（支持多文件）"):
                    ss["dock_uploader_open"] = not ss.get(
                        "dock_uploader_open", False)
                st.divider()
                if st.button("🎯 挑选技能", use_container_width=True,
                             help="进入 Skill Net 点选技能，确认后自动回填输入框"):
                    ss["manual_pick"] = True
                    _goto("skill_net")
        with c_model:
            # 必须显式传 index（2026-09-28 实证）：带 key 的 selectbox 前端
            # 首渲染取 index（未传=0=glm-4.5-flash），session_state 预设不
            # 生效（AppTest 读 Python 态会掩盖此问题）——设置页同款写法
            c_model.selectbox("模型", AVAILABLE_GLM_MODELS, key="model",
                              index=(AVAILABLE_GLM_MODELS.index(
                                  ss.get("model", DEFAULT_GLM_MODEL))
                                  if ss.get("model", DEFAULT_GLM_MODEL)
                                  in AVAILABLE_GLM_MODELS
                                  else AVAILABLE_GLM_MODELS.index(
                                      DEFAULT_GLM_MODEL)),
                              label_visibility="collapsed", disabled=locked)
        # 行1.5：附件上传（2026-09-29；2026-09-30 整合进 ＋ 菜单按需展开）
        # ——📎 添加附件（白名单由浏览器 accept 过滤 + 服务端二次校验），
        # 已选文件渲染 chip + [❌ 移除]（排除表模式，绝不直写 uploader key）
        if ss.get("dock_uploader_open", False):
            uploads = st.file_uploader(
                "📎 添加附件", type=list(UPLOAD_ALLOWED_EXTS),
                accept_multiple_files=True, key="chat_uploader",
                disabled=locked,
                help="支持 %s；单次最多 %d 个、单个不超过 %dMB，附件将随需求"
                     "直接传给对应技能处理"
                     % ("/".join(UPLOAD_ALLOWED_EXTS), UPLOAD_MAX_COUNT,
                        UPLOAD_MAX_SIZE // 1048576))
        else:
            uploads = None
        valid_atts, att_errs = _filter_uploads(uploads,
                                               ss.get("uploaded_excluded"))
        for err_msg in att_errs:
            st.error(err_msg)
        if valid_atts:
            cols = st.columns([2.8, 0.5] * len(valid_atts) + [6])
            for j, (f, orig_i) in enumerate(valid_atts):
                fname = str(f.name or "")
                shown = fname if len(fname) <= 20 else fname[:17] + "…"
                cols[2 * j].markdown(
                    '<span style="background:#EAF2EC;border-radius:8px;'
                    'padding:2px 8px;font-size:0.85rem;color:#3E7C5B;'
                    'white-space:nowrap;">📎 %s <small>（%.1f MB）</small>'
                    '</span>' % (shown, (f.size or 0) / 1048576),
                    unsafe_allow_html=True)
                cols[2 * j + 1].button(
                    "❌", key="rm_upload_%d" % orig_i,
                    help="移除附件 %s" % fname,
                    on_click=_on_remove_upload, args=(orig_i,))
        # 行2：多行输入 + 发送/终止
        # 回填（2026-09-30 手动挑选）：input_prefill 非空时轮换 text_area
        # key（新 key 首渲染 value 生效）——挑选确认后所选技能自动填入；
        # 草稿持久化（2026-10-01）：chat_draft 跨视图存活，切页不丢
        executing = ss.get("is_executing", False)
        kid = ss.get("chat_input_kid", 0)
        if ss.get("input_prefill") is not None:
            kid += 1
            ss["chat_input_kid"] = kid
            _draft = str(ss.get("chat_draft", "") or "")
            _pf = ss.pop("input_prefill")
            ss["chat_draft"] = _pf + (("\n" + _draft)
                                      if _draft.strip() else "")
        ta_key = "chat_input_text_%d" % kid
        c_text, c_send = st.columns([6, 1.1], vertical_alignment="bottom")
        with c_text:
            c_text.text_area("输入", key=ta_key, height=68,
                             value=str(ss.get("chat_draft", "") or ""),
                             on_change=_on_draft_change,
                             disabled=locked, label_visibility="collapsed",
                             placeholder=("⏳ 任务执行中，暂不能发送新消息…"
                                          if executing else
                                          "今天要做些什么？（Enter 换行，点发送提交）"))
        with c_send:
            if executing:
                # 执行中：发送按钮位置切换为「⏹ 终止执行」（iframe 直连
                # 取消端点——Streamlit 同步阻塞期间普通按钮点击无效）
                _render_abort_button()
                send_clicked = False
            else:
                send_clicked = st.button("发送", type="primary", disabled=locked,
                                         on_click=_on_send_click,
                                         use_container_width=True)
        if send_clicked:
            text = ss.pop("pending_send", "")
            if text:
                _handle_send(
                    text, restrict_ids=ss.pop("pending_restrict_for_send",
                                              None))
                st.rerun()        # 重渲染新消息（输入框已被回调清空）
            else:
                st.toast("请先输入需求内容")


def _scroll_to_bottom():
    """跟随态下强制主区滚动到底部（chat 视图每次渲染末尾调用）。

    尊重用户滚动意图（__stFollow.enabled，由 _stick_to_bottom 维护）：
    用户上翻查历史时（enabled=false）不拉回；标志不存在（组件尚未
    渲染/外部直接调用）默认贴底，保持兜底行为。
    注意：st.markdown 注入的 <script> 不会被 Streamlit 执行（React 经
    innerHTML 插入的脚本不运行），必须经 components.html 的 iframe，
    通过 window.parent 操作主文档 DOM。
    """
    import streamlit.components.v1 as components
    components.html(
        '<script>(function(){'
        'var w=window.parent;'
        'var f=w.__stFollow;'
        'if(f&&!f.enabled)return;'
        'var d=w.document;'
        'var main=d.querySelector("section[data-testid=\\"stMain\\"],.main");'
        'if(main){main.scrollTo({top:main.scrollHeight,behavior:"auto"});}'
        '})();</script>', height=0)


def _stick_to_bottom(task_id=""):
    """对话页进入即吸底（2026-09-28：消除「先顶部渲染再滚动」的跳动闪烁）。

    智能跟随（2026-09-28 晚修复「向上翻历史被拉回/卡住」滚动冲突）：
    - 跟随标志存 window.parent.__stFollow（跨 rerun 持久化，本 iframe
      销毁重建不丢）；tid 不等于当前任务时重置为跟随（切任务=回底部）。
    - 用户向上滚（wheel deltaY<0 / touchmove）→ 立即解除跟随；scroll
      距底 >160px → 解除；滚回距底 <=40px → 恢复跟随（滞回防抖动）。
    - scroll 监听只更新标志、绝不主动滚：旧版在此处调用 stick()，
      stick 自身触发的 scroll 事件再次命中旧 at-bottom 判定的 160px
      缓冲带形成正反馈，用户在缓冲带内每滚一下就被弹回底部（当时根因）。
    - MutationObserver：新内容到达仅跟随态贴底——上翻查历史不被新
      delta/重渲染打断，滚回底部附近自动恢复跟随。
    - 旧版 1.5s 无条件吸底期已废除：该窗口随每次 rerun 重放（iframe
      销毁重建 t0 重置），反复把用户拉回底部。

    位置恢复（2026-09-28 深夜修复「切页返回回顶部」回归）：切页时
    chat DOM 销毁重建、主容器 scrollTop 被浏览器钳回 0，而本函数只
    做了「不拉回」——返回对话页就停在顶部。现 scroll 监听随时记录
    f.pos；启动时若「同任务+非跟随+有记录位置+当前被重置到顶部」
    （切页返回的特征；同页 rerun 时 scrollTop 未丢、条件不成立）
    则挂起 pendingRestore，observer 在消息渲染撑出足够滚动空间后
    一次性滚回离开前的位置。用户主动滚动（wheel/touchmove）或滚回
    底部（dist<=40）即取消恢复——用户意图优先。切任务（tid 变）走
    重置分支不受影响。
    旧 observer 随本 iframe 销毁自清。
    """
    import json
    import streamlit.components.v1 as components
    tid = json.dumps(str(task_id or ""), ensure_ascii=False)
    components.html(
        '<script>(function(){'
        'var d=window.parent.document;'
        'var main=d.querySelector("section[data-testid=\\"stMain\\"],.main");'
        'if(!main)return;'
        'var w=window.parent;'
        'var tid=' + tid + ';'
        'if(!w.__stFollow||w.__stFollow.tid!==tid){'
        'w.__stFollow={tid:tid,enabled:true,pos:0};}'
        'var f=w.__stFollow;'
        'function stick(){main.scrollTop=main.scrollHeight;}'
        'if(!f.enabled&&f.pos>160&&main.scrollTop<160){f.pendingRestore=f.pos;}'
        'main.addEventListener("wheel",function(e){'
        'if(e.deltaY<0){f.enabled=false;delete f.pendingRestore;}},{passive:true});'
        'main.addEventListener("touchmove",function(){'
        'f.enabled=false;delete f.pendingRestore;},{passive:true});'
        'main.addEventListener("scroll",function(){'
        'f.pos=main.scrollTop;'
        'var dist=main.scrollHeight-main.scrollTop-main.clientHeight;'
        'if(dist>160){f.enabled=false;}'
        'else if(dist<=40){f.enabled=true;delete f.pendingRestore;}},{passive:true});'
        'var mo=new MutationObserver(function(){'
        'if(f.pendingRestore!==undefined){'
        'if(main.scrollHeight-main.clientHeight>=f.pendingRestore){'
        'main.scrollTop=f.pendingRestore;f.pos=f.pendingRestore;'
        'delete f.pendingRestore;}return;}'
        'if(f.enabled){stick();}});'
        'mo.observe(main,{childList:true,subtree:true,characterData:true});'
        'if(f.pendingRestore===undefined&&f.enabled){stick();}})();</script>',
        height=0)


def _render_chat_view():
    """对话视图：标题栏 → 聊天历史 → 防遮挡垫片 → 底部悬浮输入 dock。

    渲染顺序（死命令）：**先渲染顶部标题和全部聊天历史，输入 dock
    绝对放在最后**——悬浮 dock 的流内位置在消息之后，CSS 才能把它
    固定到视口底部且不随聊天记录滚走。
    """
    task = next((t for t in ss.get("tasks", [])
                 if t["task_id"] == ss.get("active_task_id")), None)
    running = (ss.get("is_executing", False)
               or ss.get("task_states", {}).get(
                   ss.get("active_task_id")) == "running")
    _stick_to_bottom(task["task_id"] if task else "")   # 进入/切换到对话页：从首个 delta 起持续吸底（防跳动；带 tid 供跨任务重置跟随）
    _render_worktop(
        task["name"] if task else "（无任务）",
        ("任务 · 创建于 %s · 单次输入 · 自动检索 · 卡片执行" % task["created_at"])
        if task else "",
        running)
    st.caption("💡 输入需求 → 确认增强提示词 → Skill Net 自动编排执行 → 汇总回答")
    # 1) 全部聊天历史（用户气泡/增强卡/Skill Net 卡/最终回答）
    # msg_key：消息唯一标识进产物按钮 key（2026-10-21 修复两条 final
    # 消息同名产物同序号时 StreamlitDuplicateElementKey 炸整页）
    for _mi, msg in enumerate(ss.get("messages", [])):
        render_message(msg, msg_key=_mi)
    # 1.2) 手动挑选确认（2026-09-30）：Skill Net 页勾选技能后带回——
    # pending_restrict 限定绑定范围，走 handle_confirm 完整链路
    # （受限规划 -> 挑选动画 -> 执行），流程与自动规划完全一致
    if ss.pop("pending_manual_confirm", False):
        handle_confirm({"final_text": ss.pop("pending_manual_question", ""),
                        "original": ss.pop("pending_manual_original", "")})
        return
    # 1.5) 挑选动画返回后的自动续跑：**只置锁+暂存执行参数**（pending_execute），
    #      执行本体由 dock 渲染后的消费段启动——保证执行期间前端 dock 已是
    #      本轮渲染的禁用态（旧 DOM 按 key 就地更新变灰），全程无法继续输入。
    if ss.pop("resume_run", False):
        pp = ss.pop("pending_plan") or {}
        ss["select_mode"] = False       # 防残留（任何异常路径都不卡选择态）
        if pp.get("steps"):
            plan_ev = {"mode": pp.get("mode", "plan"),
                       "steps": pp["steps"], "note": pp.get("note", ""),
                       "archived": pp.get("archived")}
            begin_executing()           # 置锁先行：本轮 dock 渲染即禁用
            ss["pending_execute"] = {
                "kind": "net",
                "mode": plan_ev["mode"], "steps": plan_ev["steps"],
                "note": plan_ev["note"], "archived": plan_ev["archived"],
                "question": pp.get("question", ""),
                "original": pp.get("original", "")}
    # 2) 防遮挡垫片：最后的回答不被悬浮输入框挡住（含附件区 dock 高度约 230px）
    st.markdown('<div style="height:240px"></div>', unsafe_allow_html=True)
    # 3) 底部悬浮输入 dock（页面最末尾）
    _render_input_dock()
    # 3.5) 执行消费段（2026-09-28 沉浸式执行重构核心）：
    #      pending_execute 在 dock **之后**消费——本轮 run 已把禁用态 dock
    #      推送到浏览器（旧 DOM 按 key 就地更新），执行期间输入区全程灰置，
    #      配合锁条/状态条呈现「系统正在全神贯注运转」。执行完毕 rerun
    #      以 is_executing=False 重绘，恢复输入区与完整历史。
    pe = ss.pop("pending_execute", None)
    if pe:
        status_ph = st.empty()      # 全局执行状态条（脉冲/交接过渡）
        holder = st.empty()
        if pe["kind"] == "net":
            net_msg = _make_net_msg(
                {"mode": pe["mode"], "steps": pe["steps"], "note": pe["note"],
                 "archived": pe.get("archived")},
                pe["question"], original=pe.get("original", ""))
            if pe.get("restore_steps"):
                # 恢复链路：用后端返回的全量步骤重建面板（保留已完成步骤
                # 的状态与产出），从 start_index 续跑——历史进度无缝还原
                net_msg["steps"] = [dict(s) for s in pe["restore_steps"]]
                for s in net_msg["steps"]:
                    s.setdefault("state", "pending")
                    s.setdefault("answer", "")
                    s.setdefault("error", "")
                    s.setdefault("elapsed")
            # 3D 网络状态追踪基线（全新计划=全 pending；恢复=还原历史状态）
            ss["last_run_path"] = [s.get("skill_id", "")
                                   for s in net_msg["steps"]]
            ss["last_run_status"] = {s.get("skill_id", ""):
                                     s.get("state", "pending")
                                     for s in net_msg["steps"]}
            run_steps(net_msg, pe["question"], pe.get("original", ""),
                      holder, start_index=int(pe.get("start_index", 1) or 1),
                      status_ph=status_ph)
        else:
            run_manual(pe["skill_ids"], pe["question"],
                       pe.get("original", ""), holder, status_ph=status_ph)
        # 编排高亮复位（2026-10-01）：执行终态后清除 last_run 跟踪——
        # 否则此后浏览 Skill Net 一直是「上次计划技能最亮、其余灰黑」
        # 的残留态；事后回看由对话页的执行面板（完整步骤/状态/耗时）承载
        ss["last_run_path"] = []
        ss["last_run_status"] = {}
        st.rerun()      # 执行结束：以解锁态重绘（历史含完整面板/最终回答）
    # 4) 每次渲染强制滚动到底部（进入任务/发消息/执行完毕后自动跟底）
    _scroll_to_bottom()


def _on_select_done():
    """挑选动画完成（隐藏按钮统一触发源：3D 组件播毕/看门狗超时兜底）。

    回调在本次脚本运行之前执行，写 nav_view/pending_nav 合法（radio 未
    实例化）。**必须双写 current_view + pending_nav**（同 _goto 模式）：
    程序化赋值 nav_view 不会触发 radio 的 on_change 回调，漏写
    current_view 会导致视图停在挑选页。
    resume_run 标志由 chat 视图消息循环后消费：取 pending_plan 启动
    第一段执行流（面板/流式/重试跳过链路完全复用，与直跑一致）。
    """
    ss["select_mode"] = False
    ss["resume_run"] = True
    _goto("chat")


def _render_select_watchdog():
    """挑选完成看门狗（不可见 iframe）：3D 组件播毕写
    parent.__skillNetSelectDone="done"，本看门狗 300ms 轮询命中后
    程序化点击隐藏按钮返回对话；18s（60×300ms）超时强制返回——
    动画库加载失败/降级/异常时兜底，绝不让用户卡在挑选界面。
    """
    import streamlit.components.v1 as components
    components.html(
        '<script>(function(){'
        'var n=0;'
        'var tm=setInterval(function(){'
        'try{'
        'var a=window.parent.document.getElementById("select-done-anchor");'
        'if(!a){return;}'
        'var vb=a.closest(\'div[data-testid="stVerticalBlock"]\');'
        'var btn=vb?vb.querySelector("button"):null;'
        'if(!btn){return;}'
        'if(n>=60||(window.parent.__skillNetSelectDone||"")==="done"){'
        'clearInterval(tm);'
        'try{console.log("[SkillNet] select done -> resume chat");}catch(e){}'
        'btn.click();'
        '}else{n++;}'
        '}catch(e){}'
        '},300);'
        '})();</script>', height=0)


def _consume_pick(picked, q, names=None):
    """declare_component 确认回传消费（2026-09-30 手动挑选）。

    组件「✅ 确认选用」回传 {pick: [skill_id], confirmed: True}——
    **回填输入框**（input_prefill 预填「已选技能：…」标记行）并暂存
    input_restrict：用户返回对话后可继续补充说明再发送，发送时标记行
    剥离、restrict 穿透到规划（绑定只在所选技能内）。返回 True 已消费。
    """
    if not (isinstance(picked, dict) and picked.get("confirmed")):
        return False
    sel = [str(x) for x in (picked.get("pick") or []) if str(x).strip()]
    if not sel:
        return False
    names = names or {}
    label = "、".join(names.get(x, x) for x in sel)
    ss["input_prefill"] = "已选技能：%s\n" % label
    ss["input_restrict"] = sel
    ss["manual_pick"] = False
    _goto("chat")
    return True


def _split_skill_marker(text, restrict):
    """剥离「已选技能：」标记行（纯函数，回调与测试共用）。

    返回 (正文, restrict_ids)：标记行存在且 restrict 非空时剥离首行并
    携带 restrict；正文为空返回 ("", restrict) 由调用方提示补充。
    """
    if text.startswith("已选技能：") and restrict:
        body = "\n".join(text.splitlines()[1:]).strip()
        return body, restrict
    return text, None


def _render_skill_net_view():
    """技能空间视图：真 3D 技能网络（安静星云 + 动态线性流水线编排）。

    执行状态追踪：last_run_path / last_run_status 由执行链路
    （plan_and_run + run_steps/run_manual）在消费 NDJSON 时维护。
    确认需求后：无关节点淡出聚焦 → 路径节点飞入线性流水线 → 深绿连线
    点亮 → 光点逐节点流转（命中呼吸灯脉冲）→ 全部完成绿色扩散波纹。
    断点续播：动画进度存 window.parent.__skillNetAnim，rerun 重建
    iframe 后从断点继续，不重头播放。
    挑选模式（select_mode）：确认提示词后自动跳入本视图，3D 星空
    逐个圈选本次所需技能（序列=计划 steps，与执行一致），播毕由
    看门狗点击隐藏按钮自动返回对话续跑（18s 超时兜底绝不卡死）。
    """
    if ss.get("select_mode"):
        # —— 挑选模式：只渲染挑选动画 + 隐藏完成按钮 + 看门狗，无干扰项 ——
        _render_worktop("技能空间 · Skill Net",
                        "🎯 正在圈选本次所需技能，完成后自动返回对话…", True)
        try:
            info = utils.list_skills()
            skills = info["skills"]
        except utils.NexusAPIError:
            skills = []
        with st.expander("🌐 Skill Net 视图", expanded=True):
            from frontend.components.skill_net_3d import render_skill_net_3d
            render_skill_net_3d(
                skills, path=ss.get("last_run_path"), status_map=None,
                select_mode=True, auto_rotate=False, height=620)
        st.caption("🎯 正在按执行计划逐个圈选技能（灰暗节点为本次不参与），"
                   "挑选完毕将自动返回对话开始执行。")
        # 隐藏完成按钮（与锚点同 container；CSS 隐藏、看门狗/组件程序化点击）
        with st.container():
            st.markdown('<div id="select-done-anchor"></div>',
                        unsafe_allow_html=True)
            st.button("✅ 挑选完成，返回执行", key="select_done",
                      on_click=_on_select_done, use_container_width=True)
            _render_select_watchdog()
        return
    _render_worktop("技能空间 · Skill Net",
                    "本地技能网络 · 3D 力导向 · 拖拽旋转/滚轮缩放", False)
    # 浏览态复位（2026-10-01）：本分支只在非执行时可达——清除上次编排
    # 残留（last_run_path/status），星云恢复全量原色；执行中的编排高亮
    # 走 select_mode 动画分支，不受影响
    if ss.get("last_run_path") or ss.get("last_run_status"):
        ss["last_run_path"] = []
        ss["last_run_status"] = {}
    if ss.get("manual_pick"):
        # —— 手动挑选模式（2026-09-30）：多选技能 -> LLM 受限分配 -> 执行 ——
        # 技能清单先取（分支在主流程 skills 赋值之前引用它——曾致
        # UnboundLocalError: skills）
        try:
            skills = utils.list_skills()["skills"]
        except utils.NexusAPIError:
            skills = []
        if not skills:
            st.warning("技能库为空或获取失败——请先扫描本地技能后再挑选。")
            if st.button("← 返回对话", key="mp_empty"):
                ss["manual_pick"] = False
                _goto("chat")
            return
        if st.button("✖ 退出挑选模式"):
            ss["manual_pick"] = False
            st.rerun()
        last = next((m for m in reversed(ss.get("messages", []))
                     if m.get("role") == "user"), None)
        q = str(last.get("content", "")).strip() if last else ""
        if not q:
            st.warning("当前任务还没有需求描述——请先返回对话发送需求，"
                       "再回来挑选技能。")
            if st.button("← 返回对话", key="mp_nop"):
                ss["manual_pick"] = False
                _goto("chat")
            return
        st.info("当前任务：%s%s" % (q[:80], "…" if len(q) > 80 else ""))
        # 确认回传消费（2026-10-01）：组件「✅ 确认选用」-> pushState 写
        # ?pick=ids + 隐藏按钮触发 rerun -> 此处读 query 回填输入框
        qp = getattr(st, "query_params", None)
        pick_raw = None
        if qp is not None:
            pick_raw = qp.get("pick")
        else:
            legacy = st.experimental_get_query_params()
            pick_raw = (legacy.get("pick") or [None])[0]
        if pick_raw:
            try:
                _ids = json.loads(str(pick_raw))
            except Exception:
                _ids = []
            if qp is not None:
                st.query_params.clear()
            else:
                st.experimental_set_query_params()
            names = {str(s.get("skill_id", "")): str(s.get("name") or sid)
                     for s in skills
                     for sid in [str(s.get("skill_id", ""))] if sid}
            if _consume_pick({"pick": _ids, "confirmed": True}, q,
                             names=names):
                return
        st.caption("勾选方式：**直接点击 3D 技能球勾选/取消**（金色高亮）。"
                   "选好后点星空顶部「✅ 确认选用」——自动返回对话并**填入"
                   "输入框**（可继续补充说明后发送，AI 将把所选技能合理分配"
                   "给任务的子任务）。")

        def _fmt(sid):
            for s in skills:
                if s.get("skill_id") == sid:
                    return "%s（%s）" % (s.get("name") or sid, sid)
            return sid

        with st.expander("🌐 Skill Net 视图（点击技能球勾选）", expanded=True):
            from frontend.components.skill_net_3d import render_skill_net_3d
            # 挑选模式固定关闭自动旋转（主流程的 auto toggle 在本分支之后
            # 才赋值——曾致第二个 UnboundLocalError: auto；且点球交互期间
            # 旋转本就影响瞄准精度）
            render_skill_net_3d(
                skills, path=ss.get("last_run_path"),
                status_map=ss.get("last_run_status"),
                auto_rotate=False, height=560, pick_mode=True)
        names = {str(s.get("skill_id", "")): str(s.get("name") or sid)
                 for s in skills for sid in [str(s.get("skill_id", ""))] if sid}
        # 隐藏回传按钮（2026-10-01）：组件确认后 pushState + JS 程序化点击
        # 本按钮触发 rerun（与挑选动画看门狗同款机制）；CSS 隐藏复用锚点
        with st.container():
            st.markdown('<div id="select-done-anchor"></div>',
                        unsafe_allow_html=True)
            st.button("✅ 技能已确认，返回对话", key="pick_done_btn",
                      on_click=lambda: None, use_container_width=True)
        c2 = st.button("✖ 取消挑选", use_container_width=True)
        if c2:
            ss["manual_pick"] = False
            st.rerun()
        return
    if st.button("← 返回对话"):
        _goto("chat")
    if st.button("🎯 手动挑选技能",
                 help="手动勾选一个或多个技能，由 AI 分配给当前任务的子任务"):
        ss["manual_pick"] = True
        st.rerun()
    try:
        info = utils.list_skills()
        skills = info["skills"]
        st.caption("技能库（全局共享）：本地 %d 个技能 · 已索引 **%d** 个"
                   % (len(skills), info.get("indexed_count", 0)))
    except utils.NexusAPIError as e:
        skills = []
        st.caption("技能库状态获取失败：%s" % e.message)
    auto = st.toggle("自动旋转", key="snet_auto")
    with st.expander("🌐 Skill Net 视图", expanded=True):
        from frontend.components.skill_net_3d import render_skill_net_3d
        new_ids = render_skill_net_3d(
            skills, path=ss.get("last_run_path"),
            status_map=ss.get("last_run_status"),
            auto_rotate=auto, height=620)
    if new_ids:
        st.toast("🆕 新技能已加入网络：%s" % "、".join(new_ids[:3]))
        st.caption("🆕 本轮识别到新入库节点（金色圆环）：%s"
                   % "、".join(new_ids))
    st.caption("💡 视觉编排：执行时未参与节点自动淡出，路径节点飞入线性流水线并点亮深绿连线，"
               "绿色光点沿线流转——灰=待执行 · 呼吸灯=正在执行 · 薄荷绿=已完成 · 淡红=失败；"
               "全部完成触发绿色扩散波纹。新技能来源：Skill Net 直答后的「创建技能」邀请"
               "（金色圆环）；扫描/重建索引用左侧 🔄 扫描本地技能。")


def _render_settings_view():
    """设置视图：Key / 默认模型（存 session_state，绝不落盘）。"""
    _render_worktop("设置", "API Key 仅存于本页会话内存，不写入任何文件", False)
    with st.container(border=True):
        st.markdown("**智谱 API 配置**")
        st.caption("仅限智谱 AI（GLM 与 embedding-3 共用同一个 Key）。")
        key_input = st.text_input("智谱 API Key",
                                  value=ss.get("zhipu_api_key", ""),
                                  type="password")
        sel_model = st.selectbox(
            "默认 GLM 模型", AVAILABLE_GLM_MODELS,
            index=(AVAILABLE_GLM_MODELS.index(ss.get("model", DEFAULT_GLM_MODEL))
                   if ss.get("model", DEFAULT_GLM_MODEL) in AVAILABLE_GLM_MODELS
                   else AVAILABLE_GLM_MODELS.index(DEFAULT_GLM_MODEL)),
            key="default_model")
        c_save, c_test = st.columns(2)
        if c_save.button("保存设置", type="primary", use_container_width=True):
            ss["zhipu_api_key"] = key_input.strip()
            ss["model"] = sel_model
            st.toast("设置已保存（仅本次会话内存）")
        if c_test.button("测试连接", use_container_width=True):
            if not key_input.strip():
                st.error("请先填写智谱 API Key。")
            else:
                try:
                    r = utils.verify_key(key_input.strip(), sel_model)
                    (st.success if r["ok"] else st.error)(r["message"])
                except utils.NexusAPIError as e:
                    st.error(e.message)
    with st.container(border=True):
        st.markdown("**使用说明**")
        st.markdown(
            "- **➕ 新建任务**：左侧栏顶部按钮，创建后自动切换到新任务的对话；\n"
            "- **任务切换**：左侧任务列表点击即切换，聊天历史自动加载"
            "（只清空 UI 状态，后端数据不动）；\n"
            "- **＋（输入区左侧）**：进入技能空间，查看 Skill Net 3D 星空；"
            "跳转不丢聊天，返回对话即恢复；\n"
            "- **执行锁**：Skill Net 执行期间输入区/[＋]/[➤ 发送] 全部禁用，"
            "完成后自动恢复。")


view = ss.get("current_view", "chat")
if view == "chat":
    _render_chat_view()
elif view == "skill_net":
    _render_skill_net_view()
else:
    _render_settings_view()
