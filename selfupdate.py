# -*- coding: utf-8 -*-
"""启动器自身的增量更新：下载 update.7z → 退出后用脚本替换文件 → 自动重启。

为什么需要独立脚本：Windows 上运行中的 exe/dll 不能被覆盖，必须先让启动器退出，
再由一个与它无关的进程搬运文件。这里生成一个 .cmd 来做这件事：

    等本进程退出 → 解压好的文件覆盖到安装目录 → 删掉新版本已移除的文件
    → 重新启动启动器 → 自删

设计要点：
    · 只更新**必要的文件**（update.7z 通常几百 KB～几 MB），不再整包 100 MB
    · 有 app-files.json 就能算出「新版本删了哪些文件」，一并清理，避免留孤儿
    · 任何异常都不让启动器崩：失败就退回「手动替换」的旧路径
"""

import json
import os
import shutil
import subprocess
import time

#: 更新包/整包/清单的资产名后缀（对齐 ok-manager 的命名方式）
SUFFIX_FILES = "-files.json"
SUFFIX_UPDATE = "-update.7z"
SUFFIX_FULL_7Z = "-full.7z"
SUFFIX_FULL_ZIP = "-full.zip"

STAGING_PREFIX = "staging-"


def pick_assets(assets):
    """从 release 资产里挑出三类：清单 / 增量包 / 整包。

    assets: [{"name":..., "browser_download_url":..., "size":...}]
    返回 {"files": a|None, "update": a|None, "full": a|None}
    """
    out = {"files": None, "update": None, "full": None}
    for a in assets or []:
        name = (a.get("name") or "").lower()
        if name.endswith(SUFFIX_FILES):
            out["files"] = a
        elif name.endswith(SUFFIX_UPDATE):
            out["update"] = a
        elif name.endswith(SUFFIX_FULL_7Z) or name.endswith(SUFFIX_FULL_ZIP):
            if out["full"] is None:
                out["full"] = a
    return out


def find_7z(base_dir):
    """找能解压 .7z 的程序（7z.exe/7za.exe/7zr.exe 都可解压）。"""
    cands = []
    portable = os.path.join(base_dir, ".cache", "7zportable")
    for sub in ("x64", ""):
        for name in ("7z.exe", "7za.exe", "7zr.exe"):
            cands.append(os.path.join(portable, sub, name))
    for root in (os.environ.get("ProgramFiles", ""),
                 os.environ.get("ProgramFiles(x86)", "")):
        if root:
            cands.append(os.path.join(root, "7-Zip", "7z.exe"))
    for p in cands:
        try:
            if p and os.path.isfile(p) and os.path.getsize(p) > 100 * 1024:
                return p
        except OSError:
            pass
    return shutil.which("7z") or shutil.which("7za") or ""


def read_manifest(path):
    """读 files.json → {相对路径: sha256}。"""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return {x["path"]: x.get("sha256", "") for x in data.get("files", [])}
    except Exception:
        return {}


def extract(seven, archive, dest_dir):
    """解压到 dest_dir（已存在则复用）。返回 True/False。"""
    os.makedirs(dest_dir, exist_ok=True)
    try:
        proc = subprocess.run(
            [seven, "x", archive, "-o" + dest_dir, "-y", "-bso0", "-bsp0"],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=600)
        return proc.returncode == 0
    except Exception:
        return False


def _removed_files(app_dir, new_manifest):
    """当前安装目录里、但新版本清单里没有的文件 → 应当删除。

    只对比「当前安装目录有 app-files.json」的情况；没有就不删（安全优先）。
    """
    cur = os.path.join(app_dir, "app-files.json")
    if not os.path.isfile(cur) or not new_manifest:
        return []
    old = read_manifest(cur)
    new_keys = {p.replace("\\", "/") for p in new_manifest}
    out = []
    for rel in old:
        norm = rel.replace("\\", "/")
        if norm in new_keys:
            continue
        full = os.path.join(app_dir, norm.replace("/", os.sep))
        if os.path.isfile(full):
            out.append(norm)
    return out


def write_updater_script(app_dir, staging, exe_name, wait_pid,
                         removed=None, work_dir=None, log_path=None):
    """生成一个 .cmd：等进程退出 → 覆盖文件 → 删除孤儿 → 重启 → 自删。

    返回脚本路径。用 .cmd 而不是 py 脚本，是为了不依赖任何 Python 环境
    （用户机器上启动器是打包版，没有可用的解释器）。
    """
    work_dir = work_dir or os.path.join(app_dir, ".cache", "selfupdate")
    os.makedirs(work_dir, exist_ok=True)
    log_path = log_path or os.path.join(work_dir, "update.log")
    script = os.path.join(work_dir, "apply_update.cmd")

    lines = [
        "@echo off",
        "chcp 65001 >nul",
        "setlocal",
        'echo [%DATE% %TIME%] update start >> "{}"'.format(log_path),
        "",
        "rem ---- 1) 等启动器退出（最多 120 秒） ----",
        "set /a WAIT=0",
        ":waitloop",
        'tasklist /FI "PID eq {pid}" 2>nul | find /i "{pid}" >nul'.format(pid=wait_pid),
        "if not errorlevel 1 (",
        "  set /a WAIT+=1",
        "  if %WAIT% GEQ 120 goto giveup",
        "  ping -n 2 127.0.0.1 >nul",
        "  goto waitloop",
        ")",
        "",
        "rem ---- 2) 覆盖新文件 ----",
        'robocopy "{}" "{}" /E /IS /IT /R:2 /W:1 /NFL /NDL /NJH /NJS >> "{}" 2>&1'.format(
            staging, app_dir, log_path),
        "set RC=%ERRORLEVEL%",
        'echo [%DATE% %TIME%] robocopy rc=%RC% >> "{}"'.format(log_path),
        "if %RC% GEQ 8 goto giveup",
        "",
    ]

    if removed:
        lines.append("rem ---- 3) 删除新版本已移除的文件 ----")
        for rel in removed:
            full = os.path.join(app_dir, rel.replace("/", os.sep))
            lines.append('if exist "{}" del /f /q "{}" >> "{}" 2>&1'.format(
                full, full, log_path))
        lines.append("")

    lines += [
        "rem ---- 4) 重启启动器 ----",
        'start "" "{}"'.format(os.path.join(app_dir, exe_name)),
        'echo [%DATE% %TIME%] restarted >> "{}"'.format(log_path),
        "goto cleanup",
        "",
        ":giveup",
        'echo [%DATE% %TIME%] GIVEUP rc=%RC% >> "{}"'.format(log_path),
        'start "" "{}"'.format(os.path.join(app_dir, exe_name)),
        "",
        ":cleanup",
        "rem ---- 5) 清理暂存与自身 ----",
        'rmdir /s /q "{}" 2>nul'.format(staging),
        'del /f /q "%~f0" 2>nul',
        "endlocal",
        "exit /b",
    ]

    with open(script, "w", encoding="utf-8") as f:
        f.write("\r\n".join(lines) + "\r\n")
    return script


def launch_updater(script_path):
    """脱离启动器进程，独立运行更新脚本。"""
    try:
        subprocess.Popen(
            ["cmd.exe", "/c", script_path],
            cwd=os.path.dirname(script_path),
            creationflags=(getattr(subprocess, "CREATE_NO_WINDOW", 0)
                           | getattr(subprocess, "DETACHED_PROCESS", 0)),
            close_fds=True,
        )
        return True
    except Exception:
        return False


def prepare(app_dir, archive_path, exe_name, wait_pid, seven_zip=""):
    """完整准备一次更新：解压 → 算孤儿 → 写脚本。

    返回 (ok, 说明, 脚本路径)。**不负责退出启动器**，调用方决定何时退。
    """
    try:
        seven = seven_zip or find_7z(app_dir)
        if not seven:
            return False, "找不到 7z，无法解压更新包", ""

        work = os.path.join(app_dir, ".cache", "selfupdate")
        staging = os.path.join(work, STAGING_PREFIX + time.strftime("%Y%m%d-%H%M%S"))
        if os.path.isdir(staging):
            shutil.rmtree(staging, ignore_errors=True)

        if not extract(seven, archive_path, staging):
            return False, "解压更新包失败", ""

        # 增量包自带 app-files.json；没有就退化为「只覆盖、不删孤儿」
        new_manifest = read_manifest(os.path.join(staging, "app-files.json"))
        removed = _removed_files(app_dir, new_manifest) if new_manifest else []

        script = write_updater_script(
            app_dir, staging, exe_name, wait_pid, removed=removed)
        return True, ("已准备 %d 个文件%s" % (
            len(new_manifest) if new_manifest else 0,
            ("，将清理 %d 个旧文件" % len(removed)) if removed else "")), script
    except Exception as e:
        return False, "准备更新失败：%s" % (e,), ""