# -*- coding: utf-8 -*-
"""api/docs.py —— 自主文档生成端点（2026-09-29）。

- POST /api/doc/preview   意图识别 + 类型默认大纲（纯关键词零 LLM，瞬时；
                          2026-09-29 二轮起返回 needs_source/format）
- POST /api/doc/generate  分章节流式生成（NDJSON：start -> [stage*] ->
                          section* -> done），uploaded_files 缺省时自动
                          扫描 tmp/uploads/{task_id}/——与 /api/execute
                          同一条「自动扫描 + 伴随摘录」链路；
                          needs_source=True 时先调用技能总结源文件再
                          逐节生成（复合模式，治「总结文件+生成文档」
                          类任务被吞、技能零调用）
- POST /api/doc/revise    按指令修订（原地覆盖 + 修订历史入 meta；
                          Word 版随修订重导出）
- GET  /api/doc/list      近期文档列表
"""
import json
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from backend.api.chat import _resolve_upload_files
from backend.api.deps import zhipu_key
from backend.core import docgen

router = APIRouter()


class DocPreviewRequest(BaseModel):
    text: str


class DocGenerateRequest(BaseModel):
    task_id: str
    text: str
    doc_type: str = "requirements"
    title: str = "未命名文档"
    outline: List[str] = []
    model: str = ""
    uploaded_files: Optional[List[str]] = None
    needs_source: bool = False      # 复合模式：先技能总结源文件再生成
    format: str = "md"              # md | docx（Word 版随修订重导出）


class DocReviseRequest(BaseModel):
    doc_id: str
    instruction: str
    model: str = ""


@router.post("/doc/preview")
def doc_preview(req: DocPreviewRequest):
    """意图识别（零 LLM 瞬时返回）：{matched, doc_type, label, title,
    outline, needs_source, format}。

    前端在发送分流阶段调用——命中即弹文档确认卡（类型/标题/大纲可改），
    未命中走原增强链路，主流程零开销。needs_source=True 时前端卡片会
    提示「生成前先调技能总结源文件，请确认已上传附件」。
    """
    return docgen.detect_doc_intent(req.text)


@router.post("/doc/generate")
def doc_generate(req: DocGenerateRequest, api_key: str = Depends(zhipu_key)):
    """分章节流式生成文档（NDJSON 事件流，与 /api/execute 同风格）。

    附件上下文：请求体 uploaded_files 显式优先，缺省时自动扫描
    tmp/uploads/{task_id}/（重试/恢复场景无需前端重传）。
    needs_source=True（复合模式）：先调用技能（pdf/docx/xlsx/pptx）
    总结源文件——绝不跳过总结、绝不绕开技能系统。
    """
    def stream():
        files = _resolve_upload_files(req.task_id,
                                      requested=req.uploaded_files)
        try:
            for ev in docgen.iter_generate(
                    req.text, req.doc_type, req.title, req.outline,
                    req.model, api_key, uploaded_files=files,
                    needs_source=req.needs_source, fmt=req.format):
                # StreamingResponse 只接受 str/bytes——事件必须逐条序列化
                # 成 NDJSON 行（与 /api/execute 的流式契约一致）
                yield json.dumps(ev, ensure_ascii=False) + "\n"
        except Exception as e:      # 兜底：任何意外都以 done(ok=false) 收尾
            yield json.dumps({"type": "done", "ok": False,
                              "message": "文档生成异常：%s" % str(e)[:120]},
                             ensure_ascii=False) + "\n"
    return StreamingResponse(stream(), media_type="application/x-ndjson")


@router.post("/doc/revise")
def doc_revise(req: DocReviseRequest, api_key: str = Depends(zhipu_key)):
    """按指令修订文档（原地覆盖同一名文件，返回更新后全文与修订历史）。"""
    if not str(req.instruction or "").strip():
        raise HTTPException(status_code=400, detail="修改指令不能为空")
    try:
        return docgen.revise(req.doc_id, req.instruction, req.model, api_key)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=502,
                            detail="文档修订失败：%s" % str(e)[:120])


@router.get("/doc/list")
def doc_list():
    """近期生成文档列表（新在前，供侧栏/管理入口使用）。"""
    return {"ok": True, "docs": docgen.list_docs()}
