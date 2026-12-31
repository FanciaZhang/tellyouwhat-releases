"""Archive a clean local Journal or Albums commit. Never publish, install or edit signing settings."""

import argparse
import datetime
import hashlib
import json
import mmap
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile

from artifact import PREFIXES, Package, inspect_package
from prepare import require

MAINTENANCE = Path.home() / "Library/Application Support/XcodeMaintenance"
CLEANUP = MAINTENANCE / "xcode-cleanup.zsh"
PROJECTS = {
    "journal": ("apps/ios/JournalApp.xcodeproj", [
        "JournalAppTests/JournalEnvironmentTests/testPackagedIdentityMatchesRuntimeStorage",
        "JournalAppTests/JournalAppTests/testDebugBackendUsesTestDomainWithoutLaunchEnvironment",
    ]),
    "albums": ("Albums.xcodeproj", [
        "AlbumsTests/AlbumStandaloneConfigurationTests/testNormalStartupHasNoCloudProvider",
    ]),
}


def output(*args):
    return subprocess.check_output(args, text=True, stderr=subprocess.PIPE).strip()


def source_tree(source):
    require(re.fullmatch("[0-9a-f]{40}", source) and output("git", "rev-parse", "HEAD") == source,
            "请在获准提交的工作树运行，并提供完整的 HEAD 提交号")
    require(not output("git", "status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none"),
            "归档前请先处理未提交的文件或子模块变动")
    return output("git", "rev-parse", "HEAD^{tree}")


def local_album_profile(team, bundle):
    """Select a locally installed manual Ad Hoc profile for the standalone app."""
    identities = output("security", "find-identity", "-v", "-p", "codesigning")
    certificates = {digest.lower() for digest in re.findall(
        r'\b([0-9A-Fa-f]{40})\s+"(?:Apple Distribution|iPhone Distribution):', identities)}
    if not certificates:
        return None
    now = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
    candidates = []
    for folder in ("Developer/Xcode/UserData", "MobileDevice"):
        directory = Path.home() / "Library" / folder / "Provisioning Profiles"
        for path in directory.glob("*.mobileprovision"):
            try:
                profile = plistlib.loads(subprocess.check_output(
                    ["security", "cms", "-D", "-i", path], stderr=subprocess.DEVNULL))
                ent = profile["Entitlements"]
                if (profile.get("IsXcodeManaged") or profile.get("ProvisionsAllDevices")
                        or "iOS" not in profile["Platform"] or not profile.get("ProvisionedDevices")
                        or profile["TeamIdentifier"] != [team]
                        or ent["application-identifier"] != team + "." + bundle
                        or ent.get("get-task-allow") is not False
                        or not profile["CreationDate"] <= now < profile["ExpirationDate"]):
                    continue
                # The system keychain identifies signing identities by the certificate fingerprint.
                if any(hashlib.sha1(cert).hexdigest() in certificates for cert in profile["DeveloperCertificates"]):
                    candidates.append((profile["CreationDate"], profile["UUID"]))
            except (OSError, subprocess.CalledProcessError, plistlib.InvalidFileException, KeyError, TypeError, ValueError):
                continue
    return max(candidates)[1] if candidates else None


def options(app, team, *, allow_provisioning_updates=False):
    values = dict(method="release-testing", destination="export", teamID=team,
                  signingStyle="automatic", manageAppVersionAndBuildNumber=False)
    if app == "journal":
        values["iCloudContainerEnvironment"] = "Production"
    elif app == "albums" and not allow_provisioning_updates:
        bundle = PREFIXES[app]
        profile = local_album_profile(team, bundle)
        if profile:
            values.update(signingStyle="manual", signingCertificate="Apple Distribution",
                          provisioningProfiles={bundle: profile}, thinning="<none>")
    return values


def xcode(work, name, *args):
    queue = shutil.which("xcqueue") or MAINTENANCE / "xcqueue"
    path = work / (name + ".log")
    print(f"正在执行 {name}，日志 {path}", flush=True)
    with path.open("wb") as log:
        status = subprocess.run([queue, "xcodebuild", *args], stdout=log, stderr=subprocess.STDOUT)
    if status.returncode and name == "export" and b"No profiles for" in path.read_bytes():
        raise SystemExit(f"找不到匹配的描述文件。请配置 Ad Hoc 签名，或获准后使用 --allow-provisioning-updates。详见 {path}")
    require(status.returncode == 0, f"{name} 失败，详见 {path}")


def verify_environment(package, main):
    info = plistlib.loads((main / "Info.plist").read_bytes())
    require("开发" in info["CFBundleDisplayName"], "开发版名称不符")
    tasks = info.get("BGTaskSchedulerPermittedIdentifiers", [])
    require(tasks and all(t.startswith(package.bundle + ".") for t in tasks), "后台任务标识未隔离")
    for target in [main, *main.rglob("*.appex")]:
        signed = plistlib.loads(subprocess.check_output(
            ["codesign", "-d", "--entitlements", ":-", target], stderr=subprocess.PIPE))
        cloud = signed.get("com.apple.developer.icloud-container-identifiers")
        groups = signed.get("com.apple.security.application-groups")
        if package.app == "albums":
            require(not cloud and not groups and not signed.get("aps-environment")
                    and not any(k in info for k in ("AlbumAPIOrigin", "AlbumEnvironment", "AlbumStorageHosts",
                                                    "AlbumShareSiteOrigin", "AlbumNotificationsEnabled", "AlbumPushEnvironment")),
                    "相册需要独立单机版配置")
            continue
        require(groups == ["group." + package.bundle], "手记共享组未隔离")
        if target != main:
            require(not cloud, "手记扩展不应访问云容器")
            continue
        require(cloud == ["iCloud." + package.bundle]
                and signed.get("com.apple.developer.icloud-container-environment") == "Production"
                and signed.get("com.apple.developer.devicecheck.appattest-environment") == "production"
                and info.get("JournalURLScheme") == "journalapp-dev" and not info.get("JournalBackendURL"),
                "手记容器、App Attest 或 URL 配置不符")
        with (main / info["CFBundleExecutable"]).open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as binary:
            require(binary.find(b"https://api-test.journal.tellyouwhat.cn") >= 0, "未找到手记测试 API")


def verify_tests(summary, count):
    require(summary.get("result") == "Passed" and summary.get("passedTests", 0) >= count
            and summary["passedTests"] == summary.get("totalTestCount")
            and summary.get("failedTests") == summary.get("skippedTests") == 0,
            "定向检查有失败、跳过或未执行的用例")
    return {k: summary[k] for k in ("result", "passedTests", "totalTestCount", "failedTests", "skippedTests")}


def package_local(args, work, tree):
    project, defaults = PROJECTS[args.app]
    tests = list(dict.fromkeys(defaults + args.only_testing))
    config = ["-project", project, "-scheme", Path(project).stem, "-configuration", "Debug",
              "-derivedDataPath", work / "DerivedData", f"MARKETING_VERSION={args.version}",
              f"CURRENT_PROJECT_VERSION={args.build}"]
    if args.app == "journal":
        config.append("-onlyUsePackageVersionsFromResolvedFile")
    results = work / "tests.xcresult"
    xcode(work, "test", *config, "-destination", "platform=iOS Simulator,name=iPhone 17",
          "-parallel-testing-enabled", "NO", "-resultBundlePath", results, "test",
          *["-only-testing:" + method for method in tests])
    summary = verify_tests(json.loads(output("xcrun", "xcresulttool", "get", "test-results", "summary",
                                            "--path", results)), len(tests))
    require(source_tree(args.source) == tree, "验证期间源码发生了变化")
    archive = work / "development.xcarchive"
    signing = ["-allowProvisioningUpdates"] if args.allow_provisioning_updates else []
    xcode(work, "archive", *config, *signing, "-destination", "generic/platform=iOS", "-archivePath", archive,
          "DEBUG_INFORMATION_FORMAT=dwarf-with-dsym", "archive")
    plist = work / "ExportOptions.plist"
    export = options(args.app, args.team, allow_provisioning_updates=args.allow_provisioning_updates)
    plist.write_bytes(plistlib.dumps(export))
    xcode(work, "export", "-exportArchive", *signing, "-archivePath", archive, "-exportOptionsPlist", plist,
          "-exportPath", work / "export")
    record_export(args, work, tree, tests, summary)


def record_export(args, work, tree, tests, summary):
    archive = work / "development.xcarchive"
    ipa, = (work / "export").glob("*.ipa")
    with ipa.open("rb") as f:
        sha = hashlib.file_digest(f, "sha256").hexdigest()
    source = dict(source_commit=args.source, source_tree=tree, configuration="Debug", scheme=Path(PROJECTS[args.app][0]).stem,
                  version=args.version, build=args.build)
    # Do not create a successful handoff until the exported bytes and app-specific environment pass.
    package = Package(args.app, args.version, args.build, sha, ipa.stat().st_size)
    inspect_package(package, ipa, work, args.team)
    main, = (work / "inspect/Payload").glob("*.app")
    verify_environment(package, main)
    require(source_tree(args.source) == tree, "打包期间源码发生了变化")
    record = dict(scope="adhoc", verified=True, source=source, ipaSHA256=sha, targetedTests=summary,
                  tests=tests, verifiedAt=datetime.datetime.now(datetime.UTC).isoformat(),
                  physicalDeviceInstalled=False, otaPublished=False)
    destination = args.output
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".adhoc-") as staging:
        pending = Path(staging) / "package"
        pending.mkdir(mode=0o700)
        copied = shutil.copyfile(ipa, pending / "development.ipa")
        with copied.open("rb") as f:
            require(hashlib.file_digest(f, "sha256").hexdigest() == sha, "交付包复制后摘要不符")
        if (archive / "dSYMs").is_dir():
            try:
                shutil.make_archive(str(pending / "symbols"), "zip", archive, "dSYMs")
            except OSError:
                (pending / "symbols.zip").unlink(missing_ok=True)
                print("符号文件未打包，已保留通过检查的 IPA", file=sys.stderr)
        (pending / "checks.json").write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n")
        require(not destination.exists(), "交付目录已存在")
        pending.rename(destination)
    print(f"本地打包和验签通过 {package.tag}  SHA-256 {sha}\n私有交付目录 {destination}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", choices=PROJECTS)
    parser.add_argument("--team", required=True)
    parser.add_argument("--source", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--build", required=True)
    parser.add_argument("--output", required=True, type=Path, help="新的私有目录，须位于源码仓库外")
    parser.add_argument("--allow-provisioning-updates", action="store_true",
                        help="仅经授权使用，允许 Xcode 在归档和导出时访问开发者账号并更新签名资源")
    parser.add_argument("--only-testing", action="append", default=[], help="在固定的环境检查外追加定向用例")
    args = parser.parse_args()
    os.umask(0o077)
    require(re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,2}", args.version)
            and re.fullmatch("[1-9][0-9]{0,11}", args.build), "请指定版本和正整数构建号")
    require(Path.cwd() == Path(output("git", "rev-parse", "--show-toplevel")), "请从 App 仓库根目录运行")
    tree = source_tree(args.source)
    args.output = args.output.expanduser().resolve()
    require(not args.output.is_relative_to(Path.cwd()) and not args.output.exists(),
            "请使用源码仓库外未占用的私有输出目录")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    work = Path(output(CLEANUP, "--create", args.app + "-adhoc"))
    status = "failure"
    try:
        package_local(args, work, tree)
        status = "success"
    finally:
        subprocess.run([CLEANUP, "--finish", work, status], check=True, stdout=subprocess.DEVNULL)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as e:
        sys.exit(f"本地打包中止，请检查运行记录（{type(e).__name__}）")
