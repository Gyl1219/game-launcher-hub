# -*- coding: utf-8 -*-
"""定时运行的纯规则层（移植自 ok-manager 的 ScheduledRunPlanner）。

不 import Qt、不碰 Win32，纯计算，方便单测。所有时间都是本机本地时间（wall clock）。

config.json 里 schedule.entries 的条目形状::

    {"key": "ok-ww", "time": "07:30", "days": ["mon", "tue", ...], "enabled": true}

days 用英文缩写（0=周一）；也接受常见别名（全拼 / 中文）。
"""

from __future__ import annotations

from datetime import datetime, timedelta

CATCH_UP_WINDOW = timedelta(days=7)   # 错过 7 天内的排期仍会补一次（只补最近一个点）
WAKE_LEAD_MINUTE_OPTIONS = (1, 2, 5, 10)

DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

_DAY_ALIASES = {}
for _i, _n in enumerate(DAY_NAMES):
    _DAY_ALIASES[_n] = _i
    _DAY_ALIASES[_n[:2]] = _i
for _i, _names in enumerate((
        ("monday", "周一", "星期一", "一"),
        ("tuesday", "周二", "星期二", "二"),
        ("wednesday", "周三", "星期三", "三"),
        ("thursday", "周四", "星期四", "四"),
        ("friday", "周五", "星期五", "五"),
        ("saturday", "周六", "星期六", "六"),
        ("sunday", "周日", "星期日", "天", "日"),
)):
    for _x in _names:
        _DAY_ALIASES[_x] = _i


def normalize_days(days):
    """把星期写法归一成 {0..6} 的集合（0=周一）。认不出的忽略。"""
    out = set()
    if not days:
        return out
    if isinstance(days, (str, int)):
        days = [days]
    for d in days:
        if isinstance(d, bool):
            continue
        if isinstance(d, int):
            if 0 <= d <= 6:
                out.add(d)
            continue
        s = str(d).strip().lower()
        if s in _DAY_ALIASES:
            out.add(_DAY_ALIASES[s])
    return out


def day_names_for(days):
    """{0..6} → ["mon", ...]（写回 config 用的标准写法）。"""
    return [DAY_NAMES[i] for i in sorted(normalize_days(days))]


def parse_time_of_day(text):
    """'07:30' / '7:30' / '7：30' → (hour, minute)；不合法返回 None。"""
    if text is None:
        return None
    s = str(text).strip().replace("：", ":")
    parts = s.split(":")
    if len(parts) != 2:
        return None
    try:
        h, m = int(parts[0]), int(parts[1])
    except Exception:
        return None
    if not (0 <= h <= 23 and 0 <= m <= 59):
        return None
    return h, m


def _entry_enabled(entry):
    return isinstance(entry, dict) and entry.get("enabled", True) is not False


def occurrences(entry, from_exclusive, to_inclusive):
    """某个条目在 (from_exclusive, to_inclusive] 之间的排期时刻。"""
    if not _entry_enabled(entry):
        return
    days = normalize_days(entry.get("days"))
    tod = parse_time_of_day(entry.get("time"))
    if not days or tod is None:
        return
    day = from_exclusive.date()
    last = to_inclusive.date()
    while day <= last:
        if day.weekday() in days:
            slot = datetime(day.year, day.month, day.day, tod[0], tod[1])
            if from_exclusive < slot <= to_inclusive:
                yield slot
        day += timedelta(days=1)


def next_run(entries, now):
    """now 之后（严格大于）的最近一个排期；没有排期返回 None。"""
    best = None
    for entry in entries or []:
        for slot in occurrences(entry, now, now + timedelta(days=8)):
            if best is None or slot < best:
                best = slot
            break
    return best


def parse_slot(text):
    """'YYYY-MM-DDTHH:MM' → datetime；不合法 None。"""
    if isinstance(text, datetime):
        return text
    try:
        return datetime.strptime(str(text), "%Y-%m-%dT%H:%M")
    except Exception:
        return None


def format_slot(slot):
    return slot.strftime("%Y-%m-%dT%H:%M")


def find_due_slots(entries, now, last_fired=None, grace=CATCH_UP_WINDOW):
    """现在该跑的排期：[(entry, slot), ...]（按 slot 从早到晚）。

    对每个条目：取 (now-grace, now] 里**最近**一个、且晚于该条目上次已触发
    时刻的排期。last_fired 是 {key: 'YYYY-MM-DDTHH:MM'}。
    """
    last_fired = last_fired or {}
    out = []
    begin = now - grace - timedelta(microseconds=1)
    for entry in entries or []:
        if not _entry_enabled(entry):
            continue
        key = str(entry.get("key") or "")
        last = parse_slot(last_fired.get(key)) if last_fired.get(key) else None
        due = None
        for slot in occurrences(entry, begin, now):
            if last is not None and slot <= last:
                continue
            if due is None or slot > due:
                due = slot
        if due is not None:
            out.append((entry, due))
    out.sort(key=lambda x: x[1])
    return out


def build_wake_triggers(entries, lead_minutes):
    """提前 lead_minutes 分钟的唤醒时刻表：按分钟归并，返回
    [{"time": "07:25", "days": [0,1,...]}, ...]（0=周一，按 time 升序）。

    跨零点的运行（如 00:10 提前 5 分钟）唤醒落在前一天，对应的星期要回退一天。
    """
    try:
        lead = int(lead_minutes)
    except Exception:
        lead = 0
    lead = max(0, min(60, lead))
    by_time = {}
    for entry in entries or []:
        if not _entry_enabled(entry):
            continue
        days = normalize_days(entry.get("days"))
        tod = parse_time_of_day(entry.get("time"))
        if not days or tod is None:
            continue
        total = tod[0] * 60 + tod[1] - lead
        shift = 0
        if total < 0:
            total += 24 * 60
            shift = -1
        key = "%02d:%02d" % (total // 60, total % 60)
        s = by_time.setdefault(key, set())
        for d in days:
            s.add((d + shift) % 7)
    return [{"time": k, "days": sorted(v)} for k, v in sorted(by_time.items())]


def is_awaiting_run(next_slot, now, window):
    """next_slot 在 window（timedelta）之内 → 该提前进入「别睡」状态。"""
    if next_slot is None or now is None:
        return False
    return now < next_slot and (next_slot - now) <= window


def mark_due_as_fired(schedule, now):
    """保存/修改排期时调用：把已经过去的排期记为已触发，免得刚设完就立刻跑。"""
    if not isinstance(schedule, dict):
        return schedule
    last = dict(schedule.get("last_fired") or {})
    for entry, slot in find_due_slots(schedule.get("entries") or [], now, last):
        last[str(entry.get("key") or "")] = format_slot(slot)
    schedule["last_fired"] = last
    return schedule


def default_schedule():
    """空白 schedule 配置的默认值（写进 config.json）。"""
    return {
        "enabled": False,
        "entries": [],
        "wake_to_run": False,
        "wake_lead_minutes": 5,
        "daily_reset_hour": 5,
        "last_fired": {},
    }
