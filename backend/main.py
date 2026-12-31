# -*- coding: utf-8 -*-
"""main.py —— Nexus 后端 FastAPI 入口。

启动（在 nexus/ 目录下）：
    uvicorn backend.main:app --host 127.0.0.1 --port 8000

安全基线：
- CORS 仅放行本地 Streamlit 前端（http://localhost:8501 / 127.0.0.1:8501）；
- 智谱 API Key 通过 Header X-Zhipu-Key 每次请求临时传入，后端不落盘；
- 数据目录（skills/ tasks/ chroma_db/ tmp/）启动时自动创建，全部锚定项目根。
"""
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from backend import config
from backend.api.router import api_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    config.ensure_data_dirs()
    yield


app = FastAPI(
    title="Nexus Backend",
    version="1.0.0",
    description="技能懒加载助手后端：增强 / 检索 / 执行 / 技能自生长 / 任务隔离",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],   # 含自定义头 X-Zhipu-Key
)

app.include_router(api_router)


@app.get("/", tags=["meta"])
def root():
    """健康检查与能力清单。"""
    return {
        "name": "Nexus Backend",
        "version": "1.0.0",
        "api_prefix": "/api",
        "endpoints": [
            "POST /api/enhance", "POST /api/search", "POST /api/plan",
            "POST /api/execute",
            "POST /api/direct", "POST /api/recommend", "POST /api/verify_key",
            "POST /api/scan", "GET /api/skills",
            "POST /api/generate_skill_draft", "POST /api/save_skill",
            "GET /api/tasks", "POST /api/tasks",
            "GET /api/tasks/{task_id}/history", "DELETE /api/tasks/{task_id}",
        ],
    }
