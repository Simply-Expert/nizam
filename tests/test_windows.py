"""Windows support: the Windows code paths, exercised here by pretending to be Windows,
and the real system calls, run only on Windows."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fixtures as fx
from nizam import cli, osdep, routines as R, terminal as T, winapp
from nizam.providers import claude

NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
ON_WINDOWS = sys.platform == "win32"


def _routine(schedule: str) -> R.Routine:
    root = Path(tempfile.mkdtemp())
    (root / "CLAUDE.md").write_text("agent")
    (root / "routines").mkdir()
    f = root / "routines" / "digest.md"
    f.write_text(f"---\nschedule: {schedule}\n---\nWrite the digest.\n")
    return R.load(f)


class TaskScheduler(unittest.TestCase):
    def triggers(self, schedule: str) -> list:
        xml = R.task_xml(_routine(schedule)).encode("utf-16")
        return ET.fromstring(xml).findall("t:Triggers/t:CalendarTrigger", NS)

    def test_each_kind_of_schedule_becomes_a_trigger_task_scheduler_reads(self):
        daily, = self.triggers("daily 09:30")
        self.assertEqual(daily.find("t:StartBoundary", NS).text, "2000-01-01T09:30:00")
        self.assertIsNotNone(daily.find("t:ScheduleByDay", NS))
        week = self.triggers("mon, fri 08:05")
        self.assertEqual([[d.tag.split("}")[1] for d in t.find("t:ScheduleByWeek/t:DaysOfWeek", NS)] for t in week],
                         [["Monday"], ["Friday"]])
        month, = self.triggers("monthly 15 07:00")
        self.assertEqual(month.find("t:ScheduleByMonth/t:DaysOfMonth/t:Day", NS).text, "15")
        self.assertEqual(len(month.find("t:ScheduleByMonth/t:Months", NS)), 12)
        hourly, = self.triggers("hourly :15")
        self.assertEqual(hourly.find("t:Repetition/t:Interval", NS).text, "PT1H")
        self.assertEqual(hourly.find("t:StartBoundary", NS).text, "2000-01-01T00:15:00")

    def test_the_task_runs_this_routine_through_nizam_and_catches_up_after_sleep(self):
        r = _routine("daily 09:30")
        task = ET.fromstring(R.task_xml(r).encode("utf-16"))
        args = task.find("t:Actions/t:Exec/t:Arguments", NS).text
        self.assertIn("-m nizam run", args)
        self.assertIn(str(r.path), args)
        self.assertTrue(args.endswith("--scheduled"))
        self.assertEqual(task.find("t:Settings/t:StartWhenAvailable", NS).text, "true")
        self.assertEqual(task.find("t:Settings/t:DisallowStartIfOnBatteries", NS).text, "false")

    def test_sync_registers_then_removes_the_task(self):
        r = _routine("daily 09:30")
        calls = []

        def schtasks(*args):
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, "", "")

        with mock.patch.object(R.osdep, "WINDOWS", True), mock.patch.object(R, "_schtasks", schtasks), \
                mock.patch.object(R, "ROUTINES_DIR", r.agent_root / ".nizam"), \
                mock.patch.object(R, "SCHEDULES", r.agent_root / ".nizam" / "schedules"):
            msgs = R.sync([r.agent_root])
            self.assertTrue(msgs[0].startswith("✓ digest"), msgs)
            self.assertEqual((calls[0][0], calls[0][2]), ("/Create", f"Nizam\\{r.label}"))
            self.assertEqual(R.install_state(r, R.installed()), "scheduled")
            self.assertEqual(R.sync([r.agent_root]), ["· digest: scheduled"])
            r.path.unlink()
            R.sync([r.agent_root])
            self.assertEqual(calls[-1][:3], ("/Delete", "/TN", f"Nizam\\{r.label}"))
            self.assertEqual(R.installed(), {})

    def test_a_refused_task_is_reported_and_not_recorded(self):
        r = _routine("daily 09:30")
        refused = lambda *a: subprocess.CompletedProcess(a, 1, "", "ERROR: Access is denied.")
        with mock.patch.object(R.osdep, "WINDOWS", True), mock.patch.object(R, "_schtasks", refused), \
                mock.patch.object(R, "ROUTINES_DIR", r.agent_root / ".nizam"), \
                mock.patch.object(R, "SCHEDULES", r.agent_root / ".nizam" / "schedules"):
            msgs = R.sync([r.agent_root])
            self.assertEqual(R.installed(), {})
        self.assertEqual(msgs, ["! digest: daily 09:30 — schtasks: ERROR: Access is denied."])


class Hooks(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        (self.home / ".claude").mkdir()
        for p in fx.point_at(self.home):
            p.start()
            self.addCleanup(p.stop)

    def test_hook_commands_use_forward_slashes_for_git_bash_and_stay_recognisable(self):
        hook = Path("C:/Users/Sam Lee/.nizam/src/nizam/hook.py")
        with mock.patch.object(claude, "WINDOWS", True), mock.patch.object(claude, "HOOK_SCRIPT", hook), \
                mock.patch.object(claude.sys, "executable", "C:/Program Files/Python313/python.exe"), \
                contextlib.redirect_stdout(io.StringIO()):
            cli.install_hooks()
            d = json.loads((self.home / ".claude" / "settings.json").read_text())
            cmd = d["hooks"]["Stop"][0]["hooks"][0]["command"]
            self.assertEqual(cmd, "'C:/Program Files/Python313/python.exe' "
                                  "'C:/Users/Sam Lee/.nizam/src/nizam/hook.py' claude")
            ok, lines = claude.Claude().doctor()
            self.assertIn(f"hooks installed: {len(claude.HOOK_EVENTS)}/{len(claude.HOOK_EVENTS)}", lines)


class Console(unittest.TestCase):
    def start(self, prompt, **kw):
        with mock.patch.object(T.osdep, "WINDOWS", True), \
                mock.patch.object(T.shutil, "which", return_value=r"C:\Users\sam\.local\bin\claude.exe"), \
                mock.patch.object(T.subprocess, "Popen") as popen:
            sid = T.start(r"C:\work\acme", prompt, "plan", **kw)
        return sid, popen

    def test_a_new_session_gets_the_prompt_exactly_as_written(self):
        prompt = 'Fix the "50%" bug & ship it\nthen tell me; it\'s ^urgent^'
        sid, popen = self.start(prompt)
        argv = popen.call_args.args[0]
        self.assertEqual(argv, [r"C:\Users\sam\.local\bin\claude.exe", "--session-id", sid,
                                "--permission-mode", "plan", prompt])
        self.assertEqual(popen.call_args.kwargs["cwd"], r"C:\work\acme")
        self.assertTrue(popen.call_args.kwargs["creationflags"] & osdep.CREATE_NEW_CONSOLE)

    def test_paste_only_puts_the_command_on_the_clipboard(self):
        _, popen = self.start("it's done", paste_only=True)
        argv = popen.call_args.args[0]
        self.assertEqual(argv[0], "powershell.exe")
        literal = argv[-1].split("Set-Clipboard -Value '", 1)[1].split("'; Write-Host", 1)[0]
        line = literal.replace("''", "'")
        self.assertTrue(line.startswith("& 'claude' '--session-id' "))
        self.assertTrue(line.endswith("'--permission-mode' 'plan' 'it''s done'"))

    def test_resume_starts_the_cli_in_the_sessions_folder(self):
        with mock.patch.object(T.osdep, "WINDOWS", True), \
                mock.patch.object(T.shutil, "which", return_value="claude.exe"), \
                mock.patch.object(T.subprocess, "Popen") as popen:
            self.assertTrue(T.resume("0b9f7c2e-1111-2222-3333-444455556666", r"C:\work\acme"))
        self.assertEqual(popen.call_args.args[0], ["claude.exe", "--resume", "0b9f7c2e-1111-2222-3333-444455556666"])
        self.assertEqual(popen.call_args.kwargs["cwd"], r"C:\work\acme")

    def test_no_cli_found_opens_nothing(self):
        with mock.patch.object(T.osdep, "WINDOWS", True), mock.patch.object(T.shutil, "which", return_value=None), \
                mock.patch.object(T.subprocess, "Popen") as popen:
            self.assertIsNone(T.start(r"C:\work", "hi"))
        popen.assert_not_called()

    def test_a_session_under_the_claude_app_is_a_desktop_one(self):
        with mock.patch.object(T.osdep, "WINDOWS", True), \
                mock.patch.object(T.osdep, "ancestors", return_value=[(9, "claude.exe"), (8, "claude.exe")]):
            self.assertEqual(T.session_host(9)["kind"], "desktop")
        with mock.patch.object(T.osdep, "WINDOWS", True), \
                mock.patch.object(T.osdep, "ancestors", return_value=[(9, "claude.exe"), (8, "pwsh.exe")]):
            self.assertEqual(T.session_host(9)["kind"], "terminal")


class NpmShim(unittest.TestCase):
    def test_an_npm_claude_cmd_starts_its_node_script_so_no_shell_reads_the_prompt(self):
        npm = Path(tempfile.mkdtemp())
        (npm / "claude.cmd").write_text("@node ...")
        script = npm / "node_modules" / "@anthropic-ai" / "claude-code" / "cli.js"
        script.parent.mkdir(parents=True)
        script.write_text("")
        (npm / "node.exe").write_text("")
        with mock.patch.object(osdep, "WINDOWS", True):
            self.assertEqual(osdep.cli_argv(str(npm / "claude.cmd")), [str(npm / "node.exe"), str(script)])
            self.assertEqual(osdep.cli_argv(r"C:\Users\sam\.local\bin\claude.exe"), [r"C:\Users\sam\.local\bin\claude.exe"])
        with mock.patch.object(osdep, "WINDOWS", False):
            self.assertEqual(osdep.cli_argv(str(npm / "claude.cmd")), [str(npm / "claude.cmd")])


class Toast(unittest.TestCase):
    def test_text_and_link_are_escaped(self):
        xml = winapp.toast_xml('Acme <ops> & "billing"', "Needs you · it's late", "http://127.0.0.1:7331/?select=a&b")
        root = ET.fromstring(xml)
        self.assertEqual(root.get("launch"), "http://127.0.0.1:7331/?select=a&b")
        self.assertEqual([t.text for t in root.iter("text")], ['Acme <ops> & "billing"', "Needs you · it's late"])

    def test_session_text_never_reaches_the_script(self):
        with mock.patch.object(winapp.subprocess, "Popen") as popen:
            winapp.notify("x\n'@\nRemove-Item C:\\ -Recurse\x1b", "b", "http://127.0.0.1:7331/")
        script = __import__("base64").b64decode(popen.call_args.args[0][-1]).decode("utf-16-le")
        self.assertNotIn("Remove-Item", script)
        xml = __import__("base64").b64decode(popen.call_args.kwargs["env"]["NIZAM_TOAST"]).decode()
        self.assertEqual(next(ET.fromstring(xml).iter("text")).text, "x '@ Remove-Item C:\\ -Recurse")


@unittest.skipUnless(ON_WINDOWS, "real Windows system calls")
class RealWindows(unittest.TestCase):
    def test_pid_alive_never_signals(self):
        self.assertTrue(osdep.pid_alive(os.getpid()))
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        self.assertFalse(osdep.pid_alive(p.pid))

    def test_process_info_and_parents(self):
        self.assertTrue(osdep.proc_info(os.getpid())["command"].lower().startswith("python"))
        self.assertEqual(osdep.ancestors(os.getpid())[0][0], os.getpid())

    def test_lock_excludes_a_second_handle_but_not_readers(self):
        f = Path(tempfile.mkdtemp()) / "events.jsonl"
        f.write_text("x\n")
        with open(f, "a") as a, open(f, "a") as b:
            osdep.lock(a)
            self.assertFalse(osdep.try_lock(b))
            self.assertEqual(f.read_text(), "x\n")
            osdep.unlock(a)
            self.assertTrue(osdep.try_lock(b))

    def test_a_process_tree_is_ended(self):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], **osdep.BACKGROUND)
        osdep.signal_group(p.pid, force=True)
        self.assertIsNotNone(p.wait(timeout=10))
        self.assertRaises(ProcessLookupError, osdep.signal_group, p.pid)

    def test_idle_time_is_known(self):
        self.assertIsNotNone(osdep.idle_secs())


@unittest.skipIf(ON_WINDOWS, "the macOS side of the same calls")
class RealPosix(unittest.TestCase):
    def test_lock_excludes_a_second_handle(self):
        f = Path(tempfile.mkdtemp()) / "lock"
        with open(f, "w") as a, open(f, "w") as b:
            osdep.lock(a)
            self.assertFalse(osdep.try_lock(b))
            osdep.unlock(a)
            self.assertTrue(osdep.try_lock(b))

    def test_pid_alive(self):
        self.assertTrue(osdep.pid_alive(os.getpid()))
        self.assertFalse(osdep.pid_alive(fx.dead_pid()))


if __name__ == "__main__":
    unittest.main()
