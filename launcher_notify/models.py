# -*- coding: utf-8 -*-
"""通知渠道与设置的数据模型（移植自 ok-manager 的 NotificationModels）。

设置存在 config.json 的 notifications 段（本地、不入库，含令牌/密码）：

    {
      "trigger": "always",          # always | problems | failures
      "send_detailed_report": true, # 附带 HTML 运行报告（截图内嵌）
      "notify_start": false,        # 启动时也推送
      "channels": [ { "id": "...", "type": "wecom", "name": "", "enabled": true,
                      "url": "...", "token": "", ... } ]
    }
"""

import uuid

# (key, 中文名)
CHANNEL_TYPES = (
    ("system", "系统通知"),
    ("smtp", "邮件"),
    ("serverchan", "Server酱"),
    ("pushplus", "PushPlus"),
    ("wecom", "企业微信"),
    ("dingtalk", "钉钉"),
    ("feishu", "飞书"),
    ("bark", "Bark"),
    ("discord", "Discord"),
    ("onebot", "OneBot(QQ)"),
    ("custom_webhook", "自定义 Webhook"),
)

CHANNEL_LABELS = dict(CHANNEL_TYPES)
CHANNEL_KEYS = tuple(k for k, _ in CHANNEL_TYPES)

TRIGGERS = (
    ("always", "每次都推"),
    ("problems", "只在有问题"),
    ("failures", "只在失败"),
)
TRIGGER_KEYS = tuple(k for k, _ in TRIGGERS)

DEFAULT_SCHEMA = {
    "url": "",
    "token": "",
    "secret": "",
    "topic": "",
    "smtp_host": "",
    "smtp_port": 465,
    "smtp_user": "",
    "smtp_password": "",
    "smtp_to": "",
    "qq_user_ids": "",
    "qq_group_ids": "",
    "method": "POST",
    "headers": "",
    "template": "",
}


def default_settings():
    """空白通知设置的默认值。"""
    return {
        "trigger": "always",
        "send_detailed_report": True,
        "notify_start": False,
        "channels": [],
    }


def normalize_channel(raw):
    """把任意 dict 规整成完整渠道配置（缺字段补默认）。"""
    raw = raw if isinstance(raw, dict) else {}
    t = str(raw.get("type") or "").strip().lower()
    if t not in CHANNEL_KEYS:
        t = "wecom"
    c = {
        "id": str(raw.get("id") or uuid.uuid4().hex),
        "type": t,
        "name": str(raw.get("name") or ""),
        "enabled": raw.get("enabled", True) is not False,
    }
    for k, dv in DEFAULT_SCHEMA.items():
        v = raw.get(k, dv)
        if isinstance(dv, int):
            try:
                v = int(v)
            except Exception:
                v = dv
        else:
            v = "" if v is None else str(v)
        c[k] = v
    return c


def normalize_settings(raw):
    """把 config.json 里 notifications 段规整成完整设置。"""
    raw = raw if isinstance(raw, dict) else {}
    trig = str(raw.get("trigger") or "always").strip().lower()
    if trig not in TRIGGER_KEYS:
        trig = "always"
    chans = []
    for c in (raw.get("channels") or []):
        if isinstance(c, dict):
            chans.append(normalize_channel(c))
    return {
        "trigger": trig,
        "send_detailed_report": raw.get("send_detailed_report", True) is not False,
        "notify_start": bool(raw.get("notify_start", False)),
        "channels": chans,
    }


def enabled_channels(settings):
    try:
        return [c for c in (settings.get("channels") or []) if c.get("enabled", True) is not False]
    except Exception:
        return []


def display_name(channel):
    """渠道显示名：有自定义名用自定义名，否则用类型中文名。"""
    name = str(channel.get("name") or "").strip()
    if name:
        return name
    return CHANNEL_LABELS.get(str(channel.get("type") or ""), str(channel.get("type") or "未知渠道"))


class NotificationMessage(object):
    """一条通知的多种形态，各渠道取自己能展示的最富的那份。"""

    def __init__(self, title, text, markdown, html, short, outcome="Succeeded", attachments=None):
        self.title = title
        self.text = text
        self.markdown = markdown
        self.html = html
        self.short = short
        self.outcome = outcome
        self.attachments = list(attachments or [])  # [(filename, mime, bytes)]

    @property
    def is_failure(self):
        return self.outcome in ("Failed", "PartialFailed")
