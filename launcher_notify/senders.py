# -*- coding: utf-8 -*-
"""逐个渠道发送通知（移植自 ok-manager 的 NotificationSender）。

每个 send 函数失败抛异常（带可读说明），由上层记录日志。
HTTP 走标准库 urllib，不引入第三方依赖；测试可注入 HttpClient 替身。
"""

import base64
import hashlib
import hmac
import json
import re
import smtplib
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from email.message import EmailMessage
from email.utils import formatdate

DEFAULT_WEBHOOK_TEMPLATE = '{"title": "{title}", "content": "{content}"}'
DEFAULT_BARK_SERVER = "https://api.day.app"

_WECOM_MAX_BYTES = 4000
_DISCORD_EMBED_MAX = 4000
_ONEBOT_MAX_CHARS = 3000
_DISCORD_MAX_FILES = 10
_DISCORD_MAX_UPLOAD_BYTES = 9 * 1024 * 1024
_BARK_MAX_CHARS = 2000


# ===== 纯辅助函数（单测直接覆盖）=====
def split_addresses(value):
    """按逗号/分号/空格切地址（含全角逗号分号）。"""
    text = str(value or "")
    for sep in ("，", "；", ";", ","):
        text = text.replace(sep, " ")
    return [x for x in text.split() if x]


def serverchan_url(send_key):
    key = str(send_key or "").strip()
    if not key:
        raise ValueError("没有填 SendKey")
    if key.startswith("sctp"):
        m = re.match(r"^sctp(\d+)t", key)
        if not m:
            raise ValueError("Server酱³ SendKey 格式不对（应为 sctp<uid>t...）")
        return "https://%s.push.ft07.com/send/%s.send" % (m.group(1), key)
    return "https://sctapi.ftqq.com/%s.send" % key


def dingtalk_signed_url(url, secret, timestamp_ms):
    url = str(url or "").strip()
    secret = str(secret or "").strip()
    if not secret:
        return url
    msg = ("%s\n%s" % (timestamp_ms, secret)).encode("utf-8")
    sign = base64.b64encode(hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).digest()).decode("ascii")
    sep = "&" if "?" in url else "?"
    return "%s%stimestamp=%s&sign=%s" % (url, sep, timestamp_ms, urllib.parse.quote(sign, safe=""))


def feishu_sign(secret, timestamp_seconds):
    key = ("%s\n%s" % (timestamp_seconds, str(secret or "").strip())).encode("utf-8")
    return base64.b64encode(hmac.new(key, b"", hashlib.sha256).digest()).decode("ascii")


def onebot_send_url(address):
    """OneBot v11 HTTP API 地址 → send_msg 端点。只接受 http/https，不带账号密码/锚点。"""
    raw = str(address or "").strip()
    try:
        parts = urllib.parse.urlsplit(raw)
    except Exception:
        parts = None
    if (parts is None or parts.scheme not in ("http", "https") or not parts.hostname
            or parts.username or parts.password or parts.fragment):
        raise ValueError("OneBot 地址格式不对，应类似 http://127.0.0.1:3000（只填 http/https，不含账号密码）")
    path = parts.path.rstrip("/")
    if not path.lower().endswith("/send_msg"):
        path += "/send_msg"
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, parts.query, ""))


def render_template(template, message, now=None):
    """把 {title} {content} {markdown} {html} {short} {outcome} {datetime} {date} {time} 填进模板。

    返回 (body, is_json)。模板本身是 JSON 时在字符串节点内替换（值不二次转义）；
    不是 JSON 时按文本填，并尽量把填完的结果当 JSON 校验。
    """
    tpl = template if str(template or "").strip() else DEFAULT_WEBHOOK_TEMPLATE
    now = now or time.localtime()
    try:
        when = time.strftime("%Y-%m-%d %H:%M:%S", now)
        day = time.strftime("%Y-%m-%d", now)
        clock = time.strftime("%H:%M:%S", now)
    except Exception:
        when = day = clock = ""
    vars_ = {
        "title": message.title,
        "content": message.text,
        "markdown": message.markdown,
        "html": message.html,
        "short": message.short,
        "outcome": message.outcome,
        "datetime": when,
        "date": day,
        "time": clock,
    }

    def fill(s, encode=lambda v: v):
        for k, v in vars_.items():
            s = s.replace("{" + k + "}", encode(v))
        return s

    try:
        node = json.loads(tpl)
    except Exception:
        node = None
    if node is not None:
        node = _fill_json(node, fill)
        return json.dumps(node, ensure_ascii=False), True

    def json_str(v):
        return json.dumps(v, ensure_ascii=False)[1:-1]

    escaped = fill(tpl, json_str)
    try:
        json.loads(escaped)
        return escaped, True
    except Exception:
        return fill(tpl), False


def _fill_json(node, fill):
    if isinstance(node, dict):
        return {k: _fill_json(v, fill) for k, v in node.items()}
    if isinstance(node, list):
        return [_fill_json(x, fill) for x in node]
    if isinstance(node, str):
        return fill(node)
    return node


def body_failure(text, url):
    """机器人平台常以 HTTP 200 返回拒绝信息，从响应体里找出来。"""
    if not str(text or "").strip():
        return None
    try:
        body = json.loads(text)
    except Exception:
        return None
    if not isinstance(body, dict):
        return None
    errcode = body.get("errcode")
    if isinstance(errcode, int) and errcode != 0:
        return "errcode=%s" % errcode
    status = body.get("status")
    if isinstance(status, str) and status.lower() == "failed":
        return "status=failed"
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if (host.endswith("feishu.cn") or host.endswith("larksuite.com")):
        code = body.get("code")
        if isinstance(code, int) and code != 0:
            return "code=%s" % code
    return None


def clip(s, max_len):
    s = str(s or "")
    return s if len(s) <= max_len else s[: max_len - 1] + "…"


def clip_utf8(s, max_bytes):
    data = str(s or "")
    if len(data.encode("utf-8")) <= max_bytes:
        return data
    out = []
    used = 3  # 省略号占位
    for ch in data:
        n = len(ch.encode("utf-8"))
        if used + n > max_bytes:
            break
        used += n
        out.append(ch)
    return "".join(out) + "…"


# ===== HTTP 抽象（测试可替换）=====
class HttpClient(object):
    """默认的 HTTP 客户端：urllib.request。返回 (status, text)。"""

    def request(self, method, url, data=None, headers=None, timeout=30):
        hdrs = dict(headers or {})
        if isinstance(data, str):
            data = data.encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = int(getattr(resp, "status", 200))
                raw = resp.read()
        except urllib.error.HTTPError as e:
            status = int(e.code)
            try:
                raw = e.read()
            except Exception:
                raw = b""
        except Exception as e:
            raise RuntimeError("网络请求失败：%s" % type(e).__name__)
        return status, (raw or b"").decode("utf-8", "replace")


# ===== 发送器 =====
class NotificationSender(object):
    """把 NotificationMessage 发到单个渠道。失败抛异常。"""

    def __init__(self, http=None, system_notify=None):
        self.http = http or HttpClient()
        self.system_notify = system_notify

    def send(self, channel, message, include_reports=False):
        t = str(channel.get("type") or "").strip().lower()
        fn = getattr(self, "_send_" + t, None)
        if fn is None:
            raise ValueError("未知的通知渠道类型：%s" % t)
        return fn(channel, message, include_reports)

    # ---------- 系统通知 ----------
    def _send_system(self, c, message, include_reports):
        if self.system_notify is None:
            raise RuntimeError("系统通知不可用（没找到启动器托盘）")
        self.system_notify(message.title, message.short)

    # ---------- 邮件 ----------
    def _send_smtp(self, c, message, include_reports):
        host = str(c.get("smtp_host") or "").strip()
        user = str(c.get("smtp_user") or "").strip()
        password = str(c.get("smtp_password") or "")
        if not host or not user or not password:
            raise ValueError("SMTP 需要服务器、发件邮箱和密码/授权码")
        recipients = split_addresses(c.get("smtp_to") or user)
        if not recipients:
            raise ValueError("没有收件地址")
        msg = EmailMessage()
        msg["Subject"] = message.title
        msg["From"] = user
        msg["To"] = ", ".join(recipients)
        msg["Date"] = formatdate(localtime=True)
        msg.set_content(message.text)
        msg.add_alternative(message.html, subtype="html")
        if include_reports:
            for name, mime, content in (message.attachments or []):
                maintype, _, subtype = str(mime or "application/octet-stream").partition("/")
                try:
                    msg.add_attachment(content, maintype=maintype or "application",
                                       subtype=subtype or "octet-stream", filename=name)
                except Exception:
                    continue
        port = int(c.get("smtp_port") or 465)
        try:
            if port == 465:
                server = smtplib.SMTP_SSL(host, port, timeout=30)
            else:
                server = smtplib.SMTP(host, port, timeout=30)
                try:
                    server.starttls()
                except Exception:
                    pass
            try:
                server.login(user, password)
                server.send_message(msg)
            finally:
                try:
                    server.quit()
                except Exception:
                    pass
        except smtplib.SMTPAuthenticationError:
            raise RuntimeError("SMTP 登录失败（QQ/163 邮箱要用授权码，不是登录密码）")
        except Exception as e:
            raise RuntimeError("发送邮件失败：%s" % type(e).__name__)

    # ---------- Server酱 ----------
    def _send_serverchan(self, c, message, include_reports):
        url = serverchan_url(c.get("token"))
        body = {"title": clip(message.title, 32), "desp": message.markdown}
        status, text = self._post_json(url, body)
        self._ensure_ok(status)
        self._ensure_code(text, "code", 0)

    # ---------- PushPlus ----------
    def _send_pushplus(self, c, message, include_reports):
        token = str(c.get("token") or "").strip()
        if not token:
            raise ValueError("没有填 PushPlus token")
        body = {"token": token, "title": message.title,
                "content": message.html, "template": "html"}
        topic = str(c.get("topic") or "").strip()
        if topic:
            body["topic"] = topic
        status, text = self._post_json("https://www.pushplus.plus/send", body)
        self._ensure_ok(status)
        self._ensure_code(text, "code", 200)

    # ---------- 企业微信 ----------
    def _send_wecom(self, c, message, include_reports):
        url = self._require(c, "url", "webhook 地址")
        content = clip_utf8("### %s\n%s" % (message.title, message.markdown), _WECOM_MAX_BYTES)
        body = {"msgtype": "markdown", "markdown": {"content": content}}
        status, text = self._post_json(url, body)
        self._ensure_ok(status)
        self._ensure_code(text, "errcode", 0)

    # ---------- 钉钉 ----------
    def _send_dingtalk(self, c, message, include_reports):
        url = self._require(c, "url", "webhook 地址")
        url = dingtalk_signed_url(url, c.get("secret"), int(time.time() * 1000))
        body = {"msgtype": "markdown", "markdown": {
            "title": message.title,
            "text": "### %s\n\n%s" % (message.title, message.markdown.replace("\n", "\n\n")),
        }}
        status, text = self._post_json(url, body)
        self._ensure_ok(status)
        self._ensure_code(text, "errcode", 0)

    # ---------- 飞书 ----------
    def _send_feishu(self, c, message, include_reports):
        url = self._require(c, "url", "webhook 地址")
        template = {"Succeeded": "green", "Cancelled": "orange",
                    "Test": "blue", "Started": "blue"}.get(message.outcome, "red")
        body = {
            "msg_type": "interactive",
            "card": {
                "header": {"template": template,
                           "title": {"tag": "plain_text", "content": message.title}},
                "elements": [{"tag": "div", "text": {"tag": "lark_md", "content": message.markdown}}],
            },
        }
        secret = str(c.get("secret") or "").strip()
        if secret:
            ts = int(time.time())
            body["timestamp"] = str(ts)
            body["sign"] = feishu_sign(secret, ts)
        status, text = self._post_json(url, body)
        self._ensure_ok(status)
        self._ensure_code(text, "code", 0, also_accept="StatusCode")

    # ---------- Bark ----------
    def _send_bark(self, c, message, include_reports):
        key = str(c.get("token") or "").strip()
        if not key:
            raise ValueError("没有填 Bark 设备 key")
        server = str(c.get("url") or "").strip().rstrip("/") or DEFAULT_BARK_SERVER
        body = {"device_key": key, "title": message.title,
                "body": clip(message.text, _BARK_MAX_CHARS), "group": "游戏助手启动器"}
        if message.is_failure:
            body["level"] = "timeSensitive"
        status, text = self._post_json(server + "/push", body)
        self._ensure_ok(status)
        self._ensure_code(text, "code", 200)

    # ---------- Discord ----------
    def _send_discord(self, c, message, include_reports):
        url = self._require(c, "url", "webhook 地址")
        color = {"Succeeded": 0x16A34A, "Cancelled": 0xD97706,
                 "Test": 0x2563EB, "Started": 0x2563EB}.get(message.outcome, 0xDC2626)
        payload = {
            "username": "游戏助手启动器",
            "embeds": [{
                "title": clip(message.title, 250),
                "description": clip(message.markdown, _DISCORD_EMBED_MAX),
                "color": color,
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }],
        }
        files = []
        if include_reports:
            total = 0
            for name, mime, content in (message.attachments or [])[:_DISCORD_MAX_FILES]:
                if total + len(content) > _DISCORD_MAX_UPLOAD_BYTES:
                    break
                total += len(content)
                files.append((name, mime, content))
        if not files:
            status, text = self._post_json(url, payload)
            self._ensure_ok(status)
            return
        boundary = "----glhnotify" + uuid.uuid4().hex
        parts = []
        parts.append(("--%s\r\nContent-Disposition: form-data; name=\"payload_json\"\r\n"
                      "Content-Type: application/json\r\n\r\n" % boundary).encode("utf-8"))
        parts.append(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        parts.append(b"\r\n")
        for i, (name, mime, content) in enumerate(files):
            parts.append(("--%s\r\nContent-Disposition: form-data; name=\"files[%d]\"; filename=\"%s\"\r\n"
                          "Content-Type: %s\r\n\r\n" % (boundary, i, name, mime)).encode("utf-8"))
            parts.append(content)
            parts.append(b"\r\n")
        parts.append(("--%s--\r\n" % boundary).encode("utf-8"))
        body = b"".join(parts)
        status, text = self.http.request(
            "POST", url, body, headers={"Content-Type": "multipart/form-data; boundary=%s" % boundary})
        self._ensure_ok(status)

    # ---------- OneBot (QQ) ----------
    def _send_onebot(self, c, message, include_reports):
        url = onebot_send_url(c.get("url"))
        users = split_addresses(c.get("qq_user_ids"))
        groups = split_addresses(c.get("qq_group_ids"))
        if not users and not groups:
            raise ValueError("OneBot 需要至少填一个 QQ 号或群号")
        text = clip("%s\n%s" % (message.title, message.text), _ONEBOT_MAX_CHARS)
        targets = ([("private", "user_id", u, i + 1) for i, u in enumerate(users)]
                   + [("group", "group_id", g, i + 1) for i, g in enumerate(groups)])
        token = str(c.get("token") or "").strip()
        errors = []
        for mtype, idkey, rawid, idx in targets:
            label = "%s #%d" % (idkey, idx)
            rawid = str(rawid).strip()
            if not rawid.isdigit() or int(rawid) <= 0:
                errors.append("%s: 目标号无效（OneBot v11 需要纯数字 QQ 号/群号）" % label)
                continue
            body = {
                "message_type": mtype,
                idkey: int(rawid),
                "message": [{"type": "text", "data": {"text": text}}],
            }
            headers = {"Content-Type": "application/json; charset=utf-8"}
            if token:
                headers["Authorization"] = "Bearer " + token
            try:
                status, resp_text = self.http.request(
                    "POST", url, json.dumps(body, ensure_ascii=False).encode("utf-8"), headers=headers)
            except Exception as e:
                errors.append("%s: 请求失败（%s）" % (label, type(e).__name__))
                continue
            err = self._onebot_response_error(status, resp_text)
            if err:
                errors.append("%s: %s" % (label, err))
        if errors:
            raise RuntimeError("; ".join(errors))

    @staticmethod
    def _onebot_response_error(status, resp_text):
        """返回错误串（不含接收者号码与令牌），成功返回 None。"""
        if not (200 <= int(status) < 300):
            return "HTTP %d" % int(status)
        txt = str(resp_text or "").strip()
        try:
            root = json.loads(txt)
        except Exception:
            return "响应无法识别"
        if not isinstance(root, dict):
            return "响应无法识别"
        has_code = "retcode" in root
        if has_code:
            code = root.get("retcode")
            if isinstance(code, bool) or not isinstance(code, int):
                return "响应无法识别"
            if code != 0:
                return "retcode=%s" % code
        if "status" not in root:
            return None if has_code else "响应无法识别"
        st = root.get("status")
        if not isinstance(st, str):
            return "响应无法识别"
        low = st.lower()
        if low == "failed":
            return "status=failed"
        if low == "ok":
            return None
        return "响应无法识别"

    # ---------- 自定义 Webhook ----------
    def _send_custom_webhook(self, c, message, include_reports):
        url = self._require(c, "url", "webhook 地址")
        body, is_json = render_template(c.get("template"), message)
        method = str(c.get("method") or "POST").strip().upper()
        headers = {"Content-Type": "application/json; charset=utf-8" if is_json else "text/plain; charset=utf-8"}
        raw_headers = str(c.get("headers") or "").strip()
        if raw_headers:
            try:
                hdrs = json.loads(raw_headers)
            except Exception:
                raise ValueError("自定义请求头必须是 JSON 对象")
            if not isinstance(hdrs, dict):
                raise ValueError("自定义请求头必须是 JSON 对象")
            for k, v in hdrs.items():
                headers[str(k)] = "" if v is None else str(v)
        if method == "GET":
            query = []
            if is_json:
                try:
                    obj = json.loads(body)
                except Exception:
                    obj = None
                if isinstance(obj, dict):
                    for k, v in obj.items():
                        val = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
                        query.append("%s=%s" % (urllib.parse.quote(str(k)),
                                                urllib.parse.quote(str(val))))
                else:
                    query.append("message=" + urllib.parse.quote(body))
            else:
                query.append("message=" + urllib.parse.quote(body))
            sep = "&" if "?" in url else "?"
            req_url = url + sep + "&".join(query)
            status, text = self.http.request("GET", req_url, headers=headers)
        else:
            status, text = self.http.request("POST", url, body, headers=headers)
        self._ensure_ok(status)
        fail = body_failure(text, url)
        if fail:
            raise RuntimeError("被服务器拒绝：%s" % fail)

    # ---------- 公共辅助 ----------
    @staticmethod
    def _require(c, field, what):
        v = str(c.get(field) or "").strip()
        if not v:
            raise ValueError("没有填 %s" % what)
        return v

    def _post_json(self, url, body):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        return self.http.request("POST", url, data,
                                 headers={"Content-Type": "application/json; charset=utf-8"})

    @staticmethod
    def _ensure_ok(status):
        if not (200 <= int(status) < 300):
            raise RuntimeError("HTTP %d" % int(status))

    @staticmethod
    def _ensure_code(text, field, expected, also_accept=None):
        if not str(text or "").strip():
            return
        try:
            body = json.loads(text)
        except Exception:
            return
        if not isinstance(body, dict):
            return
        node = body.get(field)
        if node is None and also_accept:
            node = body.get(also_accept)
        if node is None:
            return
        if isinstance(node, bool) or not isinstance(node, (int, float)):
            return
        if int(node) != expected:
            msg = body.get("message") or body.get("msg") or body.get("errmsg") or body.get("info")
            tail = ("：%s" % clip(str(msg), 120)) if msg is not None else ""
            raise RuntimeError("%s=%s%s" % (field, int(node), tail))
