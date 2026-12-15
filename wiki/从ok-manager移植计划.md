# 从 ok-manager 移植能力到 game-launcher-hub —— 计划

> 对照基准：`ok-oldking/ok-manager`（clone 于 `D:\文档\deepseek-harness\default-workspace\ok-manager`，HEAD `3ef9ceb8`）
> 目标项目：`Gyl1219/game-launcher-hub`（本地 `D:\OKApps\launcher`，`launcher.py` 18022 行 / 55 个模块）
> 编写时间：2026-12-13

## 结论先行

**已经在你项目里的（不用再搬）** —— 这四个是本轮从 ok-manager 移植过去、你项目里已实现的：

| ok-manager | 你项目内 | 位置 |
|---|---|---|
| `GameBannerService`（SRA 当前版本宣传图） | ✅ 已实现 | `launcher.py` `_sync_sra_posters` / `_banner_poster_for` |
| `GameCommunityStatsService`（星标/提交/下载量） | ✅ 已实现 | `_catalog_stats_by_key` + 全目录统计 |
| `WishVoteService`（我想要投票） | ✅ 已实现 | `record_wish` / `unrecord_wish` |
| `MirrorChyanCatalogService`（清单对照） | ✅ 已实现 | `MirrorReservedWorker` |

**真正还没搬、且搬了有价值的**，是下面 5 组能力。按「价值 ÷ 成本」排序：

---

## 第 1 批 · 运行报告体系 ★最高价值

ok-manager 对应：`RunMonitor`(18KB) + `RunReportWriter`(12KB) + `RunFrameRecorder`(6.6KB) + `RunHistoryStoreService`(11KB) + `LogExportService`(12KB)

| 能力 | ok-manager 行为 | 你项目现状（实测） |
|---|---|---|
| 窗口截图 | `PrintWindow` 抓窗口（含被遮挡），存 JPEG + 灰度指纹 | **无**：`launcher.py` 无 `grabWindow`/`QScreen`/截图调用 |
| 失败判定 | 屏幕长时间无变化 / 程序长时间无输出 / 有错误 / 非零退出 → 判失败 | 只有进程存活检测，无「卡住了」判定 |
| HTML 报告 | 自包含单页，frames 链到 `./frames` | **无** |
| 历史 | `logs/reports/history.json`，7 天保留，兼收旧版遗留 `report.html` | **无**（`logs/` 下只有文本日志与 versions json） |
| 日志导出 | 最近一天日志+报告打 7z，限 20MB（先裁报告） | **无** |

**为什么最值得搬**：你现在助手出问题只能手工翻 `logs/error.log`；「助手卡住了不动」「跑了但没产出」这两类问题现在完全没法判断。

**技术映射**：PySide6 `QWidget.grab()` / `QScreen.grabWindow()` 对应 PrintWindow；指纹用 QImage 转灰度取样；HTML 报告用 f-string 拼自包含页；7z 打包用现成 `7zportable`（`.cache/7zportable` 已有）。

**风险**：低。纯用户态，无 Win32 深绑定。

---

## 第 2 批 · 定时运行与电源管理

ok-manager 对应：`ScheduledRunPlanner`(4.8KB) + `WakeTimerPolicy`(4.2KB) + `WakeTaskService`(5.9KB) + `KeepAwakeService`(1.4KB) + `DailyResetSchedule`(3.5KB)

| 能力 | 说明 |
|---|---|
| 周计划 | 每周几、几点跑；算出下一次运行、当前该不该跑、迟到容忍度、该几点唤醒 |
| 允许唤醒计时器 | 读+打开当前电源计划里的「允许唤醒计时器」（接电/电池分别设置） |
| 运行期间防休眠 | 每条 hold 一个线程置状态，释放即恢复；不改电源计划 |
| 游戏日 | 按本地小时（默认 05:00）划分「游戏日」，用于按天分组 |

**你项目现状**：完全没有；现在只能手动点「启动」。

**技术映射**：计划逻辑是纯函数，直接照搬逻辑；电源项用 `ctypes` 调 `PowerSetActiveScheme`/`PowerWriteACValueIndex`（`SetThreadExecutionState` 更简单，防休眠用后者即可）。

**风险**：中低。电源 API 需要管理员权限（可走已有的按需提权路径）。

---

## 第 3 批 · 已安装应用发现 + Git checkout 源

ok-manager 对应：`InstalledAppDiscoveryService`(40KB) + `GitCheckoutService`(20KB)

| 能力 | 说明 |
|---|---|
| 系统已装应用扫描 | 扫描本机已装的游戏/助手（不限于自己清单里的），用于「已装但未收录」提示 |
| Git 源 | 从本地 git clone 运行，用 git+pip 更新；语义照 pyappify 的 plain checkout updater：有本地改动时拒绝更新；分支上 fast-forward；tag 上跳到最新 release tag |

**你项目现状**：只认自己 `config.json` 里的 6 个 + 104 个预约条目；源只有 MirrorChyan / GitHub Release / zip。

**风险**：中。GitCheckoutService 的细节多（要照 pyappify 语义逐条对齐，否则会写坏 working/）。

---

## 第 4 批 · 子会话隔离 —— 建议**不搬**

ok-manager 对应：`RdpChildSessionHost`(52KB) + `ChildSessionProcessLauncher`(24KB) + `ChildSessionEnvironmentService`(28KB) + `StartupAppsLogonGuard`(9.6KB) + `ChildSessionPipeHost`(14KB) ≈ **128KB**

**建议不搬的理由**：你项目已集成 AUTO-MAS，而 **AUTO-MAS 本身就提供子会话隔离**（多账号/定时轮转正是它的定位，`launcher.py` 13797/14327 行有明确说明）。搬过来等于在 PySide6 里重写一套 128KB 的 Win32/RDP 子会话栈，还要自己维护启动项守护、凭据登录、环境修复。

**除非**：你想摆脱对 AUTO-MAS 的依赖，自己当子会话宿主。

---

## 第 5 批 · 零散小件（顺手带）

| ok-manager | 你项目现状 | 建议 |
|---|---|---|
| `SystemToastService`（原生 toast，不需注册 AppUserModelID） | 无通知 | 带 |
| `WindowCapturer`（截被遮挡窗口） | 无 | 与第 1 批截图一起做 |
| `JobObject`（进程树随宿主退出） | 已有 kill 树实现 | 已有，不搬 |
| `QueueExecutionOrder`（队列里子会话项连续执行） | AUTO-MAS 队列 | 不搬 |
| `UninstallService`（卸载目录安全检查） | 你项目版本更严（9401 行起） | 不搬 |
| `GameDiscoveryService`（检测游戏是否安装） | 已有 `_is_process_running` | 不搬 |
| `ReleaseResolverService`/`ProcessRunner`/`StateStoreService` | 各自已有等价物 | 不搬 |

---

## 不搬（明确）

- **Avalonia 前端**：ok-manager 是 C#/Avalonia，你是 PySide6，前端无法复用（这也是维护者不打算优化的那部分）。
- **安装器全谱系**：ok-manager 支持 Archive/InnoSetup/Nsis/Msi/Executable 五种，你的 zip/7z+exe 已够用；真要加 NSIS/MSI 支持是小事，可后补。
- **AUTO-MAS 编排本体**：已有集成，且比你全。
- **模拟器管理**（`EmulatorManagerService` 29KB）：AUTO-MAS 已有模拟器管理，你项目不重复造。

---

## 执行顺序与验收

```
批次1（报告体系） → 批次2（定时/电源） → 批次3（已装发现/Git源） → 批次5（零散）
```

每批独立可交付、可回退。验收标准统一为：
1. `python -m py_compile launcher.py` 通过（写到临时 pyc，不污染项目）
2. `ui_smoke.py` `[ALL OK]`、exit 0
3. 新功能有最小可执行验证（探针脚本，仿 `svc-probe` 那样打桩 + 真跑）
4. 改动前先在群里贴 diff 计划；不删任何文件；涉及构建/发布先问

### 代码落位（建议）

现在 `launcher.py` 已 18022 行，继续堆会更难维护。建议本轮新增能力按模块拆：

```
D:\OKApps\launcher\
  launcher.py          # 保持主入口，改为 import
  launcher_reports/    # 第1批
    __init__.py
    frame_recorder.py
    monitor.py
    report_writer.py
    history.py
    exporter.py
  launcher_schedule/   # 第2批
    planner.py
    power.py
  launcher_apps/       # 第3批
    discovery.py
    gitcheckout.py
```

`launcher.py` 里只留导入与接线。

---

## 待你决策的 4 点

1. **先做哪批？** 我建议第 1 批（报告体系）——价值最高、风险最低，且它会顺带给你「截图」能力（第 5 批的 WindowCapturer 也一起做了）。
2. **子会话搬不搬？** 我建议不搬（AUTO-MAS 已提供）；你要自己当宿主我就排第 4 批。
3. **代码拆不拆模块？** 我建议拆（尤其第 1 批有 5 个组件）。
4. **报告存哪、留多久？** ok-manager 用 `logs/reports/` + 7 天保留；你项目 `logs/` 已有一套命名，建议沿用：`logs/reports/<key>/<时间戳>/report.html` + `frames/`。

---

## 完成记录

- 2026-12-13：第 1 批 运行报告体系 → `launcher_reports/`（v1.6.0 已发）
- 2026-12-14：第 2 批 定时运行与电源管理 → `launcher_schedule/`（`planner.py` / `daily_reset.py` / `win32.py`）+ 设置页「定时运行设置…」+ 启动器 `--wake` 入口
- 2026-12-16：第 6 批 消息通知 → `launcher_notify/`（11 种渠道 + 触发时机 + HTML 报告内嵌 + OneBot 校验与脱敏）+ 设置页「消息通知」分区
