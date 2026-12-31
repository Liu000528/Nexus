# AGENTS.md · 仓库级入口

本仓库是 **Nexus**（Skill Agent 工作台），包含 `frontend/`（Streamlit 前端）与 `backend/`（FastAPI 后端）。全栈说明、启动方式与全部接口见 [README.md](README.md)。

## 如果你要修改前端（`frontend/`）

1. 先完整阅读 [frontend/AGENTS.md](frontend/AGENTS.md)：前端背景书、状态与消息契约、**可动 / 不可动边界**、历史踩坑清单、Git 分支与 PR 规范；
2. 只改 `frontend/`；`/api` 路径、字段、NDJSON 事件等后端契约不允许单方面变更，需先与项目负责人对齐；
3. 不要直接向 `main` 推送：从最新 `main` 切分支（`feat/frontend-*` / `fix/frontend-*` 等）提交 PR。

## 通用红线（所有人）

- 不把 API Key、`.env`、`*.key`、运行时数据（`tasks/`、`chroma_db/`、`tmp/`、`cache/`、`__pycache__/`、`*.pyc`）提交进仓库；
- 智谱 API Key 只经请求头 `X-Zhipu-Key` 在会话内传递，前后端都不落盘、不写日志；
- 不删除或跳过测试、不降低验收标准。
