# -*- coding: utf-8 -*-
"""api/skill.py —— 技能链路端点。

端点一览（统一前缀 /api，由 router.py 挂载）：
- POST /api/scan                  扫描 skills/ 并全量重建 skill_definitions 索引
- GET  /api/skills                技能库清单（含当前索引数量；前端展示/校验用）
- POST /api/generate_skill_draft  GLM 生成技能草稿（仅返回，绝不落盘）
- POST /api/save_skill            确认后的草稿写入 skills/ 并自动重建索引
"""
import json
import uuid

from fastapi import APIRouter, Depends, HTTPException

from backend import config
from backend.api.deps import zhipu_key
from backend.core import llm_client, skill_loader, vector_store
from backend.models.schemas import (
    ScanResponse, SkillsResponse, SkillSummary,
    DraftRequest, DraftResponse,
    SaveSkillRequest, SaveSkillResponse,
)

router = APIRouter()


def _http_error(exc):
    return HTTPException(status_code=llm_client.error_status(exc),
                         detail=llm_client.friendly_error(exc))


# ============ /api/scan ============
@router.post("/scan", response_model=ScanResponse)
def scan(api_key: str = Depends(zhipu_key)):
    """扫描 skills/ 目录并全量重建索引（embedding-3 向量化；失败技能逐个记录）。

    2026-09-30：扫描前自动汉化显示名非中文的技能（一次轻量 GLM 批量
    翻译并写回 SKILL.md frontmatter）——添加/导入的技能无需手动改名，
    技能列表与 Skill Net 球名同源自动更新；汉化失败绝不阻断扫描。
    """
    try:
        skill_loader.sinicize_skill_names(api_key)
    except Exception:
        pass
    try:
        n, errors = vector_store.rebuild_index(api_key)
        return ScanResponse(indexed_count=n, errors=errors)
    except Exception as e:
        raise _http_error(e)


# ============ /api/skills ============
@router.get("/skills", response_model=SkillsResponse)
def list_skills():
    """技能库清单 + 当前索引数量（不读取正文，不调用任何 API）。"""
    skills = skill_loader.scan_skills()
    return SkillsResponse(
        indexed_count=vector_store.count_indexed(),
        skills=[SkillSummary(
            skill_id=s["skill_id"], name=s["name"], version=s["version"],
            description=str(s["meta"].get("description", "")),
            when_to_use=str(s["meta"].get("when_to_use", "")),
            tags=_tags(s["meta"]),
        ) for s in skills])


def _tags(meta):
    tags = meta.get("tags") or []
    if isinstance(tags, str):
        tags = [tags]
    return [str(t) for t in tags]


# ============ /api/generate_skill_draft ============
@router.post("/generate_skill_draft", response_model=DraftResponse)
def generate_skill_draft(req: DraftRequest, api_key: str = Depends(zhipu_key)):
    """根据用户需求让 GLM 生成 SKILL.md 草稿（仅返回，确认前绝不写入 skills/）。

    草稿生成失败时降级为可编辑的最小草稿，不阻断技能自生长向导。
    skill_id 经唯一性校验（与现有技能冲突时自动追加短随机后缀）。
    """
    system = (
        "你是技能架构师。根据用户的原始问题与增强提示词，设计一个新的可复用技能。"
        '严格输出一个 JSON 对象（不要任何其他文字或代码块标记），字段：\n'
        '{"skill_id": "简短英文标识，仅字母数字下划线", '
        '"name": "简短中文名称", '
        '"description": "详细的中文描述（将用于向量检索）", '
        '"when_to_use": "触发场景描述", '
        '"tags": ["标签1", "标签2"], '
        '"body": "SKILL.md 正文：完整的工作流程指令，分步骤说明该技能如何执行"}'
    )
    draft = None
    try:
        raw = llm_client.chat(api_key, req.model,
                              [{"role": "system", "content": system},
                               {"role": "user", "content":
                                "用户原始问题：%s\n\n增强提示词：%s"
                                % (req.question, req.enhanced_text)}],
                              temperature=0.3)
        obj = llm_client.extract_json_object(raw)
        draft = json.loads(obj) if obj else None
        if not isinstance(draft, dict):
            raise ValueError("草稿格式异常")
    except Exception:
        # 草稿生成失败也给出可编辑的最小草稿，不阻断向导
        draft = {"skill_id": "custom_skill", "name": "自定义技能",
                 "description": req.enhanced_text[:80], "when_to_use": "类似需求出现时",
                 "tags": ["自定义"], "body": "（请在修改草稿中完善工作流程指令）"}
    # 后台定位字段对齐与安全校验
    existing = {s["skill_id"] for s in skill_loader.scan_skills()}
    sid, err = skill_loader.validate_skill_id(draft.get("skill_id"), existing)
    if err:
        sid = "custom_skill_%s" % uuid.uuid4().hex[:4]
    draft["skill_id"] = sid
    draft["name"] = str(draft.get("name") or "自定义技能")
    draft["description"] = str(draft.get("description") or "")
    draft["when_to_use"] = str(draft.get("when_to_use") or "类似需求出现时")
    tags = draft.get("tags") or []
    draft["tags"] = [str(t) for t in tags] if isinstance(tags, list) else [str(tags)]
    draft["body"] = str(draft.get("body") or "（请在修改草稿中完善工作流程指令）")
    return DraftResponse(draft=draft)


# ============ /api/save_skill ============
@router.post("/save_skill", response_model=SaveSkillResponse)
def save_skill(req: SaveSkillRequest, api_key: str = Depends(zhipu_key)):
    """确认后的草稿写入 skills/<skill_id>/ 并自动触发重建索引。

    仅在用户明确确认后调用；skill_id 再次校验（草稿生成后技能库若发生变化，
    冲突时自动追加短随机后缀，绝不覆盖已有技能）。
    """
    draft = req.draft.model_dump()
    existing = {s["skill_id"] for s in skill_loader.scan_skills()}
    sid, err = skill_loader.validate_skill_id(draft["skill_id"], existing)
    if err:
        raise HTTPException(status_code=400, detail=err)
    # validate_skill_id 对无冲突 id 原样返回；此时 existing 不含自身，需放行
    if sid != draft["skill_id"]:
        draft["skill_id"] = sid
    try:
        md_path = skill_loader.save_skill(draft)
        n, errors = vector_store.rebuild_index(api_key)
        return SaveSkillResponse(skill_id=draft["skill_id"],
                                 skill_dir=md_path,
                                 indexed_count=n, errors=errors)
    except HTTPException:
        raise
    except Exception as e:
        raise _http_error(e)
