# -*- coding: utf-8 -*-
"""运行报告体系：窗口截图、卡死判定、HTML 报告、历史与导出。

从 ok-manager（ok-oldking/ok-manager）移植的能力，用 PySide6 重写：

    frame_recorder  窗口截图 + 灰度指纹（对应 RunFrameRecorder）
    monitor         卡死/失败判定（对应 RunMonitor）
    report_writer   自包含 HTML 报告（对应 RunReportWriter）
    history         历史读写与过期清理（对应 RunHistoryStoreService）
    exporter        日志+报告打包导出（对应 LogExportService）

设计约定（与 ok-manager 不同的地方，都是本项目架构逼出来的）：
    · 本项目用 pythonw.exe 启动助手，**拿不到 stdout/stderr**（父进程无控制台）。
      ok-manager 用「程序长时间无输出」判卡死，这里改成盯**助手自己的日志文件**
      是否还在增长——等价且更贴近实际（ok-script 助手会往 logs/<key>.log 写日志）。
    · 截图走「窗口指纹」，画面长时间不变才算疑似卡死。
    · 一切失败都静默：报告是加分项，绝不能把启动器本身搞崩。
"""

from ._runtime import set_launcher_dir, launcer_dir
from .paths import (
    REPORTS_DIR,
    EXPORT_DIR,
    RETENTION_DAYS,
    reports_dir_for,
    report_dir_for,
    history_path,
    export_dir,
    prune_old_reports,
)
from .frame_recorder import FrameRecorder, WindowFingerprint, find_window_handle
from .monitor import (
    RunMonitor,
    RunSignal,
    OUTCOME_OK,
    OUTCOME_FAILED,
    OUTCOME_STUCK,
    OUTCOME_KILLED,
    OUTCOME_RUNNING,
)
from .report_writer import write_report, RunReport
from .history import (
    load_history,
    save_history,
    record_run,
    prune_history,
    discover_legacy_reports,
    latest_run,
)
from .exporter import export_logs, ExportResult

__all__ = [
    "set_launcher_dir",
    "launcer_dir",
    "REPORTS_DIR",
    "EXPORT_DIR",
    "RETENTION_DAYS",
    "reports_dir_for",
    "report_dir_for",
    "history_path",
    "export_dir",
    "prune_old_reports",
    "FrameRecorder",
    "WindowFingerprint",
    "find_window_handle",
    "RunMonitor",
    "RunSignal",
    "OUTCOME_OK",
    "OUTCOME_FAILED",
    "OUTCOME_STUCK",
    "OUTCOME_KILLED",
    "OUTCOME_RUNNING",
    "write_report",
    "RunReport",
    "load_history",
    "save_history",
    "record_run",
    "prune_history",
    "discover_legacy_reports",
    "latest_run",
    "export_logs",
    "ExportResult",
]
