# -*- coding: utf-8 -*-
"""core/abort_registry.py —— 任务级终止标志（内存态，单进程 uvicorn 足够）。

前端执行中点击「⏹ 终止」 -> POST /api/tasks/{id}/abort 设置标志 ->
execute_pipeline 在**下一个步骤开始前**检测到即中断（当前正在执行的
GLM 步骤无法中止 HTTP 调用，会在其完成后终止——前端状态条已提示
「终止中，等待当前技能完成…」）。终止后的任务保留已完成产出，
可随时通过「继续执行未完成的任务」恢复剩余步骤（与恢复链路闭环）。
"""
import threading

_LOCK = threading.Lock()
_ABORTED = set()


def request_abort(task_id):
    """设置终止标志（幂等）。"""
    with _LOCK:
        _ABORTED.add(str(task_id or ""))


def is_aborted(task_id):
    """查询终止标志。"""
    with _LOCK:
        return str(task_id or "") in _ABORTED


def clear_abort(task_id):
    """清除终止标志（每次执行开始时调用，防旧标志残留误杀新执行）。"""
    with _LOCK:
        _ABORTED.discard(str(task_id or ""))
