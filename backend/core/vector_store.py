# -*- coding: utf-8 -*-
"""core/vector_store.py —— Chroma 向量库操作（集合隔离：全局技能索引 + 任务记忆）。

集合边界（与旧版一致，两套集合严格分离、严禁混用）：
- skill_definitions        全局共享：技能索引（本模块维护）
- task_{task_id}_queries   任务专属：对话增强文本向量记忆（archive_query 静默写入）

检索主流程：
- rebuild_index()  扫描 skills/ -> embedding-3 向量化 -> upsert，并清理已消失技能
- search_skills()  查询向量 -> Top-K（score = 1 - cosine_distance，低于门槛打标）
- archive_query()  任务记忆静默存档（try 内检索、finally 存档；失败返回 False 不阻断）
"""
import uuid
from concurrent.futures import ThreadPoolExecutor

import chromadb

from backend import config
from backend.core.embedding import embed_text
from backend.core.skill_loader import scan_skills, skill_embedding_text

COLLECTION_NAME = "skill_definitions"

# 集合对象进程内缓存（2026-09-29 性能专项）：PersistentClient 首次初始化
# 实测 ~330ms，get_or_create_collection 每次均有开销。按 (角色, path) 缓存
# 集合句柄后进程内只初始化一次（本地持久化模式句柄可复用、线程安全）。
_COL_CACHE = {}


def _client(chroma_path=None):
    return chromadb.PersistentClient(path=chroma_path or config.CHROMA_PATH)


def get_skill_collection(chroma_path=None):
    """skill_definitions 集合（全局共享，scope 标记），余弦距离。缓存句柄。"""
    path = chroma_path or config.CHROMA_PATH
    key = ("skill", path)
    col = _COL_CACHE.get(key)
    if col is None:
        col = _client(path).get_or_create_collection(
            name=COLLECTION_NAME,
            metadata={"hnsw:space": "cosine", "scope": "global_skills"},
        )
        _COL_CACHE[key] = col
    return col


def drop_collection_cache(chroma_path=None):
    """清空集合句柄缓存（测试隔离/删除库目录后使用；生产无需调用）。"""
    if chroma_path is None:
        _COL_CACHE.clear()
    else:
        for k in [k for k in _COL_CACHE if k[1] == chroma_path]:
            _COL_CACHE.pop(k, None)


def rebuild_index(api_key, skills_dir=None, chroma_path=None):
    """扫描技能并全量重建索引（upsert 本次的、删除已消失的）。

    返回 (indexed_count, errors)，errors 为 [{skill_id, error}]；
    向量化失败的技能跳过并记录，不影响其他技能。
    """
    skills = scan_skills(skills_dir)
    errors = []
    col = get_skill_collection(chroma_path)
    if not skills:
        return 0, errors            # 首次可先建空集合
    existing = set(col.get()["ids"])

    indexed_ids = set()
    for s in skills:
        try:
            # 检索加料（2026-10-01）：frontmatter 名片 + 正文前 600 字能力
            # 指纹一起向量化——只靠四字段短文本时含糊描述的技能会"隐形"
            vec = embed_text(api_key, skill_embedding_text(
                s["meta"], body_head=str(s.get("body") or "")))
        except Exception as e:
            errors.append({"skill_id": s["skill_id"], "error": str(e)[:150]})
            continue
        meta = s["meta"]
        tags = meta.get("tags") or []
        if isinstance(tags, str):
            tags = [tags]
        col.upsert(
            ids=[s["skill_id"]],
            embeddings=[vec],
            documents=[str(meta.get("description", ""))],
            metadatas=[{
                "skill_id": s["skill_id"],
                "version": s["version"],
                "path": s["path"],
                "name": s["name"],
                "description": str(meta.get("description", "")),
                "when_to_use": str(meta.get("when_to_use", "")),
                "tags": ", ".join(str(t) for t in tags),
                "dimension": int(config.EMBEDDING_DIM),
            }],
        )
        indexed_ids.add(s["skill_id"])

    stale = existing - indexed_ids
    if stale:
        col.delete(ids=list(stale))
    return len(indexed_ids), errors


def count_indexed(chroma_path=None):
    """当前 skill_definitions 索引数量（集合不存在视为 0）。"""
    try:
        return _client(chroma_path).get_collection(COLLECTION_NAME).count()
    except Exception:
        return 0


def search_skills(api_key, query, top_k=3, chroma_path=None):
    """问题向量 -> 检索 Top-K。

    返回列表（按相似度降序）：
    [{skill_id, name, description, version, score(0-1), below_threshold(bool)}]
    索引为空返回 []。
    """
    col = get_skill_collection(chroma_path)
    if col.count() == 0:
        return []
    qvec = embed_text(api_key, query)
    res = col.query(query_embeddings=[qvec], n_results=min(top_k, col.count()))
    results = []
    for i, sid in enumerate(res["ids"][0]):
        distance = res["distances"][0][i]
        meta = res["metadatas"][0][i]
        score = 1.0 - float(distance)          # 余弦距离 -> 相似度
        results.append({
            "skill_id": sid,
            "name": meta.get("name", sid),
            "description": meta.get("description", ""),
            "version": meta.get("version", ""),
            "score": round(score, 4),
            "below_threshold": score < config.RELEVANCE_THRESHOLD,
        })
    return results


def search_skills_batch(api_key, queries, top_k=3, chroma_path=None):
    """子任务级批量检索（2026-09-29 两阶段规划核心组件）。

    与 search_skills 的本质区别在检索粒度：search_skills 是「整段需求↔
    技能」的单点匹配（多子任务需求整段查询永远只能得到与整段话最像的
    单个技能，数学上无法输出逐子任务绑定）；本函数对每个子任务文本独立
    向量化后检索——多子任务需求每个子任务各得一组余弦 Top-K 候选。

    实现：多查询并行向量化（embedding 缓存对重复子任务零往返）+ 单次
    Chroma 多向量 query（一次往返取全部结果集）。
    返回 [每个查询的 Top-K 列表]（与 queries 等长同序）；索引为空或单
    查询向量化失败时对应位置为 []（绝不抛异常阻断规划主链路）。
    """
    out = [[] for _ in queries]
    if not queries:
        return out
    col = get_skill_collection(chroma_path)
    n = col.count()
    if n == 0:
        return out

    def _emb(q):
        try:
            return embed_text(api_key, q)
        except Exception:
            return None

    with ThreadPoolExecutor(max_workers=min(len(queries), 4)) as ex:
        vecs = list(ex.map(_emb, queries))
    pairs = [(i, v) for i, v in enumerate(vecs) if v]
    if not pairs:
        return out
    try:
        res = col.query(query_embeddings=[v for _, v in pairs],
                        n_results=min(top_k, n))
    except Exception:
        return out
    for row, (qi, _v) in enumerate(pairs):
        items = []
        for i, sid in enumerate(res["ids"][row]):
            score = 1.0 - float(res["distances"][row][i])
            meta = res["metadatas"][row][i]
            items.append({
                "skill_id": sid,
                "name": meta.get("name", sid),
                "description": meta.get("description", ""),
                "version": meta.get("version", ""),
                "score": round(score, 4),
                "below_threshold": score < config.RELEVANCE_THRESHOLD,
            })
        out[qi] = items
    return out


def archive_query(task_id, original, final_text, model,
                  api_key, chroma_path=None):
    """硬性约束：任务记忆静默存档 -> task_{task_id}_queries。

    调用方（/api/search）将其置于检索的 finally 块：任何失败（Key 无效/
    维度不符/向量库异常）一律内部吞掉返回 False，绝不阻断主流程。
    """
    from backend.core import task_manager      # 局部导入避免环

    try:
        vec = embed_text(api_key, final_text)
        if len(vec) != config.EMBEDDING_DIM:
            return False
        col = task_manager.get_task_collection(chroma_path or config.CHROMA_PATH,
                                               task_id)
        col.add(
            ids=[str(uuid.uuid4())], embeddings=[vec], documents=[str(final_text)],
            metadatas=[{
                "original": str(original),
                "model": str(model),
                "timestamp": _now_iso(),
            }],
        )
        return True
    except Exception:
        return False    # 静默


def search_task_memory(api_key, task_id, query, top_k=3, chroma_path=None):
    """任务向量记忆检索（2026-10-01）：跨轮上下文注入用。

    在 task_{task_id}_queries 集合中检索与 query 最相关的历史需求记录，
    返回 [{text, original}]（按相似度序）；失败/空集静默返回 []——
    绝不阻断执行主链路。
    """
    from backend.core import task_manager      # 局部导入避免环

    try:
        vec = embed_text(api_key, query)
        if len(vec) != config.EMBEDDING_DIM:
            return []
        col = task_manager.get_task_collection(
            chroma_path or config.CHROMA_PATH, task_id)
        total = col.count()
        if total == 0:
            return []
        res = col.query(query_embeddings=[vec],
                        n_results=min(top_k, total))
        docs = (res.get("documents") or [[]])[0]
        metas = (res.get("metadatas") or [[]])[0]
        out = []
        for d, m in zip(docs, metas):
            out.append({"text": str(d or ""),
                        "original": str((m or {}).get("original", ""))})
        return out
    except Exception:
        return []    # 静默


def _now_iso():
    from datetime import datetime
    return datetime.now().astimezone().isoformat()
