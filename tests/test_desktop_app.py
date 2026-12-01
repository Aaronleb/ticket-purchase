import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock, patch

import desktop_app


class DesktopAppTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.template = self.root / "template"
        self.template.mkdir()
        (self.template / "driver.txt").write_text("bundled", encoding="utf-8")
        self.manifest = self.template / "node_modules" / ".cache" / "appium" / "extensions.yaml"
        self.manifest.parent.mkdir(parents=True)
        self.manifest.write_text(
            "drivers:\n  uiautomator2:\n    pkgName: appium-uiautomator2-driver\n"
            "    installPath: /build/runtime/node_modules/appium-uiautomator2-driver\n",
            encoding="utf-8",
        )
        self.destination = self.root / "data" / "appium-home"

    def tearDown(self):
        self.temporary.cleanup()

    def test_prepare_appium_home_copies_writable_template(self):
        desktop_app.prepare_appium_home(self.template, self.destination)
        self.assertEqual((self.destination / "driver.txt").read_text(encoding="utf-8"), "bundled")
        self.assertEqual(
            (self.destination / ".damai-app-version").read_text(encoding="utf-8").strip(),
            desktop_app.APP_VERSION,
        )
        manifest = (self.destination / "node_modules" / ".cache" / "appium" / "extensions.yaml").read_text(encoding="utf-8")
        install_line = next(
            line for line in manifest.splitlines() if line.strip().startswith("installPath:")
        )
        install_path = json.loads(install_line.split(":", 1)[1].strip())
        self.assertEqual(
            install_path,
            str(self.destination / "node_modules" / "appium-uiautomator2-driver"),
        )
        self.assertNotIn("/build/runtime", manifest)

    def test_prepare_appium_home_reuses_matching_version(self):
        desktop_app.prepare_appium_home(self.template, self.destination)
        marker = self.destination / "local-write"
        marker.write_text("keep", encoding="utf-8")
        desktop_app.prepare_appium_home(self.template, self.destination)
        self.assertEqual(marker.read_text(encoding="utf-8"), "keep")

    def test_prepare_appium_home_recopies_when_manifest_missing(self):
        desktop_app.prepare_appium_home(self.template, self.destination)
        manifest = (
            self.destination
            / "node_modules"
            / ".cache"
            / "appium"
            / "extensions.yaml"
        )
        manifest.unlink()
        desktop_app.prepare_appium_home(self.template, self.destination)
        self.assertTrue(manifest.is_file())

    def test_runtime_environment_points_appium_to_bundled_adb(self):
        node = self.root / "runtime" / "node" / "bin" / "node"
        adb = self.root / "runtime" / "android-platform-tools" / "adb"
        with patch.dict(desktop_app.os.environ, {"PATH": "/usr/bin"}, clear=True):
            desktop_app.configure_runtime_environment(node, adb)
            self.assertEqual(desktop_app.os.environ["ANDROID_HOME"], str(adb.parent))
            self.assertEqual(desktop_app.os.environ["ANDROID_SDK_ROOT"], str(adb.parent))
            self.assertEqual(
                desktop_app.os.environ["PATH"],
                desktop_app.os.pathsep.join(
                    [str(node.parent), str(adb.parent), "/usr/bin"]
                ),
            )

    def test_runtime_binary_paths_use_windows_layout(self):
        with patch.object(desktop_app, "IS_WINDOWS", True):
            node, adb = desktop_app.runtime_binary_paths(self.root)
        self.assertEqual(node, self.root / "node" / "node.exe")
        self.assertEqual(adb, self.root / "android-platform-tools" / "adb.exe")

    def test_runtime_binary_paths_use_posix_layout(self):
        with patch.object(desktop_app, "IS_WINDOWS", False):
            node, adb = desktop_app.runtime_binary_paths(self.root)
        self.assertEqual(node, self.root / "node" / "bin" / "node")
        self.assertEqual(adb, self.root / "android-platform-tools" / "adb")

    def test_windows_data_root_uses_local_appdata(self):
        with (
            patch.object(desktop_app, "IS_WINDOWS", True),
            patch.dict(desktop_app.os.environ, {"LOCALAPPDATA": "/local/appdata"}, clear=True),
        ):
            self.assertEqual(
                desktop_app.default_data_root(),
                Path("/local/appdata") / "DamaiAndroid",
            )

    def test_bundled_webview_runtime_is_used_on_windows(self):
        runtime = self.root / "runtime" / "webview2"
        runtime.mkdir(parents=True)
        (runtime / "msedgewebview2.exe").write_text("", encoding="utf-8")
        webview = ModuleType("webview")
        webview.settings = {}
        with patch.object(desktop_app, "IS_WINDOWS", True):
            path = desktop_app.configure_bundled_webview(webview, self.root)
        self.assertEqual(path, str(runtime))
        self.assertEqual(webview.settings["WEBVIEW2_RUNTIME_PATH"], str(runtime))

    def test_self_check_reports_missing_runtime(self):
        with patch("builtins.print") as printer:
            code = desktop_app.run_self_check(self.root)
        self.assertEqual(code, 1)
        payload = json.loads(printer.call_args.args[0])
        details = {item["name"]: item["ok"] for item in payload["checks"]}
        self.assertFalse(payload["ok"])
        self.assertFalse(details["node"])
        self.assertFalse(details["adb"])

    def test_web_mode_worker_command_includes_entry_script_and_resources(self):
        with (
            patch.object(desktop_app.sys, "executable", "/python"),
            patch.object(desktop_app.sys, "frozen", False, create=True),
        ):
            self.assertEqual(
                desktop_app.android_worker_command(self.root),
                [
                    "/python",
                    str(Path(desktop_app.__file__).resolve()),
                    "--android-worker",
                    "--resources",
                    str(self.root),
                ],
            )

    def test_web_worker_adds_bundled_project_to_import_path(self):
        with (
            patch.object(desktop_app.sys, "path", []),
            patch.object(desktop_app.sys, "frozen", False, create=True),
            patch("desktop_app.run_android_worker", return_value=0),
        ):
            result = desktop_app.main(["--android-worker", "--resources", str(self.root)])
            self.assertEqual(result, 0)
            self.assertEqual(desktop_app.sys.path, [str(self.root.resolve() / "runtime" / "ticket-purchase")])

    def test_packaged_worker_command_uses_application_executable(self):
        with (
            patch.object(desktop_app.sys, "executable", "/Applications/DamaiAndroid"),
            patch.object(desktop_app.sys, "frozen", True, create=True),
        ):
            self.assertEqual(
                desktop_app.android_worker_command(self.root),
                ["/Applications/DamaiAndroid", "--android-worker"],
            )

    def test_worker_returns_nonzero_when_grabbing_fails(self):
        package = ModuleType("damai_appium")
        module = ModuleType("damai_appium.damai_app_v2")
        bot = MagicMock()
        bot.run_with_retry.return_value = False
        module.DamaiBot = MagicMock(return_value=bot)
        with patch.dict(sys.modules, {"damai_appium": package, "damai_appium.damai_app_v2": module}):
            self.assertEqual(desktop_app.run_android_worker(), 1)
        bot.run_with_retry.assert_called_once_with(max_retries=3)

    def test_window_mode_displays_console_and_stops_server_on_close(self):
        server = MagicMock()
        window = MagicMock()
        window.width = 1280
        window.height = 800
        window.x = 40
        window.y = 60
        webview = ModuleType("webview")
        webview.create_window = MagicMock(return_value=window)
        webview.start = MagicMock()
        data_root = self.root / "window-data"
        with patch("desktop_app.signal.signal"), patch("desktop_app.install_native_quit_handler") as quit_handler, patch("desktop_app.install_window_close_guard") as close_guard, patch("desktop_app.resolve_app_icon", return_value=None):
            desktop_app.run_console(
                server,
                "http://127.0.0.1:8765",
                True,
                webview,
                data_root=data_root,
            )
        webview.create_window.assert_called_once_with(
            desktop_app.window_title(),
            "http://127.0.0.1:8765",
            width=1200,
            height=820,
            min_size=(960, 680),
        )
        close_guard.assert_called_once_with(window)
        if desktop_app.IS_WINDOWS:
            webview.start.assert_called_once_with()
            quit_handler.assert_not_called()
        else:
            webview.start.assert_called_once_with(quit_handler, (window,))
        server.serve_forever.assert_called_once_with()
        server.shutdown.assert_called_once_with()
        saved = json.loads((data_root / "window.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["width"], 1280)
        self.assertEqual(saved["height"], 800)
        self.assertEqual(saved["x"], 40)
        self.assertEqual(saved["y"], 60)

    def test_load_window_geometry_reads_saved_state(self):
        data_root = self.root / "geometry"
        data_root.mkdir()
        (data_root / "window.json").write_text(
            json.dumps({"width": 1400, "height": 900, "x": 12, "y": 34}),
            encoding="utf-8",
        )
        geometry = desktop_app.load_window_geometry(data_root)
        self.assertEqual(geometry["width"], 1400)
        self.assertEqual(geometry["height"], 900)
        self.assertEqual(geometry["x"], 12)
        self.assertEqual(geometry["y"], 34)

    def test_window_start_failure_stops_server(self):
        server = MagicMock()
        webview = ModuleType("webview")
        webview.create_window = MagicMock(return_value=MagicMock())
        webview.start = MagicMock(side_effect=RuntimeError("window failed"))
        with patch("desktop_app.signal.signal"), patch("desktop_app.install_native_quit_handler"), patch("desktop_app.install_window_close_guard"):
            with self.assertRaisesRegex(RuntimeError, "window failed"):
                desktop_app.run_console(server, "http://127.0.0.1:8765", True, webview)
        server.shutdown.assert_called_once_with()

    def test_close_guard_defers_exit_until_page_is_loaded(self):
        class ClosingEvent:
            def __iadd__(self, callback):
                self.callback = callback
                return self

        closing = ClosingEvent()
        window = MagicMock()
        window.events.closing = closing
        window.events.loaded.is_set.return_value = False
        window._damai_close_pending = False
        thread = MagicMock()
        with patch("desktop_app.threading.Thread", return_value=thread) as thread_type:
            desktop_app.install_window_close_guard(window)
            self.assertFalse(closing.callback())
            self.assertFalse(closing.callback())
        thread_type.assert_called_once()
        self.assertTrue(thread_type.call_args.kwargs["daemon"])
        thread.start.assert_called_once_with()
        thread_type.call_args.kwargs["target"]()
        window.events.loaded.wait.assert_called_once_with()
        window.destroy.assert_called_once_with()
        window.events.loaded.is_set.return_value = True
        self.assertTrue(closing.callback())

    def test_native_quit_closes_window_before_termination(self):
        window = MagicMock()
        application = MagicMock()
        appkit = ModuleType("AppKit")
        appkit.NSTerminateCancel = 0
        appkit.NSApplication = MagicMock()
        appkit.NSApplication.sharedApplication.return_value = application

        class Delegate:
            @classmethod
            def alloc(cls):
                return cls()

            def init(self):
                return self

        appkit.NSObject = Delegate
        with patch.dict(sys.modules, {"AppKit": appkit}):
            delegate = desktop_app.install_native_quit_handler(window)
        with patch("desktop_app.request_window_close") as close_window:
            self.assertEqual(delegate.applicationShouldTerminate_(application), 0)
        close_window.assert_called_once_with(window)
        application.setDelegate_.assert_called_once_with(delegate)

    def test_headless_mode_does_not_create_window(self):
        server = MagicMock()
        webview = ModuleType("webview")
        webview.create_window = MagicMock()
        with patch("desktop_app.signal.signal"):
            desktop_app.run_console(server, "http://127.0.0.1:8765", False, webview)
        server.serve_forever.assert_called_once_with()
        webview.create_window.assert_not_called()

    def test_no_window_alias_is_supported(self):
        args = desktop_app.build_parser().parse_args(["--no-window"])
        self.assertTrue(args.no_window)


if __name__ == "__main__":
    unittest.main()
