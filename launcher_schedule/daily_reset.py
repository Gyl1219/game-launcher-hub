# -*- coding: utf-8 -*-
"""游戏日划分（移植自 ok-manager 的 DailyResetSchedule）。

不少游戏的「今天」不是 0 点刷新（默认 05:00）。把时间戳按可配的重置小时
切成「逻辑日期」，运行历史/统计的「今天」按它分组。
"""

from __future__ import annotations

from datetime import datetime, timedelta

DEFAULT_RESET_HOUR = 5

_WEEKDAY_CN = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def normalize_reset_hour(hour):
    try:
        return max(0, min(23, int(hour)))
    except Exception:
        return DEFAULT_RESET_HOUR


def _as_local_naive(timestamp):
    """datetime / 时间戳 → 本地 naive datetime。"""
    if isinstance(timestamp, (int, float)):
        return datetime.fromtimestamp(timestamp)
    if isinstance(timestamp, datetime):
        if timestamp.tzinfo is not None:
            return timestamp.astimezone().replace(tzinfo=None)
        return timestamp
    return timestamp


def logical_date(timestamp, reset_hour=DEFAULT_RESET_HOUR):
    """timestamp（datetime 或 epoch 秒）→ 逻辑日期（date）。"""
    ts = _as_local_naive(timestamp)
    hour = normalize_reset_hour(reset_hour)
    return (ts - timedelta(hours=hour)).date()


def format_reset_hour(reset_hour):
    return "%02d:00" % normalize_reset_hour(reset_hour)


def format_day_header(logical_day, current_logical_day):
    """「今天 · 2026-12-15 (周二)」这种日期分组标题。"""
    dow = _WEEKDAY_CN[logical_day.weekday()]
    date_part = "%s (%s)" % (logical_day.strftime("%Y-%m-%d"), dow)
    if logical_day == current_logical_day:
        return "今天 · " + date_part
    try:
        if logical_day == current_logical_day - timedelta(days=1):
            return "昨天 · " + date_part
    except Exception:
        pass
    return date_part
