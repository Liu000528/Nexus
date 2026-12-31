# -*- coding: utf-8 -*-
"""core/task_manager.py —— 任务（Task）隔离与状态管理。

职责：
- 任务元数据持久化：tasks/tasks_index.json（列表：task_id/名称/创建时间）；
- 每个任务的聊天历史持久化：tasks/task_{task_id}.json（消息结构由前端定义，
  后端原样存取，不做字段解释）；
- 任务专属向量集合命名规范：task_{task_id}_queries（与全局 skill_definitions
  隔离；集合本身的读写由 vector_store.py 负责，本模块只管集合的创建/删除）。

硬性边界（延续）：
- 绝不删除 skills/ 目录下的任何文件；
- 绝不删除 skill_definitions 集合中的任何技能索引。
"""
import json
import os
import uuid
from datetime import datetime

from backend import config


def ensure_tasks_dir():
    os.makedirs(config.TASKS_DIR, exist_ok=True)
    return config.TASKS_DIR


def task_collection_name(task_id):
    """任务专属向量集合命名规范：task_{task_id}_queries。"""
    return "task_%s_queries" % task_id


def history_path(task_id):
    return os.path.join(config.TASKS_DIR, "task_%s.json" % task_id)


# ============ 任务元数据（index） ============
def load_tasks_index():
    ensure_tasks_dir()
    if not os.path.isfile(os.path.join(config.TASKS_DIR, "tasks_index.json")):
        return []
    try:
        with open(os.path.join(config.TASKS_DIR, "tasks_index.json"),
                  "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_tasks_index(tasks):
    ensure_tasks_dir()
    with open(os.path.join(config.TASKS_DIR, "tasks_index.json"),
              "w", encoding="utf-8") as f:
        json.dump(tasks, f, ensure_ascii=False, indent=2)
    return os.path.join(config.TASKS_DIR, "tasks_index.json")


def create_task(name=None):
    """新建任务（生成 8 位短 UUID），返回任务 dict（已持久化）。"""
    tasks = load_tasks_index()
    task = {
        "task_id": uuid.uuid4().hex[:8],
        "name": (name or "").strip() or "新任务",
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    tasks.append(task)
    save_tasks_index(tasks)
    return task


def remove_task(task_id):
    """从任务列表移除并持久化（文件与集合清理由 delete_task_artifacts 负责）。"""
    tasks = [t for t in load_tasks_index() if t["task_id"] != task_id]
    save_tasks_index(tasks)
    return tasks


def rename_task(task_id, name):
    """重命名任务：只更新元数据 name 并持久化。

    硬性边界：绝不触碰聊天历史（task_{task_id}.json）与向量集合
    （task_{task_id}_queries）。返回更新后的任务 dict；名称为空/纯空格
    或 task_id 不存在时返回 None（调用方负责业务提示）。
    """
    new_name = str(name or "").strip()
    if not new_name:
        return None
    tasks = load_tasks_index()
    for t in tasks:
        if t.get("task_id") == task_id:
            t["name"] = new_name
            save_tasks_index(tasks)
            return t
    return None


# ============ 聊天历史持久化 ============
def load_task_history(task_id):
    """加载任务聊天历史（无文件/损坏时返回空列表）。"""
    path = history_path(task_id)
    if not os.path.isfile(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        msgs = data.get("messages", []) if isinstance(data, dict) else []
        return msgs if isinstance(msgs, list) else []
    except Exception:
        return []


def save_task_history(task_id, messages):
    """保存任务聊天历史（消息结构由前端定义，后端原样落盘）。"""
    ensure_tasks_dir()
    with open(history_path(task_id), "w", encoding="utf-8") as f:
        json.dump({
            "task_id": task_id,
            "saved_at": datetime.now().astimezone().isoformat(),
            "messages": messages,
        }, f, ensure_ascii=False, indent=2)
    return history_path(task_id)


# ============ 任务专属向量集合（创建/删除；读写见 vector_store） ============
# 集合句柄进程内缓存（2026-09-29 性能专项，同 vector_store._COL_CACHE）：
# PersistentClient 首次初始化实测 ~330ms，按 (path, 集合名) 缓存句柄。
_TASK_COL_CACHE = {}


def get_task_collection(chroma_path, task_id):
    """获取（或创建）任务专属集合 task_{task_id}_queries（维度锁定 2048）。缓存句柄。"""
    key = (chroma_path, task_collection_name(task_id))
    col = _TASK_COL_CACHE.get(key)
    if col is None:
        import chromadb

        client = chromadb.PersistentClient(path=chroma_path)
        col = client.get_or_create_collection(
            name=task_collection_name(task_id),
            metadata={"dimension": int(config.EMBEDDING_DIM),
                      "type": "task_queries"},
        )
        _TASK_COL_CACHE[key] = col
    return col


def drop_task_collection_cache(chroma_path=None, task_id=None):
    """清空任务集合句柄缓存（测试隔离用；删除任务时按键清理）。"""
    if chroma_path is None:
        _TASK_COL_CACHE.clear()
    elif task_id is None:
        for k in [k for k in _TASK_COL_CACHE if k[0] == chroma_path]:
            _TASK_COL_CACHE.pop(k, None)
    else:
        _TASK_COL_CACHE.pop((chroma_path, task_collection_name(task_id)), None)


def delete_task_collection(chroma_path, task_id):
    """删除任务专属向量集合；集合不存在视为已清理。同步清句柄缓存。"""
    drop_task_collection_cache(chroma_path, task_id)
    import chromadb

    client = chromadb.PersistentClient(path=chroma_path)
    try:
        client.delete_collection(task_collection_name(task_id))
        return True
    except Exception:
        return False


def delete_task_artifacts(chroma_path, task_id):
    """删除任务的全部记忆：专属向量集合 + 聊天历史 JSON。

    硬性边界：不触碰 skills/ 目录文件，不触碰 skill_definitions 集合。
    """
    delete_task_collection(chroma_path, task_id)
    try:
        os.remove(history_path(task_id))
    except OSError:
        pass
    return True
