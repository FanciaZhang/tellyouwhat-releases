"""Private handoff from an app's checked export. No GitHub writes here."""

import datetime
import hashlib
import json
import plistlib
import re
import stat
import subprocess
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from prepare import APPS, require

PREFIXES = {key: bundle for bundle, (key, _) in APPS.items()}
EXTENSIONS = {
    "health": {".HealthWidget", ".SleepDeviceActivityMonitor", ".SleepShieldConfiguration",
               ".SleepShieldAction", ".watchkitapp", ".watchkitapp.widget"},
    "birthday": {".widget"},
    "journal": {".share", ".widget"},
    "albums": set(),
}
API_APPS = {"journal", "health"}


@dataclass(frozen=True)
class Package:
    app: str
    version: str
    build: str
    sha: str
    size: int

    @property
    def tag(self):
        return f"{self.app}-{self.version}-{self.build}"

    @property
    def bundle(self):
        return PREFIXES[self.app]

    @property
    def title(self):
        return APPS[self.bundle][1]

    @property
    def filename(self):
        return self.app.capitalize() + ".ipa"


def read(path):
    return json.loads(path.read_text())


def export_record(app, path, source, tree):
    record = read(path)
    if app in ("health", "birthday"):
        # The private preview job has already checked the original CI and all targets.
        proof = read(path.with_name("adhoc-verification.json"))
        ci = record["ci"]
        require(ci["evidence"]["repository"] == record["repository"]
                and all(str(ci[k]) == str(ci["evidence"][k]) and str(ci[k]).isdigit()
                        and str(record[k]).isdigit() for k in ("runID", "runAttempt"))
                and record["otaPublished"] is False, "私有 CI 或 preview 记录不匹配")
        if ci["evidence"]["commit"] != source:
            binding = ci["sourceVerification"]
            require(binding["mode"] == "verified-pr-merge" and binding["deliveryCommit"] == source
                    and binding["testedCommit"] == ci["evidence"]["commit"] and binding["tree"] == tree,
                    "合并后的代码与原 CI 不匹配")
        require(record["repository"].lower() == f"fanciazhang/{app}"
                and record["state"] == "packaged" and record["channel"] == "ad-hoc"
                and record["exported"] is True and record["uploaded"] is False
                and record["uploadStarted"] is False and record["configuration"] == "Debug"
                and record["commit"] == source
                and record["tree"] == ci["evidence"]["tree"] == tree
                and record["bundleIdentifier"] == proof["bundleIdentifier"] == PREFIXES[app]
                and proof["state"] == "verified-export"
                and proof["packageSHA256"] == record["packageSHA256"], "私有 preview 记录与签名或源码不符")
        return record["marketingVersion"], str(record["buildNumber"]), record["packageSHA256"]
    if app == "albums" and isinstance(record["source"], str):
        require(record["source"] == source and record["configuration"] == "Debug"
                and record["registeredDeviceCount"] > 0 and record["simulatorRegressionTestsPassed"] > 0,
                "相册交付验证与源码或验收结果不符")
        return record["version"], str(record["build"]), record["ipaSHA256"]
    details = record["source"]
    require(record["verified"] is True and details["source_commit"] == source
            and details["source_tree"] == tree and details["configuration"] == "Debug",
            "本地交付检查未通过或源码不符")
    return details["version"], str(details["build"]), record["ipaSHA256"]


def check_admission(package, path):
    if package.app not in API_APPS:
        require(path is None, "本地 App 无需后端放行")
        return
    require(path is not None, "需要测试网关放行回执")
    result = read(path)
    require(result["app"] == package.app and str(result["build"]) == package.build
            and result["verified"] is True and result["running_configuration_verified"] is True
            and result["build_allowlist"] is True and re.fullmatch("[a-f0-9]{40}", result["test_source"])
            and re.fullmatch("sha256:[a-f0-9]{64}", result["image_id"]), "测试网关放行记录不匹配")
    return result


def verify_profiles(package, root, team):
    main, = (root / "Payload").glob("*.app")
    subprocess.run(["codesign", "--verify", "--deep", "--strict", main], check=True)
    targets = [main] + [p for p in main.rglob("*") if p.suffix in (".appex", ".app") and p.is_dir()]
    required = {package.bundle + suffix for suffix in EXTENSIONS[package.app] | {""}}
    common = {}
    icon = None
    for index, target in enumerate(targets):
        info = plistlib.loads((target / "Info.plist").read_bytes())
        bundle = info["CFBundleIdentifier"]
        require(bundle in required and (target == main) == (bundle == package.bundle)
                and info["CFBundleShortVersionString"] == package.version
                and info["CFBundleVersion"] == package.build, "主包或扩展身份及版本不匹配")
        required.remove(bundle)
        profile = plistlib.loads(subprocess.check_output(
            ["security", "cms", "-D", "-i", target / "embedded.mobileprovision"]))
        prefix = str(root / f"signer-{index}-")
        signed = plistlib.loads(subprocess.check_output(
            ["codesign", "-d", "--extract-certificates=" + prefix, "--entitlements", ":-", target],
            stderr=subprocess.PIPE))
        devices = set(profile.get("ProvisionedDevices", []))
        ent = profile["Entitlements"]
        ident = team + "." + bundle
        require(devices and signed["com.apple.developer.team-identifier"] == team
                and profile["ExpirationDate"] > datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
                and not profile.get("ProvisionsAllDevices") and ent.get("get-task-allow") is False
                and not signed.get("get-task-allow")
                and signed["application-identifier"] == ent["application-identifier"] == ident
                and Path(prefix + "0").read_bytes() in profile["DeveloperCertificates"],
                "Ad Hoc 签名、设备或描述文件无效")
        platform = "watch" if ".watchkitapp" in bundle else "ios"
        common.setdefault(platform, devices.copy()).intersection_update(devices)
        if target == main:
            icons = info.get("CFBundleIcons", {}).get("CFBundlePrimaryIcon", {}).get("CFBundleIconFiles", [])
            icon = next((main / (i + "@2x.png") for i in reversed(icons)
                         if Path(i).name == i and (main / (i + "@2x.png")).is_file()), None)
    require(not required and all(common.values()), "缺少签名目标或同平台没有共同登记设备")
    return icon


def inspect(app, ipa, evidence, source, tree, work, team):
    version, build, digest = export_record(app, evidence, source, tree)
    pattern = r"[1-9][0-9]{0,11}" + (r"(?:\.[0-9]{1,2}){0,2}" if app != "journal" else "")
    require(re.fullmatch(r"[0-9]+(?:\.[0-9]+){0,2}", version) and re.fullmatch(pattern, build),
            "版本或构建号无效")
    package = Package(app, version, build, digest, ipa.stat().st_size)
    return inspect_package(package, ipa, work, team)


def inspect_package(package, ipa, work, team):
    require(ipa.suffix == ".ipa" and 0 < package.size < 2 * 1024**3, "需要小于 2 GiB 的 IPA")
    with ipa.open("rb") as f:
        require(hashlib.file_digest(f, "sha256").hexdigest() == package.sha, "安装包与交付记录摘要不一致")
    with zipfile.ZipFile(ipa) as archive:
        for member in archive.infolist():
            path = PurePosixPath(member.filename)
            require(not path.is_absolute() and ".." not in path.parts and not stat.S_ISLNK(member.external_attr >> 16)
                    and "\\" not in member.filename and path.suffix.lower() not in (".p8", ".key", ".p12", ".pem")
                    and path.name not in (".env", "connection.json"), "IPA 内有不安全路径或私密配置")
    root = work / "inspect"
    subprocess.run(["ditto", "-x", "-k", ipa, root], check=True)
    return package, verify_profiles(package, root, team)
