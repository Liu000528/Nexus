# -*- coding: utf-8 -*-
"""utils.py —— 后端 API 请求封装（前端唯一的服务器通信出口）。

约定（见 docs/《Nexus前后端接口约定文档》）：
- 所有业务端点统一前缀 /api，BaseURL 见 frontend/config.py；
- 智谱 API Key 由调用方传入，统一拼进请求头 X-Zhipu-Key（不落盘）；
- execute 为 NDJSON 流（每行一个 JSON 事件），execute_stream() 逐行解析；
- 非成功响应统一抛 NexusAPIError（携带后端返回的中文 detail，可直接展示）。
"""
import json

import requests

from frontend.config import API_PREFIX, BACKEND_BASE_URL

# 专用会话：禁用环境代理——本机开了系统代理时，访问 127.0.0.1 会被代理劫持
# （实测表现为 502 "upstream connect failed"），前后端本地通信必须直连。
_SESSION = requests.Session()
_SESSION.trust_env = False


class NexusAPIError(Exception):
    """后端调用异常：status 为 HTTP 状态码，message 为可直接展示的中文说明。"""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def _headers(api_key=None):
    h = {"Content-Type": "application/json"}
    if api_key:
        h["X-Zhipu-Key"] = api_key
    return h


def _url(path):
    return BACKEND_BASE_URL + API_PREFIX + path


def _request(method, path, api_key=None, json_body=None, timeout=120):
    """统一请求入口：把 HTTP/网络异常翻译为 NexusAPIError（中文、可直接展示）。"""
    try:
        resp = _SESSION.request(method, _url(path), headers=_headers(api_key),
                                json=json_body, timeout=timeout)
    except requests.ConnectionError:
        raise NexusAPIError(0, "无法连接后端服务（%s）。请确认后端窗口已启动"
                               "（uvicorn，端口 8000）。" % BACKEND_BASE_URL)
    except requests.Timeout:
        raise NexusAPIError(504, "后端响应超时，请稍后重试。")
    if resp.status_code >= 400:
        try:
            detail = resp.json().get("detail", resp.text[:200])
        except Exception:
            detail = resp.text[:200]
        raise NexusAPIError(resp.status_code, str(detail))
    return resp.json() if resp.content else {}


# ============ 任务管理（无需 Key） ============
def get_tasks():
    return _request("GET", "/tasks")


def create_task(name=""):
    return _request("POST", "/tasks", json_body={"name": name})


def load_history(task_id):
    return _request("GET", "/tasks/%s/history" % task_id)


def save_history(task_id, messages):
    return _request("POST", "/tasks/%s/history" % task_id,
                    json_body={"messages": messages})


def delete_task(task_id):
    return _request("DELETE", "/tasks/%s" % task_id)


def rename_task(task_id, name):
    """重命名任务（PUT /api/tasks/{task_id}，只改元数据 name）。"""
    return _request("PUT", "/tasks/%s" % task_id, json_body={"name": name})


def get_pending_plan(task_id):
    """查询任务内最近一个未完成的 Skill Net 计划（「继续执行」恢复链路）。

    返回 {found, question, original, start_index, steps(全量含状态),
    total}；found=False 表示没有可恢复的任务。
    """
    return _request("GET", "/tasks/%s/pending" % task_id, timeout=30)


# ============ 技能库（无需 Key） ============
def list_skills():
    return _request("GET", "/skills")


# ============ 对话链路（需 Key） ============
def verify_key(api_key, model):
    return _request("POST", "/verify_key", api_key=api_key,
                    json_body={"model": model}, timeout=60)


def plan(task_id, question, original, model, api_key, restrict_ids=None):
    """Skill Net 同步规划（/api/plan）：先拿计划再执行（失败可重试/跳过）。

    restrict_ids（2026-09-30 手动挑选模式）：限定技能绑定范围——分解照常，
    检索候选与绑定只在这些技能中进行；None=全库。
    返回 {mode, steps, note, answer, error, archived}；
    mode=direct 时 answer 为直答内容（前端短路展示）；mode=error 时 error 可展示。
    timeout 600：规划为一次 GLM 调用（后端上限 300s）+ 网络余量。
    """
    body = {"task_id": task_id, "question": question,
            "original": original, "model": model}
    if restrict_ids:
        body["restrict_ids"] = [str(x) for x in restrict_ids]
    return _request("POST", "/plan", api_key=api_key,
                    json_body=body, timeout=600)


def enhance(text, model, api_key, uploaded_files=None):
    """提示词增强（/api/enhance）；uploaded_files 非空时后端在增强输入
    附加 [用户上传文件] 块，让增强词覆盖「针对上传文件做 XX」的意图。"""
    body = {"text": text, "model": model}
    if uploaded_files:
        body["uploaded_files"] = [str(p) for p in uploaded_files]
    return _request("POST", "/enhance", api_key=api_key, json_body=body)


def upload_files(attachments, task_id, api_key):
    """multipart 上传附件到 /api/upload（2026-09-29）。

    attachments: 附件列表，支持两种形态——
    - dict（2026-09-30 物化快照）：{"name", "data"(bytes), "type"}——
      发送回调在 widget 存活期物化的字节，彻底规避 UploadedFile
      在 uploader 重置后失效/读空的风险；
    - Streamlit UploadedFile（兼容旧路径）：按 name/getvalue() 读取。
    返回 {ok, task_id, files:[{name, path, size}], message}——path 为
    服务端绝对路径，随 enhance 请求回传并驱动 plan/execute 的自动扫描
    注入。注意：**绝不能复用 _request/_headers**（会带 Content-Type:
    application/json，multipart 必须让 requests 自行生成 boundary）。
    """

    def _tuple(att):
        if isinstance(att, dict):
            return (str(att.get("name") or "附件"),
                    att.get("data") or b"",
                    att.get("type") or "application/octet-stream")
        return (str(getattr(att, "name", "") or "附件"),
                att.getvalue(),
                getattr(att, "type", "") or "application/octet-stream")

    payload = [("files", _tuple(a)) for a in (attachments or [])
               if _tuple(a)[1]]
    headers = {"X-Zhipu-Key": api_key} if api_key else {}
    try:
        resp = _SESSION.post(_url("/upload"), headers=headers,
                             data={"task_id": task_id},
                             files=payload, timeout=300)
    except requests.ConnectionError:
        raise NexusAPIError(0, "无法连接后端服务（%s）。请确认后端窗口已启动"
                               "（uvicorn，端口 8000）。" % BACKEND_BASE_URL)
    except requests.Timeout:
        raise NexusAPIError(504, "附件上传超时，请稍后重试。")
    if resp.status_code >= 400:
        try:
            detail = resp.json().get("detail", resp.text[:200])
        except Exception:
            detail = resp.text[:200]
        raise NexusAPIError(resp.status_code, str(detail))
    return resp.json()


def search(task_id, text, original, model, api_key, top_k=3):
    return _request("POST", "/search", api_key=api_key,
                    json_body={"task_id": task_id, "text": text,
                               "original": original, "model": model,
                               "top_k": top_k})


def recommend(question, hits, model, api_key):
    return _request("POST", "/recommend", api_key=api_key,
                    json_body={"question": question, "hits": hits,
                               "model": model})


def direct(text, model, api_key):
    return _request("POST", "/direct", api_key=api_key,
                    json_body={"text": text, "model": model})


def generate_skill_draft(question, enhanced_text, model, api_key):
    return _request("POST", "/generate_skill_draft", api_key=api_key,
                    json_body={"question": question,
                               "enhanced_text": enhanced_text,
                               "model": model})


def save_skill(draft, api_key):
    return _request("POST", "/save_skill", api_key=api_key,
                    json_body={"draft": draft})


def scan_skills(api_key):
    return _request("POST", "/scan", api_key=api_key, timeout=300)


# ============ 执行端点（NDJSON 流式） ============
def execute_stream(task_id, question, model, api_key,
                   skill_ids=None, original="",
                   steps=None, done_context=None, start_index=1):
    """逐行解析 /api/execute 的 NDJSON 事件流，yield 事件 dict。

    三种模式：
      持计划模式（steps 显式，Skill Net 主链路）：跳过规划与存档（/api/plan
        已存档）；done_context/start_index 供失败重试/跳过续跑（注入前序
        产出精炼、事件编号对齐原计划）。
        事件序列：start(mode=steps|resume) -> plan -> (progress -> skill_result)*
        -> done。
      手动模式（显式 skill_ids，遗留多选卡片路径）：
        start(mode=manual) -> (progress -> skill_result)* -> done。
      兼容规划模式（steps/skill_ids 均空，旧前端路径）：后端内部规划+存档。
    done 成功时携带组装后的回答 answer（续跑场景仅含本次流步骤，跨流组装
    由前端完成）；连接失败/非 200 抛 NexusAPIError。

    timeout 900：执行流单步最长 300s（后端 GLM timeout）+ 网络余量；
    规划已拆分至 /api/plan，执行流内不再有长间隔规划等待。
    """
    body = {"task_id": task_id, "question": question,
            "original": original, "model": model}
    if steps:
        body["steps"] = [dict(s) for s in steps]
        body["start_index"] = int(start_index)
        if done_context:
            body["done_context"] = [dict(c) for c in done_context]
    elif skill_ids:
        body["skill_ids"] = list(skill_ids)
    try:
        resp = _SESSION.post(
            _url("/execute"), headers=_headers(api_key),
            json=body, stream=True, timeout=900)
    except requests.ConnectionError:
        raise NexusAPIError(0, "无法连接后端服务（%s）。请确认后端窗口已启动"
                               "（uvicorn，端口 8000）。" % BACKEND_BASE_URL)
    if resp.status_code >= 400:
        try:
            detail = resp.json().get("detail", resp.text[:200])
        except Exception:
            detail = resp.text[:200]
        raise NexusAPIError(resp.status_code, str(detail))
    try:
        for line in resp.iter_lines():
            if not line:
                continue
            try:
                yield json.loads(line.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                continue    # 跳过无法解析的残行（不应出现，防御性）
    except requests.RequestException:
        raise NexusAPIError(0, "与后端的连接中断（流式传输中途失败），请重试。")


# ============ 文档生成（/api/doc/*，2026-09-29） ============
def doc_detect(text):
    """文档意图识别（/api/doc/preview）：纯关键词零 LLM，瞬时返回。

    返回 {matched, doc_type, label, title, outline}；前端在发送分流阶段
    调用，命中即弹文档确认卡（类型/标题/大纲可改）。
    """
    return _request("POST", "/doc/preview", json_body={"text": text},
                    timeout=30)


def doc_generate_stream(task_id, text, doc_type, title, outline, model,
                        api_key, needs_source=False, fmt="md"):
    """逐行解析 /api/doc/generate 的 NDJSON 事件流，yield 事件 dict。

    事件序列：start(total/label) -> [stage/stage_done（复合模式：技能
    总结源文件）] -> section(i/total/title/chars/error)*
    -> done(ok, doc_id, path, markdown, docx?)；逐节生成时长可控（每节
    一次 GLM 调用），timeout 900 与执行流同级。
    """
    body = {"task_id": task_id, "text": text, "doc_type": doc_type,
            "title": title, "outline": list(outline or []), "model": model,
            "needs_source": bool(needs_source), "format": fmt}
    try:
        resp = _SESSION.post(_url("/doc/generate"), headers=_headers(api_key),
                             json=body, stream=True, timeout=900)
    except requests.ConnectionError:
        raise NexusAPIError(0, "无法连接后端服务（%s）。请确认后端窗口已启动"
                               "（uvicorn，端口 8000）。" % BACKEND_BASE_URL)
    if resp.status_code >= 400:
        try:
            detail = resp.json().get("detail", resp.text[:200])
        except Exception:
            detail = resp.text[:200]
        raise NexusAPIError(resp.status_code, str(detail))
    try:
        for line in resp.iter_lines():
            if not line:
                continue
            try:
                yield json.loads(line.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                continue    # 跳过无法解析的残行（防御性）
    except requests.RequestException:
        raise NexusAPIError(0, "与后端的连接中断（文档生成流中断），请重试。")


def doc_revise(doc_id, instruction, api_key, model=None):
    """按指令修订文档（/api/doc/revise）：原地覆盖，返回更新后全文+历史。"""
    body = {"doc_id": doc_id, "instruction": instruction}
    if model:
        body["model"] = model
    return _request("POST", "/doc/revise", api_key=api_key, json_body=body,
                    timeout=600)


def doc_list():
    """近期生成文档列表（GET /api/doc/list，无需 Key）。"""
    return _request("GET", "/doc/list", timeout=30)
