"""Anonymous verification of an iOS OTA installation, including GitHub's asset redirect."""

import hashlib
import html
import plistlib
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from prepare import REPO, SITE, require


def urls(package):
    return (f"{SITE}/{package.tag}/",
            f"https://github.com/{REPO}/releases/download/{package.tag}/{package.filename}")


class AssetRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, new):
        target = urllib.parse.urlsplit(new)
        require(target.scheme == "https" and target.netloc == "release-assets.githubusercontent.com"
                and request.full_url.startswith(f"https://github.com/{REPO}/releases/download/"),
                "下载跳转地址不符")
        result = super().redirect_request(request, fp, code, msg, headers, new)
        if request.get_method() == "HEAD":
            result.method = "HEAD"
        return result


def fetch(url, method="GET", headers=None):
    req = urllib.request.Request(url, method=method, headers=headers or {})
    return urllib.request.build_opener(AssetRedirect()).open(req, timeout=45)


class CatalogPending(SystemExit):
    pass


def check_pages(package):
    link, download = urls(package)
    with fetch(link) as page:
        body = html.unescape(page.read(65536).decode())
        install, = re.findall(r'href="(itms-services:[^"]+)"', body)
        parsed = urllib.parse.urlsplit(install)
        require(page.status == 200 and package.title in body and f"{package.version}（{package.build}）" in body
                and install.startswith("itms-services://?") and urllib.parse.parse_qs(parsed.query) == {
                    "action": ["download-manifest"], "url": [link + "manifest.xml"]}, "安装按钮与版本不符")
    with fetch(link + "manifest.xml") as response:
        item, = plistlib.loads(response.read(65536))["items"]
        meta = item["metadata"]
        require(response.status == 200 and meta["bundle-identifier"] == package.bundle
                and meta["kind"] == "software" and meta["bundle-version"] == package.build
                and item["assets"] == [{"kind": "software-package", "url": download}], "安装清单与签名包不符")
    with fetch(SITE + "/") as response:
        if f'href="{package.tag}/"' not in response.read().decode():
            raise CatalogPending("首页没有此版本")


def wait_pages(package):
    # A Pages build can complete before the new HTML is visible at the edge.
    for delay in (2, 4, 8, 15, 20, 30, 40, 60):
        try:
            return check_pages(package)
        except urllib.error.HTTPError as exc:
            if exc.code not in (404, 502, 503):
                raise
        except CatalogPending:
            pass
        time.sleep(delay)
    check_pages(package)


def verify_download(package, ipa, full):
    _, download = urls(package)
    with fetch(download, "HEAD") as response:
        require(response.status == 200 and int(response.headers["Content-Length"]) == package.size,
                "公开附件大小不符")
    with fetch(download, headers={"Range": "bytes=0-1023"}) as response, ipa.open("rb") as source:
        require(response.status == 206 and response.headers["Content-Range"] == f"bytes 0-1023/{package.size}"
                and response.read(1025) == source.read(1024), "公开附件分段内容不符")
    if full:
        with fetch(download) as response:
            require(response.status == 200 and hashlib.file_digest(response, "sha256").hexdigest() == package.sha,
                    "公开整包摘要不符")
