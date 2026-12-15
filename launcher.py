# -*- coding: utf-8 -*-
"""
游戏助手启动器 - 统一管理窗口（WeGame 风格游戏库）

设计原则：本窗口只做「启动器」该做的事，默认不碰原启动器的目录；但 working/ 属于
官方仓库范畴（用户已授权可写），仅在用户明确点击「应用到 working 目录」时才写入：
  - 不碰 <app>/repo（git 仓库，镜像 git 只在本启动器 repos/<key> 内）
  - <app>/working 默认只读；「应用到 working 目录」= 覆盖代码文件 + 保留运行数据，
    单次弹窗确认、先终止进程、不产生备份（用户明确不要备份，省空间）
  - <app>/app.json 只读展示；仅应用成功后才写回 current_version（清残留更新中间态）

WeGame 风格卡片：
  - 封面区（渐变底 + 游戏图标）
  - 状态徽章：未安装 / 已安装 / 运行中 / 可更新
  - 按钮：未安装 ->「安装」（打开官方下载页）；已安装 ->「▶ 启动应用」（直开本体，不再单列原版管理窗口）
  - 只读展示：版本下拉 + 版本说明（changelog，GitHub compare，失败回退 update_note）
  - 窗口内更新：点「更新到 vX」把目标版本下载到本启动器目录 repos/<key>（真实进度条，
    原启动器目录零触碰）；下载完成后可一键「应用到 working 目录」（覆盖代码、保留运行数据、
    更新 app.json 当前版本），或交回「原版管理窗口」由原启动器完成

已收录游戏助手：
  - 异环 (ok-nte)
  - 鸣潮 (ok-ww)
  - 终末地 (ok-end-field) —— 未安装时显示「安装」，点击打开官方下载页
"""

import sys
import os
import re
import json
import fnmatch
import struct
import base64
import stat as _stat
import ctypes
import socket
import subprocess
import traceback
import threading
import urllib.request
import urllib.error
import urllib.parse
import zipfile
import shutil
import time
import hashlib
from datetime import datetime, timedelta

from PySide6.QtCore import Qt, QTimer, QThread, Signal, QUrl, QPoint, QSize, QEvent, QObject, QRectF
from PySide6.QtGui import (QIcon, QPixmap, QDesktopServices, QImage, QPainter,
                           QLinearGradient, QColor, QPainterPath, QAction)
from PySide6.QtWidgets import (
    QApplication, QWidget, QDialog, QHBoxLayout, QVBoxLayout, QGridLayout,
    QMessageBox, QLabel, QScrollArea, QTextEdit, QProgressBar, QProgressDialog,
    QStackedWidget, QFileDialog, QPushButton, QSizePolicy,
    QSpacerItem, QGraphicsScene, QGraphicsPixmapItem, QGraphicsBlurEffect,
    QFrame, QGraphicsDropShadowEffect, QSystemTrayIcon,
)
from qfluentwidgets import (
    setTheme, Theme, CardWidget, IconWidget, StrongBodyLabel,
    CaptionLabel, BodyLabel, PushButton, PrimaryPushButton, ComboBox,
    FluentIcon, IndeterminateProgressBar,
    LineEdit, InfoBar, InfoBarPosition, RoundMenu, Action,
    TransparentToolButton, SearchLineEdit, SegmentedWidget, CheckBox,
    RadioButton, themeColor, isDarkTheme,
)


# ===== 无需自提权（见下方说明） =====
# 早期版本曾在此处用 runas 重启自己（弹 UAC）以管理员身份运行，因为当时 changelog
# 走 spawn ok-*.exe 的 PyAppify API，而 ok-*.exe 的 manifest 要求管理员（740）。
# 现已改为直接读本地 git 仓库（GitVersionFetcher），只读本地文件、不需要管理员，
# 故删除自提权逻辑：既消除每次启动的 UAC 弹窗 + 命令行闪烁，也不再无谓地重启进程。

# 启动器自身版本（打包版 / 源码版共用）。发新版时只改这一处，
# 显示在「设置」页页脚，便于报 bug 时说清自己在跑哪个版本。
APP_VERSION = "1.7.0"

# ===== 应用配置（从 config.json 加载，避免硬编码路径） =====
# 打包后（PyInstaller）两个目录必须分开算，否则图标全找不到：
#   APP_DIR = exe 所在目录  → 放用户数据（config.json / repos / logs / .cache）
#   RES_DIR = sys._MEIPASS  → 放随包只读资源（assets 图标、config.example.json）
# 源码直接运行时两者都是脚本所在目录，行为与以前完全一致。
if getattr(sys, "frozen", False):
    APP_DIR = os.path.dirname(sys.executable)
    RES_DIR = getattr(sys, "_MEIPASS", APP_DIR)
else:
    APP_DIR = RES_DIR = os.path.dirname(os.path.abspath(__file__))

LAUNCHER_DIR = APP_DIR

# ===== 运行报告体系（从 ok-manager 移植，独立模块 launcher_reports/）=====
# 助手跑完后产出截图 + HTML 报告，出问题能直接看，不用手工翻日志。
# 模块自己不认识 launcher.py，靠 set_launcher_dir 注入目录（避免循环 import）。
try:
    import launcher_reports as _reports
    _reports.set_launcher_dir(LAUNCHER_DIR)
except Exception:                                  # 模块缺失时启动器照常工作
    _reports = None

# ===== 定时运行与电源管理（从 ok-manager 移植，第 2 批）=====
# 周计划自动启动 + Windows 唤醒任务 + 运行防休眠 + 游戏日划分（独立模块 launcher_schedule/）。
try:
    import launcher_schedule as _schedule
except Exception:                                  # 模块缺失时启动器照常工作
    _schedule = None

# ===== 消息通知（第 6 批，从 ok-manager 移植，独立模块 launcher_notify/）=====
# 运行结束按设置推送到手机/聊天（系统/邮件/Server酱/PushPlus/企微/钉钉/飞书/Bark/Discord/OneBot/Webhook）。
try:
    import launcher_notify as _notify
except Exception:                                  # 模块缺失时启动器照常工作
    _notify = None

# 启动器自身的增量更新（update.7z → 退出后替换 → 自动重启）
try:
    import selfupdate as _selfupdate
except Exception:
    _selfupdate = None

# 图标统一使用 ok-script 官网 project-icons（已缓存到启动器自身 assets 目录），
# 各 app 的 app.json / working 默认只读展示；「应用到 working 目录」为用户主动授权的写入动作。
ASSETS_DIR = os.path.join(RES_DIR, "assets")
# 独立镜像仓库目录：clone / fetch  ️只发生在这里，原启动器的 repo/ 完全不碰。
# 目录结构：LAUNCHER_REPOS_DIR/<key>/  （即一份独立的 git 仓库）
REPOS_DIR = os.path.join(LAUNCHER_DIR, "repos")
# GitHub 仓库对照表：key → (owner, repo)。changelog 数据源走这里。
# 之前用 git log -1 --format=%B <tag> 取 tag commit message 作为「版本说明」，
# 但 squash merge 会把上一版本到当前版本之间的所有 commit 累积到一个 commit message 里
# （如 v3.6.6-beta.1 显示几十条 commit），跟 GitHub release 页那种「作者手工编辑的简洁
# 更新日志」完全对不上。这里改成 GitHub releases API 拿 release body 里 ### 更新日志 段。
GITHUB_RELEASE_REPO = {
    "ok-nte":      ("BnanZ0",      "ok-nte"),
    "ok-ww":       ("ok-oldking",   "ok-wuthering-waves"),
    "ok-end-field": ("AliceJump",   "ok-end-field"),
    # lite 助手同样走 GitHub Releases 检测更新：奇想盒的 App 安装包（whimbox_app-setup-
    # <ver>.exe）自 3.1.0 起随主仓库 Whimbox 一起发布，版本号与 Python 后端统一为 3.x
    "whimbox":     ("nikkigallery", "Whimbox"),
}

# 支持「启动器内首次安装」的应用：key -> (owner, repo, 安装包文件名 glob)
#
# 与上面的 GITHUB_RELEASE_REPO（**更新检测**用）是两回事：那边找的是更新包，
# 这里找的是**从零安装**用的官方安装程序。lite / generic 两张卡的未安装态靠这个
# 才能真装起来，否则只能给个「打开官网」把人打发走。
#
# 两个 glob 都是**实测核对过**的（不是猜的仓库/文件名）：
#   whimbox   -> whimbox_app-setup-3.1.0.exe                      （约 119 MB）
#   onedragon -> ZenlessZoneZero-OneDragon-v2.5.2-Installer.exe   （约 102 MB）
# 刻意只取**正式版** release：测试版安装包可能不完整，首次安装不该拿它。
INSTALLER_REPO = {
    "whimbox":       ("nikkigallery", "Whimbox",
                      "whimbox_app-setup-*.exe"),
    "onedragon-zzz": ("OneDragon-Anything", "ZenlessZoneZero-OneDragon",
                      "*-Installer.exe"),
}
# 7-Zip 便携版持久化目录（与 install_root/_dl_<key>/ 解耦）。
# 旧 bug：7z 装到 tmp/7zportable/，run() 成功后 shutil.rmtree(tmp) 把它一起删了，
# 下次 install → 系统无 7z → 又自动下 1.6MB → 又被下次 rmtree 删，无限循环。
# 改成放 LAUNCHER_DIR/.cache/7zportable/，rmtree(tmp) 碰不到,一次装好永久复用。
LAUNCHER_7Z_DIR = os.path.join(LAUNCHER_DIR, ".cache", "7zportable")
# release 查询缓存目录：GitHub API（api.github.com/repos/.../releases/latest）未登录限 60 次/小时，
# 反复安装/刷新会很快打满 → 403 rate limit。把查询结果落盘缓存（带 TTL），
# 同一次会话内重试、跨次重启都直接读缓存，几乎不再打 API。
LAUNCHER_CACHE_DIR = os.path.join(LAUNCHER_DIR, ".cache")
RELEASE_CACHE_TTL = 30 * 60  # 30 分钟


def load_apps():
    """从 config.json 加载应用列表，并将相对路径拼成绝对路径。

    config.json 里的 exe/app_json/working/pythonw/icon 都相对于 install_root，
    这样他人 clone 后只需改 config.json 的 install_root 即可，无需改动代码。
    """
    cfg_path = os.path.join(LAUNCHER_DIR, "config.json")
    # 首次运行（典型场景：打包版解压后直接双击 exe）还没有 config.json —— 从随包带的
    # config.example.json 复制一份当初始配置，免得一启动就抛错把人劝退。
    if not os.path.isfile(cfg_path):
        example_path = os.path.join(RES_DIR, "config.example.json")
        try:
            if os.path.isfile(example_path):
                shutil.copyfile(example_path, cfg_path)
        except Exception:
            pass
    if not os.path.isfile(cfg_path):
        # 打包版把 config.example.json 解包到 RES_DIR（sys._MEIPASS），正常情况下上面已复制成功。
        # 到这里说明既没有 config.json、随包模板也不在 —— 给一句能照着做的提示，别只抛裸 FileNotFound。
        raise RuntimeError(
            "找不到配置文件，且随包模板也不存在。\n"
            f"  需要：{cfg_path}\n"
            f"  可把随包带的 config.example.json 复制为该路径后重试（或手动放一份 config.json）。"
        )
    try:
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception as e:
        raise RuntimeError(f"读取配置文件失败: {cfg_path} ({e})")

    root = cfg.get("install_root", "D:/OKApps").replace("/", os.sep)

    # 预约条目单独放 config.reserved.json：数量大（几十条）且字段简单，
    # 混进 config.json 会把真正的本机配置淹没。缺文件就是没有预约条目，不报错。
    reserved_cfg = os.path.join(LAUNCHER_DIR, "config.reserved.json")
    if not os.path.isfile(reserved_cfg):
        # 打包版：config.reserved.json 随包放在只读资源目录 RES_DIR，首次运行时 exe 旁边还没有
        reserved_cfg = os.path.join(RES_DIR, "config.reserved.json")
    raw_apps = list(cfg.get("apps", []))
    try:
        if os.path.isfile(reserved_cfg):
            with open(reserved_cfg, "r", encoding="utf-8") as rf:
                raw_apps += list((json.load(rf) or {}).get("apps", []))
    except Exception:
        pass

    apps = []
    for a in raw_apps:
        if not (a.get("key") or "").strip():
            # 没有 key 的条目后面到处按 key 索引，直接丢掉比炸掉强
            continue

        def absify(p):
            if not p:
                return ""
            if os.path.isabs(p):
                return p
            return os.path.join(root, p.replace("/", os.sep))

        app = dict(a)
        app["install_root"] = root
        # display 缺失会在 AppCard 里直接下标访问炸掉，兜底成 key
        app["display"] = (a.get("display") or "").strip() or a["key"]

        if a.get("reserved"):
            # 预约条目：没有本地安装路径；图标跟启动器走（不依赖 install_root）
            app["exe"] = app["app_json"] = app["working"] = app["pythonw"] = ""
            ic = (a.get("icon") or "").strip()
            app["icon"] = ic if os.path.isabs(ic) else (
                os.path.join(LAUNCHER_DIR, ic.replace("/", os.sep)) if ic else "")
        else:
            app["exe"] = absify(a.get("exe", ""))
            app["app_json"] = absify(a.get("app_json", ""))
            app["working"] = absify(a.get("working", ""))
            app["pythonw"] = absify(a.get("pythonw", ""))
            # icon：先用配置路径解析，文件不存在则回退到启动器自带 assets 目录下的同名文件
            # （注意：图标是跟启动器打包走的，始终在 ASSETS_DIR，不应依赖 install_root 下的 assets）
            icon = a.get("icon", "")
            if icon:
                cand = absify(icon) if (os.path.isabs(icon) or "/" in icon) else \
                    os.path.join(ASSETS_DIR, icon)
                app["icon"] = cand if os.path.isfile(cand) else \
                    os.path.join(ASSETS_DIR, f"{a.get('key', 'app')}.png")
            else:
                app["icon"] = os.path.join(ASSETS_DIR, f"{a.get('key', 'app')}.png")
        apps.append(app)
    return apps


APPS = load_apps()
# 正式（能装能跑）与预约（只展示、不提供安装）分开：
# 预约条目不建 AppCard、不进侧栏、不参与 5 秒轮询与游戏扫描，避免几十条空转拖慢界面。
LIVE_APPS = [a for a in APPS if not a.get("reserved")]
RESERVED_APPS = [a for a in APPS if a.get("reserved")]


def ver_key(v):
    """把版本字符串转成可排序的元组，正式版排在 pre/beta/alpha/rc 前面。

    例: v1.3.4 -> (1,3,4,0,0)；v1.3.4-beta.1 -> (1,3,4,1,1)
    """
    m = re.match(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?", v or "")
    nums = [int(m.group(i)) if m and m.group(i) else 0 for i in (1, 2, 3)]
    if any(k in v for k in ("beta", "pre", "alpha", "rc", "-b")):
        pre = 0  # 预发布：排在正式版后面（正式版用 999）
        pm = re.search(r"(?:beta|pre|alpha|rc)[.\-]?(\d*)", v)
        prenum = int(pm.group(1)) if pm and pm.group(1) else 0
    else:
        pre = 999  # 正式版：永远排在预发布前面
        prenum = 0
    return (nums[0], nums[1], nums[2], pre, prenum)


def is_prerelease(v):
    """判断版本是否为预发布（beta/alpha/rc/pre）。"""
    return any(k in (v or "").lower() for k in ("beta", "alpha", "rc", "pre"))


def compare_version(a, b):
    """比较两个版本：a > b 返回 1，a < b 返回 -1，相等返回 0。"""
    ka, kb = ver_key(a), ver_key(b)
    return (ka > kb) - (ka < kb)


def format_version_display(version, current):
    """生成下拉框显示文本：vX.Y.Z 正式版（升级/降级/当前）。

    主卡片 ComboBox 和 UpdateDialog 复用此函数，保证标记一致。
    """
    type_label = "测试版" if is_prerelease(version) else "正式版"
    cmp = compare_version(version, current) if current else 0
    if version == current:
        action_label = "当前"
    elif cmp > 0:
        action_label = "升级"
    elif cmp < 0:
        action_label = "降级"
    else:
        action_label = ""
    if action_label:
        return f"{version} {type_label}（{action_label}）"
    return f"{version} {type_label}"


def parse_repo_from_git_url(git_url):
    """从 git_url 解析 owner/repo；支持 GitHub 与 cnb.cool（后者按同路径试 GitHub）。"""
    for pat in [
        r"https?://github\.com/([^/]+)/([^/]+?)(?:\.git)?/?$",
        r"https?://cnb\.cool/([^/]+)/([^/]+?)(?:\.git)?/?$",
    ]:
        m = re.match(pat, git_url)
        if m:
            return m.group(1), m.group(2)
    return None, None


# ⚠️ 重要：cnb.cool 源现在**直接走 cnb.cool 自己的 Gitea 兼容 API** 拉 changelog，
# 不再映射到 GitHub。原因：某些 cnb 镜像在 GitHub 上是独立仓库（名字不同），
# 强制映射会拉到错误内容。典型例子：鸣潮 China 源 cnb 仓库名为 `ok-ww-update2`，
# 而 GitHub 对应仓库是 `ok-ww-update`（无 2），两者更新历史不同——映射到 GitHub
# 后 changelog 内容与原启动器（读 cnb 自身）对不上。
# 异环的 cnb 仓库 `BnanZ0/ok-nte-update` 恰好与 GitHub 同名同内容，是特例，
# 此前误以为是普遍规律。故此处映射表留空，cnb 源一律用 cnb API。
CNB_GITHUB_REPO_MAP = {}


def resolve_github_repo(owner, repo):
    """若 cnb.cool 源有已知的 GitHub 真实仓库，返回真实 owner/repo；否则原样返回。"""
    return CNB_GITHUB_REPO_MAP.get((owner, repo), (owner, repo))


def _normalize_tag(tag):
    """去掉 git peeled ref 后缀 '^{}'，避免 v3.5.28^{} 这种脏 tag 混进列表。"""
    if not tag:
        return tag
    if tag.endswith("^{}"):
        tag = tag[:-3]
    return tag


def fetch_versions_from_git_url(git_url):
    """从 git 远程只读拉取所有 tags，按版本号从新到旧排序。失败返回空列表。"""
    if not git_url:
        return []

    owner, repo = parse_repo_from_git_url(git_url)

    # 1) GitHub API 分页拉全量 tags（最快、最完整；cnb.cool 按同路径走 GitHub）
    if owner and repo:
        tags = []
        try:
            for page in range(1, 11):  # 最多 10 页 = 1000 个版本
                url = f"https://api.github.com/repos/{owner}/{repo}/tags?per_page=100&page={page}"
                req = urllib.request.Request(url, headers={"User-Agent": "ok-launcher/1.0"})
                with urllib.request.urlopen(req, timeout=15) as r:
                    data = json.loads(r.read().decode("utf-8"))
                if not data:
                    break
                tags.extend(_normalize_tag(t["name"]) for t in data if "name" in t)
            if tags:
                return sorted(tags, key=ver_key, reverse=True)
        except Exception:
            pass

    # 2) dulwich 兜底（通吃 GitHub / cnb.cool 等 smart HTTP）
    try:
        from dulwich.client import get_transport_and_path

        client, path = get_transport_and_path(git_url)
        refs = client.get_refs(path)
        tags = []
        for ref_name in refs.keys():
            if isinstance(ref_name, bytes):
                ref_name = ref_name.decode("utf-8", "replace")
            if ref_name.startswith("refs/tags/"):
                tag = _normalize_tag(ref_name.replace("refs/tags/", ""))
                if tag and tag not in tags:
                    tags.append(tag)
        if tags:
            return sorted(tags, key=ver_key, reverse=True)
    except Exception:
        pass

    return []


def fetch_changelog(owner, repo, base, head, limit=10):
    """用 GitHub compare API 拉取 base...head 之间的 commits 列表（只读）。

    返回格式化的多行文本；失败抛异常。limit 控制显示最近 N 条。
    """
    url = f"https://api.github.com/repos/{owner}/{repo}/compare/{base}...{head}"
    req = urllib.request.Request(url, headers={"User-Agent": "ok-launcher/1.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.loads(r.read().decode("utf-8"))
    commits = data.get("commits", [])
    lines = []
    for c in reversed(commits):  # 从新到旧，和原版窗口一致
        msg = c.get("commit", {}).get("message", "").split("\n")[0].strip()
        author = c.get("commit", {}).get("author", {}).get("name", "")
        if not author:
            author = c.get("author", {}).get("login", "") or ""
        if msg:
            lines.append(f"• {msg}" + (f"（{author}）" if author else ""))
    if not lines:
        return "该版本暂无更新说明。"
    return "\n".join(lines[:limit])


def fetch_changelog_cnb(owner, repo, base, head, limit=10):
    """用 cnb.cool 的 Gitea 兼容 API 拉取 head 版本附近的更新 commits（只读）。

    对应 China 源：changelog 直接来自 cnb 镜像仓库本身（与原启动器一致），
    不再映射到 GitHub（否则会拉到不同仓库的内容）。cnb.cool 的 commits API 形如
    /api/v1/repos/{owner}/{repo}/commits?sha={head}&limit={n}，返回从 head 往前
    的 commit 列表（Gitea 格式），正好对应「目标版本的更新说明」。
    """
    sha = urllib.parse.quote(head, safe="")
    url = (f"https://cnb.cool/api/v1/repos/{owner}/{repo}/commits"
           f"?sha={sha}&limit={limit}")
    req = urllib.request.Request(url, headers={"User-Agent": "ok-launcher/1.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.loads(r.read().decode("utf-8"))
    lines = []
    for c in data:
        msg = c.get("commit", {}).get("message", "").split("\n")[0].strip()
        author = c.get("author", {}).get("login", "") or ""
        if not author:
            author = c.get("commit", {}).get("author", {}).get("name", "")
        if msg:
            lines.append(f"• {msg}" + (f"（{author}）" if author else ""))
    if not lines:
        return "该版本暂无更新说明。"
    return "\n".join(lines[:limit])


class ChangelogFetcher(QThread):
    """后台拉取 changelog（只读，不影响任何本地文件）。

    根据 git_url 来源分发：
      - cnb.cool 源 → cnb.cool 自身 Gitea API（与原启动器一致，不映射到 GitHub）
      - 其它（github.com 等）→ GitHub compare API
    """
    fetched = Signal(str)
    failed = Signal(str)

    def __init__(self, git_url, owner, repo, base, head, parent=None):
        super().__init__(parent)
        self.git_url = git_url
        self.owner = owner
        self.repo = repo
        self.base = base
        self.head = head

    def run(self):
        try:
            if self.git_url.rstrip("/").startswith("https://cnb.cool/"):
                text = fetch_changelog_cnb(self.owner, self.repo, self.base, self.head)
            else:
                text = fetch_changelog(self.owner, self.repo, self.base, self.head)
            self.fetched.emit(text)
        except Exception as e:
            self.failed.emit(str(e))


def calculate_update_notes(update_notes, current_version, target_version):
    """复刻 PyAppify 的 pyappify.calculate_update_notes：

    从版本列表中取 current → target（含两端）区间内每个版本的 update_note，
    拼接成更新说明。版本列表顺序须与 ``--get-version-list`` 返回一致。
    """
    if not isinstance(update_notes, list):
        return []
    versions = [item for item in update_notes
                if isinstance(item, dict) and item.get("version")]

    def normalize(version):
        return str(version or "").lstrip("v")

    def find_index(version):
        normalized = normalize(version)
        for index, item in enumerate(versions):
            if normalize(item["version"]) == normalized:
                return index
        return None

    target_index = find_index(target_version)
    if target_index is None:
        return []

    current_index = find_index(current_version)
    if current_index is None:
        selected = versions[target_index:]
    else:
        first = min(current_index, target_index)
        last = max(current_index, target_index)
        selected = versions[first:last + 1]

    notes = []
    for item in selected:
        raw = item.get("update_note") or []
        if isinstance(raw, list):
            notes.extend(str(n) for n in raw)
        else:
            notes.append(str(raw))
    return notes


# ---- 有界并发队列：限制同时跑的 GitVersionFetcher 数量 ----
# 借鉴 tubatools 的 SemaphoreSlim(ProcessorCount >= 4 ? 8 : 4)：6 张卡在启动时
# 各自起一个 git 线程会瞬间吃满磁盘 IO 与 CPU，叠加到建页流程上就是启动脉冲。
# 这里上限取 4（本项目每卡只有一次轻量本地 git 调用），多余的排队等空位。
_GIT_MAX_CONCURRENCY = 4
_GIT_ACTIVE = 0
_GIT_QUEUE = []


def _git_pump():
    """尽量把队列里的 worker 放进空闲槽位（有空位就启动一个）。"""
    global _GIT_ACTIVE
    while _GIT_QUEUE and _GIT_ACTIVE < _GIT_MAX_CONCURRENCY:
        w = _GIT_QUEUE.pop(0)
        if w is None:
            continue
        try:
            if w.isRunning():
                continue
            _GIT_ACTIVE += 1
            w.start()
        except Exception:
            _GIT_ACTIVE = max(0, _GIT_ACTIVE - 1)


def _git_start_bounded(worker):
    """有界并发地启动一个 GitVersionFetcher，槽位满则排队。"""
    global _GIT_ACTIVE
    if worker is None:
        return

    def _release(*_args):
        global _GIT_ACTIVE
        _GIT_ACTIVE = max(0, _GIT_ACTIVE - 1)
        _git_pump()

    worker.finished.connect(_release)
    _GIT_QUEUE.append(worker)
    _git_pump()


def _version_cache_path(key):
    """某助手的版本检查结果缓存路径（GitVersionFetcher 每次成功都覆盖写它）。"""
    return os.path.join(LAUNCHER_DIR, "logs", "versions-{}.json".format(key))


def _read_version_cache(path):
    """读上次的版本检查结果，返回 (items 或 None, 距写入的秒数 或 None)。

    有界并发队列把 git fetch 限到 4 路，但 fetch --tags + changelog API 本身
    仍是秒级起步的网络操作 —— 启动时要的其实是「上次检查的结论」，
    先读盘瞬间出徽章，30 分钟内不再打扰网络（stale-while-revalidate）。
    """
    try:
        st = os.stat(path)
        with open(path, "r", encoding="utf-8") as f:
            items = json.load(f)
        if isinstance(items, list) and items:
            import time as _time
            return items, max(0.0, _time.time() - st.st_mtime)
    except Exception:
        pass
    return None, None


def _update_check_ttl():
    """「检查间隔」设置（用户定稿，对齐 Magpie）：缓存多少分钟内可信。

    config.update_check_interval_min，默认 30；下限 5 分钟防误设成 0。
    """
    try:
        raw = _load_cfg_safe().get("update_check_interval_min")
        # 注意别写 `raw or 30`：显式 0 会被当缺省吞掉，永远到不了下限钳制
        v = int(raw) if raw is not None else 30
    except Exception:
        v = 30
    return max(5, v) * 60


class GitVersionFetcher(QThread):
    """后台从各游戏**本地 git 仓库**读取「版本 + 更新说明」列表。

    为什么不用原启动器的 PyAppify ``--get-version-list`` exe API：
    ok-ww / ok-nte 是 Tauri **单实例**应用，该 API 只能在**已运行的实例内部**被处理
    （单实例插件把参数转发给运行中的实例，再由它的 PyAppify 运行时写回 response 文件）。
    从外部 spawn exe 永远进不了这个模式——要么变成 GUI 首实例（弹出原启动器界面），
    要么参数被单实例插件丢弃，导致 response 为空。证据见 ``ok-ww/logs/app.2026-08-20``：
    我们 spawn 的 ok-ww.exe 直接以 ``running with tauri ui`` 启动成完整 GUI，全程无视
    ``--get-version-list`` 参数。

    因此改为直接读本地仓库：tags -> 版本、tag 提交信息 -> 更新说明，
    这正是 PyAppify 自身用的同一份数据（已用 ``git log -1 --format=%B <tag>`` 与原启动器
    ``get_update_notes`` 输出逐字核对一致，如 ok-ww v3.6.4 的 11 条说明完全吻合）。
    不需要 git 在 PATH——优先用 WorkBuddy 自带的 PortableGit（用户机器位于
    ``~/.workbuddy/binaries/PortableGit``），找不到再回退 app.json 缓存。
    只读本地文件、读本地仓库，**绝不启动任何 exe**，因此不会再弹出原启动器。
    """
    fetched = Signal(list)   # list of {version, update_note}
    failed = Signal(str)

    def __init__(self, exe_path, parent=None):
        super().__init__(parent)
        self.exe_path = exe_path

    @staticmethod
    def _find_git():
        import glob, shutil
        base = os.path.join(os.path.expanduser("~"), ".workbuddy",
                            "binaries", "PortableGit", "versions")
        cands = []
        # PortableGit 版本目录：versions/<ver>/mingw64/bin/git.exe
        cands += glob.glob(os.path.join(base, "*", "mingw64", "bin", "git.exe"))
        which = shutil.which("git")
        if which:
            cands.append(which)
        for p in (r"C:\Program Files\Git\bin\git.exe",
                  r"C:\Program Files (x86)\Git\bin\git.exe"):
            if os.path.isfile(p):
                cands.append(p)
        for c in cands:
            if os.path.isfile(c):
                return c
        return None

    def _emit_cached(self, app_json):
        """git 不可用 / 仓库缺失时的兜底：用 app.json 的 available_versions +
        当前版本 update_note，保证下拉框可用、绝不报“获取失败”。"""
        try:
            with open(app_json, "r", encoding="utf-8") as f:
                aj = json.load(f)
            av = aj.get("available_versions") or []
            cur = aj.get("current_version")
            cur_note = aj.get("update_note") or []
            items = []
            for v in av:
                notes = cur_note if v == cur else []
                items.append({"version": v, "update_note": notes})
            if items:
                self.fetched.emit(items)
                return
        except Exception:
            pass
        self.failed.emit("无法读取版本信息（git 不可用且 app.json 缓存缺失）")

    def run(self):
        exe = self.exe_path
        try:
            key = os.path.splitext(os.path.basename(exe))[0]
            app_root = os.path.dirname(exe)
            repo = os.path.join(app_root, "data", "apps", key, "repo")
            app_json = os.path.join(app_root, "data", "apps", key, "app.json")
            git = self._find_git()
            if not git or not os.path.isdir(repo):
                self._emit_cached(app_json)
                return
            # 版本顺序以 app.json 的 available_versions 为准（最新在前），与 get_version_list 一致
            order = []
            try:
                with open(app_json, "r", encoding="utf-8") as f:
                    order = (json.load(f).get("available_versions") or [])
            except Exception:
                order = []
            # 先增量 fetch 新 tags（10 秒超时、失败容忍），避免本地 tag 陈旧漏报新版本。
            # 不用 --depth=1：是 fetch 不是 clone，不裁剪历史，不影响 PyAppify 自己 checkout 旧版本。
            #
            # 多源回退（2026-10-26）：不再只 fetch 写死的 origin。原启动器 repo 的 origin
            # 可能是 CNB 也可能是 GitHub，单一源在国内网络下常超时，漏报新版本。
            # 这里按 origin → 其对偶镜像 的顺序试，任一成功即可，每源仍限 10 秒。
            try:
                rc_o, origin_url, _ = _git_run(
                    git, ["remote", "get-url", "origin"], repo, timeout=15)
                srcs = (_mirror_fetch_sources(origin_url, repo, git)
                        if rc_o == 0 else []) or ["origin"]
                for _src in srcs:
                    _rc, _, _ = _git_run(git, ["fetch", "--tags", _src],
                                         repo, timeout=10)
                    if _rc == 0:
                        break
            except Exception:
                pass
            rc_tag, tags_raw, _ = _git_run(git, ["tag"], repo, timeout=30)
            if rc_tag != 0:
                self._emit_cached(app_json)
                return
            tags = [t.strip() for t in tags_raw.splitlines() if t.strip()]
            tag_set = set(tags)
            ordered = [v for v in order if v in tag_set]
            extra = [t for t in tags if t not in set(ordered)]
            ordered += sorted(extra, reverse=True)   # 仓库有但 app.json 未列的，按版本倒序补在后面
            # 优先用 GitHub releases API 的 release body（作者手工编辑的简洁更新日志）；
            # 拉失败 / dict 为 None / dict 没这个 tag → fallback 到 git log -1 --format=%B <tag>。
            # 见 parse_release_changelog / fetch_release_changelogs 注释：squash merge 会把累积
            # commit 全堆到 tag commit message 里，跟 release 页的简洁 changelog 对不上。
            changelog_map = None
            gh_repo = GITHUB_RELEASE_REPO.get(key)
            if gh_repo:
                changelog_map = fetch_release_changelogs(key, gh_repo[0], gh_repo[1])
            items = []
            for v in ordered:
                notes = changelog_map.get(v) if changelog_map else None
                if not notes:
                    _rc, msg_out, _ = _git_run(git, ["log", "-1", "--format=%B", v],
                                               repo, timeout=20)
                    if _rc != 0:
                        notes = []
                    else:
                        notes = [ln.strip() for ln in msg_out.splitlines()
                                 if ln.strip()]
                items.append({"version": v, "update_note": notes})
            if not items:
                self._emit_cached(app_json)
                return
            # 落盘一份原始结果（覆盖写），方便核对，也便于排查与 git 上游的差异
            try:
                _ld = os.path.join(LAUNCHER_DIR, "logs")
                os.makedirs(_ld, exist_ok=True)
                with open(os.path.join(_ld, "versions-{}.json".format(key)),
                          "w", encoding="utf-8") as _f:
                    json.dump(items, _f, ensure_ascii=False, indent=1)
            except Exception:
                pass
            self.fetched.emit(items)
        except Exception as e:
            self.failed.emit(str(e))


def parse_release_changelog(body):
    """从 GitHub release body 提取「更新日志」段，过滤掉下载说明/镜像链接等无关段落。

    body 形如：
        ### 更新日志 v3.6.5 -> v3.6.6-beta.1:
          * fix(workshop): sanitize team URLs ... (ok-oldking)
        ### 下载包说明
          * [ok-ww-win32-China-setup.exe](...)

    只返回首个「### 更新日志」段下的非空行列表，便于与 git log 输出格式对齐。
    """
    if not body:
        return []
    out, in_log = [], False
    for ln in body.splitlines():
        s = ln.strip()
        if not in_log:
            if s.startswith("### 更新日志"):
                in_log = True
            continue
        if s.startswith("### "):
            break
        out.append(ln.rstrip())
    while out and not out[0].strip():
        out.pop(0)
    while out and not out[-1].strip():
        out.pop()
    return out


def fetch_release_changelogs(key, owner, repo):
    """拉 GitHub releases list API，按 tag_name → 解析后的 changelog 列表 建 dict。

    带本地文件缓存（TTL=RELEASE_CACHE_TTL=30 分钟），避免未登录 60 次/小时限流。
    - 缓存命中未过期 → 直接返回缓存的 dict，零 API 请求；
    - 打 list API 成功 → 解析所有 release body，写回缓存；
    - 失败（网络/限流/解析）→ 用旧缓存兜底，没有就返回 None（调用方 fallback 到 git log）。

    返回 dict 形如 {"v3.6.6-beta.1": ["* fix(workshop): ..."]}；None 表示完全失败。
    """
    cache_file = os.path.join(LAUNCHER_CACHE_DIR, f"changelogs_{owner}_{repo}.json")
    os.makedirs(LAUNCHER_CACHE_DIR, exist_ok=True)
    # 1) 缓存命中（带 _fetched_at TTL）
    if os.path.isfile(cache_file):
        try:
            cached = json.load(open(cache_file, encoding="utf-8"))
            ts = cached.get("_fetched_at", 0)
            if (time.time() - ts) < RELEASE_CACHE_TTL:
                return cached.get("map", {}) or {}
        except Exception:
            pass
    # 2) 打 list API（per_page=100，覆盖最近所有 release）
    api = f"https://api.github.com/repos/{owner}/{repo}/releases?per_page=100"
    req = urllib.request.Request(api, headers={"User-Agent": "WorkBuddy-OKLauncher"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read().decode())
    except Exception:
        # 失败兜底：用旧缓存
        if os.path.isfile(cache_file):
            try:
                cached = json.load(open(cache_file, encoding="utf-8"))
                return cached.get("map", {}) or {}
            except Exception:
                pass
        return None
    out = {}
    for rel in data or []:
        tag = rel.get("tag_name", "")
        body = rel.get("body", "")
        parsed = parse_release_changelog(body)
        if tag and parsed:
            out[tag] = parsed
    # 3) 写回缓存（即便空 map 也写，避免每启动器都重打 API）
    try:
        with open(cache_file, "w", encoding="utf-8") as f:
            json.dump({"_fetched_at": time.time(), "map": out},
                      f, ensure_ascii=False)
    except Exception:
        pass
    return out


# 进度行里出现这些字样时，说明**只有已下载量、没有总量**（dulwich 的 Receiving 阶段
# 就是这样：`Receiving objects: 3.20 MiB | 1.10 MiB/s`，见 dulwich/client.py:1177），
# 算不出真实百分比 → UI 显示忙碌态，而不是编一个假的百分比。
_PROGRESS_BUSY_RE = re.compile(
    r"(Receiving objects|Compressing objects|Counting objects)", re.I)


def parse_git_progress(line):
    """从 dulwich / git 进度文本解析出 (百分比, 状态文字)。解析不出返回 -1。

    2026-10-27 修复（用户反馈「进度条 100% 了，下面还在跑 generating index: 1365/1366，
    这进度是假的吧」）：

    dulwich 一次 fetch 会输出**两种格式**的进度：
      ① `Receiving objects: 87% (1200/1380), 3.2 MiB | 1.1 MiB/s`  ← 带百分号
      ② `generating index: 1365/1366`                              ← **只有分数，没有百分号**
           （见 dulwich/object_store.py:2136，接收完 pack 后建索引的阶段）

    旧实现只认 ``(\\d+)%``，于是 ② 全解析成 -1。而 UI 层遇到 -1 只改文字、
    **不动进度条**，结果进度条停在接收阶段的 100%，文字却还在涨 —— 看起来像造假。

    但光把 ② 直接换算成百分比也不够：那样进度条会从 100% **掉回 0% 再涨到 99%**，
    倒退更让人困惑。所以这里做**阶段分段映射**，保证单调递增：

        阶段                    进度条区间    说明
        Counting / Compressing  0 ~ 10      服务端准备（dulwich 一般没有）
        Receiving objects       10 ~ 85      真正在下载 pack（最耗时）
        Resolving deltas        85 ~ 90
        generating index        90 ~ 99      接收完建索引（用户截图正是在这一段）
        Updating files / 完成   99 ~ 100     写工作区
        认不出的行              -1           UI 只更新文字，不动进度条

    各阶段的百分号/分数在本区间内做线性插值，因此整体仍是一路向上。
    """
    if isinstance(line, bytes):
        line = line.decode("utf-8", "replace")
    text = (line or "").strip()
    raw = line or ""
    # 阶段重置标记：ensure_mirror 用单参 bytes 回调（与 dulwich 进度回调同协议），
    # 发 "phase: <说明>"。两参调用会让 MirrorUpdater._on_progress 直接 TypeError
    #（实机报错：takes 2 positional arguments but 3 were given）。
    if text.startswith("phase:"):
        return -2, text[6:].strip()

    def _lerp(lo, hi, cur, total):
        """把 cur/total 线性映射到 [lo, hi] 区间（含端点收边）。"""
        if total <= 0:
            return lo
        cur = max(0, min(cur, total))
        return int(lo + (hi - lo) * cur / total)

    def _local_pct():
        """取本行自带的进度：优先百分号，其次纯分数。返回 (cur, total) 或 None。"""
        # ① 百分号形式
        m = re.search(r"(\d+)%", raw)
        if m:
            return int(m.group(1)), 100
        # ② 分数形式。必须排除速率串（`1/2 MiB`、`3/4 files/s` 之类）：
        #    真正的进度行形如 `generating index: 1365/1366`，
        #    数字后直接是行尾/`\r`/逗号，不会紧跟单位。
        m = re.search(r"(?<![\d.])(\d+)\s*/\s*(\d+)(?![\d.])\s*(?:$|[\r,;)])", raw)
        if m:
            cur, total = int(m.group(1)), int(m.group(2))
            if total > 0 and 0 <= cur <= total:
                return cur, total
        return None

    low = text.lower()
    local = _local_pct()

    # ---- 按阶段映射到单调区间 ----
    if "generating index" in low:
        # 接收已完成，正在建索引（用户截图卡在这一段）
        if local:
            return _lerp(90, 99, *local), text
        return 90, text
    if "updating files" in low or "checkout" in low or "writing" in low:
        if local:
            return _lerp(99, 100, *local), text
        return 99, text
    if "resolving deltas" in low:
        if local:
            return _lerp(85, 90, *local), text
        return 85, text
    if "receiving" in low:
        if local:
            return _lerp(10, 85, *local), text
        # 无总量（dulwich 实时只报 MiB 与速率）→ -1，UI 走忙碌态，
        # 绝不硬编一个 10% 假装有进度
        return -1, text
    if "compressing" in low:
        # Counting → Compressing → Receiving 是 dulwich 的实际顺序，
        # 三段首尾必须严丝合缝，否则中间会倒退（测试守着单调性）：
        #   Counting [0,5] → Compressing [5,10] → Receiving [10,85]
        if local:
            return _lerp(5, 10, *local), text
        return -1, text
    if "counting" in low:
        if local:
            return _lerp(0, 5, *local), text
        return -1, text

    # ---- 认不出的行：只给百分比（若有），不做阶段映射 ----
    if local:
        cur, total = local
        return max(0, min(100, _lerp(0, 100, cur, total))), text
    return -1, text


def _mirror_fetch_sources(git_url, repo_dir, git):
    """镜像仓库更新时可取的远端地址列表（按优先级，已去重）。

    2026-10-26 修复（「下拉框显示 v3.7.11、点更新却报 pathspec 不匹配」）：
    原来 checkout 前只 fetch 写死的 `origin`，而镜像仓库当年是用 **GitHub** URL
    clone 的，于是 origin 恒指向 GitHub。可用户的 profile（China）git_url 是
    **CNB 镜像**——结果「检查更新」走 CNB（国内通）、「实际下载」走 GitHub（常超时），
    两条路错位：tag 拉不下来，checkout 就报 pathspec 不匹配。

    现在以 profile 的 git_url 为准，把 origin 也列进来做双源回退，任一成功即可。

    ⚠ **排序原则：已知可靠的排前，推导出来的排最后。**
    CNB 镜像名不一定与 GitHub 同名（ok-ww 就是 `ok-ww-update` → `ok-ww-update2`），
    `_github_to_cnb` 推出来的地址是**猜的**，可能不存在。实测访问不存在的 CNB 仓库
    会触发 Git Credential Manager 弹窗（见 `_git_no_prompt_env`），虽然我们已经
    禁用了凭据提示让它快速失败，但把猜测源排前面纯属浪费一轮超时。
    """
    known = []
    guesses = []

    def _add(bucket, u):
        u = (u or "").strip()
        if u and u not in known and u not in guesses:
            bucket.append(u)

    _add(known, git_url)                    # ① profile 指定的源（权威，来自 app.json）
    origin = ""
    if git and os.path.isdir(os.path.join(repo_dir, ".git")):
        try:
            rc, origin, _ = _git_run(git, ["remote", "get-url", "origin"],
                                     repo_dir, timeout=15)
            if rc != 0:
                origin = ""
        except Exception:
            origin = ""
    _add(known, origin)                     # ② 镜像仓库当初 clone 用的源
    # ③④ 兜底：把已知源换到对偶站点试（名字可能不同，失败就跳过）
    for u in list(known):
        _add(guesses, _github_to_cnb(u))
    return known + guesses


def ensure_mirror(key, git_url, target_tag=None, progress_cb=None):
    """在 LAUNCHER_REPOS_DIR/<key> 维护一份独立镜像仓库。

    只写启动器自己的目录，原启动器的 repo/working/app.json 完全不碰。
    首次 clone，之后增量 fetch；可选 checkout 到 target_tag。返回本地仓库目录。
    """
    repo_dir = os.path.join(REPOS_DIR, key)
    os.makedirs(repo_dir, exist_ok=True)
    from dulwich import porcelain
    from dulwich.repo import Repo
    from dulwich.client import get_transport_and_path

    if not os.path.isdir(os.path.join(repo_dir, ".git")):
        if progress_cb:
            progress_cb("phase: 首次克隆镜像仓库…".encode("utf-8"))
        porcelain.clone(git_url, repo_dir, progress=progress_cb)
    else:
        repo = Repo(repo_dir)
        try:
            client, path = get_transport_and_path(git_url)
            if progress_cb:
                progress_cb("phase: 从镜像增量拉取新版本…".encode("utf-8"))
            client.fetch(path, repo, progress=progress_cb)
        except Exception:
            # 增量 fetch 失败不致命：本地已有旧镜像，仍可 checkout 已有 tag
            pass
    if target_tag:
        # 2026-09-07 修复（「app.json 写 v3.6.7、实际代码还是 v3.6.4」假版本号事故的
        # 另一半根因）：dulwich 的 porcelain.checkout 对 **tag 名** 支持有坑，常常静默
        # 失败——实测表现为 .git 有 146MB、工作区却 0 个文件。而原来的
        # `except Exception: pass` 把失败吞掉，函数照常返回，调用方以为已经切到目标版本，
        # 于是后面 _sync_repo_to_working 同步 0 个文件、app.json 却被写成目标版本。
        #
        # 现改为：
        #   ① 优先用系统 git（PortableGit，_find_git 已验证可用）——对 tag/checkout 语义最可靠
        #   ② 拿不到 git 才回退 dulwich
        #   ③ 无论走哪条路，**失败必须抛异常**，让 MirrorUpdater.failed 把错误显示给用户，
        #      绝不静默返回（静默 = 后面同步 0 文件 = 写假版本号）
        git = None
        try:
            git = GitVersionFetcher._find_git()
        except Exception:
            git = None
        if git:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            # 先确保目标 tag 在本地（clone 时未必把 tag 带全）。
            # 多源顺序尝试：profile 的 git_url → 其 CNB 镜像 → 仓库 origin → origin 的 CNB，
            # 见 _mirror_fetch_sources 注释（只 fetch "origin" 会让 CNB profile 走 GitHub）。
            #
            # 每个源 45 秒上限：源最多 4 个，单源 60s × 4 = 4 分钟会把用户晾死；
            # 而且「拉不下来」通常是秒级超时，不是慢，拖长没意义。
            fetch_errs = []
            for src in _mirror_fetch_sources(git_url, repo_dir, git):
                if progress_cb:
                    progress_cb(("phase: 从 %s 拉取标签…"
                                 % src.split("//")[-1][:44]).encode("utf-8"))
                rc, _, ferr = _git_run(git, ["fetch", "--tags", src],
                                       repo_dir, timeout=45)
                if rc == 0:
                    break
                fetch_errs.append("%s\n      %s" % (src, ferr or "失败"))
            # 全部源都失败也不致命：本地可能已有这个 tag，交给下面的 checkout 判定
            if progress_cb:
                progress_cb(("phase: 切换到目标版本 %s …"
                             % target_tag).encode("utf-8"))
            rc, _, cerr = _git_run(git, ["checkout", "-f", target_tag],
                                   repo_dir, timeout=60)
            if rc != 0:
                err = cerr
                # fetch 全挂时把远端原因一并带上，否则用户只看到 pathspec 不匹配，
                # 会以为是「没有这个版本」，而真凶其实是拉不下来（见 2026-10-26）
                if fetch_errs:
                    err = "从以下远端拉取新版本均失败：\n  %s\n\n本地 checkout 错误：%s" % (
                        "\n  ".join(fetch_errs), err)
                raise RuntimeError(
                    f"切换到目标版本 {target_tag} 失败：{err}\n"
                    f"仓库：{repo_dir}\n"
                    f"已中止更新，不会修改版本号。"
                )
        else:
            # 无系统 git 时回退 dulwich；这里不 try/except，失败即抛出，同样不静默
            repo = Repo(repo_dir)
            porcelain.checkout(repo, target_tag, force=True)
    return repo_dir


def _probe_url(url, timeout=4):
    """对单个候选下载源做「零流量探测」，返回 (ok, latency_s, content_length)。

    ok=False 表示超时 / 非 200/206 / 连不上，调用方直接跳过。

    零流量策略（彻底消除「下完了又下」的 bug）：
    1) 优先 HEAD 请求——只收响应头，完全不收 body，零字节浪费；
    2) 若源不支持 HEAD（返回 405/400 等），回退 Range: bytes=0-0 且只读 1 字节即断，
       最多白收 1 个 TCP 窗口（约几十 KB），远小于旧逻辑（旧逻辑 Range 0-131071 会
       把不支持 Range 的源整个文件推过来，等于每次测速白下完整安装包）。
    排序以「延迟最低」为准（就近 CDN 即最快），不再用实测吞吐。
    """
    # 1) HEAD：零 body
    try:
        req = urllib.request.Request(
            url, method="HEAD",
            headers={"User-Agent": "WorkBuddy-OKLauncher"},
        )
        t0 = time.time()
        with urllib.request.urlopen(req, timeout=timeout) as r:
            if r.status not in (200, 206):
                raise urllib.error.HTTPError(url, r.status, "head", r.headers, None)
            latency = time.time() - t0
            cl = int(r.headers.get("Content-Length") or 0)
            return (True, latency, cl)
    except urllib.error.HTTPError:
        # 2) 回退 Range 0-0（极少数只支持 GET 的源）
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "WorkBuddy-OKLauncher",
                    "Range": "bytes=0-0",
                },
            )
            t0 = time.time()
            with urllib.request.urlopen(req, timeout=timeout) as r:
                if r.status not in (200, 206):
                    return (False, 999.0, 0)
                r.read(1)  # 只读 1 字节即断
                latency = time.time() - t0
                cl = int(r.headers.get("Content-Length") or 0)
                return (True, latency, cl)
        except Exception:
            return (False, 999.0, 0)
    except Exception:
        return (False, 999.0, 0)


# ===== Mirror酱（MirrorChyan）加速源 =====
# 官方 API：GET https://mirrorchyan.com/api/resources/{rid}/latest
#   ?os=win&arch=x64&channel=stable&cdk=<CDK>&user_agent=<来源标识>&current_version=<当前版本>
# 成功返回 {code:0, data:{version_name, url, release_note}}，其中 url 是带时效的直链。
#
# 关键行为（对接时必须知道，否则会误判）：
#   - 没填 CDK / CDK 无效 / 该 rid 不存在 / 无新版本 → code!=0 或 data.url 为空
#     → 统一返回 None，让调用方回退万载云 / cnb / GitHub 直链，绝不因此报错
#   - 官方文档明确：即使不填 CDK 也建议用它查版本（连通性比 GitHub 好），
#     只是不返回加速直链。所以「查版本」和「拿直链」要分开用。
MIRRORCHYAN_API = "https://mirrorchyan.com/api/resources/{rid}/latest"

# 各项目在 Mirror酱 的资源 ID（rid），取自各项目官方 README 链接里带的 rid。
# 用户可在 config.json 的 mirrorchyan_res_ids 里覆盖或补充（例如给启动器自己配一个）。
# 注意：rid 不一定等于 launcher 的 key（如鸣潮 key=ok-ww 但 rid=okww）。
MIRRORCHYAN_RIDS = {
    "ok-nte": "ok-nte",
    "ok-ww": "okww",
    "ok-end-field": "ok-end-field",
}


def _load_cfg_safe():
    """读 config.json，任何异常都返回 {}（供下载源这类「可有可无」的配置用）。"""
    try:
        with open(os.path.join(LAUNCHER_DIR, "config.json"), "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_cfg_file(cfg):
    """config.json 全量写回（_load_cfg_safe 的对偶）。返回是否成功。"""
    try:
        with open(os.path.join(LAUNCHER_DIR, "config.json"), "w",
                  encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        return True
    except Exception:
        return False


def _human_size(nbytes):
    """字节数 → 「49.6 GB / 853.7 GB」这类可读串（保留 1 位小数，二进制单位）。"""
    try:
        n = float(nbytes)
    except Exception:
        return "未知"
    step = 1024.0
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < step or unit == "TB":
            return ("%.0f %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= step
    return "未知"


def _drive_space_text(path):
    """取 path 所在磁盘的「可用 / 总空间」，失败返回占位文案。

    用 ctypes 走 Win32 GetDiskFreeSpaceExW，与本项目其它进程/磁盘调用风格一致；
    不引入新依赖，且 UNC / 未就绪盘（如光驱）不会抛异常卡 UI。
    """
    try:
        p = os.path.abspath(path or ".")
        # 取盘符根（如 D:\），网络路径退化为原样传给 API
        drive = os.path.splitdrive(p)[0]
        if drive and not drive.endswith(("\\", "/")):
            drive += "\\"
        target = drive or p
        free = ctypes.c_ulonglong()
        total = ctypes.c_ulonglong()
        ok = ctypes.windll.kernel32.GetDiskFreeSpaceExW(
            ctypes.c_wchar_p(target), None, ctypes.byref(total), ctypes.byref(free))
        if not ok:
            return "空间未知"
        return "%s 可用 / %s 总空间" % (_human_size(free.value), _human_size(total.value))
    except Exception:
        return "空间未知"


def _drive_display_name(path):
    """把路径显示成「本地磁盘 (D:)」这种形态（TapTap 风格），失败退回原路径。"""
    try:
        drive = os.path.splitdrive(os.path.abspath(path or ""))[0]
        if not drive:
            return path or ""
        letter = drive.rstrip(":\\/").upper()
        kind = "本地磁盘"
        try:
            # 4=DRIVE_REMOVABLE(可移动/U盘) 2=DRIVE_REMOVABLE 也含 U 盘；5=DRIVE_CDROM
            t = ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(drive + "\\"))
            if t == 5:
                kind = "光盘驱动器"
            elif t in (2, 3):
                # 2/3 可能是 U 盘或固定盘，用容量粗分不可靠，统一叫本地磁盘
                kind = "本地磁盘"
            elif t == 4:
                kind = "网络驱动器"
            elif t == 6:
                kind = "内存盘"
        except Exception:
            pass
        return "%s (%s:)" % (kind, letter)
    except Exception:
        return path or ""


def _resolve_install_root(raw):
    """把 config 里的 install_root 规范成绝对路径（兼容正斜杠、相对值）。"""
    txt = str(raw or "").strip()
    if not txt:
        return ""
    return os.path.abspath(txt.replace("/", os.sep))


def mirrorchyan_rid_for(key):
    """取某项目在 Mirror酱 的 rid。

    优先级：config.json 的 mirrorchyan_res_ids[key] > 内置 MIRRORCHYAN_RIDS > ""
    返回 "" 表示未配置，调用方应跳过 Mirror酱 候选源。
    """
    try:
        cfg = _load_cfg_safe()
    except Exception:
        cfg = {}
    override = cfg.get("mirrorchyan_res_ids") or {}
    if isinstance(override, dict):
        rid = str(override.get(key) or "").strip()
        if rid:
            return rid
    return MIRRORCHYAN_RIDS.get(key, "")


# ===== 首次安装：官方安装包定位 / 下载 / 装后搜索 =====

def _cfg_path():
    return os.path.join(LAUNCHER_DIR, "config.json")


# ===== 遥测：首次启动时问一次（折中方案，不自作主张也不藏起来）=====
# 为什么不默认开：默认开=替用户同意，一旦被发现就是信任崩塌（README 里
#   "遥测默认关闭"曾经是卖点，不能偷偷改）。
# 为什么不默认关：默认关的话数据几乎为零，作者永远不知道用户遇到什么崩溃。
# 所以学 tubatools 的做法：**首次启动弹一次**，把"发什么/不发什么"讲清楚，
#   用户点完就记住，之后不再打扰；想改随时能在设置页改。
TELEMETRY_ASKED_KEY = "telemetry_asked"


def telemetry_choice_pending():
    """是否还没问过用户（首次启动）。已问过返回 False。"""
    try:
        cfg = _load_cfg_safe()
        return not bool(cfg.get(TELEMETRY_ASKED_KEY))
    except Exception:
        return False


def save_telemetry_choice(enabled, ping=None):
    """记住用户的选择（写 config.json），并标记"已问过"。"""
    try:
        path = _cfg_path()
        try:
            with open(path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
        except Exception:
            cfg = {}
        t = cfg.get("telemetry")
        if not isinstance(t, dict):
            t = {}
        t["enabled"] = bool(enabled)
        if ping is not None:
            t["ping"] = bool(ping)
        elif enabled:
            # 只同意错误上报、没说统计 → 按"同意"处理日活计数
            t.setdefault("ping", True)
        t.setdefault("endpoint", TELEMETRY_DEFAULT_ENDPOINT)
        cfg["telemetry"] = t
        cfg[TELEMETRY_ASKED_KEY] = True
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        return True
    except Exception:
        return False


def _save_app_field(key, field, value):
    """把某个 app 的字段写回 config.json（exe / installed_version / …）。

    注意：exe 这类路径统一存正斜杠；版本号原样存。
    """
    try:
        with open(_cfg_path(), "r", encoding="utf-8") as f:
            cfg = json.load(f)
        hit = False
        for a in cfg.get("apps", []):
            if a.get("key") == key:
                a[field] = str(value).replace("\\", "/")
                hit = True
                break
        if not hit:
            return False
        with open(_cfg_path(), "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        return True
    except Exception:
        return False


def _save_app_exe(key, exe_path):
    """写回 exe 路径。

    为什么必须写回：config 里的 exe 是**预置**路径，而安装包装到哪由用户决定
    （一条龙可能装 D:\\DZZZ-OD，也可能装别的盘）。不落盘的话，这次能认出来，
    下次启动卡片又变回「未安装」——等于白装一次。
    """
    return _save_app_field(key, "exe", exe_path)


def _pick_installer(rels, pattern):
    """在 releases 列表里找最新**正式版**中匹配 glob 的安装包 → (url, name)。"""
    for rel in rels:
        if rel.get("prerelease") or rel.get("draft"):
            continue
        for a in (rel.get("assets") or []):
            name = a.get("name", "")
            if not fnmatch.fnmatch(name, pattern):
                continue
            # CNB 同时存在拼错的 brower_download_url 与正确的 browser_download_url；
            # 另有 url 字段指向 api.cnb.cool（未授权会 401），不能用。
            url = (a.get("browser_download_url")
                   or a.get("brower_download_url") or "")
            if url:
                return (url, name)
    return ("", "")


def _cnb_releases(owner, repo):
    """从 CNB 镜像拉 releases 列表。没有镜像 / 网络异常都返回 []（不抛）。

    CNB 是 Gitea 兼容的国内镜像，实测一条龙在 CNB 上的安装包与 GitHub **字节一致**
    （v2.5.2 Installer.exe = 102027760 字节），国内下载快得多，所以优先用它。
    注意：不是每个仓库都有 CNB 镜像（奇想盒就没有），所以必须能优雅回退。
    """
    try:
        req = urllib.request.Request(
            "https://cnb.cool/%s/%s/-/releases" % (owner, repo),
            headers={"User-Agent": "OKLauncher/%s" % APP_VERSION,
                     "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=25) as r:
            data = json.loads(r.read().decode("utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _resolve_installer_asset(repo_tuple):
    """取安装包下载地址：CNB 镜像优先（国内快），没有则回退 GitHub。

    返回 (下载URL, 文件名)；都找不到返回 ("", "")。
    """
    owner, repo, pattern = repo_tuple

    # CNB 优先。这里再包一层 try 是刻意的：镜像源挂了绝不能连累 GitHub 兜底，
    # 不能只靠 _cnb_releases 内部自己吞异常（那是它的事，这里是调用方该守的边界）。
    try:
        cnb = _cnb_releases(owner, repo)
    except Exception:
        cnb = []
    if cnb:
        url, name = _pick_installer(cnb, pattern)
        if url:
            return (url, name)

    try:
        req = urllib.request.Request(
            "https://api.github.com/repos/%s/%s/releases?per_page=10"
            % (owner, repo),
            headers={"User-Agent": "OKLauncher/%s" % APP_VERSION,
                     "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            rels = json.loads(r.read().decode("utf-8"))
    except Exception:
        return ("", "")
    return _pick_installer(rels, pattern)


# ===== zip 分发型应用（如 MaaEnd 终末地小助手）=====
# 这类程序发布的是 **zip 压缩包**（无安装器、解压后也不是 git 仓库），
# 所以一条龙那套 git fetch/pull 的更新路线在它身上用不了，
# 必须走「release 拉资产 → 下载 zip → 解压到安装目录」这条路。

def _resolve_release_asset(repo, glob, cnb_first=True):
    """取最新**正式版** release 里匹配 glob 的资产 → (url, name, tag)。

    repo 形如 "MaaEnd/MaaEnd"。CNB 镜像优先（国内快），无镜像回退 GitHub。
    找不到返回 ("", "", "")。
    """
    owner, name = (repo.split("/", 1) + [""])[:2]
    if not (owner and name):
        return ("", "", "")
    if cnb_first:
        try:
            cnb = _cnb_releases(owner, name)
        except Exception:
            cnb = []
        for rel in cnb:
            if rel.get("prerelease") or rel.get("draft"):
                continue
            for a in (rel.get("assets") or []):
                if fnmatch.fnmatch(a.get("name", ""), glob):
                    u = (a.get("browser_download_url")
                         or a.get("brower_download_url") or "")
                    if u:
                        return (u, a.get("name", ""), rel.get("tag_name", ""))
    try:
        req = urllib.request.Request(
            "https://api.github.com/repos/%s/%s/releases?per_page=10"
            % (owner, name),
            headers={"User-Agent": "OKLauncher/%s" % APP_VERSION,
                     "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            rels = json.loads(r.read().decode("utf-8"))
    except Exception:
        return ("", "", "")
    for rel in rels:
        if rel.get("prerelease") or rel.get("draft"):
            continue
        for a in (rel.get("assets") or []):
            if fnmatch.fnmatch(a.get("name", ""), glob):
                u = a.get("browser_download_url") or ""
                if u:
                    return (u, a.get("name", ""), rel.get("tag_name", ""))
    return ("", "", "")


def _zipapp_version(app):
    """zip 分发型应用的**已安装版本**。

    优先级：config 里我们写回的 installed_version > exe 的版本资源 > ""。
    刚解压完还没跑过检查时，installed_version 就是安装时写入的那个 tag。
    """
    v = str(app.get("installed_version") or "").strip()
    if v:
        return v
    exe = app.get("exe", "") or ""
    if exe and os.path.isfile(exe):
        try:
            v = _exe_file_version(exe) or ""
        except Exception:
            v = ""
    return v or ""


def _pick_main_exe(dirpath, key=""):
    """在安装目录里挑主程序 exe。

    发布包里的 exe 名字我们不该猜（MaaEnd 到底是 MaaEnd.exe 还是 MaaPiCli.exe
    取决于上游打包），所以装完后**实际扫一遍**：优先名字带 key/应用名的，
    否则根目录只有一个 exe 就用它，再否则按名字排序取第一个。
    """
    try:
        exes = [f for f in sorted(os.listdir(dirpath))
                if f.lower().endswith(".exe") and
                os.path.isfile(os.path.join(dirpath, f))]
    except OSError:
        return ""
    if not exes:
        return ""
    k = (key or "").lower().replace("-", "")
    for f in exes:
        if k and k in f.lower().replace("-", "").replace(" ", ""):
            return os.path.join(dirpath, f)
    if len(exes) == 1:
        return os.path.join(dirpath, exes[0])
    return os.path.join(dirpath, exes[0])


def _remote_content_length(url, timeout=30):
    """HEAD 拿远端文件大小；失败返回 None（不能因为探测失败就中断下载）。"""
    try:
        req = urllib.request.Request(
            url, method="HEAD",
            headers={"User-Agent": "OKLauncher/%s" % APP_VERSION})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            n = int(r.headers.get("Content-Length") or 0)
            return n or None
    except Exception:
        return None


def _download_chunked(url, dest, ctl, timeout=1800, chunk=65536):
    """（外层）处理 416 Range Not Satisfiable。

    典型场景：上次下载到 ~100% 时程序被关掉，临时 zip 留在盘上；
    再点安装带着它的尺寸去续传 → Range 起点不小于服务端文件大小 → 416。
    处理：本地大小 == 远端大小 → 其实已经下完整了，直接当下载完成
    （省得重下几百 MB）；否则删掉残留从头下（只重试一次，防死循环）。
    """
    last = ("error", "")
    for attempt in range(2):
        st, msg = _download_chunked_once(url, dest, ctl, timeout, chunk)
        if st != "error" or "416" not in str(msg):
            return (st, msg)
        last = (st, msg)
        local = os.path.getsize(dest) if os.path.isfile(dest) else -1
        remote = _remote_content_length(url)
        if remote and local == remote:
            return ("done", "")
        try:
            if os.path.isfile(dest):
                os.remove(dest)
        except OSError:
            pass
    return last


def _download_chunked_once(url, dest, ctl, timeout=1800, chunk=65536):
    """分块下载，支持**暂停续传**与**取消**。

    ctl 是控制器（一般是 worker），需提供：
        is_cancelled() / is_paused() / wait_resume() / on_bytes(done, total)

    续传靠 Range 头：暂停时保留已下部分，继续时带 `Range: bytes=<已下>-` 请求；
    服务端返回 206 就接着写，返回 200 说明不支持续传（或首次下载）则从头写。

    返回 (status, msg)：
        done      下载完成
        paused    被暂停（已下部分保留在 dest，可续传）
        cancelled 被取消（dest 已删除）
        error     失败，msg 为原因
    """
    try:
        done = os.path.getsize(dest) if os.path.isfile(dest) else 0
        headers = {"User-Agent": "OKLauncher/%s" % APP_VERSION}
        mode = "wb"
        if done > 0:
            headers["Range"] = "bytes=%d-" % done
            mode = "ab"

        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            # 状态码：某些响应包装/测试替身没有 status/getcode，取不到就按 200 处理
            # （不能因此抛异常中断下载——这只是"无法判断是否续传"，不是下载失败）
            try:
                code = getattr(r, "status", None)
                if code is None:
                    code = r.getcode() if hasattr(r, "getcode") else 200
            except Exception:
                code = 200
            try:
                total = int(r.headers.get("Content-Length") or 0)
            except Exception:
                total = 0

            if code == 206:
                pass                    # 续传，保留已下部分
            elif code == 200:
                done = 0                # 不支持 Range 或首次：从头写
                mode = "wb"
            else:
                return ("error", "HTTP %s" % code)

            with open(dest, mode) as f:
                while True:
                    if ctl.is_cancelled():
                        return ("cancelled", "")
                    if ctl.is_paused():
                        return ("paused", "")
                    buf = r.read(chunk)
                    if not buf:
                        return ("done", "")
                    f.write(buf)
                    done += len(buf)
                    try:
                        ctl.on_bytes(done, total)
                    except Exception:
                        pass
    except Exception as e:
        return ("error", str(e) or "下载失败")


def _extract_zip_flat(zip_path, dest, preserve_dirs=None):
    """把 zip 解压到 dest，若包内只有一层顶层目录则**摊平**（不嵌套一层）。

    安全：过滤掉 ../ 这类穿越路径的成员。
    preserve_dirs：这些目录名解压时**保留原有内容**（用户的配置/缓存），
    默认只保 "config"——发布包覆盖写会把用户设置冲掉，这是 zip 更新最大的坑。
    """
    preserve = set(preserve_dirs or ["config"])
    try:
        os.makedirs(dest, exist_ok=True)
    except OSError:
        return False

    tmp = dest + "_unpack_tmp"
    try:
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(tmp)
        with zipfile.ZipFile(zip_path) as zf:
            for m in zf.infolist():
                n = m.filename.replace("\\", "/")
                if n.startswith("/") or ".." in n.split("/"):
                    continue        # 路径穿越防护
                zf.extract(m, tmp)
        # 顶层若只有一个目录且里面才是内容 → 摊平
        entries = os.listdir(tmp)
        src = tmp
        if len(entries) == 1 and os.path.isdir(os.path.join(tmp, entries[0])):
            src = os.path.join(tmp, entries[0])
        for item in os.listdir(src):
            s = os.path.join(src, item)
            d = os.path.join(dest, item)
            if os.path.isdir(s):
                if item.lower() in {p.lower() for p in preserve} and os.path.isdir(d):
                    continue        # 保留用户配置目录
                if os.path.isdir(d):
                    shutil.rmtree(d, ignore_errors=True)
                shutil.copytree(s, d)
            else:
                shutil.copy2(s, d)
        return True
    except Exception:
        return False
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _search_installed_exe(app, extra_dirs=None):
    """在常见位置按 exe 基名搜索已安装的程序。

    装完必须**实际搜索**：官方安装包把程序放哪我们说了不算，
    只信 config 预置路径的话，装到别处就会漏判成「未安装」。
    只扫根目录一层 + 每种子目录一层，不做全盘遍历（避免卡死）。
    """
    base = os.path.basename(app.get("exe", "") or "")
    if not base:
        return ""

    roots = []
    cfg_exe = app.get("exe", "") or ""
    if cfg_exe:
        roots.append(os.path.dirname(cfg_exe))              # 预置路径优先
    try:
        root = str(_load_cfg_safe().get("install_root") or "").strip()
        if root:
            roots.append(root.replace("/", os.sep))
    except Exception:
        pass
    for env in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        d = os.environ.get(env)
        if d:
            roots.append(os.path.join(d, "Programs")
                         if env == "LOCALAPPDATA" else d)
    for drv in ("D:\\", "C:\\"):
        roots.append(drv)
    roots.extend(extra_dirs or [])

    seen = set()
    for rt in roots:
        try:
            if not rt or not os.path.isdir(rt):
                continue
            key = os.path.normcase(os.path.abspath(rt))
            if key in seen:
                continue
            seen.add(key)
            entries = sorted(os.listdir(rt))
        except Exception:
            continue
        # 根目录下直接命中
        for e in entries:
            p = os.path.join(rt, e)
            try:
                if os.path.isfile(p) and os.path.normcase(e) == os.path.normcase(base):
                    return p
            except Exception:
                continue
        # 再往各子目录找一层
        for e in entries:
            sub = os.path.join(rt, e)
            try:
                if os.path.isdir(sub) and os.path.isfile(os.path.join(sub, base)):
                    return os.path.join(sub, base)
            except Exception:
                continue
    return ""


# ===== 桌面快捷方式：.lnk 写入（齿轮菜单用） =====

def _desktop_dir():
    """桌面真实路径。必须走 SHGetFolderPathW(CSIDL_DESKTOP)：
    本机桌面被系统重定向到 D:\\桌面，拿 USERPROFILE 拼 Desktop 会指错地方。"""
    try:
        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x0000, None, 0, buf) == 0:
            d = buf.value
            if d and os.path.isdir(d):
                return d
    except Exception:
        pass
    return ""


def _strip_quotes(s):
    """去掉首尾成对引号（注册表 UninstallString 常写成 "X:\\a\\b.exe"）。"""
    s = str(s or "").strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
        return s[1:-1].strip()
    return s


def _norm_path_text(s):
    """路径文本归一化：分隔符统一成 / 再小写。

    用于 .lnk 二进制内容匹配——不走文件系统 API，必须自己把 \\ 和 / 归一，
    否则 lnk 里存的 \\ 路径和调用方给的路径格式稍有差异就漏匹配。
    """
    return str(s).replace("\\", "/").lower().rstrip("/")


def _scan_related_shortcuts(install_dir):
    """扫描 桌面 + 开始菜单 里指向 install_dir 内程序的 .lnk。

    卸载后这些快捷方式全是死链，应一并清理。匹配：读 lnk 原始字节，
    按 utf-16-le / latin-1 两种编码解码、\\ 归一成 / 后找安装目录文本。
    返回 [lnk 绝对路径]；异常返回 []。
    """
    t = _norm_path_text(install_dir or "")
    if not t:
        return []
    roots = []
    for env in ("APPDATA", "ProgramData"):
        d = os.path.join(os.environ.get(env, ""),
                         "Microsoft", "Windows", "Start Menu", "Programs")
        if os.path.isdir(d):
            roots.append(d)
    try:
        dd = _desktop_dir()
        if dd and os.path.isdir(dd):
            roots.append(dd)
    except Exception:
        pass
    hits = []
    for root in roots:
        try:
            walker = os.walk(root)
            for dirpath, _dirs, files in walker:
                for f in files:
                    if not f.lower().endswith(".lnk"):
                        continue
                    p = os.path.join(dirpath, f)
                    try:
                        raw = open(p, "rb").read()
                    except OSError:
                        continue
                    for enc in ("utf-16-le", "latin-1"):
                        try:
                            blob = raw.decode(enc, "ignore").replace("\\", "/").lower()
                        except Exception:
                            continue
                        if t in blob:
                            hits.append(p)
                            break
        except Exception:
            continue
    return hits


def _hard_delete(path):
    """直接删除（不进回收站）：目录 rmtree（顺手解只读属性），文件 os.remove。

    返回 (是否成功, 失败原因)。失败的常见原因是文件被占用。
    """
    def _onerr(func, p, _exc):
        try:
            os.chmod(p, _stat.S_IWRITE)
            func(p)
        except Exception:
            pass

    try:
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path, onerror=_onerr)
        else:
            os.chmod(path, _stat.S_IWRITE)
            os.remove(path)
        if os.path.exists(path):
            return (False, "删除失败（可能被其它程序占用）")
        return (True, "")
    except Exception as e:
        return (False, str(e) or "删除失败")


def _write_lnk_struct(lnk_path, target, workdir, args="", icon=""):
    """纯 struct 写 .lnk（与 rebuild_lnk.py 同一实现，零依赖零子进程，本机已验证可用）。

    限制：ANSI LocalBasePath，四个路径参数必须**全 ASCII**——
    含中文路径会 UnicodeEncodeError，这正是存在 PowerShell 回退的原因。
    """
    def ustr(s):
        b = s.encode("utf-16-le") + b"\x00\x00"
        return struct.pack("<H", len(b)) + b

    localbase = target.encode("ascii") + b"\x00"
    volume_id = struct.pack("<IIII", 16, 3, 0, 16)
    linkinfo_body = volume_id + localbase
    linkinfo = struct.pack("<IIIIIII",
                           28 + len(linkinfo_body), 28, 0x1, 28,
                           28 + len(volume_id), 0, 0) + linkinfo_body

    LinkFlags = 0x2 | 0x8 | 0x10 | 0x20 | 0x40 | 0x80   # LinkInfo|RelPath|WorkDir|Args|Icon|Unicode
    clsid = bytes.fromhex("0002140100000000c000000000000046")
    header = struct.pack("<I", 76) + clsid
    header += struct.pack("<I", LinkFlags)
    header += struct.pack("<I", 0x20)                 # FileAttributes NORMAL
    header += b"\x00" * 24
    header += struct.pack("<I", 0)                    # FileSize
    header += struct.pack("<I", 0)                    # IconIndex
    header += struct.pack("<I", 0x1)                  # SW_SHOWNORMAL
    header += struct.pack("<H", 0) + struct.pack("<H", 0)
    header += struct.pack("<I", 0) + struct.pack("<I", 0)

    stringdata = (ustr(os.path.basename(lnk_path)[:-4] or "App")
                  + ustr(workdir) + ustr(args) + ustr(icon))
    with open(lnk_path, "wb") as f:
        f.write(header + linkinfo + stringdata)
    return os.path.isfile(lnk_path)


def _write_lnk_powershell(lnk_path, target, workdir, args="", icon=""):
    """非 ASCII 路径的回退：PowerShell WScript.Shell COM。

    用 -EncodedCommand（UTF-16LE base64）传整段脚本，绕开一切引号转义问题；
    -WindowStyle Hidden + CREATE_NO_WINDOW 防黑窗闪烁。
    """
    def q(s):
        return str(s).replace("'", "''")

    ps = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{lnk}');"
          "$s.TargetPath='{t}';$s.Arguments='{a}';$s.WorkingDirectory='{w}';"
          "$s.IconLocation='{i},0';$s.Save()").format(
        lnk=q(lnk_path), t=q(target), a=q(args), w=q(workdir), i=q(icon))
    enc = base64.b64encode(ps.encode("utf-16-le")).decode("ascii")
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive",
             "-WindowStyle", "Hidden", "-EncodedCommand", enc],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            capture_output=True, timeout=60)
        return os.path.isfile(lnk_path)
    except Exception:
        return False


def _write_lnk(lnk_path, target, workdir, args="", icon=""):
    """写 .lnk：路径全 ASCII 走纯 struct 快路径；含非 ASCII 回退 PowerShell。"""
    icon = icon or target
    try:
        (target + workdir + args + icon).encode("ascii")
        return _write_lnk_struct(lnk_path, target, workdir, args, icon)
    except UnicodeEncodeError:
        return _write_lnk_powershell(lnk_path, target, workdir, args, icon)


class AppInstallerWorker(QThread):
    """首次安装：下载官方安装包 → 运行安装程序 → 装完定位 exe。

    与 InstallWorker（ok-script 系的 NSIS 整包直解）路线不同：
    这里走**官方自己的安装程序**（GUI，用户点下一步），装完我们再去找它落在哪。
    这样不用复制各家的安装逻辑，也不会和他们后续的自更新打架——
    我们只负责「把安装程序送到用户面前 + 装完认出它」。
    """

    progress = Signal(str)
    percent = Signal(int)
    done = Signal(str)     # 已安装 exe 的绝对路径
    failed = Signal(str)   # 失败原因（人类可读）

    def __init__(self, app, tmp_dir, parent=None):
        super().__init__(parent)
        self.app = app
        self.tmp_dir = tmp_dir
        self._cancelled = False
        self._paused = False
        self._last_pct = -1

    def cancel(self):
        self._cancelled = True
        self._paused = False

    def pause(self):
        self._paused = True

    def resume(self):
        self._paused = False

    def is_cancelled(self):
        return self._cancelled

    def is_paused(self):
        return self._paused

    def wait_resume(self):
        while self._paused and not self._cancelled:
            time.sleep(0.2)

    def on_bytes(self, done, total):
        if total:
            pct = int(done * 100 / total)
            if pct != self._last_pct:
                self._last_pct = pct
                self.percent.emit(pct)
                self.progress.emit(
                    "%d%%（%s / %s）" % (pct, _human_size(done), _human_size(total)))
        else:
            self.percent.emit(-1)
            self.progress.emit("已下载 %s" % _human_size(done))

    def _cleanup(self, path):
        """取消/失败时清掉半截安装包，不留垃圾。"""
        try:
            if path and os.path.isfile(path):
                os.remove(path)
        except OSError:
            pass

    def run(self):
        repo = INSTALLER_REPO.get(self.app.get("key", ""))
        if not repo:
            self.failed.emit("该应用没有配置官方安装包，无法一键安装。")
            return

        self.progress.emit("正在查找官方安装包…")
        url, name = _resolve_installer_asset(repo)
        if not url:
            self.failed.emit(
                "未能从官方仓库找到安装包（网络不通，或该仓库暂未发布安装包）。")
            return

        try:
            os.makedirs(self.tmp_dir, exist_ok=True)
        except Exception:
            pass
        save = os.path.join(self.tmp_dir, name or "installer.exe")

        self.progress.emit("正在下载安装包…")
        # 下载循环：暂停 → 等 resume 后续传；取消 → 删半截文件并退出
        while True:
            st, msg = _download_chunked(url, save, self)
            if st == "done":
                break
            if st == "cancelled":
                self._cleanup(save)
                self.failed.emit("已取消")
                return
            if st == "paused":
                self.progress.emit("已暂停（可点「继续」接着下）")
                self.wait_resume()
                if self._cancelled:
                    self._cleanup(save)
                    self.failed.emit("已取消")
                    return
                self.progress.emit("继续下载…")
                continue
            self._cleanup(save)
            self.failed.emit("下载安装包失败：%s" % msg)
            return

        if self._cancelled:
            self._cleanup(save)
            self.failed.emit("已取消")
            return

        # 以下进入官方安装程序（GUI，用户自己点）：暂停/取消不再适用，
        # 这一步由用户决定，我们只等它结束。
        self.progress.emit("正在启动安装程序，请在弹出窗口里完成安装…")
        try:
            subprocess.Popen([save]).wait()
        except Exception as e:
            self.failed.emit("启动安装程序失败：%s" % e)
            return

        self.progress.emit("安装程序已结束，正在定位…")
        found = _search_installed_exe(self.app)
        if not found:
            self.failed.emit(
                "安装程序已运行，但没在常见位置找到 %s。\n"
                "如果装到了其它目录，请点「选择已安装程序…」手动指定。"
                % os.path.basename(self.app.get("exe", "") or "程序"))
            return
        self.done.emit(found)


def mirrorchyan_latest(rid, cdk, current_version="", user_agent="WorkBuddy-OKLauncher"):
    """查 Mirror酱 拿加速直链。任何失败一律返回 None（调用方回退其它源）。

    返回 (url, version_name, release_note)，或 None。
    """
    if not rid or not cdk:
        return None
    params = {
        "os": "win", "arch": "x64", "channel": "stable",
        "cdk": cdk, "user_agent": user_agent,
    }
    if current_version:
        params["current_version"] = current_version
    api = (MIRRORCHYAN_API.format(rid=urllib.parse.quote(rid, safe=""))
           + "?" + urllib.parse.urlencode(params))
    try:
        req = urllib.request.Request(api, headers={"User-Agent": user_agent})
        with urllib.request.urlopen(req, timeout=30) as r:
            info = json.loads(r.read().decode("utf-8", "replace"))
    except Exception:
        return None
    if not isinstance(info, dict) or info.get("code") != 0:
        return None
    data = info.get("data") or {}
    url = data.get("url") or ""
    if not url.startswith("http"):
        return None
    return url, str(data.get("version_name") or ""), str(data.get("release_note") or "")


# ===== 匿名错误上报 / 启动计数（可选，默认关）=====
# 目的只有一个：帮作者修 bug，以及知道有多少人在用。不是行为追踪。
#
# 设计底线（硬编码，不接受任何配置绕过）：
#   1. 只发「版本号 + 异常类型 + 脱敏后的调用栈」；不发配置内容、不发 CDK、
#      不发安装路径原文、不发任何能定位到个人的信息
#   2. 所有文本过一遍 sanitize_text()：本机绝对路径、用户名目录、CDK/token、
#      邮箱一律替换成占位符
#   3. 用本地随机生成的匿名 ID 做去重（只用于算独立用户数），不做跨会话身份关联
#   4. 未启用 / 没配 endpoint / 发送失败 → 一律静默：不弹窗、不阻塞、不影响主流程
#
# config.json 形态（首次启动会问一次，用户选择写回这里）：
#   "telemetry": {"enabled": true, "endpoint": "https://glh-tele.pages.dev/collect", "ping": true}
# 没问过之前（telemetry_asked 缺失）→ 不发送，先问用户。

TELEMETRY_PAYLOAD_LIMIT = 4000
# 默认上报端点（作者自建，Cloudflare Pages）。用户可在 config.json 覆盖，
# 也可整段置空来"彻底不发"。
TELEMETRY_DEFAULT_ENDPOINT = "https://glh-tele.pages.dev/collect"


def _telemetry_cfg():
    """读 telemetry 配置，任何异常都返回 {enabled:False}（关掉上报）。"""
    try:
        t = _load_cfg_safe().get("telemetry")
        return t if isinstance(t, dict) else {}
    except Exception:
        return {}


def telemetry_enabled():
    """是否启用匿名错误上报。未配置端点 / 未问过用户 一律视为关闭。"""
    t = _telemetry_cfg()
    if not (bool(t.get("enabled")) and bool(str(t.get("endpoint") or "").strip())):
        return False
    # 没问过用户之前一条都不发（防"先收集后征求同意"）。
    # 例外：开发者手动配了 endpoint + enabled 但没走过询问流程时，
    # 用 LAUNCHER_TELEMETRY_NOASK=1 可跳过该闸门（自测/调试用）。
    if telemetry_choice_pending() and not os.environ.get("LAUNCHER_TELEMETRY_NOASK"):
        return False
    return True


def telemetry_ping_enabled():
    """是否发送启动计数（用于统计活跃用户）。依赖 telemetry 主开关。"""
    return telemetry_enabled() and bool(_telemetry_cfg().get("ping"))


def _anon_id():
    """本地持久化的随机匿名 ID（首次生成后存 .cache/anon_id）。

    只用于「算有多少独立用户在用」，不含任何机器特征，可随时删除文件重置。
    """
    path = os.path.join(LAUNCHER_CACHE_DIR, "anon_id")
    try:
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8") as f:
                v = f.read().strip()
            if v:
                return v
    except Exception:
        pass
    try:
        import uuid
        os.makedirs(LAUNCHER_CACHE_DIR, exist_ok=True)
        v = uuid.uuid4().hex
        with open(path, "w", encoding="utf-8") as f:
            f.write(v)
        return v
    except Exception:
        return ""


def _path_aliases():
    """(真实路径, 占位符) 列表，用于脱敏本机路径。"""
    aliases = []
    try:
        home = os.path.expanduser("~")
        if home and len(home) > 3:
            aliases.append((home, "<HOME>"))
    except Exception:
        pass
    if LAUNCHER_DIR and len(LAUNCHER_DIR) > 3:
        aliases.append((LAUNCHER_DIR, "<LAUNCHER_DIR>"))
    try:
        root = str(_load_cfg_safe().get("install_root") or "").strip()
        if len(root) > 3:
            aliases.append((root, "<INSTALL_ROOT>"))
    except Exception:
        pass
    return aliases


def sanitize_text(text):
    """脱敏：CDK/token、本机绝对路径、邮箱 → 占位符。

    错误栈里常带 D:\\Users\\<用户名>\\... 这类路径，以及拼在 URL 里的 cdk=xxx，
    直接上报等于泄露个人信息与密钥，所以这里是硬性处理。
    """
    if not text:
        return ""
    out = str(text)
    # 1) URL 查询参数里的 cdk/token/key
    out = re.sub(r'(?i)([?&](?:cdk|token|key|secret)=)[^&\s"\']+',
                 r'\1<redacted>', out)
    # 2) 键值对形式的 cdk/token/密码
    out = re.sub(r'(?i)\b(cdk|token|secret|password|passwd|pwd)\s*[:=]\s*["\']?[A-Za-z0-9_\.\-]{4,}["\']?',
                 lambda m: "%s=<redacted>" % m.group(1), out)
    # 3) 本机路径（先长后短，避免短路径先被替换导致长路径失配）
    for real, alias in sorted(_path_aliases(), key=lambda x: -len(x[0])):
        if real:
            out = out.replace(real, alias)
            out = out.replace(real.replace("\\", "/"), alias)
    # 4) 邮箱
    out = re.sub(r'[\w\.\-]+@[\w\.\-]+\.\w+', '<email>', out)
    return out


def log_error_local(kind, message, detail=""):
    """把脱敏后的错误写到本地 logs/error.log（与是否上报无关，方便自己排查）。"""
    try:
        os.makedirs(os.path.join(LAUNCHER_DIR, "logs"), exist_ok=True)
        line = ("[%s] %s | %s\n%s\n\n"
                % (time.strftime("%Y-%m-%d %H:%M:%S"), kind,
                   sanitize_text(message)[:500],
                   sanitize_text(detail)[:TELEMETRY_PAYLOAD_LIMIT]))
        with open(os.path.join(LAUNCHER_DIR, "logs", "error.log"),
                  "a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass


def telemetry_send(payload, endpoint=None, timeout=10):
    """**同步**发一次上报，返回 (ok, 说明)。给自测用，也给 _telemetry_post 复用。

    endpoint 为 None 时读 config.json；显式传入用于自测（打本机假接收端，
    不改用户配置）。失败不抛，只返回 (False, 原因)。
    """
    ep = endpoint
    if ep is None:
        ep = str(_telemetry_cfg().get("endpoint") or "").strip()
    ep = str(ep or "").strip()
    if not ep:
        return (False, "未配置 telemetry.endpoint（数据只能落到本地 logs/error.log）")
    try:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            ep, data=data, method="POST",
            headers={"Content-Type": "application/json",
                     "User-Agent": "game-launcher-hub"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            r.read()
        return (True, "已发送 %d 字节到 %s" % (len(data), ep))
    except urllib.error.HTTPError as e:
        return (False, "HTTP %d（端点拒收）" % e.code)
    except Exception as e:
        # 有的服务端 5xx 后立刻断连，urllib 拿不到状态码，只抛连接被中止；
        # 这种情况同样是"端点没接收"，要报失败（不能当成功），但说明里点出这层含义
        name = type(e).__name__
        if "Aborted" in name or "Reset" in name or "refused" in str(e).lower():
            return (False, "端点拒绝了连接/传输被中止（%s）——对方没有正常接收" % name)
        return (False, "%s: %s" % (name, e))


def _telemetry_post(payload):
    """在后台线程 POST 一次上报。任何失败静默。"""
    def _run():
        try:
            telemetry_send(payload)
        except Exception:
            pass
    try:
        threading.Thread(target=_run, daemon=True).start()
    except Exception:
        pass


def telemetry_payload_sample(kind="selftest"):
    """造一条**和真实上报同构**的样本（含故意混进去的敏感串，用来验脱敏）。

    真实上报那几个字段由 report_error/report_ping 组装；这里复刻同一套键，
    只是 detail 里塞了路径/CDK/邮箱，好让界面上能直观看到"这些确实被抹掉了"。
    """
    import platform
    raw_detail = (
        "Traceback (most recent call last):\n"
        "  File \"%s\", line 1, in <module>\n"
        "RuntimeError: selftest\n"
        "path_sample=%s  cdk=%s  mail=%s"
        % (os.path.join(LAUNCHER_DIR, "launcher.py"),
           os.path.join(os.environ.get("USERPROFILE") or LAUNCHER_DIR, "Documents"),
           "TEST_CDK_1234567890", "someone@example.com")
    )
    return {
        "v": 1,
        "app": "game-launcher-hub",
        "version": APP_VERSION,
        "anon_id": _anon_id(),
        "kind": str(kind)[:64],
        "message": sanitize_text("自测：这条是「发送测试」按钮发出的，不是真崩溃")[:500],
        "detail": sanitize_text(raw_detail)[:TELEMETRY_PAYLOAD_LIMIT],
        "os": platform.platform()[:120],
        "py": platform.python_version()[:32],
        "ts": int(time.time()),
    }


def telemetry_selftest(timeout=8):
    """**不部署也能验通路**：起一个本机假接收端，走真实发送函数打过去，看收到了什么。

    验的是整条链路：payload 组装 → 脱敏 → JSON 编码 → HTTP POST → 对端收到。
    返回 dict：
      ok       : 链路是否通
      message  : 人话结论
      received : 对端实际收到的 payload（None=没收到）
      leaked   : 脱敏后仍残留的敏感串（应为空）
    """
    import http.server
    import socketserver
    import threading as _th

    got = {}
    done = _th.Event()

    class _Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):        # 静音，别往 stderr 刷
            pass

        def do_POST(self):
            try:
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                got["raw"] = raw
                got["ctype"] = self.headers.get("Content-Type", "")
                got["body"] = json.loads(raw.decode("utf-8", "replace") or "{}")
            except Exception as e:
                got["error"] = "%s: %s" % (type(e).__name__, e)
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")
            done.set()

    payload = telemetry_payload_sample()

    server = None
    try:
        server = socketserver.TCPServer(("127.0.0.1", 0), _Handler)
        port = server.server_address[1]
        th = _th.Thread(target=server.serve_forever, daemon=True)
        th.start()

        ok, msg = telemetry_send(payload, endpoint="http://127.0.0.1:%d/collect" % port,
                                 timeout=timeout)
        done.wait(2)

        recv = got.get("body")
        leaked = []
        if recv:
            blob = json.dumps(recv, ensure_ascii=False)
            # 这些**不该**出现在上报内容里
            for probe in ("TEST_CDK_1234567890", "someone@example.com",
                          os.environ.get("USERPROFILE") or "\x00"):
                if probe and probe in blob:
                    leaked.append(probe)

        if not ok:
            return {"ok": False, "message": "发送失败：%s" % msg,
                    "received": recv, "leaked": leaked}
        if not recv:
            return {"ok": False, "message": "发送返回成功但假接收端没收到数据（不可信）",
                    "received": None, "leaked": leaked}
        if leaked:
            return {"ok": False,
                    "message": "链路通，但**脱敏没盖住**：%s" % "、".join(leaked),
                    "received": recv, "leaked": leaked}
        return {
            "ok": True,
            "message": "链路通：假接收端收到了 %d 字节，脱敏生效（路径/CDK/邮箱都已抹掉）"
                       % len(got.get("raw") or b""),
            "received": recv,
            "leaked": leaked,
        }
    except Exception as e:
        return {"ok": False, "message": "%s: %s" % (type(e).__name__, e),
                "received": None, "leaked": []}
    finally:
        try:
            if server is not None:
                server.shutdown()
                server.server_close()
        except Exception:
            pass



def report_error(kind, message, detail=""):
    """上报一次异常。未启用则只写本地日志；启用则异步 POST。

    调用方无需关心是否联网、是否配置——本函数保证不抛、不阻塞。
    """
    try:
        log_error_local(kind, message, detail)
        if not telemetry_enabled():
            return
        import platform
        _telemetry_post({
            "v": 1,
            "app": "game-launcher-hub",
            "version": APP_VERSION,
            "anon_id": _anon_id(),
            "kind": str(kind)[:64],
            "message": sanitize_text(message)[:500],
            "detail": sanitize_text(detail)[:TELEMETRY_PAYLOAD_LIMIT],
            "os": platform.platform()[:120],
            "py": platform.python_version()[:32],
            "ts": int(time.time()),
        })
    except Exception:
        pass


def report_ping():
    """启动计数（仅一个版本号 + 匿名 ID），用于统计活跃用户数。"""
    try:
        if not telemetry_ping_enabled():
            return
        import platform
        _telemetry_post({
            "v": 1, "app": "game-launcher-hub", "version": APP_VERSION,
            "anon_id": _anon_id(), "kind": "ping",
            "os": platform.platform()[:120],
            "py": platform.python_version()[:32],
            "ts": int(time.time()),
        })
    except Exception:
        pass


def report_wish(key):
    """「我想要」投票的匿名上报：只有助手 key + 匿名 ID，不带任何本机信息。

    与 report_ping 同属"统计类"，因此跟 ping 走同一个开关（telemetry.ping）：
    用户没开统计就**一条都不发**，绝不偷偷上报。失败静默，不阻塞点击。
    """
    try:
        if not telemetry_ping_enabled():
            return
        _telemetry_post({
            "v": 1, "app": "game-launcher-hub", "version": APP_VERSION,
            "anon_id": _anon_id(), "kind": "wish",
            "key": str(key)[:64],
            "ts": int(time.time()),
        })
    except Exception:
        pass


def report_unwish(key):
    """「我想要」撤销的匿名上报（kind:'unwish'）：与 report_wish 同开关、同载荷。

    服务端按同一 anon_id+key 幂等撤销（只有投过才减、减到 0 为止、不重复减）。
    用户没开统计就一条都不发；失败静默，不阻塞点击。
    """
    try:
        if not telemetry_ping_enabled():
            return
        _telemetry_post({
            "v": 1, "app": "game-launcher-hub", "version": APP_VERSION,
            "anon_id": _anon_id(), "kind": "unwish",
            "key": str(key)[:64],
            "ts": int(time.time()),
        })
    except Exception:
        pass


def install_excepthook():
    """接管未捕获异常：写本地日志 + （若启用）匿名上报，然后仍走默认行为。"""
    def _hook(etype, value, tb):
        try:
            import traceback as _tb
            detail = "".join(_tb.format_exception(etype, value, tb))
            report_error("uncaught", "%s: %s" % (getattr(etype, "__name__", "?"), value),
                         detail)
        except Exception:
            pass
        sys.__excepthook__(etype, value, tb)
    try:
        sys.excepthook = _hook
    except Exception:
        pass


def _github_to_cnb(url):
    """GitHub 仓库 URL → CNB 镜像地址；不是 GitHub 返回 ""。

    CNB 上有同一 owner/repo 的官方镜像，实测 git fetch 内容与 GitHub 字节一致，
    而国内连 GitHub 常超时/握手失败，所以凡 GitHub 源都值得配一条 CNB 兜底。
    """
    m = re.match(r"https?://(?:www\.)?github\.com/([^/\s]+)/([^/\s]+?)(?:\.git)?/?$",
                 (url or "").strip())
    if not m:
        return ""
    return "https://cnb.cool/%s/%s" % (m.group(1), m.group(2))


def _cnb_git_mirror(repo, git):
    """从仓库 origin URL 推导 CNB 镜像地址（仅 GitHub origin 可推）。

    背景：一条龙 origin 是 github.com，但同一 owner/repo 在 CNB 上有官方镜像，
    实测 git fetch / 安装包都与 GitHub 字节一致，而国内连 GitHub 很不稳——
    用户机器上「检查更新失败」的根因就是 fetch origin 超时/握手失败。
    返回 CNB URL 字符串；origin 不是 GitHub（file://、gitee 等）或出错返回 ""。
    """
    try:
        rc, url, _ = _git_run(git, ["remote", "get-url", "origin"],
                              repo, timeout=15)
        if rc != 0:
            return ""
        return _github_to_cnb(url)
    except Exception:
        return ""


class ZipAppCheckWorker(QThread):
    """zip 分发型应用的更新检查：拉 release 资产，跟已安装版本比。

    与 git 路线（GenericUpdateCheckWorker）的差异：zip 发布**没有提交数**，
    "落后几个提交"无从谈起，改用版本号比较；这也更贴近用户认知。
    """

    done = Signal(object)   # {has_new, behind, local_tag, remote_tag, reason}
    failed = Signal(str)

    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app

    def run(self):
        repo = (self.app.get("release_repo") or "").strip()
        glob = (self.app.get("asset_glob") or "").strip()
        if not repo or not glob:
            self.done.emit({"has_new": False, "behind": 0,
                            "local_tag": _zipapp_version(self.app),
                            "remote_tag": "", "reason": "norepo"})
            return
        try:
            url, _name, tag = _resolve_release_asset(repo, glob)
            if not url:
                self.failed.emit("未能从发布页找到匹配的安装包。")
                return
            local = _zipapp_version(self.app)
            has_new = bool(tag) and (not local or compare_version(tag, local) > 0)
            self.done.emit({
                "has_new": has_new,
                "behind": 1 if has_new else 0,   # zip 发布无提交数，1 表示"有新版本"
                "local_tag": local,
                "remote_tag": tag,
                "reason": "" if has_new else "uptodate",
            })
        except Exception as e:
            self.failed.emit(str(e))


class ZipAppWorker(QThread):
    """zip 分发型应用的安装 / 更新：下载 zip → 解压到安装目录 → 写回版本与 exe。

    安装和更新是同一套动作（覆盖式解压，保留用户配置目录），
    区别只在于目标目录此前存不存在。

    刻意**不猜主程序文件名**：解压完用 _pick_main_exe 实际扫一遍再写回 config，
    免得上游哪天改了 exe 名字就整张卡失效。
    """

    progress = Signal(str)   # 阶段文案
    percent = Signal(int)    # 下载百分比（没有总长度时发 -1）
    done = Signal(str)       # 装/更到的版本 tag
    failed = Signal(str)

    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app
        self._cancelled = False
        self._paused = False
        self._last_pct = -1

    # ---- 暂停 / 继续 / 取消（供卡片按钮调用）----
    def cancel(self):
        self._cancelled = True
        self._paused = False      # 取消时解除暂停等待，别让线程卡在 sleep 里

    def pause(self):
        self._paused = True

    def resume(self):
        self._paused = False

    def is_cancelled(self):
        return self._cancelled

    def is_paused(self):
        return self._paused

    def wait_resume(self):
        while self._paused and not self._cancelled:
            time.sleep(0.2)

    def on_bytes(self, done, total):
        if total:
            pct = int(done * 100 / total)
            if pct != self._last_pct:
                self._last_pct = pct
                self.percent.emit(pct)
                self.progress.emit(
                    "%d%%（%s / %s）" % (pct, _human_size(done), _human_size(total)))
        else:
            self.percent.emit(-1)
            self.progress.emit("已下载 %s" % _human_size(done))

    def _cleanup(self, zpath):
        """取消/失败时清掉半截临时 zip，不留垃圾、不占盘。"""
        try:
            if zpath and os.path.isfile(zpath):
                os.remove(zpath)
        except OSError:
            pass

    def run(self):
        repo = (self.app.get("release_repo") or "").strip()
        glob = (self.app.get("asset_glob") or "").strip()
        exe = self.app.get("exe", "") or ""
        dest = os.path.dirname(exe) if exe else ""
        if not repo or not glob or not dest:
            self.failed.emit("配置缺少 release_repo / asset_glob / exe，无法安装。")
            return

        self.progress.emit("正在查找安装包…")
        url, name, tag = _resolve_release_asset(repo, glob)
        if not url:
            self.failed.emit("未能从发布页找到匹配的安装包。")
            return

        try:
            os.makedirs(dest, exist_ok=True)
        except OSError as e:
            self.failed.emit("无法创建安装目录 %s：%s" % (dest, e))
            return

        zpath = os.path.join(dest, "_update_tmp.zip")
        self.progress.emit("正在下载 %s…" % (name or "安装包"))
        # 下载循环：暂停 → 等 resume 后续传；取消 → 删临时文件并退出
        while True:
            st, msg = _download_chunked(url, zpath, self)
            if st == "done":
                break
            if st == "cancelled":
                self._cleanup(zpath)
                self.failed.emit("已取消")
                return
            if st == "paused":
                self.progress.emit("已暂停（可点「继续」接着下）")
                self.wait_resume()
                if self._cancelled:
                    self._cleanup(zpath)
                    self.failed.emit("已取消")
                    return
                self.progress.emit("继续下载…")
                continue
            self._cleanup(zpath)
            self.failed.emit("下载失败：%s" % msg)
            return

        if self._cancelled:
            self._cleanup(zpath)
            self.failed.emit("已取消")
            return

        self.progress.emit("正在解压到 %s…" % dest)
        ok = _extract_zip_flat(zpath, dest, self.app.get("preserve_dirs"))
        try:
            os.remove(zpath)
        except OSError:
            pass
        if not ok:
            self.failed.emit("解压失败（安装包可能损坏）。")
            return

        key = self.app.get("key", "")
        found = _pick_main_exe(dest, key)
        if found:
            self.app["exe"] = found
            _save_app_field(key, "exe", found)
        if tag:
            self.app["installed_version"] = tag
            _save_app_field(key, "installed_version", tag)

        self.progress.emit("完成")
        self.done.emit(tag or _zipapp_version(self.app) or "")


# ===== AUTO-MAS 的安装 / 卸载（与其它助手同构的"下载—安装—卸载"链路） =====
# 为什么也要有：单账号用户根本用不上多账号编排，不该被它占着；所以必须能装、能卸。
#
# 关键事实（都已实测/读上游源码核实）：
#   · 官方发布的是 **zip**，不是 NSIS exe：
#       AUTO-MAS-Setup-<ver>-x64.zip（v5.6.2 实测 116,397,556 字节）
#     解压后得到 AUTO-MAS-Setup.exe，再按 Inno Setup 参数静默装（上游自己就是这么更新：
#     app/services/update.py:703-711，参数 /SP- /SILENT /NOCANCEL
#     /FORCECLOSEAPPLICATIONS /LANG=Chinese /DIR=<cwd>）。
#   · 下载源有两个（上游 update.py:357/374）：GitHub 与 CNB（国内快），
#     另有自建站 https://data.auto-mas.top/... 但那是上游的兜底，不在这里用。
#   · 卸载走注册表里的 UninstallString（本机实测：D:\AUTO-MAS\unins000.exe）。
#
# ⚠ 许可证：这里只是**引导用户下载官方安装包**并调用官方安装程序，
#   不内置、不分发 AUTO-MAS 的二进制（与把它打进自己的 exe 是两回事）。
#   但装完之后本机就有了 AGPL-3.0 的程序，分发本启动器前仍需处理许可证，
#   见 wiki/AUTO-MAS-打包与许可证评估.md。
AUTO_MAS_RELEASE_REPO = "AUTO-MAS-Project/AUTO-MAS"
AUTO_MAS_ASSET_GLOB = "AUTO-MAS-Setup-*-x64.zip"
AUTO_MAS_SITE = "https://auto-mas.top/"


def auto_mas_latest_release():
    """查官方最新正式版 → (tag, 下载URL, 文件名, 大小字节)。查不到返回空串元组。

    CNB 优先（国内快），失败回退 GitHub —— 与仓库里其它助手的取包逻辑同构
    （_resolve_release_asset）。复用它即可，不另写一套。
    """
    url, name, tag = _resolve_release_asset(AUTO_MAS_RELEASE_REPO,
                                           AUTO_MAS_ASSET_GLOB)
    return (tag or "", url or "", name or "", 0)


def auto_mas_install_dir():
    """AUTO-MAS 的安装目录（与其它助手同构：install_root/<名字>）。

    config.json 的 auto_mas_install 可覆盖；默认 <install_root>/AUTO-MAS。
    注意与 auto_mas_home()（编排数据目录）区分：
      · 这里放的是**程序本体**（exe + 449MB 的 Python 环境），卸载时会被官方卸载程序清掉；
      · 那边放的是**用户数据**（队列/账号/历史），卸载本体不影响它。
    """
    cfg = _load_cfg_safe()
    raw = str(cfg.get("auto_mas_install") or "").strip()
    if raw:
        return os.path.abspath(raw)
    root = str(cfg.get("install_root") or "").strip()
    if root:
        return os.path.join(root.replace("/", os.sep), "AUTO-MAS")
    return os.path.join(LAUNCHER_DIR, "AUTO-MAS")


def auto_mas_installed_info():
    """读注册表确认 AUTO-MAS 是否已安装 → dict 或 {}。

    只读查询，绝不做任何卸载动作。键名与其它助手的卸载逻辑同源
    （_iter_uninstall_entries 遍历同样的 3 个 Uninstall 键）。
    """
    import winreg
    for hive, path in (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER,  r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ):
        try:
            root = winreg.OpenKey(hive, path)
        except OSError:
            continue
        i = 0
        while True:
            try:
                sub = winreg.EnumKey(root, i)
                i += 1
            except OSError:
                break
            try:
                k = winreg.OpenKey(root, sub)
            except OSError:
                continue

            def _q(n, _k=k):
                try:
                    v, _ = winreg.QueryValueEx(_k, n)
                    return str(v)
                except OSError:
                    return ""

            name = _q("DisplayName")
            if "auto-mas" not in name.lower() and "auto mas" not in name.lower():
                continue
            return {
                "name": name,
                "version": _q("DisplayVersion"),
                "location": _q("InstallLocation"),
                "uninstall": _q("UninstallString"),
                "size_kb": _q("EstimatedSize"),
                "publisher": _q("Publisher"),
            }
    return {}


class MasSetupWorker(QThread):
    """AUTO-MAS 安装：下官方 zip → 解压 → 调官方安装程序（静默）→ 等它落地。

    刻意**复用官方安装程序**而不自己复制文件：安装路径、注册表项、卸载入口、
    开始菜单快捷方式全由它负责，我们重复实现一遍只会做出一个"装了但卸不掉"
    的半吊子（上游 update.py:701-714 自己更新时也是这个做法）。
    """

    progress = Signal(str)
    percent = Signal(int)
    done = Signal(str)     # 装到的版本
    failed = Signal(str)

    def __init__(self, target_dir, parent=None):
        super().__init__(parent)
        self.target_dir = target_dir
        self._cancelled = False
        self._last_pct = -1

    def cancel(self):
        self._cancelled = True

    def is_cancelled(self):
        return self._cancelled

    def is_paused(self):
        return False

    def on_bytes(self, done, total):
        if total:
            pct = int(done * 100 / total)
            if pct != self._last_pct:
                self._last_pct = pct
                self.percent.emit(pct)
                self.progress.emit("%d%%（%s / %s）"
                                   % (pct, _human_size(done), _human_size(total)))
        else:
            self.percent.emit(-1)
            self.progress.emit("已下载 %s" % _human_size(done))

    def run(self):
        tag, url, name, _sz = auto_mas_latest_release()
        if not url:
            self.failed.emit("未能从官方发布页找到安装包（网络不通或仓库暂未发布）。")
            return
        try:
            os.makedirs(self.target_dir, exist_ok=True)
        except OSError as e:
            self.failed.emit("无法创建安装目录 %s：%s" % (self.target_dir, e))
            return

        zpath = os.path.join(self.target_dir, "_mas_setup_tmp.zip")
        self.progress.emit("正在下载 %s…" % (name or "安装包"))
        st, msg = _download_chunked(url, zpath, self)
        if st == "cancelled":
            self._cleanup(zpath)
            self.failed.emit("已取消")
            return
        if st != "done":
            self._cleanup(zpath)
            self.failed.emit("下载失败：%s" % msg)
            return
        if self._cancelled:
            self._cleanup(zpath)
            self.failed.emit("已取消")
            return

        self.progress.emit("正在解压…")
        try:
            with zipfile.ZipFile(zpath) as zf:
                zf.extractall(self.target_dir)
        except Exception as e:
            self._cleanup(zpath)
            self.failed.emit("解压失败：%s" % e)
            return
        self._cleanup(zpath)

        setup = os.path.join(self.target_dir, "AUTO-MAS-Setup.exe")
        if not os.path.isfile(setup):
            self.failed.emit("解压后没找到 AUTO-MAS-Setup.exe（安装包结构可能与预期不同）。")
            return

        # 参数照抄上游自己的更新流程（app/services/update.py:703-711）：
        # /SILENT 只显示进度不弹选项；/NOCANCEL 防用户中途取消留下半装状态；
        # /FORCECLOSEAPPLICATIONS 关掉占用文件的旧进程；/DIR 钉死安装目录。
        self.progress.emit("正在安装（官方安装程序，约 1~3 分钟）…")
        try:
            subprocess.Popen(
                [setup, "/SP-", "/SILENT", "/NOCANCEL",
                 "/FORCECLOSEAPPLICATIONS", "/LANG=Chinese",
                 "/DIR=%s" % self.target_dir],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ).wait()
        except Exception as e:
            self.failed.emit("启动安装程序失败：%s" % e)
            return

        # 注册表落地需要一点时间，给 20 秒轮询（装完立刻读会读不到）
        for _ in range(20):
            if self._cancelled:
                break
            info = auto_mas_installed_info()
            if info.get("uninstall"):
                self.progress.emit("完成")
                self.done.emit(info.get("version") or tag or "")
                return
            time.sleep(1)
        self.failed.emit(
            "安装程序已运行，但注册表里没看到 AUTO-MAS。\n"
            "若装到了其它目录，可在 config.json 用 auto_mas_desktop / "
            "auto_mas_home 指定。")

    def _cleanup(self, path):
        try:
            if path and os.path.isfile(path):
                os.remove(path)
        except OSError:
            pass


class _MasRunWorker(QThread):
    """跑一个外部程序并回报退出码（卸载用：官方卸载程序是 GUI 进程，不能直接等）。

    单独抽出来是因为：卸载程序可能弹确认框，等待时间不可控，
    不能放在 MasSetupWorker（它有下载/解压语义）里。
    """

    done = Signal(int)

    def __init__(self, args, parent=None):
        super().__init__(parent)
        self._args = list(args)

    def run(self):
        try:
            rc = subprocess.Popen(self._args).wait()
        except Exception:
            rc = -1
        self.done.emit(rc)


class GenericUpdateCheckWorker(QThread):
    """generic 应用（本地 git 仓库）更新检查。

    流程：git fetch（只下载对象，不碰工作区）→ 比较 HEAD 与远端落后几个提交 →
    顺带取远端最新 tag 用于展示。全程不修改任何文件，失败也不影响用户。
    """

    done = Signal(object)   # {has_new, behind, local_tag, remote_tag, reason}
    failed = Signal(str)

    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app

    def run(self):
        repo = _git_repo_dir(self.app)
        git = GitVersionFetcher._find_git()
        if not repo or not git:
            self.done.emit({"has_new": False, "behind": 0,
                            "local_tag": _git_tag_version(self.app),
                            "remote_tag": "", "reason": "nogit"})
            return
        try:
            # 当前分支
            rc, branch, _ = _git_run(git, ["rev-parse", "--abbrev-ref", "HEAD"],
                                     repo, timeout=30)
            if rc != 0 or not branch:
                branch = "main"

            # fetch：只拉对象，工作区零改动。
            # 必须带 --tags：实测不带的话新 tag 不会同步过来，
            # git describe 会永远停在旧版本号（表现为「更新了但版本没变」）。
            #
            # 源选择：CNB 镜像优先（国内连 GitHub 常握手失败/超时，用户机器实测），
            # CNB 没镜像或 fetch 失败再回退 origin，绝不让镜像故障连累兜底。
            rc, _, err = 1, "", "尚未尝试"
            cnb_url = _cnb_git_mirror(repo, git)
            if cnb_url:
                rc, _, err = _git_run(git, ["fetch", "--tags", cnb_url, branch],
                                      repo, timeout=120)
            if rc != 0:
                rc, _, err = _git_run(git, ["fetch", "--tags", "origin", branch],
                                      repo, timeout=180)
            if rc != 0:
                self.failed.emit(err or "git fetch 失败")
                return

            # 落后多少个提交（远端有而本地没有的）
            rc, behind_s, _ = _git_run(
                git, ["rev-list", "--count", "HEAD..FETCH_HEAD"], repo, timeout=60)
            behind = int(behind_s) if rc == 0 and behind_s.isdigit() else 0

            # 本地 / 远端最新 tag
            local_tag = _git_tag_version(self.app)
            rc, rt, _ = _git_run(git, ["describe", "--tags", "--abbrev=0", "FETCH_HEAD"],
                                 repo, timeout=30)
            remote_tag = rt if rc == 0 else ""

            self.done.emit({
                "has_new": behind > 0,
                "behind": behind,
                "local_tag": local_tag,
                "remote_tag": remote_tag or local_tag,
                "reason": "" if behind > 0 else "uptodate",
            })
        except Exception as e:
            self.failed.emit(str(e))


class GenericUpdateWorker(QThread):
    """generic 应用更新：git pull --ff-only。

    为什么只用 --ff-only：绝不产生 merge/rebase，本地一旦有分叉就直接失败并报错，
    而不是悄悄改写用户的提交历史。这正是“能直接更新”与“安全”的平衡点。
    """

    progress = Signal(str)
    done = Signal(str)      # 更新后的最新 tag
    failed = Signal(str)

    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app = app
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        repo = _git_repo_dir(self.app)
        git = GitVersionFetcher._find_git()
        if not repo or not git:
            self.failed.emit("安装目录不是 git 仓库，或找不到 git")
            return
        try:
            # 前置检查：受控文件有改动就拒绝，避免覆盖用户修改
            self.progress.emit("检查本地改动…")
            if _git_has_tracked_changes(repo):
                self.failed.emit(
                    "本地有未提交的改动，已中止更新。\n"
                    "请先处理这些改动（提交或还原），再点更新。\n"
                    "这样设计是为了不覆盖你修改过的文件。")
                return

            rc, branch, _ = _git_run(git, ["rev-parse", "--abbrev-ref", "HEAD"],
                                     repo, timeout=30)
            if rc != 0 or not branch:
                branch = "main"

            if self._cancelled:
                self.failed.emit("已取消")
                return

            self.progress.emit("正在拉取最新代码…")
            # 同样带 --tags，否则更新后版本号不刷新（与检查阶段同理）。
            # 源选择与检查阶段一致：CNB 镜像优先，失败回退 origin。
            rc, out, err = 1, "", "尚未尝试"
            cnb_url = _cnb_git_mirror(repo, git)
            if cnb_url:
                rc, out, err = _git_run(
                    git, ["pull", "--ff-only", "--tags", cnb_url, branch],
                    repo, timeout=300)
            if rc != 0:
                if cnb_url:
                    self.progress.emit("CNB 镜像不可用，改走 GitHub…")
                rc, out, err = _git_run(
                    git, ["pull", "--ff-only", "--tags", "origin", branch],
                    repo, timeout=300)
            if rc != 0:
                # 常见原因：本地分叉（--ff-only 拒绝）
                if "not possible to fast-forward" in (err + out).lower() \
                        or "diverging" in (err + out).lower():
                    self.failed.emit(
                        "本地与远端已分叉（无法快进），已中止更新。\n"
                        "请打开该程序的官方启动器完成更新，或手动处理本地提交。")
                else:
                    self.failed.emit(err or out or "git pull 失败")
                return

            if self._cancelled:
                self.failed.emit("已取消")
                return

            new_tag = _git_tag_version(self.app)
            self.done.emit(new_tag)
        except Exception as e:
            self.failed.emit(str(e))


class InstallWorker(QThread):
    """后台从 GitHub release 下载 win32.zip 就地解压到目标安装目录（进度协议同 MirrorUpdater）。"""

    # ===== 同 key 并发硬锁（进程内） =====
    # 旧版「重复下载」根因：用户点取消后 worker 还在后台跑（cancel 标志要等到下载循环才传到），
    # 旧 _on_cancel 没清 self._install_worker 引用，UI 信号 disconnect 后不动了，用户以为停了又点，
    # 守卫看旧 worker 还活着就拦住，等旧 worker 一结束再点又起新 worker——多个 worker 并发各自下整包，
    # 进度互相覆盖看起来就像「一直在换源重复下载」。这里加进程内按 key 的锁 + 落盘日志双保险。
    _locks = {}  # key -> Lock，确保同一 key 同时只有一个 worker 在跑
    _SEVENZIP_PATH = None  # 进程内缓存：一次成功后,所有后续 install 直接复用,不再重下 1.6MB

    def _log(self, msg):
        """下载过程落盘日志，写到 logs/install-<key>.log，方便排查「换源/重复下载」。"""
        try:
            _d = os.path.join(LAUNCHER_DIR, "logs")
            os.makedirs(_d, exist_ok=True)
            _p = os.path.join(_d, f"install-{self.key}.log")
            ts = time.strftime("%Y-%m-%d %H:%M:%S")
            with open(_p, "a", encoding="utf-8") as f:
                f.write(f"[{ts}] {msg}\n")
        except Exception:
            pass

    progress = Signal(int, str)
    done = Signal(str, str)        # (install_dir, version_tag)
    failed = Signal(str)

    # key -> (github_repo, zip 前缀, mirrorchyan_rid, pyappify_内部名)
    #   - 第 3 个是 MirrorChyan 的 rid（README 官方链接）
    #   - 第 4 个是 PyAppify 打包出来的内部名（= 解压后 data/apps/<名> 与 <名>.exe），
    #     它和 launcher key 不一定相同：终末地内部叫 ok-ef，但 launcher 配置用 ok-end-field。
    #     整包(China-setup)解压后需要把 ok-ef 改名/复制对齐成 launcher 期望的名字。
    REPOS = {
        "ok-nte":       ("BnanZ0/ok-nte",                 "ok-nte-win32",      "ok-nte",      "ok-nte"),
        "ok-ww":        ("ok-oldking/ok-wuthering-waves", "ok-ww-win32",        "okww",        "ok-ww"),
        "ok-end-field": ("AliceJump/ok-end-field",         "ok-ef-win32",        "ok-end-field","ok-ef"),
    }

    # 万载云 GitHub 反代（国内直连、免登录免 key、覆盖全部游戏）。
    # 实测：GET <WANZAIYUN_PROXY><原始github链接> 直接 200 吐 octet-stream。
    # 主域名若失效，改 config.json 的 wanzaiyun_proxy 即可，无需改代码。
    WANZAIYUN_PROXY = "https://github.top-host.top/"

    # 万载云页面下拉框「节点」里的全部加速入口（2026-08-28 从 wanzaiyun.com github.js
    # 解混淆 PROXY_LIST 取得，共 17 个）。其中 github.top-host.top / proxy.gitwarp.top
    # 是万载云自家 CDN，其余 15 个是第三方公共 gh-proxy。安装前会并发测速，挑最快的用。
    # 顺序无关紧要——安装时会按实测吞吐重排。
    WANZAIYUN_NODES = [
        "https://gh.xmly.dev/",
        "https://gh-proxy.org/",
        "https://v4.gh-proxy.org/",
        "https://v6.gh-proxy.org/",
        "https://cdn.gh-proxy.org/",
        "https://github.xxlab.tech/",
        "https://gh-proxy.com/",
        "https://gh.b52m.cn/",
        "https://g.blfrp.cn/",
        "https://gh.jasonzeng.dev/",
        "https://gitproxy.mrhjx.cn/",
        "https://github.geekery.cn/",
        "https://ghproxy.sakuramoe.dev/",
        "https://github.cnxiaobai.com/",
        "https://ghproxy.net/",
        "https://proxy.gitwarp.top/",
        "https://github.top-host.top/",
    ]

    def __init__(self, key, install_root, install_dir, cdk="", proxy=None, app=None, parent=None):
        super().__init__(parent)
        self.key = key
        self.install_root = install_root
        # 目标安装目录（绝对路径）。win32.zip 解完后整目录或顶层单层目录应落到这里。
        # 调用方按 config.app["exe"] 反推得出（已实测符合 PyAppify install 行为）。
        self.install_dir = install_dir
        # MirrorChyan CDK（空=不启用快源，run() 自动回退 cnb/GitHub）
        self.cdk = (cdk or "").strip()
        # 万载云反代域名（None=用默认 WANZAIYUN_PROXY）
        self.proxy = (proxy or "").strip() or self.WANZAIYUN_PROXY
        # 调用方传进来的 app dict（含 config["exe"] 期望名）。解完后用来对齐 host 名。
        self.app = app or {}
        # 取消标志位：用户点对话框的「取消」按钮时设为 True，下载/解压循环每 chunk 检查并 early return。
        # 之前是 None 取消按钮 + 无标志位 → 用户被下载困死、连点会多 worker 并发下整包。
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def _cleanup_tmp(self, tmp):
        """取消时清理下载临时目录，避免留半截 zip/7z_installer.exe/7zportable 占空间。"""
        try:
            shutil.rmtree(tmp, ignore_errors=True)
        except Exception:
            pass
        # 发一个静默的「已取消」标记,run() 不会发 failed,UI 不弹错误框
        self.progress.emit(-1, "已取消下载,临时文件已清理")

    def _get_latest_release(self, repo):
        """查 GitHub releases/latest，返回完整 release JSON。

        带本地文件缓存（TTL=RELEASE_CACHE_TTL），避免在「反复安装/刷新」场景里
        把未登录 60 次/小时的 api.github.com 配额打满 → 403 rate limit。
        - 缓存未过期：直接返回缓存，零 API 请求；
        - 缓存过期/缺失：打 API；若命中 403 且本地有缓存，则用缓存兜底（并记日志），
          没有缓存才把 403 作为异常抛出，让 run() 给出清晰提示。
        """
        owner, name = repo.split("/")
        cache_file = os.path.join(LAUNCHER_CACHE_DIR, f"release_{owner}_{name}.json")
        os.makedirs(LAUNCHER_CACHE_DIR, exist_ok=True)

        # 1) 缓存命中且未过期 → 直接用，不再打 API
        if os.path.isfile(cache_file):
            try:
                cached = json.load(open(cache_file, encoding="utf-8"))
                ts = cached.get("_fetched_at", 0)
                if (time.time() - ts) < RELEASE_CACHE_TTL:
                    self._log(f"release 缓存命中（{name}，{int((time.time()-ts))}s 前），跳过 API")
                    return cached
            except Exception:
                pass

        # 2) 打 API
        api = f"https://api.github.com/repos/{repo}/releases/latest"
        req = urllib.request.Request(api, headers={"User-Agent": "WorkBuddy-OKLauncher"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                data = json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code == 403:
                self._log(f"GitHub API 403 限流（{repo}），尝试用本地缓存兜底")
                if os.path.isfile(cache_file):
                    try:
                        return json.load(open(cache_file, encoding="utf-8"))
                    except Exception:
                        pass
                raise RuntimeError(
                    "GitHub API 触发限流（HTTP 403: rate limit exceeded）。\n"
                    "未登录调用 api.github.com 限 60 次/小时，反复安装/刷新已打满。\n"
                    "请稍等约 1 小时再试；或填 MirrorChyan CDK 走国内快源绕开 GitHub。"
                )
            raise
        except Exception:
            # 网络异常：有缓存就用缓存兜底，没有就原样抛出
            if os.path.isfile(cache_file):
                self._log(f"GitHub API 异常，用本地缓存兜底（{name}）")
                try:
                    return json.load(open(cache_file, encoding="utf-8"))
                except Exception:
                    pass
            raise

        # 3) 成功 → 写缓存
        data["_fetched_at"] = time.time()
        try:
            json.dump(data, open(cache_file, "w", encoding="utf-8"), ensure_ascii=False)
            self._log(f"release 已缓存（{name}，{len(data.get('assets', []))} 个资产）")
        except Exception:
            pass
        return data

    def _asset_for(self):
        """调 GitHub releases/latest，找一个 .zip 资产。返回 (url, name, size, tag)。"""
        if self.key not in self.REPOS:
            raise RuntimeError(f"未配置 {self.key} 的 release 仓库")
        repo, *_ = self.REPOS[self.key]
        data = self._get_latest_release(repo)
        for a in data.get("assets", []):
            n = a.get("name", "") or ""
            if n.lower().endswith(".zip"):
                return a["browser_download_url"], n, int(a.get("size", 0) or 0), data.get("tag_name", "")
        raise RuntimeError(f"未在 {repo} 找到 .zip 资产")

    def _scan_local_installer(self, tmp, key):
        """扫描 _dl_<key>/ 里是否已存在上一次下好的安装包，直接复用，完全不打 GitHub API、不重下。

        返回 (zip_path, zip_name, zip_size, is_full) 或 None。
        判定：优先 china-setup 整包(.exe)；否则任意 >50MB 的 .exe 当整包；>5MB 的 .zip 当 host 引导包。
        关键用途：用户之前下到一半/下完但解压失败留下的 _dl_<key>/<name>，本次重装时
        如果不复用就会再去打 api.github.com 查 release（未登录限流 403）→ 卡死。
        所以「本地已有包」时一律优先复用，绕开 API 与下载。
        """
        if not tmp or not os.path.isdir(tmp):
            return None
        cands = []
        for fn in os.listdir(tmp):
            fp = os.path.join(tmp, fn)
            if not os.path.isfile(fp):
                continue
            low = fn.lower()
            sz = os.path.getsize(fp)
            if "china-setup" in low and low.endswith(".exe") and sz > 50 * 1024 * 1024:
                cands.append((fp, fn, sz, True))
            elif low.endswith(".exe") and sz > 50 * 1024 * 1024:
                cands.append((fp, fn, sz, True))
            elif low.endswith(".zip") and sz > 5 * 1024 * 1024:
                cands.append((fp, fn, sz, False))
        if not cands:
            return None
        # 取最大的那个（最可能是完整安装的）
        cands.sort(key=lambda x: x[2], reverse=True)
        fp, fn, sz, is_full = cands[0]
        return fp, fn, sz, is_full

    def _mirror_url(self, tag, asset_name):
        """cnb.cool 镜像直链（国内快）。作者没在 cnb 开 release 镜像时此链接会 404，由 run() 回退 GitHub。"""
        repo, *_ = self.REPOS[self.key]
        owner, name = repo.split("/")
        return f"https://cnb.cool/{owner}/{name}/-/releases/download/{tag}/{asset_name}"

    def _mirrorchyan_url(self):
        """MirrorChyan CDK 加速源。config 填了有效 CDK 才返回临时下载直链，否则返回 None（run() 跳过此项）。

        域名已实测可达；无/无效 CDK 时 API 返回 code!=0，本函数返回 None 让 run() 回退 cnb/GitHub。
        rid 取自各游戏 README 官方链接：ok-nte=ok-nte / ok-ww=okww / ok-end-field=ok-end-field。
        """
        if not self.cdk:
            return None
        # rid 允许 config.json 覆盖（内置值只对已知的 ok-script 系有效）
        rid = mirrorchyan_rid_for(self.key) or (self.REPOS[self.key][2] if self.key in self.REPOS else "")
        if not rid:
            return None
        got = mirrorchyan_latest(rid, self.cdk, user_agent="WorkBuddy-OKLauncher")
        return got[0] if got else None

    # ===== 万载云多节点测速选源 =====
    def _probe(self, url, timeout=4):
        """零流量探测单个源（实现见模块级 _probe_url，供 LiteDownloadWorker 复用）。"""
        return _probe_url(url, timeout)

    def _select_fastest(self, github_url, tag="", asset_name=""):
        """并发测速所有候选源，挑「延迟最低」的那个返回 (label, url, latency_s)。

        候选源 = MirrorChyan(填了CDK) + 万载云 17 节点(两种拼法) + cnb + GitHub 直链。
        万载云节点拼法：<node><github_url>（带协议）优先，失败再试 <node><去协议路径>；
        哪种形式 200 就用哪种。返回 None 表示全部失败。
        """
        import concurrent.futures as _cf

        cands = []  # (label, url)
        # MirrorChyan（私有快源，有 CDK 才进候选）
        mc = self._mirrorchyan_url()
        if mc:
            cands.append(("MirrorChyan(CDK)", mc))
        # 万载云 17 节点：带协议 + 去协议两种拼法都试
        if github_url.startswith("https://github.com/"):
            no_proto = github_url[len("https://"):]
            for nd in self.WANZAIYUN_NODES:
                cands.append((f"万载云 {nd}", nd + github_url))
                cands.append((f"万载云 {nd}(noproto)", nd + no_proto))
            # config.json 里单独配的自定义万载云域名（覆盖默认节点列表）
            custom = (self.proxy or "").strip()
            if custom and custom not in self.WANZAIYUN_NODES:
                cands.append((f"万载云自定义 {custom}", custom + github_url))
                cands.append((f"万载云自定义 {custom}(noproto)", custom + no_proto))
        # cnb 镜像（仅 win32.zip 这类常规资产，整包通常没有）
        if not self._is_full and tag and asset_name:
            mirror = self._mirror_url(tag, asset_name)
            if mirror:
                cands.append(("cnb.cool", mirror))
        # GitHub 直链（兜底，永远能进候选）
        cands.append(("GitHub 直链", github_url))

        self.progress.emit(-1, f"正在测速 {len(cands)} 个下载源（并发，每源只读 1 字节）…")

        def _test(item):
            label, url = item
            ok, lat, cl = self._probe(url)
            return (label, url, ok, lat, cl)

        scored = []
        with _cf.ThreadPoolExecutor(max_workers=20) as ex:
            for res in ex.map(_test, cands):
                label, url, ok, lat, cl = res
                # 必须探测成功且拿到真实文件大小（Content-Length>0 说明该源真有这个文件）
                if ok and cl > 0:
                    scored.append((label, url, lat))
        if not scored:
            return None
        # 按延迟升序，取最近（最快）的源
        scored.sort(key=lambda x: x[2])
        # 测速结束查一次取消标志：避免用户在 17 节点测速阶段点取消后,
        # 选完源继续跑 _stream_download 整包下载,造成"取消无效还在下"的假象
        if getattr(self, "_cancelled", False):
            return None
        return scored  # 返回按延迟升序的完整候选列表 [(label, url, latency_s), ...]

    def _stream_download(self, url, zip_path, total_hint):
        """实际下载循环，复用速度/ETA 进度。返回 total(字节)。失败抛异常（含 urllib.error.HTTPError）。"""
        req = urllib.request.Request(url, headers={"User-Agent": "WorkBuddy-OKLauncher"})
        t0 = time.time()
        host = url.split("//", 1)[-1].split("/", 1)[0]
        self.progress.emit(0, f"正在连接 {host}…")
        # timeout=60：连接或读取任一步超过 60 秒无数据即超时。万载云节点抽风时会卡在
        # "连接建立但不推数据"，旧值 600 会让单次下载挂 10 分钟、用户以为卡死又点 → 并发。
        # 60 秒足够暴露坏源，配合 run() 的「前 3 名换源重试」快速失败退出。
        with urllib.request.urlopen(req, timeout=60) as resp:
            total = int(resp.headers.get("Content-Length") or total_hint or 0)
            got = 0
            chunk = 64 * 1024
            last_emit = 0.0
            with open(zip_path, "wb") as f:
                while True:
                    # 用户点取消则立即中断下载。半截 zip 调用方会清掉 tmp，不会留垃圾。
                    if getattr(self, "_cancelled", False):
                        return 0
                    b = resp.read(chunk)
                    if not b:
                        break
                    f.write(b)
                    got += len(b)
                    now = time.time()
                    if now - last_emit < 0.3 and b:
                        continue
                    last_emit = now
                    elapsed = max(now - t0, 1e-6)
                    speed = got / elapsed
                    speed_mb = speed / 1048576
                    if total > 0:
                        pct = min(99, int(got * 100 / total))
                        remain_b = total - got
                        eta_s = int(remain_b / speed) if speed > 0 else 0
                        eta_str = (
                            f"{eta_s//60}分{eta_s%60}秒" if eta_s >= 60
                            else f"{eta_s}秒"
                        )
                        self.progress.emit(
                            pct,
                            f"下载中 {got/1048576:.1f}/{total/1048576:.1f}MB "
                            f"({pct}%) · {speed_mb:.2f}MB/s · 约剩 {eta_str}",
                        )
                    else:
                        self.progress.emit(
                            -1,
                            f"下载中 {got/1048576:.1f}MB · {speed_mb:.2f}MB/s",
                        )
        return total

    # ===== 完整 NSIS 整包安装支持 =====
    def _setup_asset_for(self):
        """在 release 资产里找「完整安装包」（NSIS setup.exe）。

        优先匹配 *china-setup*.exe（国内版整包，含完整 Python venv + working + cache，
        解压后 working/main.py 直接存在，启动按钮即可直开本体，无需再跑 host 初始化）；
        其次匹配 *setup*.exe。返回 (url, name, size, tag) 或 None（没有整包时回退 win32.zip host）。
        """
        if self.key not in self.REPOS:
            return None
        repo, *_ = self.REPOS[self.key]
        try:
            data = self._get_latest_release(repo)
        except Exception:
            return None
        tag = data.get("tag_name", "")
        best = None
        for a in data.get("assets", []):
            n = (a.get("name", "") or "").lower()
            if not n.endswith(".exe"):
                continue
            if "china-setup" in n:
                return a["browser_download_url"], n, int(a.get("size", 0) or 0), tag
            if "setup" in n and best is None:
                best = (a["browser_download_url"], n, int(a.get("size", 0) or 0), tag)
        return best

    def _ensure_7z(self, tmp=None):
        """返回可用的 7z.exe 路径（解 NSIS 必须 full 7z.exe；7za/7zr 解不了 NSIS）。

        优先级：
          1) 进程内缓存 _SEVENZIP_PATH（一次成功后后续 install 复用,不再装/下）
          2) 持久化 LAUNCHER_7Z_DIR\\7z.exe（成功装好后保留,跨次复用,跨进程复用）
          3) 已知位置：launcher .cache/7zportable/ + PATH + 全局 Program Files
          4) 兜底：下 NSIS 7z2602-x64.exe (1.58 MB),ShellExecuteW+runas 提权静默装
             到 LOCALAPPDATA\\Programs\\7-Zip\\ → 需要用户点一次 UAC 弹窗"是"。
             装好后 7z.exe 落到用户目录,主进程（无论是否 admin）都能直接调,
             后续所有 install 都直接命中 step 2。

        旧 step 4 链路（下 7zr.exe → 解 extra.7z 拿 7z.exe）已彻底删除：
        extra.7z 实际**不含** 7z.exe（os.walk 永远找不到）,UI 看上去一直在
        "测速/连接"，但实际永远解不出能解 NSIS 的 7z.exe。跑 6 次 740 全失败
        也是这条链路的副作用。

        返回 None 表示 4 步全失败（调用方应让用户手动装 7-Zip）。
        """
        import shutil as _sh
        LAUNCHER_CACHE_DIR = os.path.join(LAUNCHER_DIR, ".cache")

        def _verify(path, min_kb=500):
            """检查文件存在且 > min_kb KB, 可信返回 path, 否则 None。"""
            try:
                if path and os.path.isfile(path) and os.path.getsize(path) > min_kb * 1024:
                    return path
            except Exception:
                pass
            return None

        # 1) 进程内缓存
        cached = _verify(InstallWorker._SEVENZIP_PATH)
        if cached:
            return cached
        # 2) 持久化便携目录（成功装好后保留,跨 worker/跨 install 复用）
        persistent = _verify(os.path.join(LAUNCHER_7Z_DIR, "7z.exe"))
        if persistent:
            InstallWorker._SEVENZIP_PATH = persistent
            self._log(f"复用持久化 7z.exe: {persistent}")
            return persistent

        # 3) 已知位置：先扫 launcher 自己的 .cache/7zportable/（用户通常会装 7za）,
        #    再扫 PATH（scoop/choco 等可能装着 full 7z.exe）,再扫全局 Program Files。
        candidates = []
        # 3a) launcher .cache/7zportable/ 子目录
        if os.path.isdir(LAUNCHER_7Z_DIR):
            for name in ("7z.exe", "7za.exe", "7zr.exe"):
                p = _verify(os.path.join(LAUNCHER_7Z_DIR, name))
                if p:
                    candidates.append((f"launcher/.cache/7zportable/{name}", p))
        # 3b) PATH（含 7za/7zr 等独立控制台版,以及 scoop/choco 装的 7z）
        for name in ("7z", "7za", "7zr", "7z.exe", "7za.exe", "7zr.exe"):
            p = _verify(_sh.which(name) or "")
            if p:
                candidates.append((f"PATH/{name}", p))
        # 3c) 全局常见安装位置（含 x86、x64、ProgramW6432、显式 7-Zip 目录）
        roots = [os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"),
                 "C:/Program Files", "C:/Program Files (x86)",
                 os.environ.get("ProgramW6432"),
                 os.environ.get("LOCALAPPDATA"), "C:/Program Files/7-Zip"]
        seen = set()
        for base in roots:
            if not base or not os.path.isdir(base):
                continue
            for sub in ("7-Zip", ""):
                for name in ("7z.exe", "7za.exe", "7zr.exe"):
                    p = _verify(os.path.join(base, sub, name) if sub else os.path.join(base, name))
                    if p and p not in seen:
                        seen.add(p)
                        candidates.append((f"{base}/{sub}/{name}".replace("//", "/"), p))

        # 3-final) 任何候选如果是 full 7z.exe,直接返回（它已能解 NSIS）。
        # 按 candidates 顺序 = 偏好顺序（launcher > PATH > 全局）。
        for label, p in candidates:
            if os.path.basename(p).lower() == "7z.exe":
                InstallWorker._SEVENZIP_PATH = p
                self._log(f"复用 7z.exe: {label} -> {p}")
                return p

        # 没有任何 full 7z.exe（只有 7za/7zr 不行 → 它们解不了 NSIS）
        if candidates:
            self._log(
                f"已知位置只有 7za/7zr（不解 NSIS）：{[(c[0], os.path.basename(c[1])) for c in candidates[:5]]}"
            )
        else:
            self._log("已知位置都未发现 7-Zip，准备提权装 7z2602-x64.exe")

        # 4) 兜底：下 NSIS 7z2602-x64.exe + ShellExecuteW+runas 提权静默装到 LOCALAPPDATA。
        #    任何失败/取消都返回 None，调用方应报错让用户手动装 7-Zip 或放弃。
        return self._admin_install_7zip()

    def _admin_install_7zip(self):
        """兜底：下 NSIS 7z2602-x64.exe → ShellExecuteW+runas 提权静默装到 LOCALAPPDATA。

        NSIS installer (manifest=requiresAdministrator) 静默安装 /S 必须 admin,
        所以即使是写 LOCALAPPDATA 用户目录,也需要先弹一次 UAC 弹窗。
        ShellExecuteW("runas", ...) 触发 UAC,用户同意后 admin 子进程装到:
            %LOCALAPPDATA%\\Programs\\7-Zip\\7z.exe
        装好后主进程（non-admin）也能调,且落到用户目录不受系统保护。

        返回 7z.exe 路径或 None（失败/取消）。
        """
        import ctypes as _ct

        # 准备 installer 保存位置（避免污染 _dl_<key>/ 临时目录,跨 install/跨用户保留）
        installer_dir = os.path.join(LAUNCHER_DIR, ".cache")
        os.makedirs(installer_dir, exist_ok=True)
        setup_exe = os.path.join(installer_dir, "7z_installer.exe")

        # 0) 如果本地已有完整 NSIS installer (>1.4MB,典型 1.58MB),复用,不重下
        if os.path.isfile(setup_exe) and os.path.getsize(setup_exe) > 1_400_000:
            self._log(f"复用本地 NSIS installer: {setup_exe} ({os.path.getsize(setup_exe)/1048576:.1f}MB)")
        else:
            # 下 NSIS 7z2602-x64.exe (1.58MB)。优先测速 → 下到 installer_dir,
            # 总耗时通常 < 3s,且只下一次,跨次复用 (大缓存,跨次零下载)
            url_direct = "https://github.com/ip7z/7zip/releases/download/26.02/7z2602-x64.exe"
            cands = [(f"万载云 {nd}", nd + url_direct) for nd in self.WANZAIYUN_NODES]
            custom = (self.proxy or "").strip()
            if custom and custom not in self.WANZAIYUN_NODES:
                cands.append((f"万载云自定义 {custom}", custom + url_direct))
            _KNOWN_GH_PROXY = [
                "https://gh-proxy.org/",
                "https://ghproxy.com/",
                "https://cdn.gh-proxy.org/",
                "https://gh.xmly.dev/",
            ]
            for nd in _KNOWN_GH_PROXY:
                cands.append((f"备用 {nd}", nd + url_direct))
            cands.append(("GitHub 直链", url_direct))
            self.progress.emit(-1, f"准备 7-Zip NSIS installer：测速 {len(cands)} 个源…")
            scored = []
            import concurrent.futures as _cf
            with _cf.ThreadPoolExecutor(max_workers=20) as ex:
                for r in ex.map(lambda it: (it[0], it[1], self._probe(it[1])), cands):
                    label, url, prob = r
                    ok, lat, cl = prob
                    if ok and cl > 0:
                        scored.append((label, url, lat))
                # 上面是 list comprehension 风格,等价的 map+filter:留给未来重构
            if not scored:
                self._log("7z2602-x64.exe 所有候选源都不可达,放弃自动准备")
                return None
            scored.sort(key=lambda x: x[2])
            last_err = None
            for label, url, lat in scored[:3]:  # 最多试 3 个源,够用
                if getattr(self, "_cancelled", False):
                    return None
                try:
                    self.progress.emit(-1, f"下 7-Zip installer：{label}（{lat*1000:.0f}ms）…")
                    if os.path.isfile(setup_exe):
                        try: os.remove(setup_exe)
                        except Exception: pass
                    self._stream_download(url, setup_exe, 0)
                    if getattr(self, "_cancelled", False):
                        return None
                    if not os.path.isfile(setup_exe) or os.path.getsize(setup_exe) < 1_400_000:
                        self._log(f"NSIS installer 文件异常（{os.path.getsize(setup_exe) if os.path.isfile(setup_exe) else 0}B）")
                        continue
                    self._log(f"NSIS installer 就绪: {setup_exe} ({os.path.getsize(setup_exe)/1048576:.1f}MB)")
                    break
                except Exception as e:
                    last_err = e
                    self._log(f"下 NSIS installer 失败({label}): {e}")
                    continue
            else:
                # 三个源都失败
                self._log(f"NSIS installer 全部失败: {last_err}")
                return None
            if not os.path.isfile(setup_exe) or os.path.getsize(setup_exe) < 1_400_000:
                self._log("NSIS installer 未达成,放弃")
                return None

        # 1) 提权静默装到 LOCALAPPDATA
        install_target = os.path.join(
            os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
            "Programs", "7-Zip"
        )
        # NSIS /D= 路径必须无空格且 forward slashes；UNC/带空格路径常引发 NSIS 自身 bug,
        # 把 LOCALAPPDATA 一般是 C:\\Users\\<name>\\AppData\\Local,安全。
        # 若路径含空格：用短路径 \\?\\,否则直接用绝对路径。
        install_target_nsis = install_target.replace("/", "\\")
        # 如果子目录不存在,有些 NSIS installer 会自动创建,为稳我们 mkdir:
        try:
            os.makedirs(install_target_nsis, exist_ok=True)
        except Exception:
            pass

        args = f'/S /D="{install_target_nsis}"'
        self.progress.emit(-1, f"需要点一次 UAC 弹窗以安装 7-Zip（一次性）→ {install_target_nsis}")
        self._log(f"提权静默装 7-Zip NSIS: {setup_exe} {args}")
        try:
            rc = _ct.windll.shell32.ShellExecuteW(None, "runas", setup_exe, args, None, 0)  # SW_HIDE
        except Exception as e:
            self._log(f"ShellExecuteW 异常: {e}")
            return None
        # ShellExecuteW 返回值 > 32 表示成功(>32 = success),<=32 = error
        if rc <= 32:
            self._log(f"ShellExecuteW runas 失败 rc={rc} (用户可能点了'否'或未登录)")
            return None
        # ShellExecuteW 异步：我们轮询 7z.exe 是否出现在 install_target。
        # 静默 NSIS /S 通常 2-5 秒完成,最长 30 秒（防御性等更久）。
        self.progress.emit(-1, "等待 UAC + NSIS 静默安装完成…")
        target_7z = os.path.join(install_target_nsis, "7z.exe")
        for tick in range(120):  # 60 秒
            if getattr(self, "_cancelled", False):
                return None
            if os.path.isfile(target_7z) and os.path.getsize(target_7z) > 500 * 1024:
                InstallWorker._SEVENZIP_PATH = target_7z
                self._log(f"7-Zip 装好: {target_7z}")
                self.progress.emit(-1, f"7-Zip 就绪：{target_7z}")
                return target_7z
            time.sleep(0.5)
        self._log(f"提权装 7-Zip 超时未发现 7z.exe: {target_7z}")
        return None


    def _extract_nsis(self, setup_file, extract_dir):
        """用 7z 解 NSIS 整包到 extract_dir（NSIS 是公开格式，7z 23+ 直接支持）。"""
        sevenzip = self._ensure_7z(os.path.dirname(setup_file))
        if not sevenzip:
            raise RuntimeError(
                "解压完整安装包需要 7-Zip，但本机未找到且无法自动下载。\n"
                "请到 https://www.7-zip.org 安装 7-Zip 后重试，或重新打开原版启动器完成安装。"
            )
        os.makedirs(extract_dir, exist_ok=True)
        self.progress.emit(-1, "正在解压完整安装包（NSIS，约需 1-2 分钟）…")
        rc = subprocess.run(
            [sevenzip, "x", setup_file, f"-o{extract_dir}", "-y"],
            capture_output=True, text=True,
            creationflags=0x08000000,  # CREATE_NO_WINDOW：不弹黑窗
        )
        if rc.returncode != 0:
            raise RuntimeError(
                "7z 解压完整安装包失败：\n" + (rc.stderr or "")[:500]
                + "\n请把这段发我看看。"
            )

    def run(self):
        # 同 key 并发硬锁：拿不到锁直接退出（调用方守卫已拦，这里是兜底，防 worker 内部重入）
        _lock = InstallWorker._locks.setdefault(self.key, threading.Lock())
        if not _lock.acquire(blocking=False):
            self._log(f"同 key({self.key}) 已有 worker 在跑，本次直接放弃（防并发重复下载）")
            return
        try:
            self._log(f"==== 开始安装 {self.key} ====")
            tmp         = os.path.join(self.install_root, f"_dl_{self.key}")
            extract_dir = os.path.join(tmp, "_extract")
            install_dir = self.install_dir
            for q in (tmp, extract_dir):
                os.makedirs(q, exist_ok=True)

            # 1) 优先复用上次已下好的安装包（_dl_<key>/ 里），完全不打 GitHub API、不重下。
            #    用户之前下到一半/下完但解压失败留下的整包，本次重装直接复用，
            #    既能绕开「反复打 api.github.com 触发 403 限流」，又省 440MB 重下 + D 盘空间。
            local = self._scan_local_installer(tmp, self.key)
            need_download = True
            if local:
                zip_path, zip_name, zip_size, self._is_full = local
                tag = ""
                total = zip_size
                need_download = False
                self._log(f"发现本地安装包，直接复用（跳过 API+下载）：{zip_name} {zip_size/1048576:.0f}MB")
                self.progress.emit(100, f"已存在安装包（{zip_size/1048576:.0f}MB），跳过下载")
            else:
                # 2) 打 GitHub release API（带缓存，避免限流 403）查最新包
                self.progress.emit(-1, "正在查询最新 release…")
                setup = self._setup_asset_for()
                if setup:
                    zip_url, zip_name, zip_size, tag = setup
                    self._is_full = True
                else:
                    zip_url, zip_name, zip_size, tag = self._asset_for()
                    self._is_full = False
                zip_path = os.path.join(tmp, zip_name)
                total = 0
                # 文件名恰好匹配 API 返回的资产名 → 也算复用（不重复下）
                if os.path.isfile(zip_path):
                    _sz = os.path.getsize(zip_path)
                    _enough = (zip_size and _sz >= zip_size * 0.99) or (not zip_size and _sz > 100 * 1024)
                    if _enough:
                        total = _sz
                        need_download = False
                        self._log(f"复用已下载的安装包（{_sz/1048576:.1f}MB），跳过下载")
                        self.progress.emit(100, f"已存在完整安装包（{_sz/1048576:.1f}MB），跳过下载")

            # 用户在查 release / 测速 / 下载前就按了「取消」→ 收工
            if getattr(self, "_cancelled", False):
                self._cleanup_tmp(tmp)
                return

            # 目标已存在：可能是半装(host 引导包)。整包安装直接覆盖——先备份旧目录。
            if os.path.isdir(install_dir):
                if self._is_full:
                    bak = f"{install_dir}.host-bak-{int(time.time())}"
                    try:
                        shutil.move(install_dir, bak)
                        self.progress.emit(-1, f"已备份旧目录到 {bak}")
                    except Exception as e:
                        raise RuntimeError(
                            f"安装目录已存在且无法备份覆盖：{install_dir}\n"
                            f"请先卸载后再装。({e})"
                        )
                else:
                    raise RuntimeError(f"目标已存在：{install_dir}\n请先卸载旧版本后再装。")

            total_mb = zip_size / 1048576 if zip_size else 0
            kind_label = "完整安装包" if self._is_full else "host 引导包"

            if need_download:
                self.progress.emit(-1, f"准备下载 {zip_name}（约 {total_mb:.1f} MB）…")
                # 并发测速所有候选源（万载云 17 节点 + MirrorChyan + cnb + GitHub 直链），挑最快的
                scored = self._select_fastest(zip_url, tag, zip_name)
                if not scored:
                    raise RuntimeError(
                        "所有下载源测速均失败（万载云 17 节点 / MirrorChyan / cnb / GitHub 全超时）。\n"
                        "请检查本机网络是否能访问 GitHub，或稍后重试。"
                    )
                # 取前 3 名源依次尝试（失败换下一个，最多 3 次），避免单源抽风时无限重试/
                # 看起来「一直在换源重复下载」。每次失败删半截 zip，下次从头下。
                top = scored[:3]
                self._log(f"测速完成，候选 {len(scored)} 个，取前 {len(top)} 名依次尝试："
                          + "；".join(f"{l}({lt*1000:.0f}ms)" for l, _, lt in top))
                last_err = None
                for attempt, (label, cu, latency_s) in enumerate(top, 1):
                    if getattr(self, "_cancelled", False):
                        self._cleanup_tmp(tmp)
                        return
                    self._log(f"第{attempt}次下载，选源：{label}（延迟 {latency_s*1000:.0f}ms）")
                    self.progress.emit(
                        -1,
                        f"🚀 第{attempt}次下载，选源：{label}（延迟 {latency_s*1000:.0f}ms）",
                    )
                    try:
                        total = self._stream_download(cu, zip_path, zip_size)
                        break  # 成功即跳出重试循环
                    except Exception as e:
                        last_err = e
                        self._log(f"第{attempt}次下载失败：{e}")
                        self.progress.emit(-1, f"下载失败，换下一个源重试（{attempt}/{len(top)}）")
                        try:
                            if os.path.isfile(zip_path):
                                os.remove(zip_path)
                        except Exception:
                            pass
                    continue
                else:
                    # 3 次都失败：明确报错退出，不再静默重试
                    raise RuntimeError(
                        f"3 次下载均失败（已换 {len(top)} 个源）：{last_err}\n"
                        "请检查网络后重试，或填 MirrorChyan CDK 进一步加速。"
                    )

            real_size = os.path.getsize(zip_path) if os.path.isfile(zip_path) else 0
            if total <= 0:
                total = real_size
            self.progress.emit(100, f"下载完成 {real_size/1048576:.1f}MB, 准备解压")

            if not os.path.isfile(zip_path) or os.path.getsize(zip_path) < 100 * 1024:
                # 下载途中被取消：zip 不完整,直接清理 tmp 退出
                if getattr(self, "_cancelled", False):
                    self._cleanup_tmp(tmp)
                    return
                raise RuntimeError("下载失败或文件过小，请检查网络后重试")

            if getattr(self, "_cancelled", False):
                self._cleanup_tmp(tmp)
                return
            if self._is_full:
                # 整包：用 7z 解 NSIS，再做 PyAppify 内部名 → launcher key 对齐
                self._extract_nsis(zip_path, extract_dir)
                pyapp_key = self.REPOS[self.key][3]      # 如 ok-ef
                expected_exe = os.path.basename(self.app.get("exe", "") or "")
                launcher_key = os.path.splitext(expected_exe)[0] or self.key  # 如 ok-end-field
                # 对齐 data/apps/<pyapp_key> -> <launcher_key>
                inner_src = os.path.join(extract_dir, "data", "apps", pyapp_key)
                inner_dst = os.path.join(extract_dir, "data", "apps", launcher_key)
                if os.path.isdir(inner_src) and not os.path.exists(inner_dst):
                    try:
                        os.rename(inner_src, inner_dst)
                        self.progress.emit(-1, f"已对齐应用目录：{pyapp_key} → {launcher_key}")
                    except Exception as e:
                        self.progress.emit(-1, f"对齐应用目录失败（{e}），将尝试直接启动")
                # 对齐 host exe：<pyapp_key>.exe -> <launcher_key>.exe
                src_exe = os.path.join(extract_dir, pyapp_key + ".exe")
                if os.path.isfile(src_exe) and expected_exe and not os.path.isfile(os.path.join(extract_dir, expected_exe)):
                    try:
                        shutil.copy2(src_exe, os.path.join(extract_dir, expected_exe))
                        self.progress.emit(-1, f"已对齐 host 名：{pyapp_key}.exe → {expected_exe}")
                    except Exception as e:
                        self.progress.emit(-1, f"对齐 host 名失败（{e}），不影响启动")
                # 清理：删掉对齐后多余的旧 host exe（避免 install_dir 里残留两个 exe）
                if os.path.isfile(src_exe) and expected_exe:
                    try:
                        os.remove(src_exe)
                    except Exception:
                        pass
            else:
                # host 引导包：直接解 zip
                self.progress.emit(-1, "正在解压…")
                try:
                    with zipfile.ZipFile(zip_path) as zf:
                        zf.extractall(extract_dir)
                except zipfile.BadZipFile:
                    raise RuntimeError("下载到的不是有效 zip（可能被墙/被代理截断）。可尝试代理或 MirrorChyan CDK 重新下载。")

            self.progress.emit(-1, "正在整理文件…")
            # 自适应平铺：解压目录扫顶层
            #   - 顶层只有一个目录（如 ok-nte\ok-nte\... 或 ok-ef\ok-ef.exe）→ 整目录 move 到 install_dir
            #   - 顶层是多个文件/目录（如 ok-ww.exe, data\, python\）→ 整 extract move 到 install_dir
            top = sorted(os.listdir(extract_dir))
            if len(top) == 1 and os.path.isdir(os.path.join(extract_dir, top[0])):
                shutil.move(os.path.join(extract_dir, top[0]), install_dir)
            else:
                shutil.move(extract_dir, install_dir)

            # host 引导包（非整包）才需要做 host 名对齐；整包已在上面对齐过。
            if not self._is_full:
                expected_exe = os.path.basename(self.app.get("exe", "") or "")
                if expected_exe and os.path.isdir(install_dir):
                    target_exe = os.path.join(install_dir, expected_exe)
                    if not os.path.isfile(target_exe):
                        exes = sorted(
                            f for f in os.listdir(install_dir)
                            if f.lower().endswith(".exe") and os.path.isfile(os.path.join(install_dir, f))
                        )
                        if len(exes) == 1:
                            try:
                                shutil.copy2(os.path.join(install_dir, exes[0]), target_exe)
                                self.progress.emit(-1, f"已对齐 host 名：{exes[0]} → {expected_exe}")
                            except Exception as e:
                                self.progress.emit(-1, f"对齐 host 名失败（不影响解压）：{e}")

            try:
                shutil.rmtree(tmp, ignore_errors=True)
            except Exception:
                pass

            if not os.path.isdir(install_dir):
                raise RuntimeError(f"安装目录未生成：{install_dir}")

            self.progress.emit(100, f"安装完成：{install_dir}")
            self.done.emit(install_dir, tag or "")
        except Exception as e:
            self.failed.emit(str(e))
        finally:
            # 释放同 key 并发锁（覆盖 try 内所有 return / raise / 正常结束）
            try:
                _lock.release()
            except Exception:
                pass
            self._log(f"==== 结束安装 {self.key} ====")


class MirrorUpdater(QThread):
    """后台把目标 tag 拉到本地镜像仓库（只写 launcher/repos/<key>），发真实进度。"""
    progress = Signal(int, str)   # percent（-1 表示未知），text
    done = Signal(str)            # 本地仓库目录
    failed = Signal(str)

    def __init__(self, key, git_url, target_tag, parent=None):
        super().__init__(parent)
        self.key = key
        self.git_url = git_url
        self.target_tag = target_tag

    def _on_progress(self, line):
        pct, text = parse_git_progress(line)
        self.progress.emit(pct, text)

    def run(self):
        try:
            local = ensure_mirror(
                self.key, self.git_url, self.target_tag, self._on_progress
            )
            self.done.emit(local)
        except Exception as e:
            self.failed.emit(str(e))


# ===== 应用：把本地镜像同步到原启动器的 working/（直接覆盖，不备份）=====
# 说明：写的是官方 app 的 working/，属于官方本地安装目录，可写（用户已授权）。
# 不做整目录备份（占空间），但同步只覆盖"代码文件"，运行数据目录/数据库一律保留，
# 且原启动器本身可从仓库 checkout 任意版本做回滚，无需额外备份。

# working/ 里需要保留、绝不从镜像覆盖的运行数据路径（名匹配或后缀匹配）
# 运行数据目录：仅 working **顶层** 才保留（src/data/、src/configs/ 等嵌套同名源码目录必须同步，
# 不能被当成运行数据跳过——ok-end-field 的 src/data/skill_allowlist.py 就栽在这）。
_PRESERVE_TOPLEVEL = {
    "cache", "logs", "config", "configs", "custom_chars", "ok_tasks",
    "screenshots", "data", "ok_templates", "gift_configs",
}
# 工具 / 构建产物目录：任意层级都保留（嵌套的 __pycache__/.git/venv 也要跳过，
# 否则会误删源码目录里的 __pycache__ 触发批量删除拦截）。
_PRESERVE_ANYWHERE = {"__pycache__", ".git", "venv", ".venv"}
_PRESERVE_SUFFIXES = {".db", ".sqlite", ".sqlite3"}


def _is_preserved(rel):
    """rel 是相对 working 的路径（Path.parts）。顶层运行数据目录 OR 任意层工具目录 → 保留。"""
    return rel.parts[0] in _PRESERVE_TOPLEVEL or any(p in _PRESERVE_ANYWHERE for p in rel.parts)


class _UpdateQueue(QObject):
    """「全部更新」队列（用户定稿）：多张卡的更新串行执行（下载 → 应用 → 下一个）。

    串行而不是并行：git 拉取和 working 同步都吃磁盘/网络，并行会把单卡速度拖垮；
    单个失败不中断队列（后面的助手照常更新），失败汇总在 finished 里报。
    """

    item_started = Signal(str, str, str)   # key, display, target
    item_progress = Signal(str, int, str)  # key, pct, text（-1 = 阶段文字）
    item_done = Signal(str, bool, str)     # key, ok, msg
    finished = Signal(int, list)           # 成功数, [(display, err)]

    def __init__(self, parent=None):
        super().__init__(parent)
        self._jobs = []
        self._i = 0
        self._ok = 0
        self._fails = []
        self._worker = None
        self._apply = None

    def enqueue(self, jobs):
        self._jobs = list(jobs)
        self._i = 0
        self._ok = 0
        self._fails = []

    def start(self):
        self._next()

    def _next(self):
        if self._i >= len(self._jobs):
            self.finished.emit(self._ok, self._fails)
            return
        job = self._jobs[self._i]
        self.item_started.emit(job["key"], job["display"], job["target"])
        self._worker = MirrorUpdater(
            job["key"], job["git_url"], job["target"], parent=self)
        self._worker.progress.connect(
            lambda pct, text, k=job["key"]: self.item_progress.emit(k, pct, text))
        self._worker.done.connect(
            lambda local_dir, j=job: self._on_dl_done(j, local_dir))
        self._worker.failed.connect(
            lambda msg, j=job: self._on_item_fail(j, msg))
        self._worker.start()

    def _on_dl_done(self, job, local_dir):
        self._apply = ApplyWorker(
            job["app"], job["target"], local_dir, parent=self)
        self._apply.progress.connect(
            lambda text, k=job["key"]: self.item_progress.emit(k, -1, text))
        self._apply.done.connect(
            lambda ok, msg, j=job: self._on_apply_done(j, ok, msg))
        self._apply.start()

    def _on_apply_done(self, job, ok, msg):
        if ok:
            self._ok += 1
        else:
            self._fails.append((job["display"], msg))
        self.item_done.emit(job["key"], ok, msg)
        self._advance()

    def _on_item_fail(self, job, msg):
        self._fails.append((job["display"], msg))
        self.item_done.emit(job["key"], False, msg)
        self._advance()

    def _advance(self):
        self._i += 1
        QTimer.singleShot(600, self._next)


def _sync_repo_to_working(src_dir, dst_dir):
    """从镜像 src_dir 智能同步到 dst_dir：覆盖代码文件，保留运行数据目录/数据库，
    并删除 working/ 中镜像已移除的孤儿代码文件（仅非保留路径）。

    返回 (ok: bool, msg: str)。返回前会对 dst 目录做最小写入（仅代码文件）+ 删除孤儿。
    """
    import shutil
    from pathlib import Path

    src = Path(src_dir)
    dst = Path(dst_dir)
    if not src.is_dir():
        return False, f"镜像目录不存在: {src_dir}"
    if not dst.is_dir():
        return False, f"目标 working 目录不存在: {dst_dir}"

    copied = skipped = 0
    for src_file in src.rglob("*"):
        if src_file.is_dir():
            continue
        rel = src_file.relative_to(src)
        # 跳过运行数据目录 / 数据库（顶层运行数据 + 任意层工具目录，见 _is_preserved）。
        if _is_preserved(rel):
            skipped += 1
            continue
        if src_file.suffix in _PRESERVE_SUFFIXES:
            skipped += 1
            continue
        dst_file = dst / rel
        dst_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_file, dst_file)
        copied += 1
    # 2026-09-07 修复（「app.json 写 v3.6.7、实际代码还是 v3.6.4」假版本号事故的一半根因）：
    # 镜像仓库如果只有 .git、工作区是空的（checkout 失败但被静默吞掉，见 ensure_mirror），
    # src.rglob("*") 什么都遍历不到 → copied=0，而原来照样 return True，
    # 于是 apply_mirror_to_working 以为同步成功，把 app.json 的 current_version 写成目标版本，
    # 可 working/ 里的代码压根没动 → 启动器显示 v3.6.7、跑起来窗口还是 v3.6.4。
    # 同步 0 个文件 = 明确失败，必须拦住，绝不写假版本号。
    if copied == 0:
        return False, (
            f"镜像目录里没有任何可同步的代码文件：{src_dir}\n"
            f"这通常意味着目标版本 checkout 失败（镜像仓库只有 .git、工作区为空）。\n"
            f"已中止更新，不会修改 app.json 的版本号。"
        )

    # 2026-09-07 修复（异环 v1.3.6→v1.3.12 暴露的第三种静默失败）：
    # 上游版本经常删文件（重构、重命名），只覆盖不删 → working/ 留下"新版本里已经不存在、
    # 但 working/ 里还活着"的孤儿代码文件。轻则 import 报错，重则启动器 UI 走老路径跑到死代码。
    # 例如 ok-nte v1.3.6→v1.3.12 中删了 src/ui/TeamScanner.py / src/ui/common.py /
    # src/ui/midi_player/__init__.py 三个文件，working/ 全留下来了——既不是 v1.3.6 也不是
    # v1.3.12，是个混合鬼胎。
    # 这里扫一遍 working/ 里非保留路径的文件，凡镜像目标版本已删的，一并清掉。
    deleted = 0
    src_files_norm = {str(p.relative_to(src)).replace("\\", "/")
                      for p in src.rglob("*") if p.is_file()}
    for dst_file in dst.rglob("*"):
        if dst_file.is_dir():
            continue
        rel = dst_file.relative_to(dst)
        # 保留路径（运行数据 / 用户配置 / 缓存 / DB / 工具目录）一概不动，见 _is_preserved。
        if _is_preserved(rel):
            continue
        if dst_file.suffix in _PRESERVE_SUFFIXES:
            continue
        rel_norm = str(rel).replace("\\", "/")
        if rel_norm not in src_files_norm:
            try:
                dst_file.unlink()
                deleted += 1
            except OSError:
                # 文件被占用 / 只读等；不强求，宁可留到下次更新
                pass
    return True, (
        f"已同步 {copied} 个代码文件，保留 {skipped} 个运行数据文件，"
        f"清理 {deleted} 个上游已删除的孤儿文件"
    )


def _proc_alive(key):
    """复查：进程表里还有没有该 key 的运行中实例（exe 镜像名 or pythonw 窗口标题）。

    与 _is_process_running 同源（tasklist /V CSV + GBK），只是这里没有 self，
    直接按 key 查。用于 kill 之后验证「真的杀掉了没有」。
    """
    try:
        import csv as _csv
        import io as _io
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        out = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {key}.exe", "/NH"],
            capture_output=True, text=True,
            encoding="gbk", errors="replace", creationflags=flags,
        )
        if f"{key}.exe" in out.stdout.lower():
            return True
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq pythonw.exe",
             "/V", "/FO", "CSV", "/NH"],
            capture_output=True, text=True,
            encoding="gbk", errors="replace", creationflags=flags,
        )
        for row in _csv.reader(_io.StringIO(out.stdout)):
            # CSV: image,pid,session,ses#,mem,status,user,cpu,window title
            if len(row) >= 9 and key in row[8].lower():
                return True
        return False
    except Exception:
        # 查不动就保守认定「还活着」，让调用方中止，绝不留下不一致状态
        return True


def _kill_app_process(app):
    """终止本 app 正在运行的原启动器进程。

    2026-09-07 修复（「已装 v3.6.7 / 实际跑着 v3.6.4」错位状态的根因）：
    原实现 **只** 用 PowerShell CIM 按 CommandLine 匹配 working 目录，但 PyAppify 打包的
    进程 **CommandLine 在 wmic/CIM 视角下被清空**（token 降权）——这一点 `_kill_app_by_title`
    自己的 docstring 里就写着。于是：
        Where-Object { $_ .CommandLine -like "*working_dir*" }   → 永远筛出 0 条
        Stop-Process -ErrorAction SilentlyContinue              → 一次都不执行
        PowerShell 退出码 0                                     → 函数 return True
    `apply_mirror_to_working` 误以为进程已死，继续 `_sync_repo_to_working` 覆盖 working/
    并写 `current_version=v3.6.7`，而 v3.6.4 进程全程活着 → 用户看到版本错位。

    现改为三段：
      ① 先试 CIM CommandLine（对非 PyAppify 的普通 python 进程仍然有效）
      ② 无条件再按窗口标题兜底（_kill_app_by_title —— 窗口标题稳定可见，PyAppify 也吃这招）
      ③ 收尾复查：仍有该 key 存活 → 明确 **return False**，让调用方中止更新，
         绝不留下「文件已换、进程还是老的」不一致状态。
    """
    working_dir = app.get("working", "")
    exe = app.get("exe", "")
    key = _pyapp_title_key(app)
    if not working_dir and not key:
        return True, "无 working / exe 路径，跳过终止"

    # ① CIM CommandLine（对普通 python 进程有效；PyAppify 进程 CommandLine 为空会漏掉，
    #    所以下面 ② 无条件补一次窗口标题兜底，不靠它的返回值）
    if working_dir:
        ps_cmd = (
            "Get-CimInstance Win32_Process -Filter \"Name = 'python.exe' or "
            "Name = 'pythonw.exe'\" | Where-Object { $_.CommandLine -like "
            f"\"*{working_dir}*\" }} | ForEach-Object {{ Stop-Process -Id "
            "$_.ProcessId -Force -ErrorAction SilentlyContinue }}"
        )
        try:
            # text=True 解码 PowerShell 输出可能因 GBK/UTF-8 不匹配抛 UnicodeDecodeError，
            # 显式 errors="replace" 保证 reader 线程不炸、主流程稳定。
            subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
                capture_output=True, text=True, errors="replace", timeout=15,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception:
            # 不致命：② 还有窗口标题兜底
            pass

    # ② 窗口标题兜底（PyAppify 唯一可靠线索，与「强制关闭」按钮同源）
    if key:
        try:
            _kill_app_by_title(key)
        except Exception:
            pass

    # ③ 复查：还有存活就明确报失败，让调用方中止更新而不是留下不一致状态
    if key and _proc_alive(key):
        return False, (
            f"仍有 {key} 进程在运行，未能终止。\n"
            f"可能原因：权限不足，或 UAC 提权弹窗被取消。\n"
            f"请手动关闭 {key} 窗口后重试更新。"
        )
    return True, "已终止运行中的进程"


def _kill_app_by_title(key):
    """按窗口标题关键字精确终止正在运行的原启动器进程。

    与 _is_process_running 监测同源：PyAppify 打包的启动器运行时进程名是内嵌
    pythonw.exe（无独立 ok-nte.exe 镜像名），且 CommandLine 在 wmic 视角被降权清空，
    无法靠 working 目录匹配——但 tasklist /V 的窗口标题稳定可见（如 "ok-nte v1.3.7"）。
    故直接 tasklist 拿 PID 列表后用 taskkill /PID /F 终止，纯 cmd、GBK、零编码坑。

    返回 (ok: bool, msg: str)。
    """
    try:
        import csv as _csv
        import io as _io
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq pythonw.exe", "/V", "/FO", "CSV", "/NH"],
            capture_output=True, text=True,
            encoding="gbk", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        killed = 0
        requested = 0
        for row in _csv.reader(_io.StringIO(out.stdout)):
            # CSV: image,pid,session,ses#,mem,status,user,cpu,window title
            if len(row) >= 9 and key in row[8].lower():
                pid = row[1].strip()
                if pid.isdigit():
                    r = subprocess.run(
                        ["taskkill", "/PID", pid, "/F", "/T"],
                        capture_output=True,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    if r.returncode == 0:
                        killed += 1
                    else:
                        err = (r.stderr or r.stdout).decode("gbk", "replace")
                        if "拒绝访问" in err or r.returncode == 1:
                            # 普通权限被杀拒绝，按需提权重试（弹一次 UAC）。
                            # 注意：runas 是异步的、用户可能取消 UAC，
                            # 绝不能假装已杀掉——只计数「已发起请求」，
                            # 真正是否成功交给调用方 _proc_alive 复查兜底。
                            runas(
                                "taskkill.exe",
                                ["/PID", pid, "/F", "/T"],
                                os.environ.get("SystemRoot", ""),
                            )
                            requested += 1
        if killed or requested:
            parts = [f"已强制关闭 {killed} 个" ] if killed else []
            if requested:
                parts.append(f"已向管理员请求关闭 {requested} 个（若弹窗被取消，请在任务管理器手动结束）")
            return True, "；".join(parts) if parts else "未发现运行中的进程"
        return True, "未发现运行中的进程"
    except Exception as e:  # noqa: BLE001
        return False, f"终止进程失败: {e}"


def _read_working_version(app):
    """回读 working/ 里代码的**真实**版本号（不是 app.json 的展示字段，是 config.py 里
    `version = "..."` 那一行）。

    返回版本字符串（含可选 v 前缀）或 None（找不到/读不出）。
    这是「防假更新」的终检：同步完必须让这里读到的版本 == 目标版本，才允许写 app.json。
    候选路径按各 ok-script 系实际布局：顶层 config.py（ok-ww）与 src/config.py（ok-nte）。
    """
    import re as _re
    working_dir = app.get("working", "")
    if not working_dir:
        return None
    candidates = [
        os.path.join(working_dir, "config.py"),
        os.path.join(working_dir, "src", "config.py"),
    ]
    for path in candidates:
        if not os.path.isfile(path):
            continue
        try:
            txt = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        m = _re.search(r'^\s*version\s*=\s*["\']([^"\']+)["\']', txt, _re.M)
        if m:
            return m.group(1)
    return None


def apply_mirror_to_working(app, target_version, mirror_dir):
    """把 launcher/repos/<key>/ 镜像的 target_version 应用到原启动器 working/。

    流程：①终止运行进程 ②从镜像同步代码文件到 working/ ③**回读 working 真实版本核对**
         ④ 一致才更新 app.json 的 current_version，不一致则**拒绝写入**（绝不留假更新）。
    返回 (ok: bool, msg: str)。失败时绝不半途修改 app.json。
    """
    import json

    working_dir = app.get("working", "")
    app_json = app.get("app_json", "")
    if not working_dir or not app_json:
        return False, "缺少 working/app_json 路径配置"

    ok, msg = _kill_app_process(app)
    if not ok:
        return False, msg

    ok, msg = _sync_repo_to_working(mirror_dir, working_dir)
    if not ok:
        return False, msg

    # 2026-09-07 终极防假更新：**回读 working/ 里代码的真实版本**，必须 == 目标版本。
    # 同步 0 文件（镜像空）、或配置/版本文件没被覆盖、或镜像本身 corrupt，都会在这里被抓出来；
    # 抓出来就**绝不写 app.json**——宁可让用户看到「更新失败」，也不要留下
    # 「显示 v1.3.12、跑起来却是 v1.3.6」的薛定谔状态（本案两次事故的同一张脸）。
    real_version = _read_working_version(app)
    if real_version is None:
        return False, (
            f"代码文件已同步，但 working/ 里读不到真实版本号（config.py version 字段缺失）。\n"
            f"已中止写入 app.json，未留下假版本号。请检查 working/ 是否完整。"
        )
    if _normalize_tag(real_version) != _normalize_tag(target_version):
        return False, (
            f"同步完成但 working/ 真实版本（{real_version}）≠ 目标版本（{target_version}）。\n"
            f"这通常意味着版本文件没被覆盖（镜像可能不完整）。\n"
            f"已中止写入 app.json，未留下假版本号。"
        )

    # 同步成功且真实版本核对一致，再更新 app.json 的当前版本（失败也不影响已同步的代码）
    try:
        with open(app_json, "r", encoding="utf-8") as f:
            data = json.load(f)
        data["current_version"] = target_version
        # 清掉原启动器可能残留的更新中间态
        for k in ("update_state", "update_target_version", "update_error"):
            data.pop(k, None)
        with open(app_json, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception as e:  # noqa: BLE001
        return False, f"代码已同步成功且版本核对通过，但 app.json 写入失败：{e}（可手动修改 current_version）"

    return True, f"已应用 {target_version} 到 working/（已回读核对 working 真实版本一致）"


class ApplyWorker(QThread):
    """后台执行 apply_mirror_to_working，发进度/完成/失败信号。"""
    progress = Signal(str)
    done = Signal(bool, str)   # ok, msg

    def __init__(self, app, target_version, mirror_dir, parent=None):
        super().__init__(parent)
        self.app = app
        self.target_version = target_version
        self.mirror_dir = mirror_dir

    def run(self):
        try:
            self.progress.emit("正在终止应用进程…")
            ok, msg = _kill_app_process(self.app)
            if not ok:
                self.done.emit(False, msg)
                return
            self.progress.emit("正在同步代码到 working 目录（保留运行数据）…")
            ok, msg = _sync_repo_to_working(self.mirror_dir, self.app["working"])
            if not ok:
                self.done.emit(False, msg)
                return
            self.progress.emit("正在更新 app.json 当前版本…")
            import json
            with open(self.app["app_json"], "r", encoding="utf-8") as f:
                data = json.load(f)
            data["current_version"] = self.target_version
            for k in ("update_state", "update_target_version", "update_error"):
                data.pop(k, None)
            with open(self.app["app_json"], "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            self.done.emit(True, f"已应用 {self.target_version} 到 working/")
        except Exception as e:  # noqa: BLE001
            self.done.emit(False, f"应用失败：{e}")


# ===== 仅读取的工具函数（不写任何 app 目录） =====
_APP_JSON_CACHE = {}   # path -> ((st_mtime_ns, st_size), data)


def load_app_json(path):
    """读取助手的 app.json，带 (mtime_ns, size) 感知的缓存。

    轮询链路每 5 秒每张卡都会调用一次，裸 open()+json.load 单次虽小，累积起来
    就是 tubatools 注释里警告的那类问题（"142 个 exe × 8~9 次 syscall
    ≈ 1200 次同步 syscall 卡顿"）。这里用文件签名做失效键：文件内容一变就立即
    重读，语义与原先完全一致（安装/卸载后照样能马上反映），只是省掉了无变化时
    的重复磁盘读。

    返回浅拷贝：顶层写入不会污染缓存对象。
    """
    try:
        st = os.stat(path)
        sig = (st.st_mtime_ns, st.st_size)
    except Exception:
        _APP_JSON_CACHE.pop(path, None)
        return {}
    hit = _APP_JSON_CACHE.get(path)
    if hit is not None and hit[0] == sig:
        try:
            return dict(hit[1])
        except Exception:
            return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f) or {}
    except Exception:
        return {}
    _APP_JSON_CACHE[path] = (sig, data)
    try:
        return dict(data)
    except Exception:
        return {}


def _git_no_prompt_env():
    """子进程环境变量：禁止 git 弹任何凭据输入框。

    2026-10-26 实机教训：试一个 CNB 上不存在的仓库地址时，Git Credential Manager
    弹出了「Enter your credentials for https://cnb.cool/」窗口。而我们所有 git 调用
    都是 `capture_output=True` 的**无终端**子进程——用户看不见原因、我们也收不到输入，
    窗口就一直挂到 timeout（60s/180s），整个更新流程被拖死，还让人误以为卡死。

    公共仓库（本项目只碰 GitHub / CNB 的公开镜像）根本不需要凭据，
    所以一律：禁用凭据助手 + 禁止终端提示 + 禁用 GCM 交互 = **宁可立刻失败，也不要弹窗**。
    """
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "never"
    env["GIT_ASKPASS"] = "echo"
    env["SSH_ASKPASS"] = "echo"
    env["GIT_CONFIG_NOSYSTEM"] = "1"   # 别让系统级 credential.helper 把弹窗带回来
    return env


def _git_cmd(git, args):
    """拼 git 命令行：注入 -c 参数，双重保险确保不会弹凭据框。

    环境变量可能被外层覆盖（例如从 IDE 启动时），所以命令行里再显式关一次。
    """
    return [git,
            "-c", "credential.helper=",
            "-c", "core.askPass=echo"] + list(args)


def _git_run(git, args, repo_dir, timeout=120):
    """跑一条 git 命令，返回 (returncode, stdout, stderr)。

    统一：CREATE_NO_WINDOW（不弹黑窗）、UTF-8 解码 + errors=replace
    （路径可能含中文，GBK/UTF-8 混排也不能崩）、禁止凭据弹窗（见
    _git_no_prompt_env）。
    """
    import subprocess as _sp
    r = _sp.run(_git_cmd(git, args), cwd=repo_dir,
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=timeout,
                env=_git_no_prompt_env(),
                creationflags=getattr(_sp, "CREATE_NO_WINDOW", 0))
    return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()


def _git_repo_dir(app):
    """generic 应用的 git 仓库目录（就是 exe 所在目录）。目录不是 git 仓库返回 ""。"""
    exe = app.get("exe", "") or ""
    d = os.path.dirname(exe) or ""
    if d and os.path.isdir(os.path.join(d, ".git")):
        return d
    return ""


def _git_has_tracked_changes(repo_dir):
    """是否有**受控文件**被改动/暂存。

    注意只看非 '??' 行：未跟踪文件（如用户自己的 .bak、临时脚本）不影响 pull，
    但受控文件被改过就不能自动更新，否则 git 会拒绝甚至覆盖用户改动。
    """
    git = GitVersionFetcher._find_git()
    if not git or not repo_dir:
        return True  # 判不出来按“有改动”处理，宁可不更新
    try:
        rc, out, _ = _git_run(git, ["status", "--porcelain"], repo_dir, timeout=30)
        if rc != 0:
            return True
        for line in out.splitlines():
            # porcelain 前两字符是状态；'??' = 未跟踪，'!!' = 已忽略
            if line[:2].strip() and not line.startswith("??") and not line.startswith("!!"):
                return True
        return False
    except Exception:
        return True


def _git_tag_version(app):
    """通用程序（generic）版本：从安装目录的本地 git 仓库读最新 tag。

    适用场景：既不是 ok-script 系（无 app.json），也不是奇想盒那种 exe+whl
    形态的独立程序。典型如绝区零一条龙——它自带 git 仓库并自行增量更新，
    exe 又是 PyInstaller 打包（**没有 Windows 版本资源**，_exe_file_version
    读出来是空），所以唯一可靠的版本来源就是本地 git tag。

    返回干净版本号（如 'v2.5.1'）；读不到返回 ""（调用方回退占位文案）。
    全程只读本地仓库、不联网、不启动任何 exe。
    """
    exe = app.get("exe", "") or ""
    repo_dir = os.path.dirname(exe) or ""
    if not repo_dir or not os.path.isdir(os.path.join(repo_dir, ".git")):
        return ""
    git = GitVersionFetcher._find_git()
    if not git:
        return ""
    try:
        import subprocess as _sp
        r = _sp.run([git, "describe", "--tags", "--abbrev=0"], cwd=repo_dir,
                    capture_output=True, text=True, encoding="utf-8",
                    errors="replace",
                    creationflags=getattr(_sp, "CREATE_NO_WINDOW", 0))
        v = (r.stdout or "").strip()
        return v if v else ""
    except Exception:
        return ""


def _pyapp_title_key(app):
    """返回用于匹配 PyAppify 窗口标题的内部名（运行态判定 / 强制关闭共用）。

    PyAppify 启动后的窗口标题固定为 '{name} v{ver}'，name 取自 app.json 的 name
    字段，**不等于 exe 文件名**。例如 ok-end-field 的 exe 叫 ok-end-field.exe，但窗口
    标题是 'ok-ef v1.0.83'（app.json name='ok-ef'）。若仍用 exe 基名做标题匹配，会
    永远匹配不到 → 运行态判定 / 强制关闭全部失效（终末地永远显示「已安装」即此因）。
    故优先读 app.json 的 name；读不到（旧包 / 缺配置）才回退 exe 基名，保证不回归。
    """
    try:
        name = (load_app_json(app.get("app_json", "")).get("name", "") or "").strip()
    except Exception:
        name = ""
    if name:
        return name.lower()
    exe = app.get("exe", "") or ""
    return os.path.basename(exe).lower().removesuffix(".exe")


# ==========================================================================
# 进程存活检测：全局单例扫描器
# --------------------------------------------------------------------------
# 【为什么要重写】
# 原先每张 AppCard 各自持有一个 5 秒 QTimer，回调链路
#   refresh_data → refresh_badge → _is_process_running
# 里同步跑两次 tasklist 子进程。N 张卡 = 每 5 秒最多 2N 次子进程创建，且
# tasklist /V 的「窗口标题」列要靠向每个窗口 SendMessage(WM_GETTEXT) 取得，
# 对无响应/繁忙窗口该调用不会超时返回 —— 这正是界面「周期性粘滞、数秒后自行
# 恢复」的根因（旧注释已自认「200 进程会阻塞 2~5 秒」）。
#
# 【借鉴 tubatools（图吧工具箱 WinUI3 版）Backend/GameMonitor】
#   ① 进程/窗口查询一律走 Win32 API 瞬时调用，绝不 spawn tasklist；
#   ② 先验筛（可见性 / 最小化），再对幸存者做昂贵操作（取窗口标题）；
#   其 GameMonitorService 每 2 秒轮询一次也不卡，靠的就是这两条。
#   ③ 扫描放后台线程，结果经信号回主线程消费，UI 线程零阻塞。
#   它没有照搬其「独立后端进程 + 命名管道」架构 —— 那是 .NET 项目做法，
#   在 Python 单文件里 Qt 的 queued 信号槽已等价，搞 IPC 属过度设计。
# ==========================================================================

PROC_SCAN_TTL = 3.0          # 缓存有效期（秒）。必须 < 心跳间隔 5s，保证每次心跳都能取到新值
PROC_MSG_TIMEOUT_MS = 200    # 单个窗口取标题的硬超时（毫秒），把「可能无限挂」变成有界
PROC_KEY_TTL = 60.0          # _pyapp_title_key() 结果缓存时长（秒）

# --- Win32 基础声明（模块级一次性绑定，失败则全部降级到 tasklist）---
_user32 = None
_kernel32 = None
_PTR_T = None                # DWORD_PTR / ULONG_PTR：随位数自适应，避免句柄截断
try:
    from ctypes import wintypes
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _PTR_T = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong
    # BUG 防线：ctypes 默认把指针当 c_int，64 位上会截断 HWND/HANDLE。
    # 故所有 Win32 调用必须显式声明 argtypes/restype。
    _kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _kernel32.Process32FirstW.argtypes = [wintypes.HANDLE,
                                          ctypes.c_void_p]
    _kernel32.Process32FirstW.restype = wintypes.BOOL
    _kernel32.Process32NextW.argtypes = [wintypes.HANDLE,
                                         ctypes.c_void_p]
    _kernel32.Process32NextW.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL

    _WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    _user32.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
    _user32.EnumWindows.restype = wintypes.BOOL
    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND,
                                                 ctypes.POINTER(wintypes.DWORD)]
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _user32.IsWindowVisible.argtypes = [wintypes.HWND]
    _user32.IsWindowVisible.restype = wintypes.BOOL
    _user32.IsIconic.argtypes = [wintypes.HWND]
    _user32.IsIconic.restype = wintypes.BOOL
    _user32.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, _PTR_T,
                                            _PTR_T, wintypes.UINT, wintypes.UINT,
                                            ctypes.POINTER(_PTR_T)]
    _user32.SendMessageTimeoutW.restype = _PTR_T
except Exception:
    # WinDLL 取不到时全部降级到 tasklist 路径。
    # 注意：_PTR_T 必须仍给出合法类型，否则下方 _PROCESSENTRY32W 的字段声明
    # 会因收到 None 而直接抛错，反而让整个模块无法导入。
    _user32 = None
    _kernel32 = None
    try:
        _PTR_T = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong
    except Exception:
        _PTR_T = ctypes.c_ulong

_WM_GETTEXT = 0x000D
_SMTO_ABORTIFHUNG = 0x0002
_SMTO_BLOCK = 0x0001
_TH32CS_SNAPPROCESS = 0x00000002


def _proc_force_tasklist():
    """人工降级开关：环境变量 LAUNCHER_PROC_FORCE_TASKLIST=1 时走旧路径。"""
    return os.environ.get("LAUNCHER_PROC_FORCE_TASKLIST") == "1"


class _PROCESSENTRY32W(ctypes.Structure):
    """PROCESSENTRY32W。注意 th32DefaultHeapID 是 ULONG_PTR，宽度随位数变化。"""
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", _PTR_T),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


def _win_pid_names():
    """一次快照枚举全部进程 → {pid(int): 'name.exe'} 小写。纯内存，约 1~3ms。

    失败返回 None（调用方降级到 tasklist）。取代原来的
    `tasklist /FI "IMAGENAME eq <key>.exe"` —— 后者每个 key 都要 spawn 一次子进程。
    """
    if _kernel32 is None or _proc_force_tasklist():
        return None
    try:
        snap = _kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
        if not snap or snap == ctypes.c_void_p(-1).value:
            return None
        try:
            entry = _PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(entry)
            ok = _kernel32.Process32FirstW(snap, ctypes.byref(entry))
            if not ok:
                return None
            out = {}
            while ok:
                try:
                    out[int(entry.th32ProcessID)] = (entry.szExeFile or "").lower()
                except Exception:
                    pass
                ok = _kernel32.Process32NextW(snap, ctypes.byref(entry))
            return out or None
        finally:
            try:
                _kernel32.CloseHandle(snap)
            except Exception:
                pass
    except Exception:
        return None


def _win_titles_for(pids):
    """取指定 pid 集合的窗口标题 → {pid: title_lower}。

    取代原来的 `tasklist /V /FO CSV` —— 后者对每个窗口 SendMessage(WM_GETTEXT)
    且不设超时，遇到无响应窗口会一直挂住（旧卡顿的主因）。

    三层过滤（借鉴 tubatools GameMonitorService.DetectForegroundGame）：
      ① GetWindowThreadProcessId 按 pid 预筛（纯查表，不发任何消息）
      ② IsWindowVisible / IsIconic 先验筛掉不可见与最小化窗口
      ③ 仅对幸存者 SendMessageTimeoutW(SMTO_ABORTIFHUNG, 200ms) 取标题
    """
    if _user32 is None or not pids:
        return {}
    want = set(int(p) for p in pids)
    hwnds = []

    def _collect(h, _l):
        try:
            hwnds.append(h)
        except Exception:
            pass
        return True

    found = {}
    try:
        _user32.EnumWindows(_WNDENUMPROC(_collect), 0)
    except Exception:
        return {}
    if not hwnds:
        return {}

    buf_chars = 512
    for h in hwnds:
        try:
            pid_box = wintypes.DWORD(0)
            _user32.GetWindowThreadProcessId(h, ctypes.byref(pid_box))
            pid = int(pid_box.value)
            if pid not in want:
                continue
            # ② 不再按「可见 / 最小化」筛窗口：助手最小化到任务栏或隐藏到托盘时，
            #    进程仍在跑、主窗口标题仍可读；跳过它们会把「运行中」误判成「没启动」
            #    （用户实机反馈：缩小/最小化助手窗口后启动器显示未启动）。
            #    这里只按 pid 归属筛，标题含 key 子串即命中；对无响应窗口有 200ms 上限保护。
            buf = ctypes.create_unicode_buffer(buf_chars)
            got = _PTR_T(0)
            # ③ 带超时+遇挂起立即放弃，最多 200ms/窗口
            ok = _user32.SendMessageTimeoutW(
                h, _WM_GETTEXT, buf_chars,
                ctypes.cast(buf, ctypes.c_void_p).value,
                _SMTO_ABORTIFHUNG | _SMTO_BLOCK, PROC_MSG_TIMEOUT_MS,
                ctypes.byref(got))
            if ok and got.value:
                title = (buf.value or "").strip().lower()
                if title:
                    # 同一个 pid 通常有多个窗口（主窗口 + 隐藏的托盘/标题栏助手窗口）。
                    # 必须把所有窗口标题拼起来，不能只留第一个——最小化时先枚举到的
                    # 隐藏窗口标题（如 _q_titlebar / QTrayIconMessageWindow）会盖住主
                    # 窗口标题，导致「运行中」被误判成「没启动」。
                    found[pid] = (found.get(pid, "") + " " + title).strip()
        except Exception:
            continue
    return found


def _tasklist_fallback_names():
    """ctypes 不可用时的降级路径：tasklist /FO CSV /NH（**不带 /V**，避免取标题挂起）。

    返回 {pid: name_lower}。保留 GBK 解码——比 PowerShell 的 UTF-16 更稳。
    """
    try:
        import csv as _csv
        import io as _io
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        out = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"],
            capture_output=True, text=True,
            encoding="gbk", errors="replace", creationflags=flags, timeout=10,
        )
        names = {}
        for row in _csv.reader(_io.StringIO(out.stdout or "")):
            if len(row) >= 2:
                try:
                    names[int(row[1].strip('"'))] = row[0].strip('"').lower()
                except Exception:
                    continue
        return names
    except Exception:
        return {}


def scan_running(keys):
    """一次调用判定所有 key 是否在跑 → {key: bool}。无子进程、无 Qt 依赖、线程安全。

    判定优先级（与原 _is_process_running 语义保持一致）：
      ① 进程表里存在 '<key>.exe' 镜像名 → 命中（覆盖 Electron / 独立 exe 的 lite 卡，
         如 whimbox / onedragon-zzz）
      ② 否则走 PyAppify 形态：真实进程名是内嵌的 pythonw.exe，按窗口标题含 key 子串判定
         （异环标题含 "ok-nte"、鸣潮含 "ok-ww" 等）
    """
    keys = [k for k in (keys or ()) if k]
    result = {k: False for k in keys}
    if not keys:
        return result
    try:
        names = _win_pid_names()
        if not names:
            names = _tasklist_fallback_names()
        if not names:
            return result

        all_names = set(names.values())
        rest = []
        for k in keys:
            exe_name = k if k.endswith(".exe") else (k + ".exe")
            if exe_name in all_names:
                result[k] = True
            else:
                rest.append(k)
        if not rest:
            return result

        # ② 只在没被 ① 判定的 key 上做窗口标题匹配
        py_pids = [pid for pid, n in names.items() if n == "pythonw.exe"]
        if py_pids:
            titles = _win_titles_for(py_pids)
            if titles:
                for k in rest:
                    for t in titles.values():
                        if k in t:
                            result[k] = True
                            break
    except Exception:
        pass
    return result


class ProcScanWorker(QThread):
    """一次性扫描工作线程。

    【Qt 铁律】run() 里只允许调用纯函数、产出纯 Python 值，**绝不触碰任何
    QWidget / QPixmap**。结果经 Signal(dict) 跨线程 queued 回到主线程消费。
    """
    result = Signal(dict)

    def __init__(self, keys, parent=None):
        super().__init__(parent)
        self._keys = list(keys or ())

    def run(self):
        try:
            data = scan_running(self._keys) or {}
        except Exception:
            data = {}
        try:
            self.result.emit(data)
        except Exception:
            pass


class ProcScanner(QObject):
    """主线程单例：持有 TTL 缓存并驱动扫描线程。

    所有状态只在主线程读写（register/get/put/request/_on_result），因此无需加锁；
    scan_running() 是无状态纯函数，被主线程（prime）与工作线程同时调用也安全。
    """
    updated = Signal(dict)   # 扫描完成通知，卡片可订阅以立即刷新

    def __init__(self, parent=None):
        super().__init__(parent)
        self._registry = {}      # key -> bool（既是注册表也是缓存）
        self._ts = 0.0           # 上次成功采样的 time.time()
        self._inflight = False
        self._worker = None

    # ---- 主线程 API ----
    def register(self, key):
        """登记关注的 key。幂等，重复调用无副作用。"""
        if key:
            self._registry.setdefault(key, False)

    def get(self, key):
        """读缓存 → (命中?, 是否运行)。TTL 内才算命中。"""
        if key not in self._registry:
            return (False, False)
        fresh = (time.time() - self._ts) < PROC_SCAN_TTL
        return (fresh, bool(self._registry.get(key)))

    def put(self, key, val):
        """主线程直接写缓存（prime / 外部已知状态时同步）。"""
        if key:
            self._registry[key] = bool(val)

    def invalidate(self):
        """强制使缓存过期：下一次 get() 会 miss，request() 会立即重扫。

        用于「刚杀掉进程 / 刚启动进程」后立即反映状态，不必等下一个 TTL。
        """
        self._ts = 0.0

    def request(self, force=False):
        """心跳驱动的异步扫描入口。TTL 未过或有任务在飞则直接返回。"""
        try:
            if self._inflight:
                return
            if not force and (time.time() - self._ts) < PROC_SCAN_TTL:
                return
            keys = list(self._registry.keys())
            if not keys:
                return
            self._inflight = True
            w = ProcScanWorker(keys, self)
            w.result.connect(self._on_result)
            w.finished.connect(w.deleteLater)
            w.finished.connect(self._clear_worker)
            self._worker = w
            w.start()
        except Exception:
            self._inflight = False

    def prime(self, key):
        """冷启动 / 强制时在主线程同步快扫一次。

        现在成本约 10~30ms（且有每窗口 200ms 硬上限保护），可接受。冷启动首帧
        必须有值，否则会在第一个心跳周期里显示错误状态。
        """
        try:
            val = bool((scan_running([key]) or {}).get(key, False))
        except Exception:
            val = False
        self._registry[key] = val
        self._ts = time.time()   # prime 本身即一次有效采样
        return val

    # ---- 内部 ----
    def _clear_worker(self):
        self._worker = None

    def _on_result(self, data):
        self._inflight = False
        try:
            for k in self._registry.keys():
                self._registry[k] = bool((data or {}).get(k, False))
            self._ts = time.time()
        except Exception:
            pass
        try:
            self.updated.emit(dict(self._registry))
        except Exception:
            pass

    def shutdown(self):
        """退出时调用：避免 "QThread: Destroyed while thread is still running"。"""
        w = self._worker
        if w is not None and w.isRunning():
            try:
                w.requestInterruption()
                w.wait(2000)
            except Exception:
                pass
        self._worker = None
        self._inflight = False


_PROC_SCANNER = None


def proc_scanner():
    """全局单例 ProcScanner。"""
    global _PROC_SCANNER
    if _PROC_SCANNER is None:
        _PROC_SCANNER = ProcScanner(QApplication.instance())
    return _PROC_SCANNER


class HeartBeat(QObject):
    """全局单一心跳，取代 N 张卡片各自相位随机的 5 秒 QTimer。

    收益有两层：
      ① N 个随机相位 → 1 个确定时刻，卡顿不再随机分布；
      ② 配合 ProcScanner 的 TTL 缓存，一个心跳周期只触发**一次**扫描
         （现在是每 5 秒 2N 次 subprocess）。
    借鉴 tubatools：它也用后台线程 + 固定间隔轮询，只是位于独立后端进程。
    """
    tick = Signal()
    INTERVAL_MS = 5000

    def __init__(self, parent=None):
        super().__init__(parent)
        self._timer = QTimer(self)
        self._timer.setInterval(self.INTERVAL_MS)
        self._timer.timeout.connect(self._on_tick)
        self._enabled = False

    def set_enabled(self, on):
        """窗口最小化/切到无关页时暂停轮询，恢复时由调用方 request(force=True)。"""
        on = bool(on)
        if on == self._enabled:
            return
        self._enabled = on
        try:
            if on:
                self._timer.start()
            else:
                self._timer.stop()
        except Exception:
            pass

    def start(self):
        self.set_enabled(True)

    def _on_tick(self):
        try:
            proc_scanner().request()
        except Exception:
            pass
        try:
            self.tick.emit()
        except Exception:
            pass


_HEARTBEAT = None


def heartbeat():
    """全局单例心跳。"""
    global _HEARTBEAT
    if _HEARTBEAT is None:
        _HEARTBEAT = HeartBeat(QApplication.instance())
    return _HEARTBEAT


def get_current_profile(data):
    """返回当前 profile 字典（根据 current_profile 从 profiles 里找）。"""
    name = data.get("current_profile", "China")
    for p in data.get("profiles", []) or []:
        if p.get("name") == name:
            return p
    if data.get("profiles"):
        return data["profiles"][0]
    return {}


def make_icon(path):
    try:
        if path and os.path.isfile(path):
            pm = QPixmap(path)
            if not pm.isNull():
                return QIcon(pm)
    except Exception:
        pass
    try:
        return FluentIcon.GAME.icon()
    except Exception:
        return QIcon()


def _sum_size(path):
    """递归计算文件/目录字节数。不存在返回 0；被占用的文件跳过不抛异常。"""
    if not os.path.exists(path):
        return 0
    if os.path.isfile(path):
        try:
            return os.path.getsize(path)
        except OSError:
            return 0
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            fp = os.path.join(root, f)
            try:
                total += os.path.getsize(fp)
            except OSError:
                pass
    return total


def _human_size(n):
    """字节数转人类可读（B / KB / MB / GB）。"""
    try:
        n = int(n)
    except Exception:
        return "?"
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n/1024:.1f} KB"
    if n < 1024 * 1024 * 1024:
        return f"{n/1024/1024:.1f} MB"
    return f"{n/1024/1024/1024:.2f} GB"


# ================= 本地游戏本体扫描（显卡驱动式「检测到游戏→引导装助手」） =================
# 2026-08-29 在用户本机实测过的识别方式（证据）：
#   - WeGame 鸣潮：注册表 HKLM\...\Uninstall\鸣潮 的 InstallSource 直接就是游戏根
#     （D:\WeGameApps\rail_apps\Wuthering Waves(2002137)），本体 exe 在
#     Client\Binaries\Win64\Client-Win64-Shipping.exe（深 3）
#   - TapTap 异环：D:\Taptap\PC Games\714119\Neverness To Everness\...，
#     本体 exe 在 Client\WindowsNoEditor\HT\Binaries\Win64\HTGame.exe（深 6，无注册表项）
#   - TapTap 终末地：D:\Taptap\PC Games\232326\games\Endfield Game\Endfield.exe（深 2）
# 原则：**注册表/渠道目录只当「线索」，最终以标志性 exe 的存在为准**——
#   实测注册表里「鸣潮助手」（WeGame 官方 aki 助手）也含"鸣潮"二字，但它的目录里
#   没有游戏本体 exe，天然不会误报；关键词 "NTE" 会误命中 "Python Interpreter"，
#   已从关键词表剔除。
GAME_SIGNATURES = {
    "ok-nte": {
        "display": "异环",
        "keywords": ["异环", "neverness to everness"],   # 注册表 DisplayName 小写匹配
        "game_exe": "HTGame.exe",
    },
    "ok-ww": {
        "display": "鸣潮",
        "keywords": ["鸣潮", "wuthering waves"],
        "game_exe": "Client-Win64-Shipping.exe",
    },
    "ok-end-field": {
        "display": "终末地",
        "keywords": ["终末地", "endfield"],
        "game_exe": "Endfield.exe",
    },
}

# walk 找 exe 的最大目录深度（异环 HTGame.exe 从渠道 id 目录起算深 6，留 1 层余量）
_GAME_SCAN_MAX_DEPTH = 7
# walk 剪枝：纯工程/缓存目录直接跳过，省时间
_GAME_SCAN_PRUNE = {".git", "__pycache__", "tcls", "wegamelauncher", "engine",
                    "content", "paks", "plugins"}


def _iter_uninstall_entries():
    """遍历 3 个 Uninstall 键，yield (DisplayName, InstallSource, InstallLocation, UninstallString)。"""
    import winreg
    for hive, path in (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER,  r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ):
        try:
            root = winreg.OpenKey(hive, path)
        except OSError:
            continue
        i = 0
        while True:
            try:
                sub = winreg.EnumKey(root, i); i += 1
            except OSError:
                break
            try:
                k = winreg.OpenKey(root, sub)
            except OSError:
                continue

            def _q(name, _k=k):
                try:
                    v, _ = winreg.QueryValueEx(_k, name)
                    return str(v)
                except OSError:
                    return ""
            yield (_q("DisplayName"), _q("InstallSource"), _q("InstallLocation"),
                   _q("UninstallString"))


def _channel_game_roots():
    """常见渠道游戏库根目录（存在才返回）。实测用户本机有效的是 TapTap 与 WeGame rail_apps。"""
    roots = []
    for drv in "CDEF":
        for rel in ("Taptap/PC Games", "WeGameApps/rail_apps"):
            p = f"{drv}:/{rel}"
            if os.path.isdir(p):
                roots.append(p)
    return roots


def _find_exe_limited(root, exe_name, max_depth=_GAME_SCAN_MAX_DEPTH):
    """限深 walk 找 exe。命中返回完整路径，否则 ""。"""
    root = os.path.normpath(root)
    base = root.count(os.sep)
    exe_low = exe_name.lower()
    for cur, dirs, files in os.walk(root):
        if cur.count(os.sep) - base >= max_depth:
            dirs[:] = []          # 到深限，不再下钻
        low = {f.lower() for f in files}
        if exe_low in low:
            p = os.path.join(cur, exe_name)
            if os.path.isfile(p):
                return p
        dirs[:] = [d for d in dirs if d.lower() not in _GAME_SCAN_PRUNE]
    return ""


def scan_local_game(key):
    """扫描本机某个游戏本体。命中返回游戏 exe 完整路径，否则 ""。

    线索来源（按序）：
      1) 注册表 Uninstall 项里 DisplayName 含关键词 → 取 InstallSource/InstallLocation/
         UninstallString 所在目录当候选根
      2) 渠道游戏库（Taptap/PC Games、WeGameApps/rail_apps）下每个子目录当候选根
    对每个候选根限深 walk 找标志性 exe——exe 存在才算数（线索会骗人，exe 不会）。
    """
    sig = GAME_SIGNATURES.get(key)
    if not sig:
        return ""
    exe = sig["game_exe"]
    kws = sig["keywords"]
    cands = []

    # 1) 注册表线索
    for name, src, loc, unins in _iter_uninstall_entries():
        if not name or not any(kw in name.lower() for kw in kws):
            continue
        for p in (src, loc, os.path.dirname((unins or "").strip('"'))):
            p = (p or "").strip().strip('"')
            if p and os.path.isdir(p):
                cands.append(os.path.normpath(p))

    # 2) 渠道库兜底
    for base in _channel_game_roots():
        try:
            for sub in os.listdir(base):
                p = os.path.join(base, sub)
                if os.path.isdir(p):
                    cands.append(os.path.normpath(p))
        except OSError:
            continue

    # 逐候选找（去重防重复 walk 大目录）
    seen = set()
    for root in cands:
        if root in seen:
            continue
        seen.add(root)
        hit = _find_exe_limited(root, exe)
        if hit:
            return hit
    return ""


def _exe_file_version(path):
    """读 exe 的 FileVersion 资源（如 "2.1.1"），读不到返回 ""。"""
    try:
        from ctypes import wintypes  # 局部导入：模块级未引入 wintypes（与 send_to_trash 同风格）
        size = ctypes.windll.version.GetFileVersionInfoSizeW(path, None)
        if not size:
            return ""
        data = ctypes.create_string_buffer(size)
        if not ctypes.windll.version.GetFileVersionInfoW(path, 0, size, data):
            return ""
        val = ctypes.c_void_p()
        ln = wintypes.UINT()
        if not ctypes.windll.version.VerQueryValueW(
                data, "\\VarFileInfo\\Translation", ctypes.byref(val), ctypes.byref(ln)):
            return ""
        trans = ctypes.cast(val, ctypes.POINTER(wintypes.WORD * 2)).contents
        key = "\\StringFileInfo\\%04x%04x\\FileVersion" % (trans[0], trans[1])
        if not ctypes.windll.version.VerQueryValueW(data, key, ctypes.byref(val), ctypes.byref(ln)):
            return ""
        return ctypes.wstring_at(val, ln.value - 1).strip()
    except Exception:
        return ""


def _site_pkg_version(lib_dir, pkg):
    """从 site-packages 里的 <pkg>-<ver>.dist-info 目录名读已安装包版本。"""
    try:
        pre = (pkg + "-").lower()
        for n in os.listdir(lib_dir):
            ln = n.lower()
            if ln.startswith(pre) and ln.endswith(".dist-info"):
                return n[len(pkg) + 1:-len(".dist-info")]
    except Exception:
        pass
    return ""


def _dir_writable(d):
    """真写一个临时文件测可写性——os.access 在 Windows UAC 虚拟化下会谎报 True。"""
    try:
        if not os.path.isdir(d):
            return False
        p = os.path.join(d, "__wb_wtest__")
        with open(p, "w") as f:
            f.write("x")
        os.remove(p)
        return True
    except Exception:
        return False


def _embedded_user_site(py_dir):
    """内嵌 python 对应的「用户级」site-packages（pip 不可写时的静默回退落点）。

    %APPDATA%\\Python\\Python3xx\\site-packages。实测（2026-10-02）：该目录在
    sys.path 里排在内嵌 site-packages **之前**，两边都装时 App import 到的是它。
    """
    try:
        best = ""
        for n in os.listdir(py_dir):
            ln = n.lower()
            # 注意：目录里同时有 python3.dll（ABI 转发壳）和 python312.dll（真身），
            # 必须取版本号最长的那个，否则会拼出不存在的 Python3 用户目录
            if ln.startswith("python3") and ln.endswith(".dll"):
                v = ln[6:-4]
                if v.isdigit() and len(v) > len(best):
                    best = v
        if best:
            base = os.environ.get("APPDATA", "")
            if base:
                return os.path.join(base, "Python",
                                    "Python%s" % best, "site-packages")
    except Exception:
        pass
    return ""


def _lite_backend_version(app):
    """lite 助手的后端版本——按 sys.path 的真实 import 优先级找：用户目录 > 内嵌。

    注意：奇想盒有**三套互不相干的版本号**：前端 App（exe FileVersion，如 2.1.1）、
    后端 Python 包（如 2.4.9）、仓库 release tag（如 3.1.0）。必须分开显示，
    否则用户会以为「选了 2.4.6 却更新成 2.4.9」。

    2026-10-02 实测教训：pip 在目标目录不可写时会静默把包装进用户目录并返回 0
    （启动器曾误报"后端更新完成"，卡片却显示"未知"）——而用户目录在 sys.path
    里排在 site-packages 之前、App 真正 import 的就是它，所以必须先查它。
    """
    emb = os.path.join(os.path.dirname(app.get("exe", "") or ""), "python-embedded")
    us = _embedded_user_site(emb)
    v = _site_pkg_version(us, "whimbox") if us else ""
    if v:
        return v
    return _site_pkg_version(os.path.join(emb, "Lib", "site-packages"), "whimbox")


class SelfUpdateWorker(QThread):
    """启动器自身更新检查：查本项目 GitHub releases → 与 APP_VERSION 比较。

    与 LiteReleaseCheckWorker 的区别：
      - 查的是启动器自己的仓库（不是被管理的游戏）
      - 关心「有没有比 APP_VERSION 新的正式版」，预发布（prerelease）默认不提示，
        除非用户显式要求（include_pre=True）
      - 资产认 game-launcher-hub-*.exe（单文件 exe），下载复用 LiteDownloadWorker
        （万载云多节点测速），所以国内直连 GitHub 被掐也能下

    同样带本地缓存（TTL=RELEASE_CACHE_TTL）：api.github.com 未登录限 60 次/小时，
    启动就查一次的话必须缓存，否则一天开几十次就 403 了。
    """

    done = Signal(object)   # dict: {current, latest, has_new, prerelease, body, url, size, from_cache}
    failed = Signal(str)

    def __init__(self, repo, include_pre=False, parent=None):
        super().__init__(parent)
        self._repo = repo
        self._include_pre = include_pre

    def run(self):
        try:
            owner, name = self._repo.split("/")
            cache_file = os.path.join(LAUNCHER_CACHE_DIR,
                                      f"selfrelease_{owner}_{name}.json")
            os.makedirs(LAUNCHER_CACHE_DIR, exist_ok=True)

            data = None
            from_cache = False
            # 1) 缓存命中且未过期 → 直接用，零 API 请求
            if os.path.isfile(cache_file):
                try:
                    with open(cache_file, encoding="utf-8") as f:
                        cached = json.load(f)
                    if (time.time() - cached.get("_fetched_at", 0)) < RELEASE_CACHE_TTL:
                        data, from_cache = cached.get("data"), True
                except Exception:
                    pass

            # 2) 打 API（用 releases 而非 /latest：要自己过滤 draft/prerelease）
            if data is None:
                url = (f"https://api.github.com/repos/{owner}/{name}"
                       f"/releases?per_page=20")
                req = urllib.request.Request(url, headers={
                    "User-Agent": "game-launcher-hub",
                    "Accept": "application/vnd.github+json",
                })
                try:
                    with urllib.request.urlopen(req, timeout=30) as resp:
                        rels = json.loads(resp.read().decode())
                except urllib.error.HTTPError as e:
                    if e.code == 403:
                        # 限流：有缓存就拿过期缓存兜底，没有才报错
                        if os.path.isfile(cache_file):
                            try:
                                with open(cache_file, encoding="utf-8") as f:
                                    data = json.load(f).get("data")
                                if data:
                                    from_cache = True
                            except Exception:
                                pass
                        if not data:
                            raise RuntimeError(
                                "GitHub API 触发限流（HTTP 403: rate limit exceeded）。\n"
                                "未登录调用 api.github.com 限 60 次/小时。\n"
                                "请稍等约 1 小时再试。")
                    else:
                        raise

                if data is None:
                    data = self._pick(rels or [])
                    try:
                        with open(cache_file, "w", encoding="utf-8") as f:
                            json.dump({"_fetched_at": time.time(), "data": data},
                                      f, ensure_ascii=False)
                    except Exception:
                        pass

            data = dict(data or {})
            data["current"] = APP_VERSION
            data["from_cache"] = from_cache
            self.done.emit(data)
        except Exception as e:
            self.failed.emit(str(e))

    def _pick(self, rels):
        """从 releases 列表里挑「应该提示的那个版本」。

        规则：draft 一律忽略；预发布只在 include_pre 时才参与；其余按版本号取最大。
        """
        cur = APP_VERSION
        best = None
        for r in rels:
            if r.get("draft"):
                continue
            tag = (r.get("tag_name") or "").strip()
            if not tag:
                continue
            pre = bool(r.get("prerelease")) or is_prerelease(tag)
            if pre and not self._include_pre:
                continue
            if not re.match(r"^v?\d", tag):
                continue
            if best is None or compare_version(tag, best["latest"]) > 0:
                best = self._to_dict(r, tag, pre)
        if best is None:
            return {"latest": "", "has_new": False, "prerelease": False,
                    "body": "", "url": "", "size": 0}
        best["has_new"] = compare_version(best["latest"], cur) > 0
        return best

    @staticmethod
    def _to_dict(r, tag, pre):
        """取出下载所需的资产信息。

        优先认增量更新包（-update.7z），其次整包（-full.7z / -full.zip），
        最后回退旧的单文件 exe——三种都记下来，由 UI 决定走哪条。
        """
        url, size = "", 0
        picked = {"update": None, "full": None, "exe": None}
        try:
            picked = _selfupdate.pick_assets(r.get("assets") or [])
        except Exception:
            picked = {"update": None, "full": None, "exe": None}
        chosen = picked.get("update") or picked.get("full")
        if chosen is None:
            for a in r.get("assets") or []:
                name = (a.get("name") or "").lower()
                if name.endswith(".exe"):
                    chosen = a
                    break
        if chosen is not None:
            url = chosen.get("browser_download_url") or ""
            try:
                size = int(chosen.get("size") or 0)
            except Exception:
                size = 0
        return {"latest": tag, "prerelease": pre,
                "body": r.get("body") or "", "url": url, "size": size,
                "assets": r.get("assets") or []}


class LiteReleaseCheckWorker(QThread):
    """lite 助手更新检查：GitHub releases/latest → (tag, 安装包资产 URL, release body)。"""

    done = Signal(object)   # dict: {tag, exe, whl, body, exe_size, whl_size}
    failed = Signal(str)

    def __init__(self, owner, repo, parent=None):
        super().__init__(parent)
        self._owner, self._repo = owner, repo

    def run(self):
        try:
            # 一次拉最近 20 个 release：首个即 latest；每个 release 自带前端 exe /
            # 后端 whl 资产信息，同时供「查看版本」下拉与「更新到任意版本」使用
            url = ("https://api.github.com/repos/%s/%s/releases?per_page=20"
                   % (self._owner, self._repo))
            req = urllib.request.Request(url, headers={
                "User-Agent": "game-launcher-hub",
                "Accept": "application/vnd.github+json",
            })
            with urllib.request.urlopen(req, timeout=30) as resp:
                rels = json.loads(resp.read().decode())

            def pick(assets):
                """从 release 资产里取 (前端 exe URL, 后端 whl URL)。"""
                exe_u, whl_u = "", ""
                for a in assets or []:
                    an = (a.get("name") or "").lower()
                    if an.startswith("whimbox_app-setup-") and an.endswith(".exe"):
                        exe_u = a.get("browser_download_url") or ""
                    elif an.endswith(".whl"):
                        whl_u = a.get("browser_download_url") or ""
                return exe_u, whl_u

            versions = []
            for r in rels or []:
                t = (r.get("tag_name") or "").strip()
                if not t:
                    continue
                exe_u, whl_u = pick(r.get("assets"))
                versions.append({"tag": t, "body": r.get("body") or "",
                                 "exe": exe_u, "whl": whl_u})

            latest = versions[0] if versions else {
                "tag": "", "body": "", "exe": "", "whl": ""}
            self.done.emit({"tag": latest["tag"], "exe": latest["exe"],
                            "whl": latest["whl"], "body": latest["body"],
                            "versions": versions})
        except Exception as e:
            self.failed.emit(str(e))


class LiteDownloadWorker(QThread):
    """lite 助手更新包下载：万载云多节点测速选源，按延迟名次依次回退。

    直连 GitHub release 资产在国内会被掐（Remote end closed connection without
    response），所以复用 ok-script 卡同款方案：并发零流量探测（HEAD / Range 0-0）
    万载云节点（带协议 + 去协议两种拼法）+ config.json 自定义反代 + GitHub 直链，
    按延迟挑最快的下；下载中途断掉换下一名（前 3 名），全部失败才报错。
    """

    progress = Signal(int, int)
    finished_ok = Signal(str)
    failed = Signal(str)

    def __init__(self, url, save_path, parent=None, key=""):
        super().__init__(parent)
        self._url = url
        self._save = save_path
        self._cancelled = False
        # key 用于查 Mirror酱 的 rid；不传就跳过 Mirror酱 候选源（保持旧行为）
        self._key = key

    def cancel(self):
        self._cancelled = True

    def _candidates(self):
        """(label, url) 候选源列表，顺序无关（之后按实测延迟排序）。"""
        cands = [("GitHub 直链", self._url)]
        # Mirror酱（有 CDK + 该 key 配了 rid 才进候选；拿不到直链就静默跳过）
        rid = mirrorchyan_rid_for(getattr(self, "_key", "") or "")
        cdk = ""
        try:
            cdk = (_load_cfg_safe().get("mirrorchyan_cdk") or "").strip()
        except Exception:
            cdk = ""
        if rid and cdk:
            got = mirrorchyan_latest(rid, cdk, user_agent="WorkBuddy-OKLauncher")
            if got:
                cands.append(("Mirror酱(CDK)", got[0]))
        if self._url.startswith("https://github.com/"):
            no_proto = self._url[len("https://"):]
            nodes = list(InstallWorker.WANZAIYUN_NODES)
            # config.json 里单独配的万载云反代域名，排最前（用户特意配的）
            custom = ""
            try:
                cfg_path = os.path.join(LAUNCHER_DIR, "config.json")
                if os.path.isfile(cfg_path):
                    with open(cfg_path, encoding="utf-8") as f:
                        custom = (json.load(f).get("wanzaiyun_proxy", "") or "").strip()
            except Exception:
                custom = ""
            if custom and custom not in nodes:
                nodes.insert(0, custom)
            for nd in nodes:
                cands.append(("万载云 %s" % nd, nd + self._url))
                cands.append(("万载云 %s(noproto)" % nd, nd + no_proto))
        return cands

    def run(self):
        try:
            cands = self._candidates()
            # 并发零流量测速：只收响应头 / 1 字节，挑延迟最低且有真文件的源
            import concurrent.futures as _cf

            def _test(item):
                label, url = item
                ok, lat, cl = _probe_url(url)
                return (label, url, ok, lat, cl)

            scored = []
            with _cf.ThreadPoolExecutor(max_workers=20) as ex:
                for label, url, ok, lat, cl in ex.map(_test, cands):
                    # Content-Length>0 说明该源真有这个文件（防代理对坏 URL 返回 200 空响应）
                    if ok and cl > 0:
                        scored.append((label, url, lat))
            if self._cancelled:
                self.failed.emit("已取消")
                return
            scored.sort(key=lambda x: x[2])
            order = scored[:3] or [("GitHub 直链", self._url, 0.0)]
            errs = []
            for label, url, _lat in order:
                if self._cancelled:
                    self.failed.emit("已取消")
                    return
                try:
                    self._download_one(url)
                except InterruptedError:
                    self.failed.emit("已取消")
                    return
                except Exception as e:
                    errs.append("%s：%s" % (label, e))
                    continue
                self.finished_ok.emit(self._save)
                return
            # 全部失败：汇总每个试过的源的报错（最快的源排最前）
            self.failed.emit("；".join(errs) or "所有下载源均失败（含 GitHub 直链）")
        except Exception as e:
            self.failed.emit(str(e))

    def _download_one(self, url):
        """从单个源下载，成功返回（文件>0 字节），失败/取消抛异常。"""
        os.makedirs(os.path.dirname(self._save), exist_ok=True)
        req = urllib.request.Request(url, headers={"User-Agent": "game-launcher-hub"})
        with urllib.request.urlopen(req, timeout=60) as resp, \
                open(self._save, "wb") as f:
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            while True:
                if self._cancelled:
                    raise InterruptedError("已取消")
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                if total:
                    self.progress.emit(done, total)
        if self._cancelled:
            raise InterruptedError("已取消")
        if os.path.getsize(self._save) <= 0:
            raise RuntimeError("下载的文件为空")


class LitePipWorker(QThread):
    """用奇想盒内嵌 python 执行 pip install whl（官方「手动更新后端」的等价操作）。

    后端实测装在 <App目录>/python-embedded/Lib/site-packages/whimbox，
    所以内嵌 python 装 whl 与官方按钮效果一致。
    """

    finished_ok = Signal(str)
    failed = Signal(str)
    progress_text = Signal(str)   # pip 实时输出的一行尾巴 → UI 拼进卡片状态里
    progress = Signal(int)        # 从 pip 输出解析出的真实百分比（0-100，-1=解析不到）

    def __init__(self, python_exe, whl_path, parent=None):
        super().__init__(parent)
        self._py = python_exe
        self._whl = whl_path
        self._cancelled = False
        self._proc = None
        self._ps = None
        self._poll_interval = 1.0   # 轮询 pip 输出的间隔（测试可置 0）
        self._log_off = 0           # pip 日志已读到的位置（增量读）
        self._uninst_done = 0       # 已卸载包数
        self._pkg_total = 0         # Installing collected packages 里的总包数

    def cancel(self):
        self._cancelled = True
        for p in (self._proc, self._ps):
            if p:
                try:
                    p.kill()
                except Exception:
                    pass

    @staticmethod
    def _parse_percent(text):
        """从 pip 的一行输出里解析真实进度：优先 "43/100"，其次 "45%"，都没有返回 -1。"""
        import re as _re
        m = _re.search(r"(\d+)\s*/\s*(\d+)", text or "")
        if m:
            try:
                a, b = int(m.group(1)), int(m.group(2))
                if b > 0 and a <= b:
                    return max(0, min(100, int(a * 100 / b)))
            except Exception:
                pass
        m = _re.search(r"(\d{1,3})\s*%", text or "")
        if m:
            try:
                return max(0, min(100, int(m.group(1))))
            except Exception:
                pass
        return -1

    def _pct_from_lines(self, lines):
        """从已收到的 pip 行里算百分比。

        注意：输出被重定向到文件/管道（非 TTY）时 pip 会关掉终端进度条，行内没有
        N/M 也没有 %（已实测）。此时改用包计数法：
          - 总数 ← "Installing collected packages: a, b, c" 里的包数
          - 已完成 ← 逐行的 "Successfully uninstalled X"（--force-reinstall 会逐个卸载）
        """
        for ln in reversed(lines[-5:]):
            p = self._parse_percent(ln)
            if p >= 0:
                return p
        total = 0
        for ln in reversed(lines):
            if ln.startswith("Installing collected packages:"):
                total = len([x for x in ln.split(":", 1)[1].split(",") if x.strip()])
                break
        if total:
            done = sum(1 for ln in lines
                       if ln.startswith("Successfully uninstalled")
                       or ln.startswith("Successfully installed"))
            if done:
                return max(0, min(100, int(done * 100 / total)))
        return -1

    def _emit_line(self, line, lines=None):
        """发一行进度给 UI：文本 + 百分比（让卡片进度条像终端一样会涨）。"""
        line = (line or "").strip()
        if not line:
            return
        self.progress_text.emit(line[-90:])
        pct = self._pct_from_lines(list(lines or []) + [line])
        if pct >= 0:
            self.progress.emit(pct)

    def _scan_log(self, path):
        """增量读 pip --log，用「已卸载包数 / 总包数」算真实百分比。

        控制台输出被重定向后不一定有逐包的卸载行，但 pip 日志里一定有
        （已用你这次真实提权安装的日志验证：总包 106、卸载行 106、完成 1）。
        只读上次之后的新增字节，避免每秒重扫几十 MB 的日志。
        """
        try:
            with open(path, "rb") as f:
                f.seek(self._log_off)
                data = f.read().decode("utf-8", "replace")
                self._log_off = f.tell()
        except Exception:
            return
        if not data:
            return
        self._uninst_done += data.count("Successfully uninstalled")
        idx = data.find("Installing collected packages:")
        if idx >= 0:
            head = data[idx:].split("\n", 1)[0]
            try:
                self._pkg_total = len(
                    [x for x in head.split(":", 1)[1].split(",") if x.strip()])
            except Exception:
                pass
        if self._pkg_total:
            self.progress.emit(max(0, min(100,
                int(self._uninst_done * 100 / self._pkg_total))))

    def _emit_tail(self, path):
        """读 pip 输出文件：最后一行给文本，整份算一次百分比。"""
        try:
            with open(path, "rb") as f:
                data = f.read().decode("utf-8", "replace")
            lines = [x.strip() for x in data.replace("\r", "\n").split("\n")
                     if x.strip()]
            if lines:
                self._emit_line(lines[-1], lines)
        except Exception:
            pass

    def run(self):
        try:
            lib = os.path.join(os.path.dirname(self._py), "Lib", "site-packages")
            if not _dir_writable(lib):
                # 目标目录不可写：pip 不会报错，而是静默把包装进 C 盘用户目录还返回 0
                # （2026-10-02 实测的假成功，且用户目录在 sys.path 里会压过本尊）。
                # 直接 UAC 提权，一步装进内嵌 site-packages，不制造 C 盘残留。
                ok, msg = self._run_elevated()
                (self.finished_ok if ok else self.failed).emit(msg)
                return
            # 流式读 pip 输出（CREATE_NO_WINDOW 不弹窗）：进度实时发卡片，
            # 不再等装完才一次性拿到输出
            buf = []
            self._proc = subprocess.Popen(
                [self._py, "-m", "pip", "install", "--upgrade",
                 "--force-reinstall", "--no-warn-script-location",
                 # raw：非 TTY 时也让 pip 打出纯文本百分比（默认会关掉进度条）
                 "--progress-bar", "raw", self._whl],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            last_t = 0.0
            for line in self._proc.stdout:
                if self._cancelled:
                    self._proc.kill()
                    self.failed.emit("已取消")
                    return
                line = (line or "").strip()
                if line:
                    buf.append(line)
                    if time.time() - last_t >= 0.5:   # 限频，别刷爆 UI 事件队列
                        last_t = time.time()
                        self._emit_line(line, buf)
            rc = self._proc.wait()
            out = "\n".join(buf)
            low = out.lower()
            permfail = ("permission denied" in low or "winerror 5" in low
                        or "access is denied" in low)
            if rc == 0 and self._target_reached(lib):
                self.finished_ok.emit(out[-1500:])
                return
            if permfail or rc == 0:
                # 两种情况都提权重跑：①明确的权限报错；②退出码 0 但包没落在目标
                # 目录（pip 静默回退到用户目录的另一种假成功形态）
                ok, msg = self._run_elevated()
                (self.finished_ok if ok else self.failed).emit(msg)
                return
            self.failed.emit((out[-600:] or "").strip()
                             or "pip 返回码 %s" % rc)
        except Exception as e:
            self.failed.emit(str(e))

    def _target_reached(self, lib):
        """硬验证：whl 的目标版本必须真的出现在内嵌 site-packages。"""
        import re as _re
        # 注意从 whl 文件名解析版本（whimbox-2.4.7-py3-none-any.whl），
        # 不能套用 dist-info 的正则——whl 名里没有 ".dist-info"
        m = _re.search(r"whimbox-([0-9][\w.]*)", os.path.basename(self._whl))
        ver = m.group(1) if m else ""
        got = _site_pkg_version(lib, "whimbox")
        return got == ver if ver else bool(got)

    def _run_elevated(self):
        """权限不足时以管理员重跑 pip。

        写临时 .cmd（缓存目录全 ASCII，无编码风险）→ PowerShell
        Start-Process -Verb RunAs -WindowStyle Hidden 弹一次 UAC 并等待 →
        pip 输出重定向到文件（父进程每秒取尾巴，把原本黑窗里的进度实时搬进卡片）
        → 用 site-packages 里 dist-info 的实际版本做硬验证（比退出码可靠）。

        注意 -WindowStyle Hidden 不能省：提权进程不继承父进程的"无窗口"属性，
        之前漏了它，pip 卸载/安装上百个依赖包的黑窗会一直挂在屏幕上（用户截图）。
        """
        import re as _re
        log = self._whl + ".elevated.log"
        bat = self._whl + ".elevated.cmd"
        prog = self._whl + ".elevated.out"
        try:
            with open(bat, "w", encoding="ascii") as f:
                f.write('@echo off\r\n"%s" -m pip install --upgrade '
                        '--force-reinstall --no-warn-script-location '
                        # raw：非 TTY 时也让 pip 打出纯文本百分比（默认会关掉进度条）
                        '--progress-bar raw --log "%s" "%s" > "%s" 2>&1\r\n'
                        'echo EXITCODE=%%ERRORLEVEL%%>>"%s"\r\n'
                        % (self._py, log, self._whl, prog, prog))
            self._ps = subprocess.Popen(
                ["powershell", "-NoProfile", "-Command",
                 "Start-Process -FilePath '%s' -Verb RunAs -WindowStyle Hidden -Wait"
                 % bat],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            while self._ps.poll() is None:
                if self._cancelled:
                    try:
                        self._ps.kill()
                    except Exception:
                        pass
                    return False, "已取消"
                self._emit_tail(prog)   # 黑窗藏了，控制台那行文本实时进卡片
                self._scan_log(log)     # 真实百分比：已卸载包数 / 总包数
                time.sleep(self._poll_interval)
            self._emit_tail(prog)
        except Exception as e:
            return False, "管理员重跑 pip 失败：%s" % e
        try:
            logtxt = open(log, "r", encoding="utf-8", errors="replace").read()
        except Exception:
            logtxt = ""
        # 硬验证：目标版本必须真的出现在 site-packages
        # （从 whl 文件名解析版本，不能套 dist-info 正则——whl 名里没有它）
        m = _re.search(r"whimbox-([0-9][\w.]*)", os.path.basename(self._whl))
        ver = m.group(1) if m else ""
        lib = os.path.join(os.path.dirname(self._py), "Lib", "site-packages")
        installed = _site_pkg_version(lib, "whimbox")
        if ver and installed == ver:
            return True, "后端 %s 已安装（管理员模式）" % installed
        if ver and installed and installed != ver:
            return False, ("管理员重跑后版本仍不符：装到 %s，目标 %s。\n%s"
                           % (installed, ver, logtxt[-400:]))
        return False, (logtxt[-600:].strip() or "UAC 被拒绝或安装未完成")


class LiteInstallFrontendWorker(QThread):
    """一条龙第 2 步：静默装前端（NSIS /S /D= 锁目录）并校验 FileVersion。

    在子线程跑 subprocess，UI 线程用走马灯进度 + 每秒文案提示"没卡死"。
    校验：匹配目标→ok；变了但不等于目标→tolerant；没变→查默认落点是否出现
    新 exe（防 /D 失效装去系统盘），否则→unchanged。
    """
    finished_ok = Signal(str)   # ok / tolerant:<v> / wrong_location:<path> / unchanged
    failed = Signal(str)

    def __init__(self, setup_path, target_dir, exe, fe_tag, old_ver, parent=None):
        super().__init__(parent)
        self._setup = setup_path
        self._target = target_dir
        self._exe = exe
        self._fe = fe_tag
        self._old = old_ver
        self._cancelled = False
        self._proc = None
        self._ps = None
        # 不按猜测时长自动杀安装器：写一半被杀会留下残缺安装，比多等一会儿糟得多。
        # 安装器真卡死时由用户点「取消」（_lite_cancel_install → cancel）决定。
        self._timeout = None

    def cancel(self):
        self._cancelled = True
        for p in (self._proc, self._ps):
            if p:
                try:
                    p.kill()
                except Exception:
                    pass

    def cancel(self):
        self._cancelled = True
        if self._proc and self._proc.poll() is None:
            try:
                self._proc.kill()
            except Exception:
                pass

    def run(self):
        try:
            cno = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            exe_name = os.path.basename(self._exe) or "whimbox_app.exe"
            subprocess.run(["taskkill", "/IM", exe_name, "/F", "/T"],
                           capture_output=True, text=True, encoding="gbk",
                           errors="replace", creationflags=cno)
            if self._cancelled:
                self.failed.emit("已取消")
                return
            # NSIS 规范：/D 必须是最后一个参数、裸路径不加引号（含空格也别加）
            cmd = '"%s" /S /D=%s' % (self._setup, self._target)
            try:
                self._proc = subprocess.Popen(cmd, shell=False, creationflags=cno)
            except OSError as e:
                if not (getattr(e, "winerror", None) == 740 or "740" in str(e)):
                    raise
                # WinError 740（请求的操作需要提升）：安装器清单要求管理员。
                # 直接 CreateProcess 会立刻抛 740 —— 改走 PowerShell -Verb RunAs
                # 提权启动并等待（与 pip 提权同一套路；旧版 run_exe 的 740 分支
                # 在改造成 worker 时曾被弄丢，2026-10-02 用户实测踩回）。
                if not self._run_elevated_installer():
                    if not self._cancelled:
                        self.failed.emit("提权启动安装器失败：UAC 被拒绝或出错。"
                                         "可手动运行安装包重试。")
                    return
            else:
                t0 = time.time()
                while self._proc.poll() is None:
                    if self._cancelled:
                        self._proc.kill()
                        self.failed.emit("已取消")
                        return
                    if self._timeout and time.time() - t0 > self._timeout:
                        # 仅当调用方显式给了上界才生效（默认 None = 不自动杀）
                        self._proc.kill()
                        self.failed.emit("安装超时：超过 %d 秒仍未结束，已终止安装器。"
                                         "可手动运行安装包重试。" % self._timeout)
                        return
                    time.sleep(1)
            if self._cancelled:
                return
            self._verify()
        except Exception as e:
            self.failed.emit(str(e))

    def _run_elevated_installer(self):
        """740 时提权启动安装器：PowerShell -Verb RunAs -WindowStyle Hidden -Wait。

        -Wait 会等提权后的安装器跑完（含 GUI 子系统进程），返回后走常规
        FileVersion 校验。-WindowStyle Hidden 必须带，否则黑窗挂屏。
        PS 5.1 不会给 ArgumentList 里的参数自动加引号，/D= 裸路径正好原样透传。
        """
        try:
            ps_cmd = ("Start-Process -FilePath '%s' -ArgumentList '/S','/D=%s' "
                      "-Verb RunAs -WindowStyle Hidden -Wait"
                      % (self._setup, self._target))
            self._ps = subprocess.Popen(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            while self._ps.poll() is None:
                if self._cancelled:
                    try:
                        self._ps.kill()
                    except Exception:
                        pass
                    return False
                time.sleep(1)
            return True
        except Exception:
            return False

    def _verify(self):
        """装完校验 FileVersion：ok / tolerant / wrong_location / unchanged。"""
        v = _exe_file_version(self._exe)
        if v and v == self._fe:
            self.finished_ok.emit("ok")
            return
        if v and v != self._old:
            self.finished_ok.emit("tolerant:%s" % v)
            return
        # 没变：查默认落点是否出现新装（/D 失效的征兆）
        locs = [
            r"C:\Program Files\whimbox_app\whimbox_app.exe",
            os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs",
                         "whimbox_app", "whimbox_app.exe"),
        ]
        for loc in locs:
            if os.path.isfile(loc):
                try:
                    mt = os.path.getmtime(loc)
                except Exception:
                    mt = 0
                if time.time() - mt < 600:
                    self.finished_ok.emit("wrong_location:%s" % loc)
                    return
        self.finished_ok.emit("unchanged")


class LiteScriptUpdateWorker(QThread):
    """更新跑图路线脚本：列 nikkigallery/WhimboxScripts 的 json 并下载到奇想盒脚本目录。

    对应官方「更新脚本」一节：从路线仓库下载脚本 → 放进 App 的脚本目录 → 点「刷新脚本」。
    最后一步「刷新脚本」是 App 内的 GUI 按钮，无法代劳，下载完会提示用户。
    """

    API = "https://api.github.com/repos/nikkigallery/WhimboxScripts/contents/"

    progress = Signal(int, int)      # (已完成文件数, 总文件数)
    finished_ok = Signal(int, str)   # (写入文件数, 脚本目录)
    failed = Signal(str)

    def __init__(self, script_dir, parent=None):
        super().__init__(parent)
        self._dir = script_dir

    def run(self):
        try:
            os.makedirs(self._dir, exist_ok=True)
            req = urllib.request.Request(self.API, headers={
                "User-Agent": "game-launcher-hub",
                "Accept": "application/vnd.github+json",
            })
            with urllib.request.urlopen(req, timeout=30) as resp:
                items = json.loads(resp.read().decode())
            files = [i for i in items
                     if i.get("type") == "file"
                     and (i.get("name") or "").lower().endswith(".json")
                     and i.get("download_url")]
            total, done = len(files), 0
            for it in files:
                if self.isInterruptionRequested():
                    raise InterruptedError("已取消")
                raw = urllib.request.Request(
                    it["download_url"], headers={"User-Agent": "game-launcher-hub"})
                with urllib.request.urlopen(raw, timeout=60) as r:
                    data = r.read()
                if not data:
                    continue
                with open(os.path.join(self._dir, it["name"]), "wb") as f:
                    f.write(data)
                done += 1
                self.progress.emit(done, total)
            self.finished_ok.emit(done, self._dir)
        except InterruptedError as e:
            self.failed.emit(str(e))
        except Exception as e:
            self.failed.emit(str(e))


class GameScanWorker(QThread):
    """后台扫描多个游戏本体，避免注册表枚举 + 大目录 walk 卡 UI。"""

    done = Signal(dict)   # {key: game_exe_path}

    def __init__(self, keys, parent=None):
        super().__init__(parent)
        self.keys = list(keys)

    def run(self):
        found = {}
        for k in self.keys:
            try:
                p = scan_local_game(k)
            except Exception:
                p = ""
            if p:
                found[k] = p
        self.done.emit(found)


def send_to_trash(path):
    """把文件或目录移入 Windows 回收站（可撤销）。返回 (success, message)。"""
    if not os.path.exists(path):
        return False, f"路径不存在：{path}"

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", wintypes.WORD),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", wintypes.LPVOID),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    FO_DELETE = 0x0003
    FOF_ALLOWUNDO = 0x0040
    FOF_NOCONFIRMATION = 0x0010
    FOF_SILENT = 0x0004

    op = SHFILEOPSTRUCTW()
    op.hwnd = None
    op.wFunc = FO_DELETE
    op.pFrom = path + "\0\0"
    op.pTo = None
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT
    op.fAnyOperationsAborted = False
    op.hNameMappings = None
    op.lpszProgressTitle = None

    ret = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if ret == 0 and not op.fAnyOperationsAborted:
        return True, "已移入回收站"
    return False, f"操作失败或已被取消（错误码：{ret}）"


def runas(exe, args_list, cwd):
    """以管理员身份运行（弹 UAC）。args_list 为字符串列表。"""
    params = subprocess.list2cmdline(args_list) if args_list else ""
    ret = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, cwd, 1)
    return ret > 32


def run_exe(parent, exe, args=None, cwd=None, need_admin=False, show_errors=True,
            out=None):
    """运行程序：普通方式失败(740)或 need_admin=True 时用 runas 提权。

    out 不为空时，把 Popen 对象塞进去（out 是 list）——运行报告需要 pid 才能
    跟踪进程退出码。提权那条路（runas / ShellExecute）拿不到句柄，
    此时 out 为空，监控退化为只看画面与日志。
    """
    if not os.path.isfile(exe):
        if show_errors:
            QMessageBox.critical(parent, "失败", f"找不到可执行文件：\n{exe}")
        return False
    args = args or []
    cwd = cwd or os.path.dirname(exe)
    if need_admin:
        return runas(exe, args, cwd)
    try:
        # 不用 DETACHED_PROCESS(0x8)：Electron/Chromium 系（奇想盒 whimbox_app.exe）
        # 依赖从父进程继承的句柄映射 ICU 数据，DETACHED_PROCESS 会切断该句柄继承，
        # 导致启动即报 "Invalid file descriptor to ICU data received" 后直接退出。
        # 父进程是 pythonw（无控制台），不传该标志也不会闪黑窗。
        proc = subprocess.Popen(
            [exe] + args, cwd=cwd, shell=False,
        )
        if out is not None:
            try:
                out.append(proc)
            except Exception:
                pass
        return True
    except OSError as e:
        if getattr(e, "winerror", None) == 740 or "740" in str(e):
            return runas(exe, args, cwd)
        if show_errors:
            QMessageBox.critical(parent, "失败", f"无法启动：\n{exe}\n\n错误：{e}")
        return False
    except Exception as e:
        if show_errors:
            QMessageBox.critical(parent, "失败", f"无法启动：\n{exe}\n\n错误：{e}")
        return False


class TagLabel(QLabel):
    def __init__(self, text, bg="#3a3a44", fg="#ffffff"):
        super().__init__(text)
        self.setStyleSheet(
            f"background-color:{bg}; color:{fg}; border-radius:6px; "
            f"padding:2px 8px; font-size:11px;"
        )
        self.setAlignment(Qt.AlignCenter)


class StatusBadge(QLabel):
    """WeGame 风格状态徽章。"""

    def __init__(self, text, color="#cfcfcf", bg="rgba(255,255,255,0.15)"):
        super().__init__(text)
        self.setStyleSheet(
            f"background-color:{bg}; color:{color}; border-radius:9px; "
            f"padding:3px 12px; font-size:12px; font-weight:600;"
        )
        self.setAlignment(Qt.AlignCenter)


class AppCard(CardWidget):
    """一张游戏卡片。静态部分（封面/名称/徽章/状态行）固定，动态部分按安装状态重建。"""

    def __init__(self, app):
        super().__init__()
        self.app = app
        # 单列竖排：只固定宽度（匹配 760px 容器 - 32px 边距），高度随 changelog 内容自动撑开。
        # 之前 setFixedSize(440, 560) 是为 2 列网格设计的，写死高 560 导致长 changelog 被截。
        # 不再写死 720：改成侧栏布局后由游戏页的居中容器弹性决定宽度，仅设最小宽防压扁
        self.setMinimumWidth(560)

        self._version_map = {}  # display text -> raw tag
        self._changelog_worker = None
        self._version_fetcher = None
        self._version_notes_list = None  # 原启动器返回的 [{version, update_note}]（同源）
        self.game_found_path = ""        # 本地游戏本体扫描结果（""=未检测到）
        self._run_monitor = None         # 运行监控（产运行报告用），见 _start_run_monitor

        # 静态骨架
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(10)
        root.setAlignment(Qt.AlignTop)

        # 封面区（渐变底 + 游戏图标）
        self.cover = QLabel()
        self.cover.setFixedHeight(150)
        self.cover.setAlignment(Qt.AlignCenter)
        self.cover.setStyleSheet(
            "background: qlineargradient(x1:0, y1:0, x2:1, y2:1, "
            "stop:0 #3b4256, stop:1 #262b3a); border-radius:10px;"
        )
        root.addWidget(self.cover)

        # 名称 + 状态徽章
        head = QHBoxLayout()
        head.setSpacing(10)
        name = StrongBodyLabel(app["display"])
        name.setStyleSheet("font-size:20px; font-weight:700;")
        head.addWidget(name)
        head.addStretch(1)
        self.badge = StatusBadge("已安装", color="#8dffb0", bg="rgba(45,125,50,0.25)")
        head.addWidget(self.badge)
        # 独立运行态标签：仅运行中时显示「● 运行中」，与徽章（已安装/可更新）、
        # 按钮（强制关闭）三者分工互不重复。
        self.run_tag = QLabel("● 运行中")
        self.run_tag.setStyleSheet(
            "color:#8dffb0; font-size:12px; font-weight:600; padding:2px 4px;"
        )
        self.run_tag.setVisible(False)
        head.addWidget(self.run_tag)
        # 右上角齿轮：更多操作（快捷方式/浏览安装位置/卸载），见 _build_card_menu
        self.gear_btn = TransparentToolButton(FluentIcon.SETTING)
        self.gear_btn.setFixedSize(30, 30)
        self.gear_btn.setIconSize(self.gear_btn.size() * 0.55)
        self.gear_btn.setToolTip("更多操作")
        self.gear_btn.setCursor(Qt.PointingHandCursor)
        self.gear_btn.clicked.connect(self._show_card_menu)
        head.addWidget(self.gear_btn)
        root.addLayout(head)

        # 信息行：版本 / 配置
        info_row = QHBoxLayout()
        info_row.setSpacing(6)
        self.ver_tag = TagLabel("未知", bg="#616161")
        info_row.addWidget(self.ver_tag)
        self.profile_tag = TagLabel("", bg="#3a3a44")
        info_row.addWidget(self.profile_tag)
        info_row.addStretch(1)
        root.addLayout(info_row)

        self.status_label = CaptionLabel("")
        root.addWidget(self.status_label)

        # 更新进度区（持久，不随 body_box 重建）：原启动器更新时实时反映
        self.update_bar = IndeterminateProgressBar()
        self.update_bar.setFixedHeight(6)
        self.update_bar.setVisible(False)
        root.addWidget(self.update_bar)
        self.update_label = CaptionLabel("")
        self.update_label.setVisible(False)
        root.addWidget(self.update_label)

        # 动态内容容器：根据安装状态重建
        self.body_box = QVBoxLayout()
        self.body_box.setSpacing(10)
        root.addLayout(self.body_box)

        # ===== 安装进度区（持久，默认隐藏，install_app 启动时显示并驱动） =====
        # 不再用 QProgressDialog 模态弹窗——之前那个弹窗在 PySide6 自定义窗口主题下
        # 居中渲染时与窗口本体撞色/撞焦点，截图里顶部那条"刷新检测/安装"长条就是它
        # 被窗口遮住上半截、label 文字被挤在按钮区里渲染造成的视错觉（"界面也出 bug 了"）。
        # 改成内嵌在卡片底部，用户随时看到进度、随时点"取消"，不会被模态抢焦点。
        self.install_progress = QProgressBar()
        self.install_progress.setRange(0, 100)
        self.install_progress.setValue(0)
        self.install_progress.setFixedHeight(8)
        self.install_progress.setTextVisible(False)
        self.install_progress.setStyleSheet(
            "QProgressBar { background-color:rgba(255,255,255,0.10); border-radius:4px; }"
            "QProgressBar::chunk { background-color:#1976d2; border-radius:4px; }"
        )
        self.install_progress.setVisible(False)
        root.addWidget(self.install_progress)
        self.install_status = CaptionLabel("")
        self.install_status.setWordWrap(True)
        self.install_status.setStyleSheet("color:#9ec5ff; font-size:12px;")
        self.install_status.setVisible(False)
        root.addWidget(self.install_status)
        self.install_cancel_btn = PushButton("✕ 取消下载")
        self.install_cancel_btn.setFixedHeight(32)
        self.install_cancel_btn.setStyleSheet(
            "QPushButton { background-color:#455a64; color:white; border-radius:6px; "
            "font-weight:600; } QPushButton:hover { background-color:#37474f; }"
        )
        self.install_cancel_btn.setVisible(False)
        self.install_cancel_btn.clicked.connect(self._on_install_cancel_clicked)
        root.addWidget(self.install_cancel_btn)

        # 暂停/继续：zip 安装包动辄几百 MB，不给暂停用户就只能干等或强杀
        self.install_pause_btn = PushButton("⏸ 暂停")
        self.install_pause_btn.setFixedHeight(32)
        self.install_pause_btn.setStyleSheet(
            "QPushButton { background-color:#5d4037; color:white; border-radius:6px; "
            "font-weight:600; } QPushButton:hover { background-color:#4e342e; }"
        )
        self.install_pause_btn.setVisible(False)
        self.install_pause_btn.clicked.connect(self._on_install_pause_clicked)
        root.addWidget(self.install_pause_btn)

        # ===== 社区反馈区（常驻，lite / generic / 标准三种 body 模式共用）=====
        # 刻意挂在 root 上而不是 body_box 里：body_box 每次 rebuild_body 都会被
        # 清空重建，而这里的内容来自网络缓存，跟着重建既没必要又会闪。
        self._build_community_section(root)

        root.addStretch(1)

        # 轮询改由全局单一心跳驱动。
        # 原本这里每张卡一个独立 5s QTimer（N 张卡 = N 个随机相位），回调链路里
        # 同步跑两次 tasklist 子进程 —— 界面「周期性粘滞、数秒后自行恢复」的根因，
        # 详见「进程存活检测」模块注释。现在：所有卡的刷新对齐到一个确定时刻，
        # 且一个心跳周期全局只做一次扫描（在后台线程），UI 线程零阻塞。
        heartbeat().tick.connect(self.refresh_data)
        self._pyapp_key_val = ""
        self._pyapp_key_ts = 0.0
        _k = self._pyapp_key()
        if _k:
            proc_scanner().register(_k)
            # 扫描线程完成后立即刷新，状态延迟从「最多一个心跳」降到毫秒级
            proc_scanner().updated.connect(self._on_proc_updated)

        self.rebuild_body()  # 首次填充

    # ===== 动态内容 =====
    def clear_body(self):
        """彻底清空 body_box 里的所有子项（widget + layout 都要清）。

        旧版只 widget().deleteLater()，但 build_*_body 加进去的是 QHBoxLayout
        （btn_row / ver_row），item.widget() 对 layout item 返回 None，被跳过——
        残留的 layout item 仍占位且引用上一次的 child widget，反复 rebuild_body 后
        上一组的按钮组（"启动 + 原版管理"）+ 下一组的（"安装 + 刷新检测"）并存，
        UI 看起来就是「按钮挤一起重叠」（用户最新截图就是这个症状）。
        """
        while self.body_box.count():
            item = self.body_box.takeAt(0)
            if item is None:
                break
            # 子 widget：直接销毁
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
                continue
            # 子 layout：清掉 layout 自己的子 widget（递归一层够用），再 setParent(None)
            sub = item.layout()
            if sub is not None:
                while sub.count():
                    si = sub.takeAt(0)
                    if si is None:
                        break
                    sw = si.widget()
                    if sw is not None:
                        sw.setParent(None)
                        sw.deleteLater()

    def _resolve_host_exe(self, install_dir=None):
        """定位 install_dir 里的 host exe（PyAppify 引导包）。

        返回 (expected_path, actual_path)：
        - expected_path：config["exe"] 的预期路径
        - actual_path  ：install_dir 里实际存在的 .exe（PyAppify host）
          若 config 期望的名字已存在，actual = expected；否则 = 唯一 .exe；
          若 install_dir 不存在或没有 .exe，返回 (expected, None)。

        win32.zip 解出的 host 命名可能跟 config 不一致
        （如 ok-end-field 解出 ok-ef.exe，config 期望 ok-end-field.exe），
        故优先以 config 名为准，找不到再退而求其次。
        """
        cfg_exe = self.app.get("exe", "") or ""
        install_dir = install_dir or os.path.dirname(cfg_exe)
        if not install_dir or not os.path.isdir(install_dir):
            return (cfg_exe, None)
        expected = cfg_exe
        if os.path.isfile(expected):
            return (expected, expected)
        # 找唯一 .exe 作为 host
        exes = sorted(
            f for f in os.listdir(install_dir)
            if f.lower().endswith(".exe") and os.path.isfile(os.path.join(install_dir, f))
        )
        if len(exes) == 1:
            return (expected, os.path.join(install_dir, exes[0]))
        if len(exes) > 1:
            # 多个 exe：挑名字跟 key 接近的那个
            key = self.app.get("key", "")
            for e in exes:
                if key and key in e.lower():
                    return (expected, os.path.join(install_dir, e))
            return (expected, os.path.join(install_dir, exes[0]))
        return (expected, None)

    def rebuild_body(self):
        """根据当前 app.json 是否有效，重建动态区。"""
        # lite 模式（非 ok-script 系助手，如奇想盒 Whimbox）：没有 app_json/working/pythonw，
        # 不参与版本与更新体系，只保留「启动 / 强制关闭 / 运行状态 / 卸载」四件套。
        if self.app.get("lite"):
            return self._rebuild_lite_body()
        if self.app.get("generic"):
            return self._rebuild_generic_body()
        self.data = load_app_json(self.app["app_json"])
        self.profile = get_current_profile(self.data)
        # 三态：
        #   - installed   : working/main.py 存在（PyAppify 完整初始化过）
        #   - host_ready  : working/main.py 不在，但 install_dir 里有任意 .exe（半装——刚解压完）
        #   - not_installed: 啥都没有
        cfg_exe = self.app.get("exe", "") or ""
        install_dir = os.path.dirname(cfg_exe) or ""
        app_json_dir = os.path.dirname(self.app.get("app_json", "") or "")
        working_main = os.path.join(app_json_dir, "working", "main.py") if app_json_dir else ""
        # _resolve_host_exe 返回 (expected, actual)；只要 actual 不为空就是有 host
        _, host_actual = self._resolve_host_exe(install_dir)
        working_main_exists = bool(working_main) and os.path.isfile(working_main)
        host_exists = bool(host_actual) and os.path.isfile(host_actual)
        self._installed = working_main_exists
        self._host_ready = host_exists and not working_main_exists
        self._host_actual = host_actual if host_exists else ""
        self._install_dir = install_dir

        # 封面图标（装好后才有真实图标，未安装用默认）
        self.cover.setPixmap(make_icon(self.app["icon"]).pixmap(96, 96))

        # 徽章与信息行
        if self._installed:
            self.ver_tag.setText(self.data.get("current_version") or "未知")
            self.ver_tag.setStyleSheet(
                "background-color:#2e7d32; color:#ffffff; border-radius:6px; "
                "padding:2px 8px; font-size:11px;"
            )
            prof = self.data.get("current_profile", "")
            self.profile_tag.setText(prof)
            self.profile_tag.setVisible(bool(prof))
            # 已安装态：先把 status_label 清空，避免上次未安装态写入的「未检测到本地
            # 安装」/「待初始化」等文字残留造成「badge 已安装 / 文案未安装」自相矛盾
            # 的诡异状态（用户最新截图就是这个症状）。运行中会由 launch_app 的
            # QTimer.singleShot(5s, clear) 短暂占位「已发起启动」，下次轮询会自然清空。
            self.status_label.setText("")
            if not self.status_label.text():
                self.status_label.setText(self.get_status_text())
            self.refresh_badge()
        elif self._host_ready:
            # 半装：host.exe 已就位、但 working/main.py 还没生成
            self.ver_tag.setText("待初始化")
            self.ver_tag.setStyleSheet(
                "background-color:#e65100; color:#ffffff; border-radius:6px; "
                "padding:2px 8px; font-size:11px;"
            )
            self.profile_tag.clear()
            self.profile_tag.setVisible(False)
            self.status_label.setText("已解压 host 引导包，需运行一次完成初始化")
            self.badge.setText("待初始化")
            self.badge.setStyleSheet(
                "background-color:#e65100; color:#ffffff; border-radius:9px; "
                "padding:3px 12px; font-size:12px; font-weight:600;"
            )
        else:
            self.ver_tag.setText("未安装")
            self.ver_tag.setStyleSheet(
                "background-color:#616161; color:#ffffff; border-radius:6px; "
                "padding:2px 8px; font-size:11px;"
            )
            self.profile_tag.clear()
            self.profile_tag.setVisible(False)
            self.status_label.setText("未检测到本地安装")
            self.badge.setText("未安装")
            self.badge.setStyleSheet(
                "background-color:rgba(255,255,255,0.15); color:#cfcfcf; "
                "border-radius:9px; padding:3px 12px; font-size:12px; font-weight:600;"
            )

        # 动态区
        self.clear_body()
        if self._installed:
            self.build_installed_body()
        elif self._host_ready:
            self.build_half_installed_body()
        else:
            self.build_uninstalled_body()

        # 兜底：每次 rebuild 都强制 hide 安装进度三件套，防止 install_app 在
        # _on_failed / cancel 等异常路径未跑到 _hide_install_progress_ui 时，
        # 残留的 install_progress/install_status/install_cancel_btn 跟新按钮挤一起。
        self._hide_install_progress_ui()

        # 更新进度（含未安装时若 app.json 仍含更新状态，也显示）
        self.update_progress_ui()

    def _rebuild_lite_body(self):
        """lite 模式专用重建：exe 存在即视为「已安装」，全程不读 app.json。"""
        cfg_exe = self.app.get("exe", "") or ""
        self._lite = True
        self._installed = bool(cfg_exe) and os.path.isfile(cfg_exe)
        self._host_ready = False
        self._host_actual = ""
        self._install_dir = os.path.dirname(cfg_exe) or ""
        self.data = {}
        self.profile = {}

        self.cover.setPixmap(make_icon(self.app["icon"]).pixmap(96, 96))
        self.profile_tag.clear()
        self.profile_tag.setVisible(False)

        if self._installed:
            # 显示真实版本（exe 版本资源，如 2.1.1）；读不到再回退 "lite" 占位
            self.ver_tag.setText(_exe_file_version(cfg_exe) or "lite")
            self.ver_tag.setStyleSheet(
                "background-color:#455a64; color:#ffffff; border-radius:6px; "
                "padding:2px 8px; font-size:11px;"
            )
            self.status_label.setText("")
            self.badge.setText("已安装")
            self.badge.setStyleSheet(
                "background-color:#2e7d32; color:#ffffff; border-radius:9px; "
                "padding:3px 12px; font-size:12px; font-weight:600;"
            )
        else:
            self.ver_tag.setText("未安装")
            self.ver_tag.setStyleSheet(
                "background-color:#616161; color:#ffffff; border-radius:6px; "
                "padding:2px 8px; font-size:11px;"
            )
            self.status_label.setText("未检测到本地安装")
            self.badge.setText("未安装")
            self.badge.setStyleSheet(
                "background-color:rgba(255,255,255,0.15); color:#cfcfcf; "
                "border-radius:9px; padding:3px 12px; font-size:12px; font-weight:600;"
            )

        self.clear_body()
        self.build_lite_body()

        # 兜底：与 ok-script 卡一致，强制隐藏安装进度三件套
        self._hide_install_progress_ui()
        self.update_progress_ui()
        # 立即刷一次运行态（refresh_badge 内部会调 _refresh_start_btn + run_tag，
        # 否则按钮要等下一轮 5 秒轮询才有槽，点了没反应）
        self.refresh_badge()
        # lite 更新检查（内部有一次性守卫，5s 轮询不会重复触发）
        if self._installed:
            self._lite_start_check()

    # ===== 未安装态通用操作区（lite / generic 共用） =====
    def _build_uninstalled_actions(self):
        """未安装时给三条出路：一键装 / 手动指定已有安装 / 打开官网。

        ok-script 卡不走这里——它有自己的 InstallWorker（NSIS 整包直解）路线。
        """
        key = self.app.get("key", "")

        # 装法有两种：官方安装包（Installer.exe）走 AppInstallerWorker；
        # zip 发布的（如 MaaEnd）走 ZipAppWorker 下载解压。都没配就只给官网。
        if key in INSTALLER_REPO or self.app.get("release_repo"):
            self.install_btn = PushButton("安装")
            self.install_btn.setFixedHeight(42)
            self.install_btn.setStyleSheet(
                "QPushButton { background-color:#1976d2; color:white; "
                "border-radius:8px; font-weight:600; } "
                "QPushButton:hover { background-color:#1565c0; }"
            )
            self.install_btn.setCursor(Qt.PointingHandCursor)
            self.install_btn.clicked.connect(self._on_install_from_official)
            self.body_box.addWidget(self.install_btn)

            self.install_bar = IndeterminateProgressBar()
            self.install_bar.setFixedHeight(4)
            self.install_bar.setVisible(False)
            self.body_box.addWidget(self.install_bar)

            hint = CaptionLabel(
                "点「安装」会下载官方安装包并启动它，按提示装完即可。"
                "装好后本卡片会自动定位到程序。")
            hint.setWordWrap(True)
            self.body_box.addWidget(hint)

        self.locate_btn = PushButton("选择已安装程序…")
        self.locate_btn.setFixedHeight(36)
        self.locate_btn.setCursor(Qt.PointingHandCursor)
        self.locate_btn.setToolTip(
            "如果你已经装好了、只是路径和预置的不同，用这个手动指定")
        self.locate_btn.clicked.connect(self._on_locate_exe)
        self.body_box.addWidget(self.locate_btn)

        site = self.app.get("website", "")
        if site:
            btn = PushButton("打开官网")
            btn.setFixedHeight(36)
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(
                lambda *a, url=site: QDesktopServices.openUrl(QUrl(url)))
            self.body_box.addWidget(btn)

    def _on_install_from_official(self):
        if getattr(self, "_installer_worker", None) is not None and \
                self._installer_worker.isRunning():
            return
        self.install_btn.setEnabled(False)
        self._show_install_progress_ui("正在准备…")
        if hasattr(self, "install_bar"):
            self.install_bar.setVisible(False)
        self.install_btn.setText("正在准备…")
        if self.app.get("release_repo") and not _git_repo_dir(self.app):
            w = ZipAppWorker(self.app, parent=self)
            w.progress.connect(self._on_installer_progress)
            w.percent.connect(self._on_installer_percent)
            w.done.connect(self._on_zip_done)
            w.failed.connect(self._on_installer_failed)
        else:
            w = AppInstallerWorker(
                self.app, os.path.join(LAUNCHER_DIR, "_install_tmp"), parent=self)
            w.progress.connect(self._on_installer_progress)
            w.percent.connect(self._on_installer_percent)
            w.done.connect(self._on_installer_done)
            w.failed.connect(self._on_installer_failed)
        self._installer_worker = w
        w.start()

    def _on_installer_progress(self, text):
        if not text:
            return
        if hasattr(self, "install_btn"):
            self.install_btn.setText(text)
        if hasattr(self, "install_status"):
            self.install_status.setText(text)

    def _on_installer_done(self, exe_path):
        self._installer_worker = None
        self._hide_install_progress_ui()
        # 装到的位置未必等于 config 预置路径 → 写回，否则下次启动又变「未安装」
        self.app["exe"] = exe_path
        _save_app_exe(self.app.get("key", ""), exe_path)
        self.rebuild_body()
        try:
            InfoBar.success("安装完成", "已定位到 %s" % exe_path,
                            duration=4000, parent=self,
                            position=InfoBarPosition.TOP_RIGHT)
        except Exception:
            pass

    def _on_zip_done(self, tag):
        """zip 安装/更新完成：exe 与版本号已由 worker 写回 config，这里只重建卡片。"""
        self._installer_worker = None
        self._hide_install_progress_ui()
        self.rebuild_body()
        try:
            InfoBar.success("安装完成", "已安装 %s" % (tag or "最新版本"),
                            duration=4000, parent=self,
                            position=InfoBarPosition.TOP_RIGHT)
        except Exception:
            pass

    def _on_installer_failed(self, msg):
        self._installer_worker = None
        self._hide_install_progress_ui()
        if hasattr(self, "install_btn"):
            self.install_btn.setEnabled(True)
            self.install_btn.setText("安装")
        QMessageBox.warning(self, "安装未完成", msg)

    def _on_locate_exe(self):
        start = os.path.dirname(self.app.get("exe", "") or "") or ""
        path, _ = QFileDialog.getOpenFileName(
            self, "选择程序主程序", start,
            "应用程序 (*.exe);;所有文件 (*.*)")
        if not path:
            return
        self.app["exe"] = path
        _save_app_exe(self.app.get("key", ""), path)
        self.rebuild_body()

    # ===== 右上角齿轮：添加快捷方式 / 浏览安装位置 / 卸载 =====
    def _build_card_menu(self):
        """齿轮下拉菜单。测试友好：只构建不 exec（exec 是模态，会阻塞无人值守测试）。"""
        menu = RoundMenu(parent=self)
        reserved = bool(self.app.get("reserved", False))
        inst = bool(getattr(self, "_installed", False)) and not reserved
        exe = ("") if reserved else (self.app.get("exe", "") or "")

        a_add = Action(FluentIcon.LINK, "添加桌面快捷方式")
        a_add.triggered.connect(self._create_desktop_shortcut)
        a_add.setEnabled(bool(exe) and os.path.isfile(exe))
        menu.addAction(a_add)

        a_open = Action(FluentIcon.FOLDER, "浏览安装位置")
        a_open.triggered.connect(self._open_install_dir)
        a_open.setEnabled(inst)
        menu.addAction(a_open)

        # 运行报告：最近一次运行的截图 + HTML 报告（没有就禁用）
        a_rep = Action(FluentIcon.DOCUMENT, "运行报告")
        a_rep.triggered.connect(self._open_run_report)
        a_rep.setEnabled(self._latest_report_dir() is not None)
        menu.addAction(a_rep)

        menu.addSeparator()

        a_un = Action(FluentIcon.DELETE, "卸载")
        a_un.triggered.connect(self.uninstall_app)
        a_un.setEnabled(inst)
        menu.addAction(a_un)
        return menu

    def _show_card_menu(self):
        self._build_card_menu().exec(
            self.gear_btn.mapToGlobal(QPoint(0, self.gear_btn.height() + 4)))

    def _open_install_dir(self):
        d = (getattr(self, "_install_dir", "")
             or os.path.dirname(self.app.get("exe", "") or ""))
        if d and os.path.isdir(d):
            QDesktopServices.openUrl(QUrl.fromLocalFile(d))
        else:
            QMessageBox.information(self, "浏览安装位置",
                                    "未找到安装目录（可能尚未安装）。")

    def _latest_report_dir(self):
        """最近一次运行报告所在目录；没有返回 None。

        先查历史索引；索引里没有就**扫磁盘**找 logs/reports/<key>/ 下最新的
        时间戳目录——助手还在跑时报告目录已经建好了，只是历史还没写进去。
        """
        if _reports is None:
            return None
        key = self.app.get("key", "")
        try:
            entry = _reports.latest_run(key)
            if entry:
                d = entry.get("report_dir") or ""
                if d and os.path.isfile(os.path.join(d, "report.html")):
                    return d
        except Exception:
            pass
        # 兜底：扫磁盘
        try:
            root = os.path.join(LAUNCHER_DIR, "logs", "reports", key)
            if not os.path.isdir(root):
                return None
            best, best_t = None, 0.0
            for name in os.listdir(root):
                d = os.path.join(root, name)
                if not os.path.isdir(d):
                    continue
                try:
                    t = os.path.getmtime(d)
                except OSError:
                    continue
                if t > best_t:
                    best, best_t = d, t
            if best and os.path.isfile(os.path.join(best, "report.html")):
                return best
            if best:
                return best          # 目录在、报告还没写（助手还在跑）
        except Exception:
            pass
        return None

    def _open_run_report(self):
        """打开最近一次运行报告的 HTML。"""
        d = self._latest_report_dir()
        if not d:
            QMessageBox.information(self, "运行报告",
                                    "还没有运行报告。启动一次助手后就会生成。")
            return
        try:
            QDesktopServices.openUrl(
                QUrl.fromLocalFile(os.path.join(d, "report.html")))
        except Exception:
            QMessageBox.information(self, "运行报告", str(d))

    def _create_desktop_shortcut(self):
        exe = self.app.get("exe", "") or ""
        if not exe or not os.path.isfile(exe):
            QMessageBox.information(self, "添加快捷方式",
                                    "未找到程序（可能尚未安装）。")
            return
        desktop = _desktop_dir()
        if not desktop:
            QMessageBox.warning(self, "添加快捷方式", "未能定位桌面目录。")
            return
        name = self.app.get("display") or self.app.get("key") or "App"
        lnk = os.path.join(desktop, name + ".lnk")
        if _write_lnk(lnk, exe, os.path.dirname(exe)):
            try:
                InfoBar.success("已创建快捷方式", lnk, duration=3000,
                                parent=self,
                                position=InfoBarPosition.TOP_RIGHT)
            except Exception:
                pass
        else:
            QMessageBox.warning(self, "添加快捷方式", "创建失败：" + lnk)

    def build_lite_body(self):
        """lite 模式动态区：已安装 = 启动/强关 + 卸载；未安装 = 通用操作区。"""
        if self._installed:
            self.start_btn = PushButton("▶  启动应用")
            # 当前 / 最新版本提示：ok-script 卡的版本信息由 app.json 提供，
            # lite 卡这里显式列出，免得最新版本只藏在按钮文案里。
            # 前端/后端本地就能读（exe 版本资源 + site-packages dist-info），
            # 构建时立即填充，不等网络检查——检查失败（GitHub API 超时/限流）
            # 也不会出现「当前版本 —」一直空着的僵局。
            self.ver_hint = CaptionLabel("前端 %s · 后端 %s" % (
                _exe_file_version(self.app.get("exe", "")) or "未知",
                _lite_backend_version(self.app) or "未知"))
            self.body_box.addWidget(self.ver_hint)
            self.start_btn.setFixedHeight(42)
            self.start_btn.setStyleSheet(
                "QPushButton { background-color:#2e7d32; color:white; border-radius:8px; "
                "font-weight:600; } QPushButton:hover { background-color:#1b5e20; }"
            )
            # 槽随运行态切换（见 _refresh_start_btn），与 ok-script 卡一致
            self.body_box.addWidget(self.start_btn)

            # 卸载已收进右上角齿轮菜单（_build_card_menu），卡身不再放重复按钮

            # 更新按钮：lite 助手走 GitHub Releases 检测（奇想盒 App 安装包随主仓库发布）
            self.update_btn = PushButton("检查更新中…")
            self.update_btn.setFixedHeight(38)
            self.update_btn.setEnabled(False)
            self.update_btn.setCursor(Qt.PointingHandCursor)
            self.update_btn.clicked.connect(self._on_lite_update)
            self.body_box.addWidget(self.update_btn)

            # 更新跑图路线（官方「更新脚本」一节）：路线仓库 json → App 脚本目录
            self.script_btn = PushButton("更新跑图路线")
            self.script_btn.setFixedHeight(38)
            self.script_btn.setCursor(Qt.PointingHandCursor)
            self.script_btn.clicked.connect(self._on_lite_script_update)
            self.body_box.addWidget(self.script_btn)

            # 查看版本（只读下拉）：与 ok-script 卡一致，可翻看各版本的更新说明
            ver_row = QHBoxLayout()
            ver_row.setSpacing(10)
            ver_row.addWidget(CaptionLabel("查看版本"))
            self.ver_combo = ComboBox()
            self.ver_combo.setMinimumWidth(200)
            self.ver_combo.setPlaceholderText("选择版本查看说明...")
            ver_row.addWidget(self.ver_combo)
            self.body_box.addLayout(ver_row)

            # 更新日志：展示在卡片里（不塞进确认弹窗），跟随上方下拉选择
            self.body_box.addWidget(CaptionLabel("更新说明"))
            self.changelog_text = QTextEdit()
            self.changelog_text.setReadOnly(True)
            self.changelog_text.setMinimumHeight(110)
            self.changelog_text.setPlainText("正在获取更新说明…")
            self.body_box.addWidget(self.changelog_text)
        else:
            self.status_label.setText("未检测到本地安装")
            self._build_uninstalled_actions()

    def _rebuild_generic_body(self):
        """generic 模式重建：独立 exe 程序（非 ok-script、非奇想盒形态）。

        与 lite 的区别：
          - 版本来自本地 git tag（_git_tag_version），不是 exe 版本资源/后端包
          - **不做 GitHub 更新检查**：这类程序自带更新机制（如一条龙自行 git
            增量更新），我们再去拉 release 并静默安装，容易和它自己的更新打架
          - 不做「更新到任意版本 / 跑图路线」这类只有奇想盒才有的按钮
        保留四件套：运行状态 / 启动 / 强制关闭 / 卸载。
        """
        cfg_exe = self.app.get("exe", "") or ""
        self._lite = False
        self._generic = True
        self._installed = bool(cfg_exe) and os.path.isfile(cfg_exe)
        self._host_ready = False
        self._host_actual = ""
        self._install_dir = os.path.dirname(cfg_exe) or ""
        self.data = {}
        self.profile = {}

        self.cover.setPixmap(make_icon(self.app["icon"]).pixmap(96, 96))
        self.profile_tag.clear()
        self.profile_tag.setVisible(False)

        if self._installed:
            ver = _git_tag_version(self.app)
            self.ver_tag.setText(ver or "已安装")
            self.ver_tag.setStyleSheet(
                "background-color:#455a64; color:#ffffff; border-radius:6px; "
                "padding:2px 8px; font-size:11px;"
            )
            self.status_label.setText("")
            self.badge.setText("已安装")
            self.badge.setStyleSheet(
                "background-color:#2e7d32; color:#ffffff; border-radius:9px; "
                "padding:3px 12px; font-size:12px; font-weight:600;"
            )
        else:
            self.ver_tag.setText("未安装")
            self.ver_tag.setStyleSheet(
                "background-color:#616161; color:#ffffff; border-radius:6px; "
                "padding:2px 8px; font-size:11px;"
            )
            self.status_label.setText("未检测到本地安装")
            self.badge.setText("未安装")
            self.badge.setStyleSheet(
                "background-color:rgba(255,255,255,0.15); color:#cfcfcf; "
                "border-radius:9px; padding:3px 12px; font-size:12px; font-weight:600;"
            )

        self.clear_body()
        self.build_generic_body()

        self._hide_install_progress_ui()
        self.update_progress_ui()
        # 立即刷一次运行态（否则按钮要等下一轮 5s 轮询才有槽，点了没反应）
        self.refresh_badge()
        # 更新检查（内部有一次性守卫，5s 轮询不会重复 fetch）
        if self._installed:
            self._generic_start_check()

    def build_generic_body(self):
        """generic 模式动态区：已安装 = 启动/强关 + 卸载；未安装 = 提示 + 官网。

        刻意不放更新相关控件：这类程序自带更新机制，本启动器只负责
        「装没装、能不能起来、是不是在跑」。
        """
        if self._installed:
            self.start_btn = PushButton("▶  启动应用")
            ver = _git_tag_version(self.app)
            self.ver_hint = CaptionLabel("本地版本 %s" % (ver or "未知"))
            self.ver_hint.setWordWrap(True)
            self.body_box.addWidget(self.ver_hint)

            # 更新区：git 仓库（就地 pull）或 release zip（下载解压）二选一，
            # 两种都不是就无法在启动器内更新，不给按钮。
            if _git_repo_dir(self.app) or self.app.get("release_repo"):
                self.gen_update_btn = PushButton("检查更新中…")
                self.gen_update_btn.setFixedHeight(38)
                self.gen_update_btn.setEnabled(False)
                self.gen_update_btn.setCursor(Qt.PointingHandCursor)
                self.gen_update_btn.clicked.connect(self._on_generic_update)
                self.body_box.addWidget(self.gen_update_btn)

                self.gen_update_bar = IndeterminateProgressBar()
                self.gen_update_bar.setFixedHeight(4)
                self.gen_update_bar.setVisible(False)
                self.body_box.addWidget(self.gen_update_bar)

            self.start_btn.setFixedHeight(42)
            self.start_btn.setStyleSheet(
                "QPushButton { background-color:#2e7d32; color:white; border-radius:8px; "
                "font-weight:600; } QPushButton:hover { background-color:#1b5e20; }"
            )
            self.body_box.addWidget(self.start_btn)

            # 卸载已收进右上角齿轮菜单（_build_card_menu），卡身不再放重复按钮

            # 官方站点（一条龙这类自带更新，指回它自己的更新入口最省事）
            site = self.app.get("website", "")
            if site:
                site_btn = PushButton("打开官方站点（更新请走它自己的启动器）")
                site_btn.setFixedHeight(36)
                site_btn.setCursor(Qt.PointingHandCursor)
                site_btn.clicked.connect(
                    lambda *a, url=site: QDesktopServices.openUrl(QUrl(url)))
                self.body_box.addWidget(site_btn)
        else:
            self.status_label.setText("未检测到本地安装")
            self._build_uninstalled_actions()

    # ===== generic 更新：本地 git 仓库 fetch + pull --ff-only =====
    def _generic_start_check(self):
        """启动更新检查。每次 rebuild 只触发一次，避免 5s 轮询反复 fetch。"""
        if getattr(self, "_gen_check_started", False):
            return
        self._gen_check_started = True
        if not hasattr(self, "gen_update_btn"):
            return
        # 两条更新路线：本地 git 仓库 → pull；release zip 发布 → 下载解压。
        # 一条龙走前者，MaaEnd 这类走后者。都不是就明说无法更新，别给假按钮。
        if _git_repo_dir(self.app):
            if not GitVersionFetcher._find_git():
                self.gen_update_btn.setText("未找到 git，无法更新")
                self.gen_update_btn.setEnabled(False)
                return
            w = GenericUpdateCheckWorker(self.app, parent=self)
        elif self.app.get("release_repo"):
            w = ZipAppCheckWorker(self.app, parent=self)
        else:
            self.gen_update_btn.setText("非 git 仓库且未配置发布源，无法更新")
            self.gen_update_btn.setEnabled(False)
            return
        self._gen_check_worker = w
        self._gen_check_worker.done.connect(self._on_generic_check_done)
        self._gen_check_worker.failed.connect(self._on_generic_check_failed)
        self._gen_check_worker.start()

    def _on_generic_check_done(self, info):
        self._gen_check_worker = None
        if not hasattr(self, "gen_update_btn"):
            return
        behind = info.get("behind", 0)
        rt = info.get("remote_tag") or ""
        lt = info.get("local_tag") or ""
        if behind > 0:
            self.gen_update_btn.setText("有新版本，点此更新（落后 %d 个提交）" % behind)
            self.gen_update_btn.setEnabled(True)
            self.ver_hint.setText("本地版本 %s　·　最新 %s（落后 %d 个提交）"
                                  % (lt or "未知", rt, behind))
        else:
            self.gen_update_btn.setText("已是最新")
            self.gen_update_btn.setEnabled(False)
            self.ver_hint.setText("本地版本 %s　·　已是最新" % (lt or "未知"))
        self._gen_has_update = behind > 0

    def _on_generic_check_failed(self, msg):
        self._gen_check_worker = None
        if not hasattr(self, "gen_update_btn"):
            return
        self.gen_update_btn.setText("检查更新失败（点击重试）")
        self.gen_update_btn.setEnabled(True)
        self._gen_retry = True

    def _on_generic_update(self):
        """点更新按钮：失败态 → 重试检查；有新版 → 关进程后拉取。"""
        # 失败态的按钮点了是「重新检查」
        if getattr(self, "_gen_retry", False):
            self._gen_retry = False
            self._gen_check_started = False
            self.gen_update_btn.setText("检查更新中…")
            self.gen_update_btn.setEnabled(False)
            self._generic_start_check()
            return

        if not getattr(self, "_gen_has_update", False):
            return

        # 更新前必须关掉程序：它运行中是 git 仓库被占用 + 代码正在被使用
        # force=True：这是「放行还是拦截」的决策点，必须拿此刻真实状态，
        # 不能读可能过期的缓存（缓存 TTL 3s，误判会让更新写坏运行中的代码）
        if self._is_process_running(force=True):
            ans = QMessageBox.question(
                self, "需要先关闭程序",
                "该程序正在运行，更新会修改它的代码，必须先关闭。\n\n"
                "是否关闭它并继续更新？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
            exe_name = os.path.basename(self.app.get("exe", "")) or ""
            if exe_name:
                subprocess.run(["taskkill", "/IM", exe_name, "/F", "/T"],
                               capture_output=True, text=True, encoding="gbk",
                               errors="replace",
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                # 原本这里是主线程的 **time.sleep(2)** —— 点一次「更新」必然硬冻结
                # 整扇窗口 2 秒整（全代码里唯一确定性的秒级卡顿，拖窗口会立刻露馅）。
                # 改为把后续流程交给 singleShot：等进程退出的这 2 秒里事件循环照常转，
                # 界面可拖动可响应，到点后由回调接着往下走。
                self.gen_update_btn.setEnabled(False)
                self.gen_update_btn.setText("正在关闭程序…")
                QTimer.singleShot(2000, self._continue_generic_update)
                return

        # 程序本来就没运行（或无需 taskkill）：直接续跑
        self._continue_generic_update()

    def _continue_generic_update(self):
        """taskkill 之后 / 直接放行的通用更新续跑逻辑。

        【为什么拆出来】原先这段紧跟在主线程 time.sleep(2) 后面，点一次「更新」
        窗口就冻结 2 秒。拆成独立方法后可被 QTimer.singleShot 延后调用，期间
        Qt 事件循环不会被占住。
        """
        try:
            self.gen_update_btn.setEnabled(True)
        except Exception:
            pass

        if getattr(self, "_gen_update_worker", None) is not None and \
                self._gen_update_worker.isRunning():
            return

        self.gen_update_btn.setEnabled(False)
        self.gen_update_btn.setText("更新中…")
        # 更新同样要下载几百 MB，用带百分比/暂停/取消的那套进度 UI
        self._show_install_progress_ui("准备更新…")
        if hasattr(self, "gen_update_bar"):
            self.gen_update_bar.setVisible(False)

        # 更新路线与检查路线必须一致：git 仓库走 pull，zip 发布走下载解压
        if _git_repo_dir(self.app):
            w = GenericUpdateWorker(self.app, parent=self)
            w.progress.connect(self._on_generic_update_progress)
            w.done.connect(self._on_generic_update_done)
            w.failed.connect(self._on_generic_update_failed)
        else:
            w = ZipAppWorker(self.app, parent=self)
            w.progress.connect(self._on_generic_update_progress)
            w.percent.connect(self._on_installer_percent)
            w.done.connect(self._on_zip_done)
            w.failed.connect(self._on_generic_update_failed)
        self._gen_update_worker = w
        w.start()

    def _on_generic_update_progress(self, text):
        if not text:
            return
        if hasattr(self, "gen_update_btn"):
            self.gen_update_btn.setText(text)
        if hasattr(self, "install_status"):
            self.install_status.setText(text)

    def _on_generic_update_done(self, new_tag):
        self._gen_update_worker = None
        self._hide_install_progress_ui()
        # 重新读版本并刷新整张卡（检查状态也要重置，否则按钮停在“有新版本”）
        self._gen_check_started = False
        self._gen_has_update = False
        self._gen_retry = False
        self.rebuild_body()
        try:
            InfoBar.success("更新完成", "已更新到 %s" % (new_tag or "最新版本"),
                            duration=3000, parent=self,
                            position=InfoBarPosition.TOP_RIGHT)
        except Exception:
            QMessageBox.information(self, "更新完成",
                                    "已更新到 %s" % (new_tag or "最新版本"))

    def _on_generic_update_failed(self, msg):
        self._gen_update_worker = None
        self._hide_install_progress_ui()
        if hasattr(self, "gen_update_btn"):
            self.gen_update_btn.setEnabled(True)
            self.gen_update_btn.setText("更新失败，点击重试")
            self._gen_retry = True
        QMessageBox.warning(self, "更新失败", msg)

    # ===== lite 更新：exe 版本资源 + GitHub Releases latest =====
    def _lite_start_check(self):
        """lite 更新检查。每次 rebuild 只触发一次，避免 5s 轮询打爆 GitHub API
        （releases/latest 未登录限 60 次/小时）。"""
        if getattr(self, "_lite_check_started", False):
            return
        self._lite_check_started = True
        repo = GITHUB_RELEASE_REPO.get(self.app.get("key", ""))
        if not repo:
            self._lite_set_btn("版本检测不可用")
            return
        self._lite_check_worker = LiteReleaseCheckWorker(repo[0], repo[1], parent=self)
        self._lite_check_worker.done.connect(self._on_lite_check_done)
        self._lite_check_worker.failed.connect(self._on_lite_check_failed)
        self._lite_check_worker.start()

    def _lite_set_btn(self, text, enabled=False, style=None):
        if not hasattr(self, "update_btn"):
            return
        self.update_btn.setText(text)
        self.update_btn.setEnabled(enabled)
        if style:
            self.update_btn.setStyleSheet(style)

    def _rewire_update_btn_retry(self):
        """把更新按钮临时接到「重试检查」上（检查失败/异常时的统一恢复入口）。"""
        if not hasattr(self, "update_btn"):
            return
        try:
            self.update_btn.clicked.disconnect()
        except Exception:
            pass
        self.update_btn.clicked.connect(self._on_lite_check_retry)

    def _on_lite_check_failed(self, err):
        # 失败不再灰死按钮：改成可点击重试（GitHub API 未登录限 60 次/小时 +
        # 国内网络波动，一次失败很常见，必须给用户重试入口）
        self._lite_set_btn("检查更新失败（网络）· 点击重试", enabled=True)
        self._rewire_update_btn_retry()
        if hasattr(self, "changelog_text"):
            self.changelog_text.setPlainText(
                "更新检查失败（网络）：%s\n\n点击上方「检查更新失败」按钮重试。" % err)

    def _on_lite_check_retry(self):
        """检查失败后的手动重试入口：重置一次性守卫后重新走 _lite_start_check。"""
        w = getattr(self, "_lite_check_worker", None)
        if w is not None and w.isRunning():
            return  # 上一次检查还在跑，防连点
        self._lite_check_started = False
        self._lite_set_btn("检查更新中…", enabled=False)
        self._lite_start_check()

    def _on_lite_check_done(self, info):
        # 恢复按钮 → 更新入口：失败路径会把按钮改接到「重试」，成功后必须接回来
        if hasattr(self, "update_btn"):
            try:
                self.update_btn.clicked.disconnect()
            except Exception:
                pass
            self.update_btn.clicked.connect(self._on_lite_update)
        info = info or {}
        tag = (info.get("tag") or "").strip()
        if not tag:
            self._lite_set_btn("检查更新失败 · 点击重试", enabled=True)
            self._rewire_update_btn_retry()
            return
        cur = _exe_file_version(self.app.get("exe", ""))
        if not cur:
            self._lite_set_btn("无法识别本机版本 · 点击重试", enabled=True)
            self._rewire_update_btn_retry()
            return
        self._lite_remote = (tag, info.get("exe") or "", info.get("body") or "")
        self._lite_whl = info.get("whl") or ""
        # 各版本资产映射：选哪个版本，就下哪个版本的包
        self._lite_assets = {v["tag"]: (v.get("exe") or "", v.get("whl") or "")
                             for v in (info.get("versions") or [])}
        # 版本下拉 + 更新说明（与 ok-script 卡同款交互：选版本 → 看该版本说明）
        latest_item = tag          # 最新项可能被标成「3.1.0（最新）」，选中/看说明要用标注后的文本
        self._lite_version_map = {}
        if hasattr(self, "ver_combo"):
            try:
                self.ver_combo.currentTextChanged.disconnect()
            except Exception:
                pass
            self.ver_combo.clear()
            for v in (info.get("versions") or []):
                self._lite_version_map[v["tag"]] = v.get("body") or ""
                self.ver_combo.addItem(v["tag"])
            if tag and tag not in self._lite_version_map:
                # 列表没拉到时至少把 latest 放进去
                self._lite_version_map[tag] = info.get("body") or ""
                self.ver_combo.insertItem(0, tag)
            # 下拉标注「哪个是哪个」：奇想盒三条版本线（前端 exe / 后端 whl /
            # release tag）互不相干、经常不同步，只标一个「（当前）」会让人以为是 bug
            # （2026-10-02 用户反馈：前端 2.4.7 + 后端 2.4.8 时下拉看着怪）。
            # 现在分别标：当前前端 / 当前后端 / 最新。
            latest_item = self._lite_mark_combo(tag)
            self.ver_combo.currentTextChanged.connect(self._on_lite_version_changed)
            if latest_item and self.ver_combo.findText(latest_item) >= 0:
                self.ver_combo.setCurrentText(latest_item)
        self._lite_show_changelog(latest_item)
        self._lite_refresh_version_info(tag)
        # 按钮按「当前选中项」刷新（默认选中 latest）
        self._lite_refresh_update_btn()

    def _lite_refresh_version_info(self, tag=None):
        """重算卡片上的三条版本线提示（前端/后端/仓库最新）+ 徽章 + 有更新标志。

        后端刚装完时必须调一次：否则「后端 X」停留在更新前 check 时的旧值，
        用户会以为启动器没刷新（2026-10-02 用户截图反馈）。
        """
        cur = _exe_file_version(self.app.get("exe", ""))
        latest = tag or (getattr(self, "_lite_remote", ("", ""))[0]
                         if getattr(self, "_lite_remote", None) else "")
        try:
            has_new = bool(latest) and compare_version(
                _normalize_tag(latest), _normalize_tag(cur)) > 0
        except Exception:
            has_new = False
        # 存标志位供 snapshot() 用：QStackedWidget 里非当前页控件 isVisible()
        # 恒为 False，靠 update_btn.isVisible() 判断会让总览页永远看不到更新提示
        self._lite_has_update = has_new
        if hasattr(self, "ver_hint"):
            be = _lite_backend_version(self.app)
            self.ver_hint.setText(
                "前端 %s · 后端 %s · 仓库最新 %s%s"
                % (cur, be or "未知", latest or "—",
                   "（有更新）" if has_new else "（已是最新）"))
        # 徽章同步一次：rebuild 时调的那次还不知道有没有更新，这里补刷成「可更新 <tag>」
        self.refresh_badge()

    def _lite_mark_one(self, ver, suffix):
        """给某个版本号打标注：在列表里就改名，不在就按版本号倒序插一项。返回新项文本。"""
        item = "%s%s" % (ver, suffix)
        idx = self.ver_combo.findText(ver)
        if idx >= 0:
            # 说明文本跟着搬到新 key（选标注项仍能看到该版官方说明）
            self._lite_version_map[item] = self._lite_version_map.pop(ver, "")
            self.ver_combo.setItemText(idx, item)
            return item
        self._lite_version_map[item] = ""
        pos = self.ver_combo.count()
        try:
            vn = _normalize_tag(ver)
            for i in range(self.ver_combo.count()):
                if compare_version(_normalize_tag(self.ver_combo.itemText(i)), vn) < 0:
                    pos = i
                    break
        except Exception:
            pos = self.ver_combo.count()
        self.ver_combo.insertItem(pos, item)
        return item

    def _lite_mark_combo(self, latest_tag):
        """按当前真实版本给下拉打标注（当前前端 / 当前后端 / 最新）。

        约定：调用前 combo 里必须是**裸版本号**、_lite_version_map 的 key 亦然
        （_on_lite_check_done 刚重建完、或 _lite_remark_after_install 刚剥完标注）。
        返回标注后的「最新」项文本，供选中/显示说明使用。
        """
        cur = _exe_file_version(self.app.get("exe", ""))
        cur_be = _lite_backend_version(self.app)
        marks = {}
        if cur:
            marks.setdefault(cur, []).append("当前前端")
        if cur_be:
            marks.setdefault(cur_be, []).append("当前后端")
        latest_item = latest_tag
        for ver, kinds in marks.items():
            item = self._lite_mark_one(ver, "（%s）" % "·".join(kinds))
            if ver == latest_tag:
                latest_item = item
        if latest_tag and latest_tag not in marks and self.ver_combo.findText(latest_tag) >= 0:
            latest_item = self._lite_mark_one(latest_tag, "（最新）")
        return latest_item

    def _lite_remark_after_install(self):
        """装完（前端/后端）立即重标下拉，别等下次检查更新。

        步骤：剥掉所有旧标注（map 的 key 一并还原成裸版本号）→ 按当前版本重标 →
        恢复到原来选中的那一项。
        """
        if not hasattr(self, "ver_combo") or self.ver_combo.count() == 0:
            return
        strip = lambda t: re.sub(r"（[^（）]*）\s*$", "", t or "").strip()
        sel_raw = strip(self.ver_combo.currentText())
        try:
            self.ver_combo.currentTextChanged.disconnect()
        except Exception:
            pass
        items = [self.ver_combo.itemText(i) for i in range(self.ver_combo.count())]
        self.ver_combo.clear()
        for it in items:
            raw = strip(it)
            if raw != it:
                self._lite_version_map[raw] = self._lite_version_map.pop(it, "")
            self.ver_combo.addItem(raw)
        latest = (getattr(self, "_lite_remote", ("", ""))[0]
                  if getattr(self, "_lite_remote", None) else "")
        self._lite_mark_combo(latest)
        self.ver_combo.currentTextChanged.connect(self._on_lite_version_changed)
        # 恢复原来选中的项（按裸版本号找，选中它重标后的文本）
        for i in range(self.ver_combo.count()):
            if strip(self.ver_combo.itemText(i)) == sel_raw:
                self.ver_combo.setCurrentIndex(i)
                return
        self._lite_refresh_update_btn()

    def _lite_pick_frontend(self, sel):
        """前端 exe 的实际来源版本——所选版本没发 exe 时向下取最近一个带 exe 的版本。

        官方只给部分版本发 setup exe（实测 2.4.9、2.4.8 都只发了 whl），而后端 whl
        每个版本都有。所以按官方思路：选 2.4.9 → 2.4.8 也没有 → 用 2.4.7 的 exe。
        返回 (exe_url, 实际前端版本 tag)；找不到返回 ("", "")。
        """
        assets = getattr(self, "_lite_assets", {}) or {}
        e = assets.get(sel, ("", ""))[0]
        if e:
            return e, sel
        best = ""
        try:
            sel_n = _normalize_tag(sel)
            for t, (eu, _w) in assets.items():
                if not eu:
                    continue
                try:
                    if compare_version(_normalize_tag(t), sel_n) <= 0 and (
                            not best
                            or compare_version(_normalize_tag(t), _normalize_tag(best)) > 0):
                        best = t
                except Exception:
                    continue
        except Exception:
            best = ""
        return (assets.get(best, ("", ""))[0], best) if best else ("", "")

    def _lite_refresh_update_btn(self):
        """更新按钮跟随「查看版本」下拉的选中项。

        奇想盒有前端（exe）与后端（whl）两条独立版本线，所以对每个组件**分别**
        评估方向（升 / 降 / 已是该版 / 无资产），再组合成按钮文案：
          - 所选版本没发前端 exe 时，前端 exe 向下取最近一个带 exe 的版本
            （如选 2.4.9 → 2.4.8 也没有 → 用 2.4.7 的 exe），按钮写明「取自 X」
          - 后端 whl 每个版本都有，直接用所选版本
          - 例：选 2.4.9 → 「更新前端（取自2.4.7）到 2.4.7 + 后端已是 2.4.9（无可执行更新）」
                选 2.4.7 → 「更新前端到 2.4.7 + 降级后端到 2.4.7」
          - 全部无可执行动作 → 灰禁用并写明原因
        """
        if not hasattr(self, "update_btn") or not hasattr(self, "ver_combo"):
            return
        cur_fe = _exe_file_version(self.app.get("exe", ""))
        cur_be = _lite_backend_version(self.app)
        # 剥掉下拉里的一切标注后缀（（当前前端）/（当前后端）/（最新）/（当前）…）
        sel = re.sub(r"（[^（）]*）\s*$", "", self.ver_combo.currentText()).strip()
        if not sel:
            return

        assets = getattr(self, "_lite_assets", {}) or {}
        whl_u = assets.get(sel, ("", ""))[1]          # 后端 whl 直接用所选版本
        exe_u, fe_tag = self._lite_pick_frontend(sel)  # 前端向下取最近带 exe 的版本
        self._lite_selected = (sel, exe_u, whl_u, fe_tag)

        def _cmp(a, b):
            try:
                return compare_version(_normalize_tag(a), _normalize_tag(b))
            except Exception:
                return 0

        grey = ("QPushButton { background-color:rgba(255,255,255,0.10); "
                "color:#9aa0a6; border-radius:8px; font-weight:600; }")
        orange = ("QPushButton { background-color:#e65100; color:white; "
                  "border-radius:8px; font-weight:600; } "
                  "QPushButton:hover { background-color:#bf360c; }")
        blue = ("QPushButton { background-color:#1976d2; color:white; "
                "border-radius:8px; font-weight:600; } "
                "QPushButton:hover { background-color:#0d47a1; }")

        # 选中「（当前）」且该版本没有任何官方资产：无操作
        if cur_fe and sel == cur_fe and not exe_u and not whl_u:
            self._lite_set_btn("已是最新（%s）" % cur_fe, enabled=False, style=grey)
            return

        # 分别评估前端 / 后端方向：
        #   - 前端方向基于「实际来源版本 fe_tag」vs 当前前端（所选版可能没发 exe，
        #     此时 fe_tag 低于 sel，按钮里要写明「取自 fe_tag」）
        #   - 后端方向基于 sel vs 当前后端
        # 只把「真正要装」的组件（更新/降级）放进按钮；「已是该版」的组件不占位置
        parts = []
        if exe_u:
            fe = _cmp(fe_tag, cur_fe) if (cur_fe and fe_tag) else 1
            if fe != 0:
                src = "（取自%s）" % fe_tag if fe_tag != sel else ""
                parts.append("%s前端%s到 %s" % ("更新" if fe > 0 else "降级", src, fe_tag))
        if whl_u:
            be = _cmp(sel, cur_be) if cur_be else 1
            if be != 0:
                parts.append("%s后端到 %s" % ("更新" if be > 0 else "降级", sel))
        if not parts:
            # 所选版本前后端都已是该版，或该版本两类资产都不可用
            self._lite_set_btn("所选版本已是最新（%s）" % sel, enabled=False, style=grey)
            return
        # 颜色：全是「降级」 → 蓝；含「更新」 → 橙
        style = blue if all(p.startswith("降级") for p in parts) else orange
        self._lite_set_btn(" + ".join(parts), enabled=True, style=style)

    def _on_lite_update(self):
        """按官方手动更新流程：先装前端（exe），再装后端（whl）。

        顺序不能反——官方明确要求先跑 exe 更新前端、再更新后端；倒过来会被前端
        安装覆盖掉刚装好的后端（后端就装在内嵌 python 的 site-packages 里）。
        更新目标跟随「查看版本」下拉的选中项（可与官方流程一样升到最新，也可降级）。
        """
        _sel = getattr(self, "_lite_selected", ("", "", "", ""))
        sel, exe_url, whl_url, fe_tag = (_sel + ("", "", "", ""))[:4]
        if not sel:
            return
        if not exe_url and not whl_url:
            # 该版本两类资产都没有：引导去 releases 页手动处理
            repo = GITHUB_RELEASE_REPO.get(self.app.get("key", ""))
            url = ("https://github.com/%s/%s/releases/tag/%s" % (repo + (sel,))) if repo \
                else (self.app.get("website", "") or "")
            if url:
                QDesktopServices.openUrl(QUrl(url))
            return
        cur_fe = _exe_file_version(self.app.get("exe", ""))
        cur_be = _lite_backend_version(self.app)

        def _cmp(a, b):
            try:
                return compare_version(_normalize_tag(a), _normalize_tag(b))
            except Exception:
                return 0

        fe_act = bool(exe_url and fe_tag and (not cur_fe or _cmp(fe_tag, cur_fe) != 0))
        # 后端 whl 两种情况都要装：①所选后端与当前不同；②前端要动——
        # 前端安装程序会重置内嵌后端，装完必须重装 whl 才能把后端恢复到所选版本
        be_act = bool(whl_url and (fe_act or not cur_be or _cmp(sel, cur_be) != 0))
        if not fe_act and not be_act:
            return
        self._lite_need_whl = be_act
        steps = []
        targets = []
        if fe_act:
            targets.append("前端 %s" % fe_tag)
            note = ("所选 %s 未发布前端 exe，使用 %s 的安装包" % (sel, fe_tag)
                    if fe_tag != sel else "前端 %s → %s" % (cur_fe or "?", fe_tag))
            steps.append("1. 前端安装包（exe）：%s" % note)
        if be_act:
            targets.append("后端 %s" % sel)
            be_down = bool(cur_be and _cmp(sel, cur_be) < 0)
            if not fe_act:
                # 只动后端：说清从哪到哪
                note = "后端 %s → %s" % (cur_be or "?", sel)
            elif cur_be and _cmp(sel, cur_be) == 0:
                # 后端本来就是所选版本：前端装完被重置，重装 whl 属于「恢复」
                note = ("前端安装程序会重置内嵌后端，装完前端后重装 whl，"
                        "恢复后端到 %s" % sel)
            else:
                # 后端版本随所选变化：这是真正的更新/降级，不是恢复
                note = ("前端安装程序会重置内嵌后端，装完前端后安装 whl，"
                        "%s后端到 %s" % ("降级" if be_down else "更新", sel))
            steps.append("%d. 后端包（whl）：%s" % (len(steps) + 1, note))
        ans = QMessageBox.question(
            self.window(), "更新「%s」：%s"
            % (self.app.get("display", ""), " · ".join(targets)),
            "确认后将全自动一条龙完成（只需这一次确认）：\n"
            "① 下载并静默安装前端到当前安装目录「%s」（跟随本机实际安装位置，"
            "可能弹出一次系统授权）\n"
            "② 自动下载并安装后端（whl）\n"
            "全程只写入该安装目录，不会安装到系统盘。\n\n"
            "%s\n\n更新说明请见卡片内的「更新说明」。\n\n是否开始？"
            % (os.path.dirname(self.app.get("exe", "")), "\n".join(steps)),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        if fe_act:
            # 前端包的路径按实际来源版本 fe_tag 命名（如选 2.4.9 实际装 2.4.7 的 exe）
            if be_act and whl_url:
                self._lite_start_whl_prefetch(sel, whl_url)  # 前端装期间并行预下载后端
            self._lite_download(fe_tag or sel, exe_url, "exe")
        else:
            self._lite_download(sel, whl_url, "whl")

    def _lite_download(self, tag, url, stage):
        """下载更新包（exe 或 whl），下载完按 stage 分派到对应安装步骤。"""
        self._lite_stage = stage
        cache = os.path.join(LAUNCHER_CACHE_DIR, "whimbox-update")
        fname = ("whimbox_app-setup-%s.exe" if stage == "exe"
                 else "whimbox-%s-py3-none-any.whl") % tag.lstrip("v")
        save = os.path.join(cache, fname)
        if os.path.isfile(save) and os.path.getsize(save) > 0:
            # 已下过直接进入下一步（重复点击不重复下载）
            self._lite_after_download(save)
            return
        # 复用 ok-script 卡的持久进度三件套（lite 分支 rebuild 时已隐藏）
        self.install_progress.setRange(0, 100)
        self.install_progress.setValue(0)
        self.install_progress.setVisible(True)
        self.install_status.setText("正在测速下载源（万载云节点 + 直链）…")
        self.install_status.setVisible(True)
        self.install_cancel_btn.setText("✕ 取消下载")
        self.install_cancel_btn.setVisible(True)
        try:
            self.install_cancel_btn.clicked.disconnect()
        except Exception:
            pass
        self.install_cancel_btn.clicked.connect(self._lite_cancel_download)
        self.update_btn.setEnabled(False)

        self._lite_dl_worker = LiteDownloadWorker(url, save, parent=self,
                                                  key=self.app.get("key", ""))
        self._lite_dl_worker.progress.connect(self._on_lite_progress)
        self._lite_dl_worker.finished_ok.connect(self._on_lite_downloaded)
        self._lite_dl_worker.failed.connect(self._on_lite_dl_failed)
        self._lite_dl_worker.start()

    def _on_lite_progress(self, done, total):
        pct = int(done * 100 / total) if total else 0
        self.install_progress.setValue(pct)
        self.install_status.setText("正在下载更新包… %d%%（%.1f / %.1f MB）"
                                    % (pct, done / 1048576, max(total, 1) / 1048576))

    def _on_lite_downloaded(self, path):
        self._hide_install_progress_ui()
        self.install_status.setText("下载完成")
        self.install_status.setVisible(True)
        self._lite_after_download(path)

    def _lite_after_download(self, path):
        if getattr(self, "_lite_stage", "exe") == "exe":
            self._lite_run_installer(path)
        else:
            self._lite_install_backend(path)

    def _lite_install_backend(self, whl_path):
        """官方「手动更新后端」的等价自动化：用奇想盒内嵌 python 装 whl。

        官方流程是 App 设置里选 whl 文件后自动安装；后端实际装在内嵌 python 的
        site-packages（实测有 whimbox + whimbox-<ver>.dist-info），所以用内嵌
        python 跑 pip install 是同一效果。
        """
        exe = self.app.get("exe", "")
        py = os.path.join(os.path.dirname(exe), "python-embedded", "python.exe")
        if not os.path.isfile(py):
            QMessageBox.warning(
                self.window(), "后端更新",
                "找不到奇想盒内嵌 Python：\n%s\n\n请打开奇想盒 → 设置 →「手动更新后端」，"
                "选择已下载的 whl 文件：\n%s" % (py, whl_path),
            )
            return
        # 先关掉奇想盒，避免占用正在替换的后端文件
        subprocess.run(
            ["taskkill", "/IM", os.path.basename(exe), "/F", "/T"],
            capture_output=True, text=True, encoding="gbk", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        # pip 阶段同样给心跳（不设超时上界：装到一半被杀会留下残缺后端）
        self._lite_start_spin("正在安装后端（pip install whl）…（秒数停住不动=卡住了）")

        self._lite_pip_worker = LitePipWorker(py, whl_path, parent=self)
        self._lite_pip_worker.finished_ok.connect(self._on_lite_pip_done)
        self._lite_pip_worker.failed.connect(self._on_lite_pip_failed)
        self._lite_pip_worker.progress_text.connect(self._on_lite_pip_progress)
        self._lite_pip_worker.progress.connect(self._on_lite_pip_percent)
        self._lite_pip_worker.start()

    def _on_lite_pip_progress(self, text):
        """pip 的实时输出尾巴 → 下一秒的 spin 心跳里带出来（替代被隐藏的黑窗）。"""
        self._lite_spin_detail = text

    def _on_lite_pip_percent(self, pct):
        """pip 的真实进度 → 把走马灯切成会涨的确定进度条（和终端里一样）。"""
        self._lite_spin_pct = max(0, min(100, int(pct)))   # 状态行也跟着显示百分比
        bar = self.install_progress
        if bar.minimum() == 0 and bar.maximum() == 0:
            bar.setRange(0, 100)          # 走马灯 → 0-100 确定进度
        bar.setValue(self._lite_spin_pct)

    def _on_lite_pip_done(self, out):
        self._lite_stop_spin()
        self._hide_install_progress_ui()
        _sel = getattr(self, "_lite_selected", ("", "", "", "")) or ("", "", "", "")
        tag = _sel[0]
        fe_tag = _sel[3] if len(_sel) > 3 else tag
        self.install_status.setText("后端更新完成")
        self.install_status.setVisible(True)
        # 后端刚装完：立即重算 ver_hint / 徽章 / 按钮，别让卡片停留在更新前的旧值
        # （此前只弹完成框不刷新，「后端 X」一直显示装之前的版本，像没刷新一样）
        self._lite_refresh_version_info()
        self._lite_refresh_update_btn()
        self._lite_remark_after_install()   # 下拉的「（当前后端）」标注挪到刚装的版本
        # 所选版本没发前端 exe 时，前端实际装的是更低的 fe_tag，提示里写清楚
        fe_note = "" if (fe_tag and fe_tag == tag) else "（前端实际为 %s）" % fe_tag
        QMessageBox.information(
            self.window(), "更新完成",
            "奇想盒已更新到 %s%s，重新打开奇想盒即可生效。" % (tag, fe_note),
        )

    def _on_lite_pip_failed(self, err):
        self._lite_stop_spin()
        self._hide_install_progress_ui()
        self.update_btn.setEnabled(True)
        self.install_status.setText("后端安装失败：%s" % err)
        self.install_status.setVisible(True)
        QMessageBox.warning(
            self.window(), "后端更新失败",
            "%s\n\n可改用官方方式：打开奇想盒 → 设置 →「手动更新后端」，"
            "选择已下载的 whl 文件。" % err,
        )

    def _on_lite_dl_failed(self, err):
        self._hide_install_progress_ui()
        self.update_btn.setEnabled(True)
        self.install_status.setText("下载失败：%s" % err)
        self.install_status.setVisible(True)

    def _lite_cancel_download(self):
        w = getattr(self, "_lite_dl_worker", None)
        if w and w.isRunning():
            w.cancel()
        pw = getattr(self, "_lite_whl_prefetch_worker", None)
        if pw and pw.isRunning():
            pw.cancel()
        fe = getattr(self, "_lite_fe_worker", None)
        if fe and fe.isRunning():
            fe.cancel()
        self._hide_install_progress_ui()
        self.update_btn.setEnabled(True)

    # ---- 一条龙进度反馈：走马灯 + 每秒递减的倒计时（心跳） ----
    # 倒计时是"有没有卡住"的最直观信号：数字每秒都在动=活着，
    # 数字停住不动=UI 线程被阻塞/子进程卡死（用户原话：只要倒计时不动了我就知道是卡了）。
    def _lite_start_spin(self, base_text, timeout=None):
        """timeout=None（默认、绝大多数场景）：时长不可预测，只显示递增的「已等 Ns」心跳。

        不编造"剩余时间"——安装包/pip 每次耗时都可能差好几倍，拿单次测量当通用预算
        既没有意义，到点强杀还会把 --force-reinstall 的安装打断成半成品。
        只有确实存在已知上界的操作才传 timeout，那时才显示倒计时。
        """
        self._lite_stop_spin()
        self._lite_spin_base = base_text
        self._lite_spin_detail = ""   # 子进程实时输出的一行（如 Successfully uninstalled …）
        self._lite_spin_pct = -1      # 真实百分比（-1=还没拿到，此时秒数仍当心跳）
        self._lite_spin_start = time.time()
        self._lite_spin_deadline = (self._lite_spin_start + timeout) if timeout else None
        self.install_progress.setRange(0, 0)   # 不确定进度走马灯
        self.install_progress.setVisible(True)
        self.install_status.setVisible(True)
        self._lite_spin_timer = QTimer(self)
        self._lite_spin_timer.timeout.connect(self._lite_spin_tick)
        self._lite_spin_timer.start(1000)
        self._lite_spin_tick()   # 立刻显示一次，不用等第一秒

    def _lite_spin_tick(self):
        now = time.time()
        el = int(now - getattr(self, "_lite_spin_start", now))
        detail = getattr(self, "_lite_spin_detail", "")
        dl = getattr(self, "_lite_spin_deadline", None)
        pct = getattr(self, "_lite_spin_pct", -1)
        # 拿到真进度就显示百分比（不再当秒表）；拿不到的阶段（如 pip 收集依赖）
        # 仍用递增秒数当心跳，好让人看得出没卡死
        num = ("%d%%" % pct) if pct >= 0 else "已等 %ds" % el
        parts = ([detail] if detail else []) + [num]
        if dl is not None:
            remain = int(dl - now)
            parts.append("倒计时 %02d:%02d" % (remain // 60, remain % 60)
                         if remain > 0 else "已超时（仍在等待）")
        self.install_status.setText("%s【%s】"
                                    % (getattr(self, "_lite_spin_base", ""),
                                       " · ".join(parts)))

    def _lite_stop_spin(self):
        t = getattr(self, "_lite_spin_timer", None)
        if t is not None:
            try:
                t.stop()
            except Exception:
                pass
        self._lite_spin_timer = None

    def _lite_run_installer(self, setup_path):
        """一条龙第 2 步：静默装前端到当前安装目录（锁定，绝不装系统盘）。

        不再弹"运行安装程序""继续更新后端"两次确认——这些已在 _on_lite_update 的
        唯一确认弹窗里一并告知。本方法纯自动：关进程 → 静默安装 → 校验 → 装后端。
        """
        exe = self.app.get("exe", "")
        target_dir = os.path.dirname(exe)
        _sel = getattr(self, "_lite_selected", ("", "", "", "")) or ("", "", "", "")
        fe_tag = _sel[3] if len(_sel) > 3 else ""

        self.install_cancel_btn.setText("✕ 取消安装")
        self.install_cancel_btn.setVisible(True)
        try:
            self.install_cancel_btn.clicked.disconnect()
        except Exception:
            pass
        self.install_cancel_btn.clicked.connect(self._lite_cancel_install)
        self.update_btn.setEnabled(False)

        # 静默安装可能数十秒~数分钟：走马灯 + 每秒递减的倒计时做心跳
        self._lite_start_spin(
            "正在静默安装前端到 %s …（请勿关闭，可能弹出一次系统授权；"
            "秒数停住不动=卡住了）" % target_dir)

        self._lite_fe_worker = LiteInstallFrontendWorker(
            setup_path, target_dir, exe, fe_tag, _exe_file_version(exe), parent=self)
        self._lite_fe_worker.finished_ok.connect(self._lite_on_frontend_done)
        self._lite_fe_worker.failed.connect(self._lite_on_frontend_failed)
        self._lite_fe_worker.start()

    def _lite_on_frontend_done(self, code):
        self._lite_stop_spin()
        _sel = getattr(self, "_lite_selected", ("", "", "", "")) or ("", "", "", "")
        fe_tag = _sel[3] if len(_sel) > 3 else (_sel[0] if _sel else "")
        if code.startswith("wrong_location:"):
            loc = code[len("wrong_location:"):]
            self._hide_install_progress_ui()
            self.update_btn.setEnabled(True)
            self.install_status.setText("前端装错位置：%s" % loc)
            self.install_status.setVisible(True)
            QMessageBox.warning(
                self.window(), "前端安装位置异常",
                "前端安装器未使用指定目录，装到了：\n%s\n\n"
                "本启动器已强制用 /D=%s 指定安装位置，仍出现此情况说明该版本安装器"
                "不支持 /D 参数。\n请手动卸载/删除该位置的奇想盒后重试，或改用官方更新。"
                % (loc, os.path.dirname(self.app.get("exe", ""))))
            return
        if code == "unchanged":
            self._hide_install_progress_ui()
            self.update_btn.setEnabled(True)
            cur = _exe_file_version(self.app.get("exe", ""))
            self.install_status.setText("前端未更新成功（仍为 %s）" % cur)
            self.install_status.setVisible(True)
            QMessageBox.warning(
                self.window(), "前端更新失败",
                "安装完成后前端版本号仍为 %s，未变成目标版本。\n\n"
                "可能原因：安装器未成功覆盖文件，或被系统/杀软拦截。\n"
                "可手动运行安装包重试，或改用官方更新。" % cur)
            return
        # ok / tolerant：继续后端（若需要）
        if code.startswith("tolerant:"):
            newv = code[len("tolerant:"):]
            self.install_status.setText("前端已安装（实际版本 %s，与目标略有出入，已继续）" % newv)
            self.install_status.setVisible(True)
        self._lite_remark_after_install()   # 前端装完：「（当前前端）」标注立即跟上
        if getattr(self, "_lite_need_whl", False):
            # 第 3 步：自动装后端（whl 并行预下载的此时多半已就绪）
            self._continue_backend()
        else:
            self._hide_install_progress_ui()
            self.update_btn.setEnabled(True)
            self.install_status.setText("前端已更新完成（无需更新后端）")
            self.install_status.setVisible(True)
            QMessageBox.information(
                self.window(), "更新完成",
                "奇想盒前端已更新到 %s，重新打开即可生效。" % fe_tag)

    def _lite_on_frontend_failed(self, err):
        self._lite_stop_spin()
        self._hide_install_progress_ui()
        self.update_btn.setEnabled(True)
        self.install_status.setText("前端安装失败：%s" % err)
        self.install_status.setVisible(True)
        QMessageBox.warning(self.window(), "前端安装失败", err)

    def _lite_cancel_install(self):
        fe = getattr(self, "_lite_fe_worker", None)
        if fe and fe.isRunning():
            fe.cancel()

    def _lite_start_whl_prefetch(self, tag, whl_url):
        """一条龙优化：前端安装期间并行预下载后端 whl。"""
        cache = os.path.join(LAUNCHER_CACHE_DIR, "whimbox-update")
        fname = "whimbox-%s-py3-none-any.whl" % tag.lstrip("v")
        save = os.path.join(cache, fname)
        self._lite_whl_ready = ""
        self._lite_whl_prefetch_failed = ""
        self._lite_whl_connected = False
        if os.path.isfile(save) and os.path.getsize(save) > 0:
            self._lite_whl_ready = save
            return
        w = LiteDownloadWorker(whl_url, save, parent=self,
                               key=self.app.get("key", ""))
        w.finished_ok.connect(lambda p: setattr(self, "_lite_whl_ready", p))
        w.failed.connect(lambda e: setattr(self, "_lite_whl_prefetch_failed", e))
        self._lite_whl_prefetch_worker = w
        w.start()

    def _continue_backend(self):
        """一条龙第 3 步：装后端 whl（已并行预下载则直接装，否则等/报错）。"""
        whl = getattr(self, "_lite_whl_ready", "")
        if whl and os.path.isfile(whl):
            self._lite_install_backend(whl)
            return
        if getattr(self, "_lite_whl_prefetch_failed", ""):
            self._hide_install_progress_ui()
            self.update_btn.setEnabled(True)
            self.install_status.setText("后端包下载失败：%s" % self._lite_whl_prefetch_failed)
            self.install_status.setVisible(True)
            QMessageBox.warning(
                self.window(), "后端更新失败",
                "后端（whl）包下载失败：%s\n\n可改用官方方式手动更新后端。"
                % self._lite_whl_prefetch_failed)
            return
        # 预下载还在跑：提示等待，等其 finished_ok 自动再次进入本方法
        self._lite_start_spin(
            "前端已装好，正在等待后端包下载完毕后自动安装…（秒数停住不动=卡住了）")
        w = getattr(self, "_lite_whl_prefetch_worker", None)
        if w and w.isRunning() and not getattr(self, "_lite_whl_connected", False):
            w.finished_ok.connect(self._continue_backend)
            w.failed.connect(self._lite_on_prefetch_failed)
            self._lite_whl_connected = True

    def _lite_on_prefetch_failed(self, err):
        self._lite_whl_prefetch_failed = err
        self._lite_stop_spin()
        self._hide_install_progress_ui()
        self.update_btn.setEnabled(True)
        self.install_status.setText("后端包下载失败：%s" % err)
        self.install_status.setVisible(True)
        QMessageBox.warning(
            self.window(), "后端更新失败",
            "后端（whl）包下载失败：%s\n\n可改用官方方式手动更新后端。" % err)

    def _on_lite_version_changed(self, text):
        """下拉切换版本 → 更新说明与更新按钮目标都跟着切换。"""
        self._lite_show_changelog(text)
        self._lite_refresh_update_btn()

    def _lite_show_changelog(self, tag):
        if not hasattr(self, "changelog_text"):
            return
        body = (getattr(self, "_lite_version_map", {}) or {}).get(tag, "").strip()
        if not body:
            body = ("这是本机当前安装的版本，官方 release 列表里没有它的更新说明。"
                    if "（当前" in (tag or "") else "（该版本未提供更新说明）")
        self.changelog_text.setPlainText("【%s】\n%s" % (tag, body))

    def _lite_script_dir(self):
        """奇想盒脚本目录（App 设置里「打开脚本目录」指向的就是 <App目录>/scripts）。"""
        return os.path.join(os.path.dirname(self.app.get("exe", "") or ""), "scripts")


    def _on_lite_script_update(self):
        d = self._lite_script_dir()
        if not os.path.isdir(d):
            QMessageBox.warning(
                self.window(), "更新跑图路线",
                "找不到奇想盒脚本目录：\n%s\n\n请先手动打开一次奇想盒（它会自动创建）。" % d)
            return
        ans = QMessageBox.question(
            self.window(), "更新跑图路线",
            "将从 nikkigallery/WhimboxScripts 下载全部路线脚本到：\n%s\n\n"
            "同名文件会被覆盖。\n\n完成后最后一步要在奇想盒 → 设置 里点「刷新脚本」才能生效"
            "（那是 App 内的按钮，本启动器无法代劳）。\n\n继续吗？" % d,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        self.install_progress.setRange(0, 100)
        self.install_progress.setValue(0)
        self.install_progress.setVisible(True)
        self.install_status.setText("正在获取路线列表…")
        self.install_status.setVisible(True)
        self.install_cancel_btn.setText("✕ 取消")
        self.install_cancel_btn.setVisible(True)
        try:
            self.install_cancel_btn.clicked.disconnect()
        except Exception:
            pass
        self.install_cancel_btn.clicked.connect(self._lite_script_cancel)
        self.script_btn.setEnabled(False)

        self._lite_script_worker = LiteScriptUpdateWorker(d, parent=self)
        self._lite_script_worker.progress.connect(self._on_lite_script_progress)
        self._lite_script_worker.finished_ok.connect(self._on_lite_script_done)
        self._lite_script_worker.failed.connect(self._on_lite_script_failed)
        self._lite_script_worker.start()

    def _on_lite_script_progress(self, done, total):
        pct = int(done * 100 / total) if total else 0
        self.install_progress.setValue(pct)
        self.install_status.setText("下载路线脚本 %d/%d" % (done, total))

    def _on_lite_script_done(self, count, d):
        self._hide_install_progress_ui()
        self.script_btn.setEnabled(True)
        self.install_status.setText("路线脚本已更新：%d 个" % count)
        self.install_status.setVisible(True)
        QMessageBox.information(
            self.window(), "路线更新完成",
            "已写入 %d 个路线脚本到：\n%s\n\n最后一步：打开奇想盒 → 设置 →「刷新脚本」。\n\n"
            "（官方提示：朝夕心愿 / 星海拾光 / 家园日常 开头的脚本是一条龙必需项，务必保留）"
            % (count, d),
        )

    def _on_lite_script_failed(self, err):
        self._hide_install_progress_ui()
        self.script_btn.setEnabled(True)
        self.install_status.setText("路线更新失败：%s" % err)
        self.install_status.setVisible(True)

    def _lite_script_cancel(self):
        w = getattr(self, "_lite_script_worker", None)
        if w and w.isRunning():
            w.requestInterruption()
        self._hide_install_progress_ui()
        self.script_btn.setEnabled(True)

    def build_installed_body(self):
        # 按钮行
        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        self.start_btn = PushButton("▶  启动应用")
        self.start_btn.setFixedHeight(42)
        self.start_btn.setStyleSheet(
            "QPushButton { background-color:#2e7d32; color:white; border-radius:8px; "
            "font-weight:600; } QPushButton:hover { background-color:#1b5e20; }"
        )
        # 槽随运行态切换（见 _refresh_start_btn），这里不固定 connect
        btn_row.addWidget(self.start_btn, stretch=1)
        self.body_box.addLayout(btn_row)

        # 卸载已收进右上角齿轮菜单（_build_card_menu），卡身不再放重复按钮

        # 更新按钮：已安装卡片总是显示，根据真实完整版本列表判断"是否有可更新版本"
        self.update_btn = PushButton("检查更新中…")
        self.update_btn.setFixedHeight(38)
        self.update_btn.setCursor(Qt.PointingHandCursor)
        self.update_btn.clicked.connect(self.open_update_dialog)
        self.body_box.addWidget(self.update_btn)
        self.refresh_update_button()  # 用当前已知信息立即刷一次

        # 查看版本（只读下拉）
        ver_row = QHBoxLayout()
        ver_row.setSpacing(10)
        ver_row.addWidget(CaptionLabel("查看版本"))
        self.ver_combo = ComboBox()
        self.ver_combo.setMinimumWidth(200)
        self.ver_combo.setPlaceholderText("选择版本查看说明...")
        self.populate_versions()
        ver_row.addWidget(self.ver_combo)

        self.refresh_btn = PushButton("↻ 刷新")
        self.refresh_btn.setFixedHeight(32)
        self.refresh_btn.setFixedWidth(78)
        self.refresh_btn.setToolTip("重新从网络拉取最新版本列表与更新说明")
        self.refresh_btn.clicked.connect(self.manual_refresh)
        ver_row.addWidget(self.refresh_btn)
        ver_row.addStretch(1)
        self.body_box.addLayout(ver_row)

        # 版本说明（changelog，只读）
        self.body_box.addWidget(CaptionLabel("版本说明"))
        self.changelog_text = QTextEdit()
        self.changelog_text.setReadOnly(True)
        # 自适应高度：内容少时 ≥120px 紧凑显示；内容多时按 commit 行数自动撑开。
        # 单列竖排布局下卡片可自由变高，不再设 maxHeight 截断（之前 360px 对长 commit 列表仍不够）。
        # QTextEdit 默认 sizeHint 基于 viewport，不会随 document 增长——需要监听 contentsChanged
        # 主动把 minHeight 调成「document 高度 + 边框 + 内边距」，才能让卡片随 changelog 自由撑高。
        self.changelog_text.setMinimumHeight(120)
        self.changelog_text.setPlaceholderText("选择目标版本后显示更新内容...")
        self.changelog_text.setStyleSheet(
            "QTextEdit { background-color: rgba(0,0,0,0.12); border-radius:6px; "
            "padding:6px; border:none; }"
        )
        self.changelog_text.document().contentsChanged.connect(self._adjust_changelog_height)
        self.body_box.addWidget(self.changelog_text)

        self.ver_combo.currentTextChanged.connect(self.on_version_changed)
        self.load_changelog()  # 初始状态也加载一次

    def build_uninstalled_body(self):
        # 未安装：「安装」按钮 + 「🔄 刷新检测」小按钮（让用户跑完外部初始化后能主动 trigger rebuild）
        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        self.install_btn = PushButton("安装")
        self.install_btn.setFixedHeight(42)
        self.install_btn.setStyleSheet(
            "QPushButton { background-color:#1976d2; color:white; border-radius:8px; "
            "font-weight:600; } QPushButton:hover { background-color:#1565c0; }"
        )
        self.install_btn.clicked.connect(self.install_app)
        btn_row.addWidget(self.install_btn, stretch=1)

        self.rescan_btn = PushButton("🔄 刷新检测")
        self.rescan_btn.setFixedHeight(42)
        self.rescan_btn.setFixedWidth(120)
        self.rescan_btn.setStyleSheet(
            "QPushButton { background-color:#37474f; color:white; border-radius:8px; "
            "font-weight:600; } QPushButton:hover { background-color:#455a64; }"
        )
        self.rescan_btn.setToolTip("如果你已经在外部装好了，点这里重新检测本机状态")
        self.rescan_btn.clicked.connect(self.rebuild_body)
        btn_row.addWidget(self.rescan_btn)
        self.body_box.addLayout(btn_row)

        # 游戏本体扫描提示（显卡驱动式：检测到游戏 → 引导装助手）。常驻显示直到装好。
        if getattr(self, "game_found_path", ""):
            sig = GAME_SIGNATURES.get(self.app.get("key", ""), {})
            gname = sig.get("display") or self.app.get("display", "游戏")
            found_hint = CaptionLabel(
                f"🎮 检测到本机已安装《{gname}》游戏本体：\n{self.game_found_path}\n"
                f"点「安装」装上本助手后，即可自动化日常任务。"
            )
            found_hint.setWordWrap(True)
            found_hint.setStyleSheet(
                "color:#64b5f6; background-color:rgba(25,118,210,0.10); "
                "border-radius:6px; padding:8px;"
            )
            self.body_box.addWidget(found_hint)

        hint = CaptionLabel(
            "点击「安装」即可装助手：优先下载完整安装包（解压即可直开本体）；"
            "若官方只提供 host 包，则解压后需再点一次「启动 host 初始化」。\n"
            "没检测到游戏本体不影响安装——助手装好后靠窗口自动找到游戏，装在哪都行。"
        )
        hint.setWordWrap(True)
        self.body_box.addWidget(hint)

    def set_game_found(self, exe_path):
        """游戏本体扫描命中后由主窗口回调。已装态忽略；未装态记录并重绘显示提示条。"""
        if not exe_path:
            return
        if getattr(self, "_installed", False) or getattr(self, "_host_ready", False):
            return  # 已装好助手，不需要引导
        self.game_found_path = exe_path
        self.rebuild_body()

    def build_half_installed_body(self):
        """半装状态：host.exe 已就位但 working/main.py 尚未生成。

        主动作改为「装完整版」——让聚合启动器自己下载完整 NSIS 整包并 7z 解好，
        解压后 working/main.py 就位，「启动应用」即可直开本体，彻底跳过 PyAppify host。
        仅在整包下载失败时才用「启动 host 初始化（兜底）」让 host 自己拉一次运行时。
        """
        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        full_btn = PushButton("▶  装完整版（推荐）")
        full_btn.setFixedHeight(42)
        full_btn.setStyleSheet(
            "QPushButton { background-color:#2e7d32; color:white; border-radius:8px; "
            "font-weight:600; } QPushButton:hover { background-color:#1b5e20; }"
        )
        full_btn.setToolTip(
            "聚合启动器自己下载完整 NSIS 整包（~440MB，走镜像/反代）并 7z 解好，\n"
            "解压后 working/main.py 就位，之后「启动应用」直接开本体，永不弹 PyAppify host 小窗。"
        )
        full_btn.clicked.connect(self.install_app)
        btn_row.addWidget(full_btn, stretch=2)

        host_btn = PushButton("启动 host 初始化（兜底）")
        host_btn.setFixedHeight(42)
        host_btn.setStyleSheet(
            "QPushButton { background-color:#e65100; color:white; border-radius:8px; "
            "font-weight:600; } QPushButton:hover { background-color:#ef6c00; }"
        )
        host_btn.setToolTip(
            "仅当「装完整版」因网络/镜像失败时才用：启动 host.exe 让 PyAppify\n"
            "自己拉运行时（约几百 MB、需联网数分钟），结束后回这里点「🔄 刷新」。"
        )
        host_btn.clicked.connect(self.open_manager)  # 复用原版启动器入口（它会 runas 启动 host.exe）
        btn_row.addWidget(host_btn, stretch=2)

        self.rescan_btn = PushButton("🔄 刷新")
        self.rescan_btn.setFixedHeight(42)
        self.rescan_btn.setFixedWidth(120)
        self.rescan_btn.setStyleSheet(
            "QPushButton { background-color:#37474f; color:white; border-radius:8px; "
            "font-weight:600; } QPushButton:hover { background-color:#455a64; }"
        )
        self.rescan_btn.setToolTip("如果你已经在外部完成了 host 初始化，点这里重新检测")
        self.rescan_btn.clicked.connect(self.rebuild_body)
        btn_row.addWidget(self.rescan_btn)
        self.body_box.addLayout(btn_row)

        hint = CaptionLabel(
            "已存在 host 引导包，但完整运行时（Python venv、working/、cache）尚未初始化。\n\n"
            "推荐点上方「▶ 装完整版（推荐）」让聚合启动器直接下完整安装包并解好，\n"
            "之后「启动应用」即可直开助手主窗口，彻底跳过 PyAppify host 小窗。\n"
            "（若整包下载失败，再用「启动 host 初始化（兜底）」让 host 自己拉一次。）"
        )
        hint.setWordWrap(True)
        self.body_box.addWidget(hint)

    # ===== 只读数据 =====
    def manual_refresh(self):
        """手动重新拉取版本列表与说明（只读，不写任何 app 目录）。"""
        self.data = load_app_json(self.app["app_json"])
        self.profile = get_current_profile(self.data)
        self.populate_versions()  # 重新填缓存版本 + 后台拉取完整 github 版本
        self.load_changelog()

    def _adjust_changelog_height(self):
        """按 document 实际高度调整 changelog_text 的 minHeight，让卡片随 commit 列表自动撑开。

        QTextEdit 默认 sizeHint 基于 viewport，不会随 document 增长——必须手动把
        minHeight 设成「document 高度 + 边框 + 内边距」。监听 contentsChanged 后，
        setPlainText/setHtml 一变文档就触发，连带父卡片布局也跟着撑高。
        """
        if not hasattr(self, "changelog_text"):
            return
        doc_h = int(self.changelog_text.document().size().height())
        # frameWidth()*2（上下边框）+ 文档上下内边距 + 4px 微调余量
        extra = self.changelog_text.frameWidth() * 2 + 6
        self.changelog_text.setMinimumHeight(max(120, doc_h + extra))

    def refresh_data(self):
        # lite 模式：无 app_json 可读，只维护「安装态 + 运行态」
        if self.app.get("lite") or self.app.get("generic"):
            exe = self.app.get("exe", "") or ""
            now_installed = bool(exe) and os.path.isfile(exe)
            if now_installed != self._installed:
                self.rebuild_body()
                return
            if not self._installed:
                return
            self.refresh_badge()
            return

        data = load_app_json(self.app["app_json"])
        now_installed = bool(data)
        if now_installed != self._installed:
            # 用户装好/卸载后刷新整张卡片动态区
            self.rebuild_body()
            return
        if not self._installed:
            return
        self.data = data
        self.profile = get_current_profile(self.data)
        # 仅在空白时才覆盖小灰字，避免抢走"已发起启动"过渡提示
        if not self.status_label.text():
            self.status_label.setText(self.get_status_text())
        self.refresh_badge()
        self.update_progress_ui()
        new_ver = self.data.get("current_version", "") or "未知"
        if self.ver_tag.text() != new_ver:
            self.ver_tag.setText(new_ver)
            self.populate_versions()
            self.load_changelog()
            self.refresh_update_button()

    def snapshot(self):
        """返回本卡片的只读状态快照，给总览页（OverviewCard）用。

        总览页不自己起线程拉版本、也不重复跑 tasklist 检测进程，一律读这里，
        保证总览页与游戏详情页状态永远一致，且不额外增加网络请求/进程扫描开销。
        """
        if getattr(self, "_lite", False):
            # lite 卡：_on_lite_check_done 已把结论存进 _lite_has_update
            has_update = bool(getattr(self, "_lite_has_update", False))
        else:
            # ok-script 卡：badge 文案承载「可更新」语义（update_btn.isVisible()
            # 在 QStackedWidget 隐藏页上恒 False，不能用于跨页判断）
            has_update = self.badge.text().startswith("可更新")
        return {
            "reserved": bool(self.app.get("reserved", False)),
            "installed": bool(getattr(self, "_installed", False)),
            "host_ready": bool(getattr(self, "_host_ready", False)),
            "version": self.ver_tag.text() or "未知",
            "running": bool(self.run_tag.isVisible()),
            "badge": self.badge.text(),
            "status": self.status_label.text(),
            "has_update": has_update,
            "game_found": getattr(self, "game_found_path", ""),
        }

    def _pyapp_key(self):
        """取 PyAppify 内部名，带短 TTL 缓存。

        _pyapp_title_key() 内部会走 load_app_json() 读磁盘；原先每 5 秒每张卡都要
        调它一次，属于白白多出来的磁盘 IO。这里缓存 60 秒 —— app.json 的 name
        字段几乎不会变（回退到 exe 基名的场景更不会变）。
        """
        try:
            cached = getattr(self, "_pyapp_key_val", "") or ""
            if cached and (time.time() - getattr(self, "_pyapp_key_ts", 0.0)) < PROC_KEY_TTL:
                return cached
            key = _pyapp_title_key(self.app) or ""
            self._pyapp_key_val = key
            self._pyapp_key_ts = time.time()
            return key
        except Exception:
            return getattr(self, "_pyapp_key_val", "") or ""

    def _on_proc_updated(self, _snapshot=None):
        """扫描线程产出结果后立刻刷新，使运行态不必等到下一个心跳才更新。"""
        try:
            self.refresh_data()
        except Exception:
            pass

    # ================= 社区反馈（GitHub issue） =================
    def _build_community_section(self, root):
        """构建「社区反馈」区块（常驻，不随 rebuild_body 重建）。

        【为什么用 GitHub 而不是自建评价系统】
        这 6 个助手全是 GitHub 开源项目，真实的用户讨论与问题反馈本来就都在各自的
        issue 区里。自建一套"评分+评论"只会是数据孤岛 —— 开发者不会来这个小工具里
        看评价，用户写的问题永远躺在本机数据库里没人修。直接用 issue 则直达开发者。

        区块内容：
          · 健康度行：star 数 / 近 30 天提交数（复用总览页已有的 GitHubStatsWorker 缓存）
                      / 未解决 issue 数（CommunityWorker）
          · 最近几条真实 issue，点击直达
          · 「反馈问题」一键提单，自动预填环境信息
        """
        self._community_key = self.app.get("key", "") or ""
        self._community_repo = _GITHUB_REPOS.get(self._community_key, "")
        self._community_worker = None
        self._community_loaded = False
        if not self._community_repo:
            # 没有登记仓库的助手（如纯本地工具）不显示这一块
            return

        box = QVBoxLayout()
        box.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(CaptionLabel("评分与反馈"))
        head.addStretch(1)
        self.community_link_btn = PushButton("在 GitHub 打开")
        self.community_link_btn.setFixedHeight(28)
        self.community_link_btn.setCursor(Qt.PointingHandCursor)
        self.community_link_btn.clicked.connect(
            lambda: self._open_url("https://github.com/%s" % self._community_repo))
        head.addWidget(self.community_link_btn)
        box.addLayout(head)

        # ===== 评分块：左边大分数，右边横向指标条 =====
        # 视觉结构对齐 TapTap / WeGame 的评分区（大分数在左、条形明细在右）。
        # 【但右侧绝不是"评价分布"】—— 那两个平台的分布来自 32 条 / 1.7 万条真实
        # 用户评分；这里一条用户评分都没有。所以右侧放的是**真实可得的客观指标**
        # （提交频率 / star / 待解决问题）。照抄视觉结构可以，伪造分布数据不行。
        score_row = QHBoxLayout()
        score_row.setSpacing(20)

        left = QVBoxLayout()
        left.setSpacing(3)
        self.rating_score = QLabel("—")
        self.rating_score.setAlignment(Qt.AlignCenter)
        self.rating_score.setStyleSheet(
            "font-size:34px; font-weight:600; color:#FFB74D; background:transparent;")
        left.addWidget(self.rating_score)

        self.rating_stars = StarRating()
        self.rating_stars.valueChanged.connect(self._on_rating_changed)
        left.addWidget(self.rating_stars, 0, Qt.AlignHCenter)

        self.rating_text = CaptionLabel("")
        self.rating_text.setAlignment(Qt.AlignCenter)
        self.rating_text.setWordWrap(True)
        left.addWidget(self.rating_text)
        left.addStretch(1)

        left_wrap = QWidget()
        left_wrap.setLayout(left)
        left_wrap.setFixedWidth(158)
        score_row.addWidget(left_wrap)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(7)
        self._metric_bars = {}
        self._metric_vals = {}
        for i, (mk, mlabel) in enumerate((
                ("commits", "近 30 天提交"),
                ("stars", "社区星标"),
                ("issues", "待解决问题"))):
            lab = CaptionLabel(mlabel)
            lab.setFixedWidth(80)
            grid.addWidget(lab, i, 0)
            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setValue(0)
            bar.setFixedHeight(8)
            bar.setTextVisible(False)
            bar.setStyleSheet(_bar_qss("#378ADD"))
            grid.addWidget(bar, i, 1)
            val = CaptionLabel("—")
            val.setFixedWidth(56)
            grid.addWidget(val, i, 2)
            self._metric_bars[mk] = bar
            self._metric_vals[mk] = val
        grid.setColumnStretch(1, 1)
        score_row.addLayout(grid, 1)

        box.addLayout(score_row)

        self.community_stats = CaptionLabel("")
        self.community_stats.setWordWrap(True)
        box.addWidget(self.community_stats)

        self.community_list = QVBoxLayout()
        self.community_list.setSpacing(4)
        box.addLayout(self.community_list)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.feedback_btn = PushButton("反馈问题")
        self.feedback_btn.setFixedHeight(32)
        self.feedback_btn.setCursor(Qt.PointingHandCursor)
        self.feedback_btn.setToolTip(
            "在 GitHub 上提交问题，会自动带上版本与系统信息")
        self.feedback_btn.clicked.connect(self._on_feedback_clicked)
        row.addWidget(self.feedback_btn)

        self.issues_btn = PushButton("查看全部问题")
        self.issues_btn.setFixedHeight(32)
        self.issues_btn.setCursor(Qt.PointingHandCursor)
        self.issues_btn.clicked.connect(
            lambda: self._open_url(
                "https://github.com/%s/issues" % self._community_repo))
        row.addWidget(self.issues_btn)
        row.addStretch(1)
        box.addLayout(row)

        root.addLayout(box)
        # 先按缓存画一次（秒开），真正拉取留到首次显示时，省 GitHub API 配额
        self._render_community()

    def showEvent(self, event):
        """首次显示本页时才去拉社区数据。

        未认证的 GitHub API 限速 60 次/小时，而这里只有 6 个助手 —— 但没必要在
        启动时一次性全拉，用户真正点进哪一个再拉哪一个就够了。
        """
        super().showEvent(event)
        if getattr(self, "_community_loaded", True):
            return
        self._community_loaded = True
        QTimer.singleShot(300, self.refresh_community)

    def _open_url(self, url):
        try:
            QDesktopServices.openUrl(QUrl(url))
        except Exception:
            pass

    def refresh_community(self, force=False):
        """先渲染缓存（秒开），缓存过期时再后台拉新。"""
        repo = getattr(self, "_community_repo", "")
        if not repo:
            return
        self._render_community()
        try:
            cache = _load_json(_github_community_path())
            entry = (cache.get("repos") or {}).get(self._community_key) or {}
            fresh = (time.time() - float(entry.get("fetched_at") or 0)) < _COMMUNITY_TTL_SEC
        except Exception:
            fresh = False
        if fresh and not force:
            return
        w = getattr(self, "_community_worker", None)
        if w is not None and w.isRunning():
            return
        try:
            w = CommunityWorker(self._community_key, repo, parent=self)
            w.done.connect(self._on_community_done)
            self._community_worker = w
            w.start()
        except Exception:
            pass

    def _on_community_done(self, key, _data):
        if key != getattr(self, "_community_key", ""):
            return
        self._render_community()

    def _render_community(self):
        """把缓存里的社区数据画出来。任何异常都不该影响主功能。"""
        try:
            if not hasattr(self, "community_stats"):
                return
            key = self._community_key
            stats = (_load_json(_github_stats_path()).get("repos") or {}).get(key) or {}
            comm = (_load_json(_github_community_path()).get("repos") or {}).get(key) or {}

            # 客观指标已改到右侧条形区展示，这行只在完全没有数据时给提示，
            # 避免与条形区重复显示同样三个数字
            has_any = (stats.get("stars") is not None
                       or stats.get("commits30d") is not None
                       or comm.get("open_issues") is not None)
            self.community_stats.setVisible(not has_any)
            if not has_any:
                self.community_stats.setText(
                    "尚未获取到社区数据（可点右上角按钮直接打开仓库）")

            # 星级：优先用用户自己打的分，否则用客观推算值
            my = 0
            try:
                my = int((_load_json(_my_ratings_path()) or {}).get(key) or 0)
            except Exception:
                my = 0
            score, why = compute_health_score(stats, comm)
            if hasattr(self, "rating_stars"):
                # set_value 不发射信号，故这里不会递归触发 _on_rating_changed
                self.rating_stars.set_value(my or int(round(score or 0)))
            if hasattr(self, "rating_score"):
                # 大分数必须与星星、来源文案三者一致：
                # 用户打过分的显示他的分，否则显示推算分。不能出现「五颗星 + 我的评分 5 分
                # 但大数字写 3.8」这种自相矛盾的组合。
                if my:
                    self.rating_score.setText("%.1f" % my)
                elif score is not None:
                    self.rating_score.setText("%.1f" % score)
                else:
                    self.rating_score.setText("—")
            if hasattr(self, "rating_text"):
                if my:
                    self.rating_text.setText("我的评分 %d 分" % my)
                    self.rating_text.setToolTip(
                        "你打的分。客观推算为 %s 分（%s）" % (score, why)
                        if score is not None else "你打的分")
                elif score is not None:
                    self.rating_text.setText("按活跃度推算")
                    self.rating_text.setToolTip(
                        "%s\n\n点星星可打你自己的分，打分后以你的为准" % why)
                else:
                    self.rating_text.setText("点星星可打分")
                    self.rating_text.setToolTip("数据不足，暂时推不出分数")

            # 右侧指标条：全部是真实客观数据，**不是用户评分分布**
            if hasattr(self, "_metric_bars"):
                try:
                    self._update_metrics(stats, comm)
                except Exception:
                    pass

            # 重建 issue 列表
            _clear_layout(self.community_list)
            issues = comm.get("issues") or []
            if not issues:
                tip = "暂无未解决的问题" if comm else "正在获取…"
                self.community_list.addWidget(CaptionLabel(tip))
                return
            for it in issues:
                if not isinstance(it, dict):
                    continue
                num = int(it.get("number") or 0)
                title = (it.get("title") or "").strip() or "(无标题)"
                line = "#%d  %s" % (num, title)
                if len(line) > 52:
                    line = line[:51] + "…"
                tail = []
                cmt = int(it.get("comments") or 0)
                if cmt:
                    tail.append("%d 评论" % cmt)
                rel = _rel_time(it.get("created_at") or it.get("updated_at"))
                if rel:
                    tail.append(rel)
                if tail:
                    line += "      " + " · ".join(tail)

                btn = QPushButton(line)
                btn.setFixedHeight(28)
                btn.setCursor(Qt.PointingHandCursor)
                btn.setToolTip(title)
                btn.setStyleSheet(
                    "QPushButton { text-align:left; padding:2px 10px; border:none;"
                    " background:rgba(255,255,255,0.05); border-radius:6px;"
                    " color:rgba(255,255,255,0.86); font-size:12px; }"
                    "QPushButton:hover { background:rgba(255,255,255,0.12); }"
                )
                url = "https://github.com/%s/issues/%d" % (self._community_repo, num)
                btn.clicked.connect(lambda _=False, u=url: self._open_url(u))
                self.community_list.addWidget(btn)
        except Exception:
            pass

    def _update_metrics(self, stats, comm):
        """更新右侧三个指标条。

        归一化口径（各自独立，因为量纲不同）：
          · 提交数：以 100 次/月为满格
          · star  ：以 5000 为满格
          · 未解决：以 30 为满格，且**反向配色**——待处理越少越绿，越多越红，
                    否则"条越长越好"的直觉会把这个指标看反
        """
        def _set(mk, text, pct, color):
            bar = self._metric_bars.get(mk)
            if bar is not None:
                bar.setValue(max(0, min(100, int(pct))))
                bar.setStyleSheet(_bar_qss(color))
            lab = self._metric_vals.get(mk)
            if lab is not None:
                lab.setText(text)

        try:
            commits = stats.get("commits30d")
            if commits is None:
                _set("commits", "—", 0, "#546E7A")
            else:
                c = int(commits)
                _set("commits", "%d" % c, min(100.0, float(c)), "#378ADD")
        except Exception:
            _set("commits", "—", 0, "#546E7A")

        try:
            stars_n = stats.get("stars")
            if stars_n is None:
                _set("stars", "—", 0, "#546E7A")
            else:
                s = int(stars_n)
                _set("stars", _fmt_count(s),
                     min(100.0, s * 100.0 / 5000.0), "#EF9F27")
        except Exception:
            _set("stars", "—", 0, "#546E7A")

        try:
            opened = comm.get("open_issues")
            if opened is None:
                _set("issues", "—", 0, "#546E7A")
            else:
                o = int(opened)
                # truncated：这一页已满 100 条，真实数量可能更多，标 +
                mark = ("%d+" % o) if comm.get("truncated") else ("%d" % o)
                oc = "#639922" if o <= 3 else ("#EF9F27" if o <= 20 else "#E24B4A")
                _set("issues", mark, min(100.0, o * 100.0 / 30.0), oc)
        except Exception:
            _set("issues", "—", 0, "#546E7A")

    def _on_rating_changed(self, v):
        """用户点星星打的分，存本地并覆盖推算值。

        存的是用户数据（不是缓存），所以写在独立文件里，清缓存不会被带走。
        """
        try:
            data = _load_json(_my_ratings_path()) or {}
            data[self._community_key] = int(v)
            _save_json(_my_ratings_path(), data)
        except Exception:
            pass
        self._render_community()

    def _build_issue_body(self):
        """拼一键反馈的正文模板。

        重点是**把用户懒得填的环境信息自动填好** —— 报 bug 的真正门槛从来不是
        "愿不愿意说"，而是"要填一堆版本号、系统、日志路径太麻烦"。
        """
        lines = [
            "### 问题描述",
            "<!-- 请描述：什么时候出现、做了什么操作、看到什么现象 -->",
            "",
            "",
            "### 环境信息（已自动填写）",
            "- 助手版本：%s" % (self.data.get("current_version") or "未知"),
            "- 启动器版本：%s" % APP_VERSION,
            "- 系统：%s" % _windows_desc(),
        ]
        try:
            working = self.app.get("working", "") or ""
            if working:
                lines.append("- 工作目录：%s" % working)
        except Exception:
            pass
        lines.append("")
        lines.append("<!-- 由游戏助手启动器自动生成 -->")
        return "\n".join(lines)

    def _on_feedback_clicked(self):
        """打开 GitHub 新建 issue 页并预填模板。"""
        repo = getattr(self, "_community_repo", "")
        if not repo:
            return
        try:
            query = urllib.parse.urlencode({
                "title": "[反馈] ",
                "body": self._build_issue_body(),
            })
            self._open_url("https://github.com/%s/issues/new?%s" % (repo, query))
        except Exception:
            self._open_url("https://github.com/%s/issues/new" % repo)

    def _is_process_running(self, force=False):
        """判定本 app 对应的原启动器是否真实在跑（兜底 app.json.running 不可靠）。

        判定**语义与旧实现完全一致**，只是把查询方式从「spawn tasklist 子进程」
        换成「Win32 API + 全局 TTL 缓存」：
          ① 进程表里存在 '<key>.exe' 镜像名 → 命中（覆盖 Electron / 独立 exe 的
             lite、generic 卡，如 whimbox）
          ② PyAppify 形态下真实进程名是内嵌的 pythonw.exe（进程表里见不到
             ok-nte.exe），此时**唯一可靠线索是窗口标题**（异环标题含 "ok-nte"、
             鸣潮含 "ok-ww" 等）

        【为什么改】旧实现在此处同步跑两次 tasklist，其中 /V 模式要向每个窗口
        SendMessage(WM_GETTEXT) 取标题，而该调用对无响应/繁忙窗口**不会超时返回**
        —— 这正是界面「周期性粘滞、数秒后自行恢复」的根因（旧注释自认
        「200 进程会阻塞 2~5 秒」）。现在默认路径只读一个 TTL 缓存，主线程零阻塞。
        全部使用 W 后缀 API 获取 Unicode 字符串，顺带消除了 GBK 解码环节。

        :param force: True 时跳过缓存强制立即重扫一次（约 10~30ms，单窗口 200ms
                      硬上限保护）。用于「决定是否放行更新 / 卸载」这类**宁可慢一点
                      也绝不能判错**的决策点；常规轮询一律走缓存（force=False）。
        """
        try:
            key = self._pyapp_key()
            if not key:
                return False
            if force:
                # 决策点：必须拿到此刻的真实状态，不能拿过期缓存误判
                return bool(proc_scanner().prime(key))
            hit, val = proc_scanner().get(key)
            if hit:
                return bool(val)
            # 尚未登记或缓存已过期（如刚从最小化恢复）：同步快扫一次补齐。
            # 有 per-window 200ms 上限，最坏情况仍远小于原来的不定长挂起。
            return bool(proc_scanner().prime(key))
        except Exception:
            return False

    def refresh_badge(self):
        """根据更新/安装状态刷新徽章（仅承载「未安装 / 已安装 / 可更新」语义）。

        运行态由三个独立控件分工，互不重复：
          - 徽章：只显示「已安装 / 可更新 vX」（不写"运行中"）
          - run_tag（徽章右侧独立标签）：仅运行中时显示「● 运行中」绿字
          - 启动按钮：运行中时改写「强制关闭」红底（点它二次确认后杀进程）
        运行判定走 _is_process_running 兜底（app.json.running 不可靠）。
        """
        d = self.data
        # 严格以真实进程为准：app.json.running 字段是原启动器启动时写、关闭时没清，
        # 异环进程死透后 app.json 还留着 true，会让聚合启动器持续误判"运行中"。
        # 兜底机制是「tasklist 找不到时多等一次轮询」而非直接相信过期字段。
        running = self._is_process_running()
        # 按钮随运行态切换（启动应用 / 强制关闭）
        self._refresh_start_btn(running=running)
        # run_tag：仅运行中可见
        if hasattr(self, "run_tag"):
            self.run_tag.setVisible(bool(running))
        if running:
            self.badge.setText("已安装")
            self.badge.setStyleSheet(
                "background-color:rgba(45,125,50,0.25); color:#8dffb0; "
                "border-radius:9px; padding:3px 12px; font-size:12px; font-weight:600;"
            )
            return
        # lite 卡：没有 app.json 的版本列表，最新版本来自 GitHub release tag
        if getattr(self, "_lite", False):
            tag = (getattr(self, "_lite_remote", ("",)) or [""])[0]
            if getattr(self, "_lite_has_update", False) and tag:
                self.badge.setText("可更新 %s" % tag)
                self.badge.setStyleSheet(
                    "background-color:rgba(230,81,0,0.28); color:#ffb74d; "
                    "border-radius:9px; padding:3px 12px; font-size:12px; font-weight:600;"
                )
            else:
                self.badge.setText("已安装")
                self.badge.setStyleSheet(
                    "background-color:rgba(45,125,50,0.25); color:#8dffb0; "
                    "border-radius:9px; padding:3px 12px; font-size:12px; font-weight:600;"
                )
            return
        versions = d.get("available_versions", []) or []
        current = d.get("current_version", "")
        # 找「最新比 current 新的」版本（不是 available_versions[0]，
        # 那个是 app.json 写入顺序的任意一项，可能就是 current 本身或更老——
        # 比如 current=v3.6.6、available_versions[0]=v3.6.5，徽章就会误报「可更新 v3.6.5」
        # 把降级当成升级推给用户）。
        # _all_versions 是 _on_versions_fetched 按 ver_key 倒序排好的完整列表，
        # 迭代它遇到的第一个 > current 就是真正的最新可更新版本；
        # _all_versions 还没就绪时再用 available_versions 兜底（顺序无所谓，
        # 只要 > current 就算）。
        newer = None
        all_v = getattr(self, "_all_versions", None) or []
        if current:
            for v in all_v:
                vn = _normalize_tag(v)
                if vn and compare_version(vn, current) > 0:
                    newer = vn
                    break
            if newer is None:
                for v in versions:
                    vn = _normalize_tag(v)
                    if vn and compare_version(vn, current) > 0:
                        newer = vn
                        break
        if newer:
            self.badge.setText(f"可更新 {newer}")
            self.badge.setStyleSheet(
                "background-color:rgba(255,152,0,0.25); color:#ffb74d; "
                "border-radius:9px; padding:3px 12px; font-size:12px; font-weight:600;"
            )
            return
        self.badge.setText("已安装")
        self.badge.setStyleSheet(
            "background-color:rgba(45,125,50,0.25); color:#8dffb0; "
            "border-radius:9px; padding:3px 12px; font-size:12px; font-weight:600;"
        )

    def _refresh_start_btn(self, running: bool):
        """根据运行态切换「启动/关闭」按钮：未运行→「▶ 启动应用」（绿、启动）；
        运行中→「强制关闭」（红、终止进程）。槽随状态动态切换，避免误触发。

        与徽章同源（都基于 _is_process_running）。运行中时按钮可点，点一下直接
        taskkill 掉窗口标题含本 app key 的 pythonw 进程（见 _kill_app_by_title），
        比灰着不能点更实用；关掉后下次轮询自动回落到「▶ 启动应用」。
        """
        if not hasattr(self, "start_btn"):
            return
        # 先断开旧槽，避免状态切换后记重触发
        try:
            self.start_btn.clicked.disconnect()
        except Exception:
            pass
        if running:
            self.start_btn.setText("强制关闭")
            self.start_btn.setEnabled(True)
            self.start_btn.setStyleSheet(
                "QPushButton { background-color:#c62828; color:white; border-radius:8px; "
                "font-weight:600; } QPushButton:hover { background-color:#8e0000; }"
            )
            self.start_btn.clicked.connect(self._on_force_stop)
        else:
            self.start_btn.setText("▶  启动应用")
            self.start_btn.setEnabled(True)
            self.start_btn.setStyleSheet(
                "QPushButton { background-color:#2e7d32; color:white; border-radius:8px; "
                "font-weight:600; } QPushButton:hover { background-color:#1b5e20; }"
            )
            self.start_btn.clicked.connect(self.launch_app)

    def _on_force_stop(self):
        """运行中时「强制关闭」按钮回调：二次确认后终止进程并刷新。"""
        name = self.app.get("display", os.path.basename(
            self.app.get("exe", "")).lower().removesuffix(".exe"))
        ans = QMessageBox.question(
            self.window(), "强制关闭确认",
            f"确定要强制关闭「{name}」吗？\n\n"
            "该操作会直接终止进程，未保存的数据可能丢失，且无法撤销。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,  # 默认聚焦“否”，防误触
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        if self.app.get("lite") or self.app.get("generic"):
            # Electron 等普通 exe：按镜像名整棵进程树终止。
            # _kill_app_by_title 只匹配 pythonw.exe（PyAppify 形态），对 whimbox_app.exe 无效。
            exe_name = os.path.basename(self.app.get("exe", "")) or ""
            r = subprocess.run(
                ["taskkill", "/IM", exe_name, "/F", "/T"],
                capture_output=True, text=True,
                encoding="gbk", errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            ok = r.returncode == 0
            msg = ("已终止 %s" % exe_name) if ok else (
                "终止失败：%s" % ((r.stderr or r.stdout or "").strip() or "未知错误"))
        else:
            key = _pyapp_title_key(self.app)  # PyAppify 内部名，如 ok-ef / ok-nte
            ok, msg = _kill_app_by_title(key)
        QMessageBox.information(self.window(), "强制关闭", msg)
        # 立即刷新状态（不依赖下次 5 秒轮询）
        # 先让缓存失效：否则 _is_process_running 会读到 TTL 内的旧缓存，
        # 刚杀掉的进程仍可能显示为「运行中」，要等 3 秒才纠正。
        try:
            proc_scanner().invalidate()
        except Exception:
            pass
        self.refresh_data()

    def refresh_update_button(self):
        """根据下拉框选中的版本（或回退到最新比 current 新的）刷新按钮文案/颜色。

        行为：
          - 下拉选中 > current → "更新到 {X}" 橙色
          - 下拉选中 < current → "降级到 {X}" 蓝色
          - 下拉选中 == current（且后台有更新）→ "更新到 {最新newer}" 橙色
            —— 这样下拉在当前版本时也能立刻看到"有新版本可装"提示
          - 下拉选中 == current（且无更新）→ "已是最新" 灰色
          - 下拉无有效选择 + 后台有更新 → "更新到 {最新newer}" 橙色
          - 下拉无有效选择 + 已是最新 → "已是最新" 灰色
        """
        if not hasattr(self, "update_btn"):
            return
        cur = _normalize_tag(self.data.get("current_version", "")) if self.data else ""

        # 1) 预算"最新比 current 新的"——这是兜底目标
        latest_newer = None
        all_v = getattr(self, "_all_versions", None) or []
        if cur and all_v:
            for v in all_v:
                vn = _normalize_tag(v)
                if vn and compare_version(vn, cur) > 0:
                    latest_newer = vn
                    break

        target = None
        label_prefix = "更新到"

        # 2) 看下拉选中的（仅当 != current 时覆盖 latest_newer；选 current 时不覆盖，
        #    这样按钮会回落到 latest_newer，给出"有新版本可装"的提示）
        if hasattr(self, "ver_combo") and hasattr(self, "_version_map"):
            sel_text = self.ver_combo.currentText()
            sel_raw = self._version_map.get(sel_text)
            if sel_raw:
                sel_norm = _normalize_tag(sel_raw)
                if sel_norm and cur:
                    cmp = compare_version(sel_norm, cur)
                    if cmp > 0:
                        target = sel_norm
                        label_prefix = "更新到"
                    elif cmp < 0:
                        target = sel_norm
                        label_prefix = "降级到"
                    # cmp == 0: 不覆盖，target 保持 None → 走 latest_newer 兜底

        # 3) 兜底 latest_newer
        if not target and latest_newer:
            target = latest_newer
            label_prefix = "更新到"

        # 4) 再兜底到 app.json 缓存（_all_versions 还没拉到的过渡期）
        if not target and self.data:
            avail = self.data.get("available_versions", []) or []
            for v in avail:
                vn = _normalize_tag(v)
                if cur and vn and compare_version(vn, cur) > 0:
                    target = vn
                    label_prefix = "更新到"
                    break

        # 缓存 target，供 open_update_dialog 预选用
        self._current_target = target
        self._current_target_label = (
            f"{label_prefix} {target}" if target else None
        )

        if target:
            # 升降级按钮（升级橙色，降级蓝色以示"回退需谨慎"）
            self.update_btn.setText(f"{label_prefix} {target}")
            self.update_btn.setEnabled(True)
            if label_prefix == "降级到":
                self.update_btn.setStyleSheet(
                    "QPushButton { background-color:rgba(33,150,243,0.15); "
                    "color:#64b5f6; border:1px solid #2196f3; border-radius:8px; "
                    "font-weight:600; } "
                    "QPushButton:hover { background-color:rgba(33,150,243,0.28); }"
                )
            else:
                self.update_btn.setStyleSheet(
                    "QPushButton { background-color:rgba(255,152,0,0.15); "
                    "color:#ffb74d; border:1px solid #ff9800; border-radius:8px; "
                    "font-weight:600; } "
                    "QPushButton:hover { background-color:rgba(255,152,0,0.28); }"
                )
            tip = f"当前 {cur}，{label_prefix} {target}"
            # 特别说明：下拉在当前版本但按钮指向更新的情况
            if hasattr(self, "ver_combo") and hasattr(self, "_version_map"):
                sel_text = self.ver_combo.currentText()
                sel_raw = self._version_map.get(sel_text)
                if sel_raw and cur and _normalize_tag(sel_raw) == cur:
                    tip += "（下拉在当前版本，按钮指向最新可用更新）"
            tip += "（下载写入本启动器目录，下载后可一键应用到 working/）"
            self.update_btn.setToolTip(tip)
        else:
            self.update_btn.setText("已是最新")
            self.update_btn.setEnabled(True)  # 仍可点开看版本/说明
            self.update_btn.setStyleSheet(
                "QPushButton { background-color:rgba(255,255,255,0.05); "
                "color:#9a9a9a; border:1px solid #555; border-radius:8px; "
                "font-weight:500; } "
                "QPushButton:hover { background-color:rgba(255,255,255,0.10); "
                "color:#cccccc; }"
            )
            self.update_btn.setToolTip("当前已是最新版本")

    def get_status_text(self):
        """小灰字 status_label 的文案：仅承担"启动过渡"提示，运行态完全交给徽章。

        之前版本小灰字会显示"运行中/未运行"，跟徽章 1:1 复读（信息冗余）。
        现在空字符串：徽章负责总结态（运行中/已安装/未安装/可更新），
        小灰字仅在刚点启动瞬间显示"已发起启动（等待窗口出现）"，
        5 秒后由 launch_app 的 QTimer.singleShot 清空，回到空白。
        """
        return ""

    def _human_update_state(self, state):
        """把原启动器写的 update_state 翻成中文阶段名。"""
        s = (state or "").lower()
        if any(k in s for k in ("check", "detect", "检测")):
            return "检测更新"
        if any(k in s for k in ("download", "下载")):
            return "下载中"
        if any(k in s for k in ("extract", "unzip", "解压", "decompress")):
            return "解压中"
        if any(k in s for k in ("install", "安装")):
            return "安装中"
        if any(k in s for k in ("finish", "done", "完成")):
            return "即将完成"
        return state or "进行中"

    def update_progress_ui(self):
        """根据 app.json 的 update_state 显示更新进度（只读，不写任何文件）。"""
        d = self.data or {}
        state = (d.get("update_state") or "").strip()
        err = d.get("update_error")

        # 空闲：隐藏
        if not state or state.lower() == "idle":
            self.update_bar.setVisible(False)
            self.update_label.setVisible(False)
            return

        # 出错：红字提示，隐藏进度条
        if "error" in state.lower() or "fail" in state.lower() or err:
            self.update_bar.setVisible(False)
            self.update_label.setVisible(True)
            self.update_label.setStyleSheet("color:#ff6b6b; font-size:12px;")
            msg = str(err) if err else state
            self.update_label.setText(f"更新失败：{msg}")
            return

        # 进行中：显示滚动进度条 + 阶段文字（原启动器未提供精确百分比）
        target = d.get("update_target_version") or ""
        label = f"更新中：{self._human_update_state(state)}"
        if target:
            label += f" → {target}"
        self.update_bar.setVisible(True)
        self.update_label.setVisible(True)
        self.update_label.setStyleSheet("color:#ffb74d; font-size:12px;")
        self.update_label.setText(label)

    def on_version_changed(self):
        """下拉框选中版本变化：刷新版本说明 + 刷新更新/降级按钮。"""
        self.load_changelog()
        self.refresh_update_button()

    def _ensure_current_in_versions(self, versions):
        """确保 current 在 versions 列表里（app.json 可能漏写当前版本，导致下拉里看不到）。

        不强制置顶：按版本号（newest first）插入到正确位置，让 current 出现在它本该在的位置。
        用 ver_key 做存在性比较，避免 refs/tags/vX.Y.Z^{} 这种带 ref 前缀的形态被漏判。
        """
        cur = _normalize_tag(self.data.get("current_version", "")) if self.data else ""
        if not cur:
            return versions
        cur_key = ver_key(cur)
        # 已存在（按 ver_key 比较，含 v 前缀/ refs/tags/ 前缀 / ^{} 后缀的形态都能匹配）就不动
        if any(ver_key(_normalize_tag(v)) == cur_key for v in versions):
            return versions
        cur_n = _normalize_tag(cur)
        # current 不在列表里 → 按 ver_key 排序插入到正确位置（newest first）
        result = list(versions)
        inserted = False
        for i, v in enumerate(versions):
            if ver_key(_normalize_tag(v)) < cur_key:
                result.insert(i, cur_n)
                inserted = True
                break
        if not inserted:
            # current 比所有列出的版本都旧（或无可比）→ 追加到末尾
            result.append(cur_n)
        return result

    def populate_versions(self):
        self.ver_combo.blockSignals(True)
        self.ver_combo.clear()
        self._version_map.clear()
        current = _normalize_tag(self.data.get("current_version", ""))
        versions = self._ensure_current_in_versions(
            self.data.get("available_versions", []) or []
        )
        seen = set()
        for v in versions:
            v = _normalize_tag(v)
            if v in seen:
                continue
            seen.add(v)
            display = format_version_display(v, current)
            self._version_map[display] = v
            self.ver_combo.addItem(display)
        # 打开启动器时默认跳到最新版本，让用户一眼看到有没有更新
        if versions:
            self.ver_combo.setCurrentIndex(0)
        self.ver_combo.blockSignals(False)

        # 后台从各游戏本地 git 仓库读取「版本 + 更新说明」（与原启动器同源，
        # 数据完全一致；不再 spawn 原启动器 exe，避免弹出原启动器 GUI）。只读。
        exe = self.app.get("exe", "")
        if exe and os.path.isfile(exe):
            # 缓存优先（用户定稿「检查更新有点慢」）：GitVersionFetcher 每次成功
            # 都把结果写 logs/versions-<key>.json —— 先立即用它填版本列表/徽章，
            # 零网络等待；写入时间在 30 分钟内就不再发起 git fetch（限频），
            # 过期才走下面的后台刷新（异步，不阻塞界面）。
            _cache_file = _version_cache_path(self.app.get("key", ""))
            _cached, _age = _read_version_cache(_cache_file)
            if _cached:
                try:
                    self._on_versions_fetched(_cached)
                except Exception:
                    pass
                if _age is not None and _age < _update_check_ttl():
                    self._version_fetch_started = True
                    return
            if self._version_fetcher and self._version_fetcher.isRunning():
                self._version_fetcher.requestInterruption()
                self._version_fetcher.wait(1000)
            worker = GitVersionFetcher(exe, parent=self)
            worker.fetched.connect(self._on_versions_fetched)
            worker.failed.connect(self._on_version_fetch_failed)
            # 有界并发：槽位满时排队，避免 6 张卡同时拉 git 造成启动瞬间 IO 脉冲
            _git_start_bounded(worker)
            self._version_fetcher = worker
            self._version_fetch_started = True
            # 异步请求刚发出去时，先在 changelog 上提示一下"正在拉取"，避免用户看到缓存说明
            if hasattr(self, "changelog_text") and self.changelog_text.toPlainText().startswith("该版本"):
                self.changelog_text.setPlainText("正在从原启动器拉取版本说明…")
        else:
            # 无 exe（如未安装）时保留缓存列表，changelog 走兜底说明
            pass

    def _on_versions_fetched(self, items):
        """原启动器版本列表（含 update_note）拉取完成：刷新下拉框与说明缓存。"""
        if not items or not hasattr(self, "ver_combo"):
            return
        # items: 原启动器返回的 list of {version, previous_version, update_note}
        notes_list = [it for it in items
                      if isinstance(it, dict) and it.get("version")]
        if not notes_list:
            return
        # 必须按 ver_key 排序再交给 calculate_update_notes：它用 [min_idx:max_idx+1]
        # 索引切片来取 current → target 之间的所有版本，若列表未按版本号排序而是按
        # GitHub release 创建时间/任意顺序排（如 ok-ww 实测是 v3.6.5(0)/v3.6.4(1)/v3.5.32(2)/...
        # /v3.6.7-beta.2(11)/v3.6.6-beta.1(12)），中间会夹进十几二十个跟当前跨度无关的版本，
        # 渲染「v3.6.5 → v3.6.6-beta.1」的更新说明时会堆出 30+ 行乱码 commit。
        notes_list = sorted(
            notes_list,
            key=lambda it: ver_key(_normalize_tag(it.get("version", ""))),
            reverse=True,
        )
        self._version_notes_list = notes_list
        version_strings = [_normalize_tag(it["version"]) for it in notes_list]
        current = _normalize_tag(self.data.get("current_version", "")) if self.data else ""
        old_text = self.ver_combo.currentText()
        version_strings = self._ensure_current_in_versions(version_strings)
        # 倒序保留作为兜底（上面已对 notes_list 排过同序，下拉显示顺序与说明聚合索引一致）
        version_strings = sorted(version_strings, key=ver_key, reverse=True)

        self.ver_combo.blockSignals(True)
        self.ver_combo.clear()
        self._version_map.clear()
        seen = set()
        for v in version_strings:
            v = _normalize_tag(v)
            if v in seen:
                continue
            seen.add(v)
            display = format_version_display(v, current)
            self._version_map[display] = v
            self.ver_combo.addItem(display)

        # 尽量保留用户已选；若已选项不存在则默认跳到最新版
        idx = self.ver_combo.findText(old_text)
        self.ver_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.ver_combo.blockSignals(False)
        self._all_versions = version_strings  # 缓存完整列表，供更新对话框/按钮使用
        self.load_changelog()
        self.refresh_update_button()

    def _on_version_fetch_failed(self, error_msg):
        """PyAppify exe 拉版本列表失败：把真实错误显示出来（之前是静默吞掉），便于排查。

        仍然保留 app.json 缓存的版本列表 + 缓存的 update_note 作为兜底，不让界面塌掉。
        """
        # 只在 changelog 还没被用户看到真实数据时，才覆盖提示
        current_text = self.changelog_text.toPlainText() if hasattr(self, "changelog_text") else ""
        if current_text.startswith("正在从原启动器拉取版本说明"):
            self.changelog_text.setPlainText(
                "⚠ 原启动器拉取失败，已回退到 app.json 缓存说明：\n"
                f"  错误：{error_msg}\n\n"
            )
        # 把错误记到启动器日志（terminal / log file），方便事后排查
        try:
            print(f"[GitVersionFetcher] 失败: {error_msg}")
        except Exception:
            pass

    def _show_cached_note(self):
        """在线/原启动器拿不到说明时，回退 app.json 缓存的 update_note。"""
        notes = self.data.get("update_note", []) if self.data else []
        if notes:
            self.changelog_text.setPlainText(
                "在线说明获取失败，已回退到最新版缓存说明：\n\n" +
                "\n".join(f"• {n}" for n in notes)
            )
            return
        self.changelog_text.setPlainText("该版本暂不支持在线显示更新说明。")

    def load_changelog(self):
        """显示 current → 目标版本 的更新说明，数据与原启动器同源（PyAppify 版本列表）。"""
        version = self._version_map.get(self.ver_combo.currentText())
        current = _normalize_tag(self.data.get("current_version", "")) if self.data else ""

        if not version:
            self.changelog_text.clear()
            self.changelog_text.setPlaceholderText("选择目标版本后显示更新内容...")
            return

        notes_list = getattr(self, "_version_notes_list", None)
        if notes_list:
            notes = calculate_update_notes(notes_list, current, version)
            if notes:
                self.changelog_text.setPlainText("\n".join(f"• {n}" for n in notes))
                return
            # 拉到了版本列表但拼不出 notes → 大概率是字段名/嵌套结构和我们的假设不一致。
            # 把 PyAppify 真实返回的前 2 条 sample 出来给用户看，方便排查（不要静默兜底）。
            import json as _dj
            sample = _dj.dumps(notes_list[:2], ensure_ascii=False, indent=1)[:1200]
            self.changelog_text.setPlainText(
                "⚠ 原启动器返回了版本列表但未能解析 update_note。\n"
                "调试信息（PyAppify 真实返回的前 2 条原始结构），"
                "请把这段截图给开发者：\n\n" + sample
            )
            return

        # 兜底：版本列表未就绪或网络不通时，回退到 app.json 缓存的 update_note
        self._show_cached_note()

    # ===== 动作：启动（直接跑游戏助手本体，这是启动器的本职） =====
    def launch_app(self):
        app = self.app
        # 预约中的助手没有安装实体，启动一律拒绝（避免弹「找不到程序」这种误导报错）
        if app.get("reserved"):
            try:
                site = (app.get("website") or "").strip()
                if site:
                    QDesktopServices.openUrl(QUrl(site))
                else:
                    QMessageBox.information(self, "预约中", "该助手尚在适配，敬请期待。")
            except Exception:
                pass
            return
        # 已经在跑就别再起一个：助手有单实例锁，第二个实例会秒退（退出码 1），
        # 运行报告还会把那个退出码误判成「失败」。这里直接提示，不重复启动。
        try:
            if self._is_process_running():
                self.status_label.setText("已在运行")
                QTimer.singleShot(5000, lambda: self.status_label.setText(""))
                return
        except Exception:
            pass
        # 启动计数（「我的使用」榜的数据源）：纯本地统计，失败静默，绝不影响启动
        try:
            record_launch(app.get("key", ""))
        except Exception:
            pass
        # lite 模式：没有 working/pythonw，直接启动 exe 本体
        if app.get("lite") or app.get("generic"):
            exe = app.get("exe", "") or ""
            if not exe or not os.path.isfile(exe):
                QMessageBox.critical(
                    self.window(), "启动失败",
                    f"找不到程序：\n{exe or '（未配置 exe 路径）'}",
                )
                return
            proc_holder = []
            ok = run_exe(self.window(), exe, cwd=os.path.dirname(exe) or None,
                         need_admin=False, show_errors=True, out=proc_holder)
            if ok:
                self.status_label.setText("已发起启动（等待窗口出现）")
                QTimer.singleShot(5000, lambda: self.status_label.setText(""))
                self._start_run_monitor(proc_holder, app)
                self._notify_start_async(app)
            return

        main_script = (self.profile or {}).get("main_script", "main.py")
        admin = bool((self.profile or {}).get("admin", False))
        main_path = os.path.join(app["working"], main_script)
        pythonw = app["pythonw"]

        if not os.path.isfile(main_path):
            QMessageBox.critical(
                self.window(), "启动失败",
                f"找不到助手主程序：\n{main_path}\n\n请重新打开原版启动器修复安装（聚合启动器仅负责启动）。",
            )
            return
        if not os.path.isfile(pythonw):
            QMessageBox.critical(
                self.window(), "启动失败",
                f"找不到 Python：\n{pythonw}\n\n请重新打开原版启动器修复安装（聚合启动器仅负责启动）。",
            )
            return

        # CWD=working：保证相对 import 与日志落点正确
        proc_holder = []
        ok = run_exe(
            self.window(), pythonw,
            args=[main_path], cwd=app["working"],
            need_admin=admin, show_errors=True, out=proc_holder,
        )
        if ok:
            self.status_label.setText("已发起启动（等待窗口出现）")
            # 5 秒后清空，避免与徽章长期 1:1 复读"运行中"造成信息冗余
            QTimer.singleShot(5000, lambda: self.status_label.setText(""))
            self._start_run_monitor(proc_holder, app)
            self._notify_start_async(app)

    # ===== 运行报告：助手跑完产出截图 + HTML 报告 =====
    def _start_run_monitor(self, proc_holder, app):
        """挂运行监控（截图 + 卡死判定 + HTML 报告）。

        任何异常都静默：报告是加分项，绝不能影响助手正常启动。
        """
        if _reports is None:
            return
        try:
            proc = proc_holder[0] if proc_holder else None
            if proc is None:
                return          # 提权启动（runas）拿不到句柄，只做画面/日志判定
            key = app.get("key", "")
            working = app.get("working", "") or ""
            logs = []
            try:
                ldir = os.path.join(working, "logs")
                if os.path.isdir(ldir):
                    logs = [os.path.join(ldir, n) for n in os.listdir(ldir)
                            if n.lower().endswith(".log")]
            except Exception:
                logs = []
            stamp = time.strftime("%Y%m%d-%H%M%S")
            report_dir = _reports.report_dir_for(key, stamp=stamp)
            frames_dir = os.path.join(report_dir, "frames")
            rec = _reports.FrameRecorder(frames_dir=frames_dir)
            mon = _reports.RunMonitor(key, parent=self)
            mon.on_finished = (lambda outcome, detail, summary:
                              self._on_run_finished(app, outcome, detail,
                                                   summary, report_dir))
            mon.start_run(pid=proc.pid, log_files=logs, frames_dir=frames_dir,
                          recorder=rec, proc=proc)
            self._run_monitor = mon      # 保引用，别被 GC 掉
            # 运行期间保持电脑不睡（定时运行被唤醒后 Windows 很快又会睡回去）
            try:
                if _schedule is not None and getattr(self, "_run_keepawake", None) is None:
                    self._run_keepawake = _schedule.KeepAwake("run")
            except Exception:
                pass
        except Exception:
            pass

    def _on_run_finished(self, app, outcome, detail, summary, report_dir):
        """监控结束：写 HTML 报告 + 记历史。失败静默。"""
        try:
            _ka = getattr(self, "_run_keepawake", None)
            if _ka is not None:
                _ka.release()
                self._run_keepawake = None
        except Exception:
            pass
        try:
            if _reports is None:
                self._notify_run_finished(app, outcome, detail, summary, report_dir)
                return
            key = app.get("key", "")
            display = app.get("display", key)
            report = _reports.RunReport(
                key=key, display=display, outcome=outcome, detail=detail,
                duration=summary.get("duration", 0.0),
                started_at=summary.get("started_at", 0.0),
                ended_at=summary.get("ended_at", 0.0),
                exit_code=summary.get("exit_code"),
                frames=summary.get("frames") or [],
                errors=summary.get("errors") or [],
            )
            _reports.write_report(report, report_dir)
            try:
                _rh = int((_load_cfg_safe().get("schedule") or {}).get("daily_reset_hour") or 5)
                _ld = (_schedule.logical_date(datetime.now(), _rh).isoformat()
                       if _schedule is not None else "")
            except Exception:
                _ld = ""
            _reports.record_run({
                "key": key,
                "display": display,
                "outcome": outcome,
                "detail": detail[:300],
                "duration": summary.get("duration", 0.0),
                "started_at": summary.get("started_at", 0.0),
                "ended_at": summary.get("ended_at", 0.0),
                "exit_code": summary.get("exit_code"),
                "report_dir": report_dir,
                "logical_date": _ld,
            })
            _reports.prune_history()
            self._notify_run_finished(app, outcome, detail, summary, report_dir)
        except Exception:
            pass

    # ===== 动作：安装（从 GitHub Releases 下 win32.zip 就地解压，免管理员、不写注册表） =====
    def _ilog(self, msg):
        """UI 侧安装日志，与 InstallWorker._log 写到同一个 logs/install-<key>.log。"""
        try:
            _d = os.path.join(LAUNCHER_DIR, "logs")
            os.makedirs(_d, exist_ok=True)
            _p = os.path.join(_d, f"install-{self.app.get('key','?')}.log")
            ts = time.strftime("%Y-%m-%d %H:%M:%S")
            with open(_p, "a", encoding="utf-8") as f:
                f.write(f"[{ts}] [UI] {msg}\n")
        except Exception:
            pass

    def install_app(self):
        # 预约中的助手不提供安装：宁可什么都不做，也不要弹「未配置一键安装」误导人
        if self.app.get("reserved"):
            return
        if getattr(self, "_installed", False):
            return
        # 防重复触发：已有安装任务在跑则直接返回。
        # 没有这个守卫,连点两次「安装」会启动两个 InstallWorker 并发下同一个文件,
        # 表现就是用户截图里的「重复下载、关不掉」(旧 bug 修了 _probe 之后剩下的)。
        existing = getattr(self, "_install_worker", None)
        if existing is not None and existing.isRunning():
            return
        key = self.app.get("key", "")
        if key not in InstallWorker.REPOS:
            QMessageBox.information(
                self.window(), "安装",
                f"「{self.app.get('display','?')}」暂未配置一键安装（key={key}）。\n"
                "请到 ok-script.com 手动下载，或重新打开原版启动器安装。",
            )
            return
        install_root = self.app.get("install_root", "") or ""
        if not install_root:
            QMessageBox.warning(
                self.window(), "安装",
                "找不到 install_root，请检查 config.json 的 install_root 字段。"
            )
            return
        # install_dir 取「config 里 exe 字段所在目录」= PyAppify install_path
        # （不同游戏深度不同：ok-nte 是 install_root/ok-nte/ok-nte/ 双层，ok-ww/end-field 单层）
        install_dir = os.path.dirname(self.app.get("exe", "") or "") or ""
        if not install_dir:
            QMessageBox.warning(self.window(), "安装",
                f"无法从 config 推导安装目录（exe={self.app.get('exe','')}）。")
            return
        # 读 MirrorChyan CDK 与万载云反代域名，决定下载源提示
        try:
            _cfg = json.load(open(os.path.join(LAUNCHER_DIR, "config.json"), encoding="utf-8"))
            cdk = (_cfg.get("mirrorchyan_cdk", "") or "").strip()
            wz_proxy = (_cfg.get("wanzaiyun_proxy", "") or "").strip()
        except Exception:
            cdk = ""
            wz_proxy = ""
        src_hint = (
            "· 来源：MirrorChyan 国内快源（已配 CDK）> 万载云反代 > cnb/GitHub"
            if cdk
            else "· 来源：万载云反代（免 key 国内直连）> cnb（仅鸣潮）/GitHub 直链"
        )
        src_extra = "" if cdk else "\n  右上「⚙ 设置」可填 MirrorChyan CDK 进一步加速"
        resp = QMessageBox.question(
            self.window(), "一键安装",
            f"将从官方 release 下载并安装「{self.app['display']}」到：\n"
            f"  {install_dir}\n\n"
            f"{src_hint}{src_extra}\n"
            "· 优先下载完整安装包（解压即可直开本体，跳过 PyAppify host 小窗）\n"
            "· 若官方仅提供 host 包，则解压后需再点一次「启动 host 初始化」\n\n"
            "确认下载安装？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if resp != QMessageBox.Yes:
            return

        self._ilog(f"用户确认安装：key={key}, install_dir={install_dir}, cdk={'有' if cdk else '无'}")
        # ===== 进入安装态：禁用所有触发按钮，激活内嵌进度区 =====
        # 同时禁用 install_btn + rescan_btn + 半装卡片的两个按钮,防连点
        for _b_name in ("install_btn", "rescan_btn"):
            _b = getattr(self, _b_name, None)
            if _b is not None:
                _b.setEnabled(False)
        # 半装状态下还有 full_btn/host_btn（局部变量），重建时已变引用,这里不强求
        self.install_progress.setValue(0)
        self.install_progress.setVisible(True)
        self.install_status.setText(f"正在准备「{self.app['display']}」一键安装…")
        self.install_status.setVisible(True)
        self.install_cancel_btn.setVisible(True)

        self._install_worker = InstallWorker(key, install_root, install_dir, cdk=cdk, proxy=wz_proxy, app=self.app, parent=self)
        self._ilog("InstallWorker 已创建并即将 start()")

        def _on_progress(pct, text):
            if pct >= 0:
                self.install_progress.setValue(pct)
            if text:
                self.install_status.setText(text)
            QApplication.processEvents()

        def _on_done(install_dir_done, tag):
            self.install_progress.setValue(100)
            self.install_status.setText(f"解压完成：{tag or ''}")
            QApplication.processEvents()
            self._hide_install_progress_ui()
            # 判断是整包直装还是 host 引导包：working/main.py 是否存在
            app_json_dir = os.path.dirname(self.app.get("app_json", "") or "")
            working_main = os.path.join(app_json_dir, "working", "main.py") if app_json_dir else ""
            if os.path.isfile(working_main):
                QMessageBox.information(
                    self.window(), "安装完成",
                    f"「{self.app['display']}」完整版已装好：\n{install_dir_done}\n\n"
                    "✅ 完整运行环境已就位。直接点卡片上的「▶ 启动应用」\n"
                    "即可打开助手主窗口（已跳过 PyAppify host 小窗）。",
                )
            else:
                QMessageBox.information(
                    self.window(), "解压完成",
                    f"「{self.app['display']}」host 引导包已解压：\n{install_dir_done}\n\n"
                    "这是 PyAppify host 引导包，完整运行时（Python venv、working/、cache）\n"
                    "需要 host 第一次启动时自动拉取（约几百 MB，按网络耗时数分钟）。\n\n"
                    "请点卡片上的「▶ 启动 host 初始化」按钮，让它跑一次自动下完所有组件。\n"
                    "初始化完成后点「🔄 刷新」即可识别为已安装。",
                )
            self._install_worker = None
            self._ilog(f"安装成功：{install_dir_done}, tag={tag}")
            self.rebuild_body()

        def _on_failed(msg):
            self._hide_install_progress_ui()
            self._install_worker = None
            self._ilog(f"安装失败：{msg}")
            # 按当前状态给提示：首次装 vs 已装兜底 区别开，不再说"都还没装怎么点原版"
            already = (getattr(self, "install_btn", None) and self.install_btn.text() != "安装") or getattr(self, "_host_ready", False)
            extra = (
                "可重新打开原版启动器完成更新（聚合启动器仅负责启动 / 整包安装）。"
                if already
                else "请检查网络后重试，或到 ok-script.com 手动下载安装包。"
            )
            QMessageBox.critical(
                self.window(), "安装失败",
                f"下载/解压失败：\n\n{msg}\n\n{extra}",
            )
            self.rebuild_body()

        self._install_worker.progress.connect(_on_progress)
        self._install_worker.done.connect(_on_done)
        self._install_worker.failed.connect(_on_failed)
        self._install_worker.start()

    def _on_install_cancel_clicked(self):
        """取消按钮被点：通知 worker 停、清 worker 引用、隐藏进度 UI。
        关键修复：旧版 _on_cancel 没把 self._install_worker = None,导致下次
        点 install_btn 时守卫看到旧 worker 还活着就 return,用户感觉按钮坏了。
        同时增加 wait(800) 强等线程退出,守卫不会被"isRunning()==True 但马上要退"的状态骗到。
        """
        # 两条下载路线用了两个不同的引用名：ok-script 的老 InstallWorker 存在
        # _install_worker，新加的 zip/官方安装包 worker 存在 _installer_worker。
        # 只认一个的话，新路线点取消会**毫无反应**（按钮在，但没人接）。
        w = getattr(self, "_install_worker", None) or \
            getattr(self, "_installer_worker", None) or \
            getattr(self, "_gen_update_worker", None)
        if w is None:
            self._hide_install_progress_ui()
            return
        try:
            w.cancel()
        except Exception:
            pass
        try:
            # 等 worker 在 cancel 标志传到下载循环后自然退出(最多 800ms),
            # 不强 terminate,避免半截 zip 文件句柄泄漏
            if w.isRunning():
                w.wait(800)
        except Exception:
            pass
        try:
            w.progress.disconnect()
            w.done.disconnect()
            w.failed.disconnect()
        except Exception:
            pass
        self._install_worker = None
        self._installer_worker = None
        self._gen_update_worker = None
        self._hide_install_progress_ui()
        self.rebuild_body()

    def _hide_install_progress_ui(self):
        """隐藏安装进度三件套 + 恢复原按钮可用态（无论 done/failed/cancel 都走它）。"""
        try:
            self._lite_stop_spin()
        except Exception:
            pass
        try:
            self.install_progress.setVisible(False)
            self.install_progress.setValue(0)
            self.install_status.setVisible(False)
            self.install_status.setText("")
            self.install_cancel_btn.setVisible(False)
            self.install_pause_btn.setVisible(False)
            self.install_pause_btn.setText("⏸ 暂停")
        except Exception:
            pass
        for _b_name in ("install_btn", "rescan_btn"):
            _b = getattr(self, _b_name, None)
            if _b is not None:
                _b.setEnabled(True)

    def _show_install_progress_ui(self, text=""):
        """显示安装进度四件套：进度条 / 状态 / 暂停 / 取消。

        新加的 zip 与官方安装包两条下载路线都走这个，跟 ok-script 那条共用同一套控件，
        免得各写一套、状态不一致。
        """
        try:
            self.install_progress.setVisible(True)
            self.install_progress.setValue(0)
            self.install_status.setVisible(True)
            self.install_status.setText(text or "准备中…")
            self.install_pause_btn.setVisible(True)
            self.install_pause_btn.setText("⏸ 暂停")
            self.install_cancel_btn.setVisible(True)
        except Exception:
            pass

    def _on_install_pause_clicked(self):
        """暂停 / 继续切换。只有支持暂停的 worker 才响应。"""
        w = getattr(self, "_installer_worker", None)
        if w is None or not hasattr(w, "pause"):
            return
        try:
            if getattr(w, "_paused", False):
                w.resume()
                self.install_pause_btn.setText("⏸ 暂停")
            else:
                w.pause()
                self.install_pause_btn.setText("▶ 继续")
        except Exception:
            pass

    def _on_installer_percent(self, pct):
        if hasattr(self, "install_progress"):
            try:
                if pct is None or pct < 0:
                    self.install_progress.setRange(0, 0)   # 未知总长 → 转圈
                else:
                    self.install_progress.setRange(0, 100)
                    self.install_progress.setValue(max(0, min(100, int(pct))))
            except Exception:
                pass

    # ===== 动作：打开原版管理窗口（唯一会改配置的入口，由原启动器自己处理） =====
    def open_manager(self):
        # 优先用实际找到的 host exe（host 名可能跟 config 不一致，如 ok-end-field 解出来叫 ok-ef.exe）
        target = getattr(self, "_host_actual", "") or self.app.get("exe", "")
        run_exe(self.window(), target, [], need_admin=True)

    # ===== 动作：窗口内更新（下载到本启动器目录，真实进度；应用交回原启动器） =====
    def _on_update_bg(self, dlg):
        """更新下载转入后台：卡片上挂常驻 InfoBar（完成/失败时关闭）。"""
        try:
            self._bg_infobar = InfoBar.info(
                title="更新下载已转入后台",
                content="下载完成后会提示继续安装",
                orient=Qt.Horizontal, isClosable=True,
                position=InfoBarPosition.TOP, duration=-1, parent=self)
        except Exception:
            pass

    def _on_update_resume(self, dlg):
        """下载完成待应用：关后台提示、唤起对话框继续。"""
        try:
            ib = getattr(self, "_bg_infobar", None)
            if ib is not None:
                ib.close()
                self._bg_infobar = None
        except Exception:
            pass
        try:
            dlg.resume_from_background()
            dlg.raise_()
            dlg.activateWindow()
        except Exception:
            pass

    def open_update_dialog(self):
        # 先刷新按钮状态，确保 _current_target 是最新的
        self.refresh_update_button()
        avail = self.data.get("available_versions", []) or []
        all_versions = getattr(self, "_all_versions", None) or avail
        versions = self._ensure_current_in_versions(
            all_versions if all_versions else avail
        )
        cur = _normalize_tag(self.data.get("current_version", ""))

        if not versions:
            QMessageBox.information(
                self.window(), "更新",
                f"「{self.app['display']}」暂无可用版本信息，请稍后再试。"
            )
            return

        # 用户在主窗口下拉里选中的版本
        selected_raw = None
        if hasattr(self, "ver_combo") and hasattr(self, "_version_map"):
            selected_raw = self._version_map.get(self.ver_combo.currentText())

        # preselected 优先级：按钮的目标 > 用户下拉选中 > 当前
        # 这样下拉在 current 时点击按钮，对话框也会打开到 latest_newer（而非 current）
        preselected = (
            getattr(self, "_current_target", None)
            or selected_raw
            or cur
            or None
        )

        git_url = (self.profile or {}).get("git_url", "")
        dlg = UpdateDialog(
            self, self.app, cur, versions, git_url, preselected=preselected
        )
        dlg.backgrounded.connect(self._on_update_bg)
        dlg.resume_requested.connect(self._on_update_resume)
        dlg.show()

    # ===== 动作：卸载（移入回收站，可撤销；不动其他 app 目录） =====
    def uninstall_app(self):
        app_dir = os.path.dirname(self.app["exe"])
        if not os.path.isdir(app_dir):
            QMessageBox.information(
                self.window(), "卸载",
                f"未找到「{self.app['display']}」安装目录：\n{app_dir}"
            )
            return

        # 本启动器如果位于该 app 目录内，无法卸载自身
        launcher_dir = os.path.normcase(os.path.abspath(os.path.dirname(__file__)))
        app_dir_norm = os.path.normcase(os.path.abspath(app_dir))
        if launcher_dir == app_dir_norm or launcher_dir.startswith(app_dir_norm + os.sep):
            QMessageBox.warning(
                self.window(), "无法卸载",
                f"本启动器位于「{self.app['display']}」的安装目录内，无法在此窗口内卸载自身。\n\n"
                f"如需卸载，请关闭本启动器后手动删除目录：\n{app_dir}"
            )
            return

        # 正在运行则先让用户关闭。
        # **必须用实时进程检测 (_is_process_running)，不能信 self.data["running"]**：
        # app.json.running 是原启动器启动时写、关闭时没清的陈旧字段（注释见
        # _is_process_running），进程死透后还常驻 true，会让卸载按钮永远点不动。
        # refresh_badge 已接实时检测兜底，uninstall_app 当时漏接了。
        # force=True：卸载是不可逆操作，误判「没运行」会删到正在运行的程序
        if self._is_process_running(force=True):
            QMessageBox.warning(
                self.window(), "无法卸载",
                f"「{self.app['display']}」正在运行，请先关闭后再卸载。"
            )
            return

        # === 收集所有与本游戏相关的"该清"和"该留"路径（带体积）===
        # 之前只把 app_dir 扔回收站，repos/<key>/ 镜像 (~60MB)、install 日志、
        # versions 缓存全留在 D:\OKApps\launcher\ 下，充其量算"半卸载"。
        key = self.app.get("key", "") or ""
        install_root = self.app.get("install_root", "") or ""

        # 必清（不管选哪档都会移入回收站）
        recycle_items = []    # [(path, label, size_bytes)]
        # 可选清：下载缓存，默认保留（重装时自动复用省流量），
        # 选「彻底清除（含下载缓存）」时才并入 recycle_items 一起带走。
        optional_items = []

        # 1) 安装目录（必清）
        recycle_items.append((app_dir, "安装目录", _sum_size(app_dir)))

        # 2) 启动器侧 git 镜像 repos/<key>/
        if key:
            repos_dir = os.path.join(LAUNCHER_DIR, "repos", key)
            if os.path.isdir(repos_dir):
                recycle_items.append((repos_dir, "启动器版本镜像 (git)", _sum_size(repos_dir)))

        # 3) 启动器侧日志 / 版本缓存（小文件，单独列出来用户更清楚）
        if key:
            logs_dir = os.path.join(LAUNCHER_DIR, "logs")
            for fn in (f"install-{key}.log", f"versions-{key}.json",
                       f"versions-{key}.json.bak"):
                fp = os.path.join(logs_dir, fn)
                if os.path.isfile(fp):
                    recycle_items.append((fp, "启动器日志/缓存", os.path.getsize(fp)))

        # 4) 下载缓存 _dl_<key>/ —— 可选清除
        if key and install_root:
            dl_dir = os.path.join(install_root, f"_dl_{key}")
            if os.path.isdir(dl_dir):
                optional_items.append((dl_dir, "下载缓存（已下好的安装包）", _sum_size(dl_dir)))

        # 5) 桌面/开始菜单里指向本安装目录的快捷方式 —— 卸载后全是死链，一并清
        # （一条龙这类自己会建桌面快捷方式的程序，不扫的话卸完留一堆打不开的图标）
        related_lnk = _scan_related_shortcuts(app_dir)
        for p in related_lnk:
            try:
                sz = os.path.getsize(p)
            except OSError:
                sz = 0
            recycle_items.append((p, "相关快捷方式（桌面/开始菜单）", sz))

        total_size = sum(sz for _p, _l, sz in recycle_items)

        # === 构造确认对话框：体积透明 + 两档清理方式 ===
        # 之前所有档位都走回收站，对 GB 级卸载是伪需求：东西只是挪进
        # $RECYCLE.BIN，D 盘一点空间没回来。现在给「直接删除」真释放空间；
        # 默认按钮仍是取消，回收站档保留作为后悔药。
        lines = [f"将清理「{self.app['display']}」以下内容（共 {_human_size(total_size)}）：", ""]
        for p, label, sz in recycle_items:
            lines.append(f"  · {label}（{_human_size(sz)}）")
            lines.append(f"      {p}")
        if optional_items:
            lines.append("")
            lines.append("以下是下载缓存：移入回收站档会保留（重装时自动复用）；")
            lines.append("直接删除档会连它一起带走。")
            for p, label, sz in optional_items:
                lines.append(f"  · {label}（{_human_size(sz)}）")
                lines.append(f"      {p}")

        box = QMessageBox(self.window())
        box.setWindowTitle("确认卸载")
        box.setText("\n".join(lines))
        box.setIcon(QMessageBox.Warning)
        btn_soft = box.addButton("移入回收站（可还原）", QMessageBox.AcceptRole)
        btn_hard = box.addButton("直接删除（立即释放空间，不可恢复）",
                                 QMessageBox.DestructiveRole)
        btn_cancel = box.addButton("取消", QMessageBox.RejectRole)
        box.setDefaultButton(btn_cancel)
        box.exec()

        clicked = box.clickedButton()
        if clicked is None or clicked is btn_cancel:
            return
        hard = (clicked is btn_hard)

        # 直接删除档：连下载缓存一起带走（都要真释放空间了，留缓存没意义）
        if hard:
            recycle_items = recycle_items + optional_items
            optional_items = []   # 已清掉，汇总里不再显示"保留"

        # === 执行清理（逐项独立判断，失败的列出来让用户处理）===
        ok_list = []   # [(path, label)]
        fail_list = [] # 失败的 [(path, label, msg)]
        for p, label, _sz in recycle_items:
            if hard:
                ok, msg = _hard_delete(p)
            else:
                ok, msg = send_to_trash(p)
            if ok:
                ok_list.append((p, label))
            else:
                fail_list.append((p, label, msg))

        if not fail_list:
            if hard:
                summary = (f"已直接删除「{self.app['display']}」以下内容"
                           f"（共 {_human_size(total_size)}，空间已释放，未进回收站）：\n\n")
            else:
                summary = f"已把「{self.app['display']}」以下内容移入回收站：\n\n"
            for p, label in ok_list:
                summary += f"  · {label}\n        {p}\n"
            if optional_items:
                summary += "\n保留（未清除，重装时自动复用）：\n"
                for p, label, _sz in optional_items:
                    summary += f"  · {label}\n        {p}\n"
            summary += ("\n如需找回，可还原（回收站）。"
                        if not hard else "\n此操作不可恢复。")
            QMessageBox.information(self.window(),
                                    "卸载完成", summary)
        else:
            summary = (f"部分完成：{len(ok_list)}/{len(recycle_items)} 项已清理，"
                       f"{len(fail_list)} 项失败。\n\n")
            if ok_list:
                summary += "已清理：\n"
                for p, label in ok_list:
                    summary += f"  · {label}\n        {p}\n"
            summary += "\n失败（文件可能被占用）：\n"
            for p, label, msg in fail_list:
                summary += f"  · {label}: {msg}\n        {p}\n"
            summary += "\n请关闭相关程序后，对失败项可再点右上角 ⚙ 菜单里的「卸载」重试。"
            QMessageBox.warning(self.window(), "部分完成", summary)

        self.rebuild_body()


class UpdateDialog(QDialog):
    backgrounded = Signal(object)      # 转入后台（携带 self）
    resume_requested = Signal(object)  # 下载完成待应用（携带 self）

    """窗口内「更新到所选版本」对话框：点开始后自动下载并应用到原启动器 working/。

    流程：点「开始更新」→ 一次确认 → 后台下载镜像到 launcher/repos/<key>（作缓存，
    加速下次增量 fetch）→ 自动终止运行进程 → 同步代码到 app['working']（覆盖代码、
    保留缓存/日志/配置/数据库等运行数据，不备份、不占额外空间）→ 写回 app.json 当前版本。
    失败时可点「打开原版管理窗口」交回原启动器处理。
    写的是官方 app 的本地安装目录，属于官方仓库范畴，可写（用户已授权）。
    """

    def __init__(self, parent, app, current, versions, git_url, preselected=None):
        super().__init__(parent)
        self.app = app
        self.git_url = git_url
        self.versions = versions  # 从新到旧
        self.current = current
        self._worker = None
        self._busy = False   # 进度条是否处于忙碌态（不确定进度）
        self._bar_floor = 0  # 单调地板：新拉取阶段（-2）时清零，阶段内防倒退
        self._backgrounded = False
        self._bar_floor = 0  # 单调地板：新拉取阶段（-2）时清零，阶段内防倒退

        self.setWindowTitle(f"更新 {app['display']}")
        self.setMinimumWidth(480)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowContextHelpButtonHint)

        v = QVBoxLayout(self)
        v.setContentsMargins(20, 20, 20, 20)
        v.setSpacing(12)

        # 目标版本选择（与主卡片 ComboBox 用同样的格式化：v3.5.28 正式版（当前））
        row = QHBoxLayout()
        row.addWidget(CaptionLabel("目标版本"))
        self.combo = ComboBox()
        self.combo.setMinimumWidth(240)
        cur_n = _normalize_tag(self.current)
        for i, ver in enumerate(versions):
            label = format_version_display(ver, self.current)
            if i == 0:
                # 最新项：把"（升级）"换成"（最新）"；若它就是当前则合写"（当前·最新）"
                if "（当前）" in label:
                    label = label.replace("（当前）", "（当前·最新）")
                else:
                    label = label.replace("（升级）", "（最新）")
            self.combo.addItem(label)
        # 预选用户在主窗口下拉里选的版本（若有）；否则默认最新
        sel_idx = 0
        if preselected:
            target_n = _normalize_tag(preselected)
            for i, ver in enumerate(versions):
                if _normalize_tag(ver) == target_n:
                    sel_idx = i
                    break
        self.combo.setCurrentIndex(sel_idx)
        row.addWidget(self.combo, stretch=1)
        v.addLayout(row)

        bar_row = QHBoxLayout()
        self.bar = QProgressBar()
        self.bar.setFixedHeight(16)
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self.bar.setTextVisible(False)
        bar_row.addWidget(self.bar, stretch=1)
        self.pct_label = StrongBodyLabel("0%")
        self.pct_label.setFixedWidth(56)
        self.pct_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.pct_label.setStyleSheet("font-size:16px; font-weight:600;")
        bar_row.addWidget(self.pct_label)
        v.addLayout(bar_row)
        v.addWidget(self.bar)
        # 忙碌态专用条（阶段无总量时切换显示）：QProgressBar 的 range(0,0)
        # 在样式化进度条上渲染成满格 —— 正是"没好进度就满了"的实机截图来源
        self.busy_bar = IndeterminateProgressBar()
        v.addWidget(self.busy_bar)
        self.busy_bar.setVisible(False)

        self.status = CaptionLabel(
            "点击「开始更新」直接下载并更新到原启动器源程序目录 working/：\n"
            "覆盖代码文件，保留缓存 / 日志 / 配置 / 数据库等运行数据；不备份、不占额外空间。"
        )
        self.status.setWordWrap(True)
        v.addWidget(self.status)

        # 按钮行：第一行 = 下载/关闭；第二行 = 下载完成后的两种应用方式
        btn_row1 = QHBoxLayout()
        self.start_btn = PushButton("开始更新")
        self.start_btn.setFixedHeight(38)
        self.start_btn.clicked.connect(self.start_update)
        btn_row1.addWidget(self.start_btn)

        self.bg_btn = PushButton("后台下载")
        self.bg_btn.setFixedHeight(38)
        self.bg_btn.setVisible(False)
        self.bg_btn.clicked.connect(self._minimize_to_background)
        self.close_btn = PushButton("关闭")
        self.close_btn.setFixedHeight(38)
        self.close_btn.clicked.connect(self.reject)
        btn_row1.addWidget(self.close_btn)
        v.addLayout(btn_row1)

        btn_row2 = QHBoxLayout()
        self.apply_btn = PushButton("打开原版管理窗口")
        self.apply_btn.setFixedHeight(38)
        self.apply_btn.setEnabled(False)
        self.apply_btn.setToolTip(
            "交回原启动器（仅在下载/应用失败时使用，正常情况下已自动更新到 working/）。"
        )
        self.apply_btn.clicked.connect(self.open_manager)
        btn_row2.addWidget(self.apply_btn)
        v.addLayout(btn_row2)

    def start_update(self):
        target = _normalize_tag(self.versions[self.combo.currentIndex()])
        working = self.app.get("working", "")
        # 单次确认（防误点；点开始即自动下载 + 终止进程 + 覆盖 working/ 代码 + 保留运行数据）
        resp = QMessageBox.question(
            self,
            "确认更新到原启动器",
            f"将下载 {target} 并直接更新到原启动器源程序目录：\n{working}\n\n"
            "· 覆盖代码文件，保留缓存 / 日志 / 配置 / 数据库等运行数据\n"
            "· 应用若正在运行会先被终止\n"
            "· 直接覆盖、不产生备份（不占额外空间）\n\n"
            "确认继续？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if resp != QMessageBox.Yes:
            return
        self.start_btn.setEnabled(False)
        self.combo.setEnabled(False)
        self.status.setText(f"正在下载 {target}…")
        self.bar.setValue(0)
        self.bg_btn.setVisible(True)
        self._worker = MirrorUpdater(self.app["key"], self.git_url, target, parent=self)
        self._worker.progress.connect(self.on_progress)
        self._worker.done.connect(self.on_done)
        self._worker.failed.connect(self.on_failed)
        self._worker.start()

    def on_progress(self, pct, text):
        """进度回调。pct 约定（ensure_mirror / MirrorUpdater 发出）：

          >= 0  确定进度（阶段映射或字节真值），单调地板 _bar_floor 防倒退
          -1    该阶段只有实时 MiB/速率、算不出百分比（dulwich Receiving 实时行）
                → 切忙碌条（滚动），进度条隐藏；文字里的 MiB/速度在动
          -2    新的拉取阶段开始（换源 / checkout）→ 进度条回零、地板清零

        2026-10-27 的单调保护保留（阶段穿插输出不倒退），但以 -2 重置为界 ——
        否则增量更新的第二段拉取会永远卡在上一段的 100%（实机截图："明明没好
        进度就满了"）。忙碌态也不再走 range(0,0)：样式化进度条在 range(0,0)
        下渲染成满格，同样被当成"满了"。
        """
        if pct == -2:
            self._busy = False
            self.busy_bar.setVisible(False)
            self.bar.setVisible(True)
            self.bar.setRange(0, 100)
            self._bar_floor = 0
            self.bar.setValue(0)
            self.pct_label.setText("0%")
            self.status.setText(text or "准备拉取…")
            return
        if text and pct < 0 and _PROGRESS_BUSY_RE.search(text):
            self._busy = True
            self.bar.setVisible(False)
            self.busy_bar.setVisible(True)
            self.status.setText(text[:80])
            return
        if self._busy:
            self._busy = False
            self.busy_bar.setVisible(False)
            self.bar.setVisible(True)
        if pct >= 0:
            self._bar_floor = max(getattr(self, "_bar_floor", 0), pct)
            self.bar.setValue(min(100, self._bar_floor))
            self.pct_label.setText("%d%%" % self._bar_floor)
            self.status.setText((text[:80] if text else "") or f"下载中… {pct}%")
        else:
            self.status.setText(text or "下载中…")
    def on_done(self, local_dir):
        target = _normalize_tag(self.versions[self.combo.currentIndex()])
        if self._busy:
            self._busy = False
            self.busy_bar.setVisible(False)
            self.bar.setVisible(True)
            self.bar.setRange(0, 100)
        self.bar.setValue(100)
        self.pct_label.setText("100%")
        self.bg_btn.setVisible(False)
        if getattr(self, "_backgrounded", False):
            # 后台模式：应用阶段会终止运行中的进程，必须用户在场 —— 停在待确认
            self.status.setText(
                f"下载完成（{target}）。点主界面「下载完成」提示继续安装。"
            )
            self.resume_requested.emit(self)
            return
        self.status.setText(
            f"下载完成，正在更新到原启动器 working/（{target}）。"
        )
        self._start_apply(local_dir, target)

    def _start_apply(self, local_dir, target):
        # 下载完成后自动应用：杀进程 → 同步 working → 写 app.json。用户不用再点按钮。
        self._apply_worker = ApplyWorker(self.app, target, local_dir, parent=self)
        self._apply_worker.progress.connect(self.status.setText)
        self._apply_worker.done.connect(self.on_apply_done)
        self._apply_worker.start()
    def on_failed(self, msg):
        self.bg_btn.setVisible(False)
        self.bar.setValue(0)
        self.status.setText(
            f"下载失败：{msg}\n\n可改点「打开原版管理窗口」由原启动器直接更新。"
        )
        self.start_btn.setEnabled(True)
        self.combo.setEnabled(True)
        if getattr(self, "_backgrounded", False):
            # 后台模式下失败：关掉宿主的常驻 InfoBar（发一次 resume 让它清理），
            # 并把对话框唤回前台 —— 失败信息必须让用户看见。
            self._backgrounded = False
            self.resume_requested.emit(self)
            self.show()
            self.raise_()
            self.activateWindow()

    def _minimize_to_background(self):
        """「后台下载」：隐藏对话框、下载继续；宿主卡片挂常驻 InfoBar。

        下载完成后 on_done 走后台分支（停在待确认，应用必须用户在场）；
        重新打开对话框（resume_from_background / 再次点「更新」）无缝续接。
        """
        if self._worker is None:
            return  # 没有下载在跑时按钮本应隐藏，保险起见不动作
        self._backgrounded = True
        self.hide()
        self.backgrounded.emit(self)

    def resume_from_background(self):
        """从后台模式唤回：显示对话框，下载完成时停在待确认状态可见。"""
        self.show()
        self.raise_()
        self.activateWindow()

    # 注：原「应用到 working 目录」按钮 + apply_direct 方法已删除，
    # 下载完成后由 on_done 自动调用 ApplyWorker 完成 kill + 同步 + 写 current_version。

    def on_apply_done(self, ok, msg):
        if ok:
            self.bar.setValue(100)
            self.status.setText(
                f"{msg}\n\n运行数据已保留。可关闭本窗口，"
                "再从主窗口点「启动应用」运行新版本。"
            )
            self.apply_btn.setEnabled(True)  # 已自动应用，可选去原版窗口看一眼
        else:
            self.status.setText(
                f"应用失败：{msg}\n\n可改点「打开原版管理窗口」由原启动器处理。"
            )
            self.apply_btn.setEnabled(True)
            self.start_btn.setEnabled(True)
            self.combo.setEnabled(True)

    def open_manager(self):
        run_exe(self, self.app["exe"], [], need_admin=True)
        self.accept()


# ===== 左侧边栏导航（自绘深色，不跟随主题） =====
# 主窗口原本是「手写 56px 深灰顶栏 + 单列竖排卡片」，没有任何导航机制。现改成
# 「左侧固定侧栏 + 右侧堆叠内容区」。侧栏刻意用自己的深色样式，而不用 FluentWindow
# 自带导航栏——后者跟随系统主题色，与本项目深色调冲突。
#
# ⚠️ 线程安全铁律：QStackedWidget 切页只是隐藏/显示，不会销毁 widget，所以正在跑的
# InstallWorker / GitVersionFetcher 不会被误杀。因此**所有页面必须在 Launcher.__init__
# 里一次性预创建并常驻**，绝不能做成「切到时才创建、切走就销毁」。


class NavButton(QWidget):
    """侧栏里的一行导航项：选中指示条 + 图标 + 文字。

    折叠态（set_collapsed(True)）只留图标并居中：隐藏文字标签与指示条、
    左右边距对称收紧，整行仍可点击，选中态改由整行背景高亮表达。
    尺寸随窗口缩放（apply_scale）：图标/字体/行高/边距按倍率 s 同步放大。
    """

    clicked = Signal(str)

    def __init__(self, key, text, icon=None, icon_path=None):
        super().__init__()
        self.key = key
        self.setCursor(Qt.PointingHandCursor)
        # 自定义 QWidget 子类要开这个属性，QSS 的 :hover 背景才会被绘制
        self.setAttribute(Qt.WA_StyledBackground, True)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 0, 12, 0)
        lay.setSpacing(10)

        self._bar = QWidget()
        self._bar.setFixedWidth(3)
        lay.addWidget(self._bar)

        # 图标源保留原路径/FluentIcon，缩放时按新尺寸重新生成 pixmap
        self._icon_path = ""
        self._fluent_icon = None
        if icon_path and os.path.exists(icon_path):
            self._icon = QLabel()
            self._icon.setStyleSheet("background:transparent;")
            self._icon_path = icon_path
        else:
            self._icon = IconWidget(icon or FluentIcon.HOME)
            self._fluent_icon = icon or FluentIcon.HOME
        self._icon.setFixedSize(20, 20)
        lay.addWidget(self._icon)

        self._label = QLabel(text)
        lay.addWidget(self._label)
        lay.addStretch(1)
        self.setFixedHeight(44)
        self._s = 0.0  # 首次 apply_scale 必生效（行高/图标/字体按倍率重设）
        self.set_selected(False)

    def apply_scale(self, s):
        """按倍率 s 重设图标尺寸/字体/行高/边距（幂等，值没变不重设）。"""
        if s == getattr(self, "_s", None):
            return
        self._s = s
        px = max(16, int(round(20 * s)))
        h = max(40, int(round(44 * s)))
        self.setFixedHeight(h)
        self._icon.setFixedSize(px, px)
        if self._icon_path:
            self._icon.setPixmap(QPixmap(self._icon_path).scaled(
                px, px, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        # IconWidget 的 paintEvent 按控件自身尺寸绘制，setFixedSize 即完成缩放
        self.layout().setSpacing(max(8, int(round(10 * s))))
        self.set_collapsed(getattr(self, "_collapsed", False))  # 重设随缩放变化的边距
        self.set_selected(getattr(self, "_selected", False))  # 重设字体

    def set_collapsed(self, on):
        self._collapsed = on
        s = getattr(self, "_s", 1.0)
        m = max(8, int(round(10 * s)))
        if on:
            self.layout().setContentsMargins(m, 0, m, 0)
            self._bar.setVisible(False)
            self._label.setVisible(False)
        else:
            self.layout().setContentsMargins(
                m, 0, max(8, int(round(12 * s))), 0)
            self._bar.setVisible(True)
            self._label.setVisible(True)

    def mouseReleaseEvent(self, e):
        self.clicked.emit(self.key)
        super().mouseReleaseEvent(e)

    def set_selected(self, on):
        self._selected = on
        fs = max(14, int(round(14 * getattr(self, "_s", 1.0))))
        br = max(6, int(round(6 * getattr(self, "_s", 1.0))))
        if on:
            self.setStyleSheet(
                "NavButton { background-color:rgba(255,255,255,0.09); "
                "border-radius:%dpx; }" % br)
            self._bar.setStyleSheet("background:#4a9eff; border-radius:1px;")
            self._label.setStyleSheet(
                "color:#ffffff; font-size:%dpx; font-weight:600; "
                "background:transparent;" % fs)
        else:
            self.setStyleSheet(
                "NavButton { background:transparent; border-radius:%dpx; }"
                "NavButton:hover { background-color:rgba(255,255,255,0.11); }"
                % br)
            self._bar.setStyleSheet("background:transparent; border-radius:1px;")
            self._label.setStyleSheet(
                "color:#c9ccd4; font-size:%dpx; background:transparent;" % fs)


class SideBar(QWidget):
    """深色侧栏：顶部品牌区（含折叠按钮）+ 中部导航 + 底部设置。

    折叠有两驱动：① 自适应——主窗口宽度 < AUTO_COLLAPSE_BELOW 自动收起、
    拉宽自动展开（每次 resize 都按窗口宽度重算，是主导行为）；
    ② 手动——点品牌区折叠按钮临时翻转，下一次拖动窗口即回到自适应。
    尺寸自适应：宽度/图标/字体/行高随窗口大小按 scale_for() 连续缩放
    （1240 基准 1.0 → 2560 全屏约 1.6），大屏全屏不再显得字小图标小。
    """

    EXPANDED_W = 220
    COLLAPSED_W = 56
    AUTO_COLLAPSE_BELOW = 900  # 窗口宽度低于此值自动折叠成图标列
    BASE_WIDTH = 1240          # 设计基准窗口宽（Launcher 默认 resize 值）
    MAX_SCALE = 1.7            # 缩放上限，防超宽屏把侧栏撑得离谱

    sig_changed = Signal(str)

    def __init__(self, apps):
        super().__init__()
        self.setStyleSheet("background-color:#232329;")
        self._buttons = {}
        # None = 尚未应用过任何态：保证 __init__ 末尾的首次 _apply_collapsed
        # 不被幂等守卫跳过（setFixedWidth 必须至少执行一次）
        self._collapsed = None
        self._s = 0.0  # 首次 apply_scale 必生效

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 0, 8, 12)
        root.setSpacing(4)

        # 顶部品牌区（原 56px 手写顶栏的替代品）
        brand = QWidget()
        brand.setFixedHeight(64)
        bl = QHBoxLayout(brand)
        bl.setContentsMargins(12, 0, 8, 0)
        bl.setSpacing(10)
        logo = QLabel()
        logo_path = os.path.join(ASSETS_DIR, "launcher-icon.png")
        logo.setStyleSheet("background:transparent;")
        bl.addWidget(logo)
        self._logo = logo  # 折叠态隐藏，品牌区只留折叠按钮
        self._logo_path = logo_path
        self._brand_label = QLabel("游戏助手启动器")
        self._brand_label.setStyleSheet(
            "color:#ffffff; font-size:15px; font-weight:700; background:transparent;")
        bl.addWidget(self._brand_label)
        bl.addStretch(1)
        # 折叠/展开按钮：CareLeft/CareRight 实心小尖角，语义即「收起/展开」
        self._toggle_btn = TransparentToolButton(FluentIcon.CARE_LEFT_SOLID, brand)
        self._toggle_btn.setCursor(Qt.PointingHandCursor)
        self._toggle_btn.setToolTip("收起侧栏")
        self._toggle_btn.clicked.connect(self.toggle_collapsed)
        bl.addWidget(self._toggle_btn)
        self._brand = brand
        root.addWidget(brand)

        line = QWidget()
        line.setFixedHeight(1)
        line.setStyleSheet("background-color:rgba(255,255,255,0.07);")
        root.addWidget(line)
        root.addSpacing(8)

        self._add(root, "overview", "总览", FluentIcon.HOME, None)
        for app in apps:
            self._add(root, app.get("key", ""), app.get("display", ""),
                      None, app.get("icon", ""))
        root.addStretch(1)
        self._add(root, "settings", "设置", FluentIcon.SETTING, None)

        # 初始先按展开应用版式；主窗口宽度此刻还拿不到（尚未挂进布局），
        # 由 Launcher.__init__ 挂好后立刻调 auto_adapt(width()) 校正成真实态。
        self._apply_collapsed(False)

    def scale_for(self, window_width):
        """窗口宽 → 侧栏倍率：以 BASE_WIDTH 为 1.0 线性放大，封顶 MAX_SCALE。
        窄窗不缩（下限 1.0）——本来就靠折叠省地方，字再小就没法看了。"""
        if window_width <= 0:
            return 1.0
        return max(1.0, min(self.MAX_SCALE, window_width / float(self.BASE_WIDTH)))

    def apply_scale(self, s):
        """把倍率应用到品牌区与所有导航项（幂等）。"""
        if s == self._s:
            return
        self._s = s
        px = max(28, int(round(28 * s)))
        self._brand.setFixedHeight(max(64, int(round(64 * s))))
        self._logo.setFixedSize(px, px)
        if os.path.exists(self._logo_path):
            self._logo.setPixmap(QPixmap(self._logo_path).scaled(
                px, px, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        fs = max(15, int(round(15 * s)))
        self._brand_label.setStyleSheet(
            "color:#ffffff; font-size:%dpx; font-weight:700; background:transparent;" % fs)
        tb = max(28, int(round(28 * s)))
        self._toggle_btn.setFixedSize(tb, tb)
        root = self.layout()
        m = max(8, int(round(8 * s)))
        root.setContentsMargins(m, 0, m, max(12, int(round(12 * s))))
        root.setSpacing(max(4, int(round(4 * s))))
        for b in self._buttons.values():
            b.apply_scale(s)
        # 宽度两态也随倍率放大（setFixedWidth 幂等，重复设无害）
        if self._collapsed is not None:
            self.setFixedWidth(self._side_w(self._collapsed))

    def _side_w(self, collapsed):
        s = self._s if self._s > 0 else 1.0
        base = self.COLLAPSED_W if collapsed else self.EXPANDED_W
        return max(base, int(round(base * s)))

    def auto_adapt(self, window_width):
        """自适应：折叠态按宽度阈值切换；同时按窗口宽刷新整体倍率。

        每次 resize 都按宽度重算并直接应用——手动折叠只是临时翻转，
        用户一拖窗口边框就回到自适应结果，两套驱动不会互相打架。
        """
        self.apply_scale(self.scale_for(window_width))
        self._apply_collapsed(window_width < self.AUTO_COLLAPSE_BELOW)

    def _add(self, layout, key, text, icon, icon_rel):
        path = ""
        if icon_rel:
            path = (icon_rel if os.path.isabs(icon_rel)
                    else os.path.join(LAUNCHER_DIR, icon_rel))
        btn = NavButton(key, text, icon, path)
        btn.clicked.connect(self._on_click)
        btn.setToolTip(text)  # 折叠态下靠 tooltip 认名字
        self._buttons[key] = btn
        layout.addWidget(btn)

    def toggle_collapsed(self):
        """手动翻转。不再持久化到 config.json：折叠态现在由窗口宽度实时决定，
        存「上次是不是手动折的」反而和自适应打架。"""
        self._apply_collapsed(not self._collapsed)

    def _apply_collapsed(self, on):
        if self._collapsed == on:
            return  # 幂等：resize 高频触发，状态没变绝不重排版式
        self._collapsed = on
        self.setFixedWidth(self._side_w(on))
        self._logo.setVisible(not on)
        self._brand_label.setVisible(not on)
        # 折叠态品牌区只留折叠按钮，对称边距使其近似居中
        s = self._s if self._s > 0 else 1.0
        bl = self._brand_label.parent().layout()
        m = max(6, int(round(6 * s)))
        bl.setContentsMargins(
            (max(12, int(round(12 * s))) if not on else m), 0,
            (max(12, int(round(12 * s))) if not on else m), 0)
        self._toggle_btn.setIcon(
            FluentIcon.CARE_RIGHT_SOLID if on else FluentIcon.CARE_LEFT_SOLID)
        self._toggle_btn.setToolTip("展开侧栏" if on else "收起侧栏")
        for b in self._buttons.values():
            b.set_collapsed(on)

    def _on_click(self, key):
        self.select(key)

    def select(self, key):
        if key not in self._buttons:
            return
        # 幂等守卫：switch_to() 会回调 select() 同步高亮，若不拦住就会形成
        # 「select → emit sig_changed → switch_to → select → …」的无限递归。
        if getattr(self, "_current", None) == key:
            return
        self._current = key
        for k, b in self._buttons.items():
            b.set_selected(k == key)
        self.sig_changed.emit(key)

    def clear_selection(self):
        """取消所有导航项高亮。

        给「不在侧栏里的页面」用：AUTO-MAS 编排页从总览页右上角进入，它没有
        对应的侧栏项；若不清掉高亮，侧栏会一直停在「总览」造成位置错觉。
        """
        self._current = None
        for b in self._buttons.values():
            b.set_selected(False)


class OverviewCard(CardWidget):
    """总览页的轻量状态卡：只读展示 + 一个快捷按钮。

    不自己起线程拉版本、也不重复扫进程——一律从对应 AppCard.snapshot() 读，
    保证总览页和详情页状态永远一致且不增加额外开销。按钮直接调 AppCard 的方法，
    业务逻辑保持单份，不会出现两套实现打架。
    """

    sig_open_detail = Signal(str)

    def __init__(self, app, card):
        super().__init__()
        self.app = app
        self.card = card
        self.key = app.get("key", "")
        self.setMinimumWidth(240)
        self.setCursor(Qt.PointingHandCursor)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(10)
        ic = QLabel()
        p = self._icon_path()
        if p and os.path.exists(p):
            ic.setPixmap(QPixmap(p).scaled(
                40, 40, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        ic.setFixedSize(40, 40)
        ic.setStyleSheet("background:transparent;")
        head.addWidget(ic)

        box = QVBoxLayout()
        box.setSpacing(2)
        nm = StrongBodyLabel(app.get("display", self.key))
        nm.setStyleSheet("font-size:15px; font-weight:700;")
        box.addWidget(nm)
        self.state_label = CaptionLabel("")
        box.addWidget(self.state_label)
        head.addLayout(box)
        head.addStretch(1)
        root.addLayout(head)

        self.ver_label = CaptionLabel("版本 未知")
        root.addWidget(self.ver_label)

        self.action_btn = PushButton("启动")
        self.action_btn.setFixedHeight(30)
        self.action_btn.setCursor(Qt.PointingHandCursor)
        self.action_btn.clicked.connect(self._on_action)
        root.addWidget(self.action_btn)

        self.refresh()

    def _icon_path(self):
        rel = self.app.get("icon", "")
        if not rel:
            return ""
        return rel if os.path.isabs(rel) else os.path.join(LAUNCHER_DIR, rel)

    def mouseReleaseEvent(self, e):
        self.sig_open_detail.emit(self.key)
        super().mouseReleaseEvent(e)

    def refresh(self):
        s = self.card.snapshot()
        self.ver_label.setText("版本 %s" % s["version"])
        if s["running"]:
            state, color = "● 运行中", "#8dffb0"
        elif s["installed"]:
            if s["has_update"]:
                state, color = "有新版本可用", "#ffb74d"
            else:
                state, color = "已安装", "#8dffb0"
        elif s["game_found"]:
            state, color = "检测到游戏，未装助手", "#9ec5ff"
        else:
            state, color = "未安装", "#9aa0a6"
        self.state_label.setText(state)
        self.state_label.setStyleSheet("color:%s; font-size:12px;" % color)

        if s["running"]:
            self.action_btn.setText("强制关闭")
        elif not s["installed"]:
            self.action_btn.setText("安装")
        elif s["has_update"]:
            self.action_btn.setText("更新")
        else:
            self.action_btn.setText("启动")

    def _on_action(self):
        s = self.card.snapshot()
        try:
            if s["running"]:
                self.card._on_force_stop()
            elif not s["installed"]:
                self.card.install_app()
            elif s["has_update"]:
                if getattr(self.card, "_lite", False):
                    self.card._on_lite_update()
                else:
                    self.card.open_update_dialog()
            else:
                self.card.launch_app()
        except Exception as e:
            QMessageBox.warning(self, "操作失败", str(e))
        QTimer.singleShot(800, self.refresh)


# ===== 总览页顶部：信息横幅轮播 =====
#
# 内容全部来自本地已算好的状态（AppCard.snapshot / changelog_text / APP_VERSION），
# 不发任何网络请求，所以断网、GitHub 抽风、加载失败都不会影响主页展示。
# 配色统一用「低透明度主色做底 + 主题色文字控件」，因为启动器是 Theme.AUTO，
# 跟随系统深浅主题，写死亮色底会在深色主题下把文字吃掉。

_SLIDE_PALETTES = [
    ("rgba(24,95,165,0.12)", "#185FA5"),
    ("rgba(15,110,86,0.12)", "#0F6E56"),
    ("rgba(133,79,11,0.12)", "#854F0B"),
    ("rgba(83,74,183,0.12)", "#534AB7"),
    ("rgba(153,60,29,0.12)", "#993C1D"),
]

_RELEASES_URL = "https://github.com/Gyl1219/game-launcher-hub/releases"


def _banner_newer_version(badge_text):
    """从徽章文案「可更新 v3.6.4」里取出目标版本号；不是可更新态则返回空串。"""
    t = (badge_text or "").strip()
    if not t.startswith("可更新"):
        return ""
    return t.replace("可更新", "", 1).strip()


def _banner_changelog_headline(card, target_ver):
    """从卡片已缓存的更新说明里取首行要点，取不到返回空串。

    changelog_text 的格式是「【vX.Y.Z】\\n正文」。只有标签与目标版本一致时才采信，
    否则会把别的版本的说明张冠李戴——卡片当前展示的那个版本未必是最新可更新的。
    """
    try:
        text = card.changelog_text.toPlainText()
    except Exception:
        return ""
    if not text or not text.startswith("【"):
        return ""
    head, _, body = text.partition("\n")
    tag = head.strip("【】").strip()
    if not target_ver or not tag or tag not in target_ver:
        return ""
    for line in (body or "").splitlines():
        line = line.strip()
        if line:
            return line[:60]
    return ""


# ===== 总览轮播海报 =====
# 每个 app 可在 config.json 里配 poster（图片 URL 或本地路径），作为轮播该页的背景。
# 设计原则：
#   1. 联网只是"锦上添花"——下载失败/没配/图太小，一律回落原来的纯色渐变横幅，
#      绝不出现空白或拉糊的图；
#   2. 下载走后台线程，绝不阻塞 UI；落盘到 .cache/posters/<key>.<ext>，二次启动直接用缓存；
#   3. 只在总览页刷新时按需补下载，同一 URL 不重复拉（按 URL 变了才重下）。
_POSTER_DIR = None
_POSTER_OK_KEYS = set()      # 已确认可用（本地有缓存且能解码）的 key
_POSTER_FAILED = set()       # 本轮已失败的 URL，避免每 5 秒重试刷屏
_POSTER_MIN_W = 800          # 小于此宽度视为"不是海报"（图标/缩略图），不采用


def _poster_dir():
    global _POSTER_DIR
    if _POSTER_DIR is None:
        _POSTER_DIR = os.path.join(_cache_dir(), "posters")
    return _POSTER_DIR


def _poster_cache_path(key, url):
    """缓存文件名带 URL 摘要：换海报 URL 会自动另存，不会吃到旧图。"""
    ext = ".img"
    m = re.search(r"\.(jpe?g|png|webp|bmp)(?:\?|$)", (url or "").lower())
    if m:
        ext = "." + ("jpg" if m.group(1).startswith("jp") else m.group(1))
    try:
        h = hashlib.md5((url or "").encode("utf-8")).hexdigest()[:8]
    except Exception:
        h = "x"
    return os.path.join(_poster_dir(), "%s-%s%s" % (key, h, ext))


def poster_for(key, url):
    """取该 key 的可用海报本地路径；不可用返回 ""（调用方回落到纯色横幅）。

    只查本地缓存 + 尺寸校验，不发网络请求（网络由 PosterWorker 负责）。
    """
    if not url:
        return ""
    p = _poster_cache_path(key, url)
    if not os.path.isfile(p):
        return ""
    try:
        im = QImage(p)
        if im.isNull() or im.width() < _POSTER_MIN_W:
            return ""
    except Exception:
        return ""
    _POSTER_OK_KEYS.add(key)
    return p


class PosterWorker(QThread):
    """后台补齐海报：只为「没缓存」的 key 下载一次，下完通知主线程重画。

    失败静默——海报是装饰，绝不能因为一张图下不来就报错或阻塞。
    同一 URL 失败后记入 _POSTER_FAILED，本进程内不再重试（避免 5 秒心跳狂刷）。
    """

    sig_done = Signal(str)  # key

    def __init__(self, items, parent=None):
        super().__init__(parent)
        self._items = list(items)  # [(key, url)]

    def run(self):
        for key, url in self._items:
            if not url or url in _POSTER_FAILED:
                continue
            dst = _poster_cache_path(key, url)
            if os.path.isfile(dst):
                continue
            try:
                os.makedirs(_poster_dir(), exist_ok=True)
                req = urllib.request.Request(
                    url, headers={"User-Agent": "OKLauncher/1.0"})
                with urllib.request.urlopen(req, timeout=25) as r:
                    data = r.read()
                # 只接受"够大"的图：太小的是图标/占位图，不值得当背景
                im = QImage()
                if not im.loadFromData(data):
                    _POSTER_FAILED.add(url)
                    continue
                if im.width() < _POSTER_MIN_W:
                    _POSTER_FAILED.add(url)
                    continue
                tmp = dst + ".tmp"
                with open(tmp, "wb") as f:
                    f.write(data)
                os.replace(tmp, dst)
                self.sig_done.emit(key)
            except Exception:
                _POSTER_FAILED.add(url)
                continue


# ===== AUTO-MAS 后端监督（外部监督器协议） =====
# AUTO-MAS（AGPL-3.0）作为**独立子进程**受本启动器监督：
#   · 不嵌入其 Electron GUI，只调用后端 HTTP 服务；
#   · 不改 AUTO-MAS 任何源码，只通过环境变量 + 两个 HTTP 接口交互；
#   · 用 Windows Job Object 托管进程树，杜绝主程序退出后的孤儿 python 进程。
# 契约（已在 repo/app/api/core.py 与 app/utils/supervision.py 核实）：
#   AUTO_MAS_SUPERVISED=1            开启监督模式
#   AUTO_MAS_SUPERVISED_PORT=<port>  监督器注入监听端口（缺失回退 36163）
#   GET  /api/core/health            {ready,backgroundStatus,backgroundError,
#                                     backgroundWarnings,protocol,version,commit}
#   POST /api/core/close             真正退出进程（监督模式下恒为非 dev 模式）

AUTO_MAS_KEY = "auto-mas"
AUTO_MAS_EXPECTED_VERSION = "5.9.0"
AUTO_MAS_HEALTH_PROTOCOL = 1
AUTO_MAS_HEALTH_MAX_BYTES = 64 * 1024      # 响应体上限，超过即视为异常
AUTO_MAS_CLOSE_TIMEOUT_SEC = 15            # close 后等待自然退出的秒数

# ---- Job Object 结构体（64 位实测 ELI 总大小 144 字节）----
# 必须定义在模块级：class 体内嵌套定义时，_ELI 引用 _JBLI 会 NameError
# （类体作用域彼此不可见，实测踩过）。
class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_void_p),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [(n, ctypes.c_uint64) for n in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


_KILL_ON_JOB_CLOSE = 0x2000


AUTO_MAS_VENDOR = os.path.join(LAUNCHER_DIR, "vendor", "auto-mas")


def auto_mas_paths():
    """定位 AUTO-MAS 的后端源码与解释器。

    返回 (repo_dir, python_exe)；找不到后端源码时返回 ("", "")，
    **源码在但没有可用解释器时返回 (repo, "")** —— 这两种情况给用户的
    提示完全不同（前者「没集成」、后者「缺 Python 3.12 环境」）。

    优先级：
      1) 本仓库的 vendor 副本（vendor/auto-mas，见其 NOTICE.md）——自包含，
         不依赖用户另外安装 AUTO-MAS，是集成后的正常路径；
      2) 本机独立安装的 AUTO-MAS（开发/调试用，vendor 缺失时回退）。
    """
    # 1) vendor 副本
    v_main = os.path.join(AUTO_MAS_VENDOR, "main.py")
    if os.path.isfile(v_main):
        for py in _auto_mas_python_candidates():
            if py and os.path.isfile(py):
                return AUTO_MAS_VENDOR, py
        return AUTO_MAS_VENDOR, ""
    # 2) 本机独立安装（D:\AUTO-MAS 或 launcher 同级）
    for root in (r"D:\AUTO-MAS", os.path.join(os.path.dirname(LAUNCHER_DIR), "AUTO-MAS")):
        repo = os.path.join(root, "repo")
        if not os.path.isfile(os.path.join(repo, "main.py")):
            continue
        for py in _auto_mas_python_candidates(root):
            if py and os.path.isfile(py):
                return repo, py
        return repo, ""
    return "", ""


def _auto_mas_python_candidates(root=None):
    """候选解释器：AUTO-MAS 自带的优先（版本锁 3.12.x），其次当前解释器。

    AUTO-MAS 依赖较重且锁 Python 3.12，用它自带解释器最稳；
    独立安装缺失时才回退到启动器自身的解释器（可能版本不符，会走优雅降级）。

    ⚠ **打包版（frozen）绝不能回落到 `sys.executable`**：onefile 打包后它就是
    启动器自己的 `game-launcher-hub.exe`，拿它去 `Popen([exe, main.py])` 会
    再开一个启动器窗口（或直接报参数错），而不是拉起后端。打包版没有随包
    Python（AUTO-MAS 自带环境实测 449 MB，不可能塞进 112 MB 的单文件 exe），
    所以这条路径必须老老实实返回「没有可用解释器」，由界面降级提示。
    """
    cands = []
    if root:
        cands.append(os.path.join(root, "environment", "python", "python.exe"))
    cands.append(r"D:\AUTO-MAS\environment\python\python.exe")
    if not getattr(sys, "frozen", False):
        cands.append(sys.executable)
    return cands


def auto_mas_desktop_exe():
    """定位 AUTO-MAS 桌面版（Electron 主程序），找不到返回 ""。

    顺序：config.json 的 auto_mas_desktop（用户显式指定）>
    install_root/AUTO-MAS/AUTO-MAS.exe > D:/AUTO-MAS/AUTO-MAS.exe。
    """
    cands = []
    cfg = _load_cfg_safe()
    own = (cfg.get("auto_mas_desktop") or "").strip()
    if own:
        cands.append(own)
    root = str(cfg.get("install_root") or "").strip()
    if root:
        cands.append(os.path.join(root.replace("/", os.sep),
                                  "AUTO-MAS", "AUTO-MAS.exe"))
    cands.append(r"D:\AUTO-MAS\AUTO-MAS.exe")
    for p in cands:
        try:
            if p and os.path.isfile(p):
                return p
        except Exception:
            continue
    return ""


def _free_port():
    """取一个空闲的本机端口给后端监听（避免与已装正式版 36163 抢占）。"""
    try:
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        p = s.getsockname()[1]
        s.close()
        return p
    except Exception:
        return 0


class ServiceWorker(QThread):
    """AUTO-MAS 后端监督线程：拉起 → 健康检查 → 优雅关闭 → 兜底杀进程树。

    【Qt 铁律】run() 里只做子进程/HTTP/纯逻辑，绝不触碰任何 QWidget。
    状态通过 Signal 回主线程，由 UI 层（尚未实现）消费。

    本类只负责「进程与协议」，不含任何界面代码——按交接文档要求，
    最小可验证切片阶段先不碰 UI。
    """

    # (state, detail)：state ∈ starting/ready/failed/stopped
    sig_state = Signal(str, str)

    def __init__(self, repo_dir, python_exe, workdir, parent=None):
        super().__init__(parent)
        self._repo = repo_dir
        self._py = python_exe
        self._workdir = workdir
        self._proc = None
        self._port = 0
        self._job = None
        self._stop = False
        self._health = None

    # ---------- Job Object：托管进程树，防孤儿 ----------
    # KILL_ON_JOB_CLOSE：Job 句柄关闭即终止组内所有进程。
    # 结构体定义在模块级（类体内互相引用会 NameError）。
    # 之前用 112 字节 buffer + 偏移 40 是拍脑袋写的，SetInformationJobObject
    # 一直静默失败——防孤儿实际全靠 close 接口，这是隐患，已改真结构体。

    def _attach_job(self, pid):
        """把子进程挂进 Job Object，主进程消失时系统自动结束整棵进程树。"""
        try:
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateJobObjectW.restype = wintypes.HANDLE
            k32.OpenProcess.restype = wintypes.HANDLE
            job = k32.CreateJobObjectW(None, None)
            if not job:
                return None
            eli = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            eli.BasicLimitInformation.LimitFlags = _KILL_ON_JOB_CLOSE
            ok = k32.SetInformationJobObject(
                job, 9,  # JobObjectExtendedLimitInformation
                ctypes.byref(eli), ctypes.sizeof(eli))
            if not ok:
                k32.CloseHandle(job)
                return None
            hproc = k32.OpenProcess(0x1F0FFF, False, pid)
            if not hproc:
                k32.CloseHandle(job)
                return None
            if not k32.AssignProcessToJobObject(job, hproc):
                k32.CloseHandle(hproc)
                k32.CloseHandle(job)
                return None
            k32.CloseHandle(hproc)
            return job
        except Exception:
            return None

    def _close_job(self):
        if self._job:
            try:
                ctypes.windll.kernel32.CloseHandle(self._job)
            except Exception:
                pass
            self._job = None

    # ---------- HTTP 交互 ----------
    def _url(self, path):
        return "http://127.0.0.1:%d%s" % (self._port, path)

    def _get_health(self, timeout=3):
        """拉一次 health；返回 dict 或 None。响应体超 64KiB 直接判异常。"""
        try:
            with urllib.request.urlopen(self._url("/api/core/health"),
                                        timeout=timeout) as r:
                body = r.read(AUTO_MAS_HEALTH_MAX_BYTES + 1)
            if len(body) > AUTO_MAS_HEALTH_MAX_BYTES:
                return None
            return json.loads(body.decode("utf-8", "replace"))
        except Exception:
            return None

    def _post_close(self):
        try:
            req = urllib.request.Request(
                self._url("/api/core/close"), data=b"{}", method="POST",
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=8) as r:
                return r.status == 200
        except Exception:
            return False

    # ---------- 主流程 ----------
    def request_stop(self):
        """主线程调用：请求优雅停止（非阻塞）。"""
        self._stop = True

    def run(self):
        if not (self._repo and self._py and os.path.isfile(
                os.path.join(self._repo, "main.py"))):
            self.sig_state.emit("failed", "找不到 AUTO-MAS 后端源码")
            return

        self._port = _free_port()
        if not self._port:
            self.sig_state.emit("failed", "无法分配监听端口")
            return

        env = dict(os.environ)
        env.update({
            "AUTO_MAS_SUPERVISED": "1",
            "AUTO_MAS_SUPERVISED_PORT": str(self._port),
            "AUTO_MAS_EXPECTED_VERSION": AUTO_MAS_EXPECTED_VERSION,
        })
        # main.py 会自行清理，但宿主侧也摘一遍更安全
        for k in ("VIRTUAL_ENV", "UV", "UV_PROJECT_ENVIRONMENT",
                  "UV_RUN_RECURSION_DEPTH"):
            env.pop(k, None)

        try:
            os.makedirs(self._workdir, exist_ok=True)
            # CREATE_NO_WINDOW 必加：后端 python.exe 是控制台程序，启动器自身
            # 跑在 pythonw（无控制台）下，不加这个标志 Windows 会给它弹一个
            # 黑色控制台窗口（用户实机所见「点启动弹个黑窗」）。
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            self._proc = subprocess.Popen(
                [self._py, os.path.join(self._repo, "main.py")],
                cwd=self._workdir, env=env,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=flags,
            )
        except Exception as e:
            self.sig_state.emit("failed", "拉起后端失败：%s" % e)
            return

        # 受监督时工作目录由监督器决定，不能 chdir 进 repo（main.py 约定）
        self._job = self._attach_job(self._proc.pid)
        self.sig_state.emit("starting", "端口 %d，pid %d" % (self._port, self._proc.pid))

        # 等待就绪
        h = None
        end = time.time() + 90
        while time.time() < end and not self._stop:
            if self._proc.poll() is not None:
                self.sig_state.emit("failed", "后端提前退出，rc=%s" % self._proc.returncode)
                self._close_job()
                return
            h = self._get_health()
            if h is not None:
                break
            time.sleep(1)

        if h is None:
            self.sig_state.emit("failed", "健康检查超时")
            self._terminate()
            return

        # 校验协议版本
        if h.get("protocol") != AUTO_MAS_HEALTH_PROTOCOL:
            self.sig_state.emit(
                "failed", "协议版本不兼容：后端 %s，期望 %s"
                % (h.get("protocol"), AUTO_MAS_HEALTH_PROTOCOL))
            self._stop_backend()
            return
        if h.get("ready") is not True:
            self.sig_state.emit("failed", "后端未就绪：%s" % (h.get("backgroundError") or "未知"))
            self._stop_backend()
            return

        self._health = h
        warn = h.get("backgroundWarnings") or []
        detail = "v%s" % h.get("version", "?")
        if warn:
            detail += "，警告 %d 项" % len(warn)
        self.sig_state.emit("ready", detail)

        # 保持运行，直到请求停止或进程意外退出
        while not self._stop:
            if self._proc.poll() is not None:
                self.sig_state.emit("stopped", "后端自行退出")
                self._close_job()
                return
            time.sleep(1)

        self._stop_backend()
        self.sig_state.emit("stopped", "已优雅关闭")

    def _stop_backend(self):
        """优雅关闭：先 close 接口，超时再强杀进程树。"""
        try:
            if self._proc is None or self._proc.poll() is not None:
                self._close_job()
                return
            self._post_close()
            try:
                self._proc.wait(timeout=AUTO_MAS_CLOSE_TIMEOUT_SEC)
            except Exception:
                pass
            if self._proc.poll() is None:
                self._terminate()
        except Exception:
            pass
        self._close_job()

    def _terminate(self):
        """兜底：强杀整棵进程树（Job Object 会连带子进程）。"""
        try:
            if self._proc is not None and self._proc.poll() is None:
                subprocess.run(["taskkill", "/PID", str(self._proc.pid), "/F", "/T"],
                               capture_output=True, timeout=15)
        except Exception:
            try:
                self._proc.kill()
            except Exception:
                pass
        self._close_job()


# ===== TapTap 当前版本宣传图（轮播用）=====
# 给正式助手配 taptap_id，后台按商店 update_date 拉当前 banner 主图，缓存到
# .cache/posters/<key>-tt.jpg；商店更新（update_date 变）就换新图。拉不到回落
# config 里手配的 poster，再不行走渐变。
_TT_XUA = "V=1&PN=WebApp&LANG=zh_CN&VN_CODE=102&LOC=CN&PLT=PC&DS=Android"
_TT_TTL = 6 * 3600


def _tt_meta_path():
    return os.path.join(_cache_dir(), "taptap_meta.json")


def _tt_poster_path(key):
    return os.path.join(_poster_dir(), "%s-tt.jpg" % (key or "x"))


def _taptap_detail(app_id):
    """拉 TapTap 应用详情（banner/whatsnew/update_date）。失败返回 None。"""
    aid = str(app_id or "").strip()
    if not aid:
        return None
    try:
        url = "https://www.taptap.cn/webapiv2/app/v2/detail-by-id/%s" % aid
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0", "X-UA": _TT_XUA,
            "Referer": "https://www.taptap.cn/"})
        with urllib.request.urlopen(req, timeout=15) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
        data = d.get("data") if isinstance(d, dict) else None
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _sync_taptap_posters(apps):
    """按 taptap_id 更新各助手当前 banner 图；返回是否有更新。"""
    meta = _load_json(_tt_meta_path())
    if not isinstance(meta, dict):
        meta = {}
    now = time.time()
    changed = False
    for app in (apps or []):
        if not isinstance(app, dict) or app.get("reserved"):
            continue
        tid = str(app.get("taptap_id") or "").strip()
        if not tid:
            continue
        key = app.get("key", "") or tid
        prev = meta.get(key) if isinstance(meta.get(key), dict) else {}
        if now - float(prev.get("fetched_at") or 0) < _TT_TTL \
                and os.path.exists(_tt_poster_path(key)):
            continue
        data = _taptap_detail(tid)
        if not data:
            meta[key] = {"update_date": prev.get("update_date"), "fetched_at": now}
            continue
        upd = str(data.get("update_date") or "")
        if upd and upd == str(prev.get("update_date") or "") \
                and os.path.exists(_tt_poster_path(key)):
            meta[key] = {"update_date": upd, "fetched_at": now}
            continue
        banner = data.get("banner") or {}
        img = ""
        if isinstance(banner, dict):
            img = (banner.get("original_url") or banner.get("large_url")
                   or banner.get("url") or "")
        ok = False
        if img:
            try:
                req = urllib.request.Request(img, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=20) as r:
                    raw = r.read()
                if raw and len(raw) >= 1000:
                    os.makedirs(_poster_dir(), exist_ok=True)
                    with open(_tt_poster_path(key), "wb") as f:
                        f.write(raw)
                    ok = True
            except Exception:
                pass
        meta[key] = {"update_date": upd, "fetched_at": now}
        if ok:
            changed = True
    try:
        _save_json(_tt_meta_path(), meta)
    except Exception:
        pass
    return changed


# ===== SRA 当前版本活动/版本图（轮播优先图源）=====
# 第三方公开源 starrailassistant.top/api/v1/activity/<game>.json，返回
# {version, versionName, startTime, endTime, cover, activities[]}；按 version
# 变就换图。覆盖主流游戏（原神/星铁/绝区零/鸣潮/异环/终末地/明日方舟/碧蓝档案/
# 战双/无限暖暖等）。SRA 没有的游戏回落 TapTap，再回落 config poster。
_SRA_ACTIVITY_BASE = "https://starrailassistant.top/api/v1/activity"
_SRA_TTL = 6 * 3600


def _sra_meta_path():
    return os.path.join(_cache_dir(), "sra_meta.json")


def _sra_poster_path(key):
    return os.path.join(_poster_dir(), "%s-sra.jpg" % (key or "x"))


def _fetch_sra_activity(code):
    code = str(code or "").strip()
    if not code:
        return None
    try:
        url = "%s/%s.json" % (_SRA_ACTIVITY_BASE, code)
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
        return d if isinstance(d, dict) else None
    except Exception:
        return None


def _sync_sra_posters(apps):
    meta = _load_json(_sra_meta_path())
    if not isinstance(meta, dict):
        meta = {}
    now = time.time()
    changed = False
    for app in (apps or []):
        if not isinstance(app, dict) or app.get("reserved"):
            continue
        code = str(app.get("sra_game") or "").strip()
        if not code:
            continue
        key = app.get("key", "") or code
        prev = meta.get(key) if isinstance(meta.get(key), dict) else {}
        if now - float(prev.get("fetched_at") or 0) < _SRA_TTL \
                and os.path.exists(_sra_poster_path(key)):
            continue
        d = _fetch_sra_activity(code)
        if not d:
            meta[key] = {"version": prev.get("version"), "fetched_at": now}
            continue
        ver = str(d.get("version") or "")
        vname = str(d.get("versionName") or "")
        if ver and ver == str(prev.get("version") or "") \
                and os.path.exists(_sra_poster_path(key)):
            meta[key] = {"version": ver, "version_name": vname, "fetched_at": now}
            continue
        img = str(d.get("cover") or "")
        ok = False
        if img:
            try:
                req = urllib.request.Request(img, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=20) as r:
                    raw = r.read()
                if raw and len(raw) >= 1000:
                    os.makedirs(_poster_dir(), exist_ok=True)
                    with open(_sra_poster_path(key), "wb") as f:
                        f.write(raw)
                    ok = True
            except Exception:
                pass
        meta[key] = {"version": ver, "version_name": vname, "fetched_at": now}
        if ok:
            changed = True
    try:
        _save_json(_sra_meta_path(), meta)
    except Exception:
        pass
    return changed


def _poster_usable(path):
    """文件存在且宽度 >= _POSTER_MIN_W（够当横幅背景）才算可用。"""
    try:
        if path and os.path.exists(path) and os.path.getsize(path) > 0:
            pm = QPixmap(path)
            return (not pm.isNull()) and pm.width() >= _POSTER_MIN_W
    except Exception:
        pass
    return False


def _banner_poster_for(app):
    """轮播用图三级兜底：SRA 当前版本 cover -> TapTap 商店图 -> config poster。

    每级都要求宽度够（>= _POSTER_MIN_W），太小的图（如 768 宽的 SRA 小图）跳过、
    落到下一级，避免 _BannerSlide 拒用后退成黑底。
    """
    if not isinstance(app, dict):
        return ""
    key = app.get("key", "")
    if str(app.get("sra_game") or "").strip():
        p = _sra_poster_path(key)
        if _poster_usable(p):
            return p
    if str(app.get("taptap_id") or "").strip():
        p = _tt_poster_path(key)
        if _poster_usable(p):
            return p
    return poster_for(key, app.get("poster", ""))


def build_banner_slides(apps, cards, max_slides=6):
    """按本地状态构造轮播条目：可更新 > 未安装 > 启动器自身发版。

    只读已算好的状态、不发网络请求。启动器自身那条恒在，保证永远有内容可展示。
    """
    slides = []
    for app in apps:
        key = app.get("key", "")
        # 预约条目没有卡片、也不能安装：必须跳过，否则会被下面的「未安装」分支
        # 判成「尚未安装 / 去安装」，还会把启动器自身那条挤出 max_slides
        if app.get("reserved"):
            continue
        card = cards.get(key)
        if card is None:
            continue
        try:
            snap = card.snapshot()
        except Exception:
            continue
        name = app.get("display", key)
        # 海报：本地缓存可用才带，否则留空（横幅回落纯色渐变）
        poster = _banner_poster_for(app)
        if snap.get("has_update"):
            ver = _banner_newer_version(snap.get("badge", ""))
            slides.append({
                "key": key, "name": name, "icon": app.get("icon", ""),
                "poster": poster,
                "title": ("可更新到 %s" % ver) if ver else "有新版本可用",
                "summary": (_banner_changelog_headline(card, ver)
                            or "有更新可用，前往详情页查看完整更新说明。"),
                "action": "去更新", "target": key, "url": "",
            })
        elif not snap.get("installed") and not snap.get("host_ready"):
            slides.append({
                "key": key, "name": name, "icon": app.get("icon", ""),
                "poster": poster,
                "title": "尚未安装",
                "summary": "可在详情页一键安装，下载支持暂停与取消。",
                "action": "去安装", "target": key, "url": "",
            })
        elif poster:
            # 已装且最新：有海报也进轮播，展示当前版本（这才是「游戏当前版本
            # 宣传海报」的本意——原来只放待办事项，配了海报的已装助手反而看不见）
            ver = (snap.get("version") or "").strip()
            slides.append({
                "key": key, "name": name, "icon": app.get("icon", ""),
                "poster": poster,
                "title": ("当前版本 %s" % ver) if ver else "已安装",
                "summary": "已是最新版本，点此查看详情或启动。",
                "action": "去启动", "target": key, "url": "",
            })
    # 原「启动器自身」条目已移除：轮播定位是「展示各游戏当前版本海报」，
    # 混一条启动器自身的广告位不搭（用户要求）。空态由 _rebuild 兜底：
    # slides 为空时隐藏轮播并停定时器，不会留下空白框。
    return slides[:max_slides]


def _blur_pixmap(pm, radius=20):
    """高斯模糊一张 QPixmap（用 Qt 自带 QGraphicsBlurEffect，零新依赖）。

    离屏场景渲染：把图放进 QGraphicsScene → 挂模糊特效 → render 回 QPixmap。
    失败时原样返回（宁可没模糊，也不能因为特效不可用而画不出背景）。
    """
    try:
        scene = QGraphicsScene()
        item = QGraphicsPixmapItem(pm)
        blur = QGraphicsBlurEffect()
        blur.setBlurRadius(radius)
        blur.setBlurHints(QGraphicsBlurEffect.QualityHint)
        item.setGraphicsEffect(blur)
        scene.addItem(item)
        out = QPixmap(pm.size())
        out.fill(Qt.transparent)
        painter = QPainter(out)
        scene.render(painter, QRectF(out.rect()), QRectF(pm.rect()))
        painter.end()
        return out if not out.isNull() else pm
    except Exception:
        return pm


# ===== 动效基础（参考 Meta Astryx 的 motion 规范，Qt 版）=====
def _reduce_motion():
    """系统「显示动画」关闭时返回 True（无障碍：减少动态效果）。"""
    try:
        import ctypes
        enabled = ctypes.c_int(1)
        ok = ctypes.windll.user32.SystemParametersInfoW(
            0x1042, 0, ctypes.byref(enabled), 0)  # SPI_GETCLIENTAREAANIMATION
        if ok:
            return not bool(enabled.value)
    except Exception:
        pass
    return False


class _Motion(object):
    """时长 + 缓动 token（曲线抄 magpie：cubic-bezier(.23,1,.32,1) ≈ OutQuint）。

    小反馈快、大面板慢；入场/位移用利落的减速曲线，退场加速；全程无过冲。
    """
    FAST = 130      # 按压/悬停等本地反馈
    MEDIUM = 200    # 弹层/切换等中等变化
    SLOW = 300      # 入场/展开/大面板

    @staticmethod
    def ease(kind):
        from PySide6.QtCore import QEasingCurve
        return {"entrance": QEasingCurve.Type.OutQuint,
                "move": QEasingCurve.Type.OutQuint,
                "exit": QEasingCurve.Type.InCubic}.get(
                    kind, QEasingCurve.Type.OutQuint)


_MOTION = _Motion


def _motion_allowed():
    return not _reduce_motion()


def _fade_widget(w, dur_ms=200, start=0.0, end=1.0, delay_ms=0):
    """给控件做一次透明度淡入（Qt 版）。关闭动画/离屏/减少动效时跳过。

    延迟用「暂停 + 动画」的顺序组，整组挂在控件 w 上：控件若被删（榜单重建），
    整组随之销毁，不会出现「动画对象已删除还去 start」的崩溃。
    """
    if w is None or os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        return
    if not _motion_allowed():
        return
    try:
        from PySide6.QtWidgets import QGraphicsOpacityEffect
        from PySide6.QtCore import (QPropertyAnimation, QAbstractAnimation,
                                    QSequentialAnimationGroup)
        eff = QGraphicsOpacityEffect(w)
        eff.setOpacity(float(start))
        w.setGraphicsEffect(eff)
        anim = QPropertyAnimation(eff, b"opacity")
        anim.setDuration(int(dur_ms))
        anim.setStartValue(float(start))
        anim.setEndValue(float(end))
        anim.setEasingCurve(_MOTION.ease("entrance"))

        def _done():
            try:
                w.setGraphicsEffect(None)
            except Exception:
                pass

        anim.finished.connect(_done)
        if delay_ms and delay_ms > 0:
            grp = QSequentialAnimationGroup(w)
            grp.addPause(int(delay_ms))   # addPause 收的是毫秒数（int），不是 QPauseAnimation
            grp.addAnimation(anim)
            setattr(w, "_motion_group", grp)  # 保引用；随 w 生命周期
            grp.start(QAbstractAnimation.DeleteWhenStopped)
        else:
            setattr(w, "_motion_anim", anim)  # 保引用防被回收
            anim.start(QAbstractAnimation.DeleteWhenStopped)
    except Exception:
        # 任何意外都别让控件卡在透明的 0 透明度上
        try:
            w.setGraphicsEffect(None)
        except Exception:
            pass


_PRESS_OVERLAYS = []


class _PressFeedback(QObject):
    """按下时在被按表面叠一层很淡的遮罩（松开/离开消失），禁用态不响应。"""

    def __init__(self, target):
        super().__init__(target)
        self._t = target
        self._ov = None
        try:
            from PySide6.QtWidgets import QWidget
            ov = QWidget(target)
            ov.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            ov.setObjectName("pressOverlay")
            ov.setStyleSheet("#pressOverlay{background-color:rgba(255,255,255,0.10);"
                             "border-radius:6px;}")
            ov.hide()
            self._ov = ov
        except Exception:
            self._ov = None
        try:
            target.installEventFilter(self)
        except Exception:
            pass

    def eventFilter(self, obj, ev):
        try:
            t = ev.type()
            if t == QEvent.Type.Resize and self._ov is not None:
                self._ov.setGeometry(obj.rect())
            elif t == QEvent.Type.MouseButtonPress and ev.button() == Qt.LeftButton:
                if self._ov is not None and obj.isEnabled():
                    self._ov.setGeometry(obj.rect())
                    self._ov.show()
                    self._ov.raise_()
            elif t in (QEvent.Type.MouseButtonRelease, QEvent.Type.Leave,
                       QEvent.Type.Hide):
                if self._ov is not None:
                    self._ov.hide()
        except Exception:
            pass
        return False


def _install_press_feedback(widget):
    try:
        _PRESS_OVERLAYS.append(_PressFeedback(widget))
    except Exception:
        pass


class _Skeleton(QWidget):
    """加载态骨架：几条圆角占位条 + 横扫高光（reduced-motion/离屏时静止）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._phase = 0.0
        self.setMinimumHeight(70)
        self._timer = None

    def showEvent(self, e):
        self._maybe_start()
        super().showEvent(e)

    def hideEvent(self, e):
        try:
            if self._timer is not None:
                self._timer.stop()
                self._timer = None
        except Exception:
            pass
        super().hideEvent(e)

    def _maybe_start(self):
        if self._timer is not None:
            return
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen" or not _motion_allowed():
            return
        try:
            from PySide6.QtCore import QTimer
            self._timer = QTimer(self)
            self._timer.setInterval(40)
            self._timer.timeout.connect(self._tick)
            self._timer.start()
        except Exception:
            self._timer = None

    def _tick(self):
        self._phase = (self._phase + 0.05) % 1.0
        self.update()

    def paintEvent(self, e):
        try:
            from PySide6.QtGui import QPainter, QColor, QLinearGradient
            p = QPainter(self)
            p.setRenderHint(QPainter.Antialiasing, True)
            w = max(1, self.width())
            base = QColor(255, 255, 255, 20)
            hi = QColor(255, 255, 255, 60)
            y, bh, gap = 4, 12, 8
            for r in (1.0, 0.86, 0.7, 0.52):
                bw = max(6, int((w - 8) * r))
                p.setPen(Qt.NoPen)
                p.setBrush(base)
                p.drawRoundedRect(2, y, bw, bh, 6, 6)
                g = QLinearGradient(0, 0, bw, 0)
                s = self._phase
                g.setColorAt(0.0, QColor(255, 255, 255, 0))
                g.setColorAt(min(1.0, max(0.0, s - 0.12)), QColor(255, 255, 255, 0))
                g.setColorAt(min(1.0, max(0.0, s)), hi)
                g.setColorAt(min(1.0, s + 0.12), QColor(255, 255, 255, 0))
                g.setColorAt(1.0, QColor(255, 255, 255, 0))
                p.setBrush(g)
                p.drawRoundedRect(2, y, bw, bh, 6, 6)
                y += bh + gap
            p.end()
        except Exception:
            pass


class _BannerSlide(QWidget):
    """单张横幅：海报作背景（无图时纯色渐变）+ 图标 / 名称 / 大字标题 / 要点 / 按钮。

    有海报时：整块铺满裁切（Cover），左侧压一层从深到透的渐变蒙版，
    保证白字在任何图上都能读清——这是所有游戏平台横幅的通用做法。
    整块可点，与原来一致。
    """

    def __init__(self, data, palette, on_activate):
        super().__init__()
        self._on_activate = on_activate
        self._bg, self._accent = palette
        self._poster = ""
        p = data.get("poster", "") or ""
        if p and os.path.exists(p):
            pm = QPixmap(p)
            if not pm.isNull() and pm.width() >= _POSTER_MIN_W:
                self._poster = p
        self.setCursor(Qt.PointingHandCursor)
        self._bg_cache = {}   # (poster, w, h) -> 模糊底缓存，避免每次重绘都跑高斯模糊
        # 有海报时底色交给 paintEvent 画，不能用样式表铺底色盖住图
        self.setStyleSheet(
            "QWidget{background-color:%s;border-radius:8px;}" % self._bg
            if not self._poster else "QWidget{border-radius:8px;}")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 14, 18, 14)
        lay.setSpacing(6)

        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(self._icon(data, self._accent))
        nm = StrongBodyLabel(data.get("name", ""))
        nm.setStyleSheet("font-size:14px; font-weight:600;")
        head.addWidget(nm)
        head.addStretch(1)
        lay.addLayout(head)

        t = StrongBodyLabel(data.get("title", ""))
        t.setStyleSheet("font-size:16px; font-weight:600;")
        lay.addWidget(t)

        s = CaptionLabel(data.get("summary", ""))
        s.setWordWrap(True)
        lay.addWidget(s)
        lay.addStretch(1)

        row = QHBoxLayout()
        btn = PushButton(data.get("action", "查看"))
        btn.setFixedHeight(30)
        btn.setCursor(Qt.PointingHandCursor)
        btn.clicked.connect(self._activate)
        row.addWidget(btn)
        row.addStretch(1)
        lay.addLayout(row)

    def _icon(self, data, accent):
        lab = QLabel()
        lab.setFixedSize(38, 38)
        lab.setAlignment(Qt.AlignCenter)
        rel = (data.get("icon") or "")
        p = rel if os.path.isabs(rel) else os.path.join(LAUNCHER_DIR, rel)
        try:
            if p and os.path.exists(p):
                lab.setPixmap(QPixmap(p).scaled(
                    38, 38, Qt.KeepAspectRatio, Qt.SmoothTransformation))
                lab.setStyleSheet("background:transparent;")
                return lab
        except Exception:
            pass
        lab.setText((data.get("name", "") or "?")[:2])
        lab.setStyleSheet(
            "background-color:%s; color:#ffffff; border-radius:8px; "
            "font-weight:600;" % accent)
        return lab

    def paintEvent(self, e):
        """画海报背景：**完整显示**海报（不裁人）+ 两侧模糊补边 + 左侧渐变蒙版。

        为什么不用 Cover：海报是 16:9（1920x1080），横幅是 ~3:1 的横条。
        Cover 必须在"保留中间一条"和"切掉上下"之间二选一，全屏时等于把
        人物头部直接裁掉（用户实测）。改用 Contain + 同图放大模糊铺底：
        画面一个像素不少，两侧空白由同色系模糊填满，视觉上仍是整块横幅
        ——这也是 B站/Steam 横幅的通用做法。
        """
        if not self._poster:
            super().paintEvent(e)
            return
        pm = QPixmap(self._poster)
        if pm.isNull():
            super().paintEvent(e)
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        p.setClipPath(self._rounded())
        w, h = self.width(), self.height()
        sw, sh = pm.width(), pm.height()
        if sw <= 0 or sh <= 0 or w <= 0 or h <= 0:
            p.end()
            return

        # ① 打底：同图放大铺满 + 真高斯模糊 —— 两侧是同色系的柔光，不是生硬的放大局部
        cover = max(w / float(sw), h / float(sh))
        bw, bh = max(1, int(sw * cover)), max(1, int(sh * cover))
        key = (self._poster, w, h)
        bg = self._bg_cache.get(key) if self._bg_cache else None
        if bg is None or bg.isNull():
            base = pm.scaled(bw, bh, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            bg = _blur_pixmap(base, radius=max(8, min(40, bw // 40)))
            # 只留最近一张，避免反复 resize 时无限堆积
            self._bg_cache = {key: bg}
        p.drawPixmap((w - bg.width()) // 2, (h - bg.height()) // 2, bg)

        # ② 主体：完整显示（Contain），居中，绝不裁切画面内容
        fit = min(w / float(sw), h / float(sh))
        fw, fh = max(1, int(sw * fit)), max(1, int(sh * fit))
        front = pm.scaled(fw, fh, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        fx, fy = (w - fw) // 2, (h - fh) // 2
        # 主体左右两侧轻微压暗，让中间画面更聚焦（模糊底本身已够柔，不必太重）
        if fx > 0:
            p.fillRect(0, 0, fx, h, QColor(0, 0, 0, 55))
        if fx + fw < w:
            p.fillRect(fx + fw, 0, w - (fx + fw), h, QColor(0, 0, 0, 55))
        p.drawPixmap(fx, fy, front)

        # ③ 左侧渐变蒙版：保证叠在上面的白字任何画面下都读得清
        g = QLinearGradient(0, 0, w, 0)
        g.setColorAt(0.0, QColor(0, 0, 0, 205))
        g.setColorAt(0.55, QColor(0, 0, 0, 120))
        g.setColorAt(1.0, QColor(0, 0, 0, 40))
        p.fillRect(0, 0, w, h, g)
        p.end()

    def _rounded(self):
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()), 8, 8)
        return path

    def _activate(self):
        if self._on_activate is not None:
            self._on_activate()

    def mouseReleaseEvent(self, e):
        self._activate()
        super().mouseReleaseEvent(e)


class BannerCarousel(QWidget):
    """横幅轮播容器：自动播放、悬停暂停、圆点与箭头切换。

    只在条目内容**真的变化**时才重建（按 key+title+summary 签名比对），否则总览页
    每 5 秒刷新会把轮播位置和计时器不断重置，视觉上永远停在第一张。
    """

    sig_open_detail = Signal(str)

    INTERVAL_MS = 6000

    def __init__(self, parent=None):
        super().__init__(parent)
        self._slides = []
        self._dots = []
        self._index = 0
        self._hovered = False
        self._signature = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        self.stack = QStackedWidget()
        # 高度不再写死：由 _apply_ratio() 按宽度算，锁定横幅宽高比。
        # 原来写死 190 的后果——窗口变宽时只有宽度涨、高度不动，
        # 宽高比从 2.8 一路变到 3.7，Cover 裁切把海报主体切没了。
        self.stack.setMinimumHeight(150)
        root.addWidget(self.stack, stretch=1)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.dots_box = QHBoxLayout()
        self.dots_box.setSpacing(6)
        bar.addLayout(self.dots_box)
        bar.addStretch(1)
        self.prev_btn = PushButton("‹")
        self.next_btn = PushButton("›")
        for b in (self.prev_btn, self.next_btn):
            b.setFixedSize(28, 28)
            b.setCursor(Qt.PointingHandCursor)
        self.prev_btn.clicked.connect(lambda: self._go(self._index - 1))
        self.next_btn.clicked.connect(lambda: self._go(self._index + 1))
        bar.addWidget(self.prev_btn)
        bar.addWidget(self.next_btn)
        root.addLayout(bar)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._auto_next)
        self.timer.start(self.INTERVAL_MS)
        self.setVisible(False)

    # 横幅宽高比：宽度 / 高度。2.4 是折中——越接近海报自身的 16:9(1.78)，
    # 两侧模糊补边越窄、画面越大；但太高会把下方卡片挤到看不见。
    RATIO = 2.4
    # 下限防超窄窗压成一条；上限放宽到 520，别把全屏比例又卡成固定值
    # （上一版上限 330 导致全屏实际比例 4:1，是"头看不到"的主因之一）
    MIN_H = 150
    MAX_H = 520

    def _apply_ratio(self):
        """按当前宽度锁定横幅高度 —— 保证海报 Cover 裁切比例恒定。

        宽度变化时若高度不跟着变，宽高比会漂移，同一张海报在宽窗口下
        被裁成"中间一条"、主体丢失。这里统一按 RATIO 反推高度并设固定值，
        让 paintEvent 里的 Cover 计算始终面对同一个比例。
        """
        w = self.width()
        if w <= 0:
            return
        h = int(round(w / self.RATIO))
        h = max(self.MIN_H, min(self.MAX_H, h))
        if self.stack.height() != h:
            self.stack.setFixedHeight(h)

    def resizeEvent(self, e):
        self._apply_ratio()
        super().resizeEvent(e)

    def set_slides(self, slides):
        """设置条目。内容没变则原样返回 False（避免无谓重建）。"""
        # poster 必须进签名：海报是后台异步补的，若不计入，图下好了也不会重建
        sig = tuple((s.get("key", ""), s.get("title", ""), s.get("summary", ""),
                     s.get("poster", "")) for s in slides)
        if sig == self._signature:
            return False
        self._signature = sig
        self._slides = list(slides)
        self._rebuild()
        return True

    def _rebuild(self):
        while self.stack.count():
            w = self.stack.widget(0)
            self.stack.removeWidget(w)
            w.deleteLater()
        while self.dots_box.count():
            it = self.dots_box.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()
        self._dots = []
        if not self._slides:
            self.setVisible(False)
            self.timer.stop()
            return
        for i, data in enumerate(self._slides):
            pal = _SLIDE_PALETTES[i % len(_SLIDE_PALETTES)]
            self.stack.addWidget(
                _BannerSlide(data, pal, lambda d=data: self._activate(d)))
            dot = QPushButton("")
            dot.setFixedSize(8, 8)
            dot.setCursor(Qt.PointingHandCursor)
            dot.clicked.connect(lambda _=False, k=i: self._go(k))
            self.dots_box.addWidget(dot)
            self._dots.append(dot)
        if self._index >= len(self._slides):
            self._index = 0
        self.stack.setCurrentIndex(self._index)
        self._update_dots()
        self.setVisible(True)
        self._apply_ratio()   # 建完条目立刻按宽度定一次高度
        if not self.timer.isActive():
            self.timer.start(self.INTERVAL_MS)

    def _go(self, idx):
        if not self._slides:
            return
        self._index = idx % len(self._slides)
        self.stack.setCurrentIndex(self._index)
        self._update_dots()
        try:
            cur = self.stack.currentWidget()
            if cur is not None:
                _fade_widget(cur, _MOTION.MEDIUM, 0.0, 1.0)  # 切换淡入
        except Exception:
            pass
        if self.timer.isActive():
            self.timer.start(self.INTERVAL_MS)

    def _auto_next(self):
        if self._hovered or not self._slides:
            return
        self._go(self._index + 1)

    def _update_dots(self):
        accent = _SLIDE_PALETTES[self._index % len(_SLIDE_PALETTES)][1]
        for i, d in enumerate(self._dots):
            on = (i == self._index)
            d.setStyleSheet(
                "QPushButton{background-color:%s; border:none; border-radius:4px;}"
                % (accent if on else "rgba(128,128,128,0.35)"))

    def _activate(self, data):
        url = (data.get("url") or "").strip()
        if url:
            try:
                QDesktopServices.openUrl(QUrl(url))
            except Exception:
                pass
            return
        target = (data.get("target") or "").strip()
        if target:
            self.sig_open_detail.emit(target)

    def enterEvent(self, e):
        self._hovered = True
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hovered = False
        super().leaveEvent(e)


# ===== 总览页右侧：三个小榜（活跃度 / 星标 / 我的使用） =====
#
# 活跃度与星标来自 GitHub API（后台线程 + 本地缓存 + 失败回退）：拉不到就显示
# 「暂无数据」，绝不弹窗报错、更不能拖慢主页加载。我的使用是纯本地启动计数，零网络。

_GITHUB_REPOS = {
    "ok-nte": "BnanZ0/ok-nte",
    "ok-ww": "ok-oldking/ok-wuthering-waves",
    "ok-end-field": "AliceJump/ok-end-field",
    "whimbox": "nikkigallery/Whimbox",
    "onedragon-zzz": "OneDragon-Anything/ZenlessZoneZero-OneDragon",
    "maa-end": "MaaEnd/MaaEnd",
}

_STATS_TTL_SEC = 6 * 3600        # 成功数据 6 小时内直接用缓存
_STATS_RETRY_SEC = 30 * 60       # 失败后至少隔 30 分钟才重试，避免每次开主页都打网络

# 「社区反馈」区块（详情页）：拉该助手仓库的未解决 issue
_COMMUNITY_TTL_SEC = 3 * 3600    # 社区数据 3 小时内用缓存
_COMMUNITY_RETRY_SEC = 10 * 60   # 失败后 10 分钟内不重试
_COMMUNITY_ISSUE_LIMIT = 5       # 详情页展示的 issue 条数


def _cache_dir():
    return os.path.join(LAUNCHER_DIR, ".cache")


def _launch_counts_path():
    return os.path.join(_cache_dir(), "launch_counts.json")


def _github_stats_path():
    return os.path.join(_cache_dir(), "github_stats.json")


def _github_community_path():
    return os.path.join(_cache_dir(), "github_community.json")


def _my_ratings_path():
    """用户自己打的星（key -> 1~5）。与缓存分开：这是用户数据，不该被清缓存带走。"""
    return os.path.join(_cache_dir(), "my_ratings.json")


def _load_json(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save_json(path, data):
    """先写临时文件再原子替换，避免写一半被读到的脏数据。"""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception:
        pass


def record_launch(key):
    """启动计数 +1 并落盘。纯本地统计，任何失败都静默——不能影响启动本身。"""
    if not key:
        return
    counts = _load_json(_launch_counts_path())
    try:
        counts[key] = int(counts.get(key, 0)) + 1
    except Exception:
        counts[key] = 1
    _save_json(_launch_counts_path(), counts)


def _wish_counts_path():
    return os.path.join(_cache_dir(), "wish_counts.json")


def _wish_voted_path():
    return os.path.join(_cache_dir(), "wish_voted.json")


def record_wish(key):
    """「我想要」计数 +1，并记住本机已投过（避免一个人反复刷票）。"""
    if not key:
        return
    counts = _load_json(_wish_counts_path())
    try:
        counts[key] = int(counts.get(key, 0)) + 1
    except Exception:
        counts[key] = 1
    _save_json(_wish_counts_path(), counts)
    voted = _load_json(_wish_voted_path())
    voted[key] = True
    _save_json(_wish_voted_path(), voted)
    # 匿名汇总给开发者当适配优先级参考；没开遥测就是空操作
    try:
        report_wish(key)
    except Exception:
        pass


def unrecord_wish(key):
    """撤销一票：本机计数 -1（下限 0，不为负），并清除本机已投标记。

    任何异常都静默，不阻塞 UI。与 record_wish 对称，不改变 record_wish 本身行为。
    """
    if not key:
        return
    try:
        counts = _load_json(_wish_counts_path())
        try:
            cur = int(counts.get(key, 0))
        except Exception:
            cur = 0
        counts[key] = max(0, cur - 1)
        _save_json(_wish_counts_path(), counts)
    except Exception:
        pass
    try:
        voted = _load_json(_wish_voted_path())
        voted[key] = False
        _save_json(_wish_voted_path(), voted)
    except Exception:
        pass
    # 匿名汇总同样回落；没开遥测就是空操作，服务端按 anon_id+key 幂等撤销
    try:
        report_unwish(key)
    except Exception:
        pass


def _wish_counts():
    return _load_json(_wish_counts_path())


def _wish_voted():
    return _load_json(_wish_voted_path())


# ===== 「我想要」全网票数（v1.3.1）=====
# 卡片上原来只显示本机点击数，用户会误读成"没人想要"。现在把服务端按匿名 ID
# 去重后的全网汇总拉回来展示（汇总只有 key→数字，无任何用户数据，公开接口）。

WISH_TOTALS_TTL = 6 * 3600   # 缓存新鲜度（秒）；过期仍可展示，只是不再当"刚拉的"


def _wish_totals_path():
    return os.path.join(_cache_dir(), "wish_totals.json")


def _load_wish_totals():
    """上次成功拉取的全网票数（可能过期/为空——离线兜底用，绝不抛异常）。"""
    try:
        data = _load_json(_wish_totals_path())
        wishes = data.get("wishes") if isinstance(data, dict) else None
        return wishes if isinstance(wishes, dict) else {}
    except Exception:
        return {}


def _save_wish_totals(wishes):
    _save_json(_wish_totals_path(),
               {"fetched_at": int(time.time()), "wishes": wishes})


def _telemetry_origin():
    """从上报端点推服务端 origin（`https://x/collect` → `https://x`）。

    没开遥测 / 端点为空（用户选择彻底不上报）→ 返回 ""：那就**读也不去读**，
    与"没开遥测就是空操作"同一条纪律（上报与读取都算跟那台服务器打交道）。
    """
    ep = str(_telemetry_cfg().get("endpoint") or "").strip()
    if not ep or not telemetry_enabled():
        return ""
    m = re.match(r"(https?://[^/\s]+)", ep)
    return m.group(1) if m else ""


def _wish_totals_url():
    origin = _telemetry_origin()
    return origin + "/wish/totals" if origin else ""


def _wish_totals_http_get(url):
    """拉汇总的 HTTP 层，独立出来给测试 monkeypatch。返回 (status, text)。"""
    req = urllib.request.Request(url, headers={"User-Agent": "game-launcher-hub"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.status, r.read().decode("utf-8", "replace")


def parse_wish_totals(text):
    """解析 /wish/totals 响应 → {key: int}。坏数据一律空 dict，宁可显示 0。"""
    try:
        data = json.loads(text)
        wishes = data.get("wishes")
        if not isinstance(wishes, dict):
            return {}
        out = {}
        for k, v in wishes.items():
            try:
                n = int(v)
            except (TypeError, ValueError):
                continue
            if n > 0 and isinstance(k, str) and k:
                out[k[:64]] = n
        return out
    except Exception:
        return {}


def parse_download_totals(text):
    """解析 /download/totals 响应 → {repo_slug: int}。坏数据一律空 dict。"""
    try:
        data = json.loads(text)
        downloads = data.get("downloads")
        if not isinstance(downloads, dict):
            return {}
        out = {}
        for k, v in downloads.items():
            try:
                n = int(v)
            except (TypeError, ValueError):
                continue
            if n >= 0 and isinstance(k, str) and k:
                out[k[:120]] = n
        return out
    except Exception:
        return {}


def parse_stats_totals(text):
    """解析 /stats/totals → {repo_slug: {"downloads","stars","commits30d"}}。

    任一维缺失记 None；全空的条目丢弃。坏数据一律空 dict。
    """
    try:
        data = json.loads(text)
        stats = data.get("stats")
        if not isinstance(stats, dict):
            return {}
        out = {}
        for k, v in stats.items():
            if not (isinstance(k, str) and isinstance(v, dict)):
                continue
            def _i(x):
                try:
                    return int(x)
                except (TypeError, ValueError):
                    return None
            d, s, c = _i(v.get("d")), _i(v.get("s")), _i(v.get("c"))
            if d is None and s is None and c is None:
                continue
            out[k[:120]] = {"downloads": d, "stars": s, "commits30d": c}
        return out
    except Exception:
        return {}


def _download_totals_http_get(url):
    """拉下载量汇总的 HTTP 层，独立出来给测试 monkeypatch。返回 (status, text)。"""
    req = urllib.request.Request(url, headers={"User-Agent": "game-launcher-hub"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.status, r.read().decode("utf-8", "replace")


def _post_json(url, payload):
    """POST 一个小 JSON（播种仓库清单用）。失败抛异常，调用方自行兜底。"""
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"User-Agent": "game-launcher-hub",
                 "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.status


def merge_wish_counts(server, local):
    """展示值 = max(全网汇总, 本机计数)。

    为什么取 max 而不是相加：本机投过且遥测开着时，那一票**已经在**汇总里，
    相加会重复计；遥测关着时汇总里没有这一票，max 保证至少显示本机自己的。
    （测试守着这条：把这里改回"只显示本机"会让 wish_totals_test 变红。）
    """
    out = {}
    server = server if isinstance(server, dict) else {}
    local = local if isinstance(local, dict) else {}
    for k in set(server) | set(local):
        try:
            out[k] = max(int(server.get(k, 0) or 0), int(local.get(k, 0) or 0))
        except Exception:
            out[k] = 0
    return out


class WishTotalsWorker(QThread):
    """拉一次「我想要」全网汇总。失败/未开遥测/端点为空 → 静默，不影响界面。"""

    totals_ok = Signal(dict)

    def run(self):
        try:
            url = _wish_totals_url()
            if not url or not telemetry_enabled():
                return
            status, text = _wish_totals_http_get(url)
            if status != 200:
                return
            wishes = parse_wish_totals(text)
            if wishes:
                _save_wish_totals(wishes)
                self.totals_ok.emit(wishes)
        except Exception:
            pass   # 拉不到就继续用本地计数（或上次缓存），绝不为这个弹窗


class WishSyncWorker(QThread):
    """投票/取消后立刻同步一次：先补发同构事件，再重拉全网汇总。

    与 WishTotalsWorker 的区别：多一步「同步」telemetry_send 一条 kind='wish'/'
    unwish' 的 payload（服务端幂等，重复发送无害），把刚发生的投票/取消先推到
    服务端，再 GET /wish/totals，尽量让本次改动立刻反映到全网数字上。
    telemetry 不可用或任何异常 → 静默，不影响界面。
    """

    totals_ok = Signal(dict)

    def __init__(self, key, kind, parent=None):
        super().__init__(parent)
        self._key = str(key or "")
        self._kind = "unwish" if str(kind) == "unwish" else "wish"

    def run(self):
        try:
            if not _wish_totals_url() or not telemetry_enabled():
                return
            # 1) 同步补发本次事件（与 report_wish / report_unwish 同构）
            try:
                telemetry_send({
                    "v": 1, "app": "game-launcher-hub", "version": APP_VERSION,
                    "anon_id": _anon_id(), "kind": self._kind,
                    "key": self._key[:64],
                    "ts": int(time.time()),
                })
            except Exception:
                pass
            # 2) 重拉全网汇总
            url = _wish_totals_url()
            if not url:
                return
            status, text = _wish_totals_http_get(url)
            if status != 200:
                return
            wishes = parse_wish_totals(text)
            if wishes:
                _save_wish_totals(wishes)
                self.totals_ok.emit(wishes)
        except Exception:
            pass


def _parse_last_page(link_header):
    """从 GitHub 分页响应的 Link 头取最后一页页码（per_page=1 时即总条数）。

    形如 `<...?page=2>; rel="next", <...?page=37>; rel="last"` → 37；
    没有_last 关系（结果不足一页）→ None，调用方按响应数组长度计。
    """
    if not link_header:
        return None
    m = re.search(r'[?&]page=(\d+)>;\s*rel="last"', link_header)
    return int(m.group(1)) if m else None


def _github_token_path():
    """GitHub 令牌的存放位置（DPAPI 加密后的二进制）。

    刻意**不写进 config.json**：那个文件可能被同步 / 分享 / 提交到仓库，
    而 GitHub 令牌等同密码。这里单独存一份只有本机当前用户能解开的密文。
    """
    return os.path.join(_cache_dir(), "github_token.bin")


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD),
                ("pbData", ctypes.POINTER(ctypes.c_char))]


_CRYPTPROTECT_UI_FORBIDDEN = 0x01


def _dpapi_protect(raw):
    """Windows DPAPI 加密：密文只对本机当前用户可解。失败返回 None。"""
    try:
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        crypt32.CryptProtectData.argtypes = [
            ctypes.POINTER(_DATA_BLOB), ctypes.c_wchar_p,
            ctypes.POINTER(_DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p,
            wintypes.DWORD, ctypes.POINTER(_DATA_BLOB)]
        crypt32.CryptProtectData.restype = wintypes.BOOL

        buf = ctypes.create_string_buffer(raw, len(raw))
        din = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        dout = _DATA_BLOB()
        ok = crypt32.CryptProtectData(
            ctypes.byref(din), "oklauncher-github-token", None, None, None,
            _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(dout))
        if not ok:
            return None
        try:
            return ctypes.string_at(dout.pbData, dout.cbData)
        finally:
            ctypes.windll.kernel32.LocalFree(dout.pbData)
    except Exception:
        return None


def _dpapi_unprotect(blob):
    """Windows DPAPI 解密。失败返回 None（换了用户 / 重装系统就会解不开）。"""
    try:
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        crypt32.CryptUnprotectData.argtypes = [
            ctypes.POINTER(_DATA_BLOB), ctypes.POINTER(ctypes.c_wchar_p),
            ctypes.POINTER(_DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p,
            wintypes.DWORD, ctypes.POINTER(_DATA_BLOB)]
        crypt32.CryptUnprotectData.restype = wintypes.BOOL

        buf = ctypes.create_string_buffer(blob, len(blob))
        din = _DATA_BLOB(len(blob), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        dout = _DATA_BLOB()
        ok = crypt32.CryptUnprotectData(
            ctypes.byref(din), None, None, None, None,
            _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(dout))
        if not ok:
            return None
        try:
            return ctypes.string_at(dout.pbData, dout.cbData)
        finally:
            ctypes.windll.kernel32.LocalFree(dout.pbData)
    except Exception:
        return None


_GH_TOKEN_CACHE = {"loaded": False, "value": ""}


def load_github_token():
    """读取已保存的令牌；没有或解不开都返回空串（降级为匿名 60 次/小时）。

    解密结果在进程内缓存一次，避免每次请求都跑一遍 DPAPI。
    """
    if _GH_TOKEN_CACHE["loaded"]:
        return _GH_TOKEN_CACHE["value"]
    val = ""
    try:
        p = _github_token_path()
        if os.path.isfile(p):
            with open(p, "rb") as f:
                raw = _dpapi_unprotect(f.read())
            if raw:
                val = raw.decode("utf-8", "strict").strip()
    except Exception:
        val = ""
    _GH_TOKEN_CACHE["loaded"] = True
    _GH_TOKEN_CACHE["value"] = val
    return val


def save_github_token(token):
    """保存令牌（DPAPI 加密落盘）。空串等同于清除。"""
    global _GH_TOKEN_CACHE
    token = (token or "").strip()
    try:
        if not token:
            return clear_github_token()
        blob = _dpapi_protect(token.encode("utf-8"))
        if blob is None:
            return False
        os.makedirs(os.path.dirname(_github_token_path()), exist_ok=True)
        with open(_github_token_path(), "wb") as f:
            f.write(blob)
        _GH_TOKEN_CACHE["loaded"] = True
        _GH_TOKEN_CACHE["value"] = token
        return True
    except Exception:
        return False


def clear_github_token():
    """清除已保存的令牌，回到匿名访问。"""
    global _GH_TOKEN_CACHE
    _GH_TOKEN_CACHE["loaded"] = True
    _GH_TOKEN_CACHE["value"] = ""
    try:
        p = _github_token_path()
        if os.path.isfile(p):
            os.remove(p)
        return True
    except Exception:
        return False


def github_authenticated():
    """是否已配置 GitHub 令牌（决定 API 配额是 60 还是 5000 每小时）。"""
    return bool(load_github_token())


def _github_rate_limit():
    """查当前 API 配额，返回 (limit, remaining)；拿不到返回 None。

    核心配额（core）才是普通 REST 调用的额度：匿名 60/小时，带令牌 5000/小时。
    """
    try:
        code, _h, body = _github_fetch("https://api.github.com/rate_limit", timeout=8)
        if code != 200:
            return None
        core = (json.loads(body.decode("utf-8", "replace"))
                .get("resources") or {}).get("core") or {}
        return (int(core.get("limit") or 0), int(core.get("remaining") or 0))
    except Exception:
        return None


def _github_fetch(url, timeout=8):
    """GET 一个 GitHub API 地址，返回 (status, headers, body_bytes)。

    status 取不到（响应包装 / 测试替身没有该属性）按 200 处理，与 _download_chunked
    的容错思路一致。
    """
    headers = {
        "User-Agent": "OKLauncher/%s" % APP_VERSION,
        "Accept": "application/vnd.github+json",
    }
    # 带上令牌后配额从 60 次/小时提升到 5000 次/小时（设置页可配置）
    tok = load_github_token()
    if tok:
        headers["Authorization"] = "Bearer %s" % tok
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        code = getattr(r, "status", None) or r.getcode() or 200
        return code, r.headers, r.read()


class GithubQuotaWorker(QThread):
    """查一次 API 配额，用于验证令牌是否真生效（网络请求不能放主线程）。"""
    done = Signal(object)   # (limit, remaining) 或 None

    def run(self):
        try:
            self.done.emit(_github_rate_limit())
        except Exception:
            self.done.emit(None)


def _fetch_release_downloads(repo, max_pages=3):
    """某仓库全部 release 资产的累计下载量（GitHub 的 download_count 是累计值）。

    每页 100 个 release，最多翻 max_pages 页 —— 老仓库 release 可能超过 100 个，
    但越老的下载量占比越小，3 页（300 个）封顶是配额与准确度的折中
    （未认证 GitHub API 限 60 次/小时，这里每仓每 6 小时才花 1~3 次）。
    网络失败抛异常（调用方按"保留旧值"处理）；一个 release 都没拿到也抛，
    避免把 0 当成真值写进缓存。
    """
    total, got_any = 0, False
    for page in range(1, max_pages + 1):
        code, _h, body = _github_fetch(
            "https://api.github.com/repos/%s/releases?per_page=100&page=%d"
            % (repo, page))
        if code != 200:
            break
        arr = json.loads(body.decode("utf-8"))
        if not isinstance(arr, list):
            break
        got_any = got_any or bool(arr)
        for rel in arr:
            for a in (rel.get("assets") or []):
                try:
                    total += int(a.get("download_count") or 0)
                except (TypeError, ValueError):
                    pass
        if len(arr) < 100:
            break
    if not got_any:
        raise RuntimeError("no release data for %s" % repo)
    return total


# ===== 下载榜：全目录（官方 + 预约）仓库的 release 累计下载量 =====
# 用户要求：下载榜要「所有的里面选前几名」，不是只有启动器适配的那 6 个。
# 下载量是 GitHub 公开数据（全网同一份），客户端直接拉即可，不需要服务端汇总；
# 约束只有 API 配额（未认证 60 次/小时），所以按预约票数排优先级 + 限量分批。

_REPO_DL_TTL_SEC = 7 * 24 * 3600   # 单仓 7 天内直接用缓存（累计量变化很慢）
_REPO_DL_BUDGET = 25               # 每轮最多拉 25 个仓（未认证配额内；有 token 可放开）
_REPO_DL_RETRY_SEC = 10 * 60       # 一轮拉完 10 分钟内不重复开拉（防反复开页面打网络）
_GITHUB_URL_RE = re.compile(r"github\.com/([^/\s\"'#?]+)/([^/\s\"'#?]+)")


def _repo_downloads_path():
    return os.path.join(_cache_dir(), "repo_downloads.json")


def _catalog_repos(reserved_apps, wish_counts):
    """全目录仓库清单，按「官方 6 个在前 → 预约按票数降序」排序。

    预约条目没有独立 repo 字段，从 website 里的 github.com 链接提取
    （79 条里实测 54 条有）；提取不到的（官网非 GitHub）不参与下载榜 ——
    这是数据边界，不硬造。同仓库多个条目只留第一个（防重复拉取）。
    返回 [(repo_slug, key)]，顺序即拉取优先级。
    """
    seen, order = set(), []
    for key, repo in _GITHUB_REPOS.items():      # 官方 6 个永远最优先
        if repo not in seen:
            seen.add(repo)
            order.append((repo, key))
    try:
        items = sorted(
            (a for a in (reserved_apps or []) if isinstance(a, dict)),
            key=lambda a: -int(wish_counts.get(a.get("key", ""), 0) or 0))
    except Exception:
        items = [a for a in (reserved_apps or []) if isinstance(a, dict)]
    for a in items:
        key = a.get("key", "")
        if not key:
            continue
        # 优先用条目里显式声明的仓库（官网不是 GitHub 的如 BetterGI，或想覆盖的）。
        repo = str(a.get("repo") or a.get("github_repo") or "").strip().rstrip("/")
        if not repo:
            m = _GITHUB_URL_RE.search(str(a.get("website") or ""))
            if not m:
                continue
            repo = "%s/%s" % (m.group(1), m.group(2).rstrip("/"))
        if repo.endswith(".git"):
            repo = repo[:-4]
        if repo not in seen:
            seen.add(repo)
            order.append((repo, key))
    return order


def _catalog_stats_by_key(stores, reserved_apps):
    """repo 维度缓存 {repo: {downloads/stars/commits30d, fetched_at}} →
    {key: {"downloads","stars","commits30d"}}（缺维缺 key 都容忍）。"""
    out = {}
    for repo, key in _catalog_repos(reserved_apps, {}):
        if key in out:
            continue
        v = stores.get(repo) or {}
        entry = {}
        for f in ("downloads", "stars", "commits30d"):
            x = v.get(f)
            if isinstance(x, int) and x >= 0:
                entry[f] = x
        if entry:
            out[key] = entry
    return out


class CatalogDownloadsWorker(QThread):
    """全目录下载量：官方 6 个 + 预约里能提取到 GitHub 仓库的（共约 60 仓）。

    路径①（优先）：遥测端点的 /download/totals —— Cloudflare 一处代拉 GitHub
    （分批限速）后所有用户共享同一份缓存，国内只碰稳的 pages.dev；
    顺带播种本机目录清单（只含公开仓库 slug，无任何用户数据）。
    路径②（兜底）：服务端没数据 / 没开遥测 → 直连 GitHub 分批拉
    （按预约票数排优先级、每轮最多 _REPO_DL_BUDGET 个、单仓 7 天 TTL、
    连续 3 个失败熔断）—— 配了 GitHub token（5000 次/小时）一轮全拉完。
    """

    done = Signal(dict)

    def __init__(self, reserved_apps, parent=None):
        super().__init__(parent)
        self._reserved_apps = list(reserved_apps or [])

    def _by_key(self, stores):
        return _catalog_stats_by_key(stores, self._reserved_apps)

    def run(self):
        # ① 服务端汇总优先：Cloudflare 一处去 GitHub 拉（分批限速），所有用户
        #    共享同一份缓存。国内直连 api.github.com 常抽风，而 pages.dev 稳。
        if self._try_server():
            return
        # ② 兜底：服务端没数据/没开遥测 → 维持直连分批（原有路径）
        self._run_direct()

    def _try_server(self):
        """从遥测端点的 /download/totals 读共享缓存；成功返回 True。

        顺带把本机目录播种给服务端（POST /download/catalog，只含公开的
        仓库 slug，无任何用户数据）—— 第一个到的用户播下种，服务端后台
        分批代拉，之后所有用户直接读现成的。

        为什么只要求 endpoint 非空、不要求 telemetry_enabled：下载量是
        GitHub 公开数据的缓存副本，读它不上传任何东西 —— 把「关遥测」
        理解成"不想被上传"而不是"禁止看公告"（v1.3.1 首日用户实测踩过：
        遥测关着 → 榜永远空，被当成功能坏了）。
        """
        try:
            # 不能用 _telemetry_origin()：它在未开遥测时返回 ""，会把读路径
            # 一起拦掉。这里单独从 endpoint 推 origin —— 只管"有没有配端点"。
            ep = str(_telemetry_cfg().get("endpoint") or "").strip()
            m = re.match(r"(https?://[^/\s]+)", ep)
            if not m:
                return False
            origin = m.group(1)
            slugs = [r for r, _k in _catalog_repos(self._reserved_apps, {})]
            try:
                _post_json(origin + "/download/catalog", {"repos": slugs})
            except Exception:
                pass   # 播种失败不打紧，别的用户会播
            served = False
            now = time.time()
            cache = _load_json(_repo_downloads_path())
            stores = dict(cache.get("repos") or {})
            # ① /stats/totals 富文档（v4）：下载+星标+提交三维
            status, text = _download_totals_http_get(
                origin + "/stats/totals")
            if status == 200:
                by_repo = parse_stats_totals(text)
                if by_repo:
                    for slug, v in by_repo.items():
                        stores[slug] = {**{f: x for f, x in v.items()
                                           if x is not None},
                                        "fetched_at": now}
                    served = True
            # ② 旧服务端没有 /stats/totals → 退回扁平下载端点
            if not served:
                status, text = _download_totals_http_get(
                    origin + "/download/totals")
                if status == 200:
                    by_repo = parse_download_totals(text)
                    if by_repo:
                        for slug, d in by_repo.items():
                            stores[slug] = {"downloads": d, "fetched_at": now}
                        served = True
            if not served:
                return False   # 服务端还没拉出数据 → 走兜底，别让榜空着
            _save_json(_repo_downloads_path(),
                       {"repos": stores, "attempted_at": now})
            self.done.emit(self._by_key(stores))
            return True
        except Exception:
            return False

    def _run_direct(self):
        now = time.time()
        cache = _load_json(_repo_downloads_path())
        stores = dict(cache.get("repos") or {})
        if now - float(cache.get("attempted_at") or 0) < _REPO_DL_RETRY_SEC:
            self.done.emit(self._by_key(stores))
            return
        wish = merge_wish_counts(_load_wish_totals(), _wish_counts())
        budget = _REPO_DL_BUDGET
        fail_streak = 0
        success = 0
        for repo, _key in _catalog_repos(self._reserved_apps, wish):
            if budget <= 0 or fail_streak >= 3:
                break   # 连续 3 个失败多半是限流/断网，别把预算烧光
            prev = stores.get(repo) or {}
            if now - float(prev.get("fetched_at") or 0) < _REPO_DL_TTL_SEC:
                continue                       # 新鲜的跳过（不花配额）
            budget -= 1                        # 失败也花了配额，照记
            try:
                d = _fetch_release_downloads(repo)
            except Exception:
                fail_streak += 1
                continue
            fail_streak = 0
            success += 1
            stores[repo] = {"downloads": d, "fetched_at": now}
        # 全失败时不锁满 10 分钟：网络抖一下就把榜单锁空 10 分钟，用户重启
        # 也看不到（首日实测踩过）→ 全失败只锁 90 秒
        _save_json(_repo_downloads_path(),
                   {"repos": stores,
                    "attempted_at": now if success
                    else now - _REPO_DL_RETRY_SEC + 90})
        self.done.emit(self._by_key(stores))


class GitHubStatsWorker(QThread):
    """后台拉取各上游仓库的 star 数与近 30 天提交数。

    - 单仓失败不影响其他仓：成功的合并进缓存，失败的保留旧值
    - fetched_at 只在拿到新数据时更新；attempted_at 每次尝试都更新，
      用于「失败后 30 分钟内不反复重试」
    - 提交数用 per_page=1 + Link 头的 last 页码，一次请求拿到窗口内总数
    - 下载量不在这条管线：目录有 ~60 个仓库会吃光配额，
      由 CatalogDownloadsWorker 按 7 天 TTL 分批拉
    """

    done = Signal(dict)

    def __init__(self, repos_map=None, parent=None):
        super().__init__(parent)
        # repos_map: {key: repo}；默认只官方 6 个。配了 GitHub 令牌时由调用方传入
        # 全目录（官方 + 预约），才能把 BetterGI 这类预约项目的星标也拉进来。
        self._repos_map = dict(repos_map) if repos_map else dict(_GITHUB_REPOS)

    def run(self):
        from datetime import datetime, timedelta, timezone
        now = time.time()
        cache = _load_json(_github_stats_path())
        repos = dict(cache.get("repos") or {})
        fetched_at = float(cache.get("fetched_at") or 0)
        attempted_at = float(cache.get("attempted_at") or 0)
        if now - fetched_at < _STATS_TTL_SEC:
            self.done.emit(repos)
            return
        if now - attempted_at < _STATS_RETRY_SEC:
            self.done.emit(repos)
            return
        since = (datetime.now(timezone.utc) - timedelta(days=30)).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
        any_ok = False
        for key, repo in self._repos_map.items():
            stars = commits = None
            try:
                code, _h, body = _github_fetch(
                    "https://api.github.com/repos/%s" % repo)
                if code == 200:
                    stars = int(json.loads(
                        body.decode("utf-8")).get("stargazers_count") or 0)
            except Exception:
                pass
            try:
                code, headers, body = _github_fetch(
                    "https://api.github.com/repos/%s/commits?since=%s&per_page=1"
                    % (repo, since))
                if code == 200:
                    last = _parse_last_page(headers.get("Link") or "")
                    if last is None:
                        arr = json.loads(body.decode("utf-8"))
                        commits = len(arr) if isinstance(arr, list) else 0
                    else:
                        commits = last
            except Exception:
                pass
            if stars is not None or commits is not None:
                any_ok = True
                prev = repos.get(key) or {}
                repos[key] = {
                    "stars": stars if stars is not None else prev.get("stars"),
                    "commits30d": (commits if commits is not None
                                   else prev.get("commits30d")),
                }
        if any_ok:
            fetched_at = now
        _save_json(_github_stats_path(), {
            "repos": repos, "fetched_at": fetched_at, "attempted_at": now})
        self.done.emit(repos)


class CommunityWorker(QThread):
    """拉取某助手 GitHub 仓库的「未解决 issue」概况，供详情页「社区反馈」区块用。

    设计要点：
      · **只拉当前打开的那个助手**（1 次请求），不像 GitHubStatsWorker 那样 6 个全拉——
        未认证的 GitHub API 限速 60 次/小时，省着用。
      · 一次 /issues?state=open&per_page=100 请求同时得到两样东西：
          ① 未解决 issue 数
          ② 最近若干条 issue（标题/编号/时间/评论数），直接当"评价列表"用
      · **必须排除 PR**：GitHub 的 issues 列表接口会把 Pull Request 混进来，
        带 pull_request 字段的条目就是 PR。不剔除的话数字偏高，
        用户点进去会发现"问题"其实是别人提的代码合并请求。
      · 失败保留旧值，只更新 attempted_at，避免每次开页面都打网络。

    这是"评价/反馈"功能的数据源：这些开源助手真实的用户讨论都在 GitHub 上，
    自建一套评价系统只会变成没人看的数据孤岛，而 issue 是开发者真正会看的渠道。
    """
    done = Signal(str, dict)   # (key, 该仓库的社区数据)

    def __init__(self, key, repo, parent=None):
        super().__init__(parent)
        self.key = key
        self.repo = repo

    def run(self):
        try:
            cache = _load_json(_github_community_path())
            repos = dict(cache.get("repos") or {})
            prev = dict(repos.get(self.key) or {})
            now = time.time()

            if now - float(prev.get("fetched_at") or 0) < _COMMUNITY_TTL_SEC:
                self.done.emit(self.key, prev)
                return
            if now - float(prev.get("attempted_at") or 0) < _COMMUNITY_RETRY_SEC:
                self.done.emit(self.key, prev)
                return

            fresh = self._fetch()
            if fresh is None:
                # 拉取失败：保留旧值，只记尝试时间
                prev["attempted_at"] = now
                repos[self.key] = prev
                _save_json(_github_community_path(),
                           {"repos": repos, "updated_at": now})
                self.done.emit(self.key, prev)
                return

            fresh["fetched_at"] = now
            fresh["attempted_at"] = now
            # 失败的旧值不能覆盖成功的新值，但这里 fresh 是完整结果，直接用
            repos[self.key] = fresh
            _save_json(_github_community_path(), {"repos": repos, "updated_at": now})
            self.done.emit(self.key, fresh)
        except Exception:
            try:
                self.done.emit(self.key, {})
            except Exception:
                pass

    def _fetch(self):
        """拉一页 open issues，返回 dict；失败返回 None。"""
        try:
            url = ("https://api.github.com/repos/%s/issues"
                   "?state=open&per_page=100&sort=created&direction=desc"
                   % self.repo)
            code, _headers, body = _github_fetch(url, timeout=10)
            if code != 200:
                return None
            arr = json.loads(body.decode("utf-8", "replace"))
            if not isinstance(arr, list):
                return None
        except Exception:
            return None

        real_issues = []
        for it in arr:
            if not isinstance(it, dict):
                continue
            # PR 会被混进 issues 列表，靠这个字段识别并剔除
            if it.get("pull_request"):
                continue
            real_issues.append({
                "number": int(it.get("number") or 0),
                "title": (it.get("title") or "").strip(),
                "comments": int(it.get("comments") or 0),
                "created_at": it.get("created_at") or "",
                "updated_at": it.get("updated_at") or "",
            })

        # 返回满 100 条说明后面可能还有，只能给个下限
        truncated = len(arr) >= 100
        return {
            "open_issues": len(real_issues),
            "truncated": truncated,
            "issues": real_issues[:_COMMUNITY_ISSUE_LIMIT],
        }


def compute_health_score(stats, comm):
    """按 GitHub 客观数据推算一个 1.0~5.0 的分数，供星级展示用。

    【这不是"用户评价"，是客观推算】
    UI 必须标明来源，否则屏幕上的分数就是凭空编的 —— 这个项目里不能干这种事。
    用户自己打过星后，以用户打分为准（存在 _my_ratings_path()）。

    规则按权重从高到低：
      ① 近 30 天提交数 —— 直接反映项目还活不活，权重最大
      ② 未解决 issue 数 —— 反映维护者响应是否跟得上
      ③ star 数 —— 社区规模，只做小幅微调，避免"star 高就分数高"

    返回 (score, 说明文字)；数据不足返回 (None, 原因)。
    """
    commits = stats.get("commits30d")
    if commits is None:
        return None, "尚无提交数据"
    try:
        commits = int(commits)
    except Exception:
        return None, "提交数据异常"

    if commits >= 100:
        base, why = 5.0, "近 30 天 %d 次提交，非常活跃" % commits
    elif commits >= 50:
        base, why = 4.5, "近 30 天 %d 次提交，更新勤快" % commits
    elif commits >= 20:
        base, why = 4.0, "近 30 天 %d 次提交，持续维护" % commits
    elif commits >= 5:
        base, why = 3.0, "近 30 天仅 %d 次提交，维护较慢" % commits
    elif commits >= 1:
        base, why = 2.0, "近 30 天仅 %d 次提交，接近停更" % commits
    else:
        base, why = 1.0, "近 30 天没有提交，疑似停更"

    score = base
    opened = comm.get("open_issues")
    if opened is not None:
        try:
            opened = int(opened)
            if opened <= 3:
                score += 0.5
                why += "；仅 %d 个未解决" % opened
            elif opened > 50:
                score -= 0.5
                why += "；积压 %d 个未解决" % opened
        except Exception:
            pass

    stars = stats.get("stars")
    if stars is not None:
        try:
            stars = int(stars)
            if stars >= 5000:
                score += 0.25
            elif stars >= 1000:
                score += 0.1
        except Exception:
            pass

    score = max(1.0, min(5.0, score))
    return round(score, 1), why


class StarRating(QWidget):
    """可点击的五星评分控件（整数 1~5）。

    刻意只做整数星：半星在点选交互里没有意义（用户点不出 4.3）。
    推算出来的小数分另行用文字展示，例如「★★★★☆ 4.3」。
    """
    valueChanged = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._value = 0
        self._hover = 0
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(106, 26)
        self.setToolTip("点击星星打分（你打的分会覆盖推算值）")
        self._label = QLabel("", self)
        self._label.setGeometry(0, 0, 106, 26)
        self._label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self._label.setStyleSheet(
            "font-size:17px; letter-spacing:3px; color:#FFB74D; background:transparent;")
        self._render()

    def value(self):
        return self._value

    def set_value(self, v):
        try:
            self._value = max(0, min(5, int(v)))
        except Exception:
            self._value = 0
        self._render()

    def _render(self):
        v = self._hover or self._value
        self._label.setText("★" * v + "☆" * (5 - v))

    def _index_at(self, pos):
        step = max(1.0, self.width() / 5.0)
        v = int(pos.x() / step) + 1
        return max(1, min(5, v))

    def mouseMoveEvent(self, e):
        try:
            self._hover = self._index_at(e.position())
        except Exception:
            self._hover = 0
        self._render()

    def leaveEvent(self, e):
        self._hover = 0
        self._render()

    def mousePressEvent(self, e):
        try:
            v = self._index_at(e.position())
        except Exception:
            return
        self._value = v
        self._render()
        self.valueChanged.emit(v)


def _rel_time(iso_str):
    """把 GitHub 的 ISO 时间转成「3 天前」这种相对描述。失败返回空串。"""
    if not iso_str:
        return ""
    try:
        from datetime import datetime, timezone
        s = iso_str.replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delta = datetime.now(timezone.utc) - dt
        secs = delta.total_seconds()
        if secs < 0:
            return "刚刚"
        if secs < 3600:
            return "%d 分钟前" % max(1, int(secs // 60))
        if secs < 86400:
            return "%d 小时前" % int(secs // 3600)
        if secs < 86400 * 30:
            return "%d 天前" % int(secs // 86400)
        if secs < 86400 * 365:
            return "%d 个月前" % int(secs // (86400 * 30))
        return "%d 年前" % int(secs // (86400 * 365))
    except Exception:
        return ""


def _fmt_count(n):
    """1234 → 1.2k。用于 star / 提交数这类可能上万的数字。"""
    try:
        n = int(n)
    except Exception:
        return "—"
    if n < 1000:
        return str(n)
    if n < 10000:
        return "%.1fk" % (n / 1000.0)
    return "%.0fk" % (n / 1000.0)


def _bar_qss(color):
    """横向指标条的样式（深色主题下与卡片底色协调）。"""
    return ("QProgressBar { background-color:rgba(255,255,255,0.10);"
            " border:none; border-radius:4px; }"
            "QProgressBar::chunk { background-color:%s; border-radius:4px; }" % color)


def _windows_desc():
    """当前系统描述，用于一键反馈时自动填写环境信息。"""
    try:
        import platform
        bits = platform.architecture()[0] or ""
        return "Windows %s (%s)" % (platform.release(), bits)
    except Exception:
        try:
            return "Windows (%d 位)" % (struct.calcsize("P") * 8)
        except Exception:
            return "Windows"


class _ClickableRow(QWidget):
    """榜单里的一行：可点击（左键松开即发信号）。

    点击后 e.accept() 且**不再调父类** —— QWidget 默认把事件 ignore 掉往上传，
    会顺带触发 RankBoard.mouseReleaseEvent 的"点标题展开/收起"，行点击和
    展开互相打架。
    """

    clicked = Signal(str)

    def __init__(self, key, parent=None):
        super().__init__(parent)
        self._key = key
        self.setCursor(Qt.PointingHandCursor)
        # 悬停预选高亮：自定义 QWidget 子类必须声明 styled background，
        # QSS 的 :hover 背景才会被绘制（与侧栏 NavButton 对齐）
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setAttribute(Qt.WA_Hover, True)
        self.setStyleSheet(
            "_ClickableRow{background:transparent; border-radius:6px;}"
            "_ClickableRow:hover{background:rgba(255,255,255,0.09);}")

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.clicked.emit(self._key)
            e.accept()
            return
        super().mouseReleaseEvent(e)


class RankBoard(QWidget):
    """榜单板体：只负责渲染列表条目（标题/副标题/阴影在 _RankCard 外壳上）。

    倍率由外壳按【实际宽/272】算好传入（apply_scale）；
    行可点击（row_clicked），由外壳转发给总览页跳二级详情。
    """

    row_clicked = Signal(str)

    # 字号倍率按【卡片实际宽 / BASE_W=272】动态缩放（用户定稿），夹 1.0~1.7
    BASE_W = 272
    MAX_SCALE = 1.7
    # 外壳定高基准（1.0 倍，含头部）：实际高 = round(CARD_H × scale)，
    # 由 _RankCard 外壳设置，整行统一；条目溢出走卡内垂直滚动
    CARD_H = 182

    def __init__(self, apps_by_key, parent=None):
        super().__init__(parent)
        self._apps_by_key = apps_by_key   # key -> (显示名, 图标相对路径)
        self._rows = []                   # [(key, 名称, 图标, 指标文案)]
        self._s = 1.0                      # 真实倍率由外壳按实际宽算好传入
        # 展开时最多显示的行数（预约榜条目多，None = 不限；溢出走卡内滚动）
        self.expanded_limit = None

        # 板体根边距归零：padding 全部交给外层 _RankCard 卡片外壳（用户定稿）
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(2)

        # 条目区包一层**卡内垂直滚动**：单卡定高、整行高度统一，
        # 条目溢出在卡内滚；滚动条做细，免得喧宾夺主
        self._rows_scroll = QScrollArea()
        self._rows_scroll.setWidgetResizable(True)
        self._rows_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._rows_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self._rows_scroll.setStyleSheet(
            "QScrollArea{border:none; background:transparent;}"
            "QScrollBar:vertical{width:6px; background:transparent; margin:0;}"
            "QScrollBar::handle:vertical{background:rgba(128,128,128,0.45);"
            "border-radius:3px; min-height:24px;}"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical"
            "{height:0;}")
        rows_holder = QWidget()
        rows_holder.setStyleSheet("background:transparent;")
        rows_lay = QVBoxLayout(rows_holder)
        rows_lay.setContentsMargins(0, 2, 4, 2)
        rows_lay.setSpacing(0)
        self.rows_box = QVBoxLayout()
        self.rows_box.setSpacing(2)
        rows_lay.addLayout(self.rows_box)
        self.empty_lbl = CaptionLabel("暂无数据")
        self.empty_lbl.setVisible(False)
        rows_lay.addWidget(self.empty_lbl)
        self._skel = _Skeleton(rows_holder)
        self._skel.setVisible(False)
        rows_lay.addWidget(self._skel)
        rows_lay.addStretch(1)
        self._rows_scroll.setWidget(rows_holder)
        root.addWidget(self._rows_scroll, stretch=1)

    def apply_scale(self, s):
        """设置倍率并重绘（倍率由外壳 _RankCard 按实际宽/272 算好传入）。"""
        s = max(1.0, min(self.MAX_SCALE, s))
        if s == self._s:
            return
        self._s = s
        self._apply_scale_style()
        self._render()

    def _apply_scale_style(self):
        # 板体根边距已归零（padding 在外壳），这里只随倍率缩放
        # 行距与占位字号；标题/副标题的缩放在外壳 _RankCard.apply_scale
        self.empty_lbl.setStyleSheet(
            "font-size:%dpx; color:#8a8d96;" % max(12, int(round(12 * self._s))))
        self.layout().setContentsMargins(0, 0, 0, 0)
        self.rows_box.setSpacing(max(3, int(round(3 * self._s))))

    def set_rows(self, rows, placeholder="暂无数据"):
        """rows: [(key, 指标文案)]，调用方排好序；空列表显示占位文案。"""
        # 占位文案要记住：apply_scale 的重渲染走 _render() 无参调用，
        # 不记住的话自定义占位（"虚位以待"/"数据收集中"）会被打回默认
        self._placeholder = placeholder
        _sig = tuple((k, m) for k, m in rows) if rows else ()
        _changed = (_sig != getattr(self, "_rows_sig", None))
        self._rows_sig = _sig
        self._rows = []
        for key, metric in rows:
            name, icon = self._apps_by_key.get(key, (key, ""))
            self._rows.append((key, name, icon, metric))
        self._render(placeholder)
        if _changed:
            # 榜单数据变化：逐行淡入（抄 magpie 的 stagger，展开更有层次）
            try:
                n = min(self.rows_box.count(), 12)
                for i in range(n):
                    it = self.rows_box.itemAt(i)
                    w = it.widget() if it is not None else None
                    if w is not None:
                        _fade_widget(w, _MOTION.MEDIUM, 0.0, 1.0, delay_ms=i * 16)
            except Exception:
                pass

    def _render(self, placeholder=None):
        if placeholder is None:
            placeholder = getattr(self, "_placeholder", "暂无数据")
        while self.rows_box.count():
            it = self.rows_box.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()
        # 全部行直接显示（用户反馈"星数榜怎么只有3个"）：卡内滚动接管溢出；
        # expanded_limit 仅作兜底上限（预约榜 12 行）
        shown = list(self._rows)
        if self.expanded_limit:
            shown = shown[:self.expanded_limit]
        if not shown:
            self.empty_lbl.setText(placeholder)
            self.empty_lbl.setVisible(True)
            try:
                # 仅「暂无数据/网络受限」这种加载/空态显示骨架；"虚位以待"等自定义占位不显示
                self._skel.setVisible(("网络受限" in (placeholder or ""))
                                      or placeholder == "暂无数据")
            except Exception:
                pass
            return
        self.empty_lbl.setVisible(False)
        try:
            self._skel.setVisible(False)
        except Exception:
            pass
        medals = ("#BA7517", "#888780", "#993C1D")
        s = self._s
        iw = max(26, int(round(24 * s)))       # 头像放大（用户定稿，原 18~20 太小）
        rw = max(20, int(round(18 * s)))       # 名次列宽
        fs = max(13, int(round(12 * s)))       # 行文字字号
        for i, (key, name, icon, metric) in enumerate(shown):
            row = _ClickableRow(key)
            h = QHBoxLayout(row)
            h.setContentsMargins(2, max(4, int(round(5 * s))),
                                 2, max(4, int(round(5 * s))))
            h.setSpacing(max(12, int(round(12 * s))))   # 名次/名称/数值拉开间距
            rank = QLabel(str(i + 1))
            rank.setFixedWidth(rw)
            rank.setStyleSheet("font-size:%dpx;" % fs + (
                " color:%s; font-weight:600;" % medals[i] if i < 3 else ""))
            h.addWidget(rank)
            ic = QLabel()
            ic.setFixedSize(iw, iw)
            ic.setAlignment(Qt.AlignCenter)
            p = icon if os.path.isabs(icon) else (
                os.path.join(LAUNCHER_DIR, icon) if icon else "")
            try:
                if p and os.path.exists(p):
                    ic.setPixmap(QPixmap(p).scaled(
                        iw, iw, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            except Exception:
                pass
            h.addWidget(ic)
            nl = CaptionLabel(name)
            nl.setStyleSheet("font-size:%dpx;" % fs)
            ml = CaptionLabel(metric)
            ml.setStyleSheet("font-size:%dpx;" % fs)
            h.addWidget(nl, stretch=1)
            h.addWidget(ml)
            row.clicked.connect(self.row_clicked)
            self.rows_box.addWidget(row)

class _RankCard(QFrame):
    """独立卡片外壳（用户定稿，对齐 TapTap 榜单卡视觉）：头部标题 + 板体。

    objectName=rankCard：深色浮层底 + 圆角；弱阴影用 QGraphicsDropShadowEffect
    （构造一次性创建挂载，resize 不重建；Qt QSS 无 box-shadow，若高 DPI
    持续 resize 出现渲染卡顿，再换 QSS 方案）。
    倍率/高度的计算主体在外壳：RankRail.eventFilter 按外壳实际宽/272 算 s，
    外壳定高 = round(182×s)；板体在壳内 stretch 填充自适应。
    """

    row_clicked = Signal(str)

    def __init__(self, title, subtitle, board, parent=None):
        super().__init__(parent)
        self.setObjectName("rankCard")
        # QSS 背景在 QWidget/QFrame 子类上默认不画（paintEvent 走默认实现），
        # 必须显式声明 styled background，否则卡片壳视觉上"完全没变化"
        self.setAttribute(Qt.WA_StyledBackground, True)
        # 卡片 QSS 挂在外壳上（上一轮漏搬：RankBoard 瘦身删了样式，
        # 外壳没接住 → 榜单视觉零变化，就是用户报告的那个"没变化"）
        self.setStyleSheet(
            "QWidget#rankCard{background-color:rgba(30,34,42,0.92);"
            "border-radius:12px;}")
        self._board = board

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)   # 卡片 padding（板体根边距归零）
        root.setSpacing(2)

        # 卡片头部（用户定稿）：标题 15px 加粗、随倍率上限 20px；
        # 副标题固定 12px 灰色，不随倍率缩放
        self._title = CaptionLabel(title)
        self._title.setStyleSheet("font-size:15px; font-weight:600;")
        root.addWidget(self._title)
        self._sub = CaptionLabel(subtitle)
        self._sub.setStyleSheet("font-size:12px; color:#8a8d96;")
        root.addWidget(self._sub)
        root.addWidget(board, stretch=1)

        # 弱阴影：一次性创建挂载（构造函数里，resize 不重建）
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(18)
        shadow.setOffset(0, 4)
        shadow.setColor(QColor(0, 0, 0, 60))
        self.setGraphicsEffect(shadow)
        board.row_clicked.connect(self.row_clicked)

    def apply_scale(self, s):
        """头部字号随倍率（标题 15px 基准、上限 20px）+ 转发板体。"""
        self._title.setStyleSheet(
            "font-size:%dpx; font-weight:600;" % min(20, max(13, int(round(15 * s)))))
        self._board.apply_scale(s)


class RankRail(QWidget):
    """五块小榜的横排容器：活跃度 / 星标 / 我的使用 / 下载榜 / 预约榜。

    横排 + 窄窗保护（用户定稿）：包在**横向** QScrollArea 里，内层最小宽
    ≈1650px（单块基准 320）—— 宽窗口等分铺满无滚动条；窄于保底宽自动出
    横向滚动条，每块锁在基准宽，绝不挤压变形。
    单卡定高 + 卡内垂直滚动（视觉规格见 RankBoard），整行高度统一。
    行可点击：row_clicked(key) 转发给总览页跳二级详情 / 预约项开官网。
    """

    row_clicked = Signal(str)
    BOARD_MIN_W = 320          # 单块榜基准宽（用户定稿）

    def __init__(self, apps, parent=None, reserved_apps=None):
        super().__init__(parent)
        self._apps_by_key = {}
        for a in apps:
            k = a.get("key", "")
            if k:
                self._apps_by_key[k] = (a.get("display", k), a.get("icon", ""))
        # 预约榜的数据源是预约条目（不在正式 apps 里），单独建一份映射
        self._reserved_by_key = {}
        for a in (reserved_apps or []):
            k = a.get("key", "")
            if k:
                self._reserved_by_key[k] = (a.get("display", k), a.get("icon", ""))

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet("QScrollArea{border:none; background:transparent;}")
        inner = QWidget()
        inner.setStyleSheet("background:transparent;")
        h = QHBoxLayout(inner)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(12)
        # 四块全目录榜（活跃/星标/使用/下载）用「官方 + 预约」合并映射，
        # 否则预约条目（如 BetterGI）查不到显示名与图标，会显示成裸 key、没图标。
        combined = {**self._apps_by_key, **self._reserved_by_key}
        self.board_activity = RankBoard(combined)
        self.board_stars = RankBoard(combined)
        self.board_usage = RankBoard(combined)
        # 下载榜：各仓库 release 资产的累计下载量（公开数据，与活跃/星标同一条管线）
        self.board_downloads = RankBoard(combined)
        # 预约榜：谁被要得多就先适配谁。还没人投时占位（不是"暂无数据"的错愕感）
        self.board_wish = RankBoard(self._reserved_by_key)
        self.board_wish.expanded_limit = 12
        # 独立卡片外壳（用户定稿）：标题/副标题/弱阴影在外壳，
        # 板体只渲染条目；min320/max420 与弹簧都挂在壳上
        titles = [("活跃度", "近30天提交"), ("星标数", "社区体量"),
                  ("我的使用", "本机启动"), ("下载榜", "release 累计"),
                  ("预约榜", "我想要票数")]
        self._cards = tuple(_RankCard(t, st, b) for (t, st), b in
                            zip(titles, (self.board_activity, self.board_stars,
                                         self.board_usage, self.board_downloads,
                                         self.board_wish)))
        for i, c in enumerate(self._cards):
            if i:
                # 卡片间的弹性弹簧：卡片到 420 上限后，多余空间进这里
                # （用户定稿：多余空间转为卡片之间间距）
                h.addSpacerItem(QSpacerItem(12, 0, QSizePolicy.Expanding,
                                            QSizePolicy.Fixed))
            h.addWidget(c, 1)
            c.installEventFilter(self)            # 外壳宽度变化 → 动态倍率
            c.setMinimumWidth(self.BOARD_MIN_W)   # 区间下限
            c.setMaximumWidth(420)                # 区间上限
            c.row_clicked.connect(self.row_clicked)
        inner.setMinimumWidth(self.BOARD_MIN_W * 5 + 12 * 4)   # 5 块 ≈1650
        self._inner = inner
        self._scroll.setWidget(inner)
        outer.addWidget(self._scroll)
        self.set_github({})
        self.refresh_usage()
        self.set_wish_rows({})
        # 初始倍率按最小宽 320 预设；进入视口后由 eventFilter 按实际宽校正
        for c in self._cards:
            c.apply_scale(self.BOARD_MIN_W / float(RankBoard.BASE_W))

    def _names(self):
        """key -> (显示名, 图标)：官方 + 预约合并映射（星标/活跃榜全目录用）。"""
        return {**self._apps_by_key, **self._reserved_by_key}

    def set_reserved(self, apps):
        """自动同步后更新预约映射，并刷新四块全目录榜的名字/图标查找表。"""
        self._reserved_by_key = {}
        for a in (apps or []):
            k = a.get("key", "")
            if k:
                self._reserved_by_key[k] = (a.get("display", k), a.get("icon", ""))
        combined = {**self._apps_by_key, **self._reserved_by_key}
        for b in (self.board_activity, self.board_stars,
                  self.board_usage, self.board_downloads):
            b._apps_by_key = combined
        self.board_wish._apps_by_key = dict(self._reserved_by_key)

    def set_wish_rows(self, counts):
        """预约榜：counts 为 {key: 合并票数}；只显示 ≥1 票的，按票数降序。

        全 0 时占位而不是空榜 —— v1.3.0 时期全是 0，摆一排 0 会让人以为坏了。
        """
        rows = []
        for k, v in (counts or {}).items():
            try:
                v = int(v)
            except (TypeError, ValueError):
                continue
            if v >= 1 and k in self._reserved_by_key:
                rows.append((v, k))
        rows.sort(key=lambda t: (-t[0], self._reserved_by_key.get(t[1], (t[1],))[0]))
        self.board_wish.set_rows(
            [(k, "%d 票" % v) for v, k in rows],
            placeholder="虚位以待，快去投一票")

    def eventFilter(self, obj, event):
        """外壳宽度变化 → s = 实际宽/272（钳 1.0~1.7）+ 外壳定高 round(182×s)。

        与缓存 s（板体 _s）比对，值不变直接 return（防 resize 事件风暴）；
        高度不再设 460 封顶（用户定稿），板体在壳内自适应填充。
        """
        if obj in self._cards and event.type() == QEvent.Resize:
            c = obj
            try:
                if c.width() > 0:
                    s = max(1.0, min(RankBoard.MAX_SCALE,
                                     c.width() / float(RankBoard.BASE_W)))
                    h = int(round(RankBoard.CARD_H * s))
                    if c._board._s != s:          # 缓存 s 变了才重缩放（防风暴）
                        c.apply_scale(s)
                    if c.height() != h:           # 高度等值检查：首次也要定高
                        c.setFixedHeight(h)
            except Exception:
                pass
            self._sync_scroll_height()
        return super().eventFilter(obj, event)

    def _sync_scroll_height(self):
        """外层滚动区高度 = 外壳高 + 横向滚动条预留 14px（整行高度统一）。"""
        try:
            self._scroll.setFixedHeight(self._cards[0].height() + 14)
        except Exception:
            pass

    def set_github(self, repos):
        """星标/活跃两榜的数据源（全目录：官方 + 预约条目，合成后喂入）。"""
        act, stars = [], []
        for key, info in (repos or {}).items():
            if key not in self._names() or not isinstance(info, dict):
                continue
            c, s = info.get("commits30d"), info.get("stars")
            if isinstance(c, int):
                act.append((key, str(c)))
            if isinstance(s, int):
                stars.append((key, str(s)))
        act.sort(key=lambda x: -int(x[1]))
        stars.sort(key=lambda x: -int(x[1]))
        ph = "网络受限，暂无数据"
        self.board_activity.set_rows(act, ph)
        self.board_stars.set_rows(stars, ph)

    def set_catalog_downloads(self, downloads):
        """下载榜：{key: 累计下载量}，覆盖官方 + 预约全目录（CatalogDownloadsWorker）。

        先按数值排序再格式化 —— 复用的 _fmt_count 输出 "1.2k" 这类字符串，
        字符串排序会把 10.0k 排到 9999 后面，必须先按数值排。
        """
        names = {**self._apps_by_key, **self._reserved_by_key}
        rows = []
        for key, v in (downloads or {}).items():
            if key not in names:
                continue
            try:
                v = int(v)
            except (TypeError, ValueError):
                continue
            if v >= 0:
                rows.append((key, v))
        rows.sort(key=lambda x: -x[1])
        self.board_downloads.set_rows(
            [(k, _fmt_count(v)) for k, v in rows], "数据收集中，用几天补全")

    def refresh_usage(self):
        counts = _load_json(_launch_counts_path())
        items = [(k, int(v)) for k, v in (counts or {}).items()
                 if k in self._apps_by_key]
        try:
            items.sort(key=lambda x: -x[1])
        except Exception:
            pass
        rows = [(k, "%d 次" % v) for k, v in items]
        self.board_usage.set_rows(rows, "启动任意助手后出现")


_ECOSYSTEM_LABEL = {
    "ok-script": "ok-script 系",
    "maa": "MAA 系",
    "standalone": "独立客户端",
    "tool": "通用工具",
}

_ECOSYSTEM_ORDER = ["ok-script", "maa", "standalone", "tool"]

_BLOCK_COLORS = ["#185FA5", "#0F6E56", "#854F0B", "#534AB7", "#993C1D"]

# 图标缩放结果缓存：预约区每次筛选重建都要重新画几十个图标，
# 不缓存的话光是 QPixmap 缩放就要白花上百毫秒。
#
# 【借鉴 tubatools ToolIconService】原先这里是**无上限 dict，只增不删**。
# 它的做法是内存 LRU(512) + 磁盘持久缓存 + 源文件 mtime stale 检查 + 90 天/50MB/
# 2000 文件的定期淘汰。本项目图标载体数量有限，磁盘层收益不大，故只采纳关键两条：
#   · 有界 LRU —— 防止长时间运行、反复筛选重建后无限增长；
#   · stale 检查 —— 源文件 mtime 变了就重绘，避免拿到过期图标。
_ICON_CACHE = {}
_ICON_CACHE_MAX = 512


def _cached_pixmap(path, size=32):
    """按 (路径, 尺寸) 缓存缩放后的 QPixmap，缺失文件返回 None。

    带 LRU 淘汰与源文件失效检查。
    """
    key = (path, size)
    hit = _ICON_CACHE.get(key)
    if hit is not None:
        pm, stamp = hit
        try:
            if pm is None:
                # 之前记为「文件缺失」：再确认一次，仍缺则短路返回（省掉 QPixmap 构造）
                if not (path and os.path.exists(path)):
                    _ICON_CACHE[key] = _ICON_CACHE.pop(key)
                    return None
            elif stamp is not None and os.path.getmtime(path) == stamp:
                # 命中且源文件没变：移到末尾维持 LRU 语义
                _ICON_CACHE[key] = _ICON_CACHE.pop(key)
                return pm
        except Exception:
            pass
        _ICON_CACHE.pop(key, None)

    pm = None
    stamp = None
    try:
        if path and os.path.exists(path):
            stamp = os.path.getmtime(path)
            raw = QPixmap(path)
            if not raw.isNull():
                pm = raw.scaled(size, size, Qt.KeepAspectRatio,
                                Qt.SmoothTransformation)
    except Exception:
        pm = None

    # LRU 淘汰：超过上限丢最久未用的一项（dict 保持插入顺序，首项即最久未用）
    if key not in _ICON_CACHE and len(_ICON_CACHE) >= _ICON_CACHE_MAX:
        try:
            _ICON_CACHE.pop(next(iter(_ICON_CACHE)), None)
        except Exception:
            pass
    _ICON_CACHE[key] = (pm, stamp)
    return pm


def _clear_layout(lay):
    """递归清空布局（含嵌套布局里的 widget），用于筛选后重建。"""
    while lay.count():
        it = lay.takeAt(0)
        w = it.widget()
        if w is not None:
            w.deleteLater()
        elif it.layout() is not None:
            _clear_layout(it.layout())


class ReservedCard(QWidget):
    """预约条目卡片：只有「我想要 +1」和「官网」，没有任何安装 / 启动入口。

    刻意**不用 qfluentwidgets 的 CardWidget**：那玩意儿带阴影自绘，几十张一起
    滚动时重绘开销明显；这里用朴素 QWidget + 半透明底，深浅主题通用且便宜。
    """

    PAGE = None  # 占位，避免误用

    def __init__(self, app, votes=0, voted=False, on_vote=None):
        super().__init__()
        self.setObjectName("reservedCard")
        self.setStyleSheet(
            "QWidget#reservedCard{background-color:rgba(128,128,128,0.10);"
            "border-radius:8px;}")
        self.app = app
        self._on_vote = on_vote
        self._votes = int(votes or 0)
        key = app.get("key", "")

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(6)

        head = QHBoxLayout()
        head.setSpacing(8)
        head.addWidget(self._icon_label(app))
        nm = StrongBodyLabel(app.get("display", key))
        nm.setStyleSheet("font-size:13px; font-weight:600;")
        head.addWidget(nm, stretch=1)
        root.addLayout(head)

        sub_txt = " · ".join([x for x in (app.get("game", ""),
                                          _ECOSYSTEM_LABEL.get(app.get("ecosystem", ""), ""))
                              if x])
        sub = CaptionLabel(sub_txt or "适配中")
        sub.setWordWrap(True)
        root.addWidget(sub)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.vote_btn = PushButton("已想要" if voted else "我想要 +1")
        self.vote_btn.setFixedHeight(28)
        # 已投票时置灰（取消交给右侧独立的「取消」按钮）；未投票时可点投票
        self.vote_btn.setEnabled(not voted)
        self.vote_btn.setCursor(Qt.PointingHandCursor)
        self.vote_btn.clicked.connect(lambda: self._vote())
        row.addWidget(self.vote_btn)
        # 独立「取消」按钮：只有已投票时才出现，语义明确，避免同一个键又投又撤
        self.cancel_btn = PushButton("取消")
        self.cancel_btn.setFixedHeight(28)
        self.cancel_btn.setCursor(Qt.PointingHandCursor)
        self.cancel_btn.setVisible(bool(voted))
        self.cancel_btn.clicked.connect(lambda: self._cancel())
        row.addWidget(self.cancel_btn)
        self._votes_label = CaptionLabel("%d 人想要" % self._votes)
        row.addWidget(self._votes_label)
        row.addStretch(1)
        site = (app.get("website") or "").strip()
        if site:
            site_btn = PushButton("官网")
            site_btn.setFixedHeight(28)
            site_btn.setCursor(Qt.PointingHandCursor)
            site_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(site)))
            row.addWidget(site_btn)
        root.addLayout(row)

    def _vote(self):
        """独立投票按钮：+1，投完把投票键置灰、露出「取消」。"""
        key = self.app.get("key", "")
        if not key:
            return
        try:
            record_wish(key)
        except Exception:
            pass
        self.vote_btn.setText("已想要")
        self.vote_btn.setEnabled(False)      # 投完置灰，取消走独立按钮
        self.cancel_btn.setVisible(True)
        # 票数立刻 +1：点了没反应会被当成"按钮是假的"
        self._votes += 1
        self._votes_label.setText("%d 人想要" % self._votes)
        if self._on_vote is not None:
            self._on_vote(key)

    def _cancel(self):
        """独立取消按钮：撤销这一票，投票键恢复可点、隐藏取消。"""
        key = self.app.get("key", "")
        if not key:
            return
        try:
            unrecord_wish(key)
        except Exception:
            pass
        self.vote_btn.setText("我想要 +1")
        self.vote_btn.setEnabled(True)
        self.cancel_btn.setVisible(False)
        # 票数立刻 -1，下限 0 不为负
        self._votes = max(0, self._votes - 1)
        self._votes_label.setText("%d 人想要" % self._votes)
        if self._on_vote is not None:
            self._on_vote(key)

    def _icon_label(self, app):
        lab = QLabel()
        lab.setFixedSize(32, 32)
        lab.setAlignment(Qt.AlignCenter)
        p = (app.get("icon") or "")
        pm = _cached_pixmap(p, 32)
        if pm is not None:
            lab.setPixmap(pm)
            return lab
        # 没有图标时按 key 取色画首字色块（十来个站点取不到图的兜底）
        name = app.get("display", "") or app.get("key", "")
        idx = sum(ord(c) for c in (app.get("key", "") or "x")) % len(_BLOCK_COLORS)
        lab.setText(name[:1])
        lab.setStyleSheet(
            "background-color:%s; color:#ffffff; border-radius:8px; "
            "font-weight:600;" % _BLOCK_COLORS[idx])
        return lab


class ReservedSection(QWidget):
    """主页下方的「预约中」分区：搜索 + 按生态分组 + 3 列轻量卡。

    默认按「我想要」票数降序——有人要的排前面，正好拿来当适配优先级。
    """

    PAGE_SIZE = 24          # 首屏只渲染这么多，剩下的点「显示更多」再建，避免一次几百个 widget
    SEARCH_DELAY_MS = 300   # 搜索防抖：否则每敲一个字都重建全部卡片（实测 0.6s/次）

    def __init__(self, apps, parent=None, on_counts=None):
        super().__init__(parent)
        self._apps = list(apps or [])
        self._page = self.PAGE_SIZE
        # 全网票数：先用上次缓存（可能过期，有总比 0 强），再异步刷新
        self._totals = _load_wish_totals()
        # 合并票数变化时回调（预约榜用它同步右上角的小榜）；传 None 即不接
        self._on_counts = on_counts
        # 投票/取消后的实时同步 worker（同一时刻只跑一个；新动作排队，跑完接着发）
        self._sync_worker = None
        self._pending_sync = None
        # 汇总拉取 worker（并发保护用）
        self._totals_worker = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        self.title = StrongBodyLabel("")
        self.title.setStyleSheet("font-size:15px; font-weight:600;")
        root.addWidget(self.title)

        self.search = SearchLineEdit()
        self.search.setPlaceholderText("搜索预约中的助手（名称 / 游戏 / 生态）")
        self.search.setFixedWidth(340)
        self.search.setClearButtonEnabled(True)
        # 搜索防抖：输入过程中每敲一个字都重建会明显卡顿，停手 300ms 再重建
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(self.SEARCH_DELAY_MS)
        self._search_timer.timeout.connect(self.rebuild)
        self.search.textChanged.connect(self._schedule_rebuild)
        # 搜索框 UI 迁到总览页顶部（布局稿定稿）；这里保留 line edit 对象作为
        # 查询状态的载体（textChanged→防抖→rebuild 管线原样），由顶部驱动

        self.groups_box = QVBoxLayout()
        self.groups_box.setSpacing(10)
        root.addLayout(self.groups_box)

        note = CaptionLabel(
            "说明：这些助手尚未完成适配，暂不提供下载安装。点「我想要」可投票，"
            "票数高的优先安排适配。「N 人想要」是全体用户的匿名投票汇总"
            "（每台机器每项只计一票；未开启统计时只显示本机票数，开启后本机投票"
            "也会匿名汇总上去——只含助手名与随机匿名 ID，不含任何本机信息）。"
            "MirrorChyan 的依赖组件（MaaFramework、dotnet10 等）是其他助手的运行依赖"
            "而非独立应用，故未列入。")
        note.setWordWrap(True)
        root.addWidget(note)

        self.rebuild()
        self._start_totals_worker()
        # 轻量周期刷新：让其它用户的新投票较快出现（未开遥测则内部直接跳过）
        self._periodic_timer = QTimer(self)
        self._periodic_timer.setInterval(90 * 1000)
        self._periodic_timer.timeout.connect(self._start_totals_worker)
        self._periodic_timer.start()

    def _start_totals_worker(self):
        """拉一次全网汇总（每轮应用生命周期一次）。没开统计就不跟服务器说话。"""
        if not _wish_totals_url() or not telemetry_enabled():
            return
        # 并发保护：已有 worker 在跑就跳过，避免多次叠加拉取
        if self._totals_worker is not None and self._totals_worker.isRunning():
            return
        self._totals_worker = WishTotalsWorker(self)
        self._totals_worker.totals_ok.connect(self._on_totals)
        self._totals_worker.start()

    def _on_card_vote(self, key):
        """卡片被投票/取消后的回调：判定方向，后台同步 + 重拉，绝不在此同步 rebuild。"""
        try:
            voted = _wish_voted().get(key, False)
        except Exception:
            voted = False
        # 只保留「最后一次」动作并排队：快速双击（投→取消）时若直接丢弃第二次，
        # 服务端会永久多一票（幂等只在重复发同一方向时生效）。排队保证最终态一致。
        self._pending_sync = (key, "wish" if voted else "unwish")
        self._drain_sync()

    def _drain_sync(self):
        """顺序消费排队的同步动作：当前 worker 跑完再发下一个，避免并发下方向错乱。"""
        if self._pending_sync is None:
            return
        try:
            if self._sync_worker is not None and self._sync_worker.isRunning():
                return  # 在跑：等它的 finished 再继续 drain
        except Exception:
            pass
        key, kind = self._pending_sync
        self._pending_sync = None
        try:
            self._sync_worker = WishSyncWorker(key, kind, self)
            self._sync_worker.totals_ok.connect(self._on_totals)
            self._sync_worker.finished.connect(self._drain_sync)
            self._sync_worker.start()
        except Exception:
            pass

    def _on_totals(self, wishes):
        """汇总到了：换数据重建。延迟到事件循环下一拍再重建，避免在按钮信号
        回调链里同步删除正在发信号的控件（否则崩溃/异常）。"""
        self._totals = dict(wishes or {})
        QTimer.singleShot(0, self.rebuild)

    def _schedule_rebuild(self):
        """输入后重置分页并防抖重建（每敲一个字都全量重建会卡）。"""
        self._page = self.PAGE_SIZE
        self._search_timer.start()

    def _show_more(self):
        self._page += self.PAGE_SIZE
        self.rebuild()

    def set_apps(self, apps):
        """自动同步拉到新条目后更新预约清单并重建。"""
        self._apps = list(apps or [])
        self._page = self.PAGE_SIZE
        self.rebuild()

    def rebuild(self):
        _clear_layout(self.groups_box)
        q = (self.search.text() or "").strip().lower()
        items = [a for a in self._sorted() if self._match(a, q)]
        self.title.setText("预约中 · 适配中，敬请期待（%d）" % len(items))
        if not items:
            self.groups_box.addWidget(CaptionLabel("没有匹配的助手"))
            return
        shown = items[:self._page]
        counts = merge_wish_counts(self._totals, _wish_counts())
        voted = _wish_voted()
        # 通知预约榜（右栏小榜）——传合并后的同一份数据，两处数字永远一致
        if self._on_counts is not None:
            try:
                self._on_counts(counts)
            except Exception:
                pass
        for eco in _ECOSYSTEM_ORDER:
            group = [a for a in shown
                     if (a.get("ecosystem") or "standalone") == eco]
            if not group:
                continue
            h = CaptionLabel(_ECOSYSTEM_LABEL.get(eco, eco))
            h.setStyleSheet("font-weight:600;")
            self.groups_box.addWidget(h)
            grid = QGridLayout()
            grid.setSpacing(10)
            for i, a in enumerate(group):
                key = a.get("key", "")
                grid.addWidget(ReservedCard(
                    a, int(counts.get(key, 0) or 0),
                    bool(voted.get(key)), on_vote=self._on_card_vote),
                    i // 3, i % 3)
            wrap = QWidget()
            wrap.setLayout(grid)
            self.groups_box.addWidget(wrap)

        left = len(items) - len(shown)
        if left > 0:
            more = PushButton("显示更多（还有 %d 个）" % left)
            more.setFixedHeight(30)
            more.setCursor(Qt.PointingHandCursor)
            more.clicked.connect(self._show_more)
            self.groups_box.addWidget(more)

    def _sorted(self):
        # 排序用合并后的票数（全网汇总 + 本机），与卡片显示同一数据源
        counts = merge_wish_counts(self._totals, _wish_counts())
        return sorted(
            self._apps,
            key=lambda a: (-int(counts.get(a.get("key", ""), 0) or 0),
                           a.get("display", "")))

    def _match(self, a, q):
        if not q:
            return True
        hay = " ".join([a.get("display", ""), a.get("game", ""),
                        a.get("ecosystem", ""), a.get("key", "")]).lower()
        return q in hay


# ===== 预约目录自动同步（MirrorChyan 稳定渠道）=====
# 启动后台拉一次 MirrorChyan 项目页，把新增的「游戏工具」并入预约清单：
#   · 只增不删（旧条目、手工字段如 repo 全部保留）
#   · 新条目图标下到 .cache/mc_icons/<key>.png（打包只读时失败则走色块回退）
#   · 24h 节流、失败静默 —— 不阻塞主页、不弹窗
_MC_PROJECTS_URL = "https://mirrorchyan.com/zh/projects?channel=stable"
_MC_SYNC_TTL = 24 * 3600
_MC_DEP_KEYS = {"dotnet10", "MaaFramework", "MaaCommonAssets", "MFAAvalonia",
                "MFAWPF", "MFW-PyQt6", "MXU"}
_MC_SUPPORTED_KEYS = {"okww", "ok-nte", "ok-end-field", "MaaEnd", "ZZZ-OneDragon"}


def _mc_cache_path():
    return os.path.join(_cache_dir(), "reserved_catalog.json")


def _mc_icons_dir():
    return os.path.join(_cache_dir(), "mc_icons")


def _mc_abs(u):
    u = (u or "").strip()
    if not u:
        return ""
    if u.startswith("http"):
        return u
    if u.startswith("//"):
        return "https:" + u
    return "https://mirrorchyan.com" + (u if u.startswith("/") else "/" + u)


def _mc_classify(item):
    rid = (item.get("resource") or item.get("rid") or "").strip()
    url = (item.get("url") or "").lower()
    if rid.startswith("ok") or "ok-script" in url or "/ok-" in url:
        return "ok-script"
    if rid.lower().startswith(("maa", "mra", "maat", "mbcc", "mcca")) \
            or "maaframework" in url or "/maa" in url:
        return "maa"
    return "standalone"


def _mc_iter_objects(html, start_key):
    out = []
    for m in re.finditer(re.escape('{"%s"' % start_key), html):
        i = m.start()
        depth = 0
        end = None
        for j in range(i, len(html)):
            if html[j] == "{":
                depth += 1
            elif html[j] == "}":
                depth -= 1
                if depth == 0:
                    end = j + 1
                    break
        if end:
            try:
                out.append(json.loads(html[i:end]))
            except Exception:
                pass
    return out


class MirrorReservedWorker(object):
    """同步 MirrorChyan 稳定渠道项目 → 合并进预约清单（只增不删）。

    纯对象、无 Qt 线程：由 OverviewPage 放到 daemon 线程里跑，避免 QThread 在
    应用退出瞬间「Destroyed while running」崩溃。
    """

    def __init__(self, base_apps):
        self._base = [a for a in (base_apps or []) if isinstance(a, dict)]

    def sync(self):
        try:
            return self._sync()
        except Exception:
            return list(self._base)

    def _fetch_items(self):
        req = urllib.request.Request(_MC_PROJECTS_URL,
                                     headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=25) as r:
            html = r.read().decode("utf-8", "replace")
        html = html.replace('\\"', '"').replace("\\\\", "\\")
        seen, uniq = set(), []
        for it in _mc_iter_objects(html, "type_id"):
            rid = (it.get("resource") or it.get("rid") or "").strip()
            if rid and rid not in seen:
                seen.add(rid)
                uniq.append(it)
        return uniq

    def _ensure_icon(self, key, mc_image, website):
        d = _mc_icons_dir()
        dst = os.path.join(d, "%s.png" % key)
        try:
            if os.path.exists(dst) and os.path.getsize(dst) > 0:
                return dst
            os.makedirs(d, exist_ok=True)
        except Exception:
            return dst
        urls = []
        if mc_image:
            urls.append(_mc_abs(mc_image))
        if website:
            urls.append(_mc_abs(website).rstrip("/") + "/favicon.ico")
        for u in urls:
            try:
                req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=15) as r:
                    data = r.read()
                if data and len(data) >= 100:
                    with open(dst, "wb") as f:
                        f.write(data)
                    return dst
            except Exception:
                continue
        return dst

    def _merge(self, items):
        merged = [dict(a) for a in self._base]
        have = {(a.get("key") or "").strip() for a in merged if isinstance(a, dict)}
        for it in items:
            if (it.get("type_id") or "").strip() != "GameTools":
                continue
            rid = (it.get("resource") or it.get("rid") or "").strip()
            if not rid or rid in _MC_DEP_KEYS or rid in _MC_SUPPORTED_KEYS or rid in have:
                continue
            # 「异环 ok-nte」的 zip 变体已由正式条目覆盖，跳过
            if rid == "ok-nte-zip":
                continue
            name = (it.get("name") or "").strip() or rid
            desc = (it.get("desc") or "").strip()
            m = re.search(r"《(.+?)》", desc)
            website = (it.get("url") or "").strip() or \
                ("https://mirrorchyan.com/zh/projects?rid=%s" % rid)
            icon = self._ensure_icon(rid, (it.get("image") or "").strip(), website)
            entry = {
                "key": rid, "display": name, "reserved": True,
                "ecosystem": _mc_classify(it),
                "game": m.group(1) if m else "",
                "rid": rid, "mc_image": (it.get("image") or "").strip(),
                "icon": icon, "website": website,
                "auto_added": True,
            }
            merged.append(entry)
            have.add(rid)
        return merged

    def _sync(self):
        now = time.time()
        cache = _load_json(_mc_cache_path())
        if isinstance(cache, dict) and isinstance(cache.get("apps"), list) \
                and now - float(cache.get("updated_at") or 0) < _MC_SYNC_TTL:
            # 缓存新鲜：base 优先（保留本地改动），缓存里多出来的自动条目补进来
            merged = [dict(a) for a in self._base]
            have = {(a.get("key") or "").strip() for a in merged}
            for a in cache["apps"]:
                if isinstance(a, dict) and (a.get("key") or "").strip() not in have:
                    merged.append(a)
                    have.add((a.get("key") or "").strip())
            return merged
        items = self._fetch_items()
        merged = self._merge(items)
        try:
            _save_json(_mc_cache_path(), {"updated_at": now, "apps": merged})
        except Exception:
            pass
        return merged


class OverviewPage(QWidget):
    """总览页：横幅轮播 + 榜单 + 正式助手卡片网格 + 下方预约区（整页可滚动）。

    AUTO-MAS 的入口在**右上角**（不放进卡片网格、也不占侧栏）：
    它是「管这些助手本体」的编排插件，不是第 7 个游戏助手，摆平级会误导。
    """

    sig_open_detail = Signal(str)
    sig_open_mas = Signal()          # 点右上角「AUTO-MAS 任务编排」
    _mc_done = Signal(list)          # 预约目录自动同步完成（跨线程回主线程用）
    _tt_done = Signal()              # TapTap 海报更新完成
    _sra_done = Signal()             # SRA 版本图更新完成

    def __init__(self, apps, cards, on_scan=None, reserved=None):
        super().__init__()
        self._apps = apps
        self._cards = cards
        self._reserved = list(reserved or [])
        self.overview_cards = []
        # 榜单三维合成的两个数据源（key -> 数据）：
        #   _gh_stats      官方 6 仓的 GitHub 统计兜底（GitHubStatsWorker）
        #   _catalog_stats 全目录三维（CatalogDownloadsWorker，服务端/直连）
        self._gh_stats = {}
        self._catalog_stats = {}
        self._mas_state = "off"

        # 整页放进滚动区：预约条目有几十条，不下滑就看不到，不能让页面无限长
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea{border:none; background:transparent;}")
        inner = QWidget()
        outer.addWidget(scroll)
        root = QVBoxLayout(inner)
        root.setContentsMargins(28, 22, 28, 22)
        root.setSpacing(16)
        scroll.setWidget(inner)

        # 第一行（布局稿定稿）：搜索输入框占主体，右侧 AUTO-MAS 入口 + 扫描按钮。
        # 原来的「总览：点卡片…」说明文字并入卡片下方的 grid_foot，不再单占一行。
        search_row = QHBoxLayout()
        self.search_box = SearchLineEdit()
        self.search_box.setPlaceholderText("搜索助手 / 预约条目（名称 / 游戏 / 生态）")
        self.search_box.setClearButtonEnabled(True)
        self.search_box.setFixedHeight(32)
        # 防抖 300ms：每敲一个字都重建网格会卡，停手再过滤（与预约区同一策略）
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(300)
        self._search_timer.timeout.connect(self._apply_search_filter)
        self.search_box.textChanged.connect(lambda _t: self._search_timer.start())
        search_row.addWidget(self.search_box, stretch=1)

        # AUTO-MAS 入口（状态灯 + 按钮 + 定位说明），与「扫描游戏」同排
        self.mas_box = QWidget()
        mb = QHBoxLayout(self.mas_box)
        mb.setContentsMargins(0, 0, 0, 0)
        mb.setSpacing(8)
        self.mas_dot = QLabel("●")
        self.mas_dot.setFixedWidth(12)
        self.mas_dot.setStyleSheet("color:#8a8d96; font-size:14px;")
        mb.addWidget(self.mas_dot)
        self.mas_btn = PushButton("AUTO-MAS 任务编排")
        self.mas_btn.setFixedHeight(32)
        self.mas_btn.setCursor(Qt.PointingHandCursor)
        self.mas_btn.clicked.connect(self.sig_open_mas)
        mb.addWidget(self.mas_btn)
        self.mas_cap = CaptionLabel("编排插件 · 未启动")
        self.mas_cap.setStyleSheet("color:#8a8d96;")
        mb.addWidget(self.mas_cap)
        # 全部更新（用户定稿）：≥2 张卡有更新时显示，串行队列逐个下载+应用
        self.update_all_btn = PrimaryPushButton("全部更新")  # 主题蓝底白字：这是页面主行动入口，要和扫描/编排按钮区分开
        self.update_all_btn.setFixedHeight(32)
        self.update_all_btn.setCursor(Qt.PointingHandCursor)
        self.update_all_btn.clicked.connect(self._on_update_all_clicked)
        self.update_all_btn.setVisible(False)
        search_row.addWidget(self.update_all_btn)
        self._uq_infobar = None
        self._update_queue = None
        self._uq_timer = QTimer(self)
        self._uq_timer.setInterval(15000)
        self._uq_timer.timeout.connect(self._refresh_update_all_btn)
        self._uq_timer.start()
        QTimer.singleShot(300, self._refresh_update_all_btn)

        search_row.addWidget(self.mas_box)
        self.mas_box.setToolTip(
            "AUTO-MAS 不是游戏助手，是「管这些助手」的多账号任务编排插件：\n"
            "帮你把已装好的助手按队列/定时跑起来，看状态与日志。\n"
            "入口在这里而不放侧栏，是因为它与 6 个游戏助手不是同一层级。")
        # 装没装由 Launcher 在挂好后告知；这里先按「已装」初始化，避免首帧闪烁
        self._mas_installed = True

        self.scan_btn = PushButton("🔍 扫描游戏")
        self.scan_btn.setFixedHeight(32)
        self.scan_btn.setCursor(Qt.PointingHandCursor)
        if on_scan is not None:
            self.scan_btn.clicked.connect(on_scan)
        else:
            self.scan_btn.setEnabled(False)
        search_row.addWidget(self.scan_btn)
        root.addLayout(search_row)

        # 轮播整行（圆点/箭头/自动播放原样，只是不再与榜单分栏）
        self.carousel = BannerCarousel()
        self.carousel.sig_open_detail.connect(self.sig_open_detail)
        root.addWidget(self.carousel)

        # 五榜横排（窄窗自动出横向滚动条，见 RankRail）；行点击跳二级详情
        self.rank_rail = RankRail(apps, reserved_apps=self._reserved)
        self.rank_rail.row_clicked.connect(self._on_rank_row_clicked)
        root.addWidget(self.rank_rail)
        self._refresh_banner()
        self._start_stats_worker()

        self._card_grid = QGridLayout()
        self._card_grid.setSpacing(16)
        for i, app in enumerate(apps):
            card = cards.get(app.get("key", ""))
            if card is None:
                continue
            oc = OverviewCard(app, card)
            oc.sig_open_detail.connect(self.sig_open_detail)
            self.overview_cards.append(oc)
            self._card_grid.addWidget(oc, i // 3, i % 3)
        root.addLayout(self._card_grid)
        # 搜索无匹配时的占位（有匹配时隐藏）
        self._grid_empty = CaptionLabel("没有匹配的助手本体")
        self._grid_empty.setStyleSheet("color:#8a8d96;")
        self._grid_empty.setVisible(False)
        root.addWidget(self._grid_empty)

        # 网格下方点明层级：上面这些是「游戏助手本体」，右上角那个是编排插件
        # （用户反馈：MAS 和游戏助手不是同一层级，摆在侧栏/网格里会误导）
        self._grid_foot_total = len(self.overview_cards)
        self.grid_foot = CaptionLabel(self._grid_foot_text(self._grid_foot_total))
        self.grid_foot.setStyleSheet("color:#8a8d96;")
        self.grid_foot.setWordWrap(True)
        root.addWidget(self.grid_foot)

        # 下方的预约区：只展示、投票，不提供安装
        if self._reserved:
            self.reserved_section = ReservedSection(
                self._reserved, on_counts=self._on_wish_counts)
            root.addSpacing(8)
            root.addWidget(self.reserved_section)

        root.addStretch(1)

        # 预约目录自动同步（MirrorChyan 稳定渠道）：启动后台拉一次，新增自动并入
        # 预约区（只增不删，24h 节流，失败静默）——用户不必再手动跑脚本。
        self._mc_worker = None
        self._mc_done.connect(self._on_mc_reserved)
        self._tt_busy = False
        self._tt_done.connect(self._on_tt_done)
        self._sra_busy = False
        self._sra_done.connect(self._on_sra_done)
        QTimer.singleShot(1500, self._start_mc_sync)

        # 并入全局心跳。总览页本身**不扫进程**——它只读各卡片的 snapshot()。
        # 连接顺序上 AppCard 先注册（Launcher 先建卡后建总览页），Qt 按连接顺序
        # 调用槽，故这里刷到的必是本轮最新值，不会出现"总览滞后一拍"。
        # 动效：给总览页内按钮/榜单行装按压反馈（参考 Astryx，按下叠淡遮罩）
        try:
            from PySide6.QtWidgets import QWidget as _QW
            for _b in self.findChildren(_QW):
                _cn = _b.metaObject().className()
                if _cn in ("PushButton", "QPushButton", "_ClickableRow"):
                    _install_press_feedback(_b)
        except Exception:
            pass

        heartbeat().tick.connect(self.refresh)

    def _grid_foot_text(self, shown):
        """卡片下方的层级说明。搜索过滤时 N 跟着变，避免文案说 6 个只显示 2 个。"""
        return ("以上 %d 个是游戏助手本体，点卡片进详情页，状态每 5 秒自动刷新；"
                "搜索框右侧「AUTO-MAS 任务编排」是管它们的编排插件"
                "（多账号队列 / 定时 / 日志），不是又一个助手。" % shown)

    def _apply_search_filter(self):
        """顶部搜索 → 官方卡片过滤 + 预约区过滤（同一查询，防抖后执行）。

        官方卡片对象常驻 self.overview_cards，这里只把不匹配的移出布局
        （不可见），清空搜索即恢复 —— 不销毁重建，心跳刷新不断线。
        """
        q = (self.search_box.text() or "").strip().lower()
        while self._card_grid.count():
            it = self._card_grid.takeAt(0)
            w = it.widget()
            if w is not None:
                w.setVisible(False)
        shown = 0
        for oc in self.overview_cards:
            a = getattr(oc, "app", {}) or {}
            hay = " ".join([a.get("display", ""), a.get("game", ""),
                            a.get("ecosystem", ""), a.get("key", "")]).lower()
            if not q or q in hay:
                self._card_grid.addWidget(oc, shown // 3, shown % 3)
                oc.setVisible(True)
                shown += 1
        self._grid_empty.setVisible(shown == 0 and bool(q))
        self.grid_foot.setText(self._grid_foot_text(shown))
        # 预约区复用它内部的搜索框对象驱动（textChanged→防抖→rebuild 管线不变）
        rs = getattr(self, "reserved_section", None)
        if rs is not None:
            rs.search.setText(self.search_box.text() or "")

    # ===== 全部更新队列（用户定稿） =====
    def _refresh_update_all_btn(self):
        """统计可更新卡片数：≥2 显示「全部更新 (N)」，否则隐藏。"""
        try:
            n = len(self._collect_update_jobs())
        except Exception:
            n = 0
        self.update_all_btn.setVisible(n >= 2)
        self.update_all_btn.setText(f"全部更新 ({n})" if n >= 2 else "全部更新")

    def _collect_update_jobs(self):
        """收集可更新任务：badge 带「可更新 <tag>」的卡片（MirrorUpdater 路线）。

        lite/generic 卡走各自 worker，v1 队列不覆盖（它们的更新按钮照旧单走）。
        """
        jobs = []
        # 注意：遍历的是 AppCard（self._cards，有 snapshot/update 状态），
        # 不是 overview_cards —— 那是展示卡 OverviewCard，没有 snapshot，
        # 遍历它会静默收集到 0 个（实机：按钮永不出现）。
        for card in getattr(self, "_cards", {}).values():
            try:
                snap = card.snapshot()
            except Exception:
                continue
            if not snap.get("installed") or not snap.get("has_update"):
                continue
            badge = snap.get("badge") or ""
            if not badge.startswith("可更新"):
                continue
            target = badge.replace("可更新", "").strip()
            profile = getattr(card, "profile", {}) or {}
            git_url = (profile.get("git_url") or "").strip()
            if not target or not git_url:
                continue
            jobs.append({
                "key": card.app.get("key", ""),
                "display": card.app.get("display", card.app.get("key", "")),
                "app": card.app,
                "target": target,
                "git_url": git_url,
            })
        return jobs

    def _on_update_all_clicked(self):
        jobs = self._collect_update_jobs()
        if len(jobs) < 2:
            return
        names = "、".join(j["display"] for j in jobs)
        resp = QMessageBox.question(
            self, "全部更新",
            f"将依次更新 {len(jobs)} 个助手：{names}\n\n"
            "· 应用阶段会关闭对应运行中的助手\n"
            "· 队列逐个执行，前面的失败不影响后面的\n\n确认开始？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if resp != QMessageBox.Yes:
            return
        self._update_queue = _UpdateQueue(self)
        self._update_queue.item_started.connect(self._on_uq_started)
        self._update_queue.finished.connect(self._on_uq_finished)
        self._update_queue.enqueue(jobs)
        self._update_queue.start()

    def _close_uq_infobar(self):
        try:
            ib = getattr(self, "_uq_infobar", None)
            if ib is not None:
                ib.close()
                self._uq_infobar = None
        except Exception:
            pass

    def _on_uq_started(self, key, display, target):
        """每个条目开始：InfoBar 换成当前进度（条目粒度，足够判断跑到哪了）。"""
        self._close_uq_infobar()
        try:
            q = self._update_queue
            done = q._i if q else 0
            total = len(q._jobs) if q else 0
            self._uq_infobar = InfoBar.info(
                title=f"全部更新 {done + 1}/{total}",
                content=f"正在更新 {display} → {target}",
                orient=Qt.Horizontal, isClosable=False,
                position=InfoBarPosition.TOP, duration=-1, parent=self)
        except Exception:
            pass

    def _on_uq_finished(self, ok_count, fails):
        self._close_uq_infobar()
        try:
            if not fails:
                InfoBar.success(title="全部更新完成",
                                content=f"{ok_count} 个助手已更新到最新版本",
                                orient=Qt.Horizontal, isClosable=True,
                                position=InfoBarPosition.TOP, duration=5000,
                                parent=self)
            else:
                names = "、".join(f[0] for f in fails)
                InfoBar.warning(title="部分更新失败",
                                content=(f"成功 {ok_count} 个；失败：{names}"
                                         "（详情见对应卡片的更新弹窗）"),
                                orient=Qt.Horizontal, isClosable=True,
                                position=InfoBarPosition.TOP, duration=8000,
                                parent=self)
        except Exception:
            pass

    def _on_rank_row_clicked(self, key):
        """榜单行点击分流：官方助手 → 二级详情；预约条目（无详情页）→ 官网。"""
        if key in self._cards:
            self.sig_open_detail.emit(key)
            return
        for a in self._reserved:
            if a.get("key", "") == key:
                site = (a.get("website") or "").strip()
                if site:
                    QDesktopServices.openUrl(QUrl(site))
                return

    def _on_wish_counts(self, counts):
        """预约区票数变了（含汇总到达）→ 同步右栏「预约榜」。"""
        try:
            self.rank_rail.set_wish_rows(counts)
        except Exception:
            pass

    def _refresh_banner(self):
        try:
            self.carousel.set_slides(build_banner_slides(self._apps, self._cards))
        except Exception:
            # 轮播是锦上添花，任何异常都不能拖垮总览页
            pass
        self._maybe_fetch_posters()
        self._maybe_fetch_sra_posters()
        self._maybe_fetch_taptap_posters()

    def _maybe_fetch_sra_posters(self):
        """后台按 sra_game 拉各游戏当前版本 cover（daemon 线程，节流，失败静默）。"""
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            return
        if getattr(self, "_sra_busy", False):
            return
        apps = [a for a in self._apps
                if isinstance(a, dict) and not a.get("reserved")
                and str(a.get("sra_game") or "").strip()]
        if not apps:
            return
        meta = _load_json(_sra_meta_path())
        if not isinstance(meta, dict):
            meta = {}
        now = time.time()
        need = False
        for a in apps:
            k = a.get("key", "")
            prev = meta.get(k) if isinstance(meta.get(k), dict) else {}
            if now - float(prev.get("fetched_at") or 0) >= _SRA_TTL \
                    or not os.path.exists(_sra_poster_path(k)):
                need = True
                break
        if not need:
            return
        self._sra_busy = True

        def _work():
            changed = False
            try:
                changed = _sync_sra_posters(apps)
            except Exception:
                changed = False
            self._sra_busy = False
            if changed:
                try:
                    self._sra_done.emit()
                except Exception:
                    pass

        try:
            threading.Thread(target=_work, daemon=True).start()
        except Exception:
            self._sra_busy = False

    def _on_sra_done(self):
        self._refresh_banner()

    def _maybe_fetch_taptap_posters(self):
        """后台按 taptap_id 拉各助手的当前版本 banner 图（daemon 线程，节流，失败静默）。"""
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            return
        if getattr(self, "_tt_busy", False):
            return
        apps = [a for a in self._apps
                if isinstance(a, dict) and not a.get("reserved")
                and str(a.get("taptap_id") or "").strip()]
        if not apps:
            return
        meta = _load_json(_tt_meta_path())
        if not isinstance(meta, dict):
            meta = {}
        now = time.time()
        need = False
        for a in apps:
            k = a.get("key", "")
            prev = meta.get(k) if isinstance(meta.get(k), dict) else {}
            if now - float(prev.get("fetched_at") or 0) >= _TT_TTL \
                    or not os.path.exists(_tt_poster_path(k)):
                need = True
                break
        if not need:
            return
        self._tt_busy = True

        def _work():
            changed = False
            try:
                changed = _sync_taptap_posters(apps)
            except Exception:
                changed = False
            self._tt_busy = False
            if changed:
                try:
                    self._tt_done.emit()
                except Exception:
                    pass

        try:
            threading.Thread(target=_work, daemon=True).start()
        except Exception:
            self._tt_busy = False

    def _on_tt_done(self):
        self._refresh_banner()

    def _maybe_fetch_posters(self):
        """为「配了 poster 但本地没缓存」的 app 后台补下一张图。

        只下没缓存的；失败的 URL 记入 _POSTER_FAILED，本进程不再重试，
        避免 5 秒心跳反复拉一个死链。
        """
        try:
            w0 = getattr(self, "_poster_worker", None)
            if w0 is not None and w0.isRunning():
                return
            items = []
            for app in self._apps:
                if app.get("reserved"):
                    continue
                url = (app.get("poster") or "").strip()
                key = app.get("key", "")
                if not url or not key or url in _POSTER_FAILED:
                    continue
                if poster_for(key, url):      # 已有可用缓存
                    continue
                items.append((key, url))
            if not items:
                return
            w = PosterWorker(items, parent=self)
            w.sig_done.connect(self._on_poster_done)
            self._poster_worker = w
            w.start()
        except Exception:
            pass

    def _on_poster_done(self, key):
        """海报落盘：重画轮播让它用上新图（poster_for 此时能读到缓存）。"""
        try:
            self._poster_worker = None
        except Exception:
            pass
        self._refresh_banner()

    def _start_mc_sync(self):
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            return  # 测试/无界面环境不联网
        base = list(self._reserved)

        def _work():
            merged = MirrorReservedWorker(base).sync()
            try:
                self._mc_done.emit(merged)
            except Exception:
                pass

        try:
            threading.Thread(target=_work, daemon=True).start()
        except Exception:
            pass

    def _on_mc_reserved(self, merged):
        try:
            if not isinstance(merged, list) or len(merged) <= len(self._reserved):
                return
            self._reserved = merged
            rs = getattr(self, "reserved_section", None)
            if rs is not None:
                rs.set_apps(merged)
            rr = getattr(self, "rank_rail", None)
            if rr is not None:
                rr.set_reserved(merged)
        except Exception:
            pass

    def _stats_repo_map(self):
        """统计仓库映射：官方 6 个 + （配了 GitHub 令牌时）全目录预约仓库。

        没配令牌时只拉官方 6 个——匿名 GitHub API 配额 60/小时，拉全目录不够用；
        配了令牌（5000/小时）一轮就能把 61 个仓库拉全，BGI 等预约项目也能上榜。
        """
        m = dict(_GITHUB_REPOS)
        if github_authenticated():
            try:
                for repo, key in _catalog_repos(getattr(self, "_reserved", []) or [], {}):
                    m.setdefault(key, repo)
            except Exception:
                pass
        return m

    def _start_stats_worker(self):
        """先用缓存立即渲染，过期/失败超时才后台拉新——主页加载永远不等网络。"""
        try:
            cache = _load_json(_github_stats_path())
            now = time.time()
            repos = cache.get("repos") or {}
            if repos:
                self._gh_stats = repos
                self._refresh_rank_boards()
            fresh = now - float(cache.get("fetched_at") or 0) < _STATS_TTL_SEC
            recent_fail = (now - float(cache.get("attempted_at") or 0)
                           < _STATS_RETRY_SEC)
            if not fresh and not recent_fail:
                self._stats_worker = GitHubStatsWorker(self._stats_repo_map())
                self._stats_worker.done.connect(self._on_stats_done)
                self._stats_worker.start()
            # 下载榜：先用缓存渲染，再限量分批拉全目录（官方 + 预约）
            dl = _load_json(_repo_downloads_path())
            stores = dl.get("repos") or {}
            if stores:
                self._catalog_stats = _catalog_stats_by_key(stores, self._reserved)
                self._refresh_rank_boards()
            self._catalog_dl_worker.done.connect(self._on_catalog_stats)
            self._catalog_dl_worker.start()
        except Exception:
            pass

    def _on_catalog_stats(self, by_key):
        """全目录三维到达（worker 信号）→ 存下并合成刷新三块榜。"""
        self._catalog_stats = dict(by_key or {})
        self._refresh_rank_boards()

    def _on_stats_done(self, repos):
        """官方 6 仓的 GitHub 统计兜底到达 → 合成刷新。"""
        self._gh_stats = dict(repos or {})
        self._refresh_rank_boards()

    def _refresh_rank_boards(self):
        """星标/活跃/下载三榜的合成口径：
           全目录数据（catalog）优先，官方 GitHub 统计兜底缺失维度；
           星标/活跃两榜喂 set_github（预约 key 也收），下载榜喂
           set_catalog_downloads（{key: int}）。"""
        cat = self._catalog_stats or {}
        gh = self._gh_stats or {}
        stars, act = {}, {}
        for k in set(cat) | set(gh):
            c, g = (cat.get(k) or {}), (gh.get(k) or {})
            if isinstance(c.get("stars"), int):
                stars[k] = c["stars"]
            elif isinstance(g.get("stars"), int):
                stars[k] = g["stars"]
            if isinstance(c.get("commits30d"), int):
                act[k] = c["commits30d"]
            elif isinstance(g.get("commits30d"), int):
                act[k] = g["commits30d"]
        combined = {k: {"stars": stars.get(k), "commits30d": act.get(k)}
                    for k in set(stars) | set(act)}
        self.rank_rail.set_github(combined)
        dl = {k: v["downloads"] for k, v in cat.items()
              if isinstance(v.get("downloads"), int)}
        self.rank_rail.set_catalog_downloads(dl)
    def set_mas_available(self, on):
        """mas_enabled=false 时整块入口隐藏（功能未启用，不给假入口）。"""
        try:
            self.mas_box.setVisible(bool(on))
            self.grid_foot.setVisible(bool(on))
        except Exception:
            pass

    def set_mas_installed(self, installed):
        """标记本机是否已装 AUTO-MAS（决定状态栏显示「未安装」还是「未启动」）。"""
        self._mas_installed = bool(installed)
        # 立刻重刷一次文案（状态没变也要更新）
        self.set_mas_status(getattr(self, "_mas_state", "stopped"))

    def set_mas_status(self, state, detail=""):
        """更新右上角状态灯与说明（由 MasPage.sig_status 推送，不额外轮询）。"""
        self._mas_state = state or "off"
        color = {"off": "#8a8d96", "stopped": "#8a8d96", "starting": "#EF9F27",
                 "ready": "#639922", "stopping": "#EF9F27",
                 "failed": "#E24B4A"}.get(self._mas_state, "#8a8d96")
        text = {"off": "编排插件 · 未启用", "stopped": "编排插件 · 未启动",
                "starting": "编排插件 · 启动中…", "ready": "编排插件 · 运行中",
                "stopping": "编排插件 · 停止中…",
                "failed": "编排插件 · 不可用"}.get(self._mas_state, "编排插件")
        # 没装过时「stopped」要说成「未安装」，否则用户以为装了只是没启动
        if self._mas_state in ("stopped", "off") and not getattr(self, "_mas_installed", True):
            text = "编排插件 · 未安装（点此下载）"
            color = "#8a8d96"
        try:
            self.mas_dot.setStyleSheet("color:%s; font-size:14px;" % color)
            self.mas_cap.setText(text)
            self.mas_cap.setStyleSheet(
                "color:%s;" % (color if self._mas_state == "ready" else "#8a8d96"))
            tip = ("AUTO-MAS 不是游戏助手，是「管这些助手」的多账号任务编排插件：\n"
                   "帮你把已装好的助手按队列/定时跑起来，看状态与日志。\n"
                   "入口在这里而不放侧栏，是因为它与 6 个游戏助手不是同一层级。")
            if detail:
                tip += "\n\n当前：%s（%s）" % (text, detail)
            self.mas_box.setToolTip(tip)
        except Exception:
            pass

    def refresh(self):
        for oc in self.overview_cards:
            oc.refresh()
        self._refresh_banner()
        # 启动计数是纯本地文件读取，跟 5 秒轮询一起刷即可
        try:
            self.rank_rail.refresh_usage()
        except Exception:
            pass


class TelemetryAskDialog(QDialog):
    """首次启动问一次：要不要发匿名错误日志。

    为什么单独做成对话框、而不是塞进设置页：
      · 设置页太隐蔽 —— 绝大部分用户永远不会点开，等于永远不问你，数据永远为零；
      · 默认开又等于替用户同意 —— 一旦被发现在偷偷上报，信任就没了。
    所以：问一次、讲清楚、记住选择、之后只给一次"随时可改"的提示。

    三个按钮的语义差别很重要：
      · 「同意」= 崩溃日志 + 启动计数都发
      · 「只发崩溃」= 不发启动计数（用户在意"被统计"但愿意帮忙修 bug）
      · 「不发」= 一条都不发，只写本地日志
    """

    CHOSEN_YES = 1
    CHOSEN_CRASH_ONLY = 2
    CHOSEN_NO = 0

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("帮助改进游戏助手启动器（可选）")
        self.setModal(True)
        self.setMinimumWidth(560)
        self.choice = self.CHOSEN_NO

        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 20)
        root.setSpacing(14)

        root.addWidget(StrongBodyLabel("要不要把崩溃信息发给作者？"))

        intro = CaptionLabel(
            "程序如果崩溃了，作者看不到任何线索，只能靠猜。"
            "允许匿名上报的话，修 bug 会快很多。")
        intro.setWordWrap(True)
        root.addWidget(intro)

        # 发什么 / 不发什么，必须逐条列清 —— 含糊的"匿名"没人信
        box = CardWidget()
        bl = QVBoxLayout(box)
        bl.setContentsMargins(18, 14, 18, 14)
        bl.setSpacing(8)

        send = CaptionLabel(
            "✅ 会发送：\n"
            "   · 启动器版本号、操作系统版本、Python 版本\n"
            "   · 崩溃的错误类型与调用栈\n"
            "   · 一个随机生成的匿名 ID（只用于区分是不是同一个人，与硬件无关）")
        send.setWordWrap(True)
        bl.addWidget(send)

        notsend = CaptionLabel(
            "🚫 绝不发送：\n"
            "   · 你的用户名、电脑名、文件路径（发送前会被替换成全大写占位符）\n"
            "   · 任何 CDK / Token / 密码 / 邮箱\n"
            "   · 你装了哪些游戏、玩了多久、配置内容")
        notsend.setWordWrap(True)
        notsend.setStyleSheet("color:#2e7d32;")
        bl.addWidget(notsend)

        root.addWidget(box)

        tip = CaptionLabel(
            "选完就记住，之后不再打扰。随时可以在「设置 → 匿名错误上报」里改。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color:#888780; font-size:11px;")
        root.addWidget(tip)

        root.addStretch(1)

        row = QHBoxLayout()
        row.setSpacing(8)
        btn_no = PushButton("不发")
        btn_no.setFixedHeight(34)
        btn_no.setCursor(Qt.PointingHandCursor)
        btn_no.clicked.connect(lambda: self._pick(self.CHOSEN_NO))
        row.addWidget(btn_no)

        btn_crash = PushButton("只发崩溃日志")
        btn_crash.setFixedHeight(34)
        btn_crash.setCursor(Qt.PointingHandCursor)
        btn_crash.setToolTip("上报崩溃信息，但不发送启动计数")
        btn_crash.clicked.connect(lambda: self._pick(self.CHOSEN_CRASH_ONLY))
        row.addWidget(btn_crash)

        row.addStretch(1)

        btn_yes = PrimaryPushButton("同意，帮助改进")
        btn_yes.setFixedHeight(34)
        btn_yes.setCursor(Qt.PointingHandCursor)
        btn_yes.clicked.connect(lambda: self._pick(self.CHOSEN_YES))
        row.addWidget(btn_yes)
        root.addLayout(row)

        # 关窗口 = 不发（不做"默认同意"这种小动作）
        self.choice = self.CHOSEN_NO

    def _pick(self, choice):
        self.choice = choice
        self.accept()


def ask_telemetry_on_first_run(parent=None):
    """首次启动问一次；返回是否已处理完（用户点了按钮）。"""
    if not telemetry_choice_pending():
        return False
    try:
        dlg = TelemetryAskDialog(parent)
        dlg.exec()
        c = dlg.choice
        if c == TelemetryAskDialog.CHOSEN_YES:
            save_telemetry_choice(True, ping=True)
        elif c == TelemetryAskDialog.CHOSEN_CRASH_ONLY:
            save_telemetry_choice(True, ping=False)
        else:
            save_telemetry_choice(False, ping=False)
        return True
    except Exception:
        return False


class ScheduleDialog(QDialog):
    """设置 → 定时运行：周计划列表 + 唤醒/防休眠。

    读写 config.json 的 schedule 段。周计划每条 = 助手 + 星期 + 时间。
    保存时顺带同步 Windows 计划任务（launcher_schedule.WakeTaskService）。
    """

    _DAYS = (("一", 0), ("二", 1), ("三", 2), ("四", 3), ("五", 4), ("六", 5), ("日", 6))

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("定时运行")
        self.resize(820, 640)
        self.setMinimumSize(640, 480)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowContextHelpButtonHint)
        self._apps = [a for a in LIVE_APPS if a.get("key")]
        cfg = _load_cfg_safe()
        sch = cfg.get("schedule")
        self._sch = dict(sch) if isinstance(sch, dict) else {}
        self._rows = []

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 16)
        root.setSpacing(10)

        root.addWidget(StrongBodyLabel("定时运行"))
        tip = CaptionLabel(
            "按周计划自动启动选定的助手。到点没开机/没运行也认（7 天内补一次）。"
            "开启「唤醒电脑」后，用 Windows 计划任务提前几分钟把启动器拉起来。")
        tip.setWordWrap(True)
        root.addWidget(tip)

        self.enabled_chk = CheckBox("启用定时运行")
        self.enabled_chk.setCursor(Qt.PointingHandCursor)
        self.enabled_chk.setChecked(bool(self._sch.get("enabled")))
        root.addWidget(self.enabled_chk)

        self.rows_box = QVBoxLayout()
        self.rows_box.setSpacing(6)
        root.addLayout(self.rows_box)

        add_row = QHBoxLayout()
        self.add_btn = PushButton("+ 添加一条定时")
        self.add_btn.setFixedHeight(30)
        self.add_btn.setCursor(Qt.PointingHandCursor)
        self.add_btn.clicked.connect(lambda: self._add_row(None))
        add_row.addWidget(self.add_btn)
        add_row.addStretch(1)
        root.addLayout(add_row)

        opt = QHBoxLayout()
        opt.setSpacing(8)
        opt.addWidget(CaptionLabel("提前唤醒"))
        self.lead_combo = ComboBox()
        _lead_opts = _schedule.WAKE_LEAD_MINUTE_OPTIONS if _schedule else (1, 2, 5, 10)
        for _v in _lead_opts:
            self.lead_combo.addItem("%d 分钟" % _v, userData=_v)
        try:
            _cur_lead = int(self._sch.get("wake_lead_minutes") or 5)
        except Exception:
            _cur_lead = 5
        try:
            self.lead_combo.setCurrentIndex(list(_lead_opts).index(_cur_lead))
        except Exception:
            pass
        opt.addWidget(self.lead_combo)
        self.wake_chk = CheckBox("唤醒电脑（睡眠中也能按时启动）")
        self.wake_chk.setCursor(Qt.PointingHandCursor)
        self.wake_chk.setChecked(bool(self._sch.get("wake_to_run")))
        opt.addWidget(self.wake_chk)
        opt.addStretch(1)
        root.addLayout(opt)

        wrow = QHBoxLayout()
        wrow.setSpacing(8)
        self.wake_state_lbl = CaptionLabel("")
        wrow.addWidget(self.wake_state_lbl)
        self.wake_enable_btn = PushButton("启用允许唤醒计时器")
        self.wake_enable_btn.setFixedHeight(28)
        self.wake_enable_btn.setCursor(Qt.PointingHandCursor)
        self.wake_enable_btn.clicked.connect(self._on_enable_wake_timers)
        wrow.addWidget(self.wake_enable_btn)
        wrow.addStretch(1)
        root.addLayout(wrow)

        self.next_lbl = CaptionLabel("")
        self.next_lbl.setWordWrap(True)
        root.addWidget(self.next_lbl)
        root.addStretch(1)

        btns = QHBoxLayout()
        btns.addStretch(1)
        self.cancel_btn = PushButton("取消")
        self.cancel_btn.setFixedSize(96, 32)
        self.cancel_btn.clicked.connect(self.reject)
        btns.addWidget(self.cancel_btn)
        self.save_btn = PrimaryPushButton("保存")
        self.save_btn.setFixedSize(96, 32)
        self.save_btn.clicked.connect(self._on_save)
        btns.addWidget(self.save_btn)
        root.addLayout(btns)

        for e in (self._sch.get("entries") or []):
            self._add_row(e if isinstance(e, dict) else None)
        self._refresh_wake_timer_state()
        self._refresh_next_label()

    def _refresh_wake_timer_state(self):
        try:
            ac, dc = _schedule.WakeTimerPolicy.read()
            cn = {"enabled": "已启用", "disabled": "已禁用",
                  "important_only": "仅重要计时器", "unknown": "未知"}
            self.wake_state_lbl.setText(
                "允许唤醒计时器：%s（电池：%s）" % (cn.get(ac, ac), cn.get(dc, dc)))
            self.wake_enable_btn.setEnabled(ac != "enabled")
        except Exception:
            pass

    def _on_enable_wake_timers(self):
        try:
            ok, err = _schedule.WakeTimerPolicy.enable()
            if not ok:
                QMessageBox.warning(
                    self, "启用失败",
                    "改不了电源计划设置：\n%s\n\n可到 Windows 设置 → 电源 里手动打开「允许唤醒计时器」。" % (err or ""))
            self._refresh_wake_timer_state()
        except Exception as e:
            QMessageBox.warning(self, "启用失败", str(e))

    def _add_row(self, entry=None):
        try:
            rec = {}
            w = QWidget()
            v = QVBoxLayout(w)
            v.setContentsMargins(8, 6, 8, 6)
            v.setSpacing(3)

            top = QHBoxLayout()
            top.setSpacing(6)
            combo = ComboBox()
            keys = [a.get("key") for a in self._apps]
            for a in self._apps:
                combo.addItem(str(a.get("display") or a.get("key")), userData=a.get("key"))
            key = str((entry or {}).get("key") or "")
            if key in keys:
                combo.setCurrentIndex(keys.index(key))
            elif key:
                combo.addItem("%s（已不在列表）" % key, userData=key)
                combo.setCurrentIndex(combo.count() - 1)
            top.addWidget(combo)

            tf = LineEdit()
            tf.setFixedWidth(88)
            tf.setPlaceholderText("07:30")
            tf.setText(str((entry or {}).get("time") or "08:00"))
            top.addWidget(tf)

            del_btn = PushButton("删除")
            del_btn.setFixedSize(60, 28)
            del_btn.setCursor(Qt.PointingHandCursor)
            top.addWidget(del_btn)
            top.addStretch(1)
            v.addLayout(top)

            dr = QHBoxLayout()
            dr.setSpacing(2)
            try:
                prev = _schedule.normalize_days((entry or {}).get("days") or [])
            except Exception:
                prev = set()
            checks = []
            for label, idx2 in self._DAYS:
                cb = CheckBox(label)
                cb.setChecked(idx2 in prev)
                dr.addWidget(cb)
                checks.append((cb, idx2))
            dr.addStretch(1)
            v.addLayout(dr)

            rec.update({"widget": w, "combo": combo, "time": tf, "day_checks": checks})
            del_btn.clicked.connect(lambda: self._remove_row(rec))
            self.rows_box.addWidget(w)
            self._rows.append(rec)
            self._refresh_next_label()
        except Exception:
            pass

    def _remove_row(self, rec):
        try:
            self._rows.remove(rec)
            self.rows_box.removeWidget(rec.get("widget"))
            rec.get("widget").deleteLater()
        except Exception:
            pass
        self._refresh_next_label()

    def _collect_entries(self, show_errors=True):
        out = []
        for rec in self._rows:
            key = str(rec["combo"].currentData() or "")
            tod = _schedule.parse_time_of_day(rec["time"].text()) if _schedule else None
            if tod is None:
                if show_errors:
                    QMessageBox.warning(self, "时间无效", "请按 HH:MM 填时间，例如 07:30")
                return None
            days = []
            for cb, idx in rec["day_checks"]:
                if cb.isChecked():
                    days.append(_schedule.DAY_NAMES[idx])
            if not days:
                if show_errors:
                    QMessageBox.warning(self, "没选星期", "每条定时至少勾一天。")
                return None
            out.append({"key": key, "time": "%02d:%02d" % tod,
                        "days": days, "enabled": True})
        return out

    def _refresh_next_label(self):
        try:
            if _schedule is None:
                return
            entries = self._collect_entries(show_errors=False) or []
            if not entries:
                self.next_lbl.setText("还没有定时。")
                return
            nxt = _schedule.next_run(entries, datetime.now())
            if nxt:
                self.next_lbl.setText(
                    "下次运行：%s 周%s %s" % (
                        nxt.strftime("%m-%d"),
                        "一二三四五六日"[nxt.weekday()],
                        nxt.strftime("%H:%M")))
            else:
                self.next_lbl.setText("没有有效的定时。")
        except Exception:
            pass

    def _on_save(self):
        entries = self._collect_entries()
        if entries is None:
            return
        try:
            cfg = _load_cfg_safe()
            sch = cfg.get("schedule") if isinstance(cfg.get("schedule"), dict) else {}
            sch = dict(sch)
            sch["enabled"] = bool(self.enabled_chk.isChecked())
            sch["entries"] = entries
            sch["wake_to_run"] = bool(self.wake_chk.isChecked())
            sch["wake_lead_minutes"] = int(self.lead_combo.currentData() or 5)
            sch.setdefault("daily_reset_hour", 5)
            if not isinstance(sch.get("last_fired"), dict):
                sch["last_fired"] = {}
            _schedule.mark_due_as_fired(sch, datetime.now())  # 刚设完别立刻跑
            cfg["schedule"] = sch
            if not _save_cfg_file(cfg):
                QMessageBox.warning(self, "保存失败", "写 config.json 失败")
                return
            ok, err = _schedule.sync_wake_task(
                entries, sch["wake_lead_minutes"], sch["wake_to_run"], sch["enabled"])
            if not ok and sch["enabled"]:
                QMessageBox.warning(
                    self, "唤醒任务失败",
                    "定时已保存，但写 Windows 计划任务失败：\n%s\n\n不影响到点启动"
                    "（只要启动器当时开着）。" % (err or ""))
            self.accept()
        except Exception as e:
            QMessageBox.warning(self, "保存失败", str(e))


def _nav_bg():
    """设置页导航栏底色（跟随明暗主题）。"""
    return "#232329" if isDarkTheme() else "#f5f5f7"


def _nav_border():
    """导航栏右边线颜色（跟随明暗主题）。"""
    return "rgba(255,255,255,0.06)" if isDarkTheme() else "rgba(0,0,0,0.06)"


def _nav_fg(dark=False, dim=False):
    """导航文字颜色（跟随明暗主题）。dark=选中态加粗用。"""
    if dim:
        return "#8a8d96" if isDarkTheme() else "#888780"
    if dark:
        return "#ffffff" if isDarkTheme() else "#202020"
    return "#c9ccd4" if isDarkTheme() else "#5a5d66"


class SettingsNavItem(QWidget):
    """设置页左侧导航的一行：图标 + 文字，选中态用主题色高亮。"""

    clicked = Signal(str)

    def __init__(self, key, text, icon):
        super().__init__()
        self.key = key
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip(text)
        # 自定义 QWidget 子类要开这个属性，QSS 的 :hover 背景才会被绘制
        self.setAttribute(Qt.WA_StyledBackground, True)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 0, 10, 0)
        lay.setSpacing(9)

        self._icon = IconWidget(icon)
        self._icon.setFixedSize(18, 18)
        lay.addWidget(self._icon)

        self._label = QLabel(text)
        lay.addWidget(self._label)
        lay.addStretch(1)

        self.setFixedHeight(34)
        self._selected = False
        self.set_selected(False)

    def mouseReleaseEvent(self, e):
        self.clicked.emit(self.key)
        super().mouseReleaseEvent(e)

    def set_selected(self, on):
        self._selected = bool(on)
        accent = QColor(themeColor())
        accent.setAlpha(60 if on else 0)
        bg = accent.name(QColor.HexArgb)
        if on:
            self.setStyleSheet(
                "SettingsNavItem { background:%s; border-radius:6px; }" % bg)
            self._label.setStyleSheet(
                "color:%s; font-size:13px; font-weight:600; background:transparent;"
                % _nav_fg(dark=True))
        else:
            self.setStyleSheet(
                "SettingsNavItem { background:transparent; border-radius:6px; }"
                "SettingsNavItem:hover { background:rgba(127,127,127,0.18); }")
            self._label.setStyleSheet(
                "color:%s; font-size:13px; background:transparent;"
                % _nav_fg(dark=False))


class SettingsNav(QWidget):
    """设置页左侧分类导航。

    自己画而不用 qfluentwidgets 的 NavigationPanel：那个组件依赖 FluentWindow 的
    路由机制，这里只需要一个静态的「分类列表」，自绘更可控也更轻。
    """

    sig_changed = Signal(str)

    def __init__(self, items):
        super().__init__()
        self._buttons = {}
        self.setFixedWidth(176)
        # 底色与右边线：让导航栏和右侧内容区分开（深色下与主窗口侧栏同色）
        self.setStyleSheet(
            "SettingsNav { background:%s; border-right:1px solid %s; }"
            % (_nav_bg(), _nav_border()))

        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 14, 8, 12)
        lay.setSpacing(2)

        for key, text, icon in items:
            btn = SettingsNavItem(key, text, icon)
            btn.clicked.connect(self._on_click)
            lay.addWidget(btn)
            self._buttons[key] = btn

        lay.addStretch(1)

        self._ver = CaptionLabel("版本 v%s" % APP_VERSION)
        self._ver.setStyleSheet(
            "color:%s; font-size:11px; background:transparent;"
            % _nav_fg(dark=False, dim=True))
        lay.addWidget(self._ver)

    def _on_click(self, key):
        self.select(key)
        self.sig_changed.emit(key)

    def select(self, key):
        for k, b in self._buttons.items():
            b.set_selected(k == key)

    def current(self):
        for k, b in self._buttons.items():
            if b._selected:
                return k
        return ""


class NotifyChannelDialog(QDialog):
    """添加/编辑一个通知渠道。字段按渠道类型显示/隐藏。"""

    _FIELD_LABELS = {
        "url": "地址",
        "token": "Token / SendKey / 设备 key",
        "secret": "签名密钥（可选）",
        "topic": "群组 topic（可选）",
        "smtp_host": "SMTP 服务器",
        "smtp_port": "端口",
        "smtp_user": "发件邮箱",
        "smtp_password": "密码 / 授权码",
        "smtp_to": "收件人（留空=发给自己）",
        "qq_user_ids": "QQ 号（逗号分隔）",
        "qq_group_ids": "QQ 群号（逗号分隔）",
        "method": "请求方法",
        "headers": "自定义请求头（JSON，可选）",
        "template": "请求体模板（可选）",
    }

    _TYPE_FIELDS = {
        "system": (),
        "smtp": ("smtp_host", "smtp_port", "smtp_user", "smtp_password", "smtp_to"),
        "serverchan": ("token",),
        "pushplus": ("token", "topic"),
        "wecom": ("url",),
        "dingtalk": ("url", "secret"),
        "feishu": ("url", "secret"),
        "bark": ("url", "token"),
        "discord": ("url",),
        "onebot": ("url", "token", "qq_user_ids", "qq_group_ids"),
        "custom_webhook": ("url", "method", "headers", "template"),
    }

    _HINTS = {
        "system": "用启动器托盘弹出 Windows 系统通知（需要托盘图标可用）。",
        "smtp": "QQ/163 邮箱请填授权码，不是登录密码。端口 465=SSL，587=STARTTLS。",
        "serverchan": "SendKey 到 sct.ftqq.com 获取（支持 sctp 开头的 Server酱³ key）。",
        "pushplus": "token 到 pushplus.plus 获取；填了 topic 会发到群组。",
        "wecom": "企业微信群机器人 webhook 地址。",
        "dingtalk": "钉钉自定义机器人 webhook 地址；开了加签就填密钥。",
        "feishu": "飞书/Lark 自定义机器人 webhook 地址；开了签名校验就填密钥。",
        "bark": "设备 key；自建服务器可填地址，留空用 https://api.day.app。",
        "discord": "频道 Webhook URL（附带报告时会以文件上传）。",
        "onebot": "OneBot v11 HTTP API 地址，如 http://127.0.0.1:3000（NapCat / LLOneBot / Lagrange）。",
        "custom_webhook": "模板可用 {title} {content} {markdown} {html} {short} {outcome} {datetime} {date} {time}。",
    }

    def __init__(self, channel=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("通知渠道")
        self.resize(580, 520)
        self.setMinimumSize(540, 460)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowContextHelpButtonHint)
        self._channel = None
        try:
            ch = _notify.normalize_channel(channel) if _notify is not None else {}
        except Exception:
            ch = {}
        self._orig = dict(ch)
        types = _notify.CHANNEL_TYPES if _notify is not None else (("wecom", "企业微信"),)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 14)
        root.setSpacing(8)
        root.addWidget(StrongBodyLabel("通知渠道"))

        trow = QHBoxLayout()
        trow.setSpacing(8)
        trow.addWidget(CaptionLabel("类型"))
        self.type_combo = ComboBox()
        type_keys = []
        for key, label in types:
            self.type_combo.addItem(label, userData=key)
            type_keys.append(key)
        cur_type = str(ch.get("type") or "wecom")
        self.type_combo.setCurrentIndex(type_keys.index(cur_type) if cur_type in type_keys else 0)
        self.type_combo.currentIndexChanged.connect(self._on_type_changed)
        trow.addWidget(self.type_combo)
        trow.addSpacing(10)
        trow.addWidget(CaptionLabel("名称（可选）"))
        self.name_edit = LineEdit()
        self.name_edit.setPlaceholderText("留空用类型名")
        self.name_edit.setText(str(ch.get("name") or ""))
        trow.addWidget(self.name_edit, 1)
        root.addLayout(trow)

        self.hint = CaptionLabel("")
        self.hint.setWordWrap(True)
        self.hint.setStyleSheet("color:#888780; font-size:11px;")
        root.addWidget(self.hint)

        self._fields = {}
        self._rows = {}
        box = QVBoxLayout()
        box.setSpacing(6)
        root.addLayout(box)
        for key, label in self._FIELD_LABELS.items():
            row = QHBoxLayout()
            row.setSpacing(6)
            lbl = CaptionLabel(label)
            lbl.setFixedWidth(130)
            row.addWidget(lbl)
            if key == "smtp_password":
                w = LineEdit()
                w.setEchoMode(LineEdit.EchoMode.Password)
            elif key == "method":
                w = ComboBox()
                w.addItem("POST", userData="POST")
                w.addItem("GET", userData="GET")
            else:
                w = LineEdit()
            if key == "method":
                cur_m = str(ch.get(key) or "POST").upper()
                w.setCurrentIndex(1 if cur_m == "GET" else 0)
            else:
                w.setText(str(ch.get(key) or ""))
                if key == "template":
                    w.setPlaceholderText('{"title": "{title}", "content": "{content}"}')
                elif key == "url" and cur_type in ("onebot",):
                    w.setPlaceholderText("http://127.0.0.1:3000")
                elif key == "url" and cur_type == "bark":
                    w.setPlaceholderText("留空 = https://api.day.app")
                elif key == "smtp_port":
                    w.setPlaceholderText("465")
            row.addWidget(w, 1)
            holder = QWidget()
            holder.setLayout(row)
            box.addWidget(holder)
            self._fields[key] = w
            self._rows[key] = holder
        root.addStretch(1)

        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel = PushButton("取消")
        cancel.setFixedSize(96, 32)
        cancel.setCursor(Qt.PointingHandCursor)
        cancel.clicked.connect(self.reject)
        btns.addWidget(cancel)
        save = PrimaryPushButton("保存")
        save.setFixedSize(96, 32)
        save.setCursor(Qt.PointingHandCursor)
        save.clicked.connect(self._on_save)
        btns.addWidget(save)
        root.addLayout(btns)

        self._on_type_changed()

    def _type_key(self):
        try:
            return str(self.type_combo.currentData() or "wecom")
        except Exception:
            return "wecom"

    def _on_type_changed(self, *_a):
        t = self._type_key()
        shown = set(self._TYPE_FIELDS.get(t, ()))
        for key, holder in self._rows.items():
            holder.setVisible(key in shown)
        self.hint.setText(self._HINTS.get(t, ""))

    def _on_save(self):
        try:
            base = _notify.normalize_channel(self._orig if isinstance(self._orig, dict) else None)
            base["type"] = self._type_key()
            base["name"] = str(self.name_edit.text() or "").strip()
            for key, w in self._fields.items():
                if key == "method":
                    base[key] = str(w.currentData() or "POST")
                else:
                    val = str(w.text() or "").strip()
                    if key == "smtp_port":
                        try:
                            val = int(val) if val else 465
                        except Exception:
                            val = 465
                    base[key] = val
            self._channel = base
            self.accept()
        except Exception as e:
            QMessageBox.warning(self, "保存失败", str(e))

    def channel(self):
        """返回规整后的渠道配置 dict。"""
        return self._channel or {}


class SettingsPage(QWidget):
    """设置页：左侧分类导航 + 右侧分区内容（常驻表单，读写同一个 config.json）。

    为什么改成分区：设置项已经多到一条长滚动条里根本找不到（安装位置、下载源、
    定时运行、更新、诊断与隐私、账号与工具全混在一起）。改成左栏切分类、右栏
    只显示当前分类，和主窗口侧栏一个思路。

    取代原来「连弹两个 QInputDialog」的 open_settings，读写的是同一个 config.json。
    """

    _notify_test_done = Signal(str, str)   # (渠道名, 结果文本；空=成功)

    SECTIONS = (
        ("general", "常规", FluentIcon.HOME),
        ("download", "下载源", FluentIcon.CLOUD_DOWNLOAD),
        ("schedule", "定时运行", FluentIcon.CALENDAR),
        ("notify", "消息通知", FluentIcon.MESSAGE),
        ("update", "更新", FluentIcon.UPDATE),
        ("privacy", "诊断与隐私", FluentIcon.INFO),
        ("account", "账号与工具", FluentIcon.PEOPLE),
    )

    def __init__(self):
        super().__init__()
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._nav = SettingsNav(self.SECTIONS)
        self._nav.sig_changed.connect(self._on_nav_changed)
        outer.addWidget(self._nav)

        self._stack = QStackedWidget()
        outer.addWidget(self._stack, 1)

        cfg = self._read_cfg()
        lays = {}
        self._page_index = {}
        for idx, (key, title, _icon) in enumerate(self.SECTIONS):
            page, lay = self._new_section(title)
            lays[key] = lay
            self._page_index[key] = idx
            self._stack.addWidget(page)

        self._build_general(lays["general"], cfg)
        self._build_download(lays["download"], cfg)
        self._build_schedule(lays["schedule"], cfg)
        self._build_notify(lays["notify"], cfg)
        self._build_update(lays["update"], cfg)
        self._build_privacy(lays["privacy"], cfg)
        self._build_account(lays["account"], cfg)

        self._system_notify = None
        self._notify_test_done.connect(self._on_notify_test_done)

        self._nav.select("general")
        self._stack.setCurrentIndex(0)

        # 线程句柄：页面常驻，worker 必须挂在 self 上防被 GC
        self._self_worker = None
        self._self_dl_worker = None
        self._self_info = None
        self._gh_worker = None

    # ---------- 分区骨架 ----------
    def _new_section(self, title):
        """建一个分区页，返回 (滚动页 widget, 内容布局)。"""
        holder = QWidget()
        hl = QVBoxLayout(holder)
        hl.setContentsMargins(28, 22, 28, 22)
        hl.setSpacing(14)

        head = StrongBodyLabel(title)
        head.setStyleSheet("font-size:18px; font-weight:700;")
        hl.addWidget(head)

        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        hl.addWidget(body)
        hl.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(holder)
        return scroll, lay

    def _on_nav_changed(self, key):
        idx = self._page_index.get(key)
        if idx is not None:
            self._stack.setCurrentIndex(idx)

    # ---------- 常规：安装位置 / 已安装助手 / 关闭窗口 ----------
    def _build_general(self, lay, cfg):
        # 形态借鉴 TapTap / WeGame：上面一张「盘符 + 可用/总空间」卡片，
        # 下面是路径行（输入框 + 浏览 + 打开），最后列出已装助手各自的实际目录。
        # 改这里只影响「之后新装的助手」，不会搬动已装好的——这点必须写清楚。
        lay.addWidget(StrongBodyLabel("安装位置"))
        tip0 = CaptionLabel(
            "新装的助手会放到这个目录下（各助手再按自己的子目录分开）。"
            "改动只影响之后的安装，已装好的不会自动搬家。")
        tip0.setWordWrap(True)
        lay.addWidget(tip0)

        self._root_card = CardWidget()
        self._root_card.setMinimumHeight(64)  # 防滚动容器把卡片压成一条线
        cl = QHBoxLayout(self._root_card)
        cl.setContentsMargins(14, 12, 14, 12)
        cl.setSpacing(12)
        # 左侧：磁盘图标 + 盘符名（本地磁盘 (D:)）
        ic = IconWidget(FluentIcon.FOLDER)
        ic.setFixedSize(24, 24)
        cl.addWidget(ic)
        box = QVBoxLayout()
        box.setSpacing(2)
        self._drive_label = StrongBodyLabel("")
        self._drive_label.setStyleSheet("font-size:14px; font-weight:600;")
        box.addWidget(self._drive_label)
        self._space_label = CaptionLabel("")
        self._space_label.setStyleSheet("color:#8a8d96; font-size:12px;")
        box.addWidget(self._space_label)
        cl.addLayout(box)
        cl.addStretch(1)
        # 右侧：可用空间大字（WeGame 风格，右对齐）
        self._free_label = StrongBodyLabel("")
        self._free_label.setStyleSheet("font-size:15px; font-weight:700;")
        cl.addWidget(self._free_label)
        lay.addWidget(self._root_card)

        # 路径行：输入框 + 浏览 + 打开
        row_p = QHBoxLayout()
        row_p.setSpacing(8)
        self.root_edit = LineEdit()
        self.root_edit.setPlaceholderText("例如 D:/OKApps")
        self.root_edit.setFixedHeight(34)
        self.root_edit.textChanged.connect(self._refresh_root_card)
        row_p.addWidget(self.root_edit, 1)
        self.root_browse_btn = PushButton("浏览")
        self.root_browse_btn.setFixedSize(80, 34)
        self.root_browse_btn.setCursor(Qt.PointingHandCursor)
        self.root_browse_btn.clicked.connect(self._on_browse_root)
        row_p.addWidget(self.root_browse_btn)
        self.root_open_btn = PushButton("打开")
        self.root_open_btn.setFixedSize(80, 34)
        self.root_open_btn.setCursor(Qt.PointingHandCursor)
        self.root_open_btn.clicked.connect(self._on_open_root)
        row_p.addWidget(self.root_open_btn)
        lay.addLayout(row_p)

        self._root_msg = CaptionLabel("")
        self._root_msg.setWordWrap(True)
        self._root_msg.setStyleSheet("color:#888780; font-size:11px;")
        lay.addWidget(self._root_msg)

        # 已安装助手各自的实际目录（TapTap 的「已安装游戏 + 路径」列表）
        lay.addSpacing(6)
        self._installed_title = StrongBodyLabel("已安装助手")
        lay.addWidget(self._installed_title)
        self._installed_list = QVBoxLayout()
        self._installed_list.setSpacing(2)
        lay.addLayout(self._installed_list)

        self.root_edit.setText(
            _resolve_install_root(cfg.get("install_root", "")) or "")
        self._refresh_root_card()
        self._refresh_installed_list()

        # 关闭窗口（用户定稿）：与关窗选择框共用 tray_close_action，
        # 「每次询问」= 清掉记忆，关窗恢复弹选择框
        lay.addSpacing(10)
        ca_row = QHBoxLayout()
        ca_lbl = CaptionLabel("关闭窗口")
        ca_lbl.setStyleSheet("color:#888780; font-size:12px;")
        ca_row.addWidget(ca_lbl)
        ca_row.addStretch(1)
        self.close_action_seg = SegmentedWidget()
        for _k, _label in (("ask", "每次询问"), ("hide", "隐藏到托盘"),
                           ("exit", "直接退出")):
            self.close_action_seg.addItem(_k, _label)
        _ca = str(cfg.get("tray_close_action") or "")
        self.close_action_seg.setCurrentItem(
            _ca if _ca in ("hide", "exit") else "ask")
        self.close_action_seg.currentItemChanged.connect(self._save_close_action)
        ca_row.addWidget(self.close_action_seg)
        lay.addLayout(ca_row)

        # 「保存」写 config.json（安装位置 / 下载源都归它管）
        lay.addSpacing(8)
        self.save_btn = PushButton("保存")
        self.save_btn.setFixedSize(120, 34)
        self.save_btn.setCursor(Qt.PointingHandCursor)
        self.save_btn.clicked.connect(self._on_save)
        lay.addWidget(self.save_btn, 0, Qt.AlignLeft)

    # ---------- 下载源：MirrorChyan / 万载云 ----------
    def _build_download(self, lay, cfg):
        lay.addWidget(StrongBodyLabel("MirrorChyan CDK"))
        tip1 = CaptionLabel(
            "填写后，一键安装/更新会优先走国内加速源。到 mirrorchyan.com 登录，"
            "在「我的 CDK」处获取。留空 = 不启用，走 cnb.cool / GitHub 回退。")
        tip1.setWordWrap(True)
        lay.addWidget(tip1)
        self.cdk_edit = LineEdit()
        self.cdk_edit.setPlaceholderText("留空表示不启用 MirrorChyan")
        self.cdk_edit.setText((cfg.get("mirrorchyan_cdk") or "").strip())
        self.cdk_edit.setFixedHeight(34)
        lay.addWidget(self.cdk_edit)

        lay.addSpacing(10)
        lay.addWidget(StrongBodyLabel("万载云反代域名"))
        tip2 = CaptionLabel(
            "免登录免 key 的 GitHub 反代，覆盖全部游戏。主域名失效时可改成其它可用节点，"
            "留空 = 用内置默认域名（https://github.top-host.top/）。")
        tip2.setWordWrap(True)
        lay.addWidget(tip2)
        self.wz_edit = LineEdit()
        self.wz_edit.setPlaceholderText("默认 https://github.top-host.top/")
        self.wz_edit.setText((cfg.get("wanzaiyun_proxy") or "").strip())
        self.wz_edit.setFixedHeight(34)
        lay.addWidget(self.wz_edit)

        lay.addSpacing(8)
        save_btn2 = PushButton("保存")
        save_btn2.setFixedSize(120, 34)
        save_btn2.setCursor(Qt.PointingHandCursor)
        save_btn2.clicked.connect(self._on_save)
        lay.addWidget(save_btn2, 0, Qt.AlignLeft)

    # ---------- 定时运行 ----------
    def _build_schedule(self, lay, cfg):
        lay.addWidget(StrongBodyLabel("定时运行"))
        tip = CaptionLabel(
            "按周计划自动启动选定的助手：到点自动启动，可提前唤醒电脑；"
            "临近运行和运行期间保持电脑不睡眠。")
        tip.setWordWrap(True)
        lay.addWidget(tip)

        srow = QHBoxLayout()
        srow.setSpacing(8)
        self.schedule_btn = PushButton("定时运行设置…")
        self.schedule_btn.setFixedHeight(34)
        self.schedule_btn.setCursor(Qt.PointingHandCursor)
        self.schedule_btn.clicked.connect(self._on_schedule)
        srow.addWidget(self.schedule_btn)
        srow.addStretch(1)
        lay.addLayout(srow)

        self.schedule_summary = CaptionLabel("")
        self.schedule_summary.setWordWrap(True)
        self.schedule_summary.setStyleSheet("color:#888780; font-size:11px;")
        lay.addWidget(self.schedule_summary)
        self._refresh_schedule_summary()

    # ---------- 消息通知 ----------
    def _build_notify(self, lay, cfg):
        if _notify is None:
            lay.addWidget(CaptionLabel("消息通知模块缺失（launcher_notify/）。"))
            self._notify_rows_box = QVBoxLayout()
            return
        lay.addWidget(StrongBodyLabel("消息通知"))
        tip = CaptionLabel(
            "助手运行结束时推送到手机/聊天：支持系统通知、邮件、Server酱、PushPlus、"
            "企业微信、钉钉、飞书、Bark、Discord、OneBot(QQ)、自定义 Webhook。"
            "配置只存本机 config.json（含令牌/密码，注意不要外传）。")
        tip.setWordWrap(True)
        lay.addWidget(tip)

        row = QHBoxLayout()
        lbl = CaptionLabel("推送时机")
        lbl.setStyleSheet("color:#888780; font-size:12px;")
        row.addWidget(lbl)
        row.addStretch(1)
        self.notify_trigger_seg = SegmentedWidget()
        for _k, _label in _notify.TRIGGERS:
            self.notify_trigger_seg.addItem(_k, _label)
        _ns = (cfg.get("notifications") or {})
        _cur = str(_ns.get("trigger") or "always")
        self.notify_trigger_seg.setCurrentItem(
            _cur if _cur in _notify.TRIGGER_KEYS else "always")
        self.notify_trigger_seg.currentItemChanged.connect(self._on_notify_settings_changed)
        row.addWidget(self.notify_trigger_seg)
        lay.addLayout(row)

        self.notify_report_chk = CheckBox("附带详细运行报告（HTML，含截图）")
        self.notify_report_chk.setCursor(Qt.PointingHandCursor)
        self.notify_report_chk.setChecked(_ns.get("send_detailed_report", True) is not False)
        self.notify_report_chk.stateChanged.connect(self._on_notify_settings_changed)
        lay.addWidget(self.notify_report_chk)

        self.notify_start_chk = CheckBox("启动助手时也推送一条")
        self.notify_start_chk.setCursor(Qt.PointingHandCursor)
        self.notify_start_chk.setChecked(bool(_ns.get("notify_start")))
        self.notify_start_chk.stateChanged.connect(self._on_notify_settings_changed)
        lay.addWidget(self.notify_start_chk)

        lay.addSpacing(8)
        lay.addWidget(StrongBodyLabel("推送渠道"))
        self._notify_rows_box = QVBoxLayout()
        self._notify_rows_box.setSpacing(4)
        lay.addLayout(self._notify_rows_box)

        add_row = QHBoxLayout()
        self.notify_add_btn = PushButton("+ 添加渠道")
        self.notify_add_btn.setFixedHeight(32)
        self.notify_add_btn.setCursor(Qt.PointingHandCursor)
        self.notify_add_btn.clicked.connect(self._on_notify_add)
        add_row.addWidget(self.notify_add_btn)
        add_row.addStretch(1)
        lay.addLayout(add_row)

        self.notify_msg = CaptionLabel("")
        self.notify_msg.setWordWrap(True)
        self.notify_msg.setStyleSheet("color:#888780; font-size:11px;")
        lay.addWidget(self.notify_msg)
        self._refresh_notify_channels()

    def set_system_notify(self, cb):
        """Launcher 注入：系统通知回调（GUI 线程弹托盘气泡）。"""
        self._system_notify = cb

    def _write_cfg(self, cfg):
        try:
            with open(self._cfg_path(), "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
            return True
        except Exception as e:
            QMessageBox.warning(self, "保存失败", "写 config.json 失败：%s" % e)
            return False

    def _on_notify_settings_changed(self, *_a):
        try:
            cfg = self._read_cfg()
            ns = cfg.get("notifications") if isinstance(cfg.get("notifications"), dict) else {}
            ns["trigger"] = str(self.notify_trigger_seg.currentRouteKey() or "always")
            ns["send_detailed_report"] = bool(self.notify_report_chk.isChecked())
            ns["notify_start"] = bool(self.notify_start_chk.isChecked())
            if not isinstance(ns.get("channels"), list):
                ns["channels"] = []
            cfg["notifications"] = ns
            self._write_cfg(cfg)
        except Exception:
            pass

    def _notify_channels_now(self):
        try:
            ns = self._read_cfg().get("notifications") or {}
            chs = ns.get("channels") if isinstance(ns, dict) else []
            return [c for c in (chs or []) if isinstance(c, dict)]
        except Exception:
            return []

    def _save_notify_channels(self, channels):
        cfg = self._read_cfg()
        ns = cfg.get("notifications") if isinstance(cfg.get("notifications"), dict) else {}
        ns["channels"] = channels
        ns.setdefault("trigger", "always")
        ns.setdefault("send_detailed_report", True)
        ns.setdefault("notify_start", False)
        cfg["notifications"] = ns
        return self._write_cfg(cfg)

    def _refresh_notify_channels(self):
        lay = self._notify_rows_box
        while lay.count():
            it = lay.takeAt(0)
            w = it.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        chs = self._notify_channels_now()
        if not chs:
            empty = CaptionLabel("（还没有渠道，点下面「添加渠道」）")
            empty.setStyleSheet("color:#888780; font-size:12px;")
            lay.addWidget(empty)
            return
        for idx, ch in enumerate(chs):
            row = QHBoxLayout()
            row.setSpacing(6)
            en = CheckBox("")
            en.setChecked(bool(ch.get("enabled", True)))
            en.setToolTip("启用此渠道")
            en.setCursor(Qt.PointingHandCursor)
            en.stateChanged.connect(lambda _s, i=idx, cb=en: self._on_notify_toggle(i, cb))
            row.addWidget(en)
            nm = CaptionLabel(_notify.display_name(ch))
            nm.setStyleSheet("font-size:13px;")
            row.addWidget(nm)
            tlabel = CaptionLabel(_notify.CHANNEL_LABELS.get(str(ch.get("type") or ""), ""))
            tlabel.setStyleSheet("color:#888780; font-size:11px;")
            row.addWidget(tlabel)
            row.addStretch(1)
            tb = PushButton("测试")
            tb.setFixedHeight(28)
            tb.setCursor(Qt.PointingHandCursor)
            tb.clicked.connect(lambda _c=False, cc=dict(ch): self._on_notify_test(cc))
            row.addWidget(tb)
            eb = PushButton("编辑")
            eb.setFixedHeight(28)
            eb.setCursor(Qt.PointingHandCursor)
            eb.clicked.connect(lambda _c=False, i=idx: self._on_notify_edit(i))
            row.addWidget(eb)
            db = PushButton("删除")
            db.setFixedHeight(28)
            db.setCursor(Qt.PointingHandCursor)
            db.clicked.connect(lambda _c=False, i=idx: self._on_notify_remove(i))
            row.addWidget(db)
            wrap = QWidget()
            wrap.setLayout(row)
            lay.addWidget(wrap)

    def _on_notify_toggle(self, idx, chk):
        chs = self._notify_channels_now()
        if 0 <= idx < len(chs):
            chs[idx] = _notify.normalize_channel(chs[idx])
            chs[idx]["enabled"] = bool(chk.isChecked())
            self._save_notify_channels(chs)

    def _on_notify_add(self):
        if _notify is None:
            return
        try:
            dlg = NotifyChannelDialog(None, self.window())
            if dlg.exec():
                chs = self._notify_channels_now()
                chs.append(_notify.normalize_channel(dlg.channel()))
                if self._save_notify_channels(chs):
                    self._refresh_notify_channels()
                    self.notify_msg.setText("已添加渠道。")
        except Exception as e:
            QMessageBox.warning(self, "消息通知", str(e))

    def _on_notify_edit(self, idx):
        if _notify is None:
            return
        chs = self._notify_channels_now()
        if not (0 <= idx < len(chs)):
            return
        try:
            dlg = NotifyChannelDialog(chs[idx], self.window())
            if dlg.exec():
                chs[idx] = _notify.normalize_channel(dlg.channel())
                if self._save_notify_channels(chs):
                    self._refresh_notify_channels()
                    self.notify_msg.setText("已保存渠道。")
        except Exception as e:
            QMessageBox.warning(self, "消息通知", str(e))

    def _on_notify_remove(self, idx):
        chs = self._notify_channels_now()
        if not (0 <= idx < len(chs)):
            return
        if QMessageBox.question(self, "删除渠道",
                                "确定删除「%s」？" % _notify.display_name(chs[idx])) != QMessageBox.Yes:
            return
        chs.pop(idx)
        if self._save_notify_channels(chs):
            self._refresh_notify_channels()
            self.notify_msg.setText("已删除渠道。")

    def _on_notify_test(self, ch):
        if _notify is None:
            return
        name = _notify.display_name(ch)
        self.notify_msg.setStyleSheet("color:#888780; font-size:11px;")
        self.notify_msg.setText("正在向「%s」发送测试通知…" % name)
        cb = getattr(self, "_system_notify", None)

        def _work():
            try:
                err = _notify.send_test(ch, system_notify=cb,
                                        log_dir=os.path.join(LAUNCHER_DIR, "logs"))
            except Exception as e:
                err = str(e)
            self._notify_test_done.emit(name, err or "")

        threading.Thread(target=_work, daemon=True).start()

    def _on_notify_test_done(self, name, err):
        if err:
            self.notify_msg.setStyleSheet("color:#c0392b; font-size:11px;")
            self.notify_msg.setText("测试「%s」失败：%s" % (name, err))
        else:
            self.notify_msg.setStyleSheet("color:#2e7d32; font-size:11px;")
            self.notify_msg.setText("测试「%s」成功，请查看手机/邮箱/聊天。" % name)

    # ---------- 更新：启动器自身 + 检查间隔 ----------
    def _build_update(self, lay, cfg):
        lay.addWidget(StrongBodyLabel("检查更新"))
        self.self_ver_label = CaptionLabel("当前版本 v%s" % APP_VERSION)
        self.self_ver_label.setWordWrap(True)
        lay.addWidget(self.self_ver_label)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.self_check_btn = PushButton("检查更新")
        self.self_check_btn.setFixedSize(110, 34)
        self.self_check_btn.setCursor(Qt.PointingHandCursor)
        self.self_check_btn.clicked.connect(self._on_self_check)
        btn_row.addWidget(self.self_check_btn)
        # 预发布（测试版）默认不提示，勾上才把 beta/预发布算进来
        self.self_pre_chk = CheckBox("包含测试版")
        self.self_pre_chk.setCursor(Qt.PointingHandCursor)
        self.self_pre_chk.setToolTip(
            "默认只提示正式版。勾上后，预发布（测试版）也会被视为可更新版本。")
        btn_row.addWidget(self.self_pre_chk)
        btn_row.addStretch(1)
        lay.addLayout(btn_row)

        self.self_dl_btn = PushButton("下载新版")
        self.self_dl_btn.setFixedSize(110, 34)
        self.self_dl_btn.setCursor(Qt.PointingHandCursor)
        self.self_dl_btn.setEnabled(False)
        self.self_dl_btn.clicked.connect(self._on_self_download)
        lay.addWidget(self.self_dl_btn, 0, Qt.AlignLeft)

        self.self_dl_bar = IndeterminateProgressBar()
        self.self_dl_bar.setFixedHeight(4)
        self.self_dl_bar.setVisible(False)
        lay.addWidget(self.self_dl_bar)

        # 检查间隔（用户定稿，对齐 Magpie）：更新缓存的可信窗口，
        # 窗口内重启不再发 git fetch / API 请求
        lay.addSpacing(10)
        iv_row = QHBoxLayout()
        iv_lbl = CaptionLabel("检查间隔")
        iv_lbl.setStyleSheet("color:#888780; font-size:12px;")
        iv_row.addWidget(iv_lbl)
        iv_row.addStretch(1)
        self.interval_seg = SegmentedWidget()
        for _k, _label in (("30", "30 分钟"), ("60", "1 小时"),
                           ("360", "6 小时"), ("1440", "24 小时")):
            self.interval_seg.addItem(_k, _label)
        _cur = str(cfg.get("update_check_interval_min") or 30)
        self.interval_seg.setCurrentItem(
            _cur if _cur in ("30", "60", "360", "1440") else "30")
        self.interval_seg.currentItemChanged.connect(self._save_check_interval)
        iv_row.addWidget(self.interval_seg)
        lay.addLayout(iv_row)

    # ---------- 诊断与隐私：诊断包 + 匿名上报 ----------
    def _build_privacy(self, lay, cfg):
        lay.addWidget(StrongBodyLabel("导出诊断包"))
        exp_tip = CaptionLabel(
            "把最近的日志与运行报告（截图 + HTML）打成一个 .7z，方便发给作者排障。"
            "默认只含最近 1 天，超过 20 MB 会自动裁剪最老的内容。")
        exp_tip.setWordWrap(True)
        lay.addWidget(exp_tip)
        self.export_btn = PushButton("导出诊断包")
        self.export_btn.setFixedSize(120, 34)
        self.export_btn.setCursor(Qt.PointingHandCursor)
        self.export_btn.clicked.connect(self._on_export_diag)
        lay.addWidget(self.export_btn, 0, Qt.AlignLeft)
        self.export_tip = CaptionLabel("")
        self.export_tip.setWordWrap(True)
        self.export_tip.setStyleSheet("color:#888780; font-size:11px;")
        lay.addWidget(self.export_tip)

        lay.addSpacing(10)
        lay.addWidget(StrongBodyLabel("匿名错误上报"))
        tip_t = CaptionLabel(
            "开启后，程序崩溃时会把「版本号 + 错误类型 + 调用栈」发给作者，用于修 bug。"
            "路径、用户名、CDK、邮箱在发送前一律替换成占位符。默认关闭。\n"
            "注意：还需在 config.json 填 telemetry.endpoint 才会真的发送；"
            "没填的话数据只会落在本地 logs/error.log。可用下面的「发送测试上报」自检链路。")
        tip_t.setWordWrap(True)
        lay.addWidget(tip_t)

        tcfg = cfg.get("telemetry") or {}
        self.tele_chk = CheckBox("允许匿名上报错误（帮助改进）")
        self.tele_chk.setCursor(Qt.PointingHandCursor)
        self.tele_chk.setChecked(bool(tcfg.get("enabled")))
        self.tele_chk.stateChanged.connect(self._on_tele_toggle)
        lay.addWidget(self.tele_chk)

        self.tele_ping_chk = CheckBox("同时发送启动计数（统计有多少人在用）")
        self.tele_ping_chk.setCursor(Qt.PointingHandCursor)
        self.tele_ping_chk.setChecked(bool(tcfg.get("ping")))
        self.tele_ping_chk.setEnabled(bool(tcfg.get("enabled")))
        self.tele_ping_chk.stateChanged.connect(self._on_tele_toggle)
        lay.addWidget(self.tele_ping_chk)

        self.tele_tip = CaptionLabel("")
        self.tele_tip.setWordWrap(True)
        self.tele_tip.setStyleSheet("color:#888780; font-size:11px;")
        lay.addWidget(self.tele_tip)
        self._refresh_tele_tip()

        # 「发送测试」按钮：不部署服务端也能验通路。
        # 它起一个本机假接收端，用真实发送逻辑打一条样本过去，然后回显收到的内容。
        # 为什么需要：endpoint 留空时上报函数会**静默 return**，
        # 界面上勾着开关却一条也发不出去——没有这个按钮就无法证明链路到底通不通。
        row_tt = QHBoxLayout()
        row_tt.setContentsMargins(0, 0, 24, 0)
        self.tele_test_btn = PushButton("发送测试上报")
        self.tele_test_btn.setFixedHeight(30)
        self.tele_test_btn.setCursor(Qt.PointingHandCursor)
        self.tele_test_btn.setToolTip(
            "在本机起一个临时接收端，用真实的发送代码投递一条样例上报，\n"
            "并回显对方实际收到的内容（含脱敏结果），用来验证整条链路。\n"
            "不会改动你的配置，也不会把数据发到外网。")
        self.tele_test_btn.clicked.connect(self._on_tele_selftest)
        row_tt.addWidget(self.tele_test_btn)

        self.tele_real_btn = PushButton("测试已配置的端点")
        self.tele_real_btn.setFixedHeight(30)
        self.tele_real_btn.setCursor(Qt.PointingHandCursor)
        ep_now = str((cfg.get("telemetry") or {}).get("endpoint") or "").strip()
        self.tele_real_btn.setEnabled(bool(ep_now))
        self.tele_real_btn.setToolTip(
            ("打真实端点：%s" % ep_now) if ep_now else
            "config.json 里 telemetry.endpoint 为空，没有可测试的真实端点")
        self.tele_real_btn.clicked.connect(self._on_tele_real_test)
        row_tt.addWidget(self.tele_real_btn)
        row_tt.addStretch(1)
        lay.addLayout(row_tt)

        self.tele_test_out = CaptionLabel("")
        self.tele_test_out.setWordWrap(True)
        self.tele_test_out.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.tele_test_out.setStyleSheet("color:#888780; font-size:11px;")
        lay.addWidget(self.tele_test_out)

    # ---------- 账号与工具：GitHub 账号 + AUTO-MAS ----------
    def _build_account(self, lay, cfg):
        # ---------- GitHub 账号 ----------
        lay.addWidget(StrongBodyLabel("GitHub 账号"))
        tip_g = CaptionLabel(
            "登录后 GitHub API 配额从 60 次/小时提升到 5000 次/小时，"
            "助手的星标、提交数、问题列表能拉得更勤更全（几十个预约项目也够用）。"
            "令牌只加密存在本机，不写进 config.json，也不随任何上报发出。")
        tip_g.setWordWrap(True)
        lay.addWidget(tip_g)

        self.gh_state = CaptionLabel("")
        self.gh_state.setWordWrap(True)
        self.gh_state.setStyleSheet("color:#888780; font-size:11px;")
        lay.addWidget(self.gh_state)

        row_g = QHBoxLayout()
        row_g.setSpacing(8)
        self.gh_edit = LineEdit()
        self.gh_edit.setPlaceholderText("粘贴 GitHub 个人访问令牌")
        self.gh_edit.setEchoMode(LineEdit.EchoMode.Password)
        row_g.addWidget(self.gh_edit, 1)

        self.gh_save_btn = PushButton("保存")
        self.gh_save_btn.setFixedHeight(32)
        self.gh_save_btn.setCursor(Qt.PointingHandCursor)
        self.gh_save_btn.clicked.connect(self._on_github_save)
        row_g.addWidget(self.gh_save_btn)

        self.gh_clear_btn = PushButton("清除")
        self.gh_clear_btn.setFixedHeight(32)
        self.gh_clear_btn.setCursor(Qt.PointingHandCursor)
        self.gh_clear_btn.clicked.connect(self._on_github_clear)
        row_g.addWidget(self.gh_clear_btn)
        lay.addLayout(row_g)

        row_g2 = QHBoxLayout()
        row_g2.setSpacing(8)
        self.gh_open_btn = PushButton("去 GitHub 生成令牌")
        self.gh_open_btn.setFixedHeight(32)
        self.gh_open_btn.setCursor(Qt.PointingHandCursor)
        self.gh_open_btn.clicked.connect(self._on_github_open_page)
        row_g2.addWidget(self.gh_open_btn)

        self.gh_quota_btn = PushButton("查询剩余配额")
        self.gh_quota_btn.setFixedHeight(32)
        self.gh_quota_btn.setCursor(Qt.PointingHandCursor)
        self.gh_quota_btn.clicked.connect(self._on_github_quota)
        row_g2.addWidget(self.gh_quota_btn)
        row_g2.addStretch(1)
        lay.addLayout(row_g2)

        self.gh_msg = CaptionLabel("")
        self.gh_msg.setWordWrap(True)
        self.gh_msg.setStyleSheet("color:#888780; font-size:11px;")
        lay.addWidget(self.gh_msg)
        self._refresh_github_state()

        # ---------- AUTO-MAS 任务编排（融合集成）----------
        lay.addSpacing(18)
        lay.addWidget(StrongBodyLabel("AUTO-MAS 任务编排"))
        tip_mas = CaptionLabel(
            "聚合启动器内置的自动化工具引擎，支持多账号\n"
            "任务队列、调度编排与脚本管理。常驻后台约 20MB 内存。")
        tip_mas.setWordWrap(True)
        lay.addWidget(tip_mas)

        self.mas_enabled_chk = CheckBox("启用 AUTO-MAS 任务编排")
        self.mas_enabled_chk.setCursor(Qt.PointingHandCursor)
        mas_enabled = bool(cfg.get("mas_enabled", True))
        self.mas_enabled_chk.setChecked(mas_enabled)
        self.mas_enabled_chk.stateChanged.connect(self._on_mas_toggle)
        lay.addWidget(self.mas_enabled_chk)

        mas_status = CaptionLabel("")
        mas_status.setStyleSheet("color:#8a8d96; font-size:11px; margin-top:-14px;")
        mas_status.setText("已禁用 · 点击「启用」后常驻后台")
        mas_status.setVisible(not mas_enabled)
        lay.addWidget(mas_status)
        self.mas_status_lbl = mas_status
        self.mas_state_locked = not mas_enabled  # 初始化状态锁

    def _refresh_tele_tip(self):
        """提示当前是「真的会发」还是「没配端点所以实际不发」，避免误导。"""
        ep = str((self._read_cfg().get("telemetry") or {}).get("endpoint") or "").strip()
        if ep and self.tele_chk.isChecked():
            self.tele_tip.setText("已启用，上报地址：%s" % ep)
        elif self.tele_chk.isChecked():
            self.tele_tip.setText("已勾选，但 config.json 的 telemetry.endpoint 为空，"
                                  "实际不会发送。")
        else:
            self.tele_tip.setText("未启用。出错只会写到本地 logs/error.log，不联网。")

    def _on_tele_toggle(self, *_a):
        """把两个开关写回 config.json（不动其它字段）。"""
        cfg = self._read_cfg()
        t = cfg.get("telemetry")
        if not isinstance(t, dict):
            t = {}
        t["enabled"] = self.tele_chk.isChecked()
        t["ping"] = self.tele_ping_chk.isChecked()
        if "endpoint" not in t:
            t["endpoint"] = ""
        cfg["telemetry"] = t
        try:
            with open(self._cfg_path(), "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
        except Exception as e:
            QMessageBox.warning(self, "保存失败", "写 config.json 失败：%s" % e)
            return
        self.tele_ping_chk.setEnabled(self.tele_chk.isChecked())
        self._refresh_tele_tip()

    def _save_close_action(self, key):
        """关窗行为写回 config.tray_close_action：ask=每次询问（清掉记忆）。"""
        cfg = self._read_cfg()
        cfg["tray_close_action"] = "" if key == "ask" else key
        try:
            with open(self._cfg_path(), "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
        except Exception as e:
            QMessageBox.warning(self, "保存失败", "写 config.json 失败：%s" % e)

    def _save_check_interval(self, key):
        """检查间隔写回 config.update_check_interval_min（分钟）。"""
        try:
            v = int(key)
        except Exception:
            v = 30
        cfg = self._read_cfg()
        cfg["update_check_interval_min"] = max(5, v)
        try:
            with open(self._cfg_path(), "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
        except Exception as e:
            QMessageBox.warning(self, "保存失败", "写 config.json 失败：%s" % e)

    # ---------- 发送测试（不部署也能验通路）----------
    def _on_tele_selftest(self):
        """本机假接收端验链路。放到线程里跑：最多会阻塞 8 秒，不能冻 UI。"""
        self.tele_test_btn.setEnabled(False)
        self.tele_test_out.setStyleSheet("color:#888780; font-size:11px;")
        self.tele_test_out.setText("正在本机起临时接收端并投递样例…")

        def _run():
            try:
                res = telemetry_selftest()
            except Exception as e:
                res = {"ok": False, "message": "%s: %s" % (type(e).__name__, e),
                       "received": None, "leaked": []}
            QTimer.singleShot(0, lambda: self._show_tele_result(res))

        threading.Thread(target=_run, daemon=True).start()

    def _on_tele_real_test(self):
        """打 config.json 里配的真实端点（部署后才用得上）。"""
        ep = str((self._read_cfg().get("telemetry") or {}).get("endpoint") or "").strip()
        if not ep:
            self.tele_test_out.setStyleSheet("color:#c0392b; font-size:11px;")
            self.tele_test_out.setText("没有配置 telemetry.endpoint，无处可测。")
            return
        self.tele_real_btn.setEnabled(False)
        self.tele_test_out.setStyleSheet("color:#888780; font-size:11px;")
        self.tele_test_out.setText("正在向 %s 投递样例…" % ep)

        def _run():
            ok, msg = telemetry_send(telemetry_payload_sample(), endpoint=ep)
            QTimer.singleShot(0, lambda: self._show_tele_real(ok, msg, ep))

        threading.Thread(target=_run, daemon=True).start()

    def _show_tele_real(self, ok, msg, ep):
        self.tele_real_btn.setEnabled(True)
        color = "#2e7d32" if ok else "#c0392b"
        self.tele_test_out.setStyleSheet("color:%s; font-size:11px;" % color)
        self.tele_test_out.setText(("真实端点测试成功：%s" if ok
                                    else "真实端点测试失败：%s") % msg)

    def _show_tele_result(self, res):
        """把自测结果说人话回显：通了没、收到什么、脱敏有没有漏。"""
        self.tele_test_btn.setEnabled(True)
        ok = bool(res.get("ok"))
        color = "#2e7d32" if ok else "#c0392b"
        lines = [("✓ " if ok else "✗ ") + str(res.get("message") or "")]
        recv = res.get("received")
        if isinstance(recv, dict) and recv:
            lines.append("接收端收到的字段：%s" % "、".join(sorted(recv.keys())))
            det = str(recv.get("detail") or "")
            if det:
                # 只显示前几行，重点看脱敏占位符
                brief = " / ".join(det.splitlines()[-2:])[:220]
                lines.append("detail 脱敏后：%s" % brief)
        leaked = res.get("leaked") or []
        if leaked:
            lines.append("⚠ 未抹掉的敏感串：%s" % "、".join(leaked))
        self.tele_test_out.setStyleSheet("color:%s; font-size:11px;" % color)
        self.tele_test_out.setText("\n".join(lines))


    def _on_mas_toggle(self, *_a):
        """把开关写回 config.json（不动其它字段）。"""
        cfg = self._read_cfg()
        mas_enabled = self.mas_enabled_chk.isChecked()
        cfg["mas_enabled"] = mas_enabled
        try:
            with open(self._cfg_path(), "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
        except Exception as e:
            QMessageBox.warning(self, "保存失败", "写 config.json 失败：%s" % e)
            # 恢复勾选状态
            self.mas_enabled_chk.setChecked(not mas_enabled)
            return
        if mas_enabled:
            self.mas_status_lbl.setText(
                "已启用 · 侧栏将显示「AUTO-MAS 任务编排」（重启后生效）")
            self.mas_state_locked = False
        else:
            self.mas_status_lbl.setText(
                "已禁用 · 侧栏菜单将在重启后移除")
            self.mas_state_locked = True
        self.mas_status_lbl.setVisible(True)

    # ---------- GitHub 账号 ----------
    def _refresh_github_state(self):
        if github_authenticated():
            tok = load_github_token()
            masked = (tok[:4] + "…" + tok[-4:]) if len(tok) > 10 else "已设置"
            self.gh_state.setText("已登录（令牌 %s）· 配额 5000 次/小时" % masked)
            self.gh_edit.setPlaceholderText("已保存令牌，可粘贴新的覆盖")
            self.gh_clear_btn.setEnabled(True)
        else:
            self.gh_state.setText("未登录 · 匿名访问，配额仅 60 次/小时")
            self.gh_edit.setPlaceholderText("粘贴 GitHub 个人访问令牌")
            self.gh_clear_btn.setEnabled(False)

    def _on_github_save(self):
        token = self.gh_edit.text().strip()
        if not token:
            QMessageBox.information(
                self, "提示",
                "请先粘贴令牌：点「去 GitHub 生成令牌」，生成后复制回来。\n\n"
                "只需要读取公开仓库数据，**不需要勾选任何权限**，"
                "生成时直接拉到最底点 Generate token 即可。")
            return
        if not save_github_token(token):
            QMessageBox.warning(
                self, "保存失败",
                "无法加密保存令牌（本机 DPAPI 不可用）。\n"
                "令牌不会被明文写入任何文件，请检查系统权限后重试。")
            return
        self.gh_edit.clear()
        self._refresh_github_state()
        self.gh_msg.setText("已保存，正在向 GitHub 验证…")
        self._start_github_quota_check()

    def _on_github_clear(self):
        clear_github_token()
        self.gh_edit.clear()
        self._refresh_github_state()
        self.gh_msg.setText("已清除，恢复匿名访问（60 次/小时）。")

    def _on_github_open_page(self):
        try:
            # fine-grained token：可以什么都不勾选，只读公开数据
            QDesktopServices.openUrl(
                QUrl("https://github.com/settings/personal-access-tokens"))
        except Exception:
            pass

    def _start_github_quota_check(self):
        w = getattr(self, "_gh_worker", None)
        if w is not None and w.isRunning():
            return
        try:
            w = GithubQuotaWorker(parent=self)
            w.done.connect(self._on_github_quota_done)
            self._gh_worker = w
            w.start()
        except Exception:
            pass

    def _on_github_quota(self):
        self.gh_quota_btn.setEnabled(False)
        self.gh_msg.setText("正在查询…")
        self._start_github_quota_check()

    def _on_github_quota_done(self, res):
        try:
            self.gh_quota_btn.setEnabled(True)
        except Exception:
            pass
        if not res:
            self.gh_msg.setText("查询失败：网络不通，或令牌已失效。")
            return
        limit, remaining = res
        if limit >= 5000:
            self.gh_msg.setText("令牌生效：配额 %d 次/小时，剩余 %d 次。"
                                % (limit, remaining))
        else:
            self.gh_msg.setText(
                "当前是匿名访问：配额 %d 次/小时，剩余 %d 次。"
                "登录后可提升到 5000 次/小时。" % (limit, remaining))
        self._refresh_github_state()

    # ---------- 启动器自身更新 ----------

    SELF_REPO = "Gyl1219/game-launcher-hub"

    def _on_export_diag(self):
        """导出诊断包（最近 1 天日志 + 运行报告）。"""
        if _reports is None:
            QMessageBox.information(self, "导出诊断包",
                                    "运行报告模块缺失，无法导出。")
            return
        try:
            self.export_btn.setEnabled(False)
            self.export_tip.setText("正在打包…")
            QApplication.processEvents()
            res = _reports.export_logs(days=1)
            if res.ok:
                self.export_tip.setText(
                    "已导出到：%s\n%s" % (res.path, res.message))
                try:
                    QDesktopServices.openUrl(QUrl.fromLocalFile(
                        os.path.dirname(res.path)))
                except Exception:
                    pass
            else:
                self.export_tip.setText("导出失败：%s" % res.message)
                QMessageBox.information(self, "导出诊断包", res.message)
        except Exception as e:
            self.export_tip.setText("导出失败：%s" % e)
        finally:
            try:
                self.export_btn.setEnabled(True)
            except Exception:
                pass

    def _on_self_check(self, force=False):
        """点「检查更新」或启动后自动查一次。worker 已在跑就忽略，防重复点。"""
        if getattr(self, "_self_worker", None) is not None and \
                self._self_worker.isRunning():
            return
        self.self_check_btn.setEnabled(False)
        self.self_check_btn.setText("检查中…")
        self.self_ver_label.setText("正在查询 GitHub Releases…")

        worker = SelfUpdateWorker(self.SELF_REPO,
                                  include_pre=self.self_pre_chk.isChecked(),
                                  parent=self)
        worker.done.connect(self._on_self_check_done)
        worker.failed.connect(self._on_self_check_failed)
        self._self_worker = worker
        worker.start()

    def _on_self_check_done(self, info):
        self._self_worker = None
        self.self_check_btn.setEnabled(True)
        self.self_check_btn.setText("检查更新")
        self._self_info = info

        cur = info.get("current") or APP_VERSION
        latest = info.get("latest") or ""
        if not latest:
            self.self_ver_label.setText("当前版本 v%s（未找到可用 Release）" % cur)
            self.self_dl_btn.setEnabled(False)
            return

        suffix = "（测试版）" if info.get("prerelease") else ""
        if not info.get("has_new"):
            text = "当前版本 v%s 已是最新%s" % (cur, suffix)
            if info.get("from_cache"):
                text += "（30 分钟内缓存结果）"
            self.self_ver_label.setText(text)
            self.self_dl_btn.setEnabled(False)
            return

        # 有新版：把更新说明原文给用户看，别只丢一个版本号
        body = (info.get("body") or "").strip()
        if len(body) > 600:
            body = body[:600] + "\n…（完整说明见 Release 页面）"
        text = ("发现新版本 %s%s（当前 v%s）" % (latest, suffix, cur))
        if info.get("from_cache"):
            text += "（30 分钟内缓存结果）"
        if body:
            text += "\n\n" + body
        self.self_ver_label.setText(text)
        # 没拿到 exe 资产就别给下载按钮（点下去必然失败）
        self.self_dl_btn.setEnabled(bool(info.get("url")))

    # ---------- 安装位置 ----------
    def _refresh_root_card(self):
        """把输入框里的路径同步到卡片：盘符名 + 可用/总空间 + 右对齐可用空间。"""
        raw = (self.root_edit.text() or "").strip()
        if not raw:
            self._drive_label.setText("未指定")
            self._space_label.setText("留空则使用默认目录")
            self._free_label.setText("")
            self._root_msg.setText("")
            return
        p = _resolve_install_root(raw)
        self._drive_label.setText(_drive_display_name(p))
        space = _drive_space_text(p)
        self._space_label.setText(space)
        # 右侧大字只放「可用」，与 TapTap 的观感一致
        try:
            free = space.split("可用")[0].strip()
        except Exception:
            free = ""
        self._free_label.setText(free)
        drv = os.path.splitdrive(p)[0]
        if drv and not os.path.exists(drv + "\\"):
            self._root_msg.setText("⚠ 磁盘 %s 不存在或未就绪，安装会失败。" % drv)
        elif os.path.isdir(p):
            self._root_msg.setText("目录已存在，新助手将装到它的子目录里。")
        else:
            self._root_msg.setText("目录尚不存在，安装时会自动创建。")

    def _on_browse_root(self):
        cur = _resolve_install_root(self.root_edit.text()) or ""
        start = cur if os.path.isdir(cur) else (os.path.splitdrive(cur)[0] + "\\" if cur else "")
        d = QFileDialog.getExistingDirectory(
            self, "选择安装位置", start or os.path.expanduser("~"))
        if d:
            self.root_edit.setText(d)
            self._refresh_root_card()

    def _on_open_root(self):
        p = _resolve_install_root(self.root_edit.text())
        if not p:
            QMessageBox.information(self, "打开", "请先填写安装位置。")
            return
        if not os.path.isdir(p):
            try:
                os.makedirs(p, exist_ok=True)
            except Exception as e:
                QMessageBox.warning(self, "打开", "目录不存在且创建失败：%s" % e)
                return
        try:
            QDesktopServices.openUrl(QUrl.fromLocalFile(p))
        except Exception as e:
            QMessageBox.warning(self, "打开", "打开失败：%s" % e)

    def _refresh_installed_list(self):
        """列出已装助手及各自实际目录（对应卡片 exe 字段所在目录）。"""
        lay = self._installed_list
        while lay.count():
            it = lay.takeAt(0)
            w = it.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        n = 0
        for app in LIVE_APPS:
            exe = app.get("exe", "") or ""
            if not exe or not os.path.isfile(exe):
                continue
            d = os.path.dirname(exe)
            n += 1
            row = QHBoxLayout()
            row.setSpacing(8)
            nm = CaptionLabel(app.get("display", app.get("key", "")))
            nm.setFixedWidth(90)
            row.addWidget(nm)
            pth = CaptionLabel(d)
            pth.setStyleSheet("color:#8a8d96; font-size:12px;")
            pth.setToolTip(d)
            pth.setWordWrap(True)
            row.addWidget(pth, 1)
            btn = TransparentToolButton(FluentIcon.FOLDER, self)
            btn.setFixedSize(26, 26)
            btn.setToolTip("打开该目录")
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, _d=d: self._open_dir(_d))
            row.addWidget(btn)
            wrap = QWidget()
            wrap.setLayout(row)
            lay.addWidget(wrap)
        if n == 0:
            empty = CaptionLabel("（还没有已安装的助手）")
            empty.setStyleSheet("color:#888780; font-size:12px;")
            lay.addWidget(empty)
        self._installed_title.setText("已安装助手（%d）" % n)

    def _open_dir(self, d):
        try:
            if os.path.isdir(d):
                QDesktopServices.openUrl(QUrl.fromLocalFile(d))
            else:
                QMessageBox.information(self, "打开", "目录不存在：%s" % d)
        except Exception as e:
            QMessageBox.warning(self, "打开", "打开失败：%s" % e)

    def _on_self_check_failed(self, msg):
        self._self_worker = None
        self.self_check_btn.setEnabled(True)
        self.self_check_btn.setText("检查更新")
        self.self_ver_label.setText("检查失败：%s" % msg)
        self.self_dl_btn.setEnabled(False)

    def _on_self_download(self):
        """下载新版：优先增量 update.7z（几 MB），没有就整包。"""
        info = getattr(self, "_self_info", None) or {}
        url = info.get("url") or ""
        tag = (info.get("latest") or "new").lstrip("v")
        if not url:
            return
        if getattr(self, "_self_dl_worker", None) is not None and \
                self._self_dl_worker.isRunning():
            return

        # 按资产名决定后缀与文件名（update.7z / full.7z / full.zip / .exe）
        lower = url.lower()
        if lower.endswith(".7z"):
            suffix = ".7z"
        elif lower.endswith(".zip"):
            suffix = ".zip"
        else:
            suffix = ".exe"
        save_dir = os.path.join(LAUNCHER_CACHE_DIR, "selfupdate")
        os.makedirs(save_dir, exist_ok=True)
        save_path = os.path.join(
            save_dir, "game-launcher-hub-v%s-win64%s" % (tag, suffix))
        # 老文件清掉，避免拿到上一版的残留
        for old in os.listdir(save_dir):
            if old.startswith("game-launcher-hub-") and old != os.path.basename(save_path):
                try:
                    os.remove(os.path.join(save_dir, old))
                except OSError:
                    pass

        self.self_dl_btn.setEnabled(False)
        self.self_dl_btn.setText("下载中…")
        self.self_dl_bar.setVisible(True)
        self.self_dl_bar.setRange(0, 0)  # 走马灯：LiteDownloadWorker 只给 done/total

        # key 用固定值 "game-launcher-hub"：启动器自己在 Mirror酱 的 rid 由用户配置
        worker = LiteDownloadWorker(url, save_path, parent=self,
                                    key="game-launcher-hub")
        worker.progress.connect(self._on_self_dl_progress)
        worker.finished_ok.connect(lambda p: self._on_self_dl_done(p, tag))
        worker.failed.connect(self._on_self_dl_failed)
        self._self_dl_worker = worker
        worker.start()

    def _on_self_dl_progress(self, done, total):
        if total > 0:
            self.self_dl_bar.setRange(0, 100)
            self.self_dl_bar.setValue(int(done * 100 / total))

    def _on_self_dl_done(self, path, tag):
        self._self_dl_worker = None
        self.self_dl_bar.setVisible(False)
        self.self_dl_btn.setEnabled(True)
        self.self_dl_btn.setText("下载新版")
        mb = 1.0
        try:
            mb = os.path.getsize(path) / (1024 * 1024)
        except Exception:
            pass

        # 增量包/整包：可以就地更新并自动重启
        if _selfupdate is not None and path.lower().endswith(".7z"):
            self._apply_self_update(path, tag, mb)
            return

        # 兜底：旧式单文件（或 zip），提示用户手动替换
        box = QMessageBox(self)
        box.setWindowTitle("下载完成")
        box.setIcon(QMessageBox.Information)
        box.setText("已下载 v%s（%.1f MB）：\n%s" % (tag, mb, path))
        box.setInformativeText(
            "当前启动器仍在运行，替换前请先关闭它。\n"
            "关闭后用上面这个文件覆盖/替换即可完成升级。")
        open_btn = box.addButton("打开所在文件夹", QMessageBox.ActionRole)
        box.addButton("好", QMessageBox.AcceptRole)
        box.exec()
        if box.clickedButton() is open_btn:
            try:
                os.startfile(os.path.dirname(path))
            except Exception:
                QDesktopServices.openUrl(
                    QUrl.fromLocalFile(os.path.dirname(path)))

    def _apply_self_update(self, path, tag, mb):
        """增量更新：解压 → 写更新脚本 → 退出启动器 → 脚本替换并重启。"""
        box = QMessageBox(self)
        box.setWindowTitle("安装更新")
        box.setIcon(QMessageBox.Question)
        box.setText("已下载 v%s（%.1f MB）" % (tag, mb))
        box.setInformativeText(
            "点「立即更新」后启动器会退出，替换文件并自动重新启动。\n"
            "正在运行的助手不会受影响。")
        go_btn = box.addButton("立即更新", QMessageBox.AcceptRole)
        box.addButton("稍后", QMessageBox.RejectRole)
        box.exec()
        if box.clickedButton() is not go_btn:
            return

        app_dir = LAUNCHER_DIR
        exe_name = os.path.basename(sys.executable) or "game-launcher-hub.exe"
        ok, msg, script = _selfupdate.prepare(
            app_dir, path, exe_name, os.getpid())
        if not ok:
            QMessageBox.warning(self, "更新失败",
                                "%s\n\n可继续使用旧版，或手动解压替换。" % msg)
            return
        if not _selfupdate.launch_updater(script):
            QMessageBox.warning(self, "更新失败",
                                "无法启动更新程序，可手动替换。\n%s" % script)
            return

        # 交给更新脚本：它会等本进程退出后再搬运文件
        self.status_label.setText("正在更新…")
        QTimer.singleShot(300, self._quit_for_update)

    def _quit_for_update(self):
        """为更新而退出：走正常的关闭清理，但不弹关窗选择框。"""
        try:
            self._tray_force_exit = True
        except Exception:
            pass
        try:
            self.close()
        except Exception:
            pass
        try:
            QApplication.instance().quit()
        except Exception:
            pass

    def _on_self_dl_failed(self, msg):
        self._self_dl_worker = None
        self.self_dl_bar.setVisible(False)
        self.self_dl_btn.setEnabled(True)
        self.self_dl_btn.setText("下载新版")
        QMessageBox.warning(self, "下载失败", msg)

    def _on_schedule(self):
        """打开定时运行设置窗。"""
        if _schedule is None:
            QMessageBox.information(self, "定时运行", "定时运行模块缺失（launcher_schedule/）。")
            return
        try:
            dlg = ScheduleDialog(self.window())
            if dlg.exec():
                self._refresh_schedule_summary()
        except Exception as e:
            QMessageBox.warning(self, "定时运行", str(e))

    def _refresh_schedule_summary(self):
        try:
            sch = (self._read_cfg().get("schedule") or {})
            if not isinstance(sch, dict) or not sch.get("enabled"):
                self.schedule_summary.setText("未启用")
                return
            entries = sch.get("entries") or []
            if not entries:
                self.schedule_summary.setText("已启用，但还没有添加定时")
                return
            nxt = _schedule.next_run(entries, datetime.now()) if _schedule else None
            if nxt:
                self.schedule_summary.setText(
                    "已启用 · 共 %d 条 · 下次：%s 周%s %s" % (
                        len(entries), nxt.strftime("%m-%d"),
                        "一二三四五六日"[nxt.weekday()], nxt.strftime("%H:%M")))
            else:
                self.schedule_summary.setText("已启用 · 共 %d 条" % len(entries))
        except Exception:
            pass

    def _cfg_path(self):
        return os.path.join(LAUNCHER_DIR, "config.json")

    def _read_cfg(self):
        try:
            with open(self._cfg_path(), "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def _on_save(self):
        cfg = self._read_cfg()
        cdk = (self.cdk_edit.text() or "").strip()
        wz = (self.wz_edit.text() or "").strip()
        if wz and not wz.endswith("/"):
            wz += "/"

        # install_root：空值不落盘（回落到代码默认），非空则校验后写正斜杠形式
        raw_root = (self.root_edit.text() or "").strip()
        if raw_root:
            root_abs = _resolve_install_root(raw_root)
            if not os.path.isabs(root_abs):
                QMessageBox.warning(self, "安装位置无效",
                                    "请填写完整的绝对路径，例如 D:/OKApps")
                return
            parent = os.path.dirname(root_abs.rstrip("\\/")) or root_abs
            if not os.path.isdir(root_abs) and not os.path.isdir(parent):
                QMessageBox.warning(
                    self, "安装位置无效",
                    "该路径的上一级目录不存在，无法创建：\n%s" % parent)
                return
            # 盘符不存在（如 Z:）直接拦下，避免安装时才发现写不进去
            drv = os.path.splitdrive(root_abs)[0]
            if drv and not os.path.exists(drv + "\\"):
                QMessageBox.warning(self, "安装位置无效",
                                    "磁盘 %s 不存在或未就绪。" % drv)
                return
            cfg["install_root"] = root_abs.replace("\\", "/")
        else:
            cfg.pop("install_root", None)

        cfg["mirrorchyan_cdk"] = cdk
        cfg["wanzaiyun_proxy"] = wz
        try:
            with open(self._cfg_path(), "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
        except Exception as e:
            QMessageBox.warning(self, "保存失败", "写 config.json 失败：%s" % e)
            return
        self._refresh_root_card()
        self._refresh_installed_list()
        msg = "设置已写入 config.json"
        if raw_root:
            msg += "，新装助手将装到 %s" % _resolve_install_root(raw_root)
        try:
            InfoBar.success("已保存", msg, duration=2500,
                            parent=self, position=InfoBarPosition.TOP_RIGHT)
        except Exception:
            QMessageBox.information(self, "已保存", msg)


# ===== AUTO-MAS 融合界面（启动器原生前端） =====
# 融合形态（用户确认的 WeGame「助手插件」模式）：AUTO-MAS 不再是与 6 个助手并列的
# 独立卡片，而是启动器里的一个原生页面 —— 侧栏「AUTO-MAS 任务编排」，主体是
# 「后端服务控制 + 任务队列 / 脚本与账号 / 运行日志 / 服务信息」。
#
# 与上游的边界（硬约束，见 vendor/auto-mas/NOTICE.md）：
#   · 不改上游任何源码，只走它原生的「外部监督器协议」拉起 FastAPI 后端；
#   · 不引入 Electron 前端，本页就是它的替代前端；
#   · 账号/队列/脚本一律读后端 HTTP，不直接读写它的配置文件 —— 后端才是配置的
#     唯一写者，绕过它写盘会和内存态打架（改了不生效、或下次保存被覆盖）。
#
# 线程模型（沿用本项目 10-07 的铁律）：
#   · ServiceWorker(QThread) 管子进程（拉起 → 健康检查 → close → 兜底杀进程树）；
#   · 所有 HTTP 都进 MasApiBatchWorker(QThread)，UI 线程绝不 urllib；
#   · 一次刷新 = 一个批次线程，在飞期间不发第二次（防重入、防线程堆积）。

AUTO_MAS_MENU_KEY = "auto-mas-menu"
AUTO_MAS_LEGACY_HOME = os.path.join(LAUNCHER_CACHE_DIR, "auto-mas")
AUTO_MAS_API_TIMEOUT = 12
AUTO_MAS_API_MAX_BYTES = 4 * 1024 * 1024
AUTO_MAS_LOG_TAIL_BYTES = 128 * 1024
AUTO_MAS_REFRESH_MS = 15000

# 可新建的脚本类型（上游 ScriptCreateIn.type 的 14 个取值，schema.py:5041）。
# 只做「按类型新建」，路径/账号等细节仍需在官方界面里补全 —— 那部分是几十个
# 分组、上百个字段的动态表单，硬搬到本页只会做出一个半残的表单。
MAS_SCRIPT_TYPES = [
    ("MaaEnd", "MaaEnd（终末地）"),
    ("OkNte", "OK-NTE（异环）"),
    ("Okww", "OK-WW（鸣潮）"),
    ("ZzzOd", "ZzzOd（绝区零一条龙）"),
    ("Whimbox", "奇想盒（无限暖暖）"),
    ("BetterGI", "BetterGI（原神）"),
    ("MAA", "MAA（明日方舟）"),
    ("M9A", "M9A（重返未来 1999）"),
    ("HSR", "HSR（崩坏：星穹铁道）"),
    ("SRC", "SRC（星穹铁道 SRC）"),
    ("BAAH", "BAAH（蔚蓝档案）"),
    ("MSS", "MSS（明日方舟森空岛）"),
    ("MaaFW", "MaaFW（通用 MaaFramework）"),
    ("General", "通用脚本（外部程序）"),
]


def auto_mas_home():
    """AUTO-MAS 的用户数据根目录（= 后端进程的 cwd）。

    后端把 config/（账号、队列、脚本配置）、data/data.db、debug/app.log、history/
    全写在这里，所以**不能**放 .cache —— 那是「随时可清」的目录，用户辛苦配好的
    账号与队列一次清缓存就没了。路径优先级：config.json 的 auto_mas_home >
    启动器目录下的 auto-mas/。

    旧版本（v1.2.0 之前）把数据写在 .cache/auto-mas，首次发现新目录里还没有
    config/ 而旧目录有，就整体搬过来（旧目录保留，不删）。
    """
    cfg = _load_cfg_safe()
    raw = str(cfg.get("auto_mas_home") or "").strip()
    home = os.path.abspath(raw) if raw else os.path.join(LAUNCHER_DIR, "auto-mas")
    legacy = os.path.abspath(AUTO_MAS_LEGACY_HOME)
    try:
        if (home != legacy
                and not os.path.isdir(os.path.join(home, "config"))
                and os.path.isdir(os.path.join(legacy, "config"))):
            shutil.copytree(legacy, home, dirs_exist_ok=True)
    except Exception:
        pass          # 搬迁失败不影响使用：后端会在新目录里重建一套配置
    return home


def mas_api_request(base, path, payload=None, timeout=AUTO_MAS_API_TIMEOUT):
    """调一次 AUTO-MAS 后端 API，返回 (ok, data_or_message)。

    查询类接口也走 POST：上游全部用 `Body(...)` 解析，GET 会 422，所以只要
    payload 不为 None 就发 JSON（查询传 `{}` 即「取全部」）。响应体超过上限
    直接判失败 —— 后端异常时可能回一大坨 HTML/堆栈，不该塞进 UI 也不该卡解析。
    """
    if not base:
        return False, "后端未运行"
    url = base.rstrip("/") + path
    try:
        if payload is None:
            req = urllib.request.Request(url, method="GET")
        else:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(
                url, data=body, method="POST",
                headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read(AUTO_MAS_API_MAX_BYTES + 1)
        if len(raw) > AUTO_MAS_API_MAX_BYTES:
            return False, "响应体过大（>%d 字节）" % AUTO_MAS_API_MAX_BYTES
        return True, json.loads(raw.decode("utf-8", "replace") or "{}")
    except urllib.error.HTTPError as e:
        return False, "HTTP %d" % e.code
    except Exception as e:
        return False, "%s: %s" % (type(e).__name__, e)


class MasApiBatchWorker(QThread):
    """后台批量调用后端 API：一次刷新里的所有 HTTP 都在这里顺序做完。

    【Qt 铁律】run() 里只做 HTTP/纯逻辑，绝不触碰任何 QWidget；
    整批结果通过 sig_done 回主线程（dict: name -> (ok, data_or_message)）。
    """

    sig_done = Signal(object)

    def __init__(self, base, calls, parent=None):
        super().__init__(parent)
        self._base = base
        self._calls = list(calls or [])

    def run(self):
        out = {}
        for name, path, payload in self._calls:
            out[name] = mas_api_request(self._base, path, payload)
        self.sig_done.emit(out)


# ===== AUTO-MAS 实时事件通道（手写 RFC6455 客户端） =====
# 上游的主 WebSocket（vendor/auto-mas/app/core/ws/）是它唯一的**实时**通道：
# 任务日志与脚本状态只在这里推，HTTP 侧只有"某一刻的快照"。
# 契约（已读源码核实）：
#   · GET /api/core/ws，无鉴权、无子协议，消息为统一信封 {"id","type","data"}；
#   · 服务端每 20 秒发 ping（uvicorn ws_ping_interval=20 / ws_ping_timeout=20），
#     **客户端必须回 pong**，否则 20 秒后连接被判死；
#   · 同一时刻只允许一条主连接，新连接会用 4001 + "replaced-by-new-connection"
#     把旧连接踢掉 —— 收到 4001 必须**停止重连**（上游前端就是这个约定，
#     否则两边会互相把对方踢下线）。
#
# 为什么手写而不用 PySide6.QtWebSockets（本机实测该模块存在）：
#   1) 本项目「零新依赖」原则：requirements 只列实测被 import 的第三方包，
#      而 Qt 模块在 PyInstaller 里还要额外收插件；
#   2) 只有 127.0.0.1 的明文 ws://，不需要 TLS / 代理 / 子协议 / 扩展协商；
#   3) QThread + 阻塞 recv 的模型与 ServiceWorker 一致，不必为 QWebSocket 造事件循环；
#   4) 编解码是纯函数，可以被单元测试直接钉死（tests/mas_ws_test.py）。
MAS_WS_PATH = "/api/core/ws"
MAS_WS_STALL_SEC = 90                       # 单帧读不齐的容忍上限（服务端 20s 心跳，够宽松）
MAS_WS_RECONNECT_SEC = 3.0
MAS_WS_MAX_FRAME_BYTES = 8 * 1024 * 1024    # 单帧上限，防异常帧把内存吃光
MAS_WS_CLOSE_REPLACED = 4001                # 被其它前端接管
MAS_WS_LIVE_TEXT_CAP = 120 * 1024           # 每个任务在实时页里保留的日志字符上限
MAS_WS_LIVE_RENDER_MS = 250                 # 增量日志合并渲染间隔


def _ws_accept_key(key):
    """按 RFC6455 计算 Sec-WebSocket-Accept，用于校验服务端握手。"""
    raw = (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")
    return base64.b64encode(hashlib.sha1(raw).digest()).decode("ascii")


def _ws_build_frame(payload, opcode=0x1, mask=True):
    """构造一个 WebSocket 帧（客户端 → 服务端必须掩码，RFC6455 §5.3）。"""
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    n = len(payload)
    header = bytearray()
    header.append(0x80 | (opcode & 0x0F))       # FIN=1 + opcode
    flag = 0x80 if mask else 0x00
    if n < 126:
        header.append(flag | n)
    elif n < 65536:
        header.append(flag | 126)
        header += struct.pack(">H", n)
    else:
        header.append(flag | 127)
        header += struct.pack(">Q", n)
    if not mask:
        return bytes(header) + payload
    key = os.urandom(4)
    masked = bytes(b ^ key[i % 4] for i, b in enumerate(payload))
    return bytes(header) + key + masked


def _ws_read_exact(sock, n, on_idle=None, stall_sec=MAS_WS_STALL_SEC):
    """从 socket 精确读 n 字节。

    超时（socket.timeout）**不能**当成「这一帧结束了」—— 半帧丢掉会让整条
    连接后面的帧全部错位。所以超时只在没读满时重试，靠 on_idle 回调
    （返回真即中止）保证线程能被停下来，靠 stall_sec 防真死等。
    """
    buf = bytearray()
    last = time.time()
    while len(buf) < n:
        try:
            chunk = sock.recv(n - len(buf))
        except socket.timeout:
            if on_idle is not None and on_idle():
                raise ConnectionError("已请求停止")
            if time.time() - last > stall_sec:
                raise ConnectionError("读取停滞超过 %ds" % stall_sec)
            continue
        if not chunk:
            raise ConnectionError("连接已被对端关闭")
        buf += chunk
        last = time.time()
    return bytes(buf)


def _ws_read_frame(sock, on_idle=None):
    """读一帧，返回 (fin, opcode, payload)。

    服务端 → 客户端的帧按规范不掩码，但掩码分支一并实现：
    假后端/中间件的实现差异不该让整个实时日志不可用。
    """
    b0, b1 = _ws_read_exact(sock, 2, on_idle)
    fin = bool(b0 & 0x80)
    opcode = b0 & 0x0F
    masked = bool(b1 & 0x80)
    n = b1 & 0x7F
    if n == 126:
        n = struct.unpack(">H", _ws_read_exact(sock, 2, on_idle))[0]
    elif n == 127:
        n = struct.unpack(">Q", _ws_read_exact(sock, 8, on_idle))[0]
    if n > MAS_WS_MAX_FRAME_BYTES:
        raise ValueError("帧过大：%d 字节" % n)
    key = _ws_read_exact(sock, 4, on_idle) if masked else b""
    data = _ws_read_exact(sock, n, on_idle) if n else b""
    if masked:
        data = bytes(b ^ key[i % 4] for i, b in enumerate(data))
    return fin, opcode, data


class MasEventClient(QThread):
    """AUTO-MAS 主 WebSocket 客户端：断线自动重连，收到 4001 主动让位。

    状态机：connecting → connected →（closed | error）→ 重连 … → stopped
    唯一例外是 4001：说明官方界面（或另一个启动器）接管了主连接，
    此时**不再重连**，只发 yielded 让界面提示「实时日志已让位」。
    """

    sig_state = Signal(str, str)             # (state, detail)
    sig_event = Signal(str, str, object)     # (type, id, data)

    def __init__(self, port, parent=None):
        super().__init__(parent)
        self._port = int(port or 0)
        self._stop = False
        self._yielded = False
        self._sock = None

    # ---------- 主线程调用 ----------
    def request_stop(self):
        """请求停止（非阻塞）：置标志 + 拆 socket，让阻塞中的 recv 立刻返回。"""
        self._stop = True
        s = self._sock
        if s is not None:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass

    # ---------- 线程内部 ----------
    def _is_stopping(self):
        return self._stop

    def _sleep(self, seconds):
        end = time.time() + seconds
        while not self._stop and time.time() < end:
            time.sleep(0.1)

    def run(self):
        if not self._port:
            self.sig_state.emit("error", "端口未知，无法连接实时通道")
            return
        while not self._stop:
            try:
                self._connect()
            except Exception as e:
                if self._stop:
                    break
                self.sig_state.emit("error", "%s: %s" % (type(e).__name__, e))
                self._sleep(MAS_WS_RECONNECT_SEC)
                continue
            self.sig_state.emit("connected", "127.0.0.1:%d" % self._port)
            try:
                self._recv_loop()
            except Exception as e:
                if not self._stop:
                    self.sig_state.emit("error", "%s: %s" % (type(e).__name__, e))
            if self._yielded:
                self.sig_state.emit("yielded", "已被官方界面接管（4001），不再重连")
                break
            if self._stop:
                break
            self.sig_state.emit("closed", "连接已断开，准备重连")
            self._sleep(MAS_WS_RECONNECT_SEC)
        self._close_sock()
        self.sig_state.emit("stopped", "")

    def _connect(self):
        self._close_sock()
        s = socket.create_connection(("127.0.0.1", self._port), timeout=5)
        try:
            s.settimeout(1.0)
            key = base64.b64encode(os.urandom(16)).decode("ascii")
            req = (
                "GET %s HTTP/1.1\r\n"
                "Host: 127.0.0.1:%d\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                "Sec-WebSocket-Key: %s\r\n"
                "Sec-WebSocket-Version: 13\r\n\r\n"
            ) % (MAS_WS_PATH, self._port, key)
            s.sendall(req.encode("ascii"))
            head = bytearray()
            while b"\r\n\r\n" not in head:
                if len(head) > 16384:
                    raise ConnectionError("握手响应异常")
                chunk = s.recv(256)
                if not chunk:
                    raise ConnectionError("握手期间连接被关闭")
                head += chunk
            text = bytes(head).decode("latin-1")
            status = text.split("\r\n", 1)[0]
            if " 101" not in status:
                raise ConnectionError("握手被拒：%s" % status.strip())
            if _ws_accept_key(key).lower() not in text.lower():
                raise ConnectionError("Sec-WebSocket-Accept 校验失败")
        except Exception:
            try:
                s.close()
            except Exception:
                pass
            raise
        self._sock = s

    def _recv_loop(self):
        """收帧直到断开/停止。ping 必须回 pong；文本帧按信封解析后发信号。"""
        buf = bytearray()
        buf_opcode = 0
        while not self._stop:
            fin, opcode, data = _ws_read_frame(self._sock, self._is_stopping)
            if opcode == 0x8:                       # close
                code = struct.unpack(">H", data[:2])[0] if len(data) >= 2 else 0
                if code == MAS_WS_CLOSE_REPLACED:
                    self._yielded = True
                return
            if opcode == 0x9:                       # ping → pong（不回就等 20s 被判死）
                self._send(_ws_build_frame(data, opcode=0xA))
                continue
            if opcode == 0xA:                       # pong
                continue
            if opcode in (0x1, 0x2):
                buf = bytearray(data)
                buf_opcode = opcode
                if not fin:
                    continue
            elif opcode == 0x0:                     # continuation
                buf += data
                if not fin:
                    continue
            else:
                continue
            if buf_opcode == 0x1:
                self._on_text(bytes(buf))
            buf = bytearray()
            buf_opcode = 0

    def _on_text(self, raw):
        try:
            msg = json.loads(raw.decode("utf-8", "replace"))
        except Exception:
            return
        if not isinstance(msg, dict):
            return
        type_ = str(msg.get("type") or "").strip()
        tid = str(msg.get("id") or "").strip()
        if not type_ or not tid:
            # 上游信封（WSEnvelope）要求 id/type 非空并 strip；空的直接丢，
            # 免得把"空事件"算进事件计数里干扰判断
            return
        data = msg.get("data")
        self.sig_event.emit(type_, tid, data if isinstance(data, dict) else {})

    def _send(self, payload):
        try:
            if self._sock is not None:
                self._sock.sendall(payload)
        except Exception:
            pass

    def _close_sock(self):
        s, self._sock = self._sock, None
        if s is not None:
            try:
                s.close()
            except Exception:
                pass


def _mas_short(uid):
    """uuid 太长，列表里只展示前 8 位（后端没有更友好的短名）。"""
    return (uid or "")[:8]


def _mas_clear_body(lay):
    """清空列表容器：保留末尾的 stretch 占位，删掉所有行控件。"""
    while lay.count() > 1:
        item = lay.takeAt(0)
        w = item.widget()
        if w is not None:
            w.setParent(None)
            w.deleteLater()


def _mas_clear_head(lay):
    """清空操作条布局（连 stretch 一起）——按钮每次渲染都重建，先全清再加。"""
    while lay.count():
        item = lay.takeAt(0)
        w = item.widget()
        if w is not None:
            w.setParent(None)
            w.deleteLater()


def _mas_menu_at(btn, menu):
    """在按钮正下方弹出菜单（用按钮自己的坐标，不依赖全局鼠标位置）。"""
    try:
        menu.exec(btn.mapToGlobal(QPoint(0, btn.height())))
    except Exception:
        pass


def _mas_add_body(lay, w):
    """把行控件插到 stretch 之前（列表从上往下长）。"""
    lay.insertWidget(max(0, lay.count() - 1), w)


def _mas_hint(text):
    """一段灰色提示卡片（后端未启动 / 空列表时用）。"""
    box = CardWidget()
    v = QVBoxLayout(box)
    v.setContentsMargins(16, 14, 16, 14)
    lbl = CaptionLabel(text)
    lbl.setWordWrap(True)
    lbl.setStyleSheet("color:#8a8d96;")
    v.addWidget(lbl)
    return box


def _mas_tail(path, max_bytes):
    """读文本文件最后 max_bytes 字节，返回 (文本, 说明)。

    从尾部按字节读、再丢掉可能被截半的第一行 —— 否则多字节 UTF-8 会被
    切成乱码（日志里有大量中文）。
    """
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            if size > max_bytes:
                f.seek(size - max_bytes)
                f.readline()
            raw = f.read()
        return raw.decode("utf-8", "replace"), ""
    except FileNotFoundError:
        return "", "还没有日志文件"
    except Exception as e:
        return "", "读取日志失败：%s" % e


class _MasKVRow(QWidget):
    """服务信息里的一行「标签: 值」（值可选中复制）。"""

    def __init__(self, key, value, parent=None):
        super().__init__(parent)
        h = QHBoxLayout(self)
        h.setContentsMargins(16, 5, 16, 5)
        h.setSpacing(12)
        kl = CaptionLabel(str(key))
        kl.setFixedWidth(96)
        kl.setStyleSheet("color:#8a8d96;")
        h.addWidget(kl)
        vl = BodyLabel(str(value))
        vl.setWordWrap(True)
        vl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        h.addWidget(vl, 1)


class _MasQueueCard(CardWidget):
    """一条调度队列：名称/模式/定时 + 队列项与定时项摘要 + 运行/停止/添加脚本/删除。"""

    sig_run = Signal(str, bool)      # (queueId, is_cycle)
    sig_stop = Signal(str)
    sig_add_item = Signal(str, object)   # (queueId, 触发按钮) → 上层在按钮下方弹菜单
    sig_delete = Signal(str)         # queueId

    def __init__(self, uid, info, items, times, running_task="",
                 script_names=None, parent=None):
        super().__init__(parent)
        info = info or {}
        script_names = script_names or {}
        self._is_cycle = bool(info.get("CycleEnabled"))
        v = QVBoxLayout(self)
        v.setContentsMargins(16, 12, 14, 12)
        v.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(10)
        top.addWidget(StrongBodyLabel(info.get("Name") or ("队列 " + _mas_short(uid))))
        mode = CaptionLabel(self._mode_text(info))
        mode.setStyleSheet("color:#8a8d96;")
        top.addWidget(mode)
        top.addStretch(1)

        add_btn = PushButton("＋ 添加脚本")
        add_btn.setFixedHeight(30)
        add_btn.setCursor(Qt.PointingHandCursor)
        add_btn.clicked.connect(lambda: self.sig_add_item.emit(uid, add_btn))
        top.addWidget(add_btn)

        del_btn = PushButton("删除队列")
        del_btn.setFixedHeight(30)
        del_btn.setCursor(Qt.PointingHandCursor)
        del_btn.clicked.connect(lambda: self.sig_delete.emit(uid))
        top.addWidget(del_btn)

        if running_task:
            btn = PushButton("停止运行")
            btn.clicked.connect(lambda: self.sig_stop.emit(running_task))
        else:
            # 上游约束：循环队列只能以 CycleRun 启动（且同一循环队列不许重复启动），
            # 定时队列则以 AutoProxy 跑一轮。用错模式会被后端直接拒绝（ValueError）。
            btn = PrimaryPushButton("启动循环" if self._is_cycle else "立即运行")
            btn.clicked.connect(
                lambda: self.sig_run.emit(uid, self._is_cycle))
        btn.setFixedHeight(30)
        btn.setCursor(Qt.PointingHandCursor)
        top.addWidget(btn)
        v.addLayout(top)

        lines = []
        for it in items or []:
            sc = ((it.get("Info") or {}).get("ScriptId")) or ""
            nm = script_names.get(sc) or (("脚本 " + _mas_short(sc)) if sc else "未选择脚本")
            lines.append(nm + "（" + self._schedule_text(it.get("Schedule") or {}) + "）")
        for ts in times or []:
            ti = ts.get("Info") or {}
            lines.append("定时 %s · %s" % (ti.get("Time") or "?",
                                        "已启用" if ti.get("Enabled") else "已停用"))
        if not lines:
            lines.append("还没有队列项或定时项")
        for ln in lines[:8]:
            lbl = CaptionLabel("· " + ln)
            lbl.setStyleSheet("color:#8a8d96;")
            v.addWidget(lbl)
        if len(lines) > 8:
            more = CaptionLabel("· 另有 %d 项…" % (len(lines) - 8))
            more.setStyleSheet("color:#8a8d96;")
            v.addWidget(more)

    @staticmethod
    def _mode_text(info):
        parts = []
        if info.get("CycleEnabled"):
            parts.append("循环队列")
        parts.append("定时开启" if info.get("TimeEnabled") else "定时关闭")
        parts.append({"Never": "不随启动运行", "Always": "启动即运行",
                      "DailyFirst": "每日首次"}.get(info.get("StartUpMode") or "", ""))
        parts.append({"Shutdown": "完成后关机", "ShutdownForce": "完成后强制关机",
                      "Reboot": "完成后重启", "Hibernate": "完成后休眠",
                      "Sleep": "完成后睡眠", "KillSelf": "完成后退出自身",
                      "Logoff": "完成后注销"}.get(info.get("AfterAccomplish") or "", ""))
        return " · ".join(p for p in parts if p)

    # 星期中文化：直接显示 Monday,Tuesday… 又长又难看，队列卡一行放不下
    _DAY_CN = {"Monday": "周一", "Tuesday": "周二", "Wednesday": "周三",
               "Thursday": "周四", "Friday": "周五", "Saturday": "周六",
               "Sunday": "周日"}

    @staticmethod
    def _schedule_text(sch):
        if not sch.get("Enabled"):
            return "不参与循环"
        if sch.get("Mode") == "interval":
            txt = "每 %s 分钟" % (sch.get("IntervalMinutes") if sch.get("IntervalMinutes")
                                is not None else "?")
        else:
            days = [str(d) for d in (sch.get("Days") or [])]
            if len(days) >= 7:
                day_txt = "每天"
            else:
                day_txt = "、".join(_MasQueueCard._DAY_CN.get(d, d[:3]) for d in days) or "每天"
            txt = "%s %s" % (day_txt, sch.get("Time") or "")
        nra = str(sch.get("NextRunAt") or "")
        # 后端对「还没排下次运行」的项给的是 2000-01-01 占位值，照显会误导用户
        if nra and not nra.startswith("2000-01-01"):
            txt += "，下次 " + nra
        return txt.strip()


class _MasSetupCard(CardWidget):
    """安装状态卡：未装给「安装」，已装显示版本/目录并给「卸载」。

    其它助手卡片都有装/卸两条路（WeGame 式），MAS 也得有：
    单账号用户根本用不上多账号编排，不该被一个用不上的功能占着。
    """

    sig_install = Signal()
    sig_uninstall = Signal()

    def __init__(self, info, target_dir, busy=False, parent=None):
        super().__init__(parent)
        info = info or {}
        v = QVBoxLayout(self)
        v.setContentsMargins(16, 14, 14, 14)
        v.setSpacing(8)
        self.installed = bool(info.get("uninstall"))

        top = QHBoxLayout()
        top.setSpacing(10)
        title = ("AUTO-MAS 已安装" if self.installed
                 else "AUTO-MAS 尚未安装（可选组件）")
        top.addWidget(StrongBodyLabel(title))
        if self.installed and info.get("version"):
            cap = CaptionLabel(info["version"])
            cap.setStyleSheet("color:#639922;")
            top.addWidget(cap)
        top.addStretch(1)

        if self.installed:
            btn = PushButton("卸载")
            btn.clicked.connect(self.sig_uninstall)
        else:
            btn = PrimaryPushButton("安装 AUTO-MAS")
            btn.clicked.connect(self.sig_install)
        btn.setFixedHeight(32)
        btn.setCursor(Qt.PointingHandCursor)
        btn.setEnabled(not busy)
        self.main_btn = btn
        top.addWidget(btn)
        v.addLayout(top)

        if self.installed:
            loc = info.get("location") or ""
            if loc:
                lbl = CaptionLabel("安装位置：%s" % loc)
                lbl.setWordWrap(True)
                lbl.setStyleSheet("color:#8a8d96;")
                v.addWidget(lbl)
            note = CaptionLabel(
                "卸载走官方卸载程序（注册表 UninstallString），会连它的"
                "安装目录、开始菜单快捷方式与注册表项一起清掉。"
                "本启动器自己的编排数据（auto-mas/ 下的队列/账号）不受影响。")
        else:
            note = CaptionLabel(
                "只在你有多账号 / 定时轮转需求时才需要它。"
                "点「安装」会下载官方安装包（约 116 MB）并调用官方安装程序静默安装到："
                "%s。装完本页即可直接用。" % target_dir)
        note.setWordWrap(True)
        note.setStyleSheet("color:#8a8d96;")
        v.addWidget(note)

        self.bar = IndeterminateProgressBar()
        self.bar.setFixedHeight(4)
        self.bar.setVisible(busy)
        v.addWidget(self.bar)

        self.status = CaptionLabel("")
        self.status.setWordWrap(True)
        self.status.setStyleSheet("color:#8a8d96;")
        v.addWidget(self.status)

    def set_busy(self, on, text=""):
        self.main_btn.setEnabled(not on)
        self.bar.setVisible(bool(on))
        self.main_btn.setText("安装中…" if (on and not self.installed)
                              else ("卸载中…" if on else
                                    ("卸载" if self.installed else "安装 AUTO-MAS")))
        if text:
            self.status.setText(text)


class _MasRuntimeCard(CardWidget):
    """一个正在运行的任务：模式 + 关联脚本状态 + 日志尾部 + 中止。"""

    sig_stop = Signal(str)

    def __init__(self, task, parent=None):
        super().__init__(parent)
        t = task or {}
        v = QVBoxLayout(self)
        v.setContentsMargins(16, 12, 14, 12)
        v.setSpacing(6)

        title = "任务 " + _mas_short(t.get("taskId", ""))
        if t.get("queueId"):
            title += " · 队列任务"
        title += " · " + str(t.get("mode") or "?")
        if t.get("isCycle"):
            title += " · 循环"
        if t.get("stopping"):
            title += " · 正在停止"

        top = QHBoxLayout()
        top.setSpacing(10)
        top.addWidget(StrongBodyLabel(title))
        top.addStretch(1)
        btn = PushButton("中止")
        btn.setFixedHeight(30)
        btn.setCursor(Qt.PointingHandCursor)
        btn.clicked.connect(lambda: self.sig_stop.emit(t.get("taskId", "")))
        top.addWidget(btn)
        v.addLayout(top)

        for si in (t.get("task_info") or [])[:10]:
            lbl = CaptionLabel("· %s：%s" % (
                si.get("name") or _mas_short(si.get("script_id", "")),
                si.get("status") or ""))
            lbl.setStyleSheet("color:#8a8d96;")
            v.addWidget(lbl)
        log = (t.get("log") or "").strip()
        if log:
            lbl = CaptionLabel("\n".join(log.splitlines()[-4:]))
            lbl.setWordWrap(True)
            lbl.setStyleSheet("color:#8a8d96; font-size:11px;")
            v.addWidget(lbl)


class _MasScriptCard(CardWidget):
    """一个脚本配置 + 它下面的账号（当前只读展示：写配置需要完整表单，后续版本再做）。

    ⚠️ 脱敏红线：上游的读接口（/api/scripts/get、/api/scripts/user/get）默认
    `toDict(if_decrypt=True)`，会把 DPAPI 解密后的**明文密码/令牌**一起返回
    （Info.Password、MirrorChyanCDK、各类 Token…）。所以这里只能白名单取字段
    （名称/类型/ID），**绝不能**把整个配置字典丢进 UI，否则等于把用户凭据
    打印到屏幕上。
    """

    def __init__(self, uid, index_item, data, user_index, user_data, parent=None):
        super().__init__(parent)
        v = QVBoxLayout(self)
        v.setContentsMargins(16, 12, 14, 12)
        v.setSpacing(6)
        info = (data or {}).get("Info") or {}
        name = info.get("Name") or _mas_short(uid)

        top = QHBoxLayout()
        top.setSpacing(10)
        top.addWidget(StrongBodyLabel(str(name)))
        cap = CaptionLabel("%s · ID %s" % ((index_item or {}).get("type") or "?",
                                           _mas_short(uid)))
        cap.setStyleSheet("color:#8a8d96;")
        top.addWidget(cap)
        top.addStretch(1)
        v.addLayout(top)

        users = []
        for it in user_index or []:
            u = it.get("uid", "")
            ui = ((user_data or {}).get(u) or {}).get("Info") or {}
            users.append(ui.get("Name") or _mas_short(u))
        if users:
            for nm in users[:10]:
                lbl = CaptionLabel("· 账号 " + str(nm))
                lbl.setStyleSheet("color:#8a8d96;")
                v.addWidget(lbl)
            if len(users) > 10:
                more = CaptionLabel("· 另有 %d 个账号…" % (len(users) - 10))
                more.setStyleSheet("color:#8a8d96;")
                v.addWidget(more)
        else:
            lbl = CaptionLabel("· 还没有账号")
            lbl.setStyleSheet("color:#8a8d96;")
            v.addWidget(lbl)


class MasPage(QWidget):
    """AUTO-MAS 任务编排页（启动器原生界面）。

    生命周期：后端由本页持有的 ServiceWorker 拉起，**切页不停后端**
    （用户可能正在跑队列）；只有启动器真正退出时才优雅关闭（见 shutdown()）。

    入口不在侧栏：总览页右上角的「AUTO-MAS 任务编排」按钮进来（WeGame 式插件位），
    因为它是「管助手本体」的编排插件，与 6 个游戏助手不是同一层级。
    """

    sig_status = Signal(str, str)    # (state, detail) → 总览页右上角状态灯

    def __init__(self, parent=None):
        super().__init__(parent)
        # ---- 后端状态 ----
        self._worker = None
        self._state = "stopped"      # stopped/starting/ready/stopping/failed
        self._detail = ""
        self._port = 0
        self._base = ""              # http://127.0.0.1:<port>，未就绪时为空
        self._health = {}
        self._auto_started = False
        # ---- 数据缓存（全部来自后端 HTTP）----
        self._queues = {}            # queueUid -> Info dict
        self._items = {}             # queueUid -> [QueueItem]
        self._times = {}             # queueUid -> [TimeSet]
        self._scripts = []           # [ScriptIndexItem]
        self._script_data = {}       # scriptUid -> config
        self._users = {}             # scriptUid -> {"index": [...], "data": {...}}
        self._runtime = []
        # ---- 实时事件通道（WebSocket）----
        self._events = None          # MasEventClient
        self._ws_state = "off"
        self._ws_detail = ""
        self._ws_events = 0          # 收到的事件条数（界面显示，便于判断是否真有推送）
        self._live_tasks = {}        # taskId -> {"text","mode","name","state","info"}
        self._live_notices = []
        self._live_dirty = False
        # ---- 线程/目录 ----
        self._setup_card = None
        self._setup_worker = None
        self._setup_busy = False
        self._setup_target = auto_mas_install_dir()
        self._jobs = []
        self._busy = False
        self._home = auto_mas_home()
        self._log_path = os.path.join(self._home, "debug", "app.log")
        self._bodies = {}
        self._heads = {}
        self._seg_index = {}
        self._build_ui()
        self._render_all()

    # ================= 界面搭建 =================
    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 22, 28, 22)
        root.setSpacing(14)

        # ---- 顶部：后端服务条 ----
        bar = CardWidget()
        bl = QVBoxLayout(bar)
        bl.setContentsMargins(18, 14, 16, 14)
        bl.setSpacing(8)

        row = QHBoxLayout()
        row.setSpacing(10)
        self.dot = QLabel("●")
        self.dot.setFixedWidth(14)
        self.dot.setStyleSheet("color:#8a8d96; font-size:15px;")
        row.addWidget(self.dot)
        row.addWidget(StrongBodyLabel("AUTO-MAS 任务编排"))
        self.state_lbl = CaptionLabel("未启动")
        self.state_lbl.setStyleSheet("color:#8a8d96;")
        row.addWidget(self.state_lbl)
        row.addStretch(1)

        self.start_btn = PrimaryPushButton("启动后端")
        self.start_btn.setFixedHeight(32)
        self.start_btn.setCursor(Qt.PointingHandCursor)
        self.start_btn.clicked.connect(self.start_backend)
        row.addWidget(self.start_btn)

        self.stop_btn = PushButton("停止后端")
        self.stop_btn.setFixedHeight(32)
        self.stop_btn.setCursor(Qt.PointingHandCursor)
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.stop_backend)
        row.addWidget(self.stop_btn)

        self.refresh_btn = PushButton("刷新")
        self.refresh_btn.setFixedHeight(32)
        self.refresh_btn.setCursor(Qt.PointingHandCursor)
        self.refresh_btn.clicked.connect(self.reload)
        row.addWidget(self.refresh_btn)

        self.open_desk_btn = PrimaryPushButton("完整配置")
        self.open_desk_btn.setFixedHeight(32)
        self.open_desk_btn.setCursor(Qt.PointingHandCursor)
        self._desk_exe = auto_mas_desktop_exe()
        if self._desk_exe:
            self.open_desk_btn.setToolTip(
                "打开 AUTO-MAS 完整客户端（Electron 窗口）：\n"
                "配账号密码、游戏路径、模拟器、定时任务等全功能都在这里。\n\n"
                "本页负责编排与看日志，两边互补；\n"
                "客户端读自己的安装目录配置，与本页数据目录不是同一套。")
            self.open_desk_btn.clicked.connect(self._open_desktop)
        else:
            self.open_desk_btn.setEnabled(False)
            self.open_desk_btn.setToolTip(
                "未找到 AUTO-MAS.exe（尚未安装或装到了别处）。\n"
                "可在 config.json 用 auto_mas_desktop 指定路径。")
        row.addWidget(self.open_desk_btn)
        bl.addLayout(row)

        self.detail_lbl = CaptionLabel("")
        self.detail_lbl.setWordWrap(True)
        self.detail_lbl.setStyleSheet("color:#8a8d96;")
        bl.addWidget(self.detail_lbl)
        root.addWidget(bar)

        # ---- 视图切换 ----
        self.seg = SegmentedWidget()
        self.seg.addItem("live", "实时任务日志")
        self.seg.addItem("queue", "任务队列")
        self.seg.addItem("scripts", "脚本与账号")
        self.seg.addItem("log", "运行日志")
        self.seg.addItem("setup", "组件（安装/卸载）")
        self.seg.addItem("service", "服务信息")
        self.seg.currentItemChanged.connect(self._on_seg)
        root.addWidget(self.seg)

        self.views = QStackedWidget()
        seg_keys = ("live", "queue", "scripts", "log", "setup", "service")
        self.live_view = self._make_live_view()
        self.queue_view = self._make_list_view("queue")
        self.scripts_view = self._make_list_view("scripts")
        self.log_view = self._make_log_view()
        self.setup_view = self._make_list_view("setup")
        self.service_view = self._make_list_view("service")
        for i, w in enumerate((self.live_view, self.queue_view, self.scripts_view,
                               self.log_view, self.setup_view, self.service_view)):
            self.views.addWidget(w)
            self._seg_index[seg_keys[i]] = i
        root.addWidget(self.views, 1)
        # 默认停在「任务队列」（编排的主战场）；实时日志是跑起来之后才看的
        self.seg.setCurrentItem("queue")

        self._timer = QTimer(self)
        self._timer.setInterval(AUTO_MAS_REFRESH_MS)
        self._timer.timeout.connect(self.reload)

        # 实时日志的合并渲染定时器：上游按增量推日志，一次可能连来很多条，
        # 逐条重排 QTextEdit 会拖 UI（本项目 10-07 的教训：高频小额操作累积）。
        self._live_timer = QTimer(self)
        self._live_timer.setSingleShot(True)
        self._live_timer.setInterval(MAS_WS_LIVE_RENDER_MS)
        self._live_timer.timeout.connect(self._render_live)

    def _make_list_view(self, key):
        """一个视图 = 顶部操作条 + 滚动列表；操作条内容每次渲染时重建。"""
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        head = QHBoxLayout()
        head.setContentsMargins(4, 0, 12, 0)
        head.setSpacing(8)
        v.addLayout(head)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        holder = QWidget()
        lay = QVBoxLayout(holder)
        lay.setContentsMargins(4, 4, 12, 12)
        lay.setSpacing(10)
        lay.addStretch(1)
        scroll.setWidget(holder)
        v.addWidget(scroll, 1)
        self._heads[key] = head
        self._bodies[key] = lay
        return box

    def _make_live_view(self):
        """实时任务日志：接后端 WebSocket 的任务日志/状态增量。

        与「运行日志」的区别：那边 tail 的是后端自己的 app.log（服务级、落盘、
        15 秒粒度）；这里推的是**任务级**实时日志（脚本跑起来的每一行），
        只有 WebSocket 有（上游没有对应的 HTTP 接口）。
        """
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(4, 4, 12, 12)
        v.setSpacing(8)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(8)
        self.live_note = CaptionLabel("实时通道未连接（先启动后端）")
        self.live_note.setStyleSheet("color:#8a8d96;")
        self.live_note.setWordWrap(True)
        head.addWidget(self.live_note, 1)
        self.live_clear_btn = PushButton("清空")
        self.live_clear_btn.setFixedHeight(28)
        self.live_clear_btn.setCursor(Qt.PointingHandCursor)
        self.live_clear_btn.clicked.connect(self.clear_live)
        head.addWidget(self.live_clear_btn)
        v.addLayout(head)
        self.live_edit = QTextEdit()
        self.live_edit.setReadOnly(True)
        self.live_edit.setStyleSheet(
            "font-family:Consolas,'Courier New',monospace; font-size:12px;")
        v.addWidget(self.live_edit, 1)
        return box

    def _make_log_view(self):
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(4, 4, 12, 12)
        v.setSpacing(8)
        self.log_note = CaptionLabel("")
        self.log_note.setStyleSheet("color:#8a8d96;")
        self.log_note.setWordWrap(True)
        v.addWidget(self.log_note)
        self.log_edit = QTextEdit()
        self.log_edit.setReadOnly(True)
        self.log_edit.setStyleSheet(
            "font-family:Consolas,'Courier New',monospace; font-size:12px;")
        v.addWidget(self.log_edit, 1)
        return box

    def _on_seg(self, key):
        idx = self._seg_index.get(key)
        if idx is not None:
            self.views.setCurrentIndex(idx)

    # ================= 页面可见性 =================
    def showEvent(self, event):
        """首次进入本页：自动拉起后端（常驻到启动器退出）；并开始定时刷新。"""
        super().showEvent(event)
        if not self._auto_started:
            self._auto_started = True
            if bool(_load_cfg_safe().get("mas_enabled", True)):
                self.start_backend()
        self._timer.start()
        self.reload()

    def hideEvent(self, event):
        # 页面不可见就停刷新：没必要每 15 秒为看不见的界面发 HTTP
        self._timer.stop()
        super().hideEvent(event)

    # ================= 后端生命周期 =================
    def start_backend(self):
        if self._state in ("starting", "ready", "stopping"):
            return
        repo, py = auto_mas_paths()
        if not repo:
            self._set_state("failed",
                            "未找到 AUTO-MAS 后端（vendor/auto-mas 与本机安装都缺失）")
            return
        if not py:
            self._set_state("failed",
                            "找到后端源码，但没有可用的 Python 3.12 解释器。"
                            "AUTO-MAS 自带解释器约 449 MB，不随启动器打包；"
                            "请安装 AUTO-MAS（或用源码运行时指定其 environment/python）。")
            return
        self._home = auto_mas_home()
        try:
            os.makedirs(self._home, exist_ok=True)
        except Exception as e:
            self._set_state("failed", "数据目录不可用：%s" % e)
            return
        old = self._worker
        w = ServiceWorker(repo, py, self._home)
        w.sig_state.connect(self._on_worker_state)
        self._worker = w
        self._set_state("starting", "正在拉起后端…（首次启动要初始化配置，约 10~30 秒）")
        w.start()
        if old is not None and not old.isRunning():
            old.deleteLater()

    def stop_backend(self):
        w = self._worker
        if w is None or not w.isRunning():
            self._set_state("stopped", "后端未运行")
            return
        w.request_stop()
        self._set_state("stopping", "正在停止后端…（先走 close 接口，超时再杀进程树）")

    def shutdown(self):
        """启动器退出前回收后端（Job Object 是兜底，正常路径仍要优雅关闭）。"""
        try:
            self._timer.stop()
        except Exception:
            pass
        self._stop_events()
        w = self._worker
        if w is not None and w.isRunning():
            try:
                w.request_stop()
                w.wait(AUTO_MAS_CLOSE_TIMEOUT_SEC * 1000 + 5000)
            except Exception:
                pass

    def _on_worker_state(self, state, detail):
        if state == "ready":
            w = self._worker
            self._port = int(getattr(w, "_port", 0) or 0)
            self._base = ("http://127.0.0.1:%d" % self._port) if self._port else ""
            self._health = dict(getattr(w, "_health", None) or {})
            self._set_state("ready", "已就绪：%s（数据目录 %s）" % (detail, self._home))
            self._start_events()          # 实时通道（任务日志/状态）
            self.reload()
            return
        self._stop_events()
        self._base = ""
        self._port = 0
        if state == "failed":
            self._health = {}
            self._set_state("failed", detail)
        elif state == "stopped":
            self._health = {}
            self._set_state("stopped", detail or "后端已停止")
        else:                                   # starting
            self._set_state("starting", detail)
        self._render_all()

    def _set_state(self, state, detail=""):
        self._state = state
        self._detail = detail or ""
        # 总览页右上角的状态灯不轮询，靠这个信号推（省一次定时器 + 保证一致）
        try:
            self.sig_status.emit(state, self._detail)
        except Exception:
            pass
        color = {"stopped": "#8a8d96", "starting": "#EF9F27", "ready": "#639922",
                 "stopping": "#EF9F27", "failed": "#E24B4A"}.get(state, "#8a8d96")
        text = {"stopped": "未启动", "starting": "启动中…", "ready": "运行中",
                "stopping": "停止中…", "failed": "不可用"}.get(state, state)
        self.dot.setStyleSheet("color:%s; font-size:15px;" % color)
        if state == "ready" and self._port:
            self.state_lbl.setText("%s · 端口 %d" % (text, self._port))
        else:
            self.state_lbl.setText(text)
        self.detail_lbl.setText(self._detail)
        self.start_btn.setEnabled(state in ("stopped", "failed"))
        self.stop_btn.setEnabled(state in ("starting", "ready"))
        self.refresh_btn.setEnabled(state == "ready" and not self._busy)

    # ================= 数据刷新 =================
    def reload(self):
        """重画全部视图；后端就绪时再异步拉一轮数据。"""
        self._render_all()
        if not self._base or self._busy:
            return
        self._busy = True
        self.refresh_btn.setEnabled(False)
        calls = [
            ("queues", "/api/queue/get", {}),
            ("scripts", "/api/scripts/get", {}),
            ("runtime", "/api/dispatch/runtime-snapshot", None),
        ]
        self._stage(calls, self._on_primary, final=False)

    def _stage(self, calls, cb, final):
        """发起一批 HTTP（后台线程）；cb 在主线程被调用。"""
        w = MasApiBatchWorker(self._base, calls, self)
        self._jobs.append(w)
        w.sig_done.connect(lambda res, _w=w: self._on_stage(_w, res, cb, final))
        w.start()

    def _on_stage(self, w, res, cb, final):
        if w in self._jobs:
            self._jobs.remove(w)
        try:
            w.deleteLater()
        except Exception:
            pass
        try:
            cb(res or {})
        finally:
            if final:
                self._busy = False
                self.refresh_btn.setEnabled(self._state == "ready")

    def _on_primary(self, res):
        ok, data = res.get("queues", (False, ""))
        if ok and isinstance(data, dict):
            index = data.get("index") or []
            conf = data.get("data") or {}
            self._queues = {}
            for it in index:
                uid = it.get("uid", "")
                self._queues[uid] = (conf.get(uid) or {}).get("Info") or {}
        ok, data = res.get("scripts", (False, ""))
        if ok and isinstance(data, dict):
            self._scripts = data.get("index") or []
            self._script_data = data.get("data") or {}
        ok, data = res.get("runtime", (False, ""))
        if ok and isinstance(data, dict):
            self._runtime = data.get("tasks") or []
        self._render_all()

        # 第二段：队列项/定时项/账号（数量都很小，一次批次发完）
        calls = []
        for uid in list(self._queues):
            calls.append(("items:" + uid, "/api/queue/item/get", {"queueId": uid}))
            calls.append(("times:" + uid, "/api/queue/time/get", {"queueId": uid}))
        for it in self._scripts:
            uid = it.get("uid", "")
            calls.append(("users:" + uid, "/api/scripts/user/get", {"scriptId": uid}))
        if not calls:
            self._busy = False
            self.refresh_btn.setEnabled(self._state == "ready")
            return
        self._stage(calls, self._on_secondary, final=True)

    def _on_secondary(self, res):
        self._items = {}
        self._times = {}
        self._users = {}
        for key, (ok, data) in res.items():
            if not ok or not isinstance(data, dict):
                continue
            index = data.get("index") or []
            conf = data.get("data") or {}
            if key.startswith("items:"):
                uid = key[6:]
                self._items[uid] = [conf.get(i.get("uid", "")) or {} for i in index]
            elif key.startswith("times:"):
                uid = key[6:]
                self._times[uid] = [conf.get(i.get("uid", "")) or {} for i in index]
            elif key.startswith("users:"):
                uid = key[6:]
                self._users[uid] = {"index": index, "data": conf}
        self._render_all()

    # ================= 实时通道（WebSocket） =================
    def _start_events(self):
        """后端就绪后接上实时通道。已在跑就不重复建（幂等）。"""
        self._stop_events()
        if not self._port:
            return
        try:
            c = MasEventClient(self._port)
            c.sig_state.connect(self._on_ws_state)
            c.sig_event.connect(self._on_ws_event)
            self._events = c
            self._ws_state = "connecting"
            self._ws_detail = ""
            c.start()
        except Exception as e:
            self._events = None
            self._ws_state = "error"
            self._ws_detail = "%s: %s" % (type(e).__name__, e)
        self._render_live()

    def _stop_events(self):
        """停掉实时通道（后端停止/启动器退出时调用）。

        「让位」提示（4001）只在后端还活着时有意义 —— 后端真停了就回到
        「未连接」，否则界面会一直挂着一条已经不成立的说明。
        """
        c = self._events
        self._events = None
        if c is not None:
            try:
                c.request_stop()
                c.wait(3000)          # 最多等 3 秒，超时也不能挡住退出
            except Exception:
                pass
        self._ws_state = "off"
        self._ws_detail = ""

    def _on_ws_state(self, state, detail):
        # 让位（4001）之后客户端会再发一个 stopped 收尾；那个不能覆盖掉
        # 「已被官方界面接管」的关键提示，否则用户会以为是普通断开。
        if state == "stopped" and self._ws_state == "yielded":
            return
        self._ws_state = state
        self._ws_detail = detail or ""
        # error/closed 会由客户端自己重连，这里只更新提示，不重复建线程
        self._live_dirty = True
        self._live_timer.start()

    def _on_ws_event(self, type_, tid, data):
        """处理上游事件信封（type/id/data）。

        上游语义（vendor/auto-mas/app/core/ws/task_manager 侧）：
          · task.log.updated 的 data.append=True 时 log 是**新增片段**，
            False 时是整段替换 + firstLine 有真实行号；
          · task.created 只在 TaskManager 上发一次，带 mode/queueId/taskName；
          · task.completed 带 outcome/error。
        """
        self._ws_events += 1
        if type_ == "task.created":
            t = self._live_task(tid)
            t["mode"] = data.get("mode") or t.get("mode") or ""
            t["name"] = data.get("taskName") or t.get("name") or ""
            t["state"] = "created"
        elif type_ == "task.log.updated":
            t = self._live_task(tid)
            chunk = str(data.get("log") or "")
            if data.get("append"):
                t["text"] = (t.get("text") or "") + chunk
            else:
                t["text"] = chunk
            if len(t["text"]) > MAS_WS_LIVE_TEXT_CAP:
                t["text"] = t["text"][-MAS_WS_LIVE_TEXT_CAP:]
            t["seq"] = data.get("seq")
        elif type_ == "task.info.updated":
            t = self._live_task(tid)
            t["info"] = data.get("task_info") or []
            t["cycle"] = data.get("cycleNextList") or []
        elif type_ == "task.completed":
            t = self._live_task(tid)
            outcome = data.get("outcome") or "?"
            err = data.get("error")
            t["state"] = ("完成：%s" % outcome) + (("（%s）" % err) if err else "")
        elif type_ == "task.notice":
            t = self._live_task(tid)
            t["text"] = (t.get("text") or "") + "\n[%s] %s\n" % (
                data.get("level") or "info", data.get("message") or "")
        elif type_ == "system.notice":
            title = data.get("title") or "系统通知"
            lines = data.get("lines") or []
            self._live_notices.append("%s：%s" % (title, "；".join(str(x) for x in lines)))
        elif type_ == "backend.shutdown.ready":
            self._live_notices.append("后端已完成关闭流程")
        elif type_ == "frontend.close.requested":
            self._live_notices.append("后端请求前端退出")
        else:
            return                    # 其它事件（更新进度/模拟器/签到）本页暂不展示

        # 合并渲染：250ms 内的多条事件只重排一次 QTextEdit
        self._live_dirty = True
        if not self._live_timer.isActive():
            self._live_timer.start()

    def _live_task(self, task_id):
        return self._live_tasks.setdefault(task_id or "?", {
            "text": "", "mode": "", "name": "", "state": "running", "info": []})

    def clear_live(self):
        self._live_tasks = {}
        self._live_notices = []
        self._ws_events = 0
        self._live_dirty = True
        self._render_live()

    def _live_state_text(self):
        return {
            "off": "未连接（先启动后端）",
            "connecting": "连接中…",
            "connected": "已连接，等待任务事件",
            "closed": "连接断开，正在重连…",
            "error": "连接异常，正在重连…",
            "yielded": "已被官方界面接管，实时日志已让位",
            "stopped": "已停止",
        }.get(self._ws_state, self._ws_state)

    def _render_live(self):
        self._live_dirty = False
        try:
            note = "实时通道：%s" % self._live_state_text()
            if self._ws_detail:
                note += "（%s）" % self._ws_detail
            note += " · 事件 %d 条 · 任务 %d 个" % (self._ws_events, len(self._live_tasks))
            self.live_note.setText(note)
            self.live_clear_btn.setEnabled(bool(self._live_tasks or self._live_notices))

            parts = []
            for tid, t in self._live_tasks.items():
                head = "===== 任务 %s" % _mas_short(tid)
                if t.get("mode"):
                    head += " · %s" % t["mode"]
                if t.get("name"):
                    head += " · %s" % t["name"]
                if t.get("state"):
                    head += " · %s" % t["state"]
                head += " ====="
                body = t.get("text") or ""
                for si in (t.get("info") or [])[:8]:
                    body += "\n· %s：%s" % (si.get("name") or _mas_short(si.get("script_id", "")),
                                            si.get("status") or "")
                parts.append(head + "\n" + body)
            if self._live_notices:
                parts.append("===== 系统通知 =====\n" + "\n".join(self._live_notices[-50:]))
            if not parts:
                text = ("（还没有任务事件）\n\n"
                        "任务日志只有 WebSocket 通道有，上游没有对应的 HTTP 接口。\n"
                        "运行一个队列/脚本后，这里会实时滚动它的每一行输出；\n"
                        "后端服务自身的日志（落盘）在「运行日志」分段里看。")
            else:
                text = "\n\n".join(parts)
            self.live_edit.setPlainText(text)
            sb = self.live_edit.verticalScrollBar()
            sb.setValue(sb.maximum())
        except Exception:
            pass

    # ================= 安装 / 卸载 =================
    def _render_setup(self):
        lay = self._bodies["setup"]
        head = self._heads["setup"]
        _mas_clear_body(lay)
        _mas_clear_head(head)
        info = auto_mas_installed_info()
        self._setup_target = auto_mas_install_dir()

        card = _MasSetupCard(info, self._setup_target, self._setup_busy)
        card.sig_install.connect(self.install_component)
        card.sig_uninstall.connect(self.uninstall_component)
        self._setup_card = card
        _mas_add_body(lay, card)

        # 已装但后端跑不起来时，把"去哪下载/重装"的出口也摆出来
        if info.get("uninstall") and self._state == "failed":
            _mas_add_body(lay, _mas_hint(
                "已检测到安装，但后端没能起来（%s）。\n"
                "可以先试「卸载」再重装；安装目录：%s"
                % (self._detail[:80], info.get("location") or self._setup_target)))

        open_btn = PushButton("打开官方下载页")
        open_btn.setFixedHeight(30)
        open_btn.setCursor(Qt.PointingHandCursor)
        open_btn.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(AUTO_MAS_SITE)))
        head.addWidget(open_btn)
        head.addStretch(1)

    def install_component(self):
        """下载官方 zip → 解压 → 调官方安装程序静默安装。"""
        if self._setup_busy:
            return
        if self._state in ("starting", "ready"):
            self._toast("请先停止后端", "安装会覆盖程序文件，请先点「停止后端」",
                        error=True)
            return
        info = auto_mas_installed_info()
        if info.get("uninstall"):
            self._toast("已经装好了", "要重装请先卸载", error=True)
            return
        target = auto_mas_install_dir()
        try:
            ok = QMessageBox.question(
                self.window(), "安装 AUTO-MAS",
                "将下载官方安装包（约 116 MB）并静默安装到：\n%s\n\n"
                "它包含自带的 Python 3.12 运行环境（约 449 MB）。\n"
                "只在你有多账号 / 定时轮转需求时才需要它。继续吗？" % target,
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes
        except Exception:
            ok = False
        if not ok:
            return

        self._setup_busy = True
        if self._setup_card:
            self._setup_card.set_busy(True, "正在准备…")
        w = MasSetupWorker(target)
        w.progress.connect(self._on_setup_progress)
        w.percent.connect(self._on_setup_percent)
        w.done.connect(self._on_setup_done)
        w.failed.connect(self._on_setup_failed)
        self._setup_worker = w
        w.start()

    def uninstall_component(self):
        """调官方卸载程序（注册表 UninstallString），不清用户的编排数据。"""
        if self._setup_busy:
            return
        if self._state in ("starting", "ready"):
            self._toast("请先停止后端", "卸载会删除程序文件，请先点「停止后端」",
                        error=True)
            return
        info = auto_mas_installed_info()
        cmd = info.get("uninstall") or ""
        if not cmd:
            self._toast("没找到卸载入口",
                        "注册表里没有 AUTO-MAS 的卸载项，可能已被卸载过", error=True)
            return
        exe = _strip_quotes((cmd.split(" /")[0].strip() or cmd).strip('"'))
        try:
            ok = QMessageBox.question(
                self.window(), "卸载 AUTO-MAS",
                "将调用官方卸载程序：\n%s\n\n"
                "这会删除它的安装目录（含自带的 Python 运行环境）与开始菜单"
                "快捷方式。\n\n"
                "**本启动器自己的编排数据不会被动**（%s 下的队列/账号/历史会保留），\n"
                "想连它们一起清，请手动删除该目录。确定卸载吗？"
                % (exe, self._home),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes
        except Exception:
            ok = False
        if not ok:
            return

        self._setup_busy = True
        if self._setup_card:
            self._setup_card.set_busy(True, "正在卸载…")
        # NSIS 的静默参数：/S（大小写不敏感）。用官方卸载程序而不是自己删目录，
        # 才能保证注册表项、快捷方式、安装的依赖登记都被正确清掉。
        args = [exe, "/S"] if os.path.isfile(exe) else None
        if args is None:
            self._setup_busy = False
            self._toast("卸载程序不见了", "找不到 %s" % exe, error=True)
            self._render_setup()
            return
        w = _MasRunWorker(args)
        w.done.connect(lambda rc: self._on_uninstall_done(rc))
        self._setup_worker = w
        w.start()

    def _on_setup_progress(self, text):
        if self._setup_card:
            self._setup_card.set_busy(True, text)

    def _on_setup_percent(self, _pct):
        pass          # 进度已包含在 progress 文案里，这里只为接口完整

    def _on_setup_done(self, version):
        self._setup_busy = False
        self._setup_worker = None
        self._toast("安装完成", "AUTO-MAS %s 已安装" % (version or ""))
        self._render_setup()
        # 后端解释器路径变了，重新探测一次即可直接起
        self._set_state("stopped", "已安装，可以点「启动后端」了")
        self._render_all()

    def _on_setup_failed(self, msg):
        self._setup_busy = False
        self._setup_worker = None
        self._render_setup()
        self._toast("安装失败", str(msg or ""), error=True)

    def _on_uninstall_done(self, rc):
        self._setup_busy = False
        self._setup_worker = None
        # 卸载程序返回后注册表可能还没立刻消失，轮询几秒再刷新。
        # 注意这里**不能用 app.processEvents()**：卸载程序可能弹确认框，
        # 在工作线程里跑事件循环会重入 UI，直接在 sleep 里等即可。
        gone = False
        for _ in range(15):
            time.sleep(1)
            if not auto_mas_installed_info().get("uninstall"):
                gone = True
                break
        self._render_setup()
        if gone or rc == 0:
            self._toast("已卸载", "AUTO-MAS 程序本体已移除；编排数据保留在 %s" % self._home)
        else:
            self._toast("卸载程序已运行",
                        "但注册表项仍在（可能它弹了确认框）。请按提示完成后再刷新。",
                        error=True)
        self._set_state("stopped", "组件已卸载")

    # ================= 渲染 =================
    def _render_all(self):
        self._render_queue()
        self._render_scripts()
        self._render_service()
        self._render_log()
        self._render_live()
        self._render_setup()

    def _script_names(self):
        out = {}
        for it in self._scripts:
            uid = it.get("uid", "")
            info = (self._script_data.get(uid) or {}).get("Info") or {}
            out[uid] = info.get("Name") or _mas_short(uid)
        return out

    def _render_queue(self):
        lay = self._bodies["queue"]
        head = self._heads["queue"]
        _mas_clear_body(lay)
        _mas_clear_head(head)
        if not self._base:
            _mas_add_body(lay, _mas_hint(
                "后端未运行：点上方「启动后端」后，这里会列出调度队列、队列项与下次运行时间。"
                "\n数据目录：%s" % self._home))
            return
        new_btn = PushButton("＋ 新建队列")
        new_btn.setFixedHeight(30)
        new_btn.setCursor(Qt.PointingHandCursor)
        new_btn.clicked.connect(self.new_queue)
        head.addWidget(new_btn)
        head.addStretch(1)

        running = {}
        for t in self._runtime:
            qid = t.get("queueId")
            if qid:
                running[qid] = t.get("taskId", "")
        others = [t for t in self._runtime if not t.get("queueId")]
        for t in others:
            card = _MasRuntimeCard(t)
            card.sig_stop.connect(self.stop_task)
            _mas_add_body(lay, card)
        if not self._queues:
            _mas_add_body(lay, _mas_hint(
                "还没有调度队列。点左上「＋ 新建队列」建一条，再点队列上的"
                "「＋ 添加脚本」把脚本排进去，然后「立即运行」即可跑一轮。"))
        names = self._script_names()
        for uid, info in self._queues.items():
            card = _MasQueueCard(uid, info, self._items.get(uid, []),
                                 self._times.get(uid, []),
                                 running.get(uid, ""), names)
            card.sig_run.connect(self.run_queue)
            card.sig_stop.connect(self.stop_task)
            card.sig_add_item.connect(self.pick_script_for_queue)
            card.sig_delete.connect(self.delete_queue)
            _mas_add_body(lay, card)

    def _render_scripts(self):
        lay = self._bodies["scripts"]
        head = self._heads["scripts"]
        _mas_clear_body(lay)
        _mas_clear_head(head)
        if not self._base:
            _mas_add_body(lay, _mas_hint(
                "后端未运行：点上方「启动后端」后，这里会列出脚本配置与其下的账号。"))
            return
        add_btn = PushButton("＋ 添加脚本")
        add_btn.setFixedHeight(30)
        add_btn.setCursor(Qt.PointingHandCursor)
        add_btn.clicked.connect(lambda: self._pick_from_menu(
            add_btn, "添加脚本（类型）", list(MAS_SCRIPT_TYPES), self.add_script))
        head.addWidget(add_btn)
        head.addStretch(1)

        if not self._scripts:
            _mas_add_body(lay, _mas_hint(
                "还没有脚本配置。点左上「＋ 添加脚本」按游戏选类型即可新建；"
                "新建后还需要在 AUTO-MAS 官方界面里补全游戏路径与账号才能实际跑。"))
            return
        for it in self._scripts:
            uid = it.get("uid", "")
            u = self._users.get(uid) or {}
            _mas_add_body(lay, _MasScriptCard(
                uid, it, self._script_data.get(uid) or {},
                u.get("index") or [], u.get("data") or {}))

    def _render_service(self):
        lay = self._bodies["service"]
        _mas_clear_body(lay)
        repo, py = auto_mas_paths()
        h = self._health or {}
        rows = [
            ("状态", self._detail or self.state_lbl.text()),
            ("后端版本", h.get("version") or "—"),
            ("提交", h.get("commit") or "—"),
            ("协议版本", h.get("protocol") if h.get("protocol") is not None else "—"),
            ("后台初始化", h.get("backgroundStatus") or "—"),
            ("监听端口", self._port or "—"),
            ("后端源码", repo or "未找到"),
            ("后端解释器", py or "未找到"),
            ("数据目录", self._home),
            ("日志文件", self._log_path),
        ]
        box = CardWidget()
        bv = QVBoxLayout(box)
        bv.setContentsMargins(4, 8, 4, 8)
        bv.setSpacing(2)
        for k, val in rows:
            bv.addWidget(_MasKVRow(k, val))
        _mas_add_body(lay, box)

        for warn in (h.get("backgroundWarnings") or [])[:20]:
            _mas_add_body(lay, _mas_hint("后台警告：" + str(warn)))
        if h.get("backgroundError"):
            _mas_add_body(lay, _mas_hint("后台初始化失败：" + str(h.get("backgroundError"))))
        if not self._base and self._state in ("stopped", "failed"):
            _mas_add_body(lay, _mas_hint(
                "后端未运行。缺 Python 3.12 运行环境时本页会标为「不可用」，"
                "但不影响其它助手的安装/更新/启动。"))

    def _render_log(self):
        text, note = _mas_tail(self._log_path, AUTO_MAS_LOG_TAIL_BYTES)
        self.log_note.setText(
            "后端日志：%s%s" % (self._log_path, ("（%s）" % note) if note else ""))
        if not text:
            text = note or "（还没有日志）"
        self.log_edit.setPlainText(text)
        sb = self.log_edit.verticalScrollBar()
        sb.setValue(sb.maximum())

    # ================= 动作 =================
    def run_queue(self, queue_id, is_cycle=False):
        # mode 必须按队列类型选：循环队列只认 CycleRun，定时队列走 AutoProxy 跑一轮。
        # 选错后端会直接抛 ValueError 并把 code=500 塞回 OutBase（HTTP 仍是 200）。
        self._post_action("/api/dispatch/start",
                          {"mode": "CycleRun" if is_cycle else "AutoProxy",
                           "taskId": queue_id},
                          "已请求启动循环队列" if is_cycle else "已请求运行队列")

    def stop_task(self, task_id):
        if not task_id:
            return
        self._post_action("/api/dispatch/stop", {"taskId": task_id}, "已请求中止任务")

    # ---------- 新建/删除（真正的写操作，全部走后端 API）----------
    def _build_pick_menu(self, title, pairs, on_pick):
        """构造一个「选一项」菜单（与 exec 分开，便于测试直接触发 action）。"""
        menu = RoundMenu(title=title, parent=self)
        for value, label in pairs:
            act = Action(FluentIcon.ADD, str(label))
            act.triggered.connect(lambda _=False, v=value: on_pick(v))
            menu.addAction(act)
        return menu

    def _pick_from_menu(self, btn, title, pairs, on_pick):
        _mas_menu_at(btn, self._build_pick_menu(title, pairs, on_pick))

    def pick_script_for_queue(self, queue_id, btn=None):
        """给队列挑一个脚本加为队列项（没有脚本时提示先去添加）。"""
        names = self._script_names()
        pairs = [(it.get("uid", ""),
                  names.get(it.get("uid", "")) or _mas_short(it.get("uid", "")))
                 for it in self._scripts]
        if not pairs:
            self._toast("没有脚本", "请先到「脚本与账号」页添加脚本", error=True)
            return
        self._pick_from_menu(btn or self, "添加到队列", pairs,
                             lambda script_id: self.add_item_to_queue(queue_id, script_id))

    def new_queue(self):
        self._post_action("/api/queue/add", {}, "已新建一条调度队列")

    def delete_queue(self, queue_id):
        name = (self._queues.get(queue_id) or {}).get("Name") or _mas_short(queue_id)
        try:
            ok = QMessageBox.question(
                self.window(), "删除队列",
                "确定删除队列「%s」？队列项与定时项会一起删除。" % name,
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes
        except Exception:
            ok = False
        if not ok:
            return
        self._post_action("/api/queue/delete", {"queueId": queue_id},
                          "已删除队列「%s」" % name)

    def add_item_to_queue(self, queue_id, script_id):
        """两步：先 item/add 建空项拿到 id，再 item/update 把 ScriptId 写进去。

        上游没有「带初值新建队列项」的接口（item/add 只吃 queueId），所以必须两步；
        第一步失败时第二步不能发（会写到一个不存在的项上）。
        """
        if not self._base:
            self._toast("后端未运行", "请先启动 AUTO-MAS 后端", error=True)
            return
        calls = [("add", "/api/queue/item/add", {"queueId": queue_id})]
        w = MasApiBatchWorker(self._base, calls, self)
        self._jobs.append(w)
        w.sig_done.connect(
            lambda res, _w=w: self._on_item_created(_w, res, queue_id, script_id))
        w.start()

    def _on_item_created(self, w, res, queue_id, script_id):
        if w in self._jobs:
            self._jobs.remove(w)
        try:
            w.deleteLater()
        except Exception:
            pass
        ok, data = (res or {}).get("add", (False, ""))
        item_id = (data or {}).get("queueItemId") if isinstance(data, dict) else ""
        if not (ok and item_id and int((data or {}).get("code", 200) or 200) == 200):
            msg = (data or {}).get("message") if isinstance(data, dict) else data
            self._toast("添加失败", str(msg or "后端返回异常"), error=True)
            return
        self._post_action("/api/queue/item/update",
                          {"queueId": queue_id, "queueItemId": item_id,
                           "data": {"Info": {"ScriptId": script_id}}},
                          "已把脚本加入队列")

    def add_script(self, type_key):
        self._post_action("/api/scripts/add", {"type": type_key},
                          "已新建脚本（还需在官方界面补全路径/账号）")

    def _post_action(self, path, payload, ok_msg):
        if not self._base:
            self._toast("后端未运行", "请先启动 AUTO-MAS 后端", error=True)
            return
        w = MasApiBatchWorker(self._base, [("action", path, payload)], self)
        self._jobs.append(w)
        w.sig_done.connect(lambda res, _w=w: self._on_action(_w, res, ok_msg))
        w.start()

    def _on_action(self, w, res, ok_msg):
        if w in self._jobs:
            self._jobs.remove(w)
        try:
            w.deleteLater()
        except Exception:
            pass
        ok, data = (res or {}).get("action", (False, ""))
        if ok and isinstance(data, dict) and int(data.get("code", 200) or 200) == 200:
            self._toast("已下发", ok_msg)
            QTimer.singleShot(800, self.reload)
            return
        msg = data.get("message") if isinstance(data, dict) else data
        self._toast("操作失败", str(msg or "后端返回异常"), error=True)

    def _toast(self, title, content, error=False):
        try:
            if error:
                InfoBar.error(title, content, duration=4000, parent=self,
                              position=InfoBarPosition.TOP_RIGHT)
            else:
                InfoBar.success(title, content, duration=2500, parent=self,
                                position=InfoBarPosition.TOP_RIGHT)
        except Exception:
            pass

    def _open_desktop(self):
        """打开 AUTO-MAS 完整客户端（新窗口）——全功能配置在这里做。

        本 exe 只做编排；账号密码/游戏路径/模拟器/定时任务等完整表单
        归官方客户端（Electron）。同一时刻两边都连后端时，上游只允许一条
        主 WebSocket，本页收到 4001 会主动让位，不会互踢。
        """
        exe = getattr(self, "_desk_exe", "") or auto_mas_desktop_exe()
        if not exe:
            self._toast("未找到", "未找到 AUTO-MAS 客户端（AUTO-MAS.exe）", error=True)
            return
        run_exe(self.window(), exe)
        self._toast("已打开", "完整配置界面已在新窗口打开")


def _make_scroll_page(child, max_width=900):
    """把内容包成标准的「滚动区 + 水平居中 + 最大宽」页面。

    沿用原来主窗口的布局套路（ScrollArea + 居中 wrapper + 最大宽容器），
    只是把宽度从 760/1040 放宽到 900，利用侧栏布局后更宽的内容区。
    """
    content = QWidget()
    cl = QVBoxLayout(content)
    cl.setContentsMargins(28, 22, 28, 22)
    cl.setSpacing(16)
    cl.addWidget(child)
    cl.addStretch(1)
    content.setMaximumWidth(max_width)

    wrapper = QWidget()
    wl = QHBoxLayout(wrapper)
    wl.setContentsMargins(0, 0, 0, 0)
    wl.addStretch(1)
    wl.addWidget(content, stretch=1)
    wl.addStretch(1)

    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QScrollArea.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    scroll.setWidget(wrapper)

    page = QWidget()
    pl = QVBoxLayout(page)
    pl.setContentsMargins(0, 0, 0, 0)
    pl.addWidget(scroll)
    return page


class SettingsDialog(QDialog):
    """独立设置窗口：包住常驻的 SettingsPage。

    为什么独立成窗：设置内容较长，塞主窗口堆叠页里要么撑出滚动条、
    要么在窗口变矮时把分区压扁；独立窗尺寸自定（可自由缩放、可最大化），
    形态也与 TapTap/WeGame 的设置一致。SettingsPage 实例常驻主窗口
    （self-update 静默检查等直接引用它），对话框只借用显示。

    设置页自带左侧分类导航 + 右侧分区滚动，**外面不再套滚动容器**：
    套两层会出现双滚动条，而且外层限宽会把导航栏挤扁。
    """

    def __init__(self, page, parent=None):
        super().__init__(parent)
        self.setWindowTitle("设置")
        self.resize(900, 660)
        self.setMinimumSize(720, 460)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowContextHelpButtonHint)
        # 单例复用（close 只隐藏不销毁），下次打开秒现且保留滚动位置
        self.setAttribute(Qt.WA_DeleteOnClose, False)

        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        v.addWidget(page, 1)

        page.show()  # 页面此前在 stack 里可能处于隐藏态

        # 右下角关闭按钮：标题栏 X 万一被系统 tooltip/命中问题挡住时的兜底出口
        row = QHBoxLayout()
        row.setContentsMargins(0, 6, 16, 12)
        row.addStretch(1)
        self._close_btn = PushButton("关闭")
        self._close_btn.setFixedSize(96, 32)
        self._close_btn.setCursor(Qt.PointingHandCursor)
        self._close_btn.clicked.connect(self.close)
        row.addWidget(self._close_btn)
        v.addLayout(row)

    def keyPressEvent(self, e):
        # Esc 关闭：QDialog 默认行为被 page 内控件吃掉时的兜底
        if e.key() == Qt.Key_Escape:
            self.close()
            return
        super().keyPressEvent(e)


class _TrayIcon(QSystemTrayIcon):
    """托盘图标：关闭到托盘的载体（设置页可开关，默认关）。

    菜单：显示主窗口 / 退出。「退出」置 _tray_force_exit 后走正常
    closeEvent 清理（心跳/扫描线程/AUTO-MAS 后端优雅关闭都会执行）。
    """

    def __init__(self, win):
        super().__init__(
            QIcon(os.path.join(ASSETS_DIR, "launcher-icon.png")), win)
        self._win = win
        menu = RoundMenu()
        act_show = QAction(FluentIcon.HOME.icon(), "显示主窗口", menu)
        act_show.triggered.connect(self.restore)
        menu.addAction(act_show)
        menu.addSeparator()
        act_quit = QAction(FluentIcon.CLOSE.icon(), "退出", menu)
        act_quit.triggered.connect(self.quit_app)
        menu.addAction(act_quit)
        self.setContextMenu(menu)
        self.setToolTip("游戏助手启动器")
        self.activated.connect(self._on_activated)
        self.show()

    def restore(self):
        """从托盘唤起主窗口并置前（托盘菜单与图标单击共用）。"""
        self._win.restore_window()

    def _on_activated(self, reason):
        # 单击/双击托盘图标 → 唤起主窗口
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.restore()

    def show_minimized_tip(self):
        self.showMessage("游戏助手启动器", "已最小化到托盘，任务继续运行",
                         QSystemTrayIcon.Information, 2000)

    def quit_app(self):
        # 置强制退出标记后走正常 closeEvent：托盘隐藏态下心跳/扫描线程/
        # AUTO-MAS 后端都还在，必须走同一套优雅清理，不能直接 exit。
        self._win._tray_force_exit = True
        self._win.close()
        # 隐藏态下 close() 不会触发 lastWindowClosed（窗口本来就不可见，
        # 不算「最后一个可见窗口关闭」）—— 清理跑了但进程留在托盘退不出去
        #（用户实机反馈）。close 的清理完成后显式退出事件循环。
        try:
            QApplication.instance().quit()
        except Exception:
            pass


class _CloseChoiceDialog(QDialog):
    """关窗选择（用户定稿，对齐 TapTap）：隐藏到任务栏托盘 / 退出启动器。

    「不再提醒」把选择写进 config.tray_close_action（hide / exit），
    之后关窗直接执行不再弹；想改回来在设置里清掉该键即可。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("关闭启动器")
        self.setModal(True)
        v = QVBoxLayout(self)
        v.setContentsMargins(24, 20, 24, 16)
        v.setSpacing(12)
        self.hide_rb = RadioButton("隐藏到任务栏托盘（后台任务继续）")
        self.hide_rb.setChecked(True)
        v.addWidget(self.hide_rb)
        self.exit_rb = RadioButton("退出启动器")
        v.addWidget(self.exit_rb)
        self.remember_chk = CheckBox("不再提醒（记住我的选择）")
        v.addWidget(self.remember_chk)
        ok = PrimaryPushButton("确定")
        ok.clicked.connect(self.accept)
        v.addWidget(ok)

    def result_pair(self):
        """返回 (动作, 是否记住)：动作是 "hide" 或 "exit"。"""
        return ("hide" if self.hide_rb.isChecked() else "exit",
                self.remember_chk.isChecked())


class _NotifyBridge(QObject):
    """把后台线程里的系统通知请求转回 GUI 线程（托盘气泡只能在 GUI 线程弹）。"""

    system = Signal(str, str)


class Launcher(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("游戏助手启动器")
        # 最小宽 800：折叠侧栏(56) + 游戏页卡片最小宽(560) + 页边距(56) + 余量。
        # 原为 1080；放宽后窗口能拖到比 SideBar.AUTO_COLLAPSE_BELOW 更窄，
        # 侧栏「窄窗口自动收成一列图标」的自适应才有触发空间。
        self.setMinimumSize(800, 680)
        self.resize(1240, 800)
        # 窗口图标用「游戏助手启动器」通用图标，而不是某个具体游戏图标
        self.setWindowIcon(QIcon(os.path.join(ASSETS_DIR, "launcher-icon.png")))

        # 托盘（用户定稿，对齐 tubatools）：设置页开启「关闭时最小化到托盘」后，
        # 点关闭隐藏到这里，AUTO-MAS 编排任务继续跑；菜单可唤起/退出。
        self._tray_force_exit = False
        self._tray_minimized = False
        self._tray = _TrayIcon(self)

        # 消息通知的系统通道：后台线程 emit → 队列到 GUI 线程 → 托盘通知
        self._notify_bridge = _NotifyBridge(self)
        self._notify_bridge.system.connect(self._show_system_notify)

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ===== 左侧固定侧栏 =====
        # AUTO-MAS 融合集成状态：从 config.json 读开关（默认启用）。
        # 命名沿用 locked：locked=True 表示功能未启用、入口不显示。
        self._mas_state_locked = not bool(_load_cfg_safe().get("mas_enabled", True))

        # 侧栏**只列游戏助手本体**（+ 总览 + 设置）。
        # AUTO-MAS 入口不在这里：它是「管这些助手」的编排插件，与游戏助手不是
        # 同一层级，摆平级会让用户以为是第 7 个助手（用户实机反馈）。
        # 入口在总览页右上角（带状态灯），仍切入同一个常驻页面。
        self.sidebar = SideBar(list(LIVE_APPS))
        root.addWidget(self.sidebar)
        # 挂进布局后立刻按主窗口当前宽度校正折叠态（启动即窄窗也能正确收起）
        self.sidebar.auto_adapt(self.width())

        # ===== 右侧堆叠内容区 =====
        # 所有页面一次性预创建并常驻：QStackedWidget 切页只是隐藏/显示、不销毁 widget，
        # 因此正在跑的安装/更新线程不会被误杀 —— 这是本次改动的线程安全底线。
        self.stack = QStackedWidget()
        self._page_index = {}

        # 1) 先建好各张 AppCard（总览页要引用它们读状态，必须早于总览页创建）
        #    只给正式助手建卡：预约条目建卡会被 5 秒轮询 / 游戏扫描反复空转拖慢界面
        self.cards = {}  # key -> AppCard（游戏本体扫描结果回调要用）
        game_pages = []
        for app in LIVE_APPS:
            key = app.get("key", "")
            card = AppCard(app)
            self.cards[key] = card
            game_pages.append((key, card))

        # 2) 总览页（依赖 self.cards）：正式助手走卡片网格，预约条目走下方预约区
        self.overview_page = OverviewPage(
            LIVE_APPS, self.cards, on_scan=self.run_game_scan,
            reserved=RESERVED_APPS)
        self.overview_page.sig_open_detail.connect(self.switch_to)

        # 3) 设置页
        self.settings_page = SettingsPage()
        self.settings_page.set_system_notify(self._notify_system_cb())

        # 3b) AUTO-MAS 融合页（原生界面，见文件上方 MasPage）
        #     常驻 stack：切页不销毁，后端进程也不会因为离开页面被停掉。
        self.mas_page = MasPage()
        # 入口接线：总览页右上角按钮 → 按「装没装」分流；MAS 状态 → 总览页状态灯。
        # 状态用信号推、不轮询，所以两边永远一致且不增加定时器。
        self.overview_page.sig_open_mas.connect(self._on_mas_entry)
        self.mas_page.sig_status.connect(self.overview_page.set_mas_status)
        self.overview_page.set_mas_available(not self._mas_state_locked)
        self.overview_page.set_mas_installed(bool(auto_mas_installed_info()))
        self.overview_page.set_mas_status(
            "stopped" if not self._mas_state_locked else "off")

        # 4) 按「总览 → 三个游戏 → AUTO-MAS」顺序入栈，全部常驻
        #    设置不放 stack：点侧栏「设置」弹独立 SettingsDialog（见 switch_to），
        #    独立窗尺寸自定、可自由缩放，内容长也只是窗内滚动，不挤压主窗口布局。
        self._add_page("overview", self.overview_page)
        for key, card in game_pages:
            self._add_page(key, _make_scroll_page(card))
        self._add_page(AUTO_MAS_MENU_KEY, self.mas_page)
        self._settings_dialog = None  # 惰性创建，复用同一实例

        root.addWidget(self.stack, stretch=1)

        self.sidebar.sig_changed.connect(self.switch_to)
        self.sidebar.select("overview")

        # run_game_scan 会禁用/改文案 self.scan_btn，这里指向总览页里那个按钮
        self.scan_btn = self.overview_page.scan_btn

        # 启动稍歇后自动扫一次本机游戏本体（后台线程，不卡 UI）
        self._scan_worker = None
        self._scan_prompted = False
        QTimer.singleShot(1200, self.run_game_scan)

        # 启动器自身更新检查：延后到 2.5s，避开启动高峰（扫描/建页都在前 1.2s 内）。
        # 只在设置页静默查（更新说明写在设置页，不弹窗打扰）；真有新版时把设置页
        # 的下载按钮点亮即可，用户自己决定要不要升。
        QTimer.singleShot(2500, self._self_update_silent_check)

        # 心跳统一在这里启动：此刻所有 AppCard 与总览页都已把 tick 连接挂好
        # （它们各自 __init__ 里只 connect 不 start），因此第一次 tick 时订阅者
        # 全部就绪，不会出现「半张卡没刷到」的错位。
        heartbeat().start()

        # 定时运行：独立 QTimer（心跳在窗口最小化时会停，但定时必须照常跑）
        self._sched_pre_keepawake = None
        self._sched_timer = QTimer(self)
        self._sched_timer.setInterval(5000)
        self._sched_timer.timeout.connect(self._evaluate_schedule)
        self._sched_timer.start()
        QTimer.singleShot(4000, self._sync_wake_task_quiet)

    # ===== 定时运行与电源管理（第 2 批，从 ok-manager 移植）=====
    def _evaluate_schedule(self):
        """每 5 秒：到点就启动对应助手；临近运行/运行中保持电脑不睡。

        一切异常静默 —— 定时是加分项，绝不能影响启动器正常用。
        """
        if _schedule is None:
            return
        try:
            cfg = _load_cfg_safe()
            sch = cfg.get("schedule") or {}
            if not isinstance(sch, dict):
                return
            entries = sch.get("entries") or []
            enabled = bool(sch.get("enabled"))
            now = datetime.now()

            # ① 临近运行：提前进入「不睡」状态（被唤醒后 Windows 几分钟又会睡回去）
            try:
                lead = int(sch.get("wake_lead_minutes") or 5)
            except Exception:
                lead = 5
            nxt = _schedule.next_run(entries, now) if (enabled and entries) else None
            waiting = bool(nxt and _schedule.is_awaiting_run(
                nxt, now, timedelta(minutes=max(lead, 1) + 2)))
            if waiting:
                if getattr(self, "_sched_pre_keepawake", None) is None:
                    try:
                        self._sched_pre_keepawake = _schedule.KeepAwake("scheduled-run")
                    except Exception:
                        pass
            elif getattr(self, "_sched_pre_keepawake", None) is not None:
                try:
                    self._sched_pre_keepawake.release()
                except Exception:
                    pass
                self._sched_pre_keepawake = None

            # ② 到点 / 漏跑补一次（7 天内只补最近一个点）
            if not enabled or not entries:
                return
            last = sch.get("last_fired") or {}
            due = _schedule.find_due_slots(entries, now, last)
            if not due:
                return
            if not isinstance(sch.get("last_fired"), dict):
                sch["last_fired"] = {}
            fired = False
            for entry, slot in due:
                key = str(entry.get("key") or "")
                sch["last_fired"][key] = _schedule.format_slot(slot)
                fired = True
                card = self.cards.get(key)
                if card is None:
                    continue
                try:
                    if card._is_process_running():
                        continue          # 已在跑：算这次已触发，不重复拉起
                    card.launch_app()
                except Exception:
                    pass
            if fired:
                cfg["schedule"] = sch
                _save_cfg_file(cfg)
        except Exception:
            pass

    def _sync_wake_task_quiet(self):
        """启动时把 config.schedule 同步成 Windows 唤醒任务（失败静默）。"""
        if _schedule is None:
            return
        try:
            sch = _load_cfg_safe().get("schedule") or {}
            if not isinstance(sch, dict):
                return
            _schedule.sync_wake_task(
                sch.get("entries") or [],
                int(sch.get("wake_lead_minutes") or 5),
                bool(sch.get("wake_to_run")),
                bool(sch.get("enabled")),
            )
        except Exception:
            pass

    # ===== 消息通知（第 6 批，从 ok-manager 移植）=====
    def _notify_system_cb(self):
        """给通知模块的系统通知回调：后台线程 emit → GUI 线程弹托盘气泡。"""
        return lambda title, body: self._notify_bridge.system.emit(
            str(title or ""), str(body or ""))

    def _show_system_notify(self, title, body):
        """GUI 线程里弹 Windows 通知（托盘气泡）。"""
        try:
            if self._tray is not None:
                self._tray.showMessage(title, body, QSystemTrayIcon.Information, 15000)
        except Exception:
            pass

    def _notify_run_finished(self, app, outcome, detail, summary, report_dir):
        """运行结束按设置推通知（后台线程，失败只写 logs/notifications.log）。"""
        if _notify is None:
            return
        try:
            settings = (_load_cfg_safe().get("notifications") or {})
            entry = {
                "key": app.get("key", ""),
                "display": app.get("display", app.get("key", "")),
                "outcome": outcome,
                "detail": detail or "",
                "duration": summary.get("duration", 0.0),
                "started_at": summary.get("started_at", 0.0),
                "ended_at": summary.get("ended_at", 0.0),
                "exit_code": summary.get("exit_code"),
                "errors": summary.get("errors") or [],
                "report_dir": report_dir,
            }
            _notify.notify_run_async(
                entry, settings, system_notify=self._notify_system_cb(),
                log_dir=os.path.join(LAUNCHER_DIR, "logs"))
        except Exception:
            pass

    def _notify_start_async(self, app):
        """「助手已启动」推送（settings.notify_start 为真才发）。"""
        if _notify is None:
            return
        try:
            settings = (_load_cfg_safe().get("notifications") or {})
            if not settings.get("notify_start"):
                return
            _notify.notify_start_async(
                app.get("display") or app.get("key") or "助手",
                settings, system_notify=self._notify_system_cb(),
                log_dir=os.path.join(LAUNCHER_DIR, "logs"))
        except Exception:
            pass

    def resizeEvent(self, event):
        """窗口宽度变化 → 侧栏自适应（窄收图标列、宽复图标+名字）。

        只转发宽度，不做其它事；SideBar.auto_adapt 幂等，拖动过程中
        同一状态不会反复重排。super 放最后，保证布局按新宽度重算。
        """
        try:
            self.sidebar.auto_adapt(self.width())
        except Exception:
            pass
        super().resizeEvent(event)

    def changeEvent(self, event):
        """窗口最小化时暂停轮询——界面都看不见了，没必要每 5 秒扫一遍进程。

        恢复时立即让缓存失效并强制重扫一次，否则用户切回来会先看到长达一个
        心跳周期的旧状态（例如助手实际已退出、徽章却还显示「运行中」）。
        """
        try:
            if event.type() == QEvent.Type.WindowStateChange:
                minimized = bool(self.isMinimized())
                heartbeat().set_enabled(not minimized)
                if not minimized:
                    proc_scanner().invalidate()
                    proc_scanner().request(force=True)
        except Exception:
            pass
        super().changeEvent(event)

    def restore_window(self):
        """从托盘/最小化恢复主窗口并置前（托盘菜单与单实例激活共用）。"""
        if self.isHidden():
            self.show()
        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event):
        """退出：停心跳、回收扫描线程、优雅关闭 AUTO-MAS 后端。

        后端不清会留孤儿 python 进程（Job Object 只在句柄关闭时兜底，
        正常退出路径必须显式走 close 接口）。

        关窗选择（用户定稿，对齐 TapTap）：config.tray_close_action 未设置时
        弹选择框（隐藏到托盘 / 退出 + 「不再提醒」）；记住选择后直接执行。
        「隐藏」= 任务继续（心跳/后端都不停）；「退出」与托盘菜单「退出」
        （置 _tray_force_exit）走同一套清理。
        """
        if not getattr(self, "_tray_force_exit", False):
            act = (_load_cfg_safe().get("tray_close_action") or "")
            if act not in ("hide", "exit"):
                if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
                    # 测试环境不弹模态框（mas_data 等构造 Launcher 的测试关窗会
                    # 被真对话框挂死）；弹窗链路由 tray_test 用替身专门覆盖
                    act = "exit"
                else:
                    try:
                        dlg = _CloseChoiceDialog(self)
                        if dlg.exec() != QDialog.Accepted:
                            event.ignore()      # 用户点了 X / Esc：取消关闭
                            return
                        act, remember = dlg.result_pair()
                        if remember:
                            cfg = _load_cfg_safe()
                            cfg["tray_close_action"] = act
                            _save_cfg_file(cfg)
                    except Exception:
                        act = "exit"            # 对话框异常兜底：正常退出
            if act == "hide":
                event.ignore()
                self.hide()
                self._tray_minimized = True
                if getattr(self, "_tray", None) is not None:
                    self._tray.show_minimized_tip()
                return
            # act == "exit" → 走下面的完整退出清理
        try:
            heartbeat().set_enabled(False)
            proc_scanner().shutdown()
        except Exception:
            pass
        try:
            self.mas_page.shutdown()
        except Exception:
            pass
        super().closeEvent(event)

    def _self_update_silent_check(self):
        """启动后静默查一次自身更新。失败静默（没网/限流都不该在启动时打扰用户）。"""
        page = getattr(self, "settings_page", None)
        if page is None:
            return
        try:
            page._on_self_check()
        except Exception:
            pass

    def _add_page(self, key, page):
        """登记页面并加入 QStackedWidget（页面一经创建便常驻，切页不销毁）。"""
        self._page_index[key] = self.stack.count()
        self.stack.addWidget(page)

    def switch_to(self, key):
        """切到指定页面（侧栏点击、总览页点卡片两条路径共用）。

        "settings" 特殊：不切 stack，弹独立设置窗口（非模态，可与主窗口并存）。
        其余（含 AUTO-MAS 融合页）都是 stack 里的常驻页，切页只改索引不销毁控件。
        """
        if key == "settings":
            self._open_settings_dialog()
            # 侧栏高亮弹回当前实际页面，避免「设置」停在选中态造成误导
            current = self.stack.currentWidget()
            for k, idx in self._page_index.items():
                if idx == self.stack.currentIndex() and k != "settings":
                    self.sidebar.select(k)
                    break
            return

        idx = self._page_index.get(key)
        if idx is None:
            return
        self.stack.setCurrentIndex(idx)
        if key == AUTO_MAS_MENU_KEY:
            # 编排页没有侧栏项：清掉高亮，否则侧栏会一直停在「总览」造成错觉
            self.sidebar.clear_selection()
        else:
            self.sidebar.select(key)  # 内部有幂等守卫，不会递归

    def _open_settings_dialog(self):
        """弹出设置独立窗（单例复用；已开则置顶激活，不重复创建）。"""
        if self._settings_dialog is None:
            self._settings_dialog = SettingsDialog(self.settings_page, parent=self)
        self._settings_dialog.show()
        self._settings_dialog.raise_()
        self._settings_dialog.activateWindow()

    def _on_mas_entry(self):
        """点右上角 AUTO-MAS：没装就下载安装，装了就进编排页。

        分流理由：首发 exe 不带 MAS（保持 112MB / GPL-3.0），
        要用的人点一下才下增量包——不用的用户永远不会被拖着下载。
        """
        if auto_mas_installed_info().get("uninstall"):
            self.switch_to(AUTO_MAS_MENU_KEY)
            return
        self._install_mas_then_open()

    def _install_mas_then_open(self):
        """下载安装 AUTO-MAS 增量包（走官方安装程序），装完自动进编排页。"""
        if getattr(self, "_mas_setup_worker", None) is not None and \
                self._mas_setup_worker.isRunning():
            return
        target = auto_mas_install_dir()
        try:
            ok = QMessageBox.question(
                self, "安装 AUTO-MAS（可选组件）",
                "AUTO-MAS 是多账号 / 定时轮转的编排插件，只有需要时才有必要装。\n\n"
                "将下载官方安装包（约 116 MB）并静默安装到：\n%s\n\n"
                "它自带 Python 3.12 运行环境（约 449 MB）。\n"
                "单账号用户用不上，可以不装。现在安装吗？" % target,
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes
        except Exception:
            ok = False
        if not ok:
            return

        self.overview_page.mas_btn.setEnabled(False)
        self.overview_page.mas_btn.setText("安装中…")
        self.overview_page.mas_cap.setText("编排插件 · 正在下载安装")
        w = MasSetupWorker(target)
        self._mas_setup_worker = w
        w.progress.connect(self._on_mas_setup_progress)
        w.done.connect(self._on_mas_setup_done)
        w.failed.connect(self._on_mas_setup_failed)
        w.start()

    def _on_mas_setup_progress(self, text):
        try:
            self.overview_page.mas_cap.setText("编排插件 · %s" % text[:24])
        except Exception:
            pass

    def _on_mas_setup_done(self, version):
        self.overview_page.set_mas_installed(True)
        self.overview_page.mas_btn.setEnabled(True)
        self.overview_page.mas_btn.setText("AUTO-MAS 任务编排")
        try:
            QMessageBox.information(
                self, "安装完成",
                "AUTO-MAS %s 已安装。\n\n现在点右上角即可进入编排页；\n"
                "要配账号/脚本路径，进页面后点「官方界面」打开完整客户端。"
                % (version or ""))
        except Exception:
            pass
        self.switch_to(AUTO_MAS_MENU_KEY)

    def _on_mas_setup_failed(self, msg):
        self.overview_page.mas_btn.setEnabled(True)
        self.overview_page.mas_btn.setText("AUTO-MAS 任务编排")
        self.overview_page.set_mas_status("stopped")
        try:
            QMessageBox.critical(self, "安装失败", str(msg or "未知错误"))
        except Exception:
            pass

    def run_game_scan(self):
        """手动点「🔍 扫描游戏」或启动 1.2s 后自动触发。只扫尚未装好助手的 key。"""
        if getattr(self, "_scan_worker", None) is not None and self._scan_worker.isRunning():
            return
        keys = [k for k, c in self.cards.items()
                if not (getattr(c, "_installed", False) or getattr(c, "_host_ready", False))]
        if not keys:
            return
        self.scan_btn.setEnabled(False)
        self.scan_btn.setText("🔍 扫描中…")
        self._scan_worker = GameScanWorker(keys)
        self._scan_worker.done.connect(self._on_game_scan_done)
        self._scan_worker.start()

    def _on_game_scan_done(self, found):
        self.scan_btn.setEnabled(True)
        self.scan_btn.setText("🔍 扫描游戏")
        self._scan_worker = None
        if not found:
            return
        lines = []
        for key, exe in found.items():
            card = self.cards.get(key)
            if card is None:
                continue
            already = bool(getattr(card, "game_found_path", ""))
            card.set_game_found(exe)  # 内部已装态会忽略
            if getattr(card, "game_found_path", "") == exe and not already:
                sig = GAME_SIGNATURES.get(key, {})
                lines.append(f"· 《{sig.get('display') or key}》：{exe}\n  → 可在其卡片上点「安装」装上助手")
        # 首次发现时弹一次汇总（之后常驻卡片提示，不再打扰）
        if lines and not self._scan_prompted:
            self._scan_prompted = True
            QMessageBox.information(
                self, "检测到本机游戏",
                "扫描到以下游戏本体，但对应的助手还没装：\n\n"
                + "\n".join(lines)
                + "\n\n（提示会常驻在对应卡片上，装好后自动消失）"
            )

    def open_settings(self):
        """弹一个紧凑的输入框，让用户填/改/清空 MirrorChyan CDK，写回 config.json。"""
        from PySide6.QtWidgets import QInputDialog, QLineEdit
        cfg_path = os.path.join(LAUNCHER_DIR, "config.json")
        cur = ""
        try:
            with open(cfg_path, "r", encoding="utf-8") as f:
                cur = ((json.load(f).get("mirrorchyan_cdk", "")) or "").strip()
        except Exception:
            pass
        status = "已启用 ✓（当前已配置 MirrorChyan CDK，国内最快）" if cur else "未启用（当前走 cnb.cool/GitHub，国内可能偏慢）"
        text, ok = QInputDialog.getText(
            self, "MirrorChyan CDK 设置",
            f"当前：{status}\n\n"
            "申请 CDK：到 https://mirrorchyan.com 登录后「我的 CDK」处获取\n"
            "留空提交 = 清空（不启用 MirrorChyan，走 cnb.cool/GitHub 回退）\n\n"
            "CDK：",
            QLineEdit.Normal, cur,
        )
        if not ok:
            return
        new_cdk = (text or "").strip()
        # 写回 config.json，保留其他字段
        try:
            with open(cfg_path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
        except Exception as e:
            QMessageBox.warning(self, "设置失败", f"读 config.json 失败：{e}")
            return
        cfg["mirrorchyan_cdk"] = new_cdk
        # 第二项：万载云反代域名（空=用内置 github.top-host.top）
        try:
            cur_wz = (cfg.get("wanzaiyun_proxy", "") or "").strip()
        except Exception:
            cur_wz = ""
        wz_text, ok2 = QInputDialog.getText(
            self, "万载云反代域名",
            f"当前：{cur_wz or '（默认）https://github.top-host.top/'}\n\n"
            "万载云 GitHub 反代域名，免登录免 key、覆盖全部游戏。\n"
            "主域名失效时可改成其它可用节点；留空 = 用内置默认域名。\n\n"
            "反代域名（需以 https:// 结尾，含末尾斜杠）：",
            QLineEdit.Normal, cur_wz,
        )
        if not ok2:
            return
        new_wz = (wz_text or "").strip().rstrip("/") + ("/" if wz_text.strip() else "")
        cfg["wanzaiyun_proxy"] = new_wz
        try:
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
        except Exception as e:
            QMessageBox.warning(self, "设置失败", f"写 config.json 失败：{e}")
            return
        QMessageBox.information(
            self, "已保存",
            ("MirrorChyan CDK 已配置。一键安装/更新将优先走国内最快加速源。" if new_cdk
             else "MirrorChyan CDK 已清空。安装/更新将走万载云反代/cnb.cool/GitHub 回退。")
            + ("\n万载云反代域名已更新。" if new_wz else "\n万载云反代域名已重置为默认。")
        )


def _is_admin():
    """检测当前进程是否以管理员身份运行。"""
    try:
        return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except Exception:
        return False


def _relaunch_as_admin():
    """以管理员身份重启本启动器自身（弹 UAC 一次），原进程退出。"""
    exe = sys.executable  # 当前 pythonw.exe
    script = os.path.abspath(__file__)
    cwd = os.path.dirname(script)
    return runas(exe, [script], cwd)


def _on_app_quit():
    """退出兜底：停心跳 + 回收扫描线程（幂等，与 Launcher.closeEvent 互补）。

    避免 stderr 出现 "QThread: Destroyed while thread is still running"。
    """
    try:
        heartbeat().set_enabled(False)
    except Exception:
        pass
    try:
        proc_scanner().shutdown()
    except Exception:
        pass


# ===== 单实例运行 =====
# 参考图吧工具箱 v1.7.1 的做法（"不再允许多开——重复启动会激活已运行的窗口"）。
# 我们这里多开是**真实隐患**，不是洁癖：
#   · 两个实例各持一套心跳 + 进程扫描线程，进程表要扫两遍；
#   · 两个实例都会拉起自己的 AUTO-MAS 后端（不同随机端口），等于同机跑两个后端；
#   · 后端只允许一条主 WebSocket，两个实例会互相用 4001 把对方踢掉，实时日志来回闪。
# 做法：QLocalServer/QLocalSocket（Qt 自带，零新依赖，比 QSharedMemory 好在
# 第二实例能把参数/页面意图传给第一实例）。
# 名字带用户 sid：同一台机器上不同 Windows 用户各开一个互不干扰。
LAUNCHER_SINGLE_INSTANCE_NAME = "game-launcher-hub-single-instance"


def _single_instance_name():
    """本地套接字名（带用户名，避免多用户共用一台机器时互相顶掉）。"""
    try:
        who = os.environ.get("USERNAME") or os.environ.get("USER") or "default"
    except Exception:
        who = "default"
    safe = "".join(ch for ch in who if ch.isalnum() or ch in "-_") or "default"
    return "%s-%s" % (LAUNCHER_SINGLE_INSTANCE_NAME, safe.lower())


class SingleInstanceGuard(QObject):
    """单实例守卫：用**文件独占锁**判定谁是唯一实例，用本地套接字传"唤醒"请求。

    为什么用文件锁而不是只靠 QLocalServer：
      · QLocalServer 的 listen 在 Windows 上对"崩溃残留名字"敏感，
        且同一进程内测试时 waitFor* 不派发槽，判定容易出微妙的假结果（实测踩过）；
      · 文件锁（msvcrt.locking）由**操作系统**保证互斥，进程崩溃时自动释放，
        判定是确定性的、与事件循环无关。
    套接字只负责"第二个实例告诉第一个：把我叫到前台"，失败也不影响主判定。
    """

    signalled = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._server = None
        self._sockets = []
        self._lock_fh = None

    # ---------- 文件锁 ----------
    def _lock_path(self):
        # 用户定稿：单实例锁必须**全局** —— 装机版 / 源码 / dist 副本的
        # LAUNCHER_DIR 各不相同，按目录加锁会让两份同时跑（实机截图：
        # 新旧两个窗口并排）。锁放用户级固定路径，跨副本互斥；
        # 第二个实例通过全局套接字唤醒第一个，然后自己退出。
        try:
            d = os.path.join(os.path.expanduser("~"), ".workbuddy",
                             "game-launcher-hub")
            os.makedirs(d, exist_ok=True)
        except Exception:
            d = LAUNCHER_DIR
        return os.path.join(d, "launcher.lock")

    def has_lock(self):
        return self._lock_fh is not None

    def _try_lock_file(self):
        """独占锁住 launcher.lock。返回 True=拿到（我是唯一实例）。"""
        path = self._lock_path()
        try:
            fh = open(path, "a+b")
        except Exception:
            return True          # 打不开锁文件就别挡用户，放行
        try:
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        except Exception:
            try:
                fh.close()
            except Exception:
                pass
            return False
        self._lock_fh = fh
        try:
            fh.seek(0)
            fh.truncate()
            fh.write(str(os.getpid()).encode("ascii"))
            fh.flush()
        except Exception:
            pass
        return True

    # ---------- 套接字：只做"叫到前台" ----------
    def start_listener(self):
        """占住本地套接字接收后来者的 activate。失败无所谓（文件锁才是判定）。"""
        from PySide6.QtNetwork import QLocalServer
        name = _single_instance_name()
        try:
            server = QLocalServer(self)
            QLocalServer.removeServer(name)
            if not server.listen(name):
                return False
            server.newConnection.connect(self._on_new_connection)
            self._server = server
            return True
        except Exception:
            return False

    def notify_existing(self, msg="activate"):
        """告诉已在跑的实例"我被点开了"。返回 True=确实送到了。"""
        from PySide6.QtNetwork import QLocalSocket
        sock = QLocalSocket()
        try:
            sock.connectToServer(_single_instance_name())
            if not sock.waitForConnected(400):
                return False
            sock.write((msg + "\n").encode("utf-8"))
            sock.flush()
            sock.waitForBytesWritten(400)
            # 等 ack：服务端收到会回 ok，确保对方真收到了
            sock.waitForReadyRead(400)
            try:
                sock.readAll()
            except Exception:
                pass
            sock.disconnectFromServer()
            return True
        except Exception:
            return False
        finally:
            try:
                sock.abort()
            except Exception:
                pass

    def try_acquire(self, msg="activate"):
        """True=我是第一个实例（已开始监听）；False=已有实例（已发出唤醒请求）。

        msg：发给已有实例的信号。默认 "activate"（把窗口叫到前台）；
        唤醒任务用 "wake"（只叫它查一遍定时，不弹窗）。
        """
        if self._try_lock_file():
            self.start_listener()
            return True
        self.notify_existing(msg)
        return False

    def _on_new_connection(self):
        while self._server is not None and self._server.hasPendingConnections():
            sock = self._server.nextPendingConnection()
            if sock is None:
                break
            self._sockets.append(sock)
            try:
                # 数据往往晚于 accept 到达：必须靠 readyRead，不能只在 accept 时读
                sock.readyRead.connect(lambda s=sock: self._read_from(s))
                sock.disconnected.connect(lambda s=sock: self._cleanup(s))
                self._read_from(sock)
            except Exception:
                pass

    def _read_from(self, sock):
        try:
            raw = bytes(sock.readAll()).decode("utf-8", "replace").strip()
        except Exception:
            raw = ""
        if not raw:
            return          # 还没到：等 readyRead，不在这里断
        try:
            sock.write(b"ok\n")
            sock.flush()
        except Exception:
            pass
        self.signalled.emit(raw)

    def _cleanup(self, sock):
        try:
            if sock in self._sockets:
                self._sockets.remove(sock)
            sock.deleteLater()
        except Exception:
            pass

    def release(self):
        """退出：放掉套接字与文件锁（崩溃时锁由系统自动释放）。"""
        try:
            if self._server is not None:
                self._server.close()
                self._server = None
            from PySide6.QtNetwork import QLocalServer
            QLocalServer.removeServer(_single_instance_name())
        except Exception:
            pass
        try:
            if self._lock_fh is not None:
                import msvcrt
                self._lock_fh.seek(0)
                msvcrt.locking(self._lock_fh.fileno(), msvcrt.LK_UNLCK, 1)
                self._lock_fh.close()
                self._lock_fh = None
        except Exception:
            pass


def main():
    # 默认不在启动时强制提权：否则每次双击都弹一次 UAC，且提权副本偶发起不来
    # 会表现为“双击没反应/打不开”。需要管理员的操作（如强制关闭）改为按需提权。
    # 设置环境变量 LAUNCHER_ELEVATE=1 可恢复“启动即管理员”的旧行为。
    if os.environ.get("LAUNCHER_ELEVATE") and not _is_admin():
        try:
            _relaunch_as_admin()
        except Exception:
            pass
        sys.exit(0)

    def show_error(etype, value, tb):
        msg = "".join(traceback.format_exception(etype, value, tb))
        # 匿名上报；未启用时只写本地 logs/error.log，完全不联网
        try:
            report_error("uncaught",
                         "%s: %s" % (getattr(etype, "__name__", "?"), value), msg)
        except Exception:
            pass
        try:
            QMessageBox.critical(None, "启动器出错", msg)
        except Exception:
            pass
        sys.__excepthook__(etype, value, tb)

    sys.excepthook = show_error

    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    setTheme(Theme.AUTO)

    # --wake：Windows 唤醒任务在定时前拉起的（只叫醒定时检查，不抢窗口）
    is_wake = "--wake" in sys.argv[1:]

    # 单实例：已有窗口在跑就把请求转过去并退出，绝不起第二个心跳/扫描/后端。
    # 环境变量 LAUNCHER_ALLOW_MULTI=1 可临时允许多开（排查问题时用）。
    guard = None
    if not os.environ.get("LAUNCHER_ALLOW_MULTI"):
        guard = SingleInstanceGuard()
        if not guard.try_acquire("wake" if is_wake else "activate"):
            # 第一实例收到后会把窗口置前；这里什么都不用做，静默退出即可
            sys.exit(0)

    win = Launcher()
    if not is_wake:
        win.show()

    # 首次启动：问一次要不要发匿名日志（延迟到窗口出来后再弹，别挡启动）。
    # 问完再 report_ping —— 顺序很重要：没问过之前一条都不发，
    # 否则就是"先收集再征求同意"，那是耍流氓。
    def _after_startup():
        try:
            ask_telemetry_on_first_run(win)
        except Exception:
            pass
        try:
            report_ping()
        except Exception:
            pass

    QTimer.singleShot(1500, _after_startup)

    # 第二实例被点开时：把已有窗口从最小化恢复、置前、抢焦点
    if guard is not None:
        def _on_guard_signal(_msg=""):
            # 唤醒任务（--wake）只叫醒定时检查，不把窗口弹到前台打扰人
            if str(_msg or "").strip() == "wake":
                try:
                    win._evaluate_schedule()
                except Exception:
                    pass
                return
            try:
                # 托盘隐藏态下再双击 exe 也要能唤起（只 raise 不 show 的
                # 旧写法对隐藏窗口无效——实测踩过）
                win.restore_window()
            except Exception:
                pass
        guard.signalled.connect(_on_guard_signal)
        app.aboutToQuit.connect(guard.release)

    # 退出兜底：非经 Launcher.closeEvent 的路径（如 app.quit()）也要回收线程
    app.aboutToQuit.connect(_on_app_quit)
    # MAS 后端同样要兜底回收（不关会留下孤儿 python 进程）
    app.aboutToQuit.connect(win.mas_page.shutdown)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
