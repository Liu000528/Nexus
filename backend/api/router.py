# -*- coding: utf-8 -*-
"""api/router.py —— 路由汇总（统一前缀 /api）。"""
from fastapi import APIRouter

from backend.api import chat, docs, skill

api_router = APIRouter(prefix="/api")
api_router.include_router(chat.router)
api_router.include_router(skill.router)
api_router.include_router(docs.router)
