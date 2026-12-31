#!/usr/bin/env python3
"""Stage a verified Ad Hoc release and generate its static installation page on macOS."""

import argparse
import hashlib
import json
import plistlib
import re
import subprocess
import tempfile
import zipfile
from html import escape
from pathlib import Path
from urllib.parse import quote

REPO = "FanciaZhang/tellyouwhat-releases"
SITE = "https://fanciazhang.github.io/tellyouwhat-releases"
ROOT = Path(__file__).resolve().parent
APPS = {
    "cn.tellyouwhat.journalapp.dev": ("journal", "告你手记"),
    "cn.tellyouwhat.healthapp.dev": ("health", "告你健康"),
    "cn.tellyouwhat.birthday.dev": ("birthday", "告你生日"),
    "cn.tellyouwhat.albums.dev": ("albums", "告你相册"),
}


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def gh(*args):
    return subprocess.check_output(["gh", "release", *args, "--repo", REPO], text=True)


def page(title, content, prefix=""):
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex">
<meta name="referrer" content="no-referrer">
<title>{escape(title)}</title>
<link rel="stylesheet" href="{prefix}style.css">
</head>
<body><main>
{content}
</main></body>
</html>
"""


def catalog():
    rows = []
    for path in ROOT.glob("*/manifest.xml"):
        item, = plistlib.loads(path.read_bytes())["items"]
        meta = item["metadata"]
        key, name = APPS[meta["bundle-identifier"]]
        tag = path.parent.name
        require(re.fullmatch(key + r"-[0-9.]+-[0-9.]+", tag), "安装目录名无效")
        version = tag.split("-")[1]
        build = meta["bundle-version"]
        icon = f'<img src="{tag}/icon.png" width="48" height="48" alt="">' if (path.parent / "icon.png").exists() else ""
        label = f"{version}（{escape(build)}）"
        rows.append((key, tuple(map(int, build.split("."))),
                     f'<a class="app" href="{tag}/">{icon}<span>{name}<small>{label}</small></span></a>'))
    rows.sort(key=lambda row: row[1], reverse=True)
    rows.sort(key=lambda row: row[0])
    links = "\n".join(row[2] for row in rows)
    (ROOT / "index.html").write_text(page("告你系列开发版", f'<h1>告你系列开发版</h1>\n<p>请在已登记设备上用 Safari 打开</p>\n{links}'))


def prepare(ipa, expected):
    require(re.fullmatch(r"[A-Za-z0-9._-]+\.ipa", ipa.name), "请使用简单的英文 IPA 文件名")
    with ipa.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    require(digest == expected, "安装包与已核验的 SHA-256 不一致")
    with zipfile.ZipFile(ipa) as z:
        info_path, = [p for p in z.namelist() if re.fullmatch(r"Payload/[^/]+\.app/Info.plist", p)]
        info = plistlib.loads(z.read(info_path))
        root = info_path.removesuffix("Info.plist")
        bundle = info["CFBundleIdentifier"]
        require(bundle in APPS, "仅支持告你系列开发版")
        key, name = APPS[bundle]
        version, build = info["CFBundleShortVersionString"], info["CFBundleVersion"]
        require(all(re.fullmatch(r"[0-9]+(?:\.[0-9]+){0,2}", v) for v in [version, build]), "版本或构建号无效")
        profile = plistlib.loads(subprocess.check_output(
            ["security", "cms", "-D"], input=z.read(root + "embedded.mobileprovision")))
        entitlements = profile["Entitlements"]
        require(profile.get("ProvisionedDevices") and entitlements.get("get-task-allow") is False
                and entitlements["application-identifier"].endswith("." + bundle), "需要已核验的 Ad Hoc 包")
        icons = info.get("CFBundleIcons", {}).get("CFBundlePrimaryIcon", {}).get("CFBundleIconFiles", [])
        icon_path = next((root + i + "@2x.png" for i in reversed(icons) if root + i + "@2x.png" in z.namelist()), None)
        icon = z.read(icon_path) if icon_path else None

    tag = f"{key}-{version}-{build}"
    folder = ROOT / tag
    title = f"{name}开发版 {version}（{build}）"
    link = f"{SITE}/{tag}/"
    download = f"https://github.com/{REPO}/releases/download/{tag}/{ipa.name}"
    notes = f"在已登记设备上用 Safari 打开 [安装{name}]({link})。\n\nSHA-256 `{digest}`"
    releases = json.loads(gh("list", "--limit", "100", "--json", "tagName"))
    if tag not in {r["tagName"] for r in releases}:
        require(not folder.exists(), "已存在同版本的安装页，请核对 Release")
        gh("create", tag, "--draft", "--prerelease", "--title", title, "--notes", notes, str(ipa))
    release = json.loads(gh("view", tag, "--json", "assets,isDraft"))
    asset, = release["assets"]
    require(asset["name"] == ipa.name and asset["state"] == "uploaded" and
            asset["size"] == ipa.stat().st_size and asset["digest"] == "sha256:" + digest,
            "GitHub 附件尚未就绪或与原包不一致")
    manifest = plistlib.dumps({"items": [{
        "assets": [{"kind": "software-package", "url": download}],
        "metadata": {"bundle-identifier": bundle, "bundle-version": build,
                     "kind": "software", "title": name + "开发版"},
    }]})
    folder.mkdir(exist_ok=True)
    target = folder / "manifest.xml"
    require(not target.exists() or target.read_bytes() == manifest, "拒绝覆盖不同的安装清单")
    target.write_bytes(manifest)
    image = ""
    if icon:
        if icon[12:16] == b"CgBI":
            with tempfile.TemporaryDirectory(prefix="adhoc-icon-") as tmp:
                source, dest = Path(tmp) / "original.png", Path(tmp) / "web.png"
                source.write_bytes(icon)
                subprocess.run(["xcrun", "pngcrush", "-q", "-revert-iphone-optimizations", source, dest], check=True)
                icon = dest.read_bytes()
        require(icon.startswith(b"\x89PNG"), "图标格式无效")
        (folder / "icon.png").write_bytes(icon)
        image = '<img src="icon.png" width="96" height="96" alt="">'
    install = "itms-services://?action=download-manifest&amp;url=" + quote(link + target.name, safe="")
    size = ipa.stat().st_size / 1_000_000
    (folder / "index.html").write_text(page(title, f"""{image}
<h1>{name}开发版</h1>
<p>{version}（{build}） · {size:.0f} MB</p>
<a class="install" href="{install}">安装{name}</a>
<small>仅限已登记的设备，请使用 Safari 打开。</small>""", "../"))
    catalog()
    print(tag, link, digest, sep="\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ipa", type=Path)
    parser.add_argument("sha256", help="已完成私有交付检查的 IPA 摘要")
    args = parser.parse_args()
    prepare(args.ipa, args.sha256)
