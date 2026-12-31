"""Check the active TEST deployment over a trusted operator SSH connection."""

import json
import os
from pathlib import Path
import subprocess

from artifact import API_APPS, check_admission, read
from prepare import require


def query(app, build, source):
    host = os.environ.get("TELLYOUWHAT_TEST_HOST")
    key = os.environ.get("TELLYOUWHAT_TEST_KEY")
    if not host:
        session = Path.home() / "Library/Application Support/JournalDevelopment/session.json"
        require(session.is_file(), "请设置 TELLYOUWHAT_TEST_HOST，使用已配置的测试主机 SSH 身份")
        settings = read(session)
        host, key = settings["host"], settings["key"]
    require(host and not host.startswith("-") and not any(c.isspace() for c in host), "测试主机配置无效")
    ssh = ["ssh", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes", "-oConnectTimeout=12"]
    if key:
        ssh += ["-oIdentitiesOnly=yes", "-i", str(Path(key).expanduser())]
    # app and build are validated by the packager, source is the receipt's full SHA.
    command = ["python3", "-B", "/opt/tellyouwhat/backend/deploy/tencent/platform_test_deploy.py",
               "--source", source, "--check-build", app, build]
    try:
        reply = subprocess.run([*ssh, host, *command], capture_output=True, timeout=90, check=True)
        return json.loads(reply.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        raise SystemExit("无法确认当前 TEST 已放行该构建。核对 SSH、运行版本和名单后重新获取放行回执。") from None


def verify_live(package, receipt):
    if package.app not in API_APPS:
        return
    proof = check_admission(package, receipt)
    live = query(package.app, package.build, proof["test_source"])
    require(live.get("changed") is False and live.get("verified") is True
            and live.get("running_configuration_verified") is True and live.get("build_allowlist") is True
            and live.get("app") == package.app and str(live.get("build")) == package.build
            and all(live.get(k) == proof[k] for k in ("image_id", "test_source")),
            "TEST 运行版本、镜像或构建号与放行回执不符，请重新核验")
    return live
