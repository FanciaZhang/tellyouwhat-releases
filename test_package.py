import argparse
import datetime
import hashlib
import json
from pathlib import Path
import plistlib
import tempfile
import unittest
from unittest.mock import patch

import package_adhoc as package
from artifact import Package, export_record

SHA, TREE = "a" * 40, "b" * 40


class LocalPackage(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.main = self.home / 'inspect/Payload/Example.app'
        self.main.mkdir(parents=True)
        self.summary = dict(result="Passed", passedTests=2, totalTestCount=2, failedTests=0, skippedTests=0)
        self.args = argparse.Namespace(app="journal", source=SHA, version="1.0", build="8",
                                       output=self.home / "delivery", team="TEAM", only_testing=[], allow_provisioning_updates=False)
        (self.home / "export").mkdir()
        (self.home / "export/My App.ipa").write_bytes(b'signed ipa')

    def test_verify_test_failures(self):
        package.verify_tests(self.summary, 2)
        for change in (dict(result="Failed"), dict(totalTestCount=0, passedTests=0),
                       dict(skippedTests=1), dict(failedTests=1), dict(passedTests=1, totalTestCount=1)):
            with self.assertRaises(SystemExit):
                package.verify_tests(dict(self.summary, **change), 2)

    def test_commands_use_private_debug_export_and_handoff(self):
        for app in ('albums', 'journal'):
            self.args.app = app
            self.args.output = self.home / app
            with patch.object(package, "source_tree", return_value=TREE), patch.object(package, "xcode") as xc, \
                    patch.object(package, "inspect_package"), patch.object(package, "verify_environment"), \
                    patch.object(package, "output", return_value=json.dumps(self.summary)):
                package.package_local(self.args, self.home, TREE)
            self.assertEqual([c.args[1] for c in xc.call_args_list], ['test', 'archive', 'export'])
            for call in xc.call_args_list:
                self.assertNotIn("-allowProvisioningUpdates", call.args)
            self.assertIn('Debug', xc.call_args_list[1].args)
            self.assertIn('CURRENT_PROJECT_VERSION=8', xc.call_args_list[1].args)
            options = plistlib.loads((self.home / 'ExportOptions.plist').read_bytes())
            self.assertEqual(options['destination'], 'export')
            self.assertEqual(options['method'], 'release-testing')
            self.assertEqual('iCloudContainerEnvironment' in options, app == 'journal')
            self.assertEqual(export_record(app, self.args.output / 'checks.json', SHA, TREE),
                             ('1.0', '8', hashlib.sha256(b'signed ipa').hexdigest()))
            self.assertEqual((self.args.output / 'development.ipa').read_bytes(), b'signed ipa')

    def test_manual_album_profile_must_match_installed_identity(self):
        now = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
        day = datetime.timedelta(days=1)
        bundle = package.PREFIXES["albums"]
        identity = hashlib.sha1(b"local distribution certificate").hexdigest().upper()
        profile = dict(UUID="recent", IsXcodeManaged=False, TeamIdentifier=["TEAM"], Platform=["iOS"],
                       ProvisionedDevices=["fixture"], DeveloperCertificates=[b"local distribution certificate"],
                       CreationDate=now - 2*day, ExpirationDate=now + day,
                       Entitlements={"application-identifier": "TEAM." + bundle, "get-task-allow": False})
        wrong = [
            dict(ExpirationDate=now-day), dict(TeamIdentifier=["OTHER"]), dict(IsXcodeManaged=True),
            dict(DeveloperCertificates=[b"other"]), dict(ProvisionedDevices=[]), dict(ProvisionsAllDevices=True),
            dict(Platform=["watchOS"]), dict(Entitlements={**profile["Entitlements"], "get-task-allow": True}),
            dict(Entitlements={**profile["Entitlements"], "application-identifier": "TEAM.other"}),
        ]
        directory = self.home / "Library/Developer/Xcode/UserData/Provisioning Profiles"
        directory.mkdir(parents=True)
        for index, change in enumerate(wrong):
            candidate = {**profile, "CreationDate": now - day, "UUID": str(index), **change}
            (directory / f"{index}.mobileprovision").write_bytes(plistlib.dumps(candidate))
        with patch.object(Path, "home", return_value=self.home), \
                patch.object(package, "output", return_value=f'1) {identity} "Apple Distribution: Fixture"'), \
                patch.object(package.subprocess, "check_output", side_effect=lambda args, **kw: args[-1].read_bytes()):
            self.assertEqual(package.options("albums", "TEAM")["signingStyle"], "automatic")
            older = dict(profile, UUID="older", CreationDate=now-3*day)
            (directory / "older.mobileprovision").write_bytes(plistlib.dumps(older))
            (directory / "new.mobileprovision").write_bytes(plistlib.dumps(profile))
            export = package.options("albums", "TEAM")
            self.assertEqual(export["signingStyle"], "manual")
            self.assertEqual(export["provisioningProfiles"], {bundle: "recent"})
            self.assertEqual(export["signingCertificate"], "Apple Distribution")
            self.assertEqual(package.options("journal", "TEAM")["signingStyle"], "automatic")
            update = package.options("albums", "TEAM", allow_provisioning_updates=True)
            self.assertEqual(update["signingStyle"], "automatic")

    def test_provisioning_updates_require_explicit_opt_in(self):
        self.args.allow_provisioning_updates = True
        with patch.object(package, "source_tree", return_value=TREE), patch.object(package, "xcode") as xc, \
                patch.object(package, "record_export"), patch.object(package, "output", return_value=json.dumps(self.summary)):
            package.package_local(self.args, self.home, TREE)
        self.assertEqual([c.args[1] for c in xc.call_args_list if "-allowProvisioningUpdates" in c.args],
                         ["archive", "export"])
        for call in xc.call_args_list:
            self.assertNotIn("-allowProvisioningDeviceRegistration", call.args)

    def test_unverified_or_changed_input_has_no_success_receipt(self):
        with patch.object(package, 'inspect_package', side_effect=SystemExit('bad IPA')), self.assertRaises(SystemExit):
            package.record_export(self.args, self.home, TREE, [], self.summary)
        self.assertFalse(self.args.output.exists())
        with patch.object(package, 'inspect_package'), patch.object(package, 'verify_environment'), \
                patch.object(package, 'source_tree', return_value='changed'), self.assertRaises(SystemExit):
            package.record_export(self.args, self.home, TREE, [], self.summary)
        self.assertFalse(self.args.output.exists())

    def test_rejects_mixed_journal_environment(self):
        build = Package('journal', '1.0', '8', '', 10)
        info = dict(CFBundleDisplayName='手记开发', BGTaskSchedulerPermittedIdentifiers=[build.bundle + '.task'],
                    CFBundleExecutable='main', JournalURLScheme='journalapp-dev')
        (self.main / 'Info.plist').write_bytes(plistlib.dumps(info))
        ent = {'com.apple.security.application-groups': ['group.' + build.bundle],
               'com.apple.developer.icloud-container-identifiers': ['iCloud.' + build.bundle],
               'com.apple.developer.icloud-container-environment': 'Production',
               'com.apple.developer.devicecheck.appattest-environment': 'production'}
        with patch.object(package.subprocess, 'check_output', return_value=plistlib.dumps(ent)):
            (self.main / 'main').write_bytes(b'prefix https://api-test.journal.tellyouwhat.cn')
            package.verify_environment(build, self.main)
            (self.main / 'main').write_bytes(b'https://api.journal.tellyouwhat.cn')
            with self.assertRaises(SystemExit):
                package.verify_environment(build, self.main)

    def test_albums_rejects_server_and_cloud_settings(self):
        build = Package('albums', '0.1.0', '8', '', 10)
        info = dict(CFBundleDisplayName='相册开发', BGTaskSchedulerPermittedIdentifiers=[build.bundle + '.task'])
        path = self.main / "Info.plist"
        path.write_bytes(plistlib.dumps(info))
        with patch.object(package.subprocess, 'check_output', return_value=plistlib.dumps({})) as signed:
            package.verify_environment(build, self.main)
            for field in ("AlbumAPIOrigin", "AlbumPushEnvironment"):
                path.write_bytes(plistlib.dumps({**info, field: "unexpected"}))
                with self.assertRaises(SystemExit):
                    package.verify_environment(build, self.main)
            path.write_bytes(plistlib.dumps(info))
            for key in ("aps-environment", "com.apple.developer.icloud-container-identifiers"):
                signed.return_value = plistlib.dumps({key: "unexpected"})
                with self.assertRaises(SystemExit):
                    package.verify_environment(build, self.main)

    def test_xcode_uses_queue_and_stops_on_error(self):
        with patch.object(package.shutil, 'which', return_value='/fixture/xcqueue'), \
                patch.object(package.subprocess, 'run') as xc:
            xc.return_value.returncode = 1
            with self.assertRaises(SystemExit):
                package.xcode(self.home, "archive", "-configuration", "Debug", "archive")
            self.assertEqual(xc.call_args.args[0][:2], ['/fixture/xcqueue', 'xcodebuild'])


if __name__ == "__main__":
    unittest.main()
