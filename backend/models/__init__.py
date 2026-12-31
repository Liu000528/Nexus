# -*- coding: utf-8 -*-
"""models/ —— Pydantic 数据模型（API 请求与响应的统一契约）。"""
from backend.models.schemas import (   # noqa: F401
    SkillHit, SkillDraft,
    EnhanceRequest, EnhanceResponse,
    SearchRequest, SearchResponse,
    ExecuteRequest,
    DirectRequest, DirectResponse,
    RecommendRequest, RecommendResponse,
    VerifyKeyRequest, VerifyKeyResponse,
    DraftRequest, DraftResponse,
    SaveSkillRequest, SaveSkillResponse,
    ScanResponse, SkillSummary, SkillsResponse,
    TaskCreateRequest, TaskInfo, TaskListResponse,
    TaskCreatedResponse, HistoryResponse, OkResponse,
)
