# -*- coding: utf-8 -*-
"""core/runner.py —— 生成脚本的受控自动运行层（2026-09-30）。

背景：技能执行是纯 LLM 提示，LLM 只能写出「生成 GIF/图片/图表」的脚本，
无法运行它——用户还得手动建文件执行。本层在受控沙箱里替用户跑一步：

- 子进程运行后端同款解释器（sys.executable，依赖与后端一致）；
- cwd 固定为任务产物目录（脚本生成的文件天然落在 OUTPUTS_DIR/{task_id}/）；
- 120 秒超时强制终止（防死循环/无限等待）；
- 运行前后对产物目录做快照 diff，扫出脚本新生成/更新的文件；
- 失败透明：stderr 摘要返回（含缺依赖提示），绝不虚构成功。

只运行 Python 脚本（后端有解释器）；js 等其他语言跳过并注明。
"""
import os
import subprocess
import sys
import time

RUN_TIMEOUT_S = 120


def _snapshot(d):
    """目录快照：{相对路径: (mtime, size)}（排除脚本自身与提取伴随文件）。"""
    snap = {}
    for root, _dirs, files in os.walk(d):
        for f in files:
            p = os.path.join(root, f)
            rel = os.path.relpath(p, d)
            try:
                st = os.stat(p)
                snap[rel] = (st.st_mtime, st.st_size)
            except OSError:
                pass
    return snap


def run_generated_script(script_path, work_dir, timeout=RUN_TIMEOUT_S,
                         pythonpath_dirs=None):
    """受控运行 LLM 生成的 Python 脚本并扫描其生成的文件。

    pythonpath_dirs（2026-09-30）：技能自带资源目录（如 slack-gif-creator
    解压出的 core/ 包）注入脚本运行的 PYTHONPATH——脚本 import 技能随行
    模块时不再误报缺依赖。

    返回 dict：{ok, generated: [{name, path, ext, chars}], message}
    - ok=False 时 message 携带失败原因（stderr 摘要/超时），
      涉及缺依赖时附处理提示——透明呈现，绝不虚构成功。
    """
    script_path = os.path.abspath(script_path)
    if not os.path.isfile(script_path):
        return {"ok": False, "generated": [],
                "message": "脚本文件不存在，无法自动运行"}
    if not script_path.lower().endswith(".py"):
        return {"ok": False, "generated": [],
                "message": "仅支持自动运行 Python 脚本（该产物为其他语言，"
                           "请手动运行）"}
    try:
        os.makedirs(work_dir, exist_ok=True)
    except OSError as e:
        return {"ok": False, "generated": [],
                "message": "产物目录创建失败：%s" % str(e)[:100]}

    script_name = os.path.basename(script_path)
    before = _snapshot(work_dir)
    env = dict(os.environ)
    if pythonpath_dirs:
        dirs = [os.path.abspath(d) for d in pythonpath_dirs
                if d and os.path.isdir(d)]
        if dirs:
            env["PYTHONPATH"] = os.pathsep.join(
                dirs + [env.get("PYTHONPATH", "")]).rstrip(os.pathsep)
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            [sys.executable, script_path],
            cwd=work_dir, capture_output=True, timeout=timeout, text=True,
            encoding="utf-8", errors="replace", env=env)
        rc, tail = proc.returncode, (proc.stderr or "")[-400:]
    except subprocess.TimeoutExpired:
        return {"ok": False, "generated": [],
                "message": "脚本自动运行超时（>%ds）已终止：脚本可能存在"
                           "死循环或长时间等待，请检查代码后手动运行。"
                           % timeout}
    except OSError as e:
        return {"ok": False, "generated": [],
                "message": "脚本运行环境异常：%s" % str(e)[:120]}
    elapsed = round(time.perf_counter() - t0, 1)

    after = _snapshot(work_dir)
    generated = []
    for rel, (mt, sz) in after.items():
        old = before.get(rel)
        if old is None or old[1] != sz:          # 新文件或内容变化
            if rel == script_name or rel.endswith(".extract.txt"):
                continue                          # 脚本自身/伴随文件不算产物
            p = os.path.join(work_dir, rel)
            generated.append({"name": rel, "path": p,
                              "ext": os.path.splitext(rel)[1].lstrip(".")
                              .lower(), "chars": sz})

    if rc != 0:
        hint = ""
        low = tail.lower()
        if "modulenotfounderror" in low:
            try:
                mod = tail.split("ModuleNotFoundError: No module named")[-1] \
                    .split("'")[1]
            except IndexError:
                mod = "依赖"
            hint = ("（缺少模块 %s：若为第三方库请在 Nexus 后端环境执行 "
                    "pip install %s 后重试；若为技能自带模块，请确认该技能"
                    "的资源包完整）" % (mod, mod))
        return {"ok": False, "generated": generated,
                "message": "脚本运行失败（%ds）%s：%s"
                           % (elapsed, hint, tail.strip()[:200] or "无输出")}
    if not generated:
        return {"ok": True, "generated": [],
                "message": "脚本运行成功（%ds），但未检测到新生成的文件" % elapsed}
    names = "、".join(g["name"] for g in generated)
    return {"ok": True, "generated": generated,
            "message": "脚本已自动运行（%ds）并生成：%s" % (elapsed, names)}
