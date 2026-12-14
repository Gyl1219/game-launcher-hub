# -*- coding: utf-8 -*-
"""第 2 批 定时运行与电源管理 —— 纯规则单测（不依赖 Qt / 网络）。

跑法：.python\\python.exe tests\\schedule_test.py
"""
import os, sys, io

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from datetime import datetime, timedelta, date
import launcher_schedule as S

OK, FAIL = [], []


def chk(name, cond, extra=""):
    (OK if cond else FAIL).append(name)
    print(("PASS  " if cond else "FAIL  ") + name + (("  | " + str(extra)) if extra else ""))
    sys.stdout.flush()


# ---------- 时间解析 ----------
chk("1) parse_time_of_day 07:30", S.parse_time_of_day("07:30") == (7, 30))
chk("1b) 全角冒号也可", S.parse_time_of_day("7：05") == (7, 5))
chk("1c) 非法时间返回 None", S.parse_time_of_day("25:00") is None and S.parse_time_of_day("abc") is None)

chk("2) normalize_days 英文缩写/全拼/中文", S.normalize_days(["mon", "Wednesday", "周五"]) == {0, 2, 4})
chk("2b) day_names_for 排序规范化", S.day_names_for([6, 0, 2]) == ["mon", "wed", "sun"])

# ---------- occurrences / next_run ----------
EVERY = {"key": "ok-ww", "time": "07:30",
         "days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"], "enabled": True}
tue10 = datetime(2026, 12, 15, 10, 0)     # Tuesday
chk("3) 今天 07:30 已过 → 下一次是明天 07:30",
    S.next_run([EVERY], tue10) == datetime(2026, 12, 16, 7, 30))
chk("3b) 今天 06:00 时下一次是今天 07:30",
    S.next_run([EVERY], datetime(2026, 12, 15, 6, 0)) == datetime(2026, 12, 15, 7, 30))

MON_ONLY = {"key": "ok-nte", "time": "09:00", "days": ["mon"], "enabled": True}
chk("3c) 只排周一：周二算出来是下周一",
    S.next_run([MON_ONLY], tue10) == datetime(2026, 12, 21, 9, 0))

# ---------- find_due_slots / 漏跑补一次 ----------
due = S.find_due_slots([EVERY], tue10, {})
chk("4) 没跑过的今天 07:30 在 7 天窗口内 → 判定到点",
    len(due) == 1 and due[0][1] == datetime(2026, 12, 15, 7, 30), due)
chk("4b) last_fired 已是今天 07:30 → 不再重复触发",
    S.find_due_slots([EVERY], tue10,
                     {"ok-ww": "2026-12-15T07:30"}) == [])
d2 = S.find_due_slots([EVERY], tue10, {"ok-ww": "2026-12-14T07:30"})
chk("4c) last_fired 是昨天 → 今天这条还是到点", len(d2) == 1)

chk("4d) 7 天前更早的排期不再补",
    S.find_due_slots([EVERY], tue10, {"ok-ww": "2026-12-01T07:30"})[0][1]
    == datetime(2026, 12, 15, 7, 30))
chk("4e) grace 之外无 due",
    S.find_due_slots([EVERY], tue10, {}, grace=timedelta(hours=1)) == [])

# ---------- mark_due_as_fired：改完排期别立刻跑 ----------
sch = {"entries": [EVERY], "last_fired": {}}
S.mark_due_as_fired(sch, tue10)
chk("5) 保存排期后已过的点记为已触发", sch["last_fired"].get("ok-ww") == "2026-12-15T07:30")
chk("5b) 记完后再判 → 不再 due", S.find_due_slots([EVERY], tue10, sch["last_fired"]) == [])

# ---------- build_wake_triggers ----------
tg = S.build_wake_triggers([EVERY], 5)
chk("6) 每天 07:30 提前 5 分钟 → 07:25 每天",
    tg == [{"time": "07:25", "days": [0, 1, 2, 3, 4, 5, 6]}], tg)
tg2 = S.build_wake_triggers([{"key": "x", "time": "00:03", "days": ["mon"]}], 10)
chk("6b) 跨零点回退一天：周一 00:03 提前 10 分 → 周日 23:53",
    tg2 == [{"time": "23:53", "days": [6]}], tg2)
tg3 = S.build_wake_triggers(
    [{"key": "a", "time": "08:00", "days": ["mon"]},
     {"key": "b", "time": "08:00", "days": ["tue"]},
     {"key": "c", "time": "09:00", "days": ["wed"]}], 5)
chk("6c) 同唤醒时刻合并、按时间排序",
    tg3 == [{"time": "07:55", "days": [0, 1]}, {"time": "08:55", "days": [2]}], tg3)

# ---------- is_awaiting_run ----------
chk("7) 3 分钟后运行、窗口 7 分钟 → awaiting",
    S.is_awaiting_run(tue10 + timedelta(minutes=3), tue10, timedelta(minutes=7)))
chk("7b) 10 分钟后 → 不 awaiting",
    not S.is_awaiting_run(tue10 + timedelta(minutes=10), tue10, timedelta(minutes=7)))
chk("7c) next 为 None → False", not S.is_awaiting_run(None, tue10, timedelta(minutes=7)))

# ---------- DailyResetSchedule ----------
chk("8) 03:00 属前一天（05:00 重置）",
    S.logical_date(datetime(2026, 12, 15, 3, 0), 5) == date(2026, 12, 14))
chk("8b) 06:00 属当天",
    S.logical_date(datetime(2026, 12, 15, 6, 0), 5) == date(2026, 12, 15))
chk("8c) 重置点 0 → 00:30 属当天",
    S.logical_date(datetime(2026, 12, 15, 0, 30), 0) == date(2026, 12, 15))
chk("8d) format_reset_hour", S.format_reset_hour(5) == "05:00")

# ---------- build_task_xml ----------
from datetime import date as _date
xml = S.build_task_xml("PC\\u", r"D:\\OKApps\\launcher\\.python\\pythonw.exe",
                       '"D:\\OKApps\\launcher\\launcher.py" --wake', r"D:\\OKApps\\launcher",
                       [{"time": "07:25", "days": [0, 1]}], _date(2026, 12, 15), True)
chk("9) 任务 XML 含 Monday/Tuesday 与 StartBoundary",
    "<Monday />" in xml and "<Tuesday />" in xml and "2026-12-15T07:25:00" in xml)
chk("9b) WakeToRun=true + WorkingDirectory + --wake",
    "<WakeToRun>true</WakeToRun>" in xml and "launcher.py" in xml and "--wake" in xml)
chk("9c) wake_to_run=False 写入 false",
    "<WakeToRun>false</WakeToRun>" in S.build_task_xml("u", "e", "a", "w",
        [{"time": "01:00", "days": [0]}], _date(2026, 1, 1), False))

# ---------- 本机 Win32 只读探测（不写设置） ----------
try:
    st = S.WakeTimerPolicy.read()
    chk("10) WakeTimerPolicy.read 返回两态", isinstance(st, tuple) and len(st) == 2, st)
except Exception as e:
    chk("10) WakeTimerPolicy.read 返回两态", False, e)

try:
    ka = S.KeepAwake("test")
    alive = ka._thread.is_alive()
    ka.release()
    import time as _t
    _t.sleep(0.05)
    chk("11) KeepAwake 起线程、release 后可退", alive and ka.is_released)
except Exception as e:
    chk("11) KeepAwake 起线程、release 后可退", False, e)

print("\n%d PASS / %d FAIL" % (len(OK), len(FAIL)))
sys.exit(1 if FAIL else 0)
