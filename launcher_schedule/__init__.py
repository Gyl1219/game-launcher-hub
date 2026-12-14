# -*- coding: utf-8 -*-
"""定时运行与电源管理（从 ok-manager 移植，第 2 批）。

对应 ok-manager 的 5 个组件：
    planner       ScheduledRunPlanner  周计划纯规则（下次运行 / 漏跑补跑 / 唤醒触发器）
    daily_reset   DailyResetSchedule   按可配重置点划分「游戏日」
    win32         WakeTimerPolicy      「允许唤醒计时器」读写
                  WakeTaskService      Windows 计划任务（--wake）提前拉起启动器
                  KeepAwake            SetThreadExecutionState 运行/运行前防休眠

和 launcher_reports 一样独立成包，不 import launcher.py（避免循环 import）。
"""

from .planner import (
    CATCH_UP_WINDOW,
    WAKE_LEAD_MINUTE_OPTIONS,
    DAY_NAMES,
    normalize_days,
    day_names_for,
    parse_time_of_day,
    occurrences,
    next_run,
    find_due_slots,
    build_wake_triggers,
    is_awaiting_run,
    format_slot,
    parse_slot,
    mark_due_as_fired,
    default_schedule,
)
from .daily_reset import (
    DEFAULT_RESET_HOUR,
    normalize_reset_hour,
    logical_date,
    format_reset_hour,
    format_day_header,
)
from .win32 import (
    KeepAwake,
    WakeTimerPolicy,
    WakeTaskService,
    sync_wake_task,
    build_task_xml,
)

__all__ = [
    "CATCH_UP_WINDOW",
    "WAKE_LEAD_MINUTE_OPTIONS",
    "DAY_NAMES",
    "normalize_days",
    "day_names_for",
    "parse_time_of_day",
    "occurrences",
    "next_run",
    "find_due_slots",
    "build_wake_triggers",
    "is_awaiting_run",
    "format_slot",
    "parse_slot",
    "mark_due_as_fired",
    "default_schedule",
    "DEFAULT_RESET_HOUR",
    "normalize_reset_hour",
    "logical_date",
    "format_reset_hour",
    "format_day_header",
    "KeepAwake",
    "WakeTimerPolicy",
    "WakeTaskService",
    "sync_wake_task",
    "build_task_xml",
]
