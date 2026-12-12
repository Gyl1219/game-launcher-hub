# -*- coding: utf-8 -*-
"""报告体系的目录约定。

    <launcher>/logs/reports/<key>/<时间戳>/report.html
    <launcher>/logs/reports/<key>/<时间戳>/frames/*.jpg
    <launcher>/logs/reports/history.json          # 历史索引
    <launcher>/logs/exports/*.7z                 # 导出的日志+报告包

沿用本项目已有的 logs/ 命名（安装日志 logs/install-<key>.log、版本缓存
logs/versions-<key>.json 都在同一层），不另起一套。
"""

import os
import shutil
import time

#: 报告根目录（与 launcher.py 的 logs 同级）
REPORTS_DIR = os.path.join("logs", "reports")

#: 导出包目录
EXPORT_DIR = os.path.join("logs", "exports")

#: 历史保留天数（与 ok-manager 的 7 天一致）
RETENTION_DAYS = 7

#: 单次导出包的大小上限（MB）——与 ok-manager 一致
EXPORT_MAX_MB = 20


def _base_dir(base_dir=None):
    """报告根的绝对路径。base_dir 缺省用环境变量注入（由 launcher.py 传入）。"""
    if base_dir:
        return os.path.abspath(base_dir)
    from . import _runtime
    return os.path.abspath(_runtime.launcer_dir())


def reports_dir_for(base_dir=None):
    """所有报告的根目录绝对路径。"""
    return os.path.join(_base_dir(base_dir), REPORTS_DIR)


def report_dir_for(key, base_dir=None, stamp=None):
    """某个助手某次运行的报告目录绝对路径（尚未创建）。

    key 做文件名清洗，避免路径穿越；时间戳缺省用当前时间。
    """
    safe = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in (key or "unknown"))
    safe = safe.strip("._") or "unknown"
    if stamp is None:
        stamp = time.strftime("%Y%m%d-%H%M%S")
    return os.path.join(reports_dir_for(base_dir), safe, str(stamp))


def history_path(base_dir=None):
    return os.path.join(reports_dir_for(base_dir), "history.json")


def export_dir(base_dir=None):
    return os.path.join(_base_dir(base_dir), EXPORT_DIR)


def prune_old_reports(base_dir=None, retention_days=RETENTION_DAYS):
    """删掉超过保留期的报告目录，返回删除的目录数。"""
    root = reports_dir_for(base_dir)
    if not os.path.isdir(root):
        return 0
    cutoff = time.time() - retention_days * 86400
    removed = 0
    for key_dir in os.listdir(root):
        full = os.path.join(root, key_dir)
        if not os.path.isdir(full):
            continue
        for stamp_dir in os.listdir(full):
            stamp_full = os.path.join(full, stamp_dir)
            if not os.path.isdir(stamp_full):
                continue
            try:
                if os.path.getmtime(stamp_full) < cutoff:
                    shutil.rmtree(stamp_full, ignore_errors=True)
                    removed += 1
            except OSError:
                pass
    return removed
