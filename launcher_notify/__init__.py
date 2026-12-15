# -*- coding: utf-8 -*-
"""消息通知（第 6 批，从 ok-manager 移植，PySide6 项目用 stdlib 重写）。

对应 ok-manager 的：
    NotificationModels / NotificationComposer / NotificationSender / NotificationService
    （连同 #80 的 OneBot 端点校验与接收者脱敏）

渠道：系统通知、邮件、Server酱、PushPlus、企业微信、钉钉、飞书、Bark、Discord、
OneBot(QQ)、自定义 Webhook。

设置存在 config.json 的 notifications 段；发送失败只写 logs/notifications.log。
"""

from .models import (
    CHANNEL_TYPES,
    CHANNEL_LABELS,
    CHANNEL_KEYS,
    TRIGGERS,
    TRIGGER_KEYS,
    default_settings,
    normalize_channel,
    normalize_settings,
    enabled_channels,
    display_name,
    NotificationMessage,
)
from .composer import (
    DEFAULT_REPORT_BUDGET,
    OUTCOME_TEXT,
    OUTCOME_KEY,
    should_notify,
    outcome_text,
    outcome_key,
    format_duration,
    inline_report,
    compose_run,
    compose_start,
    compose_test,
)
from .senders import (
    HttpClient,
    NotificationSender,
    split_addresses,
    serverchan_url,
    dingtalk_signed_url,
    feishu_sign,
    onebot_send_url,
    render_template,
    body_failure,
    clip,
    clip_utf8,
)
from .service import (
    LOG_NAME,
    send_test,
    notify_run,
    notify_run_async,
    notify_start,
    notify_start_async,
)

__all__ = [
    "CHANNEL_TYPES", "CHANNEL_LABELS", "CHANNEL_KEYS", "TRIGGERS", "TRIGGER_KEYS",
    "default_settings", "normalize_channel", "normalize_settings",
    "enabled_channels", "display_name", "NotificationMessage",
    "DEFAULT_REPORT_BUDGET", "OUTCOME_TEXT", "OUTCOME_KEY",
    "should_notify", "outcome_text", "outcome_key", "format_duration",
    "inline_report", "compose_run", "compose_start", "compose_test",
    "HttpClient", "NotificationSender", "split_addresses", "serverchan_url",
    "dingtalk_signed_url", "feishu_sign", "onebot_send_url",
    "render_template", "body_failure", "clip", "clip_utf8",
    "LOG_NAME", "send_test", "notify_run", "notify_run_async",
    "notify_start", "notify_start_async",
]
