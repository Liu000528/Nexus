# -*- coding: utf-8 -*-
"""config.py —— 前端配置常量（与后端约定的对齐项；业务逻辑一律在后端）。"""
import os

# 后端地址（FastAPI，uvicorn 默认）；前端所有请求都发往这里。
# 可用环境变量 NEXUS_BACKEND_URL 覆盖（冒烟/多实例场景，如 8001）。
BACKEND_BASE_URL = os.environ.get("NEXUS_BACKEND_URL", "http://127.0.0.1:8000")
API_PREFIX = "/api"

# 混合调度阈值（与 backend/config.py 保持一致；分支判断在前端）
AUTO_EXECUTE_THRESHOLD = 0.5     # Top-1 >= 0.5：自动执行
MANUAL_CONFIRM_THRESHOLD = 0.3   # 0.3 ~ 0.5：多选卡片人工确认；< 0.3：直答

# GLM 模型清单（设置下拉用；与后端 config.py 同步维护）
AVAILABLE_GLM_MODELS = [
    "glm-4.5-flash",
    "glm-4.7-flash",
    "glm-4-plus",
    "glm-4-air",
    "glm-4-flash",      # 免费，默认兜底
    "glm-5.3-flash",
]
DEFAULT_GLM_MODEL = "glm-5.3-flash"

# 文件上传（与 backend/config.py UPLOAD_* 同步维护；ext 不带点）
UPLOAD_ALLOWED_EXTS = ["pdf", "xlsx", "pptx", "docx", "txt", "md", "csv"]
UPLOAD_MAX_SIZE = 50 * 1024 * 1024      # 单文件上限 50MB
UPLOAD_MAX_COUNT = 3                    # 单次最多 3 个文件
