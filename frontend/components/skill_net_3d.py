# -*- coding: utf-8 -*-
"""skill_net_3d.py —— Skill Net 可视化：深空星云 + 动态线性流水线编排。

视觉规范（2026-09-28 用户拍板·深空版）：
- **iframe 内部**：深空背景 #0b0f19；Three.js Points 自定义 Shader 星空
  （约 2600 颗星，白/淡蓝/淡绿三色加权，逐星相位呼吸闪烁，整体缓旋）；
- **节点 = 发光星球**：分类霓虹色 算法=#00ff88 / 代码=#00e5ff /
  面试=#b000ff / 其他=#ffd54a（高饱和高亮），MeshPhongMaterial 高 emissive
  自发光 + 径向渐变光晕 Sprite（AdditiveBlending，等效 Bloom 泛光）；
- **文字**：标签亮色 #d8ffe8（带深色阴影保证星空中可读）；
- **连线 = 引力丝**：星云簇线 rgba(120,200,255,.3) 半透明浅蓝；执行路径
  点亮后 #00ff88 霓虹绿发光（变亮变粗 + 完成后粒子流）；
- **UI 提示**：状态条/操作提示 = 半透明深色底框 + 亮色文字；错误框深红底。
- **iframe 外部（Streamlit 页面）浅绿 UI 一律不动**。

状态与编排（逻辑不变，仅色映射适配深底）：
- 执行时：Focus（无关节点淡出+暗角渐晕+相机聚焦）→ Extract（路径节点
  TWEEN 飞入弧形线性流水线）→ Link（霓虹绿发光连线点亮）→ Flow（光点
  从左边界射出沿线飞行→命中呼吸灯 1.5×→done 亮薄荷绿 #66FFB2+连线粒子
  流→failed 霓虹红 #FF5C7A 急停）→ Ripple（双道绿色扩散波纹）；
- 断点续播：window.parent.__skillNetAnim 桥（runId 一致续播）；
- 性能：>20 节点 MeshBasicMaterial；标签 >50 隐藏常驻（路径节点补显）；
- **三层降级**（深色同步适配）：3D → ECharts 2D 力导向（深底霓虹）→
  纯 CSS 流水线（深底亮字）；20s 看门狗必出画面。

白屏防线（2026-09-28 真机定案，勿回退）：
- iframe 内绝不放同步 `<script src>`——一律异步逐源降级加载器
  （npmmirror → BootCDN，单源 12s 超时）；
- `<style>html,body{height:100%!important}</style>` + wrap position:fixed
  （内容全 absolute 时 body 高 0 会裁掉一切）；
- three 0.160.0 + 3d-force-graph 1.73.5（内置配套 three；1.70.0 与
  r160 不兼容会崩）+ tween.js 18.6.4。

数据源：session_state["last_run_path"] / ["last_run_status"]。
"""
import hashlib
import html as _html
import io
import json
import os
import sys

import streamlit as st
import streamlit.components.v1 as components

# 分类 → 霓虹色（发光星球；深空背景专用高饱和高亮色）
CATEGORY_COLORS = {
    "algo": "#00FF88",       # 算法/可视化类：霓虹绿
    "code": "#00E5FF",       # 代码类：青蓝
    "interview": "#B000FF",  # 面试/讲解类：亮紫
    "default": "#FFD54A",    # 其余：霓虹金
}
_STATUS_DONE = "#66FFB2"     # 已完成：亮薄荷绿（白炽感，深底极醒目）
_STATUS_FAILED = "#FF5C7A"   # 失败：霓虹红
_STATUS_PENDING = "#6B7A86"  # 待执行：暗灰蓝（半透明）
_LINK_LIT = "#00FF88"        # 流水线点亮连线：霓虹绿
_LABEL_LIGHT = "#D8FFE8"     # 标签亮色文字
_SPACE_BG = "#0B0F19"        # 深空背景

_CAT_HINTS = {
    "algo": ("算法", "图解", "可视化", "推演", "动画"),
    "code": ("代码", "code", "python", "实现", "编程"),
    "interview": ("面试", "讲解", "教练", "备考", "口述"),
}


def classify_skill(skill):
    """按名称/描述/标签粗分技能分类（配色用）。"""
    text = " ".join([str(skill.get("name", "")),
                     str(skill.get("description", "")),
                     " ".join(str(t) for t in (skill.get("tags") or []))]).lower()
    for cat, hints in _CAT_HINTS.items():
        if any(h in text for h in hints):
            return cat
    return "default"


# ---- 2026-10-01：双向组件注册已回退（当前 Streamlit 版本下组件
# 资产加载失败，见 render_skill_net_3d 注释）——确认回传改走
# 「pushState ?pick= + 隐藏按钮 rerun -> st.query_params」通路。 ----


def render_skill_net_3d(skills, path=None, status_map=None,
                        height=620, auto_rotate=True, select_mode=False,
                        pick_mode=False):
    """渲染 Skill Net 可视化（深空星云 3D，三层降级永不白屏）。

    - skills：utils.list_skills()["skills"] 清单；
    - path：最近执行计划的 skill_id 有序列表（流水线编排序列）；
    - status_map：{skill_id: "pending"|"running"|"done"|"failed"}；
    - auto_rotate：自动旋转开关（仅在安静星云态生效，编排聚焦后关闭）；
    - select_mode：挑选动画模式（确认提示词后跳转播「逐个圈选所需技能」，
      播毕写 parent.__skillNetSelectDone="done" 由看门狗按钮返回对话执行；
      此模式下 status_map 强制清空，避免执行态配色干扰圈选视觉）；
    - 返回新入库技能 id 列表（known_skills diff；首调建基线不报新）。
    """
    ss = st.session_state
    ids = [str(s.get("skill_id", "")) for s in skills]
    known = ss.get("known_skills")
    new_ids = [] if known is None else [i for i in ids if i not in known]
    ss["known_skills"] = set(ids) | set(ss.get("known_skills") or set())

    nodes = []
    for s in skills:
        sid = str(s.get("skill_id", ""))
        nodes.append({
            "id": sid,
            "name": str(s.get("name") or sid),
            "v": str(s.get("version", "")),
            # 详情交互（2026-09-30）：点击技能球弹层展示——与技能列表同源
            "desc": str(s.get("description", "")),
            "when": str(s.get("when_to_use", "")),
            "tags": [str(t) for t in (s.get("tags") or [])],
            "color": CATEGORY_COLORS.get(classify_skill(s), CATEGORY_COLORS["default"]),
            "isNew": sid in new_ids,
        })
    idset = set(ids)
    path = [p for p in (path or []) if p in idset]

    # 连线：执行路径相邻（点亮后霓虹绿发光）+ 同类簇连线（半透明引力丝）
    links = []
    for a, b in zip(path, path[1:]):
        links.append({"source": a, "target": b, "path": True})
    cats = {}
    for s in skills:
        cats.setdefault(classify_skill(s), []).append(str(s.get("skill_id", "")))
    for _cat, mem in cats.items():
        for a, b in zip(mem, mem[1:]):
            links.append({"source": a, "target": b, "path": False})

    show_labels = len(nodes) <= 50
    run_id = ""
    if path:
        run_id = hashlib.md5("|".join(path).encode("utf-8")).hexdigest()[:10]
    payload = json.dumps({
        "nodes": nodes, "links": links, "path": path,
        "status": {} if select_mode else (status_map or {}),
        "auto": bool(auto_rotate),
        "labels": show_labels, "new": new_ids, "runId": run_id,
        "select": bool(select_mode), "pick": bool(pick_mode),
        "height": int(height),
    }, ensure_ascii=False)

    # 数据传递自检：stderr 打印概要，Streamlit 控制台可见
    sample = nodes[0] if nodes else {}
    print("[skill_net_3d] payload: nodes=%d links=%d path=%s status=%s runId=%r "
          "node_fields=%s sample=%r"
          % (len(nodes), len(links), path, status_map or {}, run_id,
             sorted(sample.keys()), sample),
          file=sys.stderr, flush=True)

    # 2026-10-01：双向组件注册在当前 Streamlit 版本下组件资产加载
    # 失败（用户实机截图），回退为 components.html 单向渲染；确认回传改
    # 走「pushState 写 ?pick=ids + 程序化点击隐藏按钮触发 rerun -> Python
    # 读 st.query_params」通路（与挑选动画看门狗同款已验证机制）。
    components.html(_build_html(payload, pick_mode=pick_mode),
                    height=height, scrolling=False)
    return new_ids


def _build_html(payload_json, event_mode=False, pick_mode=False):
    caption = _html.escape("拖拽旋转 · 滚轮缩放 · 执行时自动编排流水线")
    return (
        # iframe 内 body 高度强制撑满（白屏防线，勿删）
        '<style>html,body{margin:0!important;padding:0!important;height:100%!important;}'
        '</style>'
        # 深空 wrap（仅 iframe 内部；外层 Streamlit 浅绿 UI 不受影响）
        '<div id="snet3d-wrap" style="position:fixed;inset:0;'
        'background:' + _SPACE_BG + ';border-radius:12px;overflow:hidden;'
        'border:1px solid rgba(0,255,136,.10);">'
        # 排障状态条（深色底框 + 亮字）
        '<div id="snet3d-status" style="position:absolute;top:8px;left:12px;z-index:5;'
        'font-size:12px;color:#C0FFCC;background:rgba(8,14,22,.82);'
        'border:1px solid rgba(0,255,136,.28);border-radius:8px;padding:2px 10px;">'
        '⏳ HTML 注入成功，正在加载渲染库…</div>'
        # 红字错误框（深红底）
        '<div id="snet3d-error" style="display:none;position:absolute;left:12px;'
        'bottom:10px;z-index:6;max-width:86%;font-size:12px;color:#FFB3C0;'
        'background:rgba(50,10,18,.92);border:1px solid rgba(255,92,122,.55);'
        'border-radius:8px;padding:4px 10px;"></div>'
        '<div id="snet3d-graph" style="position:absolute;inset:0;"></div>'
        # 手动挑选工具条（2026-09-30 双向组件模式）：pick 模式由 JS 显示
        '<div id="snet3d-pickbar" style="display:none;position:absolute;'
        'top:44px;left:50%;transform:translateX(-50%);z-index:20;'
        'background:rgba(8,14,22,.92);border:1px solid rgba(255,224,102,.5);'
        'border-radius:10px;padding:6px 14px;font-size:13px;color:#FFE066;'
        'gap:10px;align-items:center;">'
        '<span id="snet-pick-count">已选 0 个技能（点击技能球勾选/取消）</span>'
        '<button id="snet-pick-confirm" style="cursor:pointer;'
        'background:rgba(255,224,102,.15);color:#FFE066;'
        'border:1px solid rgba(255,224,102,.6);border-radius:8px;'
        'padding:4px 12px;font-size:13px;">✅ 确认选用</button>'
        '<button id="snet-pick-clear" style="cursor:pointer;'
        'background:rgba(255,255,255,.06);color:#C0FFCC;'
        'border:1px solid rgba(0,255,136,.3);border-radius:8px;'
        'padding:4px 10px;font-size:12px;">清空</button></div>'
        # 聚焦暗角渐晕（深空黑晕）
        '<div id="snet3d-vignette" style="position:absolute;inset:0;pointer-events:none;'
        'opacity:0;transition:opacity .8s;background:radial-gradient(ellipse at center,'
        'rgba(2,6,14,0) 30%,rgba(2,6,14,.62) 100%);"></div>'
        '<div id="snet3d-fallback" style="display:none;position:absolute;'
        'inset:0;overflow:auto;padding:14px;background:' + _SPACE_BG + ';">'
        '<div style="font-size:13px;color:#66FFB2;font-weight:bold;">'
        '✅ 组件加载成功（iframe 注入正常）——渲染库不可用，已降级为 2D 流水线</div>'
        '<div id="snet3d-pipe2d"></div>'
        '<div style="font-size:12px;color:#8FA89B;margin:10px 0 8px;">全部技能：</div>'
        '<div id="snet3d-list"></div></div>'
        '<style>' + _PIPE2D_CSS + '</style>'
        # 技能详情浮层（2026-09-30）：点击技能球展示，✕/遮罩/Esc 关闭，
        # 透明度+位移过渡动画；深空霓虹风格与主视图一致
        '<style>'
        '#snet3d-detail-ov{position:fixed;inset:0;z-index:30;display:flex;'
        'align-items:center;justify-content:center;background:rgba(2,6,14,.58);'
        'backdrop-filter:blur(3px);opacity:0;pointer-events:none;'
        'transition:opacity .28s ease;}'
        '#snet3d-detail-ov.snet-show{opacity:1;pointer-events:auto;}'
        '.snet-detail-card{width:min(560px,88%);max-height:80%;overflow:auto;'
        'background:rgba(10,18,26,.97);border:1px solid rgba(0,255,136,.30);'
        'border-radius:14px;padding:18px 20px;color:#D8FFE8;'
        'box-shadow:0 12px 40px rgba(0,0,0,.55),0 0 18px rgba(0,255,136,.12);'
        'transform:translateY(16px) scale(.97);transition:transform .28s ease;'
        'font-size:13px;line-height:1.75;}'
        '#snet3d-detail-ov.snet-show .snet-detail-card{transform:translateY(0) scale(1);}'
        '.snet-detail-head{display:flex;align-items:center;gap:10px;margin-bottom:10px;}'
        '#snet-detail-dot{width:14px;height:14px;border-radius:50%;flex:none;}'
        '#snet-detail-name{font-size:16px;color:#7CFFC4;font-weight:bold;}'
        '#snet-detail-id{font-size:11px;color:#8FA89B;margin-left:auto;}'
        '#snet-detail-close{cursor:pointer;flex:none;background:rgba(0,255,136,.10);'
        'color:#7CFFC4;border:1px solid rgba(0,255,136,.35);border-radius:8px;'
        'width:28px;height:28px;font-size:14px;line-height:1;}'
        '#snet-detail-close:hover{background:rgba(0,255,136,.22);}'
        '.snet-detail-sec{margin:10px 0 4px;font-size:12px;color:#66FFB2;font-weight:bold;}'
        '.snet-detail-card p{margin:0;font-size:13px;color:#CDEDD9;white-space:pre-wrap;}'
        '.snet-tag{display:inline-block;margin:2px 6px 2px 0;padding:1px 9px;'
        'font-size:11px;color:#9FFFD6;background:rgba(0,255,136,.10);'
        'border:1px solid rgba(0,255,136,.28);border-radius:10px;}'
        '.snet-detail-foot{margin-top:12px;font-size:11px;color:#8FA89B;}'
        '</style>'
        '<div id="snet3d-detail-ov">'
        '<div class="snet-detail-card">'
        '<div class="snet-detail-head"><span id="snet-detail-dot"></span>'
        '<span id="snet-detail-name"></span><span id="snet-detail-id"></span>'
        '<button id="snet-detail-close" title="关闭">✕</button></div>'
        '<div class="snet-detail-sec">🧩 功能描述</div>'
        '<p id="snet-detail-desc"></p>'
        '<div class="snet-detail-sec">🎯 应用场景</div>'
        '<p id="snet-detail-when"></p>'
        '<div class="snet-detail-sec">🏷️ 标签</div>'
        '<div id="snet-detail-tags"></div>'
        '<div class="snet-detail-foot">💡 点击技能球查看详情 · 点击空白处或 ✕ 关闭</div>'
        '</div></div>'
        # 操作提示（半透明深色底框 + 亮字）
        '<div style="position:absolute;top:8px;right:14px;z-index:2;font-size:12px;'
        'color:#C0FFCC;background:rgba(8,14,22,.72);border:1px solid rgba(0,255,136,.22);'
        'border-radius:8px;padding:2px 8px;">'
        + caption + '</div>'
        # 注意：不放任何同步 <script src>（白屏根因）；全部由 JS 异步加载器按源降级
        '<script>var SNET_DATA = ' + (
            # 双向注册回退前（2026-09-30）曾用 render
            # event 注入——组件 index.html 为静态模板，无内联数据
            'null; window.__SN_EVENT = true;' if event_mode else payload_json)
        + ';</script>'
        + ('<script>window.__SN_PICK = true;</script>' if pick_mode else '')
        + '<script>' + _JS + '</script>'
        '</div>'
    )


_PIPE2D_CSS = (
    ".p2-pipe{margin:6px 0 4px;}"
    ".p2-track{display:flex;align-items:center;gap:0;flex-wrap:nowrap;overflow-x:auto;"
    "padding:10px 6px;background:rgba(255,255,255,.05);border:1px solid #223448;"
    "border-radius:10px;}"
    ".p2-node{display:flex;flex-direction:column;align-items:center;min-width:86px;}"
    ".p2-dot{width:18px;height:18px;border-radius:50%;background:#6B7A86;opacity:.55;"
    "border:2px solid #0B0F19;box-shadow:0 0 0 2px #24384A;}"
    ".p2-done .p2-dot{background:#66FFB2;opacity:1;box-shadow:0 0 0 2px rgba(102,255,178,.45);}"
    ".p2-failed .p2-dot{background:#FF5C7A;opacity:1;}"
    ".p2-running .p2-dot{background:#58FFC2;opacity:1;animation:p2pulse 1s ease-in-out infinite;}"
    ".p2-name{margin-top:6px;font-size:12px;color:#D8FFE8;white-space:nowrap;}"
    ".p2-line{flex:1 0 34px;height:3px;background:#223448;border-radius:2px;"
    "position:relative;overflow:visible;}"
    ".p2-lit{background:#00FF88;}"
    ".p2-lit::after{content:'';position:absolute;top:-2px;width:7px;height:7px;"
    "border-radius:50%;background:radial-gradient(circle,#EAFFF5,#00FF88);"
    "animation:p2fly 1.1s linear infinite;}"
    ".p2-ripple{margin-top:8px;height:4px;border-radius:2px;"
    "background:linear-gradient(90deg,transparent,#58FFC2,transparent);"
    "animation:p2rip 1.2s ease-out infinite;}"
    "@keyframes p2pulse{0%,100%{transform:scale(1);box-shadow:0 0 0 2px rgba(88,255,194,.5);}"
    "50%{transform:scale(1.5);box-shadow:0 0 12px 4px rgba(88,255,194,.75);}}"
    "@keyframes p2fly{from{left:2%;}to{left:94%;}}"
    "@keyframes p2rip{from{transform:scaleX(.2);opacity:.9;}to{transform:scaleX(1);opacity:0;}}"
)


_JS = r"""
(function(){
  /* ==================== 0- 通信层（确认回传 pushState 通路） ==== */
  var IS_EVENT = !!(typeof window !== "undefined" && window.__SN_EVENT);
  var PICK = !!(typeof window !== "undefined" && window.__SN_PICK);
  var PICKED = {};                            // 手动挑选选中集：id -> true
  function sendToParent(msg){
    try { window.parent.postMessage(JSON.stringify(msg), "*"); } catch (e) {}
  }
  function setPickValue(ids, confirmed){
    /* 确认选用回传（2026-10-01）：pushState 写 ?pick=ids（不触发整页
     * 重载、session_state 不丢），再程序化点击 parent 的隐藏按钮触发
     * Streamlit rerun——Python 侧从 st.query_params 读回选中集。 */
    if (!IS_EVENT) return;
    sendToParent({ type: "streamlit:setComponentValue",
                   value: { pick: ids || [], confirmed: !!confirmed },
                   dataType: "json" });
  }
  function confirmPickViaQuery(ids){
    try {
      var host = window.parent;
      host.history.pushState({}, "", "?pick="
        + encodeURIComponent(JSON.stringify(ids || [])));
      var btns = host.document.querySelectorAll("button");
      for (var i = 0; i < btns.length; i++) {
        var t = btns[i].textContent || "";
        if (t.indexOf("挑选完成") >= 0 || t.indexOf("已确认") >= 0) {
          btns[i].click();
          return;
        }
      }
      setStatus("⚠️ 回传通道未找到（隐藏按钮缺失），请截图反馈");
    } catch (err) { setStatus("⚠️ 回传失败: " + err.message); }
  }

  /* ==================== 0. 数据 ==================== */
  var D = {}, STATUS = {}, PATH = [], NODES = [], LINKS = [], RUNID = "",
      BIG = false, SEL_RUNID = "", nodeById = {};
  var SELECT = false;
  function initData(data){
    D = data || {};
    STATUS = D.status || {};
    PATH = []; (D.path || []).forEach(function(id){ PATH.push(String(id)); });
    NODES = D.nodes || [];
    LINKS = D.links || [];
    RUNID = D.runId || "";
    BIG = NODES.length > 20;
    SELECT = !!D.select;                       // 挑选动画模式（圈选所需技能）
    SEL_RUNID = "sel" + RUNID;                 // 挑选桥独立 runId（不与执行态冲突）
    nodeById = {};
    NODES.forEach(function(n){ nodeById[n.id] = n; });
    bindPickUI();                              // pick 模式显示工具条并绑定
  }
  function pickCount(){
    var n = 0; for (var k in PICKED) if (PICKED[k]) n++; return n;
  }
  function updatePickbar(){
    var bar = document.getElementById("snet3d-pickbar");
    if (!bar || !PICK) return;
    bar.style.display = "flex";
    var c = document.getElementById("snet-pick-count");
    if (c) c.textContent = "已选 " + pickCount()
      + " 个技能（点击技能球勾选/取消）";
  }
  function applyPickVisual(node){
    var core = node.__core, obj = node.__obj;
    if (!core || !obj) return;
    var base = new THREE.Color(node.color || "#7CFFC4");
    if (node.__picked) {                       // 选中：金色高亮 + 放大
      core.material.color.set("#FFE066");
      if (core.material.emissive) core.material.emissive.set("#8A6A00");
      obj.scale.setScalar(1.3);
      if (node.__glow) node.__glow.material.color.set("#FFE066");
    } else {                                   // 取消：还原分类原色
      core.material.color.set(base.clone().multiplyScalar(0.55));
      if (core.material.emissive)
        core.material.emissive.set(base.clone().multiplyScalar(0.6));
      obj.scale.setScalar(1.0);
      if (node.__glow) node.__glow.material.color.set("#FFFFFF");
    }
  }
  function togglePick(node){
    node.__picked = !node.__picked;
    if (node.__picked) PICKED[node.id] = true; else delete PICKED[node.id];
    applyPickVisual(node);
    updatePickbar();
  }
  function bindPickUI(){
    var bar = document.getElementById("snet3d-pickbar");
    if (!bar || !PICK) return;
    bar.style.display = "flex";
    var btn = document.getElementById("snet-pick-confirm");
    if (btn) btn.addEventListener("click", function(e){
      e.stopPropagation();
      var ids = []; for (var k in PICKED) if (PICKED[k]) ids.push(k);
      if (!ids.length) { setStatus("⚠️ 尚未勾选任何技能——点击技能球进行勾选"); return; }
      setStatus("✅ 已确认选用 " + ids.length + " 个技能，正在返回对话…");
      confirmPickViaQuery(ids);
    });
    var clr = document.getElementById("snet-pick-clear");
    if (clr) clr.addEventListener("click", function(e){
      e.stopPropagation();
      NODES.forEach(function(n){
        if (n.__picked) { n.__picked = false; applyPickVisual(n); }
      });
      PICKED = {};
      updatePickbar();
    });
  }
  var C_DONE = "#66FFB2", C_FAILED = "#FF5C7A", C_PENDING = "#6B7A86";
  var DIM_COLOR = "#2E3440";   // 挑选模式未选中技能球：灰黑色（与霓虹选中态强对比）
  var C_LINK_LIT = "#00FF88", C_LINK_IDLE = "rgba(0,255,136,.16)";
  var C_WEB_IDLE = "rgba(120,200,255,.3)";   // 星云簇引力丝：半透明浅蓝
  var C_BG = "#0B0F19", C_BG_FOCUS = "#060910";
  var PIPE_GAP = 30, CAM_HOME = { x: 0, y: 60, z: 185 };

  /* ==================== 1. 可观测性：状态条 + 错误框 ==================== */
  var elStatus = document.getElementById("snet3d-status");
  var elError = document.getElementById("snet3d-error");
  function setStatus(msg){
    if (elStatus) elStatus.innerHTML = msg;
    try { console.log("[SkillNet] " + msg.replace(/<[^>]*>/g, "")); } catch (e) {}
  }
  function showError(msg){
    if (elError) { elError.style.display = "block"; elError.textContent = "❌ " + msg; }
    try { console.error("[SkillNet] " + msg); } catch (e) {}
  }
  window.onerror = function(msg, src, line){
    showError("JS 运行错误: " + msg + " @" + (src || "?") + ":" + (line || "?"));
    return false;
  };

  /* ==================== 2. 状态桥：跨 rerun 连续性 ==================== */
  var BRIDGE = null;
  try { BRIDGE = window.parent.__skillNetAnim || null; } catch (e) {}
  var RESUME = !!(BRIDGE && RUNID && BRIDGE.runId === RUNID && BRIDGE.stage >= 1);
  // 挑选动画已播过（桥 runId 为 sel 前缀且 stage>=7）→ 本次直接完成不重播
  var SELRESUME = !!(BRIDGE && BRIDGE.runId === SEL_RUNID && BRIDGE.stage >= 7);
  function writeBridge(stage, rid){
    try {
      var pos = {};
      NODES.forEach(function(n){ pos[n.id] = [n.x || 0, n.y || 0, n.z || 0]; });
      var done = PATH.filter(function(id){ return STATUS[id] === "done"; });
      window.parent.__skillNetAnim = {
        runId: rid || RUNID, stage: stage, nodePos: pos, done: done,
        cam: CAM ? [CAM.position.x, CAM.position.y, CAM.position.z] : null,
      };
      try { window.parent.postMessage({ source: "skill-net", stage: stage,
            runId: rid || RUNID }, "*"); }
      catch (e) {}
    } catch (e) {}
  }
  window.addEventListener("message", function(ev){
    var d = ev.data;
    if (d && d.source === "skill-net-host" && typeof d.status === "object") {
      STATUS = d.status;
      if (MODE === "3d") runFlow(0, true);
    }
  });

  /* ==================== 3. 异步逐源降级加载器（白屏防线） ==================== */
  var SETTLED = false, MODE = "";
  function loadOne(url, timeoutMs, onOk, onFail){
    var s = document.createElement("script");
    var done = false;
    var timer = setTimeout(function(){
      if (done) return;
      done = true;
      s.remove();
      onFail("timeout: " + url);
    }, timeoutMs);
    s.onload = function(){ if (done) return; done = true; clearTimeout(timer); onOk(); };
    s.onerror = function(){ if (done) return; done = true; clearTimeout(timer); s.remove(); onFail("error: " + url); };
    s.src = url;
    document.head.appendChild(s);
  }
  function loadLib(lib, i, ok, fail){
    if (lib.check()) { ok(); return; }
    if (i >= lib.urls.length) { fail("所有源失败: " + lib.name); return; }
    setStatus("⏳ 加载 " + lib.name + "（源 " + (i + 1) + "/" + lib.urls.length + "）…");
    loadOne(lib.urls[i], 12000, function(){ loadLib(lib, i + 1, ok, fail); },
      function(err){ try { console.warn("[SkillNet] " + lib.name + " " + err); } catch (e) {} loadLib(lib, i + 1, ok, fail); });
  }
  function loadChain(libs, i, ok, fail){
    if (i >= libs.length) { ok(); return; }
    loadLib(libs[i], 0, function(){ loadChain(libs, i + 1, ok, fail); }, fail);
  }

  // 渲染库清单（全部经 curl 实测 200；unpkg/jsdelivr 已按需求移除）
  var LIB_3D = [
    { name: "three.js", check: function(){ return typeof THREE !== "undefined"; }, urls: [
      "https://registry.npmmirror.com/three/0.160.0/files/build/three.min.js",
      "https://cdn.bootcdn.net/ajax/libs/three.js/0.160.0/three.min.js",
    ]},
    { name: "3d-force-graph", check: function(){ return typeof ForceGraph3D === "function"; }, urls: [
      // 首选 1.73.5：dist 内置配套 three（版本自洽）；
      // 1.70.0 备源需 three ≤r15x（r160 已删 CylinderBufferGeometry 会崩）
      "https://registry.npmmirror.com/3d-force-graph/1.73.5/files/dist/3d-force-graph.min.js",
      "https://registry.npmmirror.com/3d-force-graph/1.70.0/files/dist/3d-force-graph.min.js",
    ]},
    { name: "tween.js", check: function(){ return typeof TWEEN !== "undefined"; }, urls: [
      "https://registry.npmmirror.com/@tweenjs/tween.js/18.6.4/files/dist/tween.umd.js",
      "https://cdn.bootcdn.net/ajax/libs/tween.js/18.6.4/tween.umd.js",
    ]},
  ];
  var LIB_ECHARTS = [
    { name: "echarts", check: function(){ return typeof echarts !== "undefined"; }, urls: [
      "https://registry.npmmirror.com/echarts/5.5.0/files/dist/echarts.min.js",
      "https://cdn.bootcdn.net/ajax/libs/echarts/5.5.0/echarts.min.js",
    ]},
  ];

  /* ==================== 4. 纯 CSS 2D 流水线（终级降级，零依赖） ==================== */
  function escapeHtml(s){ var d = document.createElement("div"); d.textContent = String(s); return d.innerHTML; }

  /* ==================== 3.5 技能详情浮层（2026-09-30，点击技能球展示） ==================== */
  function showSkillDetail(node){
    var ov = document.getElementById("snet3d-detail-ov");
    if (!ov || !node) return;
    var tags = (node.tags || []).map(function(t){
      return '<span class="snet-tag">' + escapeHtml(t) + "</span>"; }).join("");
    var set = function(id, v){ var el = document.getElementById(id); if (el) el.textContent = v; };
    set("snet-detail-name", node.name + (node.v ? "  v" + node.v : ""));
    set("snet-detail-id", "ID: " + node.id);
    set("snet-detail-desc", node.desc || "（该技能暂无功能描述）");
    set("snet-detail-when", node.when || "（暂无应用场景说明）");
    var tg = document.getElementById("snet-detail-tags");
    if (tg) tg.innerHTML = tags || '<span class="snet-tag">无标签</span>';
    var dot = document.getElementById("snet-detail-dot");
    if (dot) { dot.style.background = node.color; dot.style.boxShadow = "0 0 12px " + node.color; }
    ov.classList.add("snet-show");
  }
  function hideSkillDetail(){
    var ov = document.getElementById("snet3d-detail-ov");
    if (ov) ov.classList.remove("snet-show");
  }
  function bindDetailOverlay(){
    var ov = document.getElementById("snet3d-detail-ov");
    if (!ov) return;
    var btn = document.getElementById("snet-detail-close");
    if (btn) btn.addEventListener("click", function(e){ e.stopPropagation(); hideSkillDetail(); });
    ov.addEventListener("click", function(e){ if (e.target === ov) hideSkillDetail(); });
    document.addEventListener("keydown", function(e){ if (e.key === "Escape") hideSkillDetail(); });
  }
  bindDetailOverlay();
  function pureCSS(reason){
    if (SETTLED) return;
    SETTLED = true; MODE = "css";
    // 挑选模式降级：无动画可用 → 立即完成（看门狗按钮将自动返回对话执行）
    if (SELECT) {
      setStatus("⚠️ 2D 降级（" + reason + "），已选中 " + PATH.length + " 个技能，返回对话…");
      try { window.parent.__skillNetSelectDone = "done"; } catch (e) {}
    }
    try {
      var box = document.getElementById("snet3d-fallback");
      var pipe = document.getElementById("snet3d-pipe2d");
      var list = document.getElementById("snet3d-list");
      if (!box || !list) return;
      box.style.display = "block";
      var g = document.getElementById("snet3d-graph");
      if (g) g.style.display = "none";
      setStatus("⚠️ 已降级 2D 流水线（" + reason + "）");
      if (pipe && PATH.length) {
        var track = document.createElement("div"); track.className = "p2-track";
        var allDone = PATH.every(function(id){ return STATUS[id] === "done"; });
        PATH.forEach(function(sid, i){
          var n = nodeById[sid];
          var s = STATUS[sid] || "pending";
          var cell = document.createElement("div");
          cell.className = "p2-node p2-" + s;
          cell.innerHTML = '<div class="p2-dot"'
            + (s === "pending" && n
               ? ' style="background:' + n.color + ';opacity:.9;"' : '')
            + '></div><div class="p2-name">'
            + escapeHtml(n ? n.name : sid) + '</div>';
          track.appendChild(cell);
          if (i < PATH.length - 1) {
            var ln = document.createElement("div");
            ln.className = "p2-line" + (s === "done" ? " p2-lit" : "");
            track.appendChild(ln);
          }
        });
        pipe.appendChild(track);
        if (allDone) {
          var rp = document.createElement("div"); rp.className = "p2-ripple";
          pipe.appendChild(rp);
        }
      }
      (NODES || []).forEach(function(n){
        var row = document.createElement("div");
        row.style.cssText = "margin:4px 0;font-size:13px;color:#D8FFE8;cursor:pointer;";
        row.title = "💡 点击查看详情";
        row.addEventListener("click", function(){ showSkillDetail(n); });
        var dot = '<span style="display:inline-block;width:10px;height:10px;border-radius:50%;background:'
          + n.color + ';margin-right:8px;box-shadow:0 0 6px ' + n.color + ';"></span>';
        row.innerHTML = dot + escapeHtml(n.name) + ' <span style="color:#8FA89B;">v'
          + escapeHtml(n.v || "") + "</span>";
        list.appendChild(row);
      });
    } catch (e) { showError("2D 降级渲染异常: " + e.message); }
  }

  /* ==================== 5. ECharts 2D 力导向图（次级降级，深色适配） ==================== */
  function bootECharts(){
    if (SETTLED) return;
    SETTLED = true; MODE = "echarts";
    // 挑选模式降级：2D 图无圈选动画 → 立即完成（看门狗按钮将自动返回对话执行）
    if (SELECT) {
      try { window.parent.__skillNetSelectDone = "done"; } catch (e) {}
    }
    try {
      var el = document.getElementById("snet3d-graph");
      el.innerHTML = "";
      var nodes2d = NODES.map(function(n){
        var inPath = PATH.indexOf(n.id) >= 0;
        var s = STATUS[n.id] || (inPath ? "pending" : "idle");
        var color = n.color, size = 26, opacity = 1;
        if (s === "done") color = C_DONE;
        else if (s === "failed") color = C_FAILED;
        else if (s === "running") { color = "#58FFC2"; size = 36; }
        else if (s === "pending" && inPath) { color = n.color; opacity = .9; size = 30; }
        if (PATH.length && !inPath) { size = 15; opacity = .32; }
        if (n.isNew) size += 7;
        return {
          id: n.id, name: n.name, symbolSize: size,
          itemStyle: { color: color, opacity: opacity, borderColor: "#0B0F19", borderWidth: 2,
                       shadowBlur: 14, shadowColor: color },
          label: { show: !!D.labels || inPath, position: "top", color: "#D8FFE8", fontSize: 11,
                   formatter: n.name + (n.v ? " v" + n.v : "") },
        };
      });
      var links2d = LINKS.map(function(l){
        return { source: l.source, target: l.target,
          lineStyle: l.path
            ? { color: C_LINK_LIT, width: 3, opacity: .95 }
            : { color: C_WEB_IDLE, width: 1 } };
      });
      var chart = echarts.init(el, null, { renderer: "canvas" });
      chart.setOption({
        backgroundColor: C_BG,
        tooltip: { show: true, formatter: function(p){
          return p.dataType === "node"
            ? escapeHtml(p.data.name) + "<br/>💡 点击查看详情" : ""; } },
        series: [{
          type: "graph", layout: "force", roam: true,
          data: nodes2d, links: links2d,
          force: { repulsion: 240, edgeLength: [60, 150], gravity: .12 },
          emphasis: { focus: "adjacency" },
        }],
      });
      chart.on("click", function(p){
        if (!SELECT && p.dataType === "node") {
          var n = nodeById[p.data.id]; if (n) showSkillDetail(n);
        }
      });
      window.addEventListener("resize", function(){ try { chart.resize(); } catch (e) {} });
      setStatus("✅ 2D 力导向渲染中（echarts · " + NODES.length + " 节点" + (PATH.length ? " · 路径 " + PATH.length + " 步" : "") + "）");
      try { console.log("[SkillNet] graphData nodes=" + JSON.stringify(NODES).slice(0, 400)); } catch (e) {}
    } catch (e) {
      showError("ECharts 渲染异常: " + e.message + " → 再降级纯 CSS");
      pureCSS("echarts 异常");
    }
  }
  function tryECharts(){
    if (SETTLED) return;
    setStatus("⏳ 3D 库不可用，尝试 ECharts 2D…");
    loadChain(LIB_ECHARTS, 0, bootECharts, function(err){ pureCSS(err); });
  }

  /* ==================== 6. 3D 主流程（深空星云） ==================== */
  var fg = null, CAM = null, started = false;
  var st3 = { stage: RESUME ? (BRIDGE.stage || 0) : 0, active: false };
  var selRings = [];   // 挑选模式：逐技能圈选光环队列（tick 推进扩散淡出）
  var pulsers = [], orbs = [], ripples = [];
  var stars = null, starsMat = null;

  function pipelineX(i){ return (i - (PATH.length - 1) / 2) * PIPE_GAP; }
  function pipelineY(i){
    return PATH.length > 2 ? -16 * Math.sin(Math.PI * i / (PATH.length - 1)) : 0;
  }
  function easeIO(t){ return t < 0.5 ? 4*t*t*t : 1 - Math.pow(-2*t + 2, 3) / 2; }

  /* ---- 星空粒子：BufferGeometry + 自定义 Shader（逐星呼吸闪烁） ---- */
  function initStars(scene){
    try {
      var N = 2600;
      var pos = new Float32Array(N * 3), col = new Float32Array(N * 3);
      var siz = new Float32Array(N), ph = new Float32Array(N);
      // 配色加权：白 62% / 淡蓝 28% / 淡绿 10%
      var palette = [[1, 1, 1], [0.62, 0.85, 1], [0.55, 1, 0.75]];
      for (var i = 0; i < N; i++) {
        // 球壳分布：方向均匀采样 + 半径 500~1400（远离场景中心，避免压住节点）
        var u = Math.random() * 2 - 1, th = Math.random() * Math.PI * 2;
        var r = 500 + Math.random() * 900, s = Math.sqrt(1 - u * u);
        pos[i * 3] = r * s * Math.cos(th);
        pos[i * 3 + 1] = r * u;
        pos[i * 3 + 2] = r * s * Math.sin(th);
        var pick = Math.random(), c = pick < 0.62 ? palette[0] : (pick < 0.9 ? palette[1] : palette[2]);
        var br = 0.6 + Math.random() * 0.4;
        col[i * 3] = c[0] * br; col[i * 3 + 1] = c[1] * br; col[i * 3 + 2] = c[2] * br;
        siz[i] = 0.8 + Math.random() * 1.7;
        ph[i] = Math.random() * Math.PI * 2;   // 每颗星独立相位 → 呼吸不同步
      }
      var geo = new THREE.BufferGeometry();
      geo.setAttribute("position", new THREE.BufferAttribute(pos, 3));
      geo.setAttribute("aColor", new THREE.BufferAttribute(col, 3));
      geo.setAttribute("aSize", new THREE.BufferAttribute(siz, 1));
      geo.setAttribute("aPhase", new THREE.BufferAttribute(ph, 1));
      var VS = [
        "attribute float aSize;",
        "attribute float aPhase;",
        "attribute vec3 aColor;",
        "uniform float uTime;",
        "varying vec3 vColor;",
        "varying float vTw;",
        "void main(){",
        "  vColor = aColor;",
        "  vTw = 0.55 + 0.45 * sin(uTime * 0.9 + aPhase);",  // 呼吸：0.55~1.0
        "  vec4 mv = modelViewMatrix * vec4(position, 1.0);",
        "  gl_PointSize = aSize * (320.0 / -mv.z) * (0.8 + 0.2 * vTw);",
        "  gl_Position = projectionMatrix * mv;",
        "}"
      ].join("\n");
      var FS = [
        "varying vec3 vColor;",
        "varying float vTw;",
        "void main(){",
        "  vec2 uv = gl_PointCoord - 0.5;",
        "  float d = length(uv);",
        "  float a = smoothstep(0.5, 0.0, d);",       // 软圆点（径向衰减）
        "  gl_FragColor = vec4(vColor, a * vTw);",
        "}"
      ].join("\n");
      starsMat = new THREE.ShaderMaterial({
        uniforms: { uTime: { value: 0 } },
        vertexShader: VS, fragmentShader: FS,
        transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
      });
      stars = new THREE.Points(geo, starsMat);
      scene.add(stars);
    } catch (e) { try { console.warn("[SkillNet] 星空初始化失败(不影响主图): " + e.message); } catch (e2) {} }
  }

  function hexToRgba(hex, a){
    var h = hex.replace("#", "");
    if (h.length === 3) h = h[0] + h[0] + h[1] + h[1] + h[2] + h[2];
    var n = parseInt(h, 16);
    return "rgba(" + ((n >> 16) & 255) + "," + ((n >> 8) & 255) + "," + (n & 255) + "," + a + ")";
  }

  /* ---- 节点光晕 Sprite（径向渐变 + Additive，等效 Bloom 泛光） ---- */
  function makeGlowSprite(hexColor, scale){
    var cv = document.createElement("canvas"); cv.width = 128; cv.height = 128;
    var ctx = cv.getContext("2d");
    var g = ctx.createRadialGradient(64, 64, 4, 64, 64, 62);
    g.addColorStop(0, "rgba(255,255,255,.85)");
    g.addColorStop(0.22, hexToRgba(hexColor, .5));
    g.addColorStop(0.6, hexToRgba(hexColor, .14));
    g.addColorStop(1, "rgba(0,0,0,0)");
    ctx.fillStyle = g; ctx.fillRect(0, 0, 128, 128);
    var tex = new THREE.CanvasTexture(cv); tex.minFilter = THREE.LinearFilter;
    var sp = new THREE.Sprite(new THREE.SpriteMaterial({
      map: tex, transparent: true, blending: THREE.AdditiveBlending, depthWrite: false,
    }));
    sp.scale.set(scale, scale, 1);
    sp.__baseO = 0.6;
    return sp;
  }

  function makeLabel(text){
    var cv = document.createElement("canvas");
    var ctx = cv.getContext("2d");
    var fs = 42;
    ctx.font = "bold " + fs + "px 'Segoe UI', sans-serif";
    var w = Math.ceil(ctx.measureText(text).width) + 24;
    cv.width = w; cv.height = 64;
    ctx = cv.getContext("2d");
    ctx.font = "bold " + fs + "px 'Segoe UI', sans-serif";
    ctx.fillStyle = "#D8FFE8";                  // 深空下的亮色文字
    ctx.shadowColor = "rgba(0,0,0,.85)";        // 深色阴影保证星空可读性
    ctx.shadowBlur = 8;
    ctx.textBaseline = "middle";
    ctx.fillText(text, 12, 34);
    var tex = new THREE.CanvasTexture(cv);
    tex.minFilter = THREE.LinearFilter;
    var mat = new THREE.SpriteMaterial({ map: tex, transparent: true });
    var sp = new THREE.Sprite(mat);
    sp.scale.set(w / 26, 64 / 26, 1);
    return sp;
  }

  function coreColor(node, s){
    if (s === "done") return C_DONE;
    if (s === "failed") return C_FAILED;
    // 待执行(pending)不再统一灰色：保留技能分类原色（2026-09-28，
    // 「被调用的技能球应各自原色高亮」——执行态靠亮度/大小区分阶段）
    return node.color;
  }

  function makeNode(node){
    var group = new THREE.Group();
    var s = STATUS[node.id] || (PATH.indexOf(node.id) >= 0 ? "pending" : "");
    var color = new THREE.Color(coreColor(node, s));
    // 深空发光星球：基色稍暗 + 高 emissive 自发光（霓虹感）
    var emissive = 0.6, scale = 1.0, opacity = 0.88;
    var inPath = PATH.indexOf(node.id) >= 0;
    if (SELECT) {
      // 挑选模式（2026-09-28）：计划内技能球保持霓虹原色，计划外灰黑色
      if (inPath) { opacity = 1.0; scale = 1.15; emissive = 0.75; }
      else { color = new THREE.Color(DIM_COLOR); emissive = 0.05; opacity = 0.35; scale = 0.7; }
    } else if (RESUME) {
      if (inPath) {
        opacity = 1.0; scale = 1.25; emissive = s === "pending" ? 0.25 : 0.8;
        if (s === "pending") { opacity = 0.55; }
      } else { opacity = 0.06; scale = 0.35; emissive = 0.04; }
    } else if (s === "done") { color = new THREE.Color(C_DONE); emissive = 0.8; opacity = 1.0; }
    else if (s === "failed") { color = new THREE.Color(C_FAILED); emissive = 0.5; opacity = 1.0; }
    else if (s === "running") { emissive = 0.85; opacity = 1.0; scale = 1.2; }
    else if (s === "pending") {
      // 计划内待执行：分类原色高亮（比执行中稍暗、稍小，色相一致）
      emissive = 0.45; opacity = 0.85; scale = 1.15;
    } else if (PATH.length > 0) {
      // 执行/挑选上下文中的非计划技能：灰黑弱化（浏览态 PATH 为空不受影响）
      color = new THREE.Color(DIM_COLOR); emissive = 0.05; opacity = 0.35; scale = 0.75;
    }
    var geo = new THREE.SphereGeometry(4.6, 24, 18);
    var mat = BIG
      ? new THREE.MeshBasicMaterial({ color: color, transparent: true, opacity: opacity })
      : new THREE.MeshPhongMaterial({
          color: color.clone().multiplyScalar(0.55),
          shininess: 70, transparent: true, opacity: opacity,
          emissive: color.clone().multiplyScalar(emissive),
          specular: new THREE.Color(0x9FFFD0),
        });
    var mesh = new THREE.Mesh(geo, mat);
    group.add(mesh);
    group.scale.setScalar(scale);
    node.__obj = group; node.__core = mesh;
    node.__o = opacity; node.__s = scale; node.__pulse = false;
    // 光晕（伪 Bloom）：状态变色时经 syncGlow 同步颜色；挑选模式未选中球灰暗光晕
    node.__glow = makeGlowSprite(
      (SELECT && !inPath) ? DIM_COLOR : coreColor(node, s), 30);
    group.add(node.__glow);
    if (node.isNew) {
      var ring = new THREE.Mesh(new THREE.TorusGeometry(6.2, 0.55, 10, 40),
        new THREE.MeshBasicMaterial({ color: "#FFE066", transparent: true, opacity: 0.9 }));
      ring.rotation.x = Math.PI / 3;
      group.add(ring);
    }
    if (D.labels || (RESUME && inPath) || (SELECT && inPath)) {
      var lb = makeLabel(node.name + (node.v ? "  v" + node.v : ""));
      lb.position.set(0, 7.4, 0);
      group.add(lb);
    }
    return group;
  }

  function makeOrbSprite(scale, inner, outer){
    var cv = document.createElement("canvas"); cv.width = 64; cv.height = 64;
    var ctx = cv.getContext("2d");
    var g = ctx.createRadialGradient(32, 32, 2, 32, 32, 30);
    g.addColorStop(0, inner); g.addColorStop(0.4, outer); g.addColorStop(1, "rgba(52,211,153,0)");
    ctx.fillStyle = g; ctx.fillRect(0, 0, 64, 64);
    var tex = new THREE.CanvasTexture(cv); tex.minFilter = THREE.LinearFilter;
    var sp = new THREE.Sprite(new THREE.SpriteMaterial({
      map: tex, transparent: true, blending: THREE.AdditiveBlending, depthWrite: false,
    }));
    sp.scale.set(scale, scale, 1);
    return sp;
  }

  function freezeSim(){
    ["link", "charge", "center", "x", "y", "z"].forEach(function(k){
      try { fg.d3Force(k, null); } catch (e) {}
    });
    fg.d3VelocityDecay(1);
  }

  function linkOf(a, b){
    for (var i = 0; i < LINKS.length; i++) {
      var l = LINKS[i];
      if (l.path && ((l.source === a && l.target === b) || (l.source === b && l.target === a))) return l;
    }
    return null;
  }

  /* ---- 连线样式统一设置（霓虹引力丝） ---- */
  function applyLinkAccessors(){
    fg.linkColor(function(l){
      if (l.path) return l.__lit ? C_LINK_LIT : C_LINK_IDLE;
      return C_WEB_IDLE;
    });
    fg.linkWidth(function(l){ return l.path ? (l.__lit ? 2.4 : 0.8) : 0.5; });
    fg.linkOpacity(0.85);
    fg.linkDirectionalParticleColor("#C9FFE4");
    fg.linkDirectionalParticles(function(l){ return l.__done ? 4 : 0; });
    fg.linkDirectionalParticleWidth(2.0);
    fg.linkDirectionalParticleSpeed(0.005);
  }

  function syncGlow(n){
    // 状态变色后同步光晕颜色
    if (!n.__glow || !n.__obj) return;
    var fresh = makeGlowSprite(coreColor(n, STATUS[n.id] || ""), n.__glow.scale.x);
    n.__obj.remove(n.__glow);
    n.__obj.add(fresh);
    n.__glow = fresh;
  }

  function applyDone(n, i){
    n.__pulse = false; n.__s = 1.25; n.__o = 1.0;
    var m = n.__core.material;
    m.color = new THREE.Color(C_DONE);
    if (m.emissive) m.emissive = new THREE.Color(C_DONE).multiplyScalar(0.8);
    syncGlow(n);
    var l = i > 0 ? linkOf(PATH[i - 1], PATH[i]) : null;
    if (l) { l.__done = true; refreshParticles(); }
  }
  function applyFailed(n){
    n.__pulse = false; n.__s = 1.25; n.__o = 1.0;
    var m = n.__core.material;
    m.color = new THREE.Color(C_FAILED);
    if (m.emissive) m.emissive = new THREE.Color(C_FAILED).multiplyScalar(0.5);
    syncGlow(n);
  }
  function applyRunning(n){
    n.__pulse = true;
    if (pulsers.indexOf(n) < 0) pulsers.push(n);
  }
  function refreshParticles(){
    applyLinkAccessors();
  }

  function flyOrb(from, to, onHit){
    var orb = makeOrbSprite(7.5, "#FFFFFF", "rgba(88,255,194,.95)");
    fg.scene().add(orb);
    var trail = [];
    for (var k = 0; k < 6; k++) {
      var s2 = makeOrbSprite(4.5 - k * 0.55, "rgba(201,255,228,.9)", "rgba(88,255,194,.6)");
      s2.material.opacity = 0.75 - k * 0.11;
      fg.scene().add(s2); trail.push(s2);
    }
    orbs.push({ orb: orb, trail: trail, from: from, to: to, t: 0, dur: 950, onHit: onHit, hist: [] });
  }

  function ripple(){
    for (var w = 0; w < 2; w++) {
      var mesh = new THREE.Mesh(
        new THREE.RingGeometry(1, 1.08, 64),
        new THREE.MeshBasicMaterial({ color: "#58FFC2", transparent: true,
                                      opacity: 0.9, side: THREE.DoubleSide, depthWrite: false }));
      mesh.position.set(0, 0, 0);
      fg.scene().add(mesh);
      ripples.push({ mesh: mesh, t: -w * 0.35 });
    }
  }

  function tick(t){
    TWEEN.update(t);
    // 星空：时间推进（逐星呼吸）+ 整体极缓旋转
    if (starsMat) starsMat.uniforms.uTime.value = t / 1000;
    if (stars) stars.rotation.y += 0.00016;
    NODES.forEach(function(n){
      var g = n.__obj; if (!g) return;
      var s = n.__s == null ? 1 : n.__s;
      if (n.__pulse) s = 1.5 * (1 + 0.12 * Math.sin(t / 170));
      g.scale.setScalar(s);
      var o = n.__o == null ? 0.88 : n.__o;
      g.traverse(function(m){
        if (m.material) {
          m.material.opacity = o * (m.__baseO == null ? 1 : m.__baseO);
          m.material.transparent = true;
        }
      });
    });
    for (var i = orbs.length - 1; i >= 0; i--) {
      var ob = orbs[i];
      ob.t += 16;
      var k = Math.min(ob.t / ob.dur, 1), e = easeIO(k);
      var x = ob.from[0] + (ob.to[0] - ob.from[0]) * e;
      var y = ob.from[1] + (ob.to[1] - ob.from[1]) * e;
      var z = ob.from[2] + (ob.to[2] - ob.from[2]) * e;
      ob.orb.position.set(x, y, z);
      ob.hist.unshift([x, y, z]);
      if (ob.hist.length > 24) ob.hist.pop();
      ob.trail.forEach(function(s2, ti){
        var p = ob.hist[(ti + 1) * 3];
        if (p) s2.position.set(p[0], p[1], p[2]);
      });
      if (k >= 1) {
        orbs.splice(i, 1);
        fg.scene().remove(ob.orb);
        ob.trail.forEach(function(s2){ fg.scene().remove(s2); });
        if (ob.onHit) ob.onHit();
      }
    }
    for (var r = ripples.length - 1; r >= 0; r--) {
      var rp = ripples[r];
      rp.t += 0.016;
      if (rp.t < 0) continue;
      var kk = rp.t / 1.4;
      if (kk >= 1) {
        fg.scene().remove(rp.mesh); ripples.splice(r, 1); continue;
      }
      rp.mesh.scale.setScalar(8 + kk * 132);
      rp.mesh.material.opacity = 0.9 * (1 - kk);
      if (CAM) rp.mesh.quaternion.copy(CAM.quaternion);
    }
    // 挑选模式：圈选光环扩散淡出（面向相机）
    for (var sr = selRings.length - 1; sr >= 0; sr--) {
      var ring = selRings[sr];
      ring.t += 0.016;
      var rk = ring.t / 0.9;
      if (rk >= 1) {
        fg.scene().remove(ring.mesh); selRings.splice(sr, 1); continue;
      }
      ring.mesh.scale.setScalar(3 + rk * 30);
      ring.mesh.material.opacity = 0.95 * (1 - rk);
      if (CAM) ring.mesh.quaternion.copy(CAM.quaternion);
    }
  }

  function focusStage(next){
    writeBridge(1);
    try { fg.controls().autoRotate = false; } catch (e) {}
    var vg = document.getElementById("snet3d-vignette");
    if (vg) vg.style.opacity = 1;
    try { fg.backgroundColor(C_BG_FOCUS); } catch (e) {}   // 聚焦时沉入更深的虚空
    PATHSET_FADE();
    fg.cameraPosition(CAM_HOME, { x: 0, y: 0, z: 0 }, 950);
    setTimeout(next, 1000);
  }
  function PATHSET_FADE(){
    NODES.forEach(function(n){
      if (PATH.indexOf(n.id) >= 0) return;
      new TWEEN.Tween(n).to({ __o: 0.06, __s: 0.35 }, 900).easing(TWEEN.Easing.Cubic.InOut).start();
    });
  }
  function extractStage(next){
    PATH.forEach(function(sid, i){
      var n = nodeById[sid]; if (!n) return;
      new TWEEN.Tween(n).to({
        x: pipelineX(i), y: pipelineY(i), z: 0, __s: 1.25, __o: 1.0,
      }, 1550).easing(TWEEN.Easing.Cubic.InOut).start();
      if (!D.labels && !n.__pipelabel) {
        n.__pipelabel = true;
        var lb = makeLabel(n.name + (n.v ? "  v" + n.v : ""));
        lb.position.set(0, 7.4, 0);
        n.__obj.add(lb);
      }
    });
    setTimeout(next, 1650);
  }
  function linkStage(next){
    LINKS.forEach(function(l){ if (l.path) l.__lit = true; });
    applyLinkAccessors();
    writeBridge(3);
    setTimeout(next, 450);
  }
  function runFlow(startIdx, instant){
    if (st3.active && !instant) return;
    st3.active = true;
    var i = startIdx;
    function step(){
      if (i >= PATH.length) { finishAll(); return; }
      var sid = PATH[i], n = nodeById[sid];
      var s = STATUS[sid] || "pending";
      if (!n) { i++; step(); return; }
      if (s === "done") { applyDone(n, i); i++; writeBridge(4); step(); return; }
      if (s === "failed") { applyFailed(n); return; }
      if (s === "running") {
        var from = i === 0
          ? [pipelineX(-1.4), 0, 0]
          : (function(){ var p = nodeById[PATH[i - 1]]; return [p.x, p.y, p.z]; })();
        var to = [n.x, n.y, n.z];
        var fly = function(){ flyOrb(from, to, function(){ applyRunning(n); }); };
        if (instant) fly(); else setTimeout(fly, 120);
        return;
      }
    }
    step();
  }
  function finishAll(){
    var allDone = PATH.every(function(id){ return STATUS[id] === "done"; });
    if (!allDone) { writeBridge(4); return; }
    if (st3.stage < 5) {
      st3.stage = 5;
      ripple();
      PATH.forEach(function(sid){
        var n = nodeById[sid];
        if (n && n.__core && n.__core.material.emissive) {
          n.__core.material.emissive = new THREE.Color(C_DONE).multiplyScalar(0.95);
        }
      });
      setTimeout(function(){ writeBridge(6); }, 1500);
    }
  }

  /* ==================== 挑选动画：逐个圈选本次所需技能 ==================== */
  var selStarted = false;
  function selDoneHit(){
    // 已播过（桥/完成标记任一在即视为完成，rerun 重建 iframe 不重播）
    var flag = false;
    try { flag = (window.parent.__skillNetSelectDone || "") === "done"; } catch (e) { flag = true; }
    return flag || SELRESUME;
  }
  function finishSelect(){
    try { fg.zoomToFit(700, 60); } catch (e) {}
    setStatus("✅ 已选中 " + PATH.length + " 个技能，即将返回对话开始执行…");
    // 延迟 1.2s 再写完成标记：先让 zoomToFit 全景播完——选中(霓虹)与
    // 未选中(灰黑)技能球同框一览，之后看门狗才触发自动返回
    setTimeout(function(){
      writeBridge(7, SEL_RUNID);
      try { window.parent.__skillNetSelectDone = "done"; } catch (e) {}
      try { window.parent.postMessage({ source: "skill-net", selDone: true,
            runId: RUNID }, "*"); } catch (e) {}
    }, 1200);
  }
  function selectStage(i){
    if (i >= PATH.length) { finishSelect(); return; }
    var n = nodeById[PATH[i]];
    if (!n) { selectStage(i + 1); return; }
    setStatus("🎯 挑选技能 " + (i + 1) + "/" + PATH.length + "：「" +
              escapeHtml(String(n.name || n.id)) + "」");
    try { fg.controls().autoRotate = false; } catch (e) {}
    // 相机飞到节点正前方（3d-force-graph 内置平滑过渡）
    fg.cameraPosition(
      { x: n.x || 0, y: n.y || 0, z: (n.z || 0) + 42 },
      { x: n.x || 0, y: n.y || 0, z: n.z || 0 }, 650);
    // 到位后：节点放大 + 光晕增强 + 霓虹圈选光环
    setTimeout(function(){
      n.__s = 1.75; n.__o = 1.0;
      if (n.__glow) n.__glow.scale.setScalar(46);
      try {
        var mesh = new THREE.Mesh(
          new THREE.RingGeometry(1, 1.06, 64),
          new THREE.MeshBasicMaterial({ color: n.color || "#00FF88",
                transparent: true, opacity: 0.95,
                side: THREE.DoubleSide, depthWrite: false }));
        mesh.position.set(n.x || 0, n.y || 0, n.z || 0);
        fg.scene().add(mesh);
        selRings.push({ mesh: mesh, t: 0 });
      } catch (e) {}
      setTimeout(function(){
        // 回落节点原状，进入下一个（圈选轨迹保留在光环淡出记忆中）
        n.__s = 1.0; n.__o = null;
        if (n.__glow) n.__glow.scale.setScalar(30);
        selectStage(i + 1);
      }, 1050);
    }, 700);
  }
  function beginSelect(){
    if (selStarted) return;
    selStarted = true;
    if (!PATH.length) { finishSelect(); return; }
    if (selDoneHit()) {
      setStatus("✅ 已选中 " + PATH.length + " 个技能（断点续播跳过动画）");
      finishSelect();
      return;
    }
    writeBridge(6, SEL_RUNID);
    selectStage(0);
  }

  function instantResume(){
    try { fg.controls().autoRotate = false; } catch (e) {}
    var vg = document.getElementById("snet3d-vignette");
    if (vg) vg.style.opacity = 1;
    try { fg.backgroundColor(C_BG_FOCUS); } catch (e) {}
    var pos = (BRIDGE && BRIDGE.nodePos) || {};
    NODES.forEach(function(n){
      var p = pos[n.id];
      if (p) { n.x = p[0]; n.y = p[1]; n.z = p[2]; }
    });
    fg.refresh();
    LINKS.forEach(function(l){ if (l.path) l.__lit = true; });
    applyLinkAccessors();
    if (BRIDGE && BRIDGE.cam) fg.cameraPosition(
      { x: BRIDGE.cam[0], y: BRIDGE.cam[1], z: BRIDGE.cam[2] }, { x: 0, y: 0, z: 0 }, 0);
    else fg.cameraPosition(CAM_HOME, { x: 0, y: 0, z: 0 }, 0);
    setTimeout(function(){ runFlow(0, true); }, 250);
  }
  function beginSequence(){
    if (started) return;
    started = true;
    if (SELECT) { beginSelect(); return; }   // 挑选模式：独立流程（圈选→自动返回）
    if (!PATH.length) {
      setStatus("✅ 3D 星云渲染中（" + NODES.length + " 节点 · 安静模式）");
      return;
    }
    if (RESUME) { instantResume(); return; }
    focusStage(function(){
      extractStage(function(){
        linkStage(function(){
          writeBridge(4);
          runFlow(0, false);
        });
      });
    });
  }

  function boot3D(){
    if (SETTLED) return;
    try {
      var el = document.getElementById("snet3d-graph");
      fg = ForceGraph3D()(el)
        .backgroundColor(C_BG)
        .nodeLabel(function(n){
          return n.name + (PICK ? (n.__picked ? "　✅ 已选" : "　·　点击勾选")
                 : (n.desc ? "　·　💡 点击查看详情" : "")); })
        .onNodeClick(function(n){
          if (PICK) { togglePick(n); return; }     // 挑选模式：点球即勾选
          if (!SELECT) showSkillDetail(n); })
        .nodeThreeObject(makeNode)
        .nodeRelSize(4.6)
        .graphData({ nodes: NODES, links: LINKS });
      applyLinkAccessors();
      var scene = fg.scene();
      if (!BIG) {
        scene.add(new THREE.AmbientLight(0xffffff, 0.55));
        var dir = new THREE.DirectionalLight(0x9fd8ff, 0.9);
        dir.position.set(80, 160, 120);
        scene.add(dir);
        var rim = new THREE.PointLight(0x00ff88, 0.55, 900);  // 霓虹绿轮廓补光
        rim.position.set(-160, -80, 160);
        scene.add(rim);
      }
      initStars(scene);
      CAM = fg.camera();
      if (RESUME || (SELECT && SELRESUME)) {
        var pos = (BRIDGE && BRIDGE.nodePos) || {};
        NODES.forEach(function(n){
          var p = pos[n.id];
          if (p) { n.x = p[0]; n.y = p[1]; n.z = p[2]; }
        });
        freezeSim();
      } else {
        fg.d3Force("charge").strength(-130);
        fg.d3VelocityDecay(0.32);
        fg.controls().autoRotate = !!D.auto;
        fg.controls().autoRotateSpeed = 2.2;
        fg.onEngineStop(function(){ if (!st3.active) { freezeSim(); beginSequence(); } });
        setTimeout(function(){ if (!st3.active) { freezeSim(); beginSequence(); } }, 3200);
      }
      SETTLED = true; MODE = "3d";
      (function loop(t){ tick(t || 0); requestAnimationFrame(loop); })(0);
      // 首屏自动取景：让全部节点充满视野（力导向收敛后再缩放一次）
      setTimeout(function(){ try { fg.zoomToFit(600, 80); } catch (e) {} }, 1300);
      setTimeout(function(){ try { fg.zoomToFit(500, 60); } catch (e) {} }, 2900);
      window.updateSkillNetStatus = function(statusJson){
        try {
          STATUS = JSON.parse(statusJson) || {};
          st3.active = false;
          runFlow(0, true);
        } catch (e) {}
      };
      setStatus("✅ 3D 星云渲染中（" + NODES.length + " 节点"
        + (PATH.length ? " · 路径 " + PATH.length + " 步" : "") + "）");
      try { console.log("[SkillNet] graphData=" + JSON.stringify({ nodes: NODES.length, links: LINKS.length, path: PATH, status: STATUS }).slice(0, 500)); } catch (e) {}
    } catch (e) {
      showError("3D 初始化异常: " + e.message + " → 尝试 ECharts 2D");
      tryECharts();
    }
  }

  /* ==================== 7. 启动 + 总看门狗 ==================== */
  function startLoad(){
    loadChain(LIB_3D, 0, boot3D, function(err){
      try { console.warn("[SkillNet] 3D 库加载失败: " + err); } catch (e) {}
      tryECharts();
    });
    // 总看门狗：无论卡在哪个源，20s 内必出画面
    setTimeout(function(){
      if (!SETTLED) pureCSS("加载超时（20s 看门狗触发）");
    }, 20000);
  }
  setStatus("⏳ HTML 注入成功，正在加载渲染库（国内 CDN）…");
  if (IS_EVENT) {
    // 通信层等首个 render event 注入 payload 再启动（保留兼容）
    sendToParent({ type: "streamlit:componentReady" });
    window.addEventListener("message", function(ev){
      var d = ev.data || {};
      if (d.type !== "streamlit:render" || window.__SN_GOT) return;
      window.__SN_GOT = true;
      var p = (d.args || {}).payload;
      try { initData(typeof p === "string" ? JSON.parse(p) : (p || {})); }
      catch (e2) { initData({}); }
      if ((d.args || {}).height) {
        try { sendToParent({ type: "streamlit:setFrameHeight",
                             height: (d.args || {}).height }); } catch (e3) {}
      }
      startLoad();
    });
  } else {
    initData(SNET_DATA);
    startLoad();
  }
})();
"""
