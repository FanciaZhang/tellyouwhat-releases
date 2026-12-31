"""Render static installation pages, keeping private delivery records out of Git."""

import plistlib
import re
import subprocess
from html import escape
from pathlib import Path
from urllib.parse import quote

REPO = "FanciaZhang/tellyouwhat-releases"
SITE = "https://fanciazhang.github.io/tellyouwhat-releases"
APPS = {
    "cn.tellyouwhat.journalapp.dev": ("journal", "告你手记"),
    "cn.tellyouwhat.healthapp.dev": ("health", "告你健康"),
    "cn.tellyouwhat.birthday.dev": ("birthday", "告你生日"),
    "cn.tellyouwhat.albums.dev": ("albums", "告你相册"),
}


def require(condition, message):
    if not condition:
        raise SystemExit(message)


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


def catalog(root):
    rows = []
    for path in root.glob("*/manifest.xml"):
        item, = plistlib.loads(path.read_bytes())["items"]
        meta = item["metadata"]
        key, name = APPS[meta["bundle-identifier"]]
        tag = path.parent.name
        require(re.fullmatch(key + r"-[0-9.]+-[0-9.]+", tag), "安装目录名无效")
        version = tag.split("-")[1]
        build = meta["bundle-version"]
        icon = f'<img src="{tag}/icon.png" width="48" height="48" alt="">' if (path.parent / "icon.png").exists() else ""
        label = f"{version}（{escape(build)}）"
        rows.append((key, (tuple(map(int, version.split("."))), tuple(map(int, build.split(".")))),
                     f'<a class="app" href="{tag}/">{icon}<span>{name}<small>{label}</small></span></a>'))
    rows.sort(key=lambda row: row[1], reverse=True)
    rows.sort(key=lambda row: row[0])
    links = "\n".join(row[2] for row in rows)
    (root / "index.html").write_text(page("告你系列开发版", f'<h1>告你系列开发版</h1>\n<p>请在已登记设备上用 Safari 打开</p>\n{links}'))


def render(root, package, icon, download):
    folder = root / package.tag
    require(not folder.is_symlink() and not (root / "index.html").is_symlink(), "安装目录无效")
    folder.mkdir(exist_ok=True)
    require(not any(entry.is_symlink() for entry in folder.iterdir()), "拒绝写入符号链接")
    name = package.title
    version, build = package.version, package.build
    title = f"{name}开发版 {version}（{build}）"
    target = folder / "manifest.xml"
    manifest = plistlib.dumps({"items": [{
        "assets": [{"kind": "software-package", "url": download}],
        "metadata": {"bundle-identifier": package.bundle, "bundle-version": build,
                     "kind": "software", "title": name + "开发版"},
    }]})
    require(not target.exists() or target.read_bytes() == manifest, "拒绝覆盖不同的安装清单")
    target.write_bytes(manifest)
    image = ""
    dest = folder / "icon.png"
    if icon and not dest.exists():
        try:
            data = icon.read_bytes()
            if data[12:16] == b"CgBI":
                subprocess.run(["xcrun", "pngcrush", "-q", "-revert-iphone-optimizations", icon, dest], check=True)
            else:
                dest.write_bytes(data)
            if not dest.read_bytes().startswith(b"\x89PNG"):
                dest.unlink()
        except (OSError, subprocess.CalledProcessError):
            dest.unlink(missing_ok=True)
    if dest.exists():
        image = '<img src="icon.png" width="96" height="96" alt="">'
    url = f"{SITE}/{package.tag}/{target.name}"
    install = "itms-services://?action=download-manifest&amp;url=" + quote(url, safe="")
    size = package.size / 1_000_000
    (folder / "index.html").write_text(page(title, f"""{image}
<h1>{name}开发版</h1>
<p>{version}（{build}） · {size:.0f} MB</p>
<a class="install" href="{install}">安装{name}</a>
<small>仅限已登记的设备，请使用 Safari 打开。</small>""", "../"))
    catalog(root)
