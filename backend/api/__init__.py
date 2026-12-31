# -*- coding: utf-8 -*-
"""api/ —— FastAPI 路由层（HTTP 语义只存在于本层）。

- deps.py    共享依赖：X-Zhipu-Key 请求头提取与校验
- chat.py    对话链路端点（enhance / search / execute / direct / recommend /
             verify_key / 任务管理）
- skill.py   技能链路端点（scan / skills / generate_skill_draft / save_skill）
- router.py  路由汇总（统一前缀 /api）
"""
