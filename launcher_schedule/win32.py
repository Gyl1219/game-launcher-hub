# -*- coding: utf-8 -*-
"""定时运行用到的 Windows 电源三件套（移植自 ok-manager 的 Win32 层）：

    KeepAwake        运行前/运行中保持电脑不睡（SetThreadExecutionState，线程级）
    WakeTimerPolicy  读写当前电源计划的「允许唤醒计时器」（powrprof）
    WakeTaskService  Windows 计划任务：定时前 --wake 拉起启动器（可唤醒睡眠）

只用标准库 ctypes / subprocess，不引入第三方依赖。
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import tempfile
import threading
import uuid
from ctypes import wintypes
from xml.sax.saxutils import escape

_IS_WINDOWS = os.name == "nt"

_WIN_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday",
             "Friday", "Saturday", "Sunday")


# ===== 运行/运行前防休眠 =====
class KeepAwake:
    """SetThreadExecutionState 的线程级持有（对应 ok-manager 的 KeepAwakeHold）。

    Windows 的执行状态是**按线程**的：另起一个后台线程设状态并等释放，
    释放时清回 ES_CONTINUOUS。不改电源计划，进程退出即失效。
    """

    _ES_CONTINUOUS = 0x80000000
    _ES_SYSTEM_REQUIRED = 0x00000001
    _ES_DISPLAY_REQUIRED = 0x00000002

    def __init__(self, owner="", keep_display_on=True):
        self.owner = owner
        self._released = threading.Event()
        flags = self._ES_CONTINUOUS | self._ES_SYSTEM_REQUIRED
        if keep_display_on:
            flags |= self._ES_DISPLAY_REQUIRED
        self._flags = flags
        self._thread = threading.Thread(
            target=self._run, name="keep-awake:%s" % owner, daemon=True)
        self._thread.start()

    def _run(self):
        try:
            if _IS_WINDOWS:
                ctypes.windll.kernel32.SetThreadExecutionState(self._flags)
        except Exception:
            pass
        self._released.wait()
        try:
            if _IS_WINDOWS:
                ctypes.windll.kernel32.SetThreadExecutionState(self._ES_CONTINUOUS)
        except Exception:
            pass

    @property
    def is_released(self):
        return self._released.is_set()

    def release(self):
        self._released.set()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.release()


# ===== 「允许唤醒计时器」=====
class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


_SUB_SLEEP = "238C9FA8-0AAD-41ED-83F4-97BE242C8F20"
_ALLOW_WAKE_TIMERS = "BD3B718A-0680-4D9D-8AB2-E1D2B4AC806D"


def _guid(text):
    return _GUID.from_buffer_copy(uuid.UUID(text).bytes_le)


_POWRPROF = None


def _powrprof():
    global _POWRPROF
    if _POWRPROF is not None:
        return _POWRPROF
    if not _IS_WINDOWS:
        return None
    lib = ctypes.WinDLL("powrprof")
    lib.PowerGetActiveScheme.argtypes = [ctypes.c_void_p,
                                          ctypes.POINTER(ctypes.c_void_p)]
    lib.PowerGetActiveScheme.restype = ctypes.c_ulong
    lib.PowerSetActiveScheme.argtypes = [ctypes.c_void_p, ctypes.POINTER(_GUID)]
    lib.PowerSetActiveScheme.restype = ctypes.c_ulong
    for _name in ("PowerReadACValueIndex", "PowerReadDCValueIndex"):
        _f = getattr(lib, _name)
        _f.argtypes = [ctypes.c_void_p, ctypes.POINTER(_GUID),
                       ctypes.POINTER(_GUID), ctypes.POINTER(_GUID),
                       ctypes.POINTER(ctypes.c_ulong)]
        _f.restype = ctypes.c_ulong
    for _name in ("PowerWriteACValueIndex", "PowerWriteDCValueIndex"):
        _f = getattr(lib, _name)
        _f.argtypes = [ctypes.c_void_p, ctypes.POINTER(_GUID),
                       ctypes.POINTER(_GUID), ctypes.POINTER(_GUID),
                       ctypes.c_ulong]
        _f.restype = ctypes.c_ulong
    _POWRPROF = lib
    return lib


def _state_of(value):
    return {0: "disabled", 1: "enabled", 2: "important_only"}.get(value, "unknown")


class WakeTimerPolicy:
    """当前电源计划的「允许唤醒计时器」设置（Sleep › Allow wake timers）。"""

    @staticmethod
    def read():
        """返回 (ac, dc)，每项是 'disabled' / 'enabled' / 'important_only' / 'unknown'。"""
        try:
            lib = _powrprof()
            if lib is None:
                return "unknown", "unknown"
            ptr = ctypes.c_void_p()
            if lib.PowerGetActiveScheme(None, ctypes.byref(ptr)) != 0 or not ptr.value:
                return "unknown", "unknown"
            try:
                scheme = _GUID.from_buffer_copy(
                    ctypes.string_at(ptr.value, ctypes.sizeof(_GUID)))
                sub = _guid(_SUB_SLEEP)
                setting = _guid(_ALLOW_WAKE_TIMERS)
                ac = ctypes.c_ulong(0)
                dc = ctypes.c_ulong(0)
                rc_ac = lib.PowerReadACValueIndex(None, ctypes.byref(scheme),
                                                   ctypes.byref(sub), ctypes.byref(setting),
                                                   ctypes.byref(ac))
                rc_dc = lib.PowerReadDCValueIndex(None, ctypes.byref(scheme),
                                                   ctypes.byref(sub), ctypes.byref(setting),
                                                   ctypes.byref(dc))
                return (_state_of(ac.value) if rc_ac == 0 else "unknown",
                        _state_of(dc.value) if rc_dc == 0 else "unknown")
            finally:
                try:
                    ctypes.windll.kernel32.LocalFree(ptr)
                except Exception:
                    pass
        except Exception:
            return "unknown", "unknown"

    @staticmethod
    def enable():
        """把当前电源计划的「允许唤醒计时器」在 AC（及电池）上打开。"""
        try:
            lib = _powrprof()
            if lib is None:
                return False, "仅支持 Windows"
            ptr = ctypes.c_void_p()
            if lib.PowerGetActiveScheme(None, ctypes.byref(ptr)) != 0 or not ptr.value:
                return False, "读不到当前电源计划"
            try:
                scheme = _GUID.from_buffer_copy(
                    ctypes.string_at(ptr.value, ctypes.sizeof(_GUID)))
                sub = _guid(_SUB_SLEEP)
                setting = _guid(_ALLOW_WAKE_TIMERS)
                rc = lib.PowerWriteACValueIndex(None, ctypes.byref(scheme),
                                                ctypes.byref(sub), ctypes.byref(setting), 1)
                if rc != 0:
                    return False, "PowerWriteACValueIndex 失败 (%s)" % rc
                try:
                    lib.PowerWriteDCValueIndex(None, ctypes.byref(scheme),
                                               ctypes.byref(sub), ctypes.byref(setting), 1)
                except Exception:
                    pass
                rc2 = lib.PowerSetActiveScheme(None, ctypes.byref(scheme))
                if rc2 != 0:
                    return False, "PowerSetActiveScheme 失败 (%s)" % rc2
                return True, None
            finally:
                try:
                    ctypes.windll.kernel32.LocalFree(ptr)
                except Exception:
                    pass
        except Exception as e:
            return False, str(e)


# ===== Windows 计划任务（--wake）=====
def _run_schtasks(args):
    """跑 schtasks，返回 (exit_code, 文本输出)。"""
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        p = subprocess.run(["schtasks"] + list(args), capture_output=True,
                           timeout=30, creationflags=flags)
        try:
            out = (p.stdout or b"").decode("mbcs", "replace")
            err = (p.stderr or b"").decode("mbcs", "replace")
        except Exception:
            out = str(p.stdout)
            err = str(p.stderr)
        return p.returncode, (out + err).strip()
    except Exception as e:
        return 1, str(e)


def build_task_xml(user_id, executable_path, arguments, working_directory,
                   triggers, start_date, wake_to_run=True):
    """拼 Windows 任务计划程序的任务 XML（对应 ok-manager 的 BuildTaskXml）。"""
    tr = []
    for trig in triggers or []:
        try:
            hh, mm = [int(x) for x in str(trig.get("time") or "00:00").split(":")]
        except Exception:
            continue
        start = "%sT%02d:%02d:00" % (start_date.strftime("%Y-%m-%d"), hh, mm)
        days = "".join("<%s />" % _WIN_DAYS[int(d)]
                       for d in sorted(trig.get("days") or []) if 0 <= int(d) <= 6)
        tr.append("""    <CalendarTrigger>
      <StartBoundary>%s</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByWeek>
        <DaysOfWeek>%s</DaysOfWeek>
        <WeeksInterval>1</WeeksInterval>
      </ScheduleByWeek>
    </CalendarTrigger>""" % (start, days))
    trigger_xml = "\n".join(tr)
    return """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Starts the game assistant launcher shortly before its scheduled runs.</Description>
  </RegistrationInfo>
  <Triggers>
%s
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>%s</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <WakeToRun>%s</WakeToRun>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>%s</Command>
      <Arguments>%s</Arguments>
      <WorkingDirectory>%s</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
""" % (trigger_xml,
       escape(str(user_id or "")),
       "true" if wake_to_run else "false",
       escape(str(executable_path or "")),
       escape(str(arguments or "")),
       escape(str(working_directory or "")))


def _default_command():
    """当前启动器的命令行（打包版直接 exe；源码版 pythonw launcher.py）。"""
    if getattr(sys, "frozen", False):
        return sys.executable, WakeTaskService.WAKE_ARGUMENT, os.path.dirname(sys.executable)
    script = os.path.abspath(sys.argv[0])
    py = sys.executable
    pyw = os.path.join(os.path.dirname(py), "pythonw.exe")
    if os.path.isfile(pyw):
        py = pyw
    args = '"%s" %s' % (script, WakeTaskService.WAKE_ARGUMENT)
    return py, args, os.path.dirname(script)


def _current_user():
    try:
        return os.environ.get("USERDOMAIN", "") + "\\" + os.environ.get("USERNAME", "")
    except Exception:
        return os.environ.get("USERNAME", "")


class WakeTaskService:
    """用 Windows 计划任务在定时前拉起启动器（带 --wake 参数）。"""

    TASK_NAME = "GameLauncherHub-Wake"
    WAKE_ARGUMENT = "--wake"

    @staticmethod
    def sync(triggers, wake_to_run=True, executable_path=None,
             arguments=None, working_directory=None, user_id=None):
        """有触发器→创建/覆盖任务；没有→删掉任务。返回 (成功, 错误文字)。"""
        if not triggers:
            return WakeTaskService.remove()
        try:
            default_exe, default_args, default_wd = _default_command()
            exe = executable_path or default_exe
            args = default_args if arguments is None else arguments
            wd = working_directory if working_directory is not None else default_wd
            if not exe or not os.path.isfile(exe):
                return False, "找不到启动器程序：%s" % exe
            xml = build_task_xml(user_id or _current_user(), exe, args, wd,
                                 triggers, __import__("datetime").date.today(),
                                 wake_to_run)
            tmp = os.path.join(tempfile.gettempdir(),
                               "game-launcher-hub-wake-%s.xml" % uuid.uuid4().hex)
            try:
                with open(tmp, "w", encoding="utf-16") as f:
                    f.write(xml)
                rc, out = _run_schtasks(["/Create", "/TN", WakeTaskService.TASK_NAME,
                                         "/XML", tmp, "/F"])
                if rc == 0:
                    return True, None
                return False, out or ("schtasks 退出码 %s" % rc)
            finally:
                try:
                    os.remove(tmp)
                except Exception:
                    pass
        except Exception as e:
            return False, str(e)

    @staticmethod
    def remove():
        """删掉任务（没有也算成功）。"""
        try:
            rc, _ = _run_schtasks(["/Query", "/TN", WakeTaskService.TASK_NAME])
            if rc != 0:
                return True, None
            rc, out = _run_schtasks(["/Delete", "/TN", WakeTaskService.TASK_NAME, "/F"])
            if rc == 0:
                return True, None
            return False, out or ("schtasks 退出码 %s" % rc)
        except Exception as e:
            return False, str(e)

    @staticmethod
    def exists():
        rc, _ = _run_schtasks(["/Query", "/TN", WakeTaskService.TASK_NAME])
        return rc == 0


def sync_wake_task(entries, lead_minutes, wake_to_run, enabled=True):
    """便捷入口：从 schedule 配置同步唤醒任务。返回 (成功, 错误文字)。"""
    from .planner import build_wake_triggers
    triggers = build_wake_triggers(entries, lead_minutes) if enabled else []
    return WakeTaskService.sync(triggers, bool(wake_to_run))
