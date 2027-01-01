"""Offline release and package regressions: no real GitHub, listeners or binaries."""
import importlib.util
import io
import json
import os
from pathlib import Path
import plistlib
import runpy
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from scripts import release, run_regression, smoke_test as smoke

ROOT = Path(__file__).resolve().parents[1]
SHA = "a" * 40
VERSION = "1.4.1"  # Simulate the next patch without changing the checkout.
TAG = "v" + VERSION
PORT = 19031


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class IsolatedCase(unittest.TestCase):
    def start(self, patcher):
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="vpc-release-test-")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.start(patch.dict(os.environ, VPC_IPAM_HOME=tmp.name, VPC_IPAM_DB=str(self.home / "temporary.db"),
                              TMPDIR=tmp.name, VPC_IPAM_NO_DIALOG="1", VPC_IPAM_SMOKE_ID=""))
        (self.home / "VERSION").write_text(VERSION + "\n", encoding="ascii")


class ReleaseTests(IsolatedCase):
    def setUp(self):
        super().setUp()
        self.start(patch.object(release, "ROOT", self.home))
        self.output = self.start(patch.object(release, "output"))
        self.run_cmd = self.start(patch.object(release.subprocess, "run"))
        self.env = self.start(patch.dict(os.environ, GITHUB_EVENT_NAME="workflow_dispatch",
                                        GITHUB_REF="refs/heads/main", GITHUB_SHA=SHA, RELEASE_TAG=TAG,
                                        GITHUB_OUTPUT=str(self.home / "outputs"), CREATE_TAG="true"))
        (self.home / "RELEASE_NOTES.md").write_text("# vpc-ipam " + TAG, encoding="utf-8")
        (self.home / "out").mkdir()
        for name in release.ASSETS:
            (self.home / "out" / name).write_bytes(b"sample")

    def test_empty_dispatch_only_builds_even_on_tag(self):
        self.env.update(GITHUB_REF="refs/tags/" + TAG, RELEASE_TAG="")
        self.output.return_value = SHA
        release.main("validate")
        self.assertEqual((self.home / "outputs").read_text().splitlines(), ["release_tag=", "create_tag=false"])
        with self.assertRaises(ValueError):
            release.main("publish")
        self.run_cmd.assert_not_called()

    def test_stable_tag_and_main_only(self):
        for bad in ("v1.4.1-rc.1", "v1.4.1+build", "v01.4.1", "v1.4", "V1.4.1", "v1.4.1\n", "v1.4.0"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                release.release_tag("push", "refs/tags/" + bad, "", VERSION)
            with self.subTest(manual=bad), self.assertRaises(ValueError):
                release.release_tag("workflow_dispatch", "refs/heads/main", bad, VERSION)
        with self.assertRaises(ValueError):
            release.release_tag("workflow_dispatch", "refs/heads/other", TAG, VERSION)
        with self.assertRaises(ValueError):
            release.release_tag("push", "refs/tags/v01.2.3", "", "01.2.3")

    def test_checkout_and_notes_must_match(self):
        self.output.return_value = "b" * 40
        with self.assertRaisesRegex(ValueError, "checkout"):
            release.main("validate")
        self.output.return_value = SHA
        (self.home / "RELEASE_NOTES.md").write_text("# vpc-ipam v1.4.0")
        with self.assertRaisesRegex(ValueError, "notes"):
            release.main("validate")

    def test_mismatched_tag_aborts_before_build_and_before_release(self):
        for stage in ("validate", "publish"):
            self.output.side_effect = [SHA, "b" * 40 + "\trefs/tags/" + TAG]
            with self.subTest(stage=stage), self.assertRaisesRegex(ValueError, "different commit"):
                release.main(stage)
        self.run_cmd.assert_not_called()

    def test_push_peels_annotated_tags_and_never_recreates_missing_ref(self):
        self.env.update(GITHUB_EVENT_NAME="push", GITHUB_REF="refs/tags/" + TAG, RELEASE_TAG="")
        ref = "refs/tags/" + TAG
        self.output.side_effect = [SHA, "b" * 40 + "\t" + ref + "\n" + SHA + "\t" + ref + "^{}\n", ""]
        release.main("validate")
        self.assertEqual((self.home / "outputs").read_text().splitlines(), ["release_tag=" + TAG, "create_tag=false"])
        self.output.side_effect = [SHA, ""]
        with self.assertRaisesRegex(ValueError, "missing"):
            release.main("publish")
        self.run_cmd.assert_not_called()

    def test_does_not_overwrite_existing_release_or_recreate_deleted_tag(self):
        self.output.side_effect = [SHA, SHA + "\trefs/tags/" + TAG, TAG + "\n"]
        with self.assertRaisesRegex(ValueError, "already exists"):
            release.main("publish")
        self.env["CREATE_TAG"] = "false"
        self.output.side_effect = [SHA, ""]
        with self.assertRaisesRegex(ValueError, "missing"):
            release.main("publish")
        self.run_cmd.assert_not_called()

    def test_only_publish_can_create_tag_and_rechecks_sha_afterwards(self):
        self.output.side_effect = [SHA, "", ""]
        release.main("validate")
        self.assertIn("create_tag=true", (self.home / "outputs").read_text())
        self.run_cmd.assert_not_called()
        self.output.side_effect = [SHA, "", "", SHA + "\trefs/tags/" + TAG, ""]
        release.main("publish")
        create, publish = [call.args[0] for call in self.run_cmd.call_args_list]
        self.assertEqual(create[:4], ["gh", "api", "--method", "POST"])
        self.assertIn("ref=refs/tags/" + TAG, create)
        self.assertIn("sha=" + SHA, create)
        self.assertEqual(publish[:7], ["gh", "release", "create", TAG, "--verify-tag", "--target", SHA])

    def test_existing_matching_tag_is_reused_not_updated(self):
        self.output.side_effect = [SHA, SHA + "\trefs/tags/" + TAG, ""]
        release.main("publish")
        self.run_cmd.assert_called_once()
        self.assertEqual(self.run_cmd.call_args.args[0][:4], ["gh", "release", "create", TAG])

    def test_no_tag_on_incomplete_build_or_failed_remote_query(self):
        self.output.side_effect = [SHA, OSError("lookup failed")]
        with self.assertRaises(OSError):
            release.main("publish")
        (self.home / "out" / release.ASSETS[0]).write_bytes(b"")
        self.output.side_effect = [SHA]
        with self.assertRaisesRegex(ValueError, "asset"):
            release.main("publish")
        self.run_cmd.assert_not_called()


class PackageTests(IsolatedCase):
    def setUp(self):
        super().setUp()
        self.start(patch.dict(os.environ, VPC_IPAM_VERSION="9.9.9"))
        self.start(patch.object(sys, "frozen", True, create=True))
        self.start(patch.object(sys, "_MEIPASS", str(self.home), create=True))
        self.start(patch.object(sys, "argv", ["app.py", "--port", str(PORT), "--no-browser"]))
        self.app = load("package_app", ROOT / "app.py")
        self.start(patch.object(self.app, "_say"))
        self.start(patch.object(self.app, "init_db"))
        self.server = self.start(patch.object(self.app, "ThreadingHTTPServer"))
        self.server.return_value.server_port = PORT

    def test_packaged_version_and_log_ignore_environment(self):
        self.assertEqual(self.app.VERSION, VERSION)
        self.assertEqual(self.app.main(), 0)
        smoke.check_log(self.home, PORT, VERSION)
        with self.assertRaisesRegex(RuntimeError, "wrong version"):
            smoke.check_log(self.home, PORT, "9.9.9")

    def test_broken_version_reports_startup_error_without_opening_database(self):
        (self.home / "VERSION").write_text("bad version")
        app = load("broken_package", ROOT / "app.py")
        with patch.object(app, "_fatal") as fatal, patch.object(app, "init_db") as db:
            self.assertEqual(app.main(), 1)
            db.assert_not_called()
            self.assertIn("VERSION", fatal.call_args.args[0])

    def test_smoke_never_falls_back_and_normal_launch_uses_bound_port(self):
        self.app.SMOKE_ID = "test-instance"
        self.server.side_effect = OSError("in use")
        with self.assertRaises(OSError):
            self.app._bind_server("127.0.0.1", PORT)
        self.server.assert_called_once()
        self.app.SMOKE_ID = ""
        self.server.side_effect = [OSError("in use"), SimpleNamespace(server_port=PORT+1)]
        self.assertEqual(self.app._bind_server("127.0.0.1", PORT)[1], PORT+1)

    def test_next_patch_metadata_for_mac_and_windows(self):
        vi = Mock()
        for platform in ("darwin", "win32"):
            spec = {k: Mock() for k in ("Analysis", "PYZ", "EXE", "COLLECT", "BUNDLE")}
            spec["SPECPATH"] = str(self.home)
            with patch.object(sys, "platform", platform), patch.dict(sys.modules, {
                    "PyInstaller.utils.win32": SimpleNamespace(versioninfo=vi)}):
                runpy.run_path(str(ROOT / "vpc-ipam.spec"), init_globals=spec)
            datas = spec["Analysis"].call_args.kwargs["datas"]
            self.assertIn((str(self.home / "VERSION"), "."), datas)
            self.assertIn((str(self.home / "web" / "export.js"), "web"), datas)
            if platform == "darwin":
                meta = spec["BUNDLE"].call_args.kwargs["info_plist"]
                self.assertEqual(meta["CFBundleVersion"], VERSION)
                self.assertEqual(meta["CFBundleShortVersionString"], VERSION)
            else:
                vi.FixedFileInfo.assert_called_once_with(filevers=(1, 4, 1, 0), prodvers=(1, 4, 1, 0))
                vi.StringStruct.assert_any_call("FileVersion", VERSION)
                vi.StringStruct.assert_any_call("ProductVersion", VERSION)
                self.assertIs(spec["EXE"].call_args.kwargs["version"], vi.VSVersionInfo.return_value)


class SmokeTests(IsolatedCase):
    def setUp(self):
        super().setUp()
        self.start(patch("sys.stdout", new=io.StringIO()))
        self.start(patch.object(smoke.subprocess, "run"))
        self.launch = self.start(patch.object(smoke.subprocess, "Popen"))
        self.launch.return_value.poll.return_value = None
        self.launch.return_value.returncode = 0
        self.get = self.start(patch.object(smoke, "get"))
        self.start(patch.object(smoke.uuid, "uuid4", return_value=SimpleNamespace(hex="new")))
        version = (ROOT / "VERSION").read_text(encoding="ascii").strip()
        self.info = {"port": PORT, "version": version, "instance": "new", "frozen": True}
        self.binary = self.home / "MacOS" / "fake-app"
        (self.home / "Info.plist").write_bytes(plistlib.dumps({
            "CFBundleVersion": version, "CFBundleShortVersionString": version}))
        (self.home / "vpc-ipam.log").write_text(
            "启动 版本=%s frozen=True 参数=[]\n已监听 http://127.0.0.1:%d\n" % (version, PORT), encoding="utf-8")
        self.responses = {"/api/data": json.dumps(dict(vpcs=[{}], subnets=[], links=[], routes=[], devices=[])),
                          "/": (ROOT / "web" / "index.html").read_bytes(),
                          "/export.js": (ROOT / "web" / "export.js").read_bytes(),
                          "/api/export?what=vpcs": "名称,允许中转\ntest,1\n".encode()}
        self.get.side_effect = lambda port, path: (json.dumps(self.info) if path == "/api/smoke"
                                                    else self.responses[path])

    def test_valid_package_uses_only_isolated_database_and_checks_twice(self):
        smoke.run(str(self.binary), PORT, self.home)
        args = self.launch.call_args
        self.assertNotIn("--reset", args.args[0])
        self.assertEqual(Path(args.kwargs["env"]["VPC_IPAM_DB"]).parent, self.home)
        self.assertEqual(args.kwargs["env"]["VPC_IPAM_SMOKE_ID"], "new")
        self.assertEqual([call.args[1] for call in self.get.call_args_list].count("/api/smoke"), 2)
        self.assertFalse((self.home / ".smoke-running").exists())
        self.launch.return_value.wait.assert_called_once()

    def test_old_healthy_instance_wrong_port_or_wrong_version_must_fail(self):
        for bad in ({"instance": "old"}, {"port": PORT+1}, {"version": "0.0.0"}, {"frozen": False}):
            with self.subTest(bad=bad), patch.dict(self.info, bad), self.assertRaisesRegex(RuntimeError, "wrong process"):
                smoke.run(str(self.binary), PORT, self.home)
        self.assertEqual({c.args[1] for c in self.get.call_args_list}, {"/api/smoke"})

    def test_export_marker_alone_is_not_enough(self):
        self.responses["/export.js"] = b"window.exportTopology = function( ) {"
        with self.assertRaisesRegex(RuntimeError, "export.js"):
            smoke.run(str(self.binary), PORT, self.home)


class ConnectionTests(IsolatedCase):
    def test_baseline_and_backup_close_every_connection(self):
        verify = load("flat_fixture", ROOT / "tests" / "verify_flat.py")
        connect, handles = sqlite3.connect, []

        def tracked(*args, **kwargs):
            conn = connect(*args, **kwargs)
            handles.append(conn)
            return conn

        try:
            with patch.object(sqlite3, "connect", tracked):
                run_regression.make_baseline(ROOT)
                verify.backup(os.environ["VPC_IPAM_DB"], self.home / "copy.db")
            self.assertGreaterEqual(len(handles), 4)
            for conn in handles:
                with self.assertRaises(sqlite3.ProgrammingError):
                    conn.execute("SELECT 1")
        finally:
            for conn in handles:
                conn.close()
