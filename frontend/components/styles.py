# -*- coding: utf-8 -*-
"""styles.py —— Nexus 全局主题样式（WorkBuddy 截图对齐版，2026-09-28）。

视觉基准（用户提供的 WorkBuddy 5.8.2 截图）：
- 侧边栏浅灰绿纯色（#EAF2EC），主内容区近白（#FBFCFB），无花哨渐变；
- 大圆角（卡片 20px / 输入 16px / 胶囊按钮 999px）+ 极柔和阴影；
- 灰绿主色 #3E7C5B，文字近黑 #212B26 / 次要 #71806F；
- 底部输入 dock：白底半透明 + backdrop 模糊 + 向上柔影，悬浮固定。

铁律：dock 的**定位声明保持四次修复定稿版原样**（:has 双条件 + fixed +
padding-left:264px + 反向复位空壳），本次仅焕新视觉属性，绝不动定位。
"""

PAGE_CSS = """
<style>
:root{
  --p:#3E7C5B;          /* 主色：灰绿 */
  --ph:#33684D;         /* 主色 hover */
  --pl:#E3F0E8;         /* 浅绿衬底 */
  --sf:#FFFFFF;         /* 表面白 */
  --bg:#FBFCFB;         /* 主区底色（近白） */
  --side:#EAF2EC;       /* 侧边栏浅灰绿 */
  --tx:#212B26;         /* 主文字 */
  --tx2:#71806F;        /* 次要文字 */
  --bd:#E3EAE5;         /* 边框 */
  --err:#D9534F;
  --side-w:300px;       /* 侧边栏实测宽度（真机采证 2026-09-28） */
  --r-lg:20px;--r-md:14px;--r-sm:10px;
  --sh-card:0 2px 10px rgba(33,64,48,.05);
  --sh-pop:0 8px 28px rgba(33,64,48,.12);
}
/* 隐藏右上角 Streamlit 官方 Deploy/工具栏（对齐 WorkBuddy 顶栏） */
[data-testid="stToolbar"]{display:none !important;}
html,body,[class*="css"],button,input,textarea{font-family:"Microsoft YaHei","微软雅黑","PingFang SC",sans-serif !important;}

/* ============ 全局画布 ============ */
.stApp{background:var(--bg) !important;}
#MainMenu{visibility:hidden;}footer{visibility:hidden;}
/* 细滚动条（淡绿，圆润） */
::-webkit-scrollbar{width:8px;height:8px;}
::-webkit-scrollbar-thumb{background:#C9DACF;border-radius:8px;}
::-webkit-scrollbar-thumb:hover{background:#AECABB;}
::-webkit-scrollbar-track{background:transparent;}

/* ============ 侧边栏（WorkBuddy：浅灰绿纯色 + 白底胶囊选中态） ============ */
[data-testid="stSidebar"]{background:var(--side) !important;border-right:1px solid #E0EAE2;}
[data-testid="stSidebar"] .sa-brand{font-size:1.45rem;font-weight:700;color:#1F5C43;letter-spacing:.5px;}
[data-testid="stSidebar"] .sa-brand-sub{font-size:.78rem;color:#7A8F84;margin-top:-2px;}
.sa-nav-hint{font-size:.72rem;color:#8FA69A;letter-spacing:2px;margin-bottom:2px;}
[data-testid="stSidebar"] label[data-testid="stWidgetLabel"] p{font-size:.92rem;}
/* 导航 radio：选项胶囊化，选中=白底+深绿字+轻阴影 */
[data-testid="stSidebar"] [data-testid="stRadio"] label{border-radius:12px;padding:5px 10px;margin:1px 0;transition:background .15s,box-shadow .15s;}
[data-testid="stSidebar"] [data-testid="stRadio"] label:hover{background:rgba(255,255,255,.72);}
[data-testid="stSidebar"] [data-testid="stRadio"] label:has(input:checked){background:#FFFFFF;box-shadow:0 1px 6px rgba(33,64,48,.08);}
[data-testid="stSidebar"] [data-testid="stRadio"] label:has(input:checked) div{color:var(--p) !important;font-weight:600;}

/* ============ 通用组件 ============ */
.sa-brand{font-size:20px;font-weight:700;color:var(--p);padding-top:4px;}
.sa-brand-sub{font-size:12px;color:var(--tx2);margin-top:2px;}
.sa-hero{font-size:26px;font-weight:700;color:var(--tx);margin:6px 0 2px;}
.sa-subtitle{font-size:13px;color:var(--tx2);margin-bottom:8px;}
.sa-tag{display:inline-block;background:var(--pl);color:var(--p);font-size:12px;border-radius:999px;padding:3px 12px;margin:4px 0 4px;}
/* 输入类：白底 + 淡边 + 大圆角 */
[data-testid="stTextArea"] textarea,[data-testid="stChatInput"] textarea{
  background:var(--sf) !important;border:1px solid var(--bd) !important;border-radius:16px !important;
  padding:12px 18px !important;font-size:15px !important;color:var(--tx) !important;}
[data-testid="stTextArea"] textarea:focus,[data-testid="stChatInput"] textarea:focus{
  border-color:var(--p) !important;box-shadow:0 0 0 3px rgba(62,124,91,.12) !important;}
/* 胶囊 Pills */
[data-testid="stPills"] button{border-radius:999px !important;background:var(--sf) !important;color:var(--p) !important;border:1px solid var(--bd) !important;padding:5px 18px !important;font-size:14px !important;}
[data-testid="stPills"] button[aria-checked="true"],[data-testid="stPills"] button[aria-pressed="true"]{background:var(--p) !important;color:#ffffff !important;border-color:var(--p) !important;}
/* 按钮：统一胶囊 + 柔影。
   选择器双保险：新 Streamlit 的按钮自带 data-testid=stBaseButton-*，
   而 .stButton 包装壳只存在于非 columns 位置（columns 内按钮无壳，
   旧选择器命不中 → 回落官方默认红 #FF4B4B，真机采证实锤）。 */
button[data-testid="stBaseButton-primary"]{background:var(--p) !important;border:1px solid var(--p) !important;color:#fff !important;border-radius:999px !important;box-shadow:0 1px 6px rgba(62,124,91,.22) !important;transition:background .15s,box-shadow .15s;}
button[data-testid="stBaseButton-primary"]:hover{background:var(--ph) !important;border-color:var(--ph) !important;box-shadow:0 2px 10px rgba(62,124,91,.3) !important;}
button[data-testid="stBaseButton-secondary"]{background:var(--sf) !important;color:var(--p) !important;border:1px solid var(--bd) !important;border-radius:999px !important;transition:border-color .15s,background .15s;}
button[data-testid="stBaseButton-secondary"]:hover{border-color:var(--p) !important;background:var(--pl) !important;}
.stButton>button[kind="primary"]{background:var(--p) !important;border:1px solid var(--p) !important;color:#fff !important;border-radius:999px !important;box-shadow:0 1px 6px rgba(62,124,91,.22) !important;transition:background .15s,box-shadow .15s;}
.stButton>button[kind="primary"]:hover{background:var(--ph) !important;border-color:var(--ph) !important;box-shadow:0 2px 10px rgba(62,124,91,.3) !important;}
.stButton>button[kind="secondary"],.stButton>button{background:var(--sf) !important;color:var(--p) !important;border:1px solid var(--bd) !important;border-radius:999px !important;transition:border-color .15s,background .15s;}
.stButton>button[kind="secondary"]:hover,.stButton>button:hover{border-color:var(--p) !important;background:var(--pl) !important;}
[data-testid="stChatInput"] button,[data-testid="stChatInputSubmit"]{
  background:var(--p) !important;border:1px solid var(--p) !important;color:#fff !important;
  border-radius:50% !important;box-shadow:0 2px 8px rgba(62,124,91,.3) !important;}
/* 聊天消息：白底圆角卡片感 */
[data-testid="stChatMessage"]{padding-top:6px !important;padding-bottom:6px !important;}
[data-testid="stChatMessage"] [data-testid="stChatMessageContent"]{background:var(--sf);border:1px solid var(--bd);border-radius:var(--r-lg);box-shadow:var(--sh-card);}

/* ============ 卡片族（统一：白底/大圆角/极柔影） ============ */
.sa-card{background:var(--sf);border:1px solid var(--bd);border-radius:var(--r-lg);padding:14px 18px;margin:8px 0;border-left:4px solid var(--p);box-shadow:var(--sh-card);}
.sa-h-row{display:flex;gap:8px;margin:3px 0;align-items:baseline;}
.sa-h-label{flex:none;font-size:12px;color:var(--p);background:var(--pl);border-radius:999px;padding:1px 9px;}
.sa-h-original{font-size:13px;color:var(--tx2);word-break:break-all;}
.sa-h-enhanced{font-size:14px;color:var(--tx);word-break:break-all;}
.sa-h-meta{font-size:12px;color:var(--tx2);margin-top:6px;display:flex;gap:8px;align-items:center;flex-wrap:wrap;}
.sa-badge-ok{background:var(--pl);color:var(--p);border-radius:999px;padding:2px 10px;font-size:12px;}
.sa-badge-err{background:#FBEAE9;color:var(--err);border-radius:999px;padding:2px 10px;font-size:12px;}
.sa-system{background:#F0F4F1;color:#5C6B62;font-size:13px;font-style:italic;border:1px solid var(--bd);border-radius:12px;padding:8px 14px;margin:6px 0;word-break:break-all;}
.sa-net{border-left-color:var(--p);}
.sa-net-step{padding:7px 12px;border-left:3px solid var(--bd);margin:6px 0;background:var(--sf);border-radius:8px;font-size:.92rem;color:var(--tx);}
/* 执行中卡片：琥珀底 + 流光扫过 + 脉冲光晕（「这一步正在动」的直觉感知） */
.sa-net-step.sa-net-running{border-left-color:#E8B93E;background:linear-gradient(110deg,#FDF6E3 0%,#FBEBC4 45%,#FDF6E3 85%);background-size:220% 100%;animation:saSheen 2s linear infinite,saPulseStep 1.8s ease-in-out infinite;}
@keyframes saPulseStep{0%,100%{box-shadow:0 0 0 0 rgba(232,185,62,.32)}50%{box-shadow:0 0 0 5px rgba(232,185,62,.1)}}
.sa-net-step.sa-net-done{border-left-color:#97C459;background:#F1F8E9;}
.sa-net-step.sa-net-failed{border-left-color:#D9534F;background:#FBEAE9;}
.sa-net-step.sa-net-skipped{border-left-color:#D3D1C7;color:var(--tx2);}
.sa-net-sub{color:var(--tx2);font-size:.84rem;margin-top:2px;word-break:break-all;}

/* ============ 工作台（标题栏 / dock / 锁条） ============ */
.sa-worktop{display:flex;align-items:center;gap:10px;background:var(--sf);border:1px solid var(--bd);border-radius:var(--r-lg);padding:12px 18px;margin:2px 0 10px;box-shadow:var(--sh-card);}
.sa-worktop-title{font-size:1.12rem;font-weight:700;color:var(--tx);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;}
.sa-worktop-dot{width:9px;height:9px;border-radius:50%;flex:none;}
.sa-worktop-dot.run{background:#E8B93E;box-shadow:0 0 0 3px #E8B93E33;}
.sa-worktop-dot.idle{background:#9BB8AC;}
.sa-worktop-sub{font-size:.76rem;color:var(--tx2);}
.sa-input-bar{background:var(--sf);border:1px solid var(--bd);border-radius:var(--r-lg);padding:10px 12px 6px;box-shadow:var(--sh-card);}
.stTextArea textarea{border-radius:16px;border:1px solid var(--bd);background:var(--sf);transition:border-color .15s,box-shadow .15s;}
.stTextArea textarea:focus{border-color:var(--p)!important;box-shadow:0 0 0 3px rgba(62,124,91,.12)!important;outline:none;}
/* 执行中锁条：固定覆盖主区底部输入区（left 随侧栏实测宽度对齐）。
   z-index 必须高于 dock(9999)——曾用 9990 被 dock 整层盖住（用户看不到锁）。
   文字闪烁动画强化「系统正在运转」感知。 */
.sa-lock-bar{position:fixed;right:136px;bottom:14px;left:calc(var(--side-w) + 18px);z-index:10000;background:#FFF9E8;border:1.5px solid #E8B93E;color:#7A5B12;border-radius:14px;padding:10px 16px;font-size:.92rem;font-weight:600;display:flex;gap:10px;align-items:center;box-shadow:0 4px 14px rgba(232,185,62,.3);pointer-events:none;animation:saBlink 1.6s ease-in-out infinite;}
.sa-lock-blink{display:inline-block;animation:saPulseIco 1.2s ease-in-out infinite;}

/* ============ 沉浸式执行反馈（2026-09-28） ============ */
/* 全局执行状态条：脉冲边框 + 底色流光，呈现「系统全神贯注运转」 */
.sa-exec-status{display:flex;align-items:center;gap:10px;background:linear-gradient(110deg,#F2FAF5 0%,#E3F3EA 40%,#F2FAF5 80%);background-size:220% 100%;border:1.5px solid #3E7C5B;border-radius:14px;padding:11px 16px;margin:8px 0;color:#21402F;font-size:.95rem;font-weight:600;box-shadow:0 2px 12px rgba(62,124,91,.18);animation:saSheen 2.2s linear infinite,saPulseBox 1.8s ease-in-out infinite;}
.sa-exec-status.sa-exec-handoff{background:linear-gradient(110deg,#FFF9E8 0%,#FFF1C2 40%,#FFF9E8 80%);background-size:220% 100%;border-color:#E8B93E;color:#7A5B12;animation:saSheen 2.2s linear infinite,saPulseBox 1.8s ease-in-out infinite;box-shadow:0 2px 12px rgba(232,185,62,.22);}
.sa-exec-status.sa-exec-warn{background:linear-gradient(110deg,#FFF3F4 0%,#FFE2E6 40%,#FFF3F4 80%);background-size:220% 100%;border-color:#E36C7E;color:#8C2F3F;animation:saSheen 2.2s linear infinite;box-shadow:0 2px 12px rgba(227,108,126,.2);}
.sa-exec-ico{display:inline-block;font-size:1.05rem;animation:saPulseIco 1.2s ease-in-out infinite;}
/* 动态省略号：执行中/交接文案尾部跳动的 ... */
.sa-ellip::after{display:inline-block;width:1.5em;text-align:left;vertical-align:bottom;content:"";animation:saDots 1.4s steps(1,end) infinite;}
@keyframes saBlink{0%,100%{opacity:1}50%{opacity:.55}}
@keyframes saPulseIco{0%,100%{transform:scale(1)}50%{transform:scale(1.22)}}
@keyframes saPulseBox{0%,100%{box-shadow:0 2px 12px rgba(62,124,91,.18)}50%{box-shadow:0 2px 20px rgba(62,124,91,.34)}}
@keyframes saSheen{0%{background-position:120% 0}100%{background-position:-120% 0}}
@keyframes saDots{0%{content:""}25%{content:"."}50%{content:".."}75%{content:"..."}100%{content:""}}

/* 「⏹ 终止执行」按钮（执行中替代发送按钮，components.html iframe 渲染）。
   iframe 位于 dock 的 c_send 列内（dock 本身 fixed 悬浮）→ 按钮流内定位
   即与发送按钮完全同位，无需 fixed（iframe 内 fixed 相对自身 0 高视口会不可见）。 */
.sa-abort-btn{display:block;width:100%;box-sizing:border-box;background:linear-gradient(135deg,#E35D6A,#C94A58);color:#fff;border:none;border-radius:12px;padding:10px 6px;font-size:.88rem;font-weight:700;cursor:pointer;box-shadow:0 4px 16px rgba(227,93,106,.4);font-family:inherit;}
.sa-abort-btn:hover{background:linear-gradient(135deg,#F06A77,#D55563);}
.sa-abort-btn:disabled{opacity:.7;cursor:wait;}

/* ============ 底部悬浮输入 dock（滚动固定 = 定位声明原样保留） ============ */
/* 锁定底部悬浮：含锚点的块容器强制 fixed（!important 防默认样式覆盖）。
   fixed 相对视口定位 → 页面滚动时 dock 恒在视口底部，不随内容滚走。 */
div[data-testid="stVerticalBlock"] > div:has(div#fixed-input-area){
  position:fixed !important;bottom:0 !important;left:0 !important;right:0 !important;
  z-index:9999 !important;
  background-color:rgba(251,253,251,.92) !important;
  -webkit-backdrop-filter:blur(12px) !important;backdrop-filter:blur(12px) !important;
  padding:10px 30px 18px calc(var(--side-w) + 20px) !important;border-top:1px solid #E8EFE9 !important;
  box-shadow:0 -6px 24px rgba(33,64,48,.07) !important;}
/* 反向复位（白条根除）：同一选择器还会命中内层"仅含锚点的空壳"，
   用 :not(:has(HorizontalBlock)) 识别它并彻底隐身，绝无叠层 */
div[data-testid="stVerticalBlock"] > div:has(div#fixed-input-area):not(:has([data-testid="stHorizontalBlock"])){
  position:static !important;background:none !important;border:none !important;
  box-shadow:none !important;padding:0 !important;height:0 !important;
  overflow:hidden !important;visibility:hidden !important;}
#fixed-input-area{display:none;}
/* dock 内输入框：白底胶囊化（对齐截图输入框观感） */
div:has(div#fixed-input-area) textarea{background-color:#ffffff !important;border:1px solid #E3EAE5 !important;box-shadow:none !important;resize:none !important;border-radius:16px !important;}
div:has(div#fixed-input-area) textarea:focus{border-color:#3E7C5B !important;box-shadow:0 0 0 3px rgba(62,124,91,.12) !important;outline:none;}
/* dock 内列间距收敛 */
div:has(div#fixed-input-area) [data-testid="stHorizontalBlock"]{gap:10px !important;}
.stButton button[kind="primary"]{border-radius:999px;}
/* 设置页卡片 */
.sa-set-card{background:var(--sf);border:1px solid var(--bd);border-radius:var(--r-lg);padding:16px 20px;margin:8px 0;box-shadow:var(--sh-card);}
/* Skill Net 3D 容器（内部深空画布由组件自身绘制，外壳随全局浅色） */
.sa-3d-wrap{border:1px solid var(--bd);border-radius:var(--r-lg);overflow:hidden;background:#0B0F19;box-shadow:var(--sh-card);}

/* ============ Skill 挑选模式：隐藏完成按钮容器 ============ */
/* 选择器双命中（内层锚点空壳 + 外层 container 包装）恰好都要隐藏；
   visibility:hidden 下原生 .click() 照常派发（看门狗/组件程序化点击） */
div[data-testid="stVerticalBlock"] > div:has(div#select-done-anchor){
  height:0!important;min-height:0!important;overflow:hidden!important;
  visibility:hidden!important;padding:0!important;margin:0!important;border:none!important;}
</style>
"""
