# -*- coding: utf-8 -*-
"""cards.py —— 卡片 HTML 渲染（纯展示，无交互逻辑）。"""
import html


def _esc(v):
    return html.escape(str(v if v is not None else ""))


def enhance_card_html(text):
    """增强提示词确认后的展示卡。"""
    return ('<div class="sa-card"><span class="sa-h-enhanced">%s</span></div>'
            % _esc(text))


def system_bubble_html(text):
    """系统决策气泡（灰色斜体）。"""
    return '<div class="sa-system">%s</div>' % _esc(text)


def recommend_card_html(score):
    """推荐卡片的贴合度徽标。"""
    if score < 0.5:
        return ('<span class="sa-badge-err">相似度 %.2f · 低于 0.5 门槛</span>'
                % score)
    return '<span class="sa-badge-ok">相似度 %.2f</span>' % score


def skill_hit_card_html(hit):
    """检索命中的技能卡片：中文名 / 版本 / 描述 / 相似度。"""
    return (
        '<div class="sa-card">'
        '<div class="sa-h-row"><span class="sa-h-label">技能</span>'
        '<span class="sa-h-enhanced">%s <small style="color:#6C7A72;">v%s · ID: %s</small></span></div>'
        '<div class="sa-h-row"><span class="sa-h-label">描述</span>'
        '<span class="sa-h-original">%s</span></div>'
        '<div class="sa-h-meta">%s</div>'
        '</div>'
    ) % (
        _esc(hit.get("name", "")),
        _esc(hit.get("version", "")),
        _esc(hit.get("skill_id", "")),
        _esc(hit.get("description", "")),
        recommend_card_html(float(hit.get("score", 0))),
    )


def skill_result_meta_html(res):
    """技能执行结果卡（解压/资源/清理状态部分；回答正文用 Markdown 另行渲染）。"""
    parts = ['<div class="sa-card">']
    parts.append(
        '<div class="sa-h-row"><span class="sa-h-label">技能</span>'
        '<span class="sa-h-enhanced">%s</span></div>' % _esc(res.get("skill_id", "")))
    if res.get("extracted"):
        files = "、".join(res.get("files") or []) or "（空）"
        parts.append('<div class="sa-h-row"><span class="sa-h-label">解压</span>'
                     '<span class="sa-h-original">📦 会话级临时目录 · 第一层文件：%s</span></div>'
                     % _esc(files))
    elif res.get("reason"):
        parts.append('<div class="sa-h-row"><span class="sa-h-label">解压</span>'
                     '<span class="sa-h-original">%s</span></div>' % _esc(res["reason"]))
    if res.get("resource_excerpt"):
        parts.append('<div class="sa-h-row"><span class="sa-h-label">资源</span>'
                     '<span class="sa-h-original">%s</span></div>'
                     % _esc(str(res["resource_excerpt"]).replace("\n", " ")[:150]))
    if res.get("cleaned"):
        parts.append('<div class="sa-h-meta"><span class="sa-badge-ok">🧹 临时资源已清理</span></div>')
    else:
        parts.append('<div class="sa-h-meta"><span class="sa-badge-err">⚠️ 临时目录未能完全删除</span></div>')
    if res.get("error"):
        parts.append('<div class="sa-h-meta"><span class="sa-badge-err">执行出错：%s</span></div>'
                     % _esc(res["error"][:150]))
    parts.append("</div>")
    return "".join(parts)


def draft_card_html(draft):
    """技能草稿预览卡（确认前不落盘）。"""
    return (
        '<div class="sa-card">'
        '<div class="sa-h-row"><span class="sa-h-label">名称</span>'
        '<span class="sa-h-enhanced">%s</span></div>'
        '<div class="sa-h-row"><span class="sa-h-label">标识</span>'
        '<span class="sa-h-original">skill_id: %s</span></div>'
        '<div class="sa-h-row"><span class="sa-h-label">描述</span>'
        '<span class="sa-h-original">%s</span></div>'
        '<div class="sa-h-row"><span class="sa-h-label">触发</span>'
        '<span class="sa-h-original">%s</span></div>'
        '<div class="sa-h-meta"><span>标签：%s</span></div>'
        '</div>'
    ) % (
        _esc(draft.get("name", "")),
        _esc(draft.get("skill_id", "")),
        _esc(draft.get("description", "")),
        _esc(draft.get("when_to_use", "")),
        _esc("、".join(draft.get("tags") or [])),
    )


# ============ Skill Net 任务流转面板 ============
_NET_ICON = {"pending": "⚪", "running": "🟡", "done": "🟢",
             "failed": "🔴", "skipped": "⏭️"}
_NET_TEXT = {"pending": "待执行", "running": "执行中", "done": "已完成",
             "failed": "失败", "skipped": "已跳过"}
_NET_MODE = {"plan": "自主规划", "single_fallback": "规划降级 · 单技能",
             "direct": "无匹配 · 直答", "manual": "手动指定",
             "steps": "指定计划", "resume": "失败续跑"}


def skill_net_panel_html(net):
    """Skill Net 任务流转面板（纯状态机：步骤状态 + 错误摘要）。

    最终回答唯一由 final 消息承载（assemble_answer 已按序拼接全部步骤产出），
    面板绝不渲染产出正文——否则单步任务面板产出与 final 消息内容相同，
    同屏出现两份最终答案。

    net: skill_net 消息 dict（mode/steps/status/note/answer/elapsed_total），
    steps 每项：{step, skill_id, name, sub_task, state, elapsed, answer, error}。
    状态图标：⚪待执行 🟡执行中 🟢已完成(耗时) 🔴失败 ⏭️已跳过。
    """
    steps = net.get("steps") or []
    mode = net.get("mode", "plan")
    status = net.get("status", "running")
    status_text = {"running": "执行中", "done": "已完成",
                   "failed": "失败"}.get(status, str(status))
    head = "%s · %d 步 · %s" % (_NET_MODE.get(mode, str(mode)),
                                len(steps), status_text)
    if net.get("elapsed_total") is not None:
        head += " · 总耗时 %.1fs" % float(net["elapsed_total"])
    parts = ['<div class="sa-card sa-net">',
             '<div class="sa-h-row"><span class="sa-h-label">🎯 Skill Net</span>'
             '<span class="sa-h-enhanced">%s</span></div>' % _esc(head)]
    if net.get("note"):
        parts.append('<div class="sa-h-meta">ℹ️ %s</div>' % _esc(net["note"]))
    total = len(steps)
    for s in steps:
        state = s.get("state", "pending")
        icon = _NET_ICON.get(state, "⚪")
        tail = ""
        if state == "done" and s.get("elapsed") is not None:
            tail = "（耗时 %ss）" % s["elapsed"]
        elif state == "failed" and s.get("error"):
            tail = "（%s）" % str(s["error"])[:60]
        st_txt = _esc(_NET_TEXT.get(state, str(state)))
        # 执行中状态：CSS 动态省略号（跳动的「执行中...」）+ 脉冲卡片由样式层实现
        if state == "running":
            st_txt = '<span class="sa-ellip">%s</span>' % st_txt
        parts.append(
            '<div class="sa-net-step sa-net-%s">%s 步骤 %d/%d ·【%s】· %s%s'
            '<div class="sa-net-sub">子任务：%s</div></div>'
            % (_esc(state), icon, int(s.get("step", 0) or 0), total,
               _esc(s.get("name") or s.get("skill_id", "")),
               st_txt, _esc(tail),
               _esc(s.get("sub_task", ""))))
    # 不渲染各步骤产出正文：最终回答唯一由 final 消息承载，
    # 否则单步任务面板产出与 final 内容完全相同 → 同屏两份答案。
    parts.append("</div>")
    return "".join(parts)
