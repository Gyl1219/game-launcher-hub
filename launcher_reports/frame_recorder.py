# -*- coding: utf-8 -*-
"""窗口截图 + 灰度指纹。

对应 ok-manager 的 RunFrameRecorder：抓目标窗口存 JPEG，并算一个小的灰度指纹
用来判断「画面变了没有」。

为什么指纹要小而粗：一张 1920x1080 的图逐像素比对太慢，缩到 32x18 再比，
几十微秒就能得出「变了多少」，足够判断卡死。

只在**主线程**调用：Qt 的 grabWindow 必须在 GUI 线程执行。
"""

import ctypes
import ctypes.wintypes as wintypes
import os
import time

try:
    from PySide6.QtGui import QImage, QPixmap
    from PySide6.QtWidgets import QApplication
    _HAVE_QT = True
except Exception:                                    # 没 Qt 也能 import（本模块会降级）
    _HAVE_QT = False


#: 指纹图尺寸：宽 x 高的灰度采样网格
FINGERPRINT_W = 32
FINGERPRINT_H = 18

#: 帧类别：助手自己的窗口 / 游戏窗口
KIND_APP = "app"
KIND_GAME = "game"

_user32 = None
_enum_proc = None


def _init_user32():
    """初始化 Win32 API（只做一次）。失败返回 None（非 Windows 或被沙箱限制）。"""
    global _user32, _enum_proc
    if _user32 is not None:
        return _user32
    if not hasattr(ctypes, "windll"):
        return None
    try:
        u = ctypes.windll.user32
        _WNDENUMPROC = ctypes.WINFUNCTYPE(
            wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        u.GetWindowThreadProcessId.argtypes = [
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u.GetWindowThreadProcessId.restype = wintypes.DWORD
        u.IsWindowVisible.argtypes = [wintypes.HWND]
        u.IsWindowVisible.restype = wintypes.BOOL
        u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        u.GetWindowTextLengthW.restype = ctypes.c_int
        _enum_proc = _WNDENUMPROC
        _user32 = u
        return _user32
    except Exception:
        return None


def find_window_handle(pid=None, process_name=None, title_hint=None):
    """找一个可见顶层窗口的句柄。

    三个条件都可为空；给了就都必须匹配（与 ok-manager 的 GameWindowSpec 同义）：
        pid           窗口所属进程 id
        process_name  进程 exe 名（大小写不敏感，可省 .exe）
        title_hint    窗口标题包含的片段

    找不到返回 None（不抛异常）。
    """
    u = _init_user32()
    if u is None:
        return None

    want_pid = int(pid) if pid else None
    want_name = (process_name or "").strip().lower()
    if want_name.endswith(".exe"):
        want_name = want_name[:-4]
    want_title = (title_hint or "").strip().lower()

    found = []

    def _cb(hwnd, _lparam):
        try:
            if not u.IsWindowVisible(hwnd):
                return True
            if want_pid is not None:
                box = wintypes.DWORD(0)
                u.GetWindowThreadProcessId(hwnd, ctypes.byref(box))
                if int(box.value) != want_pid:
                    return True
            if want_title:
                length = u.GetWindowTextLengthW(hwnd)
                if length <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(length + 1)
                u.GetWindowTextW(hwnd, buf, length + 1)
                if want_title not in (buf.value or "").lower():
                    return True
            if want_name:
                # 窗口所属进程名要单独查：GetWindowText 拿不到 exe 名
                pid_box = wintypes.DWORD(0)
                u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_box))
                name = _process_name_of(int(pid_box.value))
                if not name or want_name not in name:
                    return True
            found.append(hwnd)
        except Exception:
            pass
        return True

    try:
        u.EnumWindows(_enum_proc(_cb), 0)
    except Exception:
        return None
    return found[0] if found else None


def _process_name_of(pid):
    """进程 id → exe 文件名（小写，不含路径）。查不到返回 ""。"""
    try:
        import psutil
        p = psutil.Process(pid)
        return (p.name() or "").lower()
    except Exception:
        return ""


class WindowFingerprint(object):
    """一帧的灰度指纹：FINGERPRINT_W x FINGERPRINT_H 的采样网格。

    存成 bytes，比较时逐字节取平均差；差得越小说明画面越静止。
    """

    __slots__ = ("samples",)

    def __init__(self, samples=b""):
        self.samples = samples

    @classmethod
    def from_image(cls, image):
        """从 QImage 算指纹（非 QImage 返回空指纹）。"""
        if image is None or image.isNull():
            return cls(b"")
        try:
            small = image.scaled(FINGERPRINT_W, FINGERPRINT_H)
            gray = small.convertToFormat(0)      # 0 = Format_Grayscale8
            w = gray.width()
            h = gray.height()
            ptr = gray.constBits()
            ptr.setsize(gray.sizeInBytes())
            buf = bytes(ptr)[: w * h]
            return cls(buf)
        except Exception:
            return cls(b"")

    def is_empty(self):
        return not self.samples

    def change_ratio(self, other):
        """与另一帧的差异比例（0~1）。空指纹视为无信息，返回 -1。

        -1 的含义与 ok-manager 一致：首帧没有「上一帧」可比。
        """
        if self.is_empty() or other is None or other.is_empty():
            return -1.0
        a = self.samples
        b = other.samples
        n = min(len(a), len(b))
        if n <= 0:
            return -1.0
        total = 0
        for i in range(n):
            d = a[i] - b[i]
            if d < 0:
                d = -d
            total += d
        return total / float(n * 255.0)


class FrameRecorder(object):
    """按 tick 抓帧：算指纹（判卡死用），必要时把 JPEG 存到 frames/。

    frames 目录不预建，等真的要存帧时才建，避免每次运行留一堆空目录。
    """

    def __init__(self, frames_dir=None, interval=15.0):
        self.frames_dir = frames_dir
        self.interval = float(interval or 15.0)
        self._seq = 0
        self._last = {}          # kind -> WindowFingerprint
        self._saved = []         # 已存帧的文件名列表
        self._app_win = None     # (hwnd, title) 缓存
        self._game_win = None

    # ---- 帧 ----

    def capture(self, kind, hwnd=None, title=""):
        """抓一帧，返回 (fingerprint, image_or_None)。失败返回空指纹。

        抓不到窗口（助手还没起窗口、或已退出）返回 (空指纹, None)，
        **不抛异常**——监控循环必须能一直跑下去。
        """
        image = self._grab(hwnd)
        fp = WindowFingerprint.from_image(image)
        try:
            self._seq += 1
            change = fp.change_ratio(self._last.get(kind))
            self._last[kind] = fp
        except Exception:
            change = -1.0
        return fp, image, change

    def _grab(self, hwnd=None):
        """抓窗口图像；拿不到返回 None。"""
        if not _HAVE_QT:
            return None
        try:
            app = QApplication.instance()
            if app is None:
                return None
            if hwnd:
                for screen in app.screens():
                    pm = screen.grabWindow(int(hwnd))
                    if pm is not None and not pm.isNull() and pm.width() > 1:
                        return pm.toImage()
            # 退化：抓主屏幕（窗口句柄拿不到时）
            screen = app.primaryScreen()
            if screen is None:
                return None
            pm = screen.grabWindow(0)
            if pm is None or pm.isNull():
                return None
            return pm.toImage()
        except Exception:
            return None

    def save_frame(self, image, kind, sequence, title="", keep=20):
        """把图像存成 JPEG，返回文件名（失败返回 ""）。

        keep 是 frames 目录里最多留几张（对应 ok-manager 的 KeepReports=20）：
        超出就删最老的那张——长驻助手每分钟一张，不滚动清理会撑爆磁盘。
        """
        if image is None or image.isNull():
            return ""
        if not self.frames_dir:
            return ""
        try:
            os.makedirs(self.frames_dir, exist_ok=True)
            name = "%s-%04d.jpg" % (kind, int(sequence))
            path = os.path.join(self.frames_dir, name)
            ok = image.save(path, "JPEG", 82)
            if not ok:
                return ""
            self._saved.append(name)
            self._trim(keep)
            return name
        except Exception:
            return ""

    def _trim(self, keep):
        """只保留最近 keep 张（按保存顺序删最老的）。"""
        try:
            keep = int(keep or 0)
            if keep <= 0 or len(self._saved) <= keep:
                return
            while len(self._saved) > keep:
                old = self._saved.pop(0)
                try:
                    os.remove(os.path.join(self.frames_dir, old))
                except OSError:
                    pass
        except Exception:
            pass

    def last_change(self, kind):
        """上一帧与再上一帧的变化比例（没有则 -1）。"""
        return getattr(self, "_last_change", {}).get(kind, -1.0)

    def set_change(self, kind, value):
        try:
            if not hasattr(self, "_last_change"):
                self._last_change = {}
            self._last_change[kind] = float(value)
        except Exception:
            pass
