# -*- coding: utf-8 -*-
"""第 6 批 消息通知单测（不联网：HTTP 用替身）。"""
import base64
import hashlib
import hmac
import json
import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import launcher_notify as N

OK, FAIL = [], []


def chk(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print(("PASS  " if cond else "FAIL  ") + name + (("  | " + str(extra)) if extra else ""))
    sys.stdout.flush()


class FakeHttp(object):
    def __init__(self, status=200, text='{"errcode":0,"code":0,"retcode":0}'):
        self.status = status
        self.text = text
        self.calls = []

    def request(self, method, url, data=None, headers=None, timeout=30):
        self.calls.append({"method": method, "url": url, "data": data, "headers": headers or {}})
        return self.status, self.text


# ---------- 1. 配置规整 ----------
s = N.normalize_settings({"trigger": "bogus", "channels": [{"type": "wecom"}, "junk"]})
chk("1) 非法 trigger 回落 always", s["trigger"] == "always")
chk("1b) 渠道规整成完整表、过滤非 dict", len(s["channels"]) == 1 and s["channels"][0]["type"] == "wecom")
chk("1c) 渠道缺 id 自动生成", len(s["channels"][0]["id"]) == 32)
chk("1d) 未知类型回落 wecom", N.normalize_channel({"type": "nope"})["type"] == "wecom")
chk("1e) enabled 默认 True", N.normalize_channel({})["enabled"] is True)
chk("1f) display_name 优先自定义名",
    N.display_name({"type": "bark", "name": "我的手机"}) == "我的手机"
    and N.display_name({"type": "bark"}) == "Bark")

# ---------- 2. 触发时机 ----------
def entry(outcome, errors=None):
    return {"display": "鸣潮", "key": "ok-ww", "outcome": outcome,
            "detail": "", "duration": 90, "started_at": 1765000000,
            "ended_at": 1765000090, "errors": errors or []}


chk("2) failures 只在 failed/stuck 触发",
    not N.should_notify({"trigger": "failures"}, entry("ok"))
    and not N.should_notify({"trigger": "failures"}, entry("killed"))
    and N.should_notify({"trigger": "failures"}, entry("failed"))
    and N.should_notify({"trigger": "failures"}, entry("stuck")))
chk("2b) problems 含 errors 也触发",
    N.should_notify({"trigger": "problems"}, entry("ok", errors=["boom"]))
    and not N.should_notify({"trigger": "problems"}, entry("ok")))
chk("2c) always 全触发", all(N.should_notify({"trigger": "always"}, entry(o))
                          for o in ("ok", "failed", "stuck", "killed")))

# ---------- 3. 消息内容 ----------
tmp = tempfile.mkdtemp(prefix="notify_test_")
try:
    rdir = os.path.join(tmp, "run1")
    os.makedirs(os.path.join(rdir, "frames"))
    jpg = b"\xff\xd8\xff\xe0" + bytes(range(20))
    with open(os.path.join(rdir, "frames", "00001-app.jpg"), "wb") as f:
        f.write(jpg)
    with open(os.path.join(rdir, "report.html"), "w", encoding="utf-8") as f:
        f.write('<html><body><img loading="lazy" src="frames/00001-app.jpg" alt="app"></body></html>')

    e1 = entry("failed")
    e1["errors"] = ["Exit code 3", "Timeout"]
    e1["detail"] = "非零退出"
    e1["report_dir"] = rdir
    msg = N.compose_run(e1, include_report=True)
    chk("3) 标题含「鸣潮」与「失败」", "鸣潮" in msg.title and "失败" in msg.title, msg.title)
    chk("3b) 正文含错误与退出说明", "Exit code 3" in msg.text and "非零退出" in msg.text)
    chk("3c) markdown 含加粗标题", msg.markdown.startswith("**"))
    chk("3d) html 含颜色标签", "background:#dc2626" in msg.html)
    chk("3e) outcome=Failed", msg.outcome == "Failed" and msg.is_failure)
    chk("3f) 附件 = 内嵌截图的 HTML",
        len(msg.attachments) == 1 and msg.attachments[0][0].endswith(".html"))
    ah = msg.attachments[0][2].decode("utf-8")
    chk("3g) 截图变成 data URI、不含 frames/",
        ("data:image/jpeg;base64," + base64.b64encode(jpg).decode()) in ah and "frames/" not in ah)
    chk("3h) 不带报告时无附件", N.compose_run(e1, include_report=False).attachments == [])

    e2 = entry("ok")
    m2 = N.compose_run(e2)
    chk("3i) 成功→Succeeded、绿色", m2.outcome == "Succeeded" and "#16a34a" in m2.html)
    m3 = N.compose_run(entry("killed"))
    chk("3j) 被关闭→Cancelled、橙色", m3.outcome == "Cancelled" and "#d97706" in m3.html)
    chk("3k) stuck 算失败", N.compose_run(entry("stuck")).outcome == "Failed")

    chk("4) 内嵌超预算丢图留空 src",
        'src="data:,"' in N.inline_report(os.path.join(rdir, "report.html"), budget_bytes=100))
    chk("4b) 时长格式化",
        N.format_duration(5) == "5秒" and N.format_duration(125) == "2分5秒"
        and N.format_duration(3725) == "1时2分5秒")

    # ---------- 5. 各渠道签名与 URL ----------
    chk("5) Server酱两种 key 格式",
        N.serverchan_url("SCT123abc") == "https://sctapi.ftqq.com/SCT123abc.send"
        and N.serverchan_url("sctp42tXYZ") == "https://42.push.ft07.com/send/sctp42tXYZ.send")
    bad = False
    try:
        N.serverchan_url("sctpbad")
    except ValueError:
        bad = True
    chk("5b) 非法 Server酱 key 报错", bad)

    url = N.dingtalk_signed_url("https://oapi.dingtalk.com/robot/send?access_token=t", "SECabc", 1700000000000)
    exp = base64.b64encode(hmac.new(b"SECabc", b"1700000000000\nSECabc", hashlib.sha256).digest()).decode()
    import urllib.parse
    chk("5c) 钉钉签名=HMAC(secret, ts\\nsecret) 且 URL 编码",
        url == "https://oapi.dingtalk.com/robot/send?access_token=t"
               + "&timestamp=1700000000000&sign=" + urllib.parse.quote(exp, safe=""), url)
    chk("5d) 无 secret 不改 URL",
        N.dingtalk_signed_url("https://x/robot", "", 1) == "https://x/robot")
    expf = base64.b64encode(hmac.new(b"1700000000\nsec", b"", hashlib.sha256).digest()).decode()
    chk("5e) 飞书签名=HMAC(ts\\nsecret, 空串)", N.feishu_sign("sec", 1700000000) == expf)

    # ---------- 6. OneBot 地址与响应 ----------
    chk("6) OneBot 地址补 /send_msg",
        N.onebot_send_url("http://127.0.0.1:3000") == "http://127.0.0.1:3000/send_msg"
        and N.onebot_send_url(" http://host:3000/send_msg/ ") == "http://host:3000/send_msg"
        and N.onebot_send_url("https://host/api/?access_token=secret")
        == "https://host/api/send_msg?access_token=secret")
    badaddrs = ["", "127.0.0.1:3000", "localhost:3000", "/send_msg", "ws://localhost:3000",
                "https://user:pass@example.org/"]
    okbad = True
    for a in badaddrs:
        try:
            N.onebot_send_url(a)
            okbad = False
        except ValueError:
            pass
    chk("6b) 非法 OneBot 地址全部拒绝", okbad)

    h = FakeHttp(200, '{"status":"ok","retcode":0}')
    sender = N.NotificationSender(http=h)
    ch = {"type": "onebot", "url": "http://127.0.0.1:3000/", "token": "secret",
          "qq_user_ids": "10001", "qq_group_ids": "20002，20003"}
    sender.send(ch, N.compose_test(), False)
    chk("6c) 发 3 条（1 私聊 2 群）、都带 Bearer",
        len(h.calls) == 3
        and all(c["url"] == "http://127.0.0.1:3000/send_msg" for c in h.calls)
        and all(c["headers"].get("Authorization") == "Bearer secret" for c in h.calls))
    b0 = json.loads(h.calls[0]["data"].decode("utf-8"))
    b2 = json.loads(h.calls[2]["data"].decode("utf-8"))
    chk("6d) 私聊参数 user_id=10001 private", b0["message_type"] == "private" and b0["user_id"] == 10001)
    chk("6e) 群参数 group_id=20003 group", b2["message_type"] == "group" and b2["group_id"] == 20003)

    h2 = FakeHttp(200, '{"status":"failed","retcode":1200,"wording":"group 20002 not found"}')
    err = ""
    try:
        N.NotificationSender(http=h2).send(ch, N.compose_test(), False)
    except Exception as ex:
        err = str(ex)
    chk("6f) 失败报 retcode 与位置、不泄露号码",
        "1200" in err and "group_id #1" in err and "group_id #2" in err
        and "20002" not in err and "10001" not in err, err)
    chk("6g) 没填任何接收者报错", True)
    try:
        N.NotificationSender(http=FakeHttp()).send(
            {"type": "onebot", "url": "http://127.0.0.1:3000"}, N.compose_test(), False)
        chk("6g) 没填任何接收者报错", False)
    except Exception:
        chk("6g) 没填任何接收者报错", True)

    # 无效私聊号跳过、有效群照发
    h3 = FakeHttp(200, '{"status":"ok","retcode":0}')
    err3 = ""
    try:
        N.NotificationSender(http=h3).send(
            {"type": "onebot", "url": "http://127.0.0.1:3000",
             "qq_user_ids": "userOpenId", "qq_group_ids": "20002"}, N.compose_test(), False)
    except Exception as ex:
        err3 = str(ex)
    chk("6h) 无效 QQ 号跳过、有效群仍发送、报错不含号码",
        "OneBot v11" in err3 and "userOpenId" not in err3 and len(h3.calls) == 1
        and "20002" in h3.calls[0]["data"].decode("utf-8"), err3)

    # 无法识别的响应不能算成功
    badresps = ["<html>Login</html>", "{}", '{"status":"failed","retcode":0}',
                '{"status":"ok","retcode":"invalid"}', '{"status":"ok","retcode":500}']
    allbad = True
    for resp in badresps:
        try:
            N.NotificationSender(http=FakeHttp(200, resp)).send(
                {"type": "onebot", "url": "http://127.0.0.1:3000", "qq_user_ids": "123456"},
                N.compose_test(), False)
            allbad = False
        except Exception:
            pass
    chk("6i) 这些响应都判失败", allbad)

    # ---------- 7. 模板与机器人拒绝 ----------
    m = N.compose_test()
    m.title = 'a "quoted" title'
    m.text = "line1\nline2"
    m.outcome = "Failed"
    body, is_json = N.render_template('{"msg": "{title}: {content}", "tags": ["{outcome}"]}', m,
                                      time.strptime("2026-12-06", "%Y-%m-%d"))
    node = json.loads(body)
    chk("7) JSON 模板内值正确转义、合法", is_json
        and node["msg"] == 'a "quoted" title: line1\nline2' and node["tags"][0] == "Failed", body)
    tbody, tis = N.render_template("{title} at {date}", m, time.strptime("2026-12-06", "%Y-%m-%d"))
    chk("7b) 文本模板原样填", (not tis) and tbody == 'a "quoted" title at 2026-12-06', tbody)
    chk("7c) body_failure 识别机器人拒绝",
        N.body_failure('{"errcode":310000,"errmsg":"x"}', "https://oapi.dingtalk.com/robot/send") == "errcode=310000"
        and N.body_failure('{"errcode":0}', "https://qyapi.weixin.qq.com/cgi-bin/webhook/send") is None
        and N.body_failure('{"code":19021}', "https://open.feishu.cn/open-apis/bot/v2/hook/x") == "code=19021"
        and N.body_failure('{"code":200}', "https://example.com/hook") is None
        and N.body_failure("ok", "https://example.com/hook") is None)

    # ---------- 8. 各渠道载荷 ----------
    hw = FakeHttp(200, '{"errcode":0}')
    N.NotificationSender(http=hw).send(
        {"type": "wecom", "url": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=k"}, N.compose_test(), False)
    wb = json.loads(hw.calls[0]["data"].decode("utf-8"))
    chk("8) 企业微信用 markdown", wb["msgtype"] == "markdown" and "markdown" in wb)
    hw2 = FakeHttp(200, '{"errcode":93000,"errmsg":"invalid"}')
    e8 = ""
    try:
        N.NotificationSender(http=hw2).send({"type": "wecom", "url": "https://x"}, N.compose_test(), False)
    except Exception as ex:
        e8 = str(ex)
    chk("8b) errcode 非 0 报错", "93000" in e8, e8)

    hd = FakeHttp(200, '{"errcode":0}')
    N.NotificationSender(http=hd).send(
        {"type": "dingtalk", "url": "https://oapi.dingtalk.com/robot/send?access_token=t", "secret": "SECabc"},
        N.compose_test(), False)
    chk("8c) 钉钉带签名参数", "timestamp=" in hd.calls[0]["url"] and "sign=" in hd.calls[0]["url"])

    hf = FakeHttp(200, '{"code":0}')
    N.NotificationSender(http=hf).send(
        {"type": "feishu", "url": "https://open.feishu.cn/open-apis/bot/v2/hook/x", "secret": "sec"},
        N.compose_test(), False)
    fb = json.loads(hf.calls[0]["data"].decode("utf-8"))
    chk("8d) 飞书卡片带 timestamp/sign", fb["msg_type"] == "interactive" and "sign" in fb and "timestamp" in fb)

    hp = FakeHttp(200, '{"code":200}')
    N.NotificationSender(http=hp).send({"type": "pushplus", "token": "tk"}, N.compose_test(), False)
    pb = json.loads(hp.calls[0]["data"].decode("utf-8"))
    chk("8e) PushPlus html 模板", pb["token"] == "tk" and pb["template"] == "html")

    hs = FakeHttp(200, '{"code":0}')
    N.NotificationSender(http=hs).send({"type": "serverchan", "token": "SCT123abc"}, N.compose_test(), False)
    chk("8f) Server酱地址正确", hs.calls[0]["url"] == "https://sctapi.ftqq.com/SCT123abc.send")

    hb = FakeHttp(200, '{"code":200}')
    N.NotificationSender(http=hb).send({"type": "bark", "token": "devkey"}, N.compose_run(entry("failed")), False)
    bb = json.loads(hb.calls[0]["data"].decode("utf-8"))
    chk("8g) Bark 默认服务器 + 失败加 timeSensitive",
        hb.calls[0]["url"] == "https://api.day.app/push" and bb["device_key"] == "devkey"
        and bb["level"] == "timeSensitive")

    hdisc = FakeHttp(200, "")
    N.NotificationSender(http=hdisc).send({"type": "discord", "url": "https://discord.com/api/webhooks/x"},
                                           N.compose_test(), False)
    chk("8h) Discord 发 embed", "embeds" in json.loads(hdisc.calls[0]["data"].decode("utf-8")))

    hcw = FakeHttp(200, "ok")
    N.NotificationSender(http=hcw).send(
        {"type": "custom_webhook", "url": "https://example.com/hook", "method": "GET",
         "template": '{"title":"{title}","date":"{date}"}'}, N.compose_test(), False)
    chk("8i) 自定义 GET 把 JSON 字段拼成查询串",
        "title=" in hcw.calls[0]["url"] and "date=" in hcw.calls[0]["url"], hcw.calls[0]["url"][:80])

    hsys = []
    N.NotificationSender(http=FakeHttp(), system_notify=lambda t, b: hsys.append((t, b))).send(
        {"type": "system"}, N.compose_test(), False)
    chk("8j) system 渠道走回调", len(hsys) == 1 and hsys[0][0] == "游戏助手启动器 · 测试通知")

    # ---------- 9. 服务层：批量/日志/脱敏 ----------
    logdir = os.path.join(tmp, "logs")
    hh = FakeHttp(200, '{"errcode":0}')
    settings = {"trigger": "always", "send_detailed_report": False,
                "channels": [{"type": "wecom", "name": "企微", "enabled": True, "url": "https://x"},
                             {"type": "wecom", "name": "停用", "enabled": False, "url": "https://y"}]}
    res = N.notify_run(entry("ok"), settings, http=hh, log_dir=logdir)
    chk("9) 只发启用的渠道", len(res) == 1 and res[0][0] == "企微" and res[0][1] is True
        and len(hh.calls) == 1)
    logtext = open(os.path.join(logdir, N.LOG_NAME), encoding="utf-8").read()
    chk("9b) 写了通知日志", "企微" in logtext and "发送成功" in logtext, logtext.strip())

    hbad = FakeHttp(401, '{"errcode":0}')
    settings2 = {"trigger": "always", "channels": [
        {"type": "wecom", "name": "企微", "enabled": True, "url": "https://x"}]}
    res2 = N.notify_run(entry("ok"), settings2, http=hbad, log_dir=logdir)
    chk("9c) HTTP 401 记为失败", res2[0][1] is False and "401" in res2[0][2])

    # 触发过滤：failures 模式 ok 不推
    hc = FakeHttp(200, '{"errcode":0}')
    s_fail = dict(settings2, trigger="failures")
    res3 = N.notify_run(entry("ok"), s_fail, http=hc, log_dir=logdir)
    chk("9d) failures 模式成功不推", res3 == [] and len(hc.calls) == 0)
    res4 = N.notify_run(entry("failed"), s_fail, http=hc, log_dir=logdir)
    chk("9e) failures 模式失败推", len(res4) == 1 and len(hc.calls) == 1)

    # 测试发送
    err = N.send_test({"type": "wecom", "url": "https://x"}, http=FakeHttp(200, '{"errcode":0}'), log_dir=logdir)
    chk("9f) send_test 成功返回 None", err is None)
    err2 = N.send_test({"type": "wecom", "url": ""}, http=FakeHttp(), log_dir=logdir)
    chk("9g) send_test 缺字段返回错误说明", bool(err2) and "webhook" in err2, err2)

    # 启动推送
    hstart = FakeHttp(200, '{"errcode":0}')
    rs = N.notify_start("鸣潮", {"notify_start": False, "channels": [{"type": "wecom", "url": "https://x"}]},
                        http=hstart)
    chk("9h) notify_start 关闭时不发", rs == [] and len(hstart.calls) == 0)
    rs2 = N.notify_start("鸣潮", {"notify_start": True, "channels": [{"type": "wecom", "url": "https://x"}]},
                         http=hstart)
    chk("9i) notify_start 开启时发", len(rs2) == 1 and "已启动" in json.loads(
        hstart.calls[0]["data"].decode("utf-8"))["markdown"]["content"])

    # 日志脱敏
    _log = os.path.join(tmp, "logs", N.LOG_NAME)
    N.notify_run(entry("failed"), {"trigger": "always", "channels": [
        {"type": "custom_webhook", "name": "钩子", "url": "https://x?token=secret"}]},
        http=FakeHttp(200, '{"status":"failed"}'), log_dir=os.path.join(tmp, "logs"))
    txt = open(_log, encoding="utf-8").read()
    chk("9j) 日志里 token 值被脱敏", "secret" not in txt or "token=***" in txt, txt[-200:])

finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("\n%d PASS / %d FAIL" % (len(OK), len(FAIL)))
for f in FAIL:
    print("  FAILED: " + f)
sys.exit(1 if FAIL else 0)
