# -*- coding: utf-8 -*-
"""运行历史索引。

对应 ok-manager 的 RunHistoryStoreService：把每次运行记进 history.json，
只保留最近 N 天，并顺带发现历史上遗留、还没进索引的 report.html 目录。
"""

import json
import os
import time

from .paths import history_path, reports_dir_for, RETENTION_DAYS


def load_history(base_dir=None):
    """读历史索引，返回 {key: [entry, ...]}（坏文件当空）。"""
    path = history_path(base_dir)
    try:
        if not os.path.isfile(path):
            return {}
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("runs"), list):
            out = {}
            for item in data["runs"]:
                if isinstance(item, dict):
                    k = str(item.get("key") or "")
                    out.setdefault(k, []).append(item)
            return out
    except Exception:
        pass
    return {}


def save_history(history, base_dir=None):
    """写历史索引。失败静默（历史只是辅助数据）。"""
    path = history_path(base_dir)
    runs = []
    try:
        for key in sorted(history.keys()):
            for item in history.get(key) or []:
                runs.append(item)
        runs.sort(key=lambda r: r.get("ended_at") or 0, reverse=True)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"runs": runs}, f, ensure_ascii=False, indent=2)
        return True
    except Exception:
        return False


def record_run(entry, base_dir=None, history=None):
    """把一次运行记进历史。entry 至少要有 key / outcome / ended_at。"""
    try:
        if history is None:
            history = load_history(base_dir)
        key = str(entry.get("key") or "unknown")
        history.setdefault(key, []).append(entry)
        save_history(history, base_dir)
        return True
    except Exception:
        return False


def prune_history(base_dir=None, retention_days=RETENTION_DAYS, history=None):
    """丢掉超过保留期的历史条目，返回删除条数。"""
    try:
        if history is None:
            history = load_history(base_dir)
        cutoff = time.time() - retention_days * 86400
        removed = 0
        for key in list(history.keys()):
            keep = []
            for item in history.get(key) or []:
                ended = float(item.get("ended_at") or 0)
                if ended and ended < cutoff:
                    removed += 1
                    continue
                keep.append(item)
            if keep:
                history[key] = keep
            else:
                history.pop(key, None)
        if removed:
            save_history(history, base_dir)
        return removed
    except Exception:
        return 0


def discover_legacy_reports(base_dir=None, history=None, retention_days=RETENTION_DAYS):
    """找出历史索引里没有、但磁盘上存在的报告目录，补进索引。

    对应 ok-manager 的「发现旧版遗留的 report.html 目录」——用户升级前后
    的报告分散在各处，索引丢了可以从磁盘找回。
    """
    added = []
    try:
        if history is None:
            history = load_history(base_dir)
        known = set()
        for key in history.keys():
            for item in history.get(key) or []:
                if item.get("report_dir"):
                    known.add(os.path.normcase(os.path.abspath(item["report_dir"])))
        root = reports_dir_for(base_dir)
        if not os.path.isdir(root):
            return added
        cutoff = time.time() - retention_days * 86400
        for key_dir in os.listdir(root):
            full_key = os.path.join(root, key_dir)
            if not os.path.isdir(full_key):
                continue
            for stamp_dir in os.listdir(full_key):
                stamp_full = os.path.join(full_key, stamp_dir)
                if not os.path.isdir(stamp_full):
                    continue
                if not os.path.isfile(os.path.join(stamp_full, "report.html")):
                    continue
                norm = os.path.normcase(os.path.abspath(stamp_full))
                if norm in known:
                    continue
                try:
                    if os.path.getmtime(stamp_full) < cutoff:
                        continue
                except OSError:
                    continue
                entry = {
                    "key": key_dir,
                    "outcome": "unknown",
                    "ended_at": os.path.getmtime(stamp_full),
                    "report_dir": stamp_full,
                    "discovered": True,
                }
                history.setdefault(key_dir, []).append(entry)
                known.add(norm)
                added.append(entry)
        if added:
            save_history(history, base_dir)
        return added
    except Exception:
        return added


def latest_run(key, base_dir=None, history=None):
    """某助手最近一次运行记录（没有返回 None）。"""
    try:
        if history is None:
            history = load_history(base_dir)
        items = history.get(key) or []
        if not items:
            return None
        return sorted(items, key=lambda r: r.get("ended_at") or 0)[-1]
    except Exception:
        return None
