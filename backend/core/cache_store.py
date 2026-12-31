# -*- coding: utf-8 -*-
"""core/cache_store.py —— Skill Net 执行结果指纹缓存（零秒响应）。

2026-09-27 性能专项（第四层·治本）：用户输入相同需求且相关技能组合没变时，
直接返回上一次的最终结果，跳过全部技能执行。

命中条件（指纹完全一致，任一变化即失效）：
- question：用户请求文本（增强后）；
- steps：技能组合的 (skill_id, depends_on 依赖结构) 规范化序列
  （sub_task 不纳入——规划 LLM 措辞波动会破坏「相同需求」的命中）；
- model：GLM 模型名；
- fingerprint：技能库版本指纹 sorted[(skill_id, version)]——任何技能
  新增/升级/删除都会使旧缓存自动失效（无需主动清理）。

存储：CACHE_DIR/<sha256>.json 单文件单条（本地 JSON，无外部依赖——
单机单用户场景文件读写足够，不引入 Redis，保持零部署负担）。
缓存读写自身异常一律静默（缓存问题绝不阻断执行主链路）。
"""
import hashlib
import json
import os
from datetime import datetime

from backend import config


def skills_fingerprint(skills_dir=None):
    """技能库版本指纹：sorted[(skill_id, version)] 的 sha256 前 16 位。"""
    from backend.core import skill_loader    # 局部导入防循环依赖
    items = sorted((s["skill_id"], s["version"])
                   for s in skill_loader.scan_skills(skills_dir))
    raw = json.dumps(items, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _normalize_steps(steps):
    """步骤规范化（指纹用）：[skill_id, 依赖编号排序集] 序列。"""
    norm = []
    for st in steps:
        try:
            deps = sorted(int(x) for x in (st.get("depends_on") or []))
        except (TypeError, ValueError):
            deps = []
        norm.append([str(st.get("skill_id") or ""), deps])
    return norm


def cache_key(question, steps, model, fingerprint):
    """缓存键：question + 规范化 steps + model + 库指纹 的 sha256。"""
    payload = json.dumps({
        "q": str(question),
        "steps": _normalize_steps(steps),
        "model": str(model),
        "fp": str(fingerprint),
    }, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def cache_path(key):
    return os.path.join(config.CACHE_DIR, "%s.json" % key)


def load_cache(key):
    """读取缓存条目；不存在/损坏/缺 answer 返回 None。"""
    try:
        with open(cache_path(key), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) and data.get("answer") else None
    except Exception:
        return None


def save_cache(key, payload):
    """写入缓存条目（原子写：临时文件 + os.replace）。"""
    os.makedirs(config.CACHE_DIR, exist_ok=True)
    payload = dict(payload)
    payload["cached_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    path = cache_path(key)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    os.replace(tmp, path)
