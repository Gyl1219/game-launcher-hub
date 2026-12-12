# -*- coding: utf-8 -*-
"""把日志与运行报告打包导出。

对应 ok-manager 的 LogExportService：导出最近一天的日志和运行报告到一个
.7z 包，并控制在可配置的大小预算内（默认 20 MB）。

超出预算时的裁剪顺序（与 ok-manager 一致）：
    ① 先丢最老的运行报告目录（报告可再生成，日志不行）
    ② 还超就丢最老的日志文件
    ③ 还超就丢报告里的截图帧
"""

import os
import shutil
import subprocess
import time

from .paths import export_dir, reports_dir_for, EXPORT_MAX_MB

#: 默认只导出最近一天的日志
DEFAULT_DAYS = 1


class ExportResult(object):
    """导出结果。"""

    def __init__(self):
        self.ok = False
        self.path = ""
        self.size = 0
        self.files = 0
        self.message = ""

    def __repr__(self):
        return "<ExportResult ok=%s path=%s size=%s files=%s>" % (
            self.ok, self.path, self.size, self.files)


def _dir_size(path):
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


def _find_7z(base_dir=None):
    """找一个能用的 7z.exe。找不到返回 ""。

    优先 7z.exe / 7za.exe（都能**创建** .7z）；**排除 7zr.exe**——它只能解压，
    不能建包。本项目自带的便携 7-Zip 在 .cache/7zportable/x64/ 下，要递归找。
    """
    names = ("7z.exe", "7za.exe")
    roots = []
    if base_dir:
        roots.append(os.path.join(base_dir, ".cache", "7zportable"))
    for env in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        v = os.environ.get(env)
        if v:
            roots.append(os.path.join(v, "7-Zip"))
    roots.append("C:/Program Files/7-Zip")
    roots.append("C:/Program Files (x86)/7-Zip")

    # 便携目录：优先 x64 子目录（64 位宿主用），再递归其它层
    for root in roots:
        if not os.path.isdir(root):
            continue
        for name in names:
            direct = os.path.join(root, name)
            if _usable(direct):
                return direct
        x64 = os.path.join(root, "x64")
        if os.path.isdir(x64):
            for name in names:
                p = os.path.join(x64, name)
                if _usable(p):
                    return p
        for dirpath, _dirs, files in os.walk(root):
            for name in names:
                if name in files:
                    p = os.path.join(dirpath, name)
                    if _usable(p):
                        return p
    # PATH
    try:
        for name in ("7z", "7za"):
            p = shutil.which(name)
            if p and _usable(p):
                return p
    except Exception:
        pass
    return ""


def _usable(path):
    try:
        return bool(path) and os.path.isfile(path) and os.path.getsize(path) > 100 * 1024
    except OSError:
        return False


def _collect_logs(base_dir, days=DEFAULT_DAYS):
    """最近 days 天的日志文件列表。"""
    logs_dir = os.path.join(base_dir, "logs")
    out = []
    cutoff = time.time() - days * 86400
    try:
        if not os.path.isdir(logs_dir):
            return out
        for name in os.listdir(logs_dir):
            p = os.path.join(logs_dir, name)
            if not os.path.isfile(p):
                continue
            if not name.lower().endswith((".log", ".txt", ".json")):
                continue
            try:
                if os.path.getmtime(p) < cutoff:
                    continue
            except OSError:
                continue
            out.append(p)
    except Exception:
        pass
    return out


def _collect_reports(base_dir, days=DEFAULT_DAYS):
    """最近 days 天的报告目录列表（按时间从新到旧）。"""
    root = reports_dir_for(base_dir)
    out = []
    cutoff = time.time() - days * 86400
    try:
        if not os.path.isdir(root):
            return out
        for key_dir in os.listdir(root):
            full_key = os.path.join(root, key_dir)
            if not os.path.isdir(full_key):
                continue
            for stamp_dir in os.listdir(full_key):
                stamp_full = os.path.join(full_key, stamp_dir)
                if not os.path.isdir(stamp_full):
                    continue
                try:
                    if os.path.getmtime(stamp_full) < cutoff:
                        continue
                except OSError:
                    continue
                out.append(stamp_full)
    except Exception:
        pass
    out.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    return out


def _prune_frames(report_dir):
    """丢掉报告目录里的截图帧（最后手段）。返回释放的字节数。"""
    frames = os.path.join(report_dir, "frames")
    if not os.path.isdir(frames):
        return 0
    freed = 0
    try:
        for name in sorted(os.listdir(frames)):
            p = os.path.join(frames, name)
            if os.path.isfile(p):
                try:
                    freed += os.path.getsize(p)
                    os.remove(p)
                except OSError:
                    pass
    except Exception:
        pass
    return freed


def export_logs(base_dir=None, days=DEFAULT_DAYS, max_mb=EXPORT_MAX_MB,
               seven_zip=None, out_dir=None):
    """打包导出最近 days 天的日志与报告。

    返回 ExportResult。失败时 ok=False 且带原因，**不抛异常**。
    """
    res = ExportResult()
    try:
        from . import _runtime
        base = os.path.abspath(base_dir or _runtime.launcer_dir())
        out_dir = out_dir or export_dir(base)
        os.makedirs(out_dir, exist_ok=True)

        seven = seven_zip or _find_7z(base)
        if not seven:
            res.message = "没找到 7z.exe，无法打包"
            return res

        logs = _collect_logs(base, days)
        reports = _collect_reports(base, days)
        if not logs and not reports:
            res.message = "最近 %d 天没有日志或报告可导出" % days
            return res

        budget = int(max_mb) * 1024 * 1024
        # ① 裁最老的报告目录
        while reports and _estimate_size(logs, reports) > budget and len(reports) > 1:
            reports.pop()
        # ② 还超就裁最老的日志
        while logs and _estimate_size(logs, reports) > budget and len(logs) > 1:
            logs.pop(0)
        # ③ 还超就砍报告里的截图帧
        for rdir in list(reports):
            if _estimate_size(logs, reports) <= budget:
                break
            _prune_frames(rdir)

        stamp = time.strftime("%Y%m%d-%H%M%S")
        archive = os.path.join(out_dir, "game-launcher-logs-%s.7z" % stamp)

        # 7z 需要一个统一的根目录：先做一份临时暂存
        staging = os.path.join(out_dir, "_staging_%s" % stamp)
        try:
            os.makedirs(staging, exist_ok=True)
            for p in logs:
                try:
                    shutil.copy2(p, os.path.join(staging, os.path.basename(p)))
                except Exception:
                    pass
            if reports:
                shutil.copytree(reports_dir_for(base), os.path.join(staging, "reports"),
                                ignore=shutil.ignore_patterns(
                                    *[os.path.basename(r) for r in
                                      reports[:-1]] if len(reports) > 1 else []),
                                dirs_exist_ok=True)
            cmd = [seven, "a", "-t7z", "-mx=5", archive, os.path.join(staging, "*")]
            proc = subprocess.run(cmd, capture_output=True, timeout=300,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if proc.returncode != 0:
                res.message = "7z 打包失败（rc=%s）" % proc.returncode
                return res
        finally:
            shutil.rmtree(staging, ignore_errors=True)

        res.ok = True
        res.path = archive
        try:
            res.size = os.path.getsize(archive)
        except OSError:
            res.size = 0
        res.files = len(logs) + len(reports)
        res.message = "已导出 %d 个文件（%.1f MB）" % (res.files, res.size / 1048576.0)
        return res
    except Exception as e:
        res.ok = False
        res.message = "导出失败：%s" % (e,)
        return res


def _estimate_size(logs, reports):
    total = 0
    for p in logs:
        try:
            total += os.path.getsize(p)
        except OSError:
            pass
    for rdir in reports:
        total += _dir_size(rdir)
    return total
