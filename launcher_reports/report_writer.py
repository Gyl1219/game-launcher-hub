# -*- coding: utf-8 -*-
"""自包含 HTML 运行报告。

对应 ok-manager 的 RunReportWriter：把一次运行渲染成一个单页 HTML，
截图放在同目录的 frames/ 里由页面链接。

页面内嵌 CSS，不依赖任何外部资源——用户可以直接双击打开，也能整包发给别人。
"""

import html
import os
import time

# 结果文案与配色（与 ok-manager 一致的语义）
_OUTCOMES = {
    "ok": ("正常结束", "#8dffb0"),
    "failed": ("失败", "#ffb4a0"),
    "stuck": ("疑似卡死", "#ffd479"),
    "killed": ("被关闭", "#c9ccd4"),
    "running": ("仍在运行", "#8ab4f8"),
}


class RunReport(object):
    """一次运行的报告数据。"""

    def __init__(self, key="", display="", outcome="running", detail="",
                 duration=0.0, started_at=0.0, ended_at=0.0, exit_code=None,
                 frames=None, errors=None, log_tail=""):
        self.key = key
        self.display = display
        self.outcome = outcome
        self.detail = detail
        self.duration = float(duration or 0.0)
        self.started_at = started_at
        self.ended_at = ended_at
        self.exit_code = exit_code
        self.frames = list(frames or [])      # [(seq, kind, filename, change)]
        self.errors = list(errors or [])
        self.log_tail = log_tail


def _fmt_duration(sec):
    sec = max(0.0, float(sec or 0))
    if sec < 60:
        return "%.0f 秒" % sec
    if sec < 3600:
        return "%d 分 %d 秒" % (int(sec // 60), int(sec % 60))
    return "%d 小时 %d 分" % (int(sec // 3600), int((sec % 3600) // 60))


def _fmt_time(ts):
    if not ts:
        return "—"
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))
    except Exception:
        return "—"


def _esc(text):
    try:
        return html.escape(str(text or ""))
    except Exception:
        return ""


_CSS = """
:root{color-scheme:dark}
*{box-sizing:border-box}
body{margin:0;padding:24px;background:#1e1e26;color:#e6e8ee;
 font-family:"Segoe UI","Microsoft YaHei",system-ui,sans-serif;font-size:14px;line-height:1.6}
h1{margin:0 0 4px;font-size:20px;font-weight:700}
h2{margin:28px 0 10px;font-size:15px;font-weight:600;color:#c9ccd4}
.sub{color:#8a8d96;font-size:13px;margin-bottom:18px}
.card{background:rgba(255,255,255,0.045);border:1px solid rgba(255,255,255,0.09);
 border-radius:12px;padding:16px 18px;margin-bottom:16px}
.badge{display:inline-block;padding:3px 12px;border-radius:9px;font-size:12px;
 font-weight:600;border:1px solid transparent}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px}
.kv{font-size:12px;color:#8a8d96}
.kv b{display:block;font-size:16px;color:#e6e8ee;font-weight:600;margin-top:2px}
pre{background:rgba(0,0,0,0.32);border-radius:8px;padding:12px 14px;overflow:auto;
 max-height:320px;font-size:12px;color:#cfd3db;font-family:Consolas,monospace;
 white-space:pre-wrap;word-break:break-all;margin:0}
ol.errors li{color:#ffb4a0;margin-bottom:4px}
.frames{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:12px}
.frames figure{margin:0;background:rgba(0,0,0,0.28);border-radius:8px;padding:8px}
.frames img{width:100%;border-radius:6px;display:block}
.frames figcaption{font-size:11px;color:#8a8d96;margin-top:6px}
footer{margin-top:28px;color:#6b6e78;font-size:12px;border-top:1px solid rgba(255,255,255,0.08);padding-top:12px}
"""


def render_html(report, frames_dir_name="frames"):
    """把 RunReport 渲染成完整 HTML 字符串。"""
    label, color = _OUTCOMES.get(report.outcome, ("未知", "#c9ccd4"))
    parts = []
    parts.append("<!DOCTYPE html>")
    parts.append('<html lang="zh-CN"><head><meta charset="utf-8">')
    parts.append('<meta name="viewport" content="width=device-width,initial-scale=1">')
    parts.append("<title>%s 运行报告</title>" % _esc(report.display or report.key))
    parts.append("<style>%s</style></head><body>" % _CSS)

    parts.append("<h1>%s</h1>" % _esc(report.display or report.key))
    parts.append('<div class="sub">%s · 开始 %s</div>' % (
        _esc(report.key), _esc(_fmt_time(report.started_at))))

    parts.append('<div class="card"><div class="grid">')
    parts.append('<div class="kv">结果<b><span class="badge" style="color:%s;'
                 'background:%s22;border-color:%s55">%s</span></b></div>' % (
                     color, color, color, _esc(label)))
    parts.append('<div class="kv">持续时间<b>%s</b></div>' % _esc(_fmt_duration(report.duration)))
    parts.append('<div class="kv">退出码<b>%s</b></div>' % _esc(
        report.exit_code if report.exit_code is not None else "—"))
    parts.append('<div class="kv">截图<b>%d 张</b></div>' % len(report.frames))
    parts.append("</div>")
    if report.detail:
        parts.append('<div style="margin-top:12px;color:#cfd3db">%s</div>' % _esc(report.detail))
    parts.append("</div>")

    if report.errors:
        parts.append("<h2>错误</h2><div class='card'><ol class='errors'>")
        for line in report.errors[:20]:
            parts.append("<li>%s</li>" % _esc(line))
        parts.append("</ol></div>")

    if report.log_tail:
        parts.append("<h2>日志尾部</h2><div class='card'><pre>%s</pre></div>" %
                     _esc(report.log_tail))

    if report.frames:
        parts.append("<h2>截图</h2><div class='frames'>")
        for seq, kind, filename, change in report.frames:
            ch = "—" if change is None or change < 0 else ("%.2f%%" % (change * 100))
            parts.append(
                '<figure><a href="%s/%s"><img src="%s/%s" loading="lazy" alt=""></a>'
                '<figcaption>#%d %s · 变化 %s</figcaption></figure>' % (
                    frames_dir_name, _esc(filename), frames_dir_name, _esc(filename),
                    seq, "助手窗口" if kind == "app" else "游戏窗口", _esc(ch)))
        parts.append("</div>")

    parts.append("<footer>由游戏助手启动器生成 · %s</footer>" % _esc(_fmt_time(time.time())))
    parts.append("</body></html>")
    return "\n".join(parts)


def write_report(report, report_dir, frames_dir_name="frames"):
    """把报告写进 report_dir，返回 HTML 文件路径（失败返回 ""）。"""
    try:
        os.makedirs(report_dir, exist_ok=True)
        path = os.path.join(report_dir, "report.html")
        html_text = render_html(report, frames_dir_name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(html_text)
        return path
    except Exception:
        return ""
