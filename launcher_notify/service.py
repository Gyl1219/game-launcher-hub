# -*- coding: utf-8 -*-
"""运行结束后按设置推送到所有启用的渠道（移植自 ok-manager 的 NotificationService）。

一切失败都只写 logs/notifications.log，绝不抛给调用方（通知是加分项，不能影响启动器）。
"""

import os
import re
import threading
import time

from .composer import (compose_run, compose_start, compose_test, should_notify)
from .models import (display_name, enabled_channels, normalize_channel,
                     normalize_settings)
from .senders import NotificationSender

LOG_NAME = "notifications.log"

_REDACT_RE = re.compile(r"(?:user_id|group_id|token|key|secret)=([^\s:;,]+)", re.IGNORECASE)


def _redact(text):
    return _REDACT_RE.sub(r"\1=***", str(text or ""))


def _log(log_path, ok, name, err=""):
    """把一条发送结果追加到通知日志。失败静默。"""
    if not log_path:
        return
    try:
        d = os.path.dirname(log_path)
        if d:
            os.makedirs(d, exist_ok=True)
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        if ok:
            line = "[%s] [OK] %s：发送成功" % (ts, name)
        else:
            line = "[%s] [WARN] %s：发送失败：%s" % (ts, name, _redact(err))
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def _log_path_for(log_dir):
    return os.path.join(log_dir, LOG_NAME) if log_dir else ""


def send_test(channel, system_notify=None, http=None, log_dir=""):
    """给单个渠道发一条测试通知。返回 None=成功，或错误说明。"""
    try:
        ch = normalize_channel(channel)
        sender = NotificationSender(http=http, system_notify=system_notify)
        sender.send(ch, compose_test(), include_reports=False)
        _log(_log_path_for(log_dir), True, display_name(ch))
        return None
    except Exception as e:
        err = str(e) or type(e).__name__
        _log(_log_path_for(log_dir), False, display_name(channel), err)
        return err


def notify_run(entry, settings, system_notify=None, http=None, log_dir=""):
    """同步推一次运行结果。返回 [(渠道, 成功?, 错误)]；永不抛异常。"""
    results = []
    try:
        s = normalize_settings(settings)
        channels = enabled_channels(s)
        if not channels:
            return results
        entry = entry if isinstance(entry, dict) else {}
        if not should_notify(s, entry):
            return results
        include = bool(s.get("send_detailed_report"))
        message = compose_run(entry, include_report=include)
        sender = NotificationSender(http=http, system_notify=system_notify)
        lp = _log_path_for(log_dir)
        for ch in channels:
            name = display_name(ch)
            try:
                sender.send(ch, message, include_reports=include)
                _log(lp, True, name)
                results.append((name, True, ""))
            except Exception as e:
                err = str(e) or type(e).__name__
                _log(lp, False, name, err)
                results.append((name, False, err))
    except Exception:
        pass
    return results


def notify_run_async(entry, settings, system_notify=None, http=None, log_dir=""):
    """在后台线程推运行结果（不阻塞 UI / 监控回调）。"""
    t = threading.Thread(
        target=notify_run,
        args=(entry, settings, system_notify, http, log_dir),
        daemon=True, name="notify-run")
    t.start()
    return t


def notify_start(display, settings, system_notify=None, http=None, log_dir=""):
    """启动时推送（settings.notify_start 为真才发）。永不抛异常。"""
    results = []
    try:
        s = normalize_settings(settings)
        if not s.get("notify_start"):
            return results
        channels = enabled_channels(s)
        if not channels:
            return results
        message = compose_start(display)
        sender = NotificationSender(http=http, system_notify=system_notify)
        lp = _log_path_for(log_dir)
        for ch in channels:
            name = display_name(ch)
            try:
                sender.send(ch, message, include_reports=False)
                _log(lp, True, name)
                results.append((name, True, ""))
            except Exception as e:
                err = str(e) or type(e).__name__
                _log(lp, False, name, err)
                results.append((name, False, err))
    except Exception:
        pass
    return results


def notify_start_async(display, settings, system_notify=None, http=None, log_dir=""):
    t = threading.Thread(
        target=notify_start,
        args=(display, settings, system_notify, http, log_dir),
        daemon=True, name="notify-start")
    t.start()
    return t
