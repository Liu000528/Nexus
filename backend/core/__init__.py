# -*- coding: utf-8 -*-
"""core/ —— 核心业务逻辑层（无任何 HTTP/框架依赖，可独立测试）。

模块职责：
- llm_client.py   智谱 GLM 调用封装（增强/推荐/直答/探活，Key 仅请求内临时使用）
- embedding.py    智谱 embedding-3 向量化封装（维度校验 2048）
- vector_store.py Chroma 操作（全局 skill_definitions 索引/检索 + 任务记忆存档）
- skill_loader.py skills/ 目录扫描、resources.zip 解压/执行/清理生命周期、草稿校验与入库
- task_manager.py 任务隔离与状态管理（task_{task_id}_queries 集合 + 历史持久化）

硬边界：
- core/ 不 import fastapi；HTTP 语义（状态码/Header）只存在于 api/ 层；
- Key 只作为函数参数在单次调用内传递，任何函数不得把 Key 写入磁盘。
"""
