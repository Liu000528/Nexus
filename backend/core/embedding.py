# -*- coding: utf-8 -*-
"""core/embedding.py —— 智谱 embedding-3 向量化封装。

- 模型固定 embedding-3、维度固定 2048（backend.config 常量，不随 GLM 选择变化）；
- Key 由调用方传入，仅本次请求内临时使用；
- 返回前强制校验维度，杜绝向量库维度污染；
- 进程内结果缓存（2026-09-29 性能专项）：embedding 对同一文本结果确定，
  同一增强文本在一条链路里会被检索与存档各 embed 一次（/api/search 旧版
  同文本两次网络往返），按文本哈希缓存后重复调用零网络开销。缓存键不含
  Key（嵌入结果与调用 Key 无关），仅存内存、上限淘汰，绝不落盘。
"""
import hashlib

from backend.config import EMBEDDING_DIM, EMBEDDING_MODEL
from backend.core.llm_client import make_client

# 文本 sha256 -> 2048 维向量（进程生命周期内有效，超上限整体清空）
_EMBED_CACHE = {}
_EMBED_CACHE_MAX = 512


def embed_text(api_key, text):
    """文本 -> 2048 维向量。维度不符抛 ValueError（调用方按上游错误处理）。"""
    key = hashlib.sha256(str(text).encode("utf-8")).hexdigest()
    cached = _EMBED_CACHE.get(key)
    if cached is not None:
        return list(cached)      # 拷贝返回：防调用方原地修改污染缓存
    resp = make_client(api_key).embeddings.create(
        model=EMBEDDING_MODEL, input=text, dimensions=EMBEDDING_DIM)
    vec = resp.data[0].embedding
    if len(vec) != EMBEDDING_DIM:
        raise ValueError(
            "embedding-3 返回维度 %d 与预期 %d 不一致，已拒绝写入向量库"
            % (len(vec), EMBEDDING_DIM))
    if len(_EMBED_CACHE) >= _EMBED_CACHE_MAX:
        _EMBED_CACHE.clear()     # 简单淘汰：单机单用户场景足够
    _EMBED_CACHE[key] = list(vec)
    return list(vec)


def clear_embed_cache():
    """清空嵌入缓存（测试隔离用；生产链路无需调用）。"""
    _EMBED_CACHE.clear()
