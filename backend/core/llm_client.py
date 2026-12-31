# -*- coding: utf-8 -*-
"""core/llm_client.py —— 智谱 GLM 调用封装。

安全约束（前后端分离架构核心变更）：
- API Key 由前端每次请求通过 Header（X-Zhipu-Key）传入，后端仅作为函数
  参数在单次调用内临时使用，**绝不写盘、绝不写日志**；
- 客户端按次创建（无全局连接池缓存 Key）。

本模块集中全部 GLM 文本调用：
- chat()               通用对话封装（统一错误映射）
- enhance_prompt()     提示词增强（/api/enhance）
- generate_recommendation()  GLM 智能推荐官推荐语（/api/recommend）
- direct_answer()      通用模型直答（/api/direct）
- verify_key()         极简探活（/api/verify_key，供前端「测试连接」）
"""
import re

from openai import (OpenAI, AuthenticationError, NotFoundError,
                    APIStatusError, APIConnectionError)

from backend.config import ZHIPU_BASE_URL

# 按 Key 复用客户端（2026-09-29 性能专项）：OpenAI SDK 客户端内置
# httpx 连接池，按次新建会让每次 GLM/embedding 调用都重新 TCP+TLS
# 握手。仅缓存客户端对象于进程内存（Key 约束不变：不落盘、不写日志）；
# 单机单用户场景 Key 数量极少，dict 直存即可。
_CLIENTS = {}


def make_client(api_key, timeout=300):
    """按 Key 复用智谱客户端（openai SDK，OpenAI 兼容协议直连智谱端点）。

    timeout 统一 300 秒：复杂技能可能生成长代码，120s 实测会在流水线
    第一步就触发"请求超时"中断（2026-09-27 生产反馈）。
    客户端线程安全（httpx 连接池），可被 FastAPI 线程池并发共享。
    """
    client = _CLIENTS.get(api_key)
    if client is None:
        client = OpenAI(api_key=api_key, base_url=ZHIPU_BASE_URL,
                        timeout=timeout)
        _CLIENTS[api_key] = client
    return client


def drop_client(api_key):
    """丢弃指定 Key 的客户端缓存（测试隔离用；生产链路无需调用）。"""
    _CLIENTS.pop(api_key, None)


def friendly_error(e):
    """把 openai SDK 异常映射为用户可读的中文错误（api 层转 HTTP 语义用）。"""
    if isinstance(e, AuthenticationError):
        return "API Key 无效（401 鉴权失败），请检查智谱 API Key。"
    if isinstance(e, NotFoundError):
        return "接口不存在（404），请检查所选 GLM 模型名称是否正确。"
    if isinstance(e, APIConnectionError):
        return "网络连接失败，请检查网络后重试。"
    if isinstance(e, APIStatusError):
        return "调用失败（HTTP %s）：%s" % (e.status_code, str(e)[:150])
    return "请求异常：%s" % e.__class__.__name__


def error_status(e):
    """异常 -> 建议的 HTTP 状态码（401=Key 无效，400=模型不存在，502=其余上游错误）。"""
    if isinstance(e, AuthenticationError):
        return 401
    if isinstance(e, NotFoundError):
        return 400
    return 502


def _create_with_degrade(client, kwargs):
    """chat.completions.create 的透明降级链（仅 HTTP 400 触发）：

    1) 模型不支持 reasoning_effort 等扩展参数 -> 去掉 extra_body 重试；
    2) 旧模型输出上限小于超大 max_tokens -> 钳制到 8192 再重试一次；
    3) 其余 400 / 非 400 异常原样上抛（execute_skill 统一捕获）。
    """
    try:
        return client.chat.completions.create(**kwargs)
    except APIStatusError as e:
        if getattr(e, "status_code", None) != 400:
            raise
        first_err = e
    if kwargs.pop("extra_body", None):
        try:
            return client.chat.completions.create(**kwargs)
        except APIStatusError as e2:
            if getattr(e2, "status_code", None) != 400:
                raise e2
            first_err = e2
    if (kwargs.get("max_tokens") or 0) > 8192:
        kwargs["max_tokens"] = 8192
        return client.chat.completions.create(**kwargs)
    raise first_err


def chat(api_key, model, messages, temperature=0.6, max_tokens=None,
         reasoning_effort=None):
    """通用对话：返回模型回复文本；异常向上抛（api 层统一转 HTTPException）。

    reasoning_effort：思考档位（GLM-5.2+ 支持，经 extra_body 透传）。
    关键语义（2026-09-27 生产事故）：max_tokens 是「思考+正文」总预算——
    glm-5.3-flash 强制思考且默认 reasoning_effort=max，过小的预算会被
    思考全部耗尽导致正文 0 输出（answer 静默为空）。执行侧按步骤复杂度
    分档传参（config.COMPLEXITY_PARAMS）；模型不支持该参数（HTTP 400）
    时经 _create_with_degrade 自动降级，对调用方完全透明。
    """
    client = make_client(api_key)
    # 思考模型安全默认（2026-09-28 默认模型切换 glm-5.3-flash）：max_tokens
    # 是「思考+正文」总预算，API 缺省值会被强制思考吃光导致正文 0 输出
    # （历史生产事故同款）——未显式传参时思考模型自动给 8192 安全预算
    if max_tokens is None and "glm-5.3" in str(model):
        max_tokens = 8192
    kwargs = dict(model=model, temperature=temperature, messages=messages,
                  max_tokens=max_tokens)
    if reasoning_effort:
        kwargs["extra_body"] = {"reasoning_effort": reasoning_effort}
    resp = _create_with_degrade(client, kwargs)
    return (resp.choices[0].message.content or "").strip()


def chat_stream(api_key, model, messages, temperature=0.6, max_tokens=None,
                reasoning_effort=None):
    """流式对话生成器：逐 chunk yield 增量文本（前端打字机实时渲染用）。

    与 chat() 同参语义（含 reasoning_effort 与 400 降级链，见上）；
    调用方迭代完毕后自行拼接全部增量即为完整回复。
    异常向上抛（与 chat() 一致，execute_skill 统一捕获写入 result.error）。
    """
    client = make_client(api_key)
    kwargs = dict(model=model, temperature=temperature, messages=messages,
                  max_tokens=max_tokens, stream=True)
    if reasoning_effort:
        kwargs["extra_body"] = {"reasoning_effort": reasoning_effort}
    stream = _create_with_degrade(client, kwargs)
    for chunk in stream:
        if chunk.choices and chunk.choices[0].delta \
                and chunk.choices[0].delta.content:
            yield chunk.choices[0].delta.content


def enhance_prompt(text, model, api_key):
    """提示词增强：把用户原始需求改写成结构化、可执行的提示词。"""
    return chat(api_key, model, [
        {"role": "system", "content": (
            "你是提示词增强助手。请把用户的原始需求改写成一份结构化、清晰、可执行的提示词："
            "补全任务目标、上下文、输出要求与约束；不要编造用户没有提供的事实；"
            "直接输出增强后的提示词正文，不要任何解释或引号。"
        )},
        {"role": "user", "content": text},
    ])


def generate_recommendation(question, hits, api_key, model):
    """GLM 智能推荐官（0.3~0.5 区间）：生成亲切大白话推荐语。

    - 输入：用户原始提问 + Top-3 技能（中文名与中文描述）；
    - temperature=0.3 减少胡编乱造；
    - 任何异常降级为简单引导文案（不阻断前端交互）。
    """
    lines = "\n".join(
        "%d. 【%s】：%s" % (i + 1, h.get("name", h.get("skill_id", "")),
                            str(h.get("description", ""))[:80])
        for i, h in enumerate(hits))
    system = (
        "你是技能推荐官。根据用户问题与候选技能列表，用亲切的大白话向用户推荐："
        "告诉用户找到了几个技能；用【技能名】点名你强烈推荐的技能并说明它能帮上什么；"
        "其他技能如果只是部分相关，也简要说明它们更适合什么场景；最后询问用户想用哪一个。"
        "只输出推荐语正文，不要编号列表，不要编造不存在的功能。"
    )
    user = "用户问题：%s\n\n候选技能：\n%s" % (question, lines)
    try:
        text = chat(api_key, model,
                    [{"role": "system", "content": system},
                     {"role": "user", "content": user}], temperature=0.3)
        return text or "为您找到 %d 个候选技能，请选择：" % len(hits)
    except Exception:
        return "为您找到 %d 个候选技能，请选择：" % len(hits)


def direct_answer(question, api_key, model):
    """无匹配（<0.3）或用户选择「AI 直接回答」时，由通用模型作答。"""
    return chat(api_key, model, [{"role": "user", "content": question}])


def extract_json_object(raw):
    """从模型输出中容错提取首个 JSON 对象（技能草稿解析用）。"""
    m = re.search(r"\{.*\}", str(raw), re.S)
    return m.group(0) if m else None


def verify_key(api_key, model):
    """极简探活：401/404 判定 Key 无效（前端据此提示）；429 视为鉴权通过。

    返回 (ok: bool, message: str)。
    """
    try:
        client = make_client(api_key)
        client.chat.completions.create(
            model=model, messages=[{"role": "user", "content": "ping"}], max_tokens=1)
        return True, "连接成功，API Key 有效。"
    except AuthenticationError:
        return False, "API Key 无效（401 鉴权失败）。请检查后重试。"
    except NotFoundError:
        return False, "API Key 无效（404 接口不存在）。请检查后重试。"
    except APIStatusError as e:
        if e.status_code == 429:
            return True, "连接成功（触发限流，Key 有效，稍后重试即可）。"
        return False, "测试连接失败（HTTP %s）：%s" % (e.status_code, str(e)[:150])
    except APIConnectionError:
        return False, "网络连接失败，请检查网络后重试。"
    except Exception as e:
        return False, "请求异常：%s" % e.__class__.__name__
