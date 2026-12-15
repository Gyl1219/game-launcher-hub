# -*- coding: utf-8 -*-
"""把一次运行结束变成一条通知（移植自 ok-manager 的 NotificationComposer）。

本项目是一次运行对应一个助手（不是队列），所以条目字段简化为运行记录本身：
    display / key / outcome(ok|failed|stuck|killed) / detail / duration /
    started_at(epoch) / ended_at(epoch) / exit_code / errors(list) / report_dir
"""

import base64
import html as _html
import os
import re
import time
from datetime import datetime

from .models import NotificationMessage, normalize_settings

DEFAULT_REPORT_BUDGET = 8 * 1024 * 1024  # 单份内嵌报告上限（低于 Discord 单文件 9MB 限制）

OUTCOME_TEXT = {
    "ok": "成功",
    "failed": "失败",
    "stuck": "卡死",
    "killed": "已关闭",
}
OUTCOME_KEY = {
    "ok": "Succeeded",
    "failed": "Failed",
    "stuck": "Failed",
    "killed": "Cancelled",
}
_STATUS_ICON = {"ok": "✅", "failed": "❌", "stuck": "❌", "killed": "⏹️"}
_OUTCOME_COLOR = {"ok": "#16a34a", "failed": "#dc2626", "stuck": "#dc2626", "killed": "#d97706"}

_FRAME_RE = re.compile(r'(<img\b[^>]*?)src="frames/([^"]+)"', re.IGNORECASE)


def _esc(s):
    return _html.escape(str(s or ""), quote=True)


def _md_escape(s):
    # 企业微信/钉钉里反斜杠转义会原样显示，只中和加粗标记
    return str(s or "").replace("**", "*\u200b*")


def shorten(s, max_len):
    s = str(s or "").strip()
    return s if len(s) <= max_len else s[:max_len] + "…"


def format_duration(seconds):
    """123.4 秒 → '2分3秒' / '1时2分3秒' / '5秒'。"""
    try:
        d = float(seconds or 0)
    except Exception:
        d = 0.0
    if d < 0:
        d = 0.0
    total = int(d)
    if total >= 3600:
        h, rem = divmod(total, 3600)
        m, s = divmod(rem, 60)
        return "%d时%d分%d秒" % (h, m, s)
    if total >= 60:
        m, s = divmod(total, 60)
        return "%d分%d秒" % (m, s)
    return "%d秒" % total


def _safe_filename(name):
    cleaned = re.sub(r'[\\/:*?"<>|\s]+', "_", str(name or "report"))
    return cleaned[:80] or "report"


def _fmt_epoch(ts, fmt="%Y-%m-%d %H:%M"):
    try:
        return datetime.fromtimestamp(float(ts)).strftime(fmt)
    except Exception:
        return datetime.now().strftime(fmt)


def outcome_text(outcome):
    return OUTCOME_TEXT.get(str(outcome or ""), "已结束")


def outcome_key(outcome):
    return OUTCOME_KEY.get(str(outcome or ""), "Failed")


def should_notify(settings, entry):
    """按触发时机决定要不要推送这次运行。"""
    s = normalize_settings(settings)
    trig = s["trigger"]
    outcome = str((entry or {}).get("outcome") or "")
    failed = outcome in ("failed", "stuck")
    if trig == "failures":
        return failed
    if trig == "problems":
        return failed or bool((entry or {}).get("errors"))
    return True


def inline_report(report_path, budget_bytes=DEFAULT_REPORT_BUDGET):
    """读 report.html 并把 frames/*.jpg 换成 data URI，超预算的图丢掉只留 alt。

    这样发到手机/聊天里也能看到截图（对方拿不到本机 frames/ 目录）。
    """
    with open(report_path, "r", encoding="utf-8") as f:
        html_text = f.read()
    base_dir = os.path.dirname(report_path)
    used = len(html_text.encode("utf-8"))

    def repl(m):
        nonlocal used
        pre, file = m.group(1), m.group(2)
        path = os.path.join(base_dir, "frames", os.path.basename(file))
        try:
            if not os.path.isfile(path):
                return pre + 'src="data:,"'
            size = os.path.getsize(path)
            encoded = (size + 2) // 3 * 4 + 32
            if used + encoded > budget_bytes:
                return pre + 'src="data:,"'
            used += encoded
            mime = "image/png" if path.lower().endswith(".png") else "image/jpeg"
            with open(path, "rb") as fh:
                b64 = base64.b64encode(fh.read()).decode("ascii")
            return pre + 'src="data:%s;base64,%s"' % (mime, b64)
        except Exception:
            return pre + 'src="data:,"'

    return _FRAME_RE.sub(repl, html_text)


def compose_run(entry, include_report=True, report_budget=DEFAULT_REPORT_BUDGET):
    """把一次运行记录变成通知消息。"""
    entry = entry if isinstance(entry, dict) else {}
    display = str(entry.get("display") or entry.get("key") or "助手")
    outcome = str(entry.get("outcome") or "ok")
    otext = outcome_text(outcome)
    key = outcome_key(outcome)
    detail = str(entry.get("detail") or "").strip()
    errors = [str(e) for e in (entry.get("errors") or []) if str(e).strip()]

    started = entry.get("started_at") or time.time()
    ended = entry.get("ended_at") or started
    try:
        dur = float(entry.get("duration") or max(0.0, float(ended) - float(started)))
    except Exception:
        dur = 0.0
    dur_text = format_duration(dur)
    period = "%s – %s (%s)" % (_fmt_epoch(started), _fmt_epoch(ended, "%H:%M"), dur_text)

    title = "游戏助手启动器: %s · %s" % (display, otext)
    icon = _STATUS_ICON.get(outcome, "⏹️")

    text_lines = [title, period]
    if detail:
        text_lines.append(detail)
    for e in errors[:8]:
        text_lines.append("  " + shorten(e, 300))
    text = "\n".join(text_lines)

    md_lines = ["**%s**" % _md_escape(title), ""]
    md_lines.append(_md_escape(period))
    if detail:
        md_lines.append("")
        md_lines.append(_md_escape(detail))
    for e in errors[:8]:
        md_lines.append("- " + _md_escape(shorten(e, 300)))
    markdown = "\n".join(md_lines)

    color = _OUTCOME_COLOR.get(outcome, "#dc2626")
    err_html = ""
    if errors:
        err_html = '<pre style="white-space:pre-wrap;font-size:12px;color:#dc2626;margin:8px 0 0">%s</pre>' % _esc(
            shorten("\n".join(errors[:8]), 800))
    html_body = (
        '<!doctype html><html><head><meta charset="utf-8"><title>%s</title></head>'
        '<body style="margin:0;padding:16px;background:#f5f5f5;font-family:\'Segoe UI\',\'Microsoft YaHei\',sans-serif;color:#1f2937">'
        '<div style="max-width:720px;margin:0 auto;background:#fff;border-radius:8px;padding:20px;border:1px solid #e5e7eb">'
        '<p style="margin:0;color:#6b7280;font-size:12px">游戏助手启动器</p>'
        '<h2 style="margin:4px 0 8px">%s</h2>'
        '<p style="margin:0 0 4px"><span style="display:inline-block;padding:2px 10px;border-radius:10px;color:#fff;background:%s">%s</span> %s</p>'
        '<p style="margin:0 0 12px;color:#6b7280;font-size:13px">%s</p>%s'
        '</div></body></html>'
    ) % (_esc(title), _esc(title), color, _esc(otext), _esc(detail), _esc(period), err_html)

    short = "%s · %s" % (display, otext)
    if detail:
        short = short + "\n" + shorten(detail, 120)

    attachments = []
    if include_report:
        report_dir = str(entry.get("report_dir") or "")
        report_path = os.path.join(report_dir, "report.html") if report_dir else ""
        if report_path and os.path.isfile(report_path):
            try:
                inlined = inline_report(report_path, report_budget)
                name = "%s-%s.html" % (
                    _safe_filename(display), _fmt_epoch(started, "%Y%m%d-%H%M%S"))
                attachments.append((name, "text/html", inlined.encode("utf-8")))
            except Exception:
                pass

    return NotificationMessage(
        title=title, text=text, markdown=markdown, html=html_body,
        short=short, outcome=key, attachments=attachments,
    )


def compose_start(display, started_at=None):
    """「助手已启动」的短消息。"""
    display = str(display or "助手")
    ts = started_at or time.time()
    when = _fmt_epoch(ts, "%Y-%m-%d %H:%M:%S")
    title = "游戏助手启动器: %s · 已启动" % display
    text = "%s 已启动\n%s" % (display, when)
    markdown = "**%s**\n\n%s" % (_md_escape(text), when)
    html_body = (
        '<!doctype html><html><head><meta charset="utf-8"><title>%s</title></head>'
        '<body style="font-family:\'Segoe UI\',\'Microsoft YaHei\',sans-serif"><h2>%s</h2><p>%s<br>%s</p></body></html>'
    ) % (_esc(title), _esc(title), _esc(display), _esc(when))
    return NotificationMessage(
        title=title, text=text, markdown=markdown, html=html_body,
        short=text, outcome="Started",
    )


def compose_test():
    """测试通知（手动在设置里点「测试」时发）。"""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    title = "游戏助手启动器 · 测试通知"
    body = "这是一条测试通知，收到说明通知配置可用。\n%s" % now
    html_body = (
        '<!doctype html><html><head><meta charset="utf-8"><title>%s</title></head>'
        '<body style="font-family:\'Segoe UI\',\'Microsoft YaHei\',sans-serif"><h2>%s</h2><p>%s</p></body></html>'
    ) % (_esc(title), _esc(title), _esc(body))
    return NotificationMessage(
        title=title, text=body, markdown=body, html=html_body,
        short="这是一条测试通知。\n%s" % now, outcome="Test",
    )
