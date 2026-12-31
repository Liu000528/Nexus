# -*- coding: utf-8 -*-
"""api/chat.py —— 对话链路端点。

端点一览（统一前缀 /api，由 router.py 挂载）：
- POST /api/enhance      GLM 提示词增强（uploaded_files 非空时注入文件上下文）
- POST /api/upload       用户附件上传（multipart；存 tmp/uploads/{task_id}/）
- POST /api/search       增强文本检索 Top-3 技能（finally 静默存档任务记忆）
- POST /api/plan         Skill Net 同步规划（存档唯一发生点；返回计划 JSON）
- POST /api/execute      Skill Net 执行端点（NDJSON 流式；steps 显式=前端持计划
                          不重复存档，skill_ids 显式=手动模式，均缺省=兼容规划）
- POST /api/direct       通用模型直答（<0.3 或用户选择直答）
- POST /api/recommend    GLM 智能推荐官推荐语（0.3~0.5 区间）
- POST /api/verify_key   Key 探活（前端「测试连接」）
- GET  /api/tasks        任务列表
- POST /api/tasks        新建任务
- PUT  /api/tasks/{id}    重命名任务（只改元数据 name，不动历史与向量集合）
- GET  /api/tasks/{id}/history   加载任务聊天历史
- GET  /api/tasks/{id}/pending   查询最近未完成的 Skill Net 计划（恢复链路）
- DELETE /api/tasks/{id} 删除任务（清专属集合 + 历史 JSON，绝不动技能索引）

调度归属约定：0.5/0.3 阈值分支判断由前端完成（search 响应携带 score 与
below_threshold），后端只提供上述原子能力。
"""
import json
import os
import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from typing import List

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import StreamingResponse

from backend import config
from backend.api.deps import zhipu_key
from backend.core import abort_registry, cache_store, file_extract, llm_client
from backend.core import planner, skill_loader, task_manager, vector_store
from backend.models.schemas import (
    EnhanceRequest, EnhanceResponse,
    SearchRequest, SearchResponse,
    PlanRequest, PlanResponse, PlanStepOut,
    ExecuteRequest,
    UploadResponse, UploadFileOut,
    DirectRequest, DirectResponse,
    RecommendRequest, RecommendResponse,
    VerifyKeyRequest, VerifyKeyResponse,
    TaskCreateRequest, TaskListResponse, TaskCreatedResponse,
    TaskRenameRequest, TaskInfo,
    HistoryResponse, HistorySaveRequest, OkResponse,
    PendingPlanResponse, PendingStepOut,
)

router = APIRouter()

# task_id 白名单：防路径穿越（task_id 直接拼进上传目录路径）
_TASK_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")

_UPLOAD_CHUNK = 1024 * 1024     # 上传写盘分块大小（1MB）

# 伴随提取文本后缀（upload 落盘时由 file_extract 生成）——自动扫描/显式
# 路径都绝不能把它当附件注入（否则 LLM 会收到「文件」实为自家摘录文本）
_EXTRACT_SUFFIX = ".extract.txt"


def _resolve_upload_files(task_id, requested=None):
    """解析本任务可用的上传附件路径列表（plan/execute 共用）。

    优先取请求体显式字段；缺省/为空时自动扫描 tmp/uploads/{task_id}/——
    重试/跳过/恢复续跑时前端无需重传，只要任务未终态（done ok=true 后
    finally 才清理）目录仍在，附件就自动注入。异常一律回退空列表，
    绝不让附件解析阻断主链路。伴随提取文本（*.extract.txt）在两个分支
    都被过滤——它只供 skill_loader 读摘录注入，不是用户附件。
    """
    files = [str(p) for p in (requested or []) if str(p).strip()
             and not str(p).endswith(_EXTRACT_SUFFIX)]
    if files:
        return files
    try:
        d = skill_loader.uploads_dir(task_id)
        if os.path.isdir(d):
            return sorted(os.path.join(d, n) for n in os.listdir(d)
                          if os.path.isfile(os.path.join(d, n))
                          and not n.endswith(_EXTRACT_SUFFIX))
    except OSError:
        pass
    return []


def _http_error(exc):
    """core 层异常 -> HTTPException（401/400/502 + 中文 detail）。"""
    return HTTPException(status_code=llm_client.error_status(exc),
                         detail=llm_client.friendly_error(exc))


# ============ /api/enhance ============
@router.post("/enhance", response_model=EnhanceResponse)
def enhance(req: EnhanceRequest, api_key: str = Depends(zhipu_key)):
    """接收用户原始输入，调用 GLM 增强为结构化提示词。

    uploaded_files 非空时（2026-09-29）：增强输入附加 [用户上传文件] 块，
    让增强提示词自然覆盖「针对上传文件做 XX」的任务意图——后续规划/执行
    看到的 question 即携带文件上下文（执行侧另有绝对路径注入）。
    """
    text = req.text
    if req.uploaded_files:
        text = ("%s\n\n【用户上传文件】\n用户上传了以下文件，请围绕这些文件"
                "理解与增强任务需求：\n%s"
                % (text, "\n".join("- %s" % p for p in req.uploaded_files)))
    try:
        return EnhanceResponse(enhanced=llm_client.enhance_prompt(
            text, req.model, api_key))
    except Exception as e:
        raise _http_error(e)


# ============ /api/upload（multipart 附件上传，2026-09-29） ============
@router.post("/upload", response_model=UploadResponse)
def upload(files: List[UploadFile] = File(...), task_id: str = Form(...)):
    """接收用户附件并落盘 tmp/uploads/{task_id}/（multipart/form-data）。

    校验链（任一不过即 4xx/507，且绝不留下半成品）：
    - task_id 白名单 ^[A-Za-z0-9_-]{1,64}$（task_id 直接拼路径，防穿越）；
    - 数量 <= UPLOAD_MAX_COUNT（3）；
    - 扩展名白名单 UPLOAD_ALLOWED_EXTS（浏览器 accept 可被绕过，服务端必查）；
    - 单文件 <= UPLOAD_MAX_SIZE（50MB，分块写盘累计校验，超限立即中断）；
    - 磁盘剩余空间预检不足 -> 507（写入 OSError 同样映射 507）。
    同任务重新上传先清旧目录（覆盖语义）；落盘成功后顺手做过期目录兜底
    清理（cleanup_stale_uploads，幂等低开销）。返回 files[].path 绝对路径
    ——前端随 /api/enhance 回传；plan/execute 亦可缺省自动扫描同目录。
    """
    if not _TASK_ID_RE.match(str(task_id or "")):
        raise HTTPException(status_code=400, detail="非法任务 ID，无法保存附件")
    if not files:
        raise HTTPException(status_code=400, detail="未收到任何附件文件")
    if len(files) > config.UPLOAD_MAX_COUNT:
        raise HTTPException(status_code=400,
                            detail="单次最多上传 %d 个附件"
                                   % config.UPLOAD_MAX_COUNT)
    allowed = tuple(config.UPLOAD_ALLOWED_EXTS)
    # 磁盘空间预检（按声明 size 估算三倍余量 + 64MB 保底；不可知则跳过）
    try:
        declared = sum(int(getattr(f, "size", 0) or 0) for f in files)
        free = shutil.disk_usage(config.TMP_ROOT).free
        if free < declared * 3 + 64 * 1024 * 1024:
            raise HTTPException(status_code=507,
                                detail="磁盘空间不足，无法保存上传附件，"
                                       "请清理磁盘后重试")
    except HTTPException:
        raise
    except OSError:
        pass
    dest_dir = skill_loader.uploads_dir(task_id)
    warnings = []          # 预提取非致命提示（加密/扫描件/失败），随响应回传
    try:
        # 同任务重传 = 覆盖旧附件；顺手做过期目录兜底清理
        skill_loader.cleanup_uploads(task_id)
        skill_loader.cleanup_stale_uploads()
        os.makedirs(dest_dir, exist_ok=True)
        saved = []
        for uf in files:
            raw_name = os.path.basename(str(uf.filename or "")).strip()
            if not raw_name:
                raise HTTPException(status_code=400, detail="附件文件名无效")
            ext = os.path.splitext(raw_name)[1].lower()
            if ext not in allowed:
                raise HTTPException(
                    status_code=400,
                    detail="暂不支持 %s 文件（仅支持 %s）"
                           % (ext or raw_name,
                              "/".join(e.lstrip(".") for e in allowed)))
            dest = os.path.join(dest_dir, raw_name)
            written = 0
            with open(dest, "wb") as out:
                while True:
                    chunk = uf.file.read(_UPLOAD_CHUNK)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > config.UPLOAD_MAX_SIZE:
                        raise HTTPException(
                            status_code=400,
                            detail="文件 %s 超过 %dMB 上限"
                                   % (raw_name,
                                      config.UPLOAD_MAX_SIZE // 1048576))
                    out.write(chunk)
            saved.append(UploadFileOut(name=raw_name,
                                       path=os.path.abspath(dest),
                                       size=written))
        if not saved:
            raise HTTPException(status_code=400, detail="未收到有效的附件文件")
        # 落盘成功 -> 文本预提取（2026-09-29，问题一根因修复）：技能执行是
        # 纯 LLM 提示，LLM 读不到磁盘文件——只注入路径时看得到路径、读不到
        # 内容。这里按扩展名提取文本写伴随 <path>.extract.txt；执行时
        # skill_loader 读伴随文件把内容摘录注入 Prompt，LLM 才真正「读到」
        # 文件。加密/扫描件/损坏 -> warnings 随响应回传，绝不阻断上传。
        for sf in saved:
            try:
                text, warn = file_extract.extract_text(sf.path)
                if warn:
                    warnings.append("%s：%s" % (sf.name, warn))
                if text:
                    with open(sf.path + file_extract.EXTRACT_SUFFIX, "w",
                              encoding="utf-8") as ef:
                        ef.write(text)
            except Exception as ex:        # 双保险：提取层内部已兜底
                warnings.append("%s：文本预提取异常 %s"
                                % (sf.name, str(ex)[:80]))
    except HTTPException:
        shutil.rmtree(dest_dir, ignore_errors=True)   # 校验失败绝不留半成品
        raise
    except OSError as e:
        shutil.rmtree(dest_dir, ignore_errors=True)
        raise HTTPException(status_code=507,
                            detail="附件保存失败（磁盘写入异常）：%s"
                                   % str(e)[:120])
    return UploadResponse(ok=True, task_id=task_id, files=saved,
                          warnings=warnings,
                          message="已接收 %d 个附件" % len(saved))


# ============ /api/search ============
@router.post("/search", response_model=SearchResponse)
def search(req: SearchRequest, api_key: str = Depends(zhipu_key)):
    """增强文本检索 Top-3 技能；静默存档任务记忆（失败不阻断）。

    并行化（2026-09-29 性能专项）：检索与存档互相独立（各自一次
    embedding 往返），串行时耗时相加、并行后取 max——配合同文本
    嵌入缓存，检索链路延迟近乎减半。响应语义不变（hits + archived）。
    """
    hits, archived = [], False
    with ThreadPoolExecutor(max_workers=2) as ex:
        fut_arch = ex.submit(vector_store.archive_query,
                             req.task_id, req.original, req.text,
                             req.model, api_key)
        try:
            if vector_store.count_indexed() > 0:
                try:
                    hits = vector_store.search_skills(api_key, req.text,
                                                      top_k=req.top_k)
                except Exception:
                    hits = []      # 检索异常按无匹配处理，不阻断
        finally:
            try:
                archived = bool(fut_arch.result())
            except Exception:
                archived = False   # 存档失败静默（原 finally 语义）
    return SearchResponse(results=hits, archived=archived)


# ============ /api/plan（同步规划） ============
@router.post("/plan", response_model=PlanResponse)
def plan(req: PlanRequest, api_key: str = Depends(zhipu_key)):
    """Skill Net 规划端点（同步，拆分自 /api/execute）。

    拆分原因：NDJSON 是单向流，规划、执行混在一条流里时前端无法在
    步骤失败后交互（重试/跳过）。改为「计划先行」：前端先同步拿计划，
    再持计划调 /api/execute（显式 steps）分次流式执行，失败步骤由
    前端渲染重试/跳过按钮续跑。

    流程：
    1) 任务记忆静默存档（失败不阻断，archived 随响应返回）——本端点是
       Skill Net 链路存档的**唯一发生点**，后续 /api/execute(steps) 不重复存档；
    2) Planner 规划（一次 GLM：增强提示词 + 全库技能简介 -> 执行计划）；
    3) 同步返回 mode/steps(含中文名)/note/answer/error/archived。

    mode=direct 时 answer 为通用模型直答内容（前端短路展示并追加技能
    自生长邀请，无需再执行）——规划 GLM 异常也会兜底到这里，绝不 error 死路；
    mode=error 仅表示直答兜底也失败（网络/Key 彻底不可用）。
    top_score 为降级检索 Top-1 得分（-1=未发生检索），随「待创建技能」
    状态打包给前端。

    并行化（2026-09-29 性能专项）：存档（一次 embedding 往返）与规划
    （GLM 调用，秒级大头）互相独立，串行时存档纯阻塞在规划之前；
    并行后总延迟 = max(存档, 规划)，存档被规划耗时完全掩盖。
    """
    with ThreadPoolExecutor(max_workers=2) as ex:
        fut_arch = ex.submit(vector_store.archive_query,
                             req.task_id, req.original, req.question,
                             req.model, api_key)
        result = planner.make_plan(
            req.question, api_key, req.model,
            skills_dir=config.SKILLS_DIR,
            restrict_ids=req.restrict_ids,
            uploaded_files=_resolve_upload_files(req.task_id,
                                                 req.uploaded_files))
        try:
            archived = bool(fut_arch.result())
        except Exception:
            archived = False
    names = {s["skill_id"]: s["name"]
             for s in skill_loader.scan_skills(config.SKILLS_DIR)}
    return PlanResponse(
        mode=result.mode,
        steps=[PlanStepOut(step=s.step, skill_id=s.skill_id, sub_task=s.sub_task,
                           name=names.get(s.skill_id, s.skill_id),
                           depends_on=list(s.depends_on or []),
                           complexity=s.complexity,
                           ref_skill_id=s.ref_skill_id)
               for s in result.steps],
        note=result.note, answer=result.answer,
        error=result.error, archived=archived,
        top_score=result.top_score)


# ============ /api/execute（NDJSON 流式） ============
@router.post("/execute")
def execute(req: ExecuteRequest, api_key: str = Depends(zhipu_key)):
    """Skill Net 执行端点（NDJSON 流式返回）。

    三种路径（按 steps / skill_ids 是否显式传入区分）：

    前端持计划模式（steps 显式，Skill Net 主链路）：
        跳过规划且**不重复存档**（存档已在 /api/plan 完成）。
        done_context/start_index 供失败重试/跳过续跑：注入前序产出精炼、
        事件编号对齐原计划。
        事件序列：start -> plan -> (progress -> skill_result)* -> done。

    手动模式（仅 skill_ids 显式，遗留多选卡片路径）：
        静默存档后按 skill_ids 顺序直接流水线执行。
        事件序列：start(mode=manual) -> (progress -> skill_result)* -> done。

    兼容规划模式（steps/skill_ids 均不显式，旧前端路径）：
        静默存档 + 内部规划 + direct 短路/执行。
        事件序列：start(mode=plan) -> plan -> (progress -> skill_result)* -> done。

    done 事件成功时携带组装后的回答 answer（注意持计划续跑场景该值仅含
    本次流步骤，跨流组装由前端完成）与本次流耗时 elapsed_total。

    上传附件（2026-09-29）：
    - 请求体 uploaded_files 缺省时自动扫描 tmp/uploads/{task_id}/（重试/
      恢复续跑前端无需重传），路径列表逐步注入 execute_skill 的
      [用户上传文件]块（技能脚本按绝对路径读取真实文件）；
    - 带附件的执行**不查不写指纹缓存**（同问题不同文件结果必然不同，
      缓存回放是错误行为）；
    - 生命周期铁律：done(ok=true) 终态后在 finally 中整目录删除上传附件
      （用完即清）；ok=false（失败/终止）保留供重试/恢复，由上传端点的
      过期兜底清理（UPLOAD_STALE_HOURS）防泄漏。
    """
    def event_stream():
        # done 事件引用（finally 清理判定）；每次执行开始清终止标志
        # （防上一次终止的旧标志误杀本次执行）
        done_ev = None
        up_files = _resolve_upload_files(req.task_id, req.uploaded_files)
        abort_registry.clear_abort(req.task_id)
        try:
            # ---- 指纹缓存 helper（第四层·治本：相同需求+相同技能组合 -> 零秒回放） ----
            def cache_probe(exec_steps, full_run):
                """完整首跑查询指纹缓存。返回 (key, hit)；key=None 表示本次不查/不写。"""
                if not full_run:
                    return None, None
                try:
                    fp = cache_store.skills_fingerprint(config.SKILLS_DIR)
                    key = cache_store.cache_key(req.question, exec_steps,
                                                req.model, fp)
                    return key, cache_store.load_cache(key)
                except Exception:
                    return None, None    # 缓存异常绝不阻断主链路

            def cached_done_events(mode, steps_out, hit, archived_flag):
                """命中回放事件：start(+plan) + done(cached=true)。"""
                yield json.dumps({"type": "start", "mode": mode,
                                  "archived": archived_flag},
                                 ensure_ascii=False) + "\n"
                if steps_out is not None:
                    yield json.dumps({"type": "plan", "mode": "plan",
                                      "steps": steps_out, "note": "",
                                      "archived": archived_flag},
                                     ensure_ascii=False) + "\n"
                yield json.dumps({"type": "done", "ok": True,
                                  "answer": hit.get("answer", ""),
                                  "cached": True, "elapsed_total": 0.0,
                                  "message": "命中缓存（相同需求与技能组合），"
                                             "已直接返回上一次结果"},
                                 ensure_ascii=False) + "\n"

            explicit_steps = list(req.steps or [])
            if explicit_steps:
                # A) 前端持计划：不存档；plan 事件回传完整计划（续跑方前端已有面板，忽略即可）
                names = {s["skill_id"]: s["name"]
                         for s in skill_loader.scan_skills(config.SKILLS_DIR)}
                steps = [{"step": req.start_index + n, "skill_id": st.skill_id,
                          "sub_task": st.sub_task, "depends_on": list(st.depends_on or []),
                          "complexity": st.complexity,
                          "name": names.get(st.skill_id, st.skill_id),
                          "ref_skill_id": st.ref_skill_id}
                         for n, st in enumerate(explicit_steps)]
                exec_steps = [{"skill_id": st.skill_id, "sub_task": st.sub_task,
                               "depends_on": list(st.depends_on or []),
                               "complexity": st.complexity}
                              for st in explicit_steps]
                # 领域参考入执行步骤（仅在非空时加入，空值不改变缓存指纹键）
                for _d, _st in zip(exec_steps, explicit_steps):
                    if _st.ref_skill_id:
                        _d["ref_skill_id"] = _st.ref_skill_id
                cache_key_v, hit = cache_probe(
                    exec_steps, req.start_index == 1 and not req.done_context
                    and not up_files)
                if hit:
                    yield from cached_done_events("steps", steps, hit, False)
                    return
                mode = "resume" if req.done_context else "steps"
                yield json.dumps({"type": "start", "mode": mode,
                                  "archived": False}, ensure_ascii=False) + "\n"
                yield json.dumps({"type": "plan", "mode": "plan", "steps": steps,
                                  "note": "", "archived": False},
                                 ensure_ascii=False) + "\n"
            elif req.skill_ids:
                # B) 手动模式（遗留）：存档照旧
                exec_steps = [{"skill_id": sid, "sub_task": "",
                                "complexity": skill_loader.classify_complexity(
                                    req.question)}
                               for sid in req.skill_ids]
                cache_key_v, hit = cache_probe(exec_steps, not up_files)
                if hit:
                    yield from cached_done_events("manual", None, hit, False)
                    return
                try:
                    archived = bool(vector_store.archive_query(
                        req.task_id, req.original, req.question, req.model, api_key))
                except Exception:
                    archived = False
                yield json.dumps({"type": "start", "mode": "manual",
                                  "archived": archived}, ensure_ascii=False) + "\n"
            else:
                # C) 兼容路径：内部规划 + direct 短路
                try:
                    archived = bool(vector_store.archive_query(
                        req.task_id, req.original, req.question, req.model, api_key))
                except Exception:
                    archived = False
                plan = planner.make_plan(
                    req.question, api_key, req.model,
                    skills_dir=config.SKILLS_DIR, uploaded_files=up_files)
                if plan.mode == "error":
                    yield json.dumps({"type": "start", "mode": "plan",
                                      "archived": archived}, ensure_ascii=False) + "\n"
                    yield json.dumps({"type": "done", "ok": False,
                                      "message": plan.error},
                                     ensure_ascii=False) + "\n"
                    return
                names = {s["skill_id"]: s["name"]
                         for s in skill_loader.scan_skills(config.SKILLS_DIR)}
                steps = [{"step": s.step, "skill_id": s.skill_id,
                          "sub_task": s.sub_task, "depends_on": list(s.depends_on or []),
                          "complexity": s.complexity,
                          "name": names.get(s.skill_id, s.skill_id),
                          "ref_skill_id": s.ref_skill_id}
                         for s in plan.steps]
                exec_steps = [{"skill_id": s.skill_id, "sub_task": s.sub_task,
                               "depends_on": list(s.depends_on or []),
                               "complexity": s.complexity}
                              for s in plan.steps]
                # 领域参考入执行步骤（仅在非空时加入，空值不改变缓存指纹键）
                for _d, _s in zip(exec_steps, plan.steps):
                    if _s.ref_skill_id:
                        _d["ref_skill_id"] = _s.ref_skill_id
                cache_key_v, hit = cache_probe(exec_steps, not up_files)
                if hit:
                    yield from cached_done_events("plan", steps, hit, archived)
                    return
                yield json.dumps({"type": "start", "mode": "plan",
                                  "archived": archived}, ensure_ascii=False) + "\n"
                yield json.dumps({"type": "plan", "mode": plan.mode,
                                  "steps": steps,
                                  "note": plan.note, "archived": archived},
                                 ensure_ascii=False) + "\n"
                if plan.mode == "direct":
                    yield json.dumps({"type": "done", "ok": True, "mode": "direct",
                                      "answer": plan.answer,
                                      "message": "无匹配技能，已由通用模型直接回答"},
                                     ensure_ascii=False) + "\n"
                    return

            # 流水线执行（三种路径共用同一执行引擎；续跑上下文经
            # done_context/start_index 透传；每步 Token 预算/思考档位按步骤
            # 复杂度档位在 execute_pipeline 内部动态分派；上传附件路径
            # 逐步注入 [用户上传文件] 块）
            done_ev = None
            for ev in skill_loader.execute_pipeline(
                    exec_steps, req.question, api_key,
                    model=req.model, skills_dir=config.SKILLS_DIR,
                    done_context=[c.model_dump() for c in (req.done_context or [])],
                    start_index=req.start_index, task_id=req.task_id,
                    uploaded_files=up_files):
                if ev.get("type") == "done":
                    done_ev = ev
                yield json.dumps(ev, ensure_ascii=False) + "\n"
            # 完整首跑成功 -> 写缓存（下次同需求零秒响应；失败静默不影响结果）
            if cache_key_v and done_ev and done_ev.get("ok") and done_ev.get("answer"):
                try:
                    cache_store.save_cache(cache_key_v, {
                        "question": req.question,
                        "steps": [{"skill_id": st["skill_id"],
                                   "sub_task": str(st.get("sub_task") or ""),
                                   "depends_on": list(st.get("depends_on") or [])}
                                  for st in exec_steps],
                        "answer": done_ev["answer"],
                        "elapsed_total": done_ev.get("elapsed_total"),
                        "model": req.model,
                    })
                except Exception:
                    pass
        finally:
            # 上传附件生命周期（2026-09-29 铁律）：任务成功终态 -> 用完即清；
            # 失败/终止（ok=false）保留供重试/恢复续跑，由过期兜底清理防泄漏
            if done_ev and done_ev.get("ok"):
                try:
                    skill_loader.cleanup_uploads(req.task_id)
                except Exception:
                    pass

    return StreamingResponse(event_stream(), media_type="application/x-ndjson")


# ============ /api/direct ============
@router.post("/direct", response_model=DirectResponse)
def direct(req: DirectRequest, api_key: str = Depends(zhipu_key)):
    """无匹配或用户选择直答时，由通用模型回答。"""
    try:
        return DirectResponse(answer=llm_client.direct_answer(
            req.text, api_key, req.model))
    except Exception as e:
        raise _http_error(e)


# ============ /api/recommend ============
@router.post("/recommend", response_model=RecommendResponse)
def recommend(req: RecommendRequest, api_key: str = Depends(zhipu_key)):
    """GLM 智能推荐官：0.3~0.5 区间生成大白话推荐语（异常自动降级为引导文案）。"""
    return RecommendResponse(recommendation=llm_client.generate_recommendation(
        req.question, [h.model_dump() for h in req.hits], api_key, req.model))


# ============ /api/verify_key ============
@router.post("/verify_key", response_model=VerifyKeyResponse)
def verify_key(req: VerifyKeyRequest, api_key: str = Depends(zhipu_key)):
    """极简探活：401/404 判定 Key 无效；429 视为通过。供前端「测试连接」。"""
    ok, message = llm_client.verify_key(api_key, req.model)
    return VerifyKeyResponse(ok=ok, message=message)


# ============ 任务管理 ============
@router.get("/tasks", response_model=TaskListResponse)
def list_tasks():
    """任务列表（元数据）。列表为空时自动创建一个默认任务。"""
    tasks = task_manager.load_tasks_index()
    if not tasks:
        task_manager.create_task()
        tasks = task_manager.load_tasks_index()
    return TaskListResponse(tasks=tasks)


@router.post("/tasks", response_model=TaskCreatedResponse)
def create_task(req: TaskCreateRequest):
    """新建任务（名称可空，默认「新任务」）。"""
    return TaskCreatedResponse(task=task_manager.create_task(req.name))


@router.put("/tasks/{task_id}", response_model=TaskCreatedResponse)
def rename_task(task_id: str, req: TaskRenameRequest):
    """重命名任务：只更新元数据 name 字段并持久化。

    硬性边界：绝不重建/清空 task_{task_id}_queries 向量集合，
    绝不影响该任务的聊天历史。空名/纯空格 400，任务不存在 404。
    """
    name = (req.name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="任务名称不能为空")
    task = task_manager.rename_task(task_id, name)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在：%s" % task_id)
    return TaskCreatedResponse(task=TaskInfo(**task))


@router.get("/tasks/{task_id}/history", response_model=HistoryResponse)
def task_history(task_id: str):
    """加载任务聊天历史（消息结构由前端定义，后端原样返回）。"""
    return HistoryResponse(task_id=task_id,
                           messages=task_manager.load_task_history(task_id))


@router.post("/tasks/{task_id}/history", response_model=OkResponse)
def save_history(task_id: str, req: HistorySaveRequest):
    """全量保存任务聊天历史（前端每次消息变更后推送，后端原样落盘）。"""
    task_manager.save_task_history(task_id, req.messages)
    return OkResponse(ok=True)


@router.get("/tasks/{task_id}/pending", response_model=PendingPlanResponse)
def task_pending(task_id: str):
    """查询任务内最近一个未完成的 Skill Net 计划（「继续执行」恢复链路）。

    从持久化聊天历史倒序扫描 skill_net 消息：存在 pending/running/failed
    步骤即视为未完成（running=中断残留，一并重跑）。found=True 时返回
    全量步骤（含已完成步骤的状态与产出，前端重建完整面板）、续跑起点
    start_index（最早未完成步骤号，failed 原位重试语义）与原任务的
    question/original（用户要求：恢复时直接用原始增强词+技能路径续跑，
    绝不把恢复指令本身拿去增强/匹配技能）。任务不存在/无历史返回 found=False。
    """
    try:
        messages = task_manager.load_task_history(task_id)
    except Exception:
        messages = []
    for msg in reversed(messages):
        if not isinstance(msg, dict) or msg.get("type") != "skill_net":
            continue
        steps = [s for s in (msg.get("steps") or []) if isinstance(s, dict)]
        undone = [s for s in steps
                  if s.get("state") in ("pending", "running", "failed")]
        if not steps or not undone:
            continue    # 该计划已完成或为空，继续找更早的未完成计划
        step_nums = [int(s.get("step", 0) or 0) for s in steps]
        start_index = min(int(s.get("step", 0) or 0) for s in undone) \
            if all(n > 0 for n in step_nums) else 1
        return PendingPlanResponse(
            found=True, mode=str(msg.get("mode", "plan")),
            question=str(msg.get("question", "")),
            original=str(msg.get("original", "")),
            note=str(msg.get("note", "")),
            archived=msg.get("archived"),
            start_index=start_index,
            steps=[PendingStepOut(
                step=int(s.get("step", 0) or 0),
                skill_id=str(s.get("skill_id", "")),
                sub_task=str(s.get("sub_task", "")),
                name=str(s.get("name") or s.get("skill_id", "")),
                depends_on=list(s.get("depends_on") or []),
                complexity=str(s.get("complexity", "simple")),
                ref_skill_id=str(s.get("ref_skill_id", "")),
                state=str(s.get("state", "pending")),
                elapsed=s.get("elapsed"),
                answer=str(s.get("answer", "")),
                error=str(s.get("error", "")))
                for s in steps],
            total=len(steps))
    return PendingPlanResponse(found=False)


@router.post("/tasks/{task_id}/abort", response_model=OkResponse)
def abort_task(task_id: str):
    """终止任务当前执行（前端「⏹ 终止」按钮）。

    仅设置终止标志：execute_pipeline 在下一个步骤开始前检测到即中断
    剩余步骤（当前正在执行的 GLM 步骤会在其完成后终止）。已完成产出
    全部保留，可通过「继续执行未完成的任务」恢复剩余步骤。
    """
    abort_registry.request_abort(task_id)
    return OkResponse(ok=True, message="已请求终止任务 %s" % task_id)


@router.delete("/tasks/{task_id}", response_model=OkResponse)
def delete_task(task_id: str):
    """删除任务：清理专属向量集合 + 历史 JSON；绝不触碰 skills/ 与技能索引。

    2026-09-30 补齐残留清理：上传附件（tmp/uploads/{task_id}/，含
    extract.txt 伴随文件）与产物文件（OUTPUTS_DIR/{task_id}/）一并删除
    ——删除对话即抹除该任务的全部数据痕迹。
    """
    task_manager.delete_task_artifacts(config.CHROMA_PATH, task_id)
    task_manager.remove_task(task_id)
    try:
        skill_loader.cleanup_uploads(task_id)
    except Exception:
        pass
    shutil.rmtree(os.path.join(config.OUTPUTS_DIR, str(task_id)),
                  ignore_errors=True)
    return OkResponse(ok=True, message="任务 %s 已删除" % task_id)
