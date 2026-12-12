#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""发版上传：把一个版本目录下的全部资产传到 GitHub Release。

对齐 ok-manager 的发布方式，每个版本 6 个资产：

    game-launcher-hub-v<ver>-files.json   文件清单 + sha256（下版做 diff 用）
    game-launcher-hub-v<ver>-update.7z    增量包（应用内更新用，通常几 MB）
    game-launcher-hub-v<ver>-full.7z      整包（兜底/便携）
    game-launcher-hub-v<ver>-full.zip     整包 zip
    SHA256SUMS.txt                        校验

前置：先用 build_release.py 产出 release/v<ver>/

用法:
    set GITHUB_TOKEN=ghp_xxx
    python upload_release.py                 # 发 release/v<APP_VERSION>
    python upload_release.py --dir release/v1.6.0
    python upload_release.py --dry-run       # 只打印将上传什么
依赖: 仅标准库 urllib。
"""

import argparse
import json
import os
import re
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
OWNER, REPO = "Gyl1219", "game-launcher-hub"
TOKEN_ENVS = ("[secret]", "GH_TOKEN", "GITHUB_TOKEN")


def token():
    for name in TOKEN_ENVS:
        v = os.environ.get(name)
        if v and v.strip():
            return v.strip()
    return ""


def app_version():
    with open(os.path.join(HERE, "launcher.py"), encoding="utf-8") as f:
        m = re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', f.read(), re.M)
    if not m:
        raise SystemExit("没能从 launcher.py 读到 APP_VERSION")
    return m.group(1)


def body(version):
    p = os.path.join(HERE, "RELEASE_NOTES.md")
    if os.path.isfile(p):
        with open(p, encoding="utf-8") as f:
            return f.read()
    return "# game-launcher-hub v%s\n" % version


def req(method, url, data=None, headers=None, timeout=900):
    r = urllib.request.Request(url, data=data, method=method)
    r.add_header("Authorization", "Bearer " + token())
    r.add_header("Accept", "application/vnd.github+json")
    r.add_header("User-Agent", "OKLauncher-Release")
    r.add_header("X-GitHub-Api-Version", "2022-11-28")
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    return urllib.request.urlopen(r, timeout=timeout)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", help="资产目录（默认 release/v<APP_VERSION>）")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    version = app_version()
    tag = "v" + version
    src = args.dir or os.path.join(HERE, "release", tag)
    if not os.path.isdir(src):
        raise SystemExit("找不到资产目录：%s\n请先运行 build_release.py" % src)

    files = sorted(
        n for n in os.listdir(src)
        if os.path.isfile(os.path.join(src, n))
    )
    if not files:
        raise SystemExit("资产目录是空的：%s" % src)

    print("发布 %s（%d 个资产）" % (tag, len(files)))
    for n in files:
        print("  %-50s %8.2f MB" % (n, os.path.getsize(os.path.join(src, n)) / 1048576.0))
    if args.dry_run:
        print("(dry-run：不实际上传)")
        return 0

    if not token():
        raise SystemExit("缺少 GitHub 令牌（环境变量 %s）" % "/".join(TOKEN_ENVS))

    payload = json.dumps({
        "tag_name": tag,
        "name": "v%s" % version,
        "body": body(version),
        "draft": False,
        "prerelease": False,
        "generate_release_notes": False,
    }).encode("utf-8")
    with req("POST", "https://api.github.com/repos/%s/%s/releases" % (OWNER, REPO),
             data=payload, headers={"Content-Type": "application/json"}) as r:
        rel = json.load(r)
    print("Release 已创建:", rel["html_url"])
    rel_id = rel["id"]

    failed = []
    for name in files:
        path = os.path.join(src, name)
        size = os.path.getsize(path)
        try:
            with open(path, "rb") as f:
                with req("POST",
                         "https://uploads.github.com/repos/%s/%s/releases/%d/assets?name=%s"
                         % (OWNER, REPO, rel_id, name),
                         data=f,
                         headers={"Content-Type": "application/octet-stream",
                                  "Content-Length": str(size)}) as r2:
                    info = json.load(r2)
            print("  上传完成 %-46s state=%s size=%s" % (
                name, info.get("state"), info.get("size")))
        except Exception as e:
            failed.append(name)
            print("  上传失败 %-46s %s" % (name, e))

    print("\n发布地址:", rel["html_url"])
    if failed:
        print("失败资产:", ", ".join(failed))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())