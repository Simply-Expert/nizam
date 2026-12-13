import sys
import plistlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import fixtures  # noqa: F401  (puts the repo on sys.path)
from nizam import launch as L


@unittest.skipIf(sys.platform == "win32", "launchd login items are macOS's; Windows' Run key is covered end to end")
class Login(unittest.TestCase):
    def setUp(self):
        self.plist = Path(tempfile.mkdtemp()) / "co.nizam.app.plist"
        self.patch = mock.patch.object(L, "LAUNCH_AGENT", str(self.plist))
        self.patch.start()
        L.set_login(True)

    def tearDown(self):
        self.patch.stop()

    def test_a_crash_brings_the_app_back_but_quit_does_not(self):
        with open(self.plist, "rb") as f:
            self.assertEqual(plistlib.load(f)["KeepAlive"], {"SuccessfulExit": False})

    def test_the_login_item_starts_nizam_app_itself_so_permissions_are_nizams(self):
        exe = Path(tempfile.mkdtemp()) / "Nizam"
        exe.touch()
        with mock.patch.object(L, "APP_EXE", exe):
            L.set_login(True)
        with open(self.plist, "rb") as f:
            plist = plistlib.load(f)
        self.assertEqual(plist["ProgramArguments"][0], str(exe))
        self.assertEqual(plist["EnvironmentVariables"], {"__PYVENV_LAUNCHER__": str(L.VENV_PYTHON)})

    def test_without_nizam_app_the_login_item_starts_the_venv(self):
        with mock.patch.object(L, "APP_EXE", Path(tempfile.mkdtemp()) / "missing"):
            L.set_login(True)
        with open(self.plist, "rb") as f:
            plist = plistlib.load(f)
        self.assertEqual(plist["ProgramArguments"][0], str(L.VENV_PYTHON))
        self.assertNotIn("EnvironmentVariables", plist)

    def test_launchd_is_left_alone_while_an_app_runs(self):
        with mock.patch.object(L, "app_running", lambda: True), mock.patch.object(L.subprocess, "run") as run:
            self.assertFalse(L.start_with_launchd())
        run.assert_not_called()

    def test_the_login_item_is_reloaded_then_started(self):
        ok = mock.Mock(returncode=0)
        with mock.patch.object(L, "app_running", lambda: False), \
             mock.patch.object(L.subprocess, "run", return_value=ok) as run:
            self.assertTrue(L.start_with_launchd())
        self.assertEqual([c.args[0][1] for c in run.call_args_list], ["bootout", "bootstrap"])

    def test_turning_login_off_does_not_quit_the_running_app(self):
        with mock.patch.object(L.subprocess, "run") as run:
            L.set_login(False)
        run.assert_not_called()
        self.assertFalse(L.login_enabled())


@unittest.skipIf(sys.platform == "win32", "Homebrew framework libraries are macOS's")
class StableLib(unittest.TestCase):
    def test_a_homebrew_keg_path_becomes_its_opt_path(self):
        root = Path(tempfile.mkdtemp())
        stable = root / "opt/python@3.15/Frameworks/Python.framework/Versions/3.15/Python"
        stable.parent.mkdir(parents=True)
        stable.touch()
        keg = f"{root}/Cellar/python@3.15/3.15.0/Frameworks/Python.framework/Versions/3.15/Python"
        self.assertEqual(L._stable_lib(keg), str(stable))

    def test_other_paths_stay(self):
        path = "/Library/Frameworks/Python.framework/Versions/3.15/Python"
        self.assertEqual(L._stable_lib(path), path)
        missing = "/nowhere/Cellar/python@3.15/3.15.0/Frameworks/Python.framework/Versions/3.15/Python"
        self.assertEqual(L._stable_lib(missing), missing)


@unittest.skipIf(sys.platform == "win32", "the app bundle is macOS's")
class Running(unittest.TestCase):
    def setUp(self):
        self.pid = Path(tempfile.mkdtemp()) / "app.pid"
        self.pid.write_text("1061")
        self.patch = mock.patch.object(L, "PID_FILE", self.pid)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()

    def _ps(self, command):
        return mock.patch.object(L.subprocess, "run", return_value=mock.Mock(stdout=command))

    def test_a_stale_pid_reused_by_another_process_after_a_reboot_is_not_nizam(self):
        with mock.patch.object(L, "pid_alive", lambda p: True), self._ps("/System/.../csnameddatad\n"):
            self.assertFalse(L.app_running())

    def test_the_app_bundle_process_counts_as_running(self):
        with mock.patch.object(L, "pid_alive", lambda p: True), \
             self._ps("/Users/x/.nizam/Nizam.app/Contents/MacOS/Nizam -m nizam app\n"):
            self.assertTrue(L.app_running())


if __name__ == "__main__":
    unittest.main()
