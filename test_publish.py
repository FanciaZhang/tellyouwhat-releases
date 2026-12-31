"""Offline tests. Git pushes are restricted to a disposable local bare repository."""

import datetime
import hashlib
import io
import json
import plistlib
import subprocess
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import patch

import admission
import artifact
import prepare
import publish
import verify

SHA, TREE = "a" * 40, "b" * 40
DATA = b"example" * 200
DIGEST = hashlib.sha256(DATA).hexdigest()


class Handoff(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.record = self.dir / "delivery-manifest.json"

    def preview(self, app, build):
        repo = "FanciaZhang/" + app
        proof = dict(bundleIdentifier=artifact.PREFIXES[app], state="verified-export", packageSHA256=DIGEST)
        (self.dir / "adhoc-verification.json").write_text(json.dumps(proof))
        ci = dict(repository=repo, tree=TREE, commit=SHA, runID="10", runAttempt="2")
        return dict(repository=repo, runID="20", runAttempt="1", state="packaged", channel="ad-hoc",
                    exported=True, uploaded=False, uploadStarted=False, otaPublished=False, configuration="Debug",
                    commit=SHA, tree=TREE, ci=dict(evidence=ci, runID="10", runAttempt="2"),
                    bundleIdentifier=proof["bundleIdentifier"], packageSHA256=DIGEST,
                    marketingVersion="1.0", buildNumber=build)

    def check_record(self, app, record):
        self.record.write_text(json.dumps(record))
        return artifact.export_record(app, self.record, SHA, TREE)

    def test_previews(self):
        for app, build in [("health", "2.4.1"), ("birthday", "13.0.2")]:
            record = self.preview(app, build)
            self.assertEqual(self.check_record(app, record), ("1.0", build, DIGEST))
            for changes in [dict(packageSHA256="bad"), dict(channel="app-store-connect"), dict(uploaded=True),
                            dict(tree=SHA), dict(commit=TREE), dict(configuration="Release"),
                            dict(ci=dict(record["ci"], runAttempt="3"))]:
                with self.assertRaises(SystemExit):
                    self.check_record(app, dict(record, **changes))
            ci = record["ci"]
            ci["evidence"]["commit"] = TREE
            ci["sourceVerification"] = dict(mode="verified-pr-merge", testedCommit=TREE, deliveryCommit=SHA, tree=TREE)
            self.assertEqual(self.check_record(app, record)[1], build)
            ci["sourceVerification"]["tree"] = SHA
            with self.assertRaises(SystemExit):
                self.check_record(app, record)

    def test_local_records(self):
        source = dict(source_commit=SHA, source_tree=TREE, configuration="Debug", version="1.0", build="84")
        record = dict(source=source, verified=True, ipaSHA256=DIGEST)
        self.assertEqual(self.check_record("journal", record), ("1.0", "84", DIGEST))
        self.assertEqual(self.check_record("albums", record), ("1.0", "84", DIGEST))
        with self.assertRaises(SystemExit):
            self.check_record("journal", dict(record, verified=False))
        record = dict(source=SHA, configuration="Debug", version="0.1.0", build="63", ipaSHA256=DIGEST,
                      registeredDeviceCount=2, simulatorRegressionTestsPassed=8)
        self.assertEqual(self.check_record("albums", record), ("0.1.0", "63", DIGEST))

    def test_admission(self):
        for app in artifact.PREFIXES:
            package = artifact.Package(app, "1.0", "3.1.1" if app == "health" else "15", DIGEST, len(DATA))
            if app in {"health", "journal"}:
                with self.assertRaises(SystemExit):
                    artifact.check_admission(package, None)
                proof = dict(app=app, build=package.build, verified=True, test_source=SHA, image_id="sha256:" + DIGEST,
                             running_configuration_verified=True, build_allowlist=True)
                self.record.write_text(json.dumps(proof))
                artifact.check_admission(package, self.record)
                for changes in [dict(build="3"), dict(app="albums"), dict(running_configuration_verified=False)]:
                    self.record.write_text(json.dumps(dict(proof, **changes)))
                    with self.assertRaises(SystemExit):
                        artifact.check_admission(package, self.record)
            else:
                artifact.check_admission(package, None)

    def test_live_admission_requires_unchanged_active_gateway(self):
        for app, build in [("journal", "84"), ("health", "13.0.1")]:
            package = artifact.Package(app, "1.0", build, DIGEST, len(DATA))
            proof = dict(app=app, build=build, verified=True, test_source=SHA, image_id="sha256:" + DIGEST,
                         running_configuration_verified=True, build_allowlist=True, changed=True)
            self.record.write_text(json.dumps(proof))
            live = dict(proof, changed=False)
            with patch.object(admission, "query", return_value=live) as call:
                self.assertEqual(admission.verify_live(package, self.record), live)
                call.assert_called_once_with(app, build, SHA)
            for bad in [dict(changed=True), dict(test_source=TREE), dict(build="42"), dict(verified=False),
                        dict(image_id="other"), dict(build_allowlist=False)]:
                with patch.object(admission, "query", return_value=dict(live, **bad)), self.assertRaises(SystemExit):
                    admission.verify_live(package, self.record)
        with patch.object(admission, "query") as call:
            for app in ("birthday", "albums"):
                admission.verify_live(artifact.Package(app, "1.0", "15", DIGEST, len(DATA)), None)
            call.assert_not_called()

    def test_profiles(self):
        devices = {}
        team = "EXAMPLE"
        def sign(args, **kwargs):
            target = Path(args[-1]).parent if args[0] == "security" else args[-1]
            bundle = plistlib.loads((target / "Info.plist").read_bytes())["CFBundleIdentifier"]
            ent = {"application-identifier": team + "." + bundle, "com.apple.developer.team-identifier": team,
                   "get-task-allow": False}
            if args[0] == "security":
                return plistlib.dumps(dict(Entitlements=ent, ProvisionedDevices=devices[bundle],
                                           ExpirationDate=datetime.datetime(2099, 1, 1), DeveloperCertificates=[b"leaf"]))
            Path(args[2].split("=")[1] + "0").write_bytes(b"leaf")
            return plistlib.dumps(ent)

        with patch.object(subprocess, "check_output", side_effect=sign), patch.object(subprocess, "run"):
            for app, count in dict(albums=1, birthday=2, journal=3, health=7).items():
                package = artifact.Package(app, "1.0", "21", DIGEST, len(DATA))
                base = self.dir / app
                root = base / "Payload" / "Sample.app"
                suffixes = [""] + sorted(artifact.EXTENSIONS[app])
                self.assertEqual(len(suffixes), count)
                for suffix in suffixes:
                    target = root / (suffix[1:] + ".appex") if suffix else root
                    target.mkdir(parents=True)
                    bundle = package.bundle + suffix
                    devices[bundle] = ["watch" if ".watchkitapp" in suffix else "phone"]
                    (target / "Info.plist").write_bytes(plistlib.dumps(dict(
                        CFBundleIdentifier=bundle, CFBundleVersion="21", CFBundleShortVersionString="1.0")))
                artifact.verify_profiles(package, base, team)
                with self.assertRaises(SystemExit):
                    artifact.verify_profiles(package, base, "BAD")
                devices[bundle] = ["unrelated"] if suffix else []
                with self.assertRaises(SystemExit):
                    artifact.verify_profiles(package, base, team)
                if suffix:
                    target.rename(root / "missing")
                    with self.assertRaises(SystemExit):
                        artifact.verify_profiles(package, base, team)

    def test_redirects(self):
        package = artifact.Package("journal", "1.0", "84", DIGEST, len(DATA))
        link, asset = verify.urls(package)
        redirect = verify.AssetRedirect()
        target = "https://release-assets.githubusercontent.com/private"
        req = urllib.request.Request(asset, method="HEAD")
        self.assertEqual(redirect.redirect_request(req, None, 302, "", {}, target).get_method(), "HEAD")
        for src, dst in [(asset, "http://release-assets.githubusercontent.com/path"),
                         (asset, "https://example.org/path"), (link, target)]:
            with self.assertRaises(SystemExit):
                redirect.redirect_request(urllib.request.Request(src), None, 302, "", {}, dst)


class Publication(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.origin = self.root / "remote.git"
        self.git = publish.run
        self.git("git", "init", "--bare", "--quiet", "--initial-branch=main", self.origin)
        site = self.root / "seed"
        self.git("git", "init", "--quiet", "--initial-branch=main", site)
        self.git("git", "remote", "add", "origin", self.origin, cwd=site)
        prepare.catalog(site)
        self.git("git", "add", "index.html", cwd=site)
        self.git("git", "-c", "user.name=Tester", "-c", "user.email=test@example.org",
                 "commit", "-qm", "seed", cwd=site)
        self.git("git", "push", "-q", "origin", "main", cwd=site)
        self.records = {}
        self.uploads = 0
        self.enterContext(patch.object(publish, "verify_live", return_value=None))
        self.enterContext(patch.object(publish, "run", side_effect=self.command))
        self.enterContext(patch.object(verify, "fetch", side_effect=self.fetch))

    def command(self, *args, cwd=None):
        if args[0] == "git":
            if args[1] in ("clone", "ls-remote"):
                args = (*args[:-2], self.origin.as_uri(), args[-1])
            if "push" in args:
                self.assertEqual(self.git("git", "remote", "get-url", "origin", cwd=cwd), self.origin.as_uri())
            return self.git(*args, cwd=cwd)
        self.assertEqual(args[0], "gh")
        if args[1] == "api":
            if "DELETE" in args:
                tag, = [t for t, r in self.records.items() if str(r["id"]) == args[-1].split("/")[-1]]
                del self.records[tag]
            return "\n".join(json.dumps(r) for r in self.records.values())
        action, tag = args[2:4]
        if action == "create":
            self.assertIn("--draft", args)
            self.records[tag] = dict(id=len(self.records) + 1, prerelease=True, draft=True, assets=[],
                                     body=args[-1], tag_name=tag, published_at=None)
        elif action == "upload":
            self.uploads += 1
            self.assertEqual(args[4].read_bytes(), DATA)
            self.records[tag]["assets"].append(dict(name=args[4].name, size=len(DATA), state="uploaded",
                id=10, digest="sha256:" + DIGEST, browser_download_url="temporary"))
        elif action == "edit":
            self.records[tag]["body"] = args[-1]
            if "--draft=false" in args:
                self.assertNotIn(prepare.SITE, args[-1])
                self.records[tag].update(draft=False, published_at="2026-01-01")
                self.records[tag]["assets"][0]["browser_download_url"] = verify.urls(self.package)[1]
            else:
                self.assertIn(verify.urls(self.package)[0], args[-1])
        else:
            self.fail(action)

    def fetch(self, url, method="GET", headers=None):
        if url.startswith(prepare.SITE):
            path = url[len(prepare.SITE) + 1:]
            if not path or path.endswith("/"):
                path += "index.html"
            data = subprocess.check_output(["git", "--git-dir", self.origin, "show", "main:" + path])
        else:
            self.assertEqual(url, verify.urls(self.package)[1])
            data = DATA
        response = io.BytesIO(data[:1024] if headers else data)
        response.status = 206 if headers else 200
        response.headers = {"Content-Length": str(len(data)), "Content-Range": f"bytes 0-1023/{len(data)}"}
        return response

    def deliver(self, app, build):
        self.package = artifact.Package(app, "1.0", build, DIGEST, len(DATA))
        work = Path(tempfile.mkdtemp(dir=self.root))
        ipa = work / self.package.filename
        ipa.write_bytes(DATA)
        args = publish.argparse.Namespace(publish=True, admission=None, full=True, source=SHA, tree=TREE,
                                         evidence=work / "checks.json", private_context={})
        publish.deliver(self.package, ipa, None, work, args)
        receipt, = work.glob("*.json")
        self.assertFalse(artifact.read(receipt)["deviceInstallationVerified"])

    def test_bad_download_or_manifest(self):
        self.deliver("birthday", "13.0.2")
        link, _ = verify.urls(self.package)
        ipa = self.root / self.package.filename
        ipa.write_bytes(DATA)
        def wrong_file(url, method="GET", headers=None):
            response = self.fetch(url, method, headers)
            if url == link + "manifest.xml" or headers:
                response.write(response.getvalue().replace(b"Birthday.ipa", b"Birthday.zip") if not headers else b"bad")
                response.seek(0)
            return response

        with patch.object(verify, "fetch", side_effect=wrong_file):
            with self.assertRaises(SystemExit):
                verify.check_pages(self.package)
            with self.assertRaises(SystemExit):
                verify.verify_download(self.package, ipa, False)

    def test_unmanaged_releases_are_not_pruned(self):
        self.deliver("albums", "63")
        release = self.records[self.package.tag]
        records = dict(self.records)
        unrelated = [dict(draft=True), dict(prerelease=False), dict(body="manual"), dict(assets=[])]
        for i, changes in enumerate(unrelated):
            tag = f"albums-1.0-{i + 1}"
            updated = json.loads(json.dumps(release).replace(self.package.tag, tag))
            updated.update(changes)
            records[tag] = updated
        self.assertEqual(publish.expired(self.package, records), [])

    def test_stale_admission_leaves_draft_and_download_failure_leaves_no_page(self):
        with patch.object(publish, "verify_live", side_effect=SystemExit("stale")):
            with self.assertRaisesRegex(SystemExit, "stale"):
                self.deliver("journal", "84")
        self.assertTrue(self.records[self.package.tag]["draft"])
        with patch.object(publish, "verify_download", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                self.deliver("journal", "84")
        self.assertFalse(self.records[self.package.tag]["draft"])
        self.assertNotIn(self.package.tag, self.fetch(prepare.SITE + "/").read().decode())
        self.deliver("journal", "84")
        self.assertEqual(self.uploads, 1)

    def test_interruption_retry_conflict(self):
        with patch.object(publish, "wait_pages", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                self.deliver("journal", "84")
        self.assertFalse(self.records[self.package.tag]["draft"])
        self.assertNotIn(prepare.SITE, self.records[self.package.tag]["body"])
        self.deliver("journal", "84")
        self.assertIn(prepare.SITE, self.records[self.package.tag]["body"])
        self.deliver("journal", "84")
        self.records[self.package.tag]["assets"][0]["digest"] = "sha256:" + "0" * 64
        with self.assertRaises(SystemExit):
            self.deliver("journal", "84")
        self.assertEqual(self.uploads, 1)

    def test_isolated_retention(self):
        self.deliver("journal", "84")
        self.deliver("albums", "63")
        self.deliver("birthday", "13.0.1")
        for build in ("2.8.1", "2.9.1", "2.10.1", "2.11.1"):
            self.deliver("health", build)
        self.assertEqual(len(self.records), 6)
        self.assertNotIn("health-1.0-2.8.1", self.records)
        index = self.fetch(prepare.SITE + "/").read().decode()
        for tag in self.records:
            self.assertIn(tag, index)
        self.assertNotIn("health-1.0-2.8.1", index)
        self.assertLess(index.index("2.11.1"), index.index("2.9.1"))
        files = self.git("git", "--git-dir", self.origin, "ls-tree", "--name-only", "-r", "main")
        self.assertNotIn(".ipa", files)
        self.assertNotIn(".json", files)
        self.assertNotIn("health-1.0-2.8.1", files)


if __name__ == "__main__":
    unittest.main()
