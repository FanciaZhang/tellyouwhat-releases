#!/usr/bin/env python3
"""Check, verify or publish exactly one approved Ad Hoc build from a private app checkout."""

import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import zipfile
from pathlib import Path

from admission import verify_live
from artifact import API_APPS, PREFIXES, check_admission, inspect, read
from prepare import REPO, SITE, catalog, render, require
from verify import check_pages, urls, verify_download, wait_pages


def run(*args, cwd=None):
    return subprocess.check_output(args, cwd=cwd, text=True).strip()


def releases():
    # Include drafts so interrupted uploads can resume without a second release.
    rows = run("gh", "api", "--paginate", f"repos/{REPO}/releases?per_page=100", "--jq",
               ".[] | {tag_name,draft,prerelease,id,published_at,body,assets:[.assets[]|"
               "{id,name,size,digest,state,browser_download_url}]}")
    return {r["tag_name"]: r for r in map(json.loads, rows.splitlines())}


def check_asset(package, release):
    require(release and release["tag_name"] == package.tag and release["prerelease"]
            and len(release["assets"]) == 1, "版本不存在或不是单包 Ad Hoc 预发布")
    asset, = release["assets"]
    require(asset["name"] == package.filename and asset["state"] == "uploaded"
            and (release["draft"] or asset["browser_download_url"] == urls(package)[1])
            and asset["size"] == package.size
            and asset["digest"] == "sha256:" + package.sha, "同标签附件与已验签的包不一致，未覆盖")


def pending_notes(package):
    return f"SHA-256 `{package.sha}`"


def stage(package, ipa, release):
    link, _ = urls(package)
    if release is None:
        require(not run("git", "ls-remote", "--tags", f"https://github.com/{REPO}.git",
                        "refs/tags/" + package.tag), "已保留的历史标签不能复用")
        notes = pending_notes(package)
        run("gh", "release", "create", package.tag, "--repo", REPO, "--draft", "--prerelease",
            "--title", f"{package.title}开发版 {package.version}（{package.build}）", "--notes", notes)
        release = releases()[package.tag]
    if release["draft"]:
        require(release["prerelease"] and (release["body"].strip() == pending_notes(package)
                or (link in release["body"] and package.sha in release["body"])),
                "草稿与待发布版本不符")
    if release["draft"] and not release["assets"]:
        run("gh", "release", "upload", package.tag, ipa, "--repo", REPO)
        release = releases()[package.tag]
    check_asset(package, release)
    return release


def clone(work, name):
    repo = work / name
    run("git", "clone", "--quiet", "--depth=1", "--branch", "main", f"https://github.com/{REPO}.git", repo)
    return repo


def push_pages(repo, tag, paths):
    # Never push the private app checkout or an operator's pending commits.
    run("git", "add", "-A", "--", *paths, cwd=repo)
    if run("git", "diff", "--cached", "--name-only", cwd=repo):
        run("git", "-c", "user.name=FanciaZhang", "-c", "user.email=FanciaZhang@users.noreply.github.com",
            "commit", "-qm", f"更新 {tag} 安装页", "--", *paths, cwd=repo)
        run("git", "-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential",
            "push", "origin", "HEAD:main", cwd=repo)
    return run("git", "rev-parse", "HEAD", cwd=repo)


def publish_pages(package, icon, work, release):
    # A previously published asset can resume here after a Pages or network failure.
    repo = clone(work, "site")
    render(repo, package, icon, urls(package)[1])
    paths = ["index.html", package.tag + "/index.html", package.tag + "/manifest.xml"]
    if (repo / package.tag / "icon.png").is_file():
        paths.append(package.tag + "/icon.png")
    push_pages(repo, package.tag, paths)
    wait_pages(package)
    if (release["body"] or "").strip() == pending_notes(package):
        link, _ = urls(package)
        notes = f"在已登记设备上用 Safari 打开 [安装{package.title}]({link})。\n\n{pending_notes(package)}"
        run("gh", "release", "edit", package.tag, "--repo", REPO, "--notes", notes)


def expired(package, records):
    pattern = re.compile(package.app + r"-[0-9]+(?:\.[0-9]+){0,2}-[0-9]+(?:\.[0-9]+){0,2}")
    owned = [r for tag, r in records.items() if pattern.fullmatch(tag) and r["prerelease"] and not r["draft"]
             and len(r["assets"]) == 1 and r["assets"][0]["name"] == package.filename
             and r["assets"][0]["state"] == "uploaded"
             and re.fullmatch("sha256:[a-f0-9]{64}", r["assets"][0]["digest"] or "")
             and f"{SITE}/{tag}/" in (r["body"] or "") and r["assets"][0]["digest"][7:] in r["body"]
             and r["assets"][0]["browser_download_url"] ==
             f"https://github.com/{REPO}/releases/download/{tag}/{package.filename}"]
    owned.sort(key=lambda item: (item["published_at"], item["id"]), reverse=True)
    return [r for r in owned[3:] if r["tag_name"] != package.tag]


def prune(package, work):
    # Retain immutable tags. Remove only matching public attachments and generated pages.
    old = expired(package, releases())
    if not old:
        return
    repo = clone(work, "retention")
    paths = ["index.html"]
    for release in old:
        tag = release["tag_name"]
        folder = repo / tag
        require(not folder.is_symlink(), "拒绝清理符号链接")
        if folder.exists():
            for name in ("index.html", "manifest.xml", "icon.png"):
                path = folder / name
                if path.is_file():
                    path.unlink()
                    paths.append(str(path.relative_to(repo)))
    catalog(repo)
    push_pages(repo, package.tag, paths)
    for release in old:
        require(releases().get(release["tag_name"]) == release, "历史附件已改变，停止清理")
        run("gh", "api", "--method", "DELETE", f"repos/{REPO}/releases/{release['id']}")


def deliver(package, ipa, icon, work, args):
    release = releases().get(package.tag)
    if args.publish:
        release = stage(package, ipa, release)
    if args.publish or args.admission:
        live = verify_live(package, args.admission)
        if live:
            args.private_context["liveAdmission"] = live
    if args.publish and release["draft"]:
        run("gh", "release", "edit", package.tag, "--repo", REPO, "--draft=false",
            "--prerelease", "--notes", pending_notes(package))
        release = releases()[package.tag]
    check_asset(package, release)
    require(not release["draft"], "Release 尚未公开")
    verify_download(package, ipa, args.full)
    if args.publish:
        publish_pages(package, icon, work, release)
    else:
        check_pages(package)
    link, asset = urls(package)
    receipt = dict(tag=package.tag, app=package.app, version=package.version, build=package.build,
                   source=args.source, tree=args.tree, sha256=package.sha, bytes=package.size,
                   installationURL=link, downloadURL=asset, releaseID=release["id"],
                   assetID=release["assets"][0]["id"], verified=True, fullDownload=args.full,
                   deviceInstallationVerified=False, checkedAt=datetime.datetime.now(datetime.UTC).isoformat())
    receipt.update(args.private_context)
    target = args.evidence.parent / f"{package.tag}-github-{receipt['checkedAt'].replace(':','')}.json"
    with target.open("x") as output:
        json.dump(receipt, output, indent=2)
    print(link, flush=True)
    print("私有交付记录", target, flush=True)
    if args.publish:
        try:
            prune(package, work)
        except (OSError, subprocess.CalledProcessError, SystemExit, ValueError, KeyError):
            sys.exit("分发已完成，历史版本清理未完成。可用原参数重试，不会重新上传。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", choices=tuple(PREFIXES))
    parser.add_argument("--team", required=True)
    parser.add_argument("--ipa", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True, help="私有 delivery-manifest.json、checks.json 或相册交付验证.json")
    parser.add_argument("--source", required=True, help="已批准的 App 源码完整提交号")
    parser.add_argument("--admission", type=Path, help="健康或手记的测试网关构建号放行回执")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--verify", action="store_true", help="只读核对已公开的同一版本")
    modes.add_argument("--publish", action="store_true", help="获准后公开发布，按 App 保留最近三个版本")
    parser.add_argument("--full", action="store_true", help="额外匿名下载整包核对摘要")
    args = parser.parse_args()
    require(re.fullmatch("[a-f0-9]{40}", args.source), "请提供完整的 App 提交号")
    require(not args.publish or not os.getenv("GITHUB_ACTIONS"), "请从受信任的本地交付环境发布")
    require(run("git", "cat-file", "-t", args.source) == "commit", "源码必须是提交")
    args.tree = run("git", "rev-parse", "--verify", args.source + "^{tree}")
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="adhoc-release-") as tmp:
        work = Path(tmp)
        # Verify the private snapshot that will actually be uploaded.
        require(args.ipa.suffix == ".ipa" and 0 < args.ipa.stat().st_size < 2 * 1024**3, "IPA 大小或类型错误")
        ipa = work / (args.app.capitalize() + ".ipa")
        shutil.copyfile(args.ipa, ipa)
        package, icon = inspect(args.app, ipa, args.evidence, args.source, args.tree, work, args.team)
        args.private_context = {}
        if args.admission or args.publish:
            check_admission(package, args.admission)
        if not args.publish and not args.verify:
            print("本地检查通过", package.tag, package.sha)
            if package.app in API_APPS and not args.admission:
                print("尚未核对测试网关放行回执")
            return
        if args.admission:
            args.private_context["testSource"] = read(args.admission)["test_source"]
        if args.app in ("health", "birthday"):
            preview = read(args.evidence)
            args.private_context.update(previewRun=preview["runID"], previewAttempt=preview["runAttempt"],
                                        ciRun=preview["ci"]["runID"], ciAttempt=preview["ci"]["runAttempt"])
        deliver(package, ipa, icon, work, args)


if __name__ == "__main__":
    try:
        main()
    except urllib.error.HTTPError as exc:
        sys.exit(f"匿名访问失败，HTTP {exc.code}。请核对公开版本或稍后重试。")
    except (OSError, KeyError, ValueError, TypeError, subprocess.CalledProcessError, zipfile.BadZipFile) as exc:
        sys.exit(f"交付中止，请检查私有记录、签名和远端状态（{type(exc).__name__}）")
