# -*- coding: utf-8 -*-
"""api/deps.py —— 共享 FastAPI 依赖。

Key 安全约定：前端每次请求通过 Header「X-Zhipu-Key」传入智谱 API Key，
后端仅在本次请求处理期间临时使用，绝不写盘、绝不写日志、绝不随响应返回。
"""
from fastapi import Header, HTTPException


def zhipu_key(x_zhipu_key: str = Header(default="", alias="X-Zhipu-Key")):
    """提取并校验 X-Zhipu-Key 请求头（缺失/为空一律 401）。"""
    key = (x_zhipu_key or "").strip()
    if not key:
        raise HTTPException(
            status_code=401,
            detail="缺少 X-Zhipu-Key 请求头：请先在前端「设置」中填写智谱 API Key。")
    return key
