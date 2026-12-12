# -*- coding: utf-8 -*-
"""运行监控与失败判定。

对应 ok-manager 的 RunMonitor。它的四条判定规则在本项目的对应物：

    ok-manager 规则              本项目实现
    ---------------------------   ------------------------------------------
    屏幕长时间无变化 → 卡死       窗口灰度指纹长时间不变 → 卡死
    程序长时间无输出 → 卡死       助手日志文件长时间不增长 → 无进展（等价替代）
    出现错误 → 失败              捕获到助手错误日志 → 失败
    非零退出码 → 失败            进程退出码非 0 → 失败

为什么用日志代替 stdout：本项目用 pythonw.exe 启动助手，父进程无控制台，
拿不到子进程输出；ok-script 系助手会自己往 logs/<key>.log 写日志，
盯它的变化是等价且更贴近真实的信号。

监控跑在**主线程**（QTimer 驱动）：Qt 的 grabWindow 必须在 GUI 线程调用。
只有等待进程退出码用后台线程。
"""

import os
import time

try:
    from PySide6.QtCore import QObject, QTimer, Signal
    _HAVE_QT = True
except Exception:
    _HAVE_QT = False

    class QObject(object):
        def __init__(self, *a, **k):
            pass

    class QTimer(object):
        pass

    Signal = None


# 判定结果
OUTCOME_OK = "ok"              # 正常结束
OUTCOME_FAILED = "failed"      # 出错 / 非零退出
OUTCOME_STUCK = "stuck"        # 卡死（画面与日志都不动）
OUTCOME_KILLED = "killed"      # 被用户强制关闭
OUTCOME_RUNNING = "running"    # 还在跑

#: 画面变化率低于此值算「没动」
STUCK_CHANGE_EPS = 0.005

#: 默认多久没进展算卡死（秒）
STUCK_AFTER_SEC = 180

#: 默认采样间隔（秒）
DEFAULT_INTERVAL_SEC = 15

#: 最多留多少帧（对应 ok-manager 的 KeepReports=20）
KEEP_FRAMES = 20

#: 每几个采样 tick 存一帧（15 秒间隔 → 每 4 个 tick 约 60 秒一张）
SAVE_FRAME_EVERY_TICKS = 4


class RunSignal(object):
    """一次采样得到的信号：画面变化率 + 日志是否有增长。"""

    __slots__ = ("time", "app_change", "game_change", "log_grew", "error_line")

    def __init__(self, time_stamp, app_change=-1.0, game_change=-1.0,
                 log_grew=True, error_line=""):
        self.time = time_stamp
        self.app_change = app_change
        self.game_change = game_change
        self.log_grew = log_grew
        self.error_line = error_line


class RunMonitor(QObject if _HAVE_QT else object):
    """盯一次助手运行：采样画面与日志，判定成功/失败/卡死。

    用法：
        m = RunMonitor(key)
        m.start_run(pid=..., log_files=[...], exe=..., title_hint=...)
        ...
        m.stop()          # 结束并返回 RunOutcome
    """

    #: 判定完成时发出：(key, outcome, detail)
    sig_finished = Signal(str, str, str) if _HAVE_QT else None

    def __init__(self, key="", parent=None):
        if _HAVE_QT:
            super().__init__(parent)
        self.key = key
        self.outcome = OUTCOME_RUNNING
        self.detail = ""
        self.started_at = 0.0
        self.ended_at = 0.0
        self.signals = []              # 采样记录
        self.frames = []               # 已存帧 [(seq, kind, filename, change)]
        self.error_lines = []          # 抓到的错误行
        self._pid = None
        self._proc = None
        self._exit_code = None
        self._log_files = []
        self._log_state = {}           # path -> (mtime, size)
        self._log_read_pos = {}       # path -> 上次读到的字节位置
        self._log_stuck_since = None
        self._screen_stuck_since = None
        self._stuck_after = STUCK_AFTER_SEC
        self._timer = None
        self._recorder = None
        self._game_win = None
        self._app_win = None
        self._watcher = None
        self._stopped = False
        #: 结束时回调：(outcome, detail, summary_dict)
        self.on_finished = None
        self._finish_timer = None

    # ---- 启动 / 停止 ----

    def start_run(self, pid=None, log_files=None, exe="", title_hint="",
                 interval=DEFAULT_INTERVAL_SEC, stuck_after=STUCK_AFTER_SEC,
                 frames_dir=None, recorder=None, proc=None):
        """开始监控。

        pid   进程 id（用于找窗口）
        proc  同一个进程的 Popen 对象（**推荐给**）。有它才能可靠拿到退出码：
               助手退出后是僵尸进程，没人 waitpid 回收时 psutil.Process(pid).wait()
               会抛 NoSuchProcess，退出码就永远是 None（实测踩过）。
               Popen.poll() 会顺带回收僵尸并给出 returncode。
        """
        from . import frame_recorder as _fr

        self.started_at = time.time()
        self._pid = pid
        self._proc = proc
        self._log_files = [p for p in (log_files or []) if p]
        self._stuck_after = int(stuck_after or STUCK_AFTER_SEC)
        self._recorder = recorder or _fr.FrameRecorder(
            frames_dir=frames_dir, interval=interval)
        self._app_win = _fr.find_window_handle(pid=pid, title_hint=title_hint)
        self._game_win = None
        self._log_state = {}
        for p in self._log_files:
            self._log_state[p] = self._stat(p)

        if _HAVE_QT and self._timer is None:
            self._timer = QTimer(self)
            self._timer.timeout.connect(self._tick)
            self._timer.start(int(max(5, interval) * 1000))
            # 结束检测单独一个 2 秒的钟：进程一退出就收尾，不必等下一次采样
            self._finish_timer = QTimer(self)
            self._finish_timer.timeout.connect(self._check_finished)
            self._finish_timer.start(2000)

        if pid and proc is None:
            # 没有 Popen 对象时的兜底：轮询 waitpid（只能对自己拉起的子进程用）
            self._start_watcher(pid)
        return self

    def _poll_exit_code(self):
        """拿退出码；拿不到返回 None（还在跑）。"""
        try:
            if self._proc is not None:
                rc = self._proc.poll()
                if rc is not None:
                    self._exit_code = rc
                    return rc
                return None
        except Exception:
            pass
        try:
            if self._pid:
                pid_done, status = os.waitpid(self._pid, os.WNOHANG)
                if pid_done == self._pid:
                    code = os.waitstatus_to_exitcode(status)
                    self._exit_code = code
                    return code
        except Exception:
            pass
        return None

    def _start_watcher(self, pid):
        """后台线程等进程退出，取退出码（不阻塞主线程）。"""
        import threading

        def _wait():
            code = None
            try:
                import psutil
                p = psutil.Process(pid)
                p.wait()
                code = p.exit_code
            except Exception:
                code = None
            if code is not None:
                self._exit_code = code

        t = threading.Thread(target=_wait, daemon=True)
        t.start()
        self._watcher = t

    def _check_finished(self):
        """进程退出后收尾：判定结果 + 触发回调（写报告由调用方做）。"""
        if self._stopped:
            return
        code = self._poll_exit_code()
        if code is None:
            return
        outcome, detail = self.stop()
        try:
            if self.on_finished is not None:
                self.on_finished(outcome, detail, self.summary())
        except Exception:
            pass

    def _start_watcher(self, pid):
        """后台线程等进程退出，取退出码（不阻塞主线程）。"""
        import threading

        def _wait():
            code = None
            try:
                import psutil
                p = psutil.Process(pid)
                p.wait()
                code = p.exit_code
            except Exception:
                code = None
            self._exit_code = code

        t = threading.Thread(target=_wait, daemon=True)
        t.start()
        self._watcher = t

    def stop(self):
        """结束监控并返回 (outcome, detail)。"""
        if self._stopped:
            return self.outcome, self.detail
        self._stopped = True
        self.ended_at = time.time()
        code = self._poll_exit_code()
        if code is not None:
            self._exit_code = code
        try:
            if self._timer is not None:
                self._timer.stop()
                self._timer = None
            if self._finish_timer is not None:
                self._finish_timer.stop()
                self._finish_timer = None
        except Exception:
            pass

        if self.outcome == OUTCOME_RUNNING:
            if self._exit_code is None:
                # 进程还在跑 → 用户手动关的
                self.outcome = OUTCOME_KILLED
                self.detail = "用户关闭"
            elif int(self._exit_code) != 0:
                self.outcome = OUTCOME_FAILED
                self.detail = "退出码 %s" % self._exit_code
            else:
                self.outcome = OUTCOME_OK
                self.detail = "退出码 0"
        return self.outcome, self.detail
    # ---- 采样 ----

    def _tick(self):
        """一次采样：画面指纹 + 日志变化 + 错误行。"""
        if self._stopped:
            return
        try:
            from . import frame_recorder as _fr
            rec = self._recorder
            app_fp, app_img, app_change = rec.capture(
                _fr.KIND_APP, self._app_win)
            game_fp, game_img, game_change = rec.capture(
                _fr.KIND_GAME, self._game_win)

            log_grew, error_line = self._poll_logs()
            sig = RunSignal(time.time(), app_change, game_change,
                            log_grew, error_line)
            self.signals.append(sig)
            if error_line:
                self.error_lines.append(error_line)
                # 出错时立刻补一帧（对应 ok-manager 的 CaptureNow）
                self._save_now(rec, app_img, game_img, app_change, game_change)

            self._judge(sig)
            # 定期留一帧：ok-script 助手是**长驻**的，等它退出才出报告几乎没机会，
            # 所以运行中也按固定节奏存帧（frames 目录滚动保留最近 20 张）。
            self._tick_count = getattr(self, "_tick_count", 0) + 1
            if self._tick_count % max(1, SAVE_FRAME_EVERY_TICKS) == 0:
                self._save_now(rec, app_img, game_img, app_change, game_change)
        except Exception:
            # 监控自身出错不能影响助手运行
            pass

    def _poll_logs(self):
        """看日志文件有没有长，以及新增内容里有没有错误行。

        返回 (grew, error_line)：
          grew      任一日志文件有增长就算有进展（历史归档文件不变是正常的，
                    不能被最后一个文件的「没变」覆盖掉）
          error_line 只在**新增**的行里找，历史内容里的 error 字样不算
        """
        grew = False
        error_line = ""
        for p in self._log_files:
            st = self._stat(p)
            prev = self._log_state.get(p)
            if prev is None:
                self._log_state[p] = st
                self._log_read_pos[p] = 0
                continue
            if st[1] > prev[1] or st[0] > prev[0]:
                grew = True
                if not error_line:
                    error_line = self._new_error_line(p, prev[1])
            self._log_state[p] = st
        return grew, error_line

    def _new_error_line(self, path, old_size):
        """只读上次之后新增的内容，找错误行（历史内容里的 error 不算）。"""
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                f.seek(old_size)
                chunk = f.read()
            if not chunk:
                return ""
            for line in reversed(chunk.splitlines()):
                s = line.strip()
                if not s:
                    continue
                low = s.lower()
                if ("error" in low or "traceback" in low or "exception" in low
                        or "critical" in low):
                    return s[:500]
                # 只看新增块的最后几行（前面是正常的上下文就到此为止）
                if len(chunk.splitlines()) > 200:
                    break
            return ""
        except Exception:
            return ""

    @staticmethod
    def _stat(path):
        try:
            st = os.stat(path)
            return (st.st_mtime, st.st_size)
        except OSError:
            return (0.0, 0)

    def _save_now(self, rec, app_img, game_img, app_change, game_change):
        """存一帧（出错时补存，或按节奏定期存）。"""
        try:
            seq = getattr(rec, "_seq", 0)
            if app_img is not None:
                name = rec.save_frame(app_img, "app", seq, keep=KEEP_FRAMES)
                if name:
                    self.frames.append((seq, "app", name, app_change))
            if game_img is not None:
                name = rec.save_frame(game_img, "game", seq, keep=KEEP_FRAMES)
                if name:
                    self.frames.append((seq, "game", name, game_change))
            # 内存里的帧清单也滚动（只留最近 KEEP_FRAMES 条）
            if len(self.frames) > KEEP_FRAMES * 2:
                self.frames = self.frames[-KEEP_FRAMES * 2:]
        except Exception:
            pass

    def _judge(self, sig):
        """按信号判定：卡死 / 出错。"""
        now = sig.time
        # 画面：两类窗口都没变化才算完全静止（游戏画面静止是正常的）
        if sig.app_change >= 0 and sig.app_change < STUCK_CHANGE_EPS:
            if self._screen_stuck_since is None:
                self._screen_stuck_since = now
        else:
            self._screen_stuck_since = None

        if sig.log_grew:
            self._log_stuck_since = None
        elif self._log_stuck_since is None:
            self._log_stuck_since = now

        # 卡死：日志长时间不增长 **且** 画面也长时间不变
        stuck = False
        if self._log_stuck_since is not None:
            if now - self._log_stuck_since >= self._stuck_after:
                stuck = True
        if self._screen_stuck_since is not None:
            if now - self._screen_stuck_since >= self._stuck_after:
                stuck = True

        if stuck and self.outcome == OUTCOME_RUNNING:
            self.outcome = OUTCOME_STUCK
            self.detail = "超过 %d 秒无进展（画面与日志都没变化）" % self._stuck_after

        if sig.error_line and self.outcome == OUTCOME_RUNNING:
            self.outcome = OUTCOME_FAILED
            self.detail = sig.error_line[:200]

    # ---- 报告用数据 ----

    def duration(self):
        end = self.ended_at or time.time()
        return max(0.0, end - (self.started_at or end))

    def summary(self):
        """给报告用的一行摘要。"""
        return {
            "key": self.key,
            "outcome": self.outcome,
            "detail": self.detail,
            "duration": self.duration(),
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "exit_code": self._exit_code,
            "samples": len(self.signals),
            "frames": list(self.frames),
            "errors": list(self.error_lines),
        }
