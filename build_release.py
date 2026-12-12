# -*- coding: utf-8 -*-
"""发版脚本：onedir 打包 → 生成 files.json → 增量 update.7z → 整包 → 校验和。

对齐 ok-manager 的发布方式（每个版本 5 个资产）：

    game-launcher-hub-v<ver>-files.json   文件清单 + sha256（下个版本拿它做 diff）
    game-launcher-hub-v<ver>-update.7z    只含相对上个版本变了的文件（应用内更新用）
    game-launcher-hub-v<ver>-full.7z      整包（兜底/便携）
    game-launcher-hub-v<ver>-full.zip     整包 zip
    SHA256SUMS.txt                        校验

用法：
    python build_release.py                     # 只打包，不出增量包
    python build_release.py --base <files.json> # 指定上个版本的 files.json，产出增量包
    python build_release.py --skip-build        # 复用已有 dist 目录，只重打包

注意：本脚本**不**上传、不建 release。上传仍用 upload_release.py（后续会改成多资产）。
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
DIST = os.path.join(HERE, "dist", "game-launcher-hub")
OUT = os.path.join(HERE, "release")
SPEC = os.path.join(HERE, "game-launcher-hub-onedir.spec")
APP = "game-launcher-hub"

#: 打包时不进包的运行期产物（用户数据不该随包发）
EXCLUDE_DIRS = {".cache", "logs", "repos", "config.json", "release", "dist_new"}


def app_version():
    with open(os.path.join(HERE, "launcher.py"), encoding="utf-8") as f:
        m = re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', f.read(), re.M)
    if not m:
        raise SystemExit("没能从 launcher.py 读到 APP_VERSION")
    return m.group(1)


def find_7z():
    """找能建包的 7z（7z.exe / 7za.exe；不要 7zr.exe，它只能解压）。"""
    cands = []
    portable = os.path.join(HERE, ".cache", "7zportable")
    for sub in ("x64", ""):
        for name in ("7z.exe", "7za.exe"):
            cands.append(os.path.join(portable, sub, name))
    for root in (os.environ.get("ProgramFiles", ""),
                 os.environ.get("ProgramFiles(x86)", "")):
        if root:
            cands.append(os.path.join(root, "7-Zip", "7z.exe"))
    for p in cands:
        try:
            if p and os.path.isfile(p) and os.path.getsize(p) > 100 * 1024:
                return p
        except OSError:
            pass
    p = shutil.which("7z") or shutil.which("7za")
    if p:
        return p
    raise SystemExit("找不到 7z.exe / 7za.exe（可在 .cache/7zportable/x64/ 放一份）")


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def build(version):
    """跑 PyInstaller 出 onedir 目录。"""
    pyi = [sys.executable, "-m", "PyInstaller"]
    print("[1/4] PyInstaller onedir 打包…")
    subprocess.run(pyi + [SPEC, "--noconfirm", "-y"],
                   cwd=HERE, check=True)
    if not os.path.isdir(DIST):
        raise SystemExit("打包失败：找不到 %s" % DIST)
    print("      -> %s" % DIST)


def collect_files(root):
    """目录 → [{path,size,sha256}]（路径用 / 分隔，便于跨版本 diff）。"""
    items = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in EXCLUDE_DIRS]
        for name in filenames:
            if name in EXCLUDE_DIRS:
                continue
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root).replace("\\", "/")
            items.append({
                "path": rel,
                "size": os.path.getsize(full),
                "sha256": sha256_of(full),
            })
    items.sort(key=lambda x: x["path"])
    return items


def write_manifest(root, version, path):
    files = collect_files(root)
    manifest = {"version": version, "files": files}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
    total = sum(x["size"] for x in files)
    print("      files.json: %d 个文件, %.1f MB" % (len(files), total / 1048576.0))
    return files


def make_7z(seven, archive, source_dir):
    """把 source_dir 下所有内容打进 archive（保持相对路径）。"""
    if os.path.exists(archive):
        os.remove(archive)
    cmd = [seven, "a", "-t7z", "-m0=lzma2", "-mx=9", "-ms=on", "-mmt=on",
           "-bso0", "-bsp0", archive, "*"]
    subprocess.run(cmd, cwd=source_dir, check=True)


def make_zip(archive, source_dir):
    if os.path.exists(archive):
        os.remove(archive)
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for dirpath, _dirs, filenames in os.walk(source_dir):
            for name in filenames:
                full = os.path.join(dirpath, name)
                rel = os.path.relpath(full, source_dir)
                z.write(full, rel)


def build_delta(root, files, base_manifest_path, version, out_dir, seven):
    """相对 base 清单，把变了的文件拷贝出来打成 update.7z。"""
    if not base_manifest_path:
        print("[3/4] 未指定 --base，跳过增量包（首次发版正常如此）")
        return None
    with open(base_manifest_path, encoding="utf-8") as f:
        base = json.load(f)
    base_map = {x["path"]: x["sha256"] for x in base.get("files", [])}

    changed = [x for x in files if base_map.get(x["path"]) != x["sha256"]]
    removed = [p for p in base_map if p not in {x["path"] for x in files}]

    if not changed and not removed:
        print("[3/4] 与 base 完全一致，无需增量包")
        return None

    delta_dir = os.path.join(out_dir, "_delta")
    if os.path.isdir(delta_dir):
        shutil.rmtree(delta_dir)
    os.makedirs(delta_dir, exist_ok=True)
    for item in changed:
        dst = os.path.join(delta_dir, item["path"].replace("/", os.sep))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(os.path.join(root, item["path"].replace("/", os.sep)), dst)

    # 清单也带上：安装时用它删除「新版本已移除」的文件
    manifest_name = "%s-v%s-files.json" % (APP, version)
    shutil.copy2(os.path.join(out_dir, manifest_name),
                 os.path.join(delta_dir, "app-files.json"))

    archive = os.path.join(out_dir, "%s-v%s-update.7z" % (APP, version))
    make_7z(seven, archive, delta_dir)
    shutil.rmtree(delta_dir, ignore_errors=True)

    changed_mb = sum(x["size"] for x in changed) / 1048576.0
    print("[3/4] 增量包: %s（%d/%d 个文件变化，%.2f MB）%s" % (
        os.path.basename(archive), len(changed), len(files), changed_mb,
        ("，%d 个文件被移除" % len(removed)) if removed else ""))
    return archive


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", help="上个版本的 files.json（用于生成增量包）")
    ap.add_argument("--skip-build", action="store_true", help="复用现有 dist，不重新打包")
    ap.add_argument("--version", help="覆盖版本号（默认读 launcher.py 的 APP_VERSION）")
    args = ap.parse_args()

    version = (args.version or app_version()).lstrip("vV")
    tag = "v" + version
    if not re.match(r"^\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?$", version):
        raise SystemExit("版本号不合法：%s" % version)

    out_dir = os.path.join(OUT, tag)
    os.makedirs(out_dir, exist_ok=True)
    print("打包 %s → %s" % (tag, out_dir))

    if not args.skip_build:
        build(version)

    seven = find_7z()
    print("[2/4] 生成 files.json…")
    manifest_path = os.path.join(out_dir, "%s-%s-files.json" % (APP, tag))
    files = write_manifest(DIST, version, manifest_path)

    build_delta(DIST, files, args.base, version, out_dir, seven)

    print("[4/4] 整包 full.7z / full.zip + SHA256SUMS…")
    full7z = os.path.join(out_dir, "%s-%s-full.7z" % (APP, tag))
    make_7z(seven, full7z, DIST)
    fullzip = os.path.join(out_dir, "%s-%s-full.zip" % (APP, tag))
    make_zip(fullzip, DIST)

    sums = []
    for name in sorted(os.listdir(out_dir)):
        p = os.path.join(out_dir, name)
        if os.path.isfile(p) and name != "SHA256SUMS.txt":
            sums.append("%s  %s" % (sha256_of(p), name))
    with open(os.path.join(out_dir, "SHA256SUMS.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(sums) + "\n")

    print("\n产物：")
    for name in sorted(os.listdir(out_dir)):
        p = os.path.join(out_dir, name)
        if os.path.isfile(p):
            print("  %-46s %8.2f MB" % (name, os.path.getsize(p) / 1048576.0))


if __name__ == "__main__":
    sys.exit(main())