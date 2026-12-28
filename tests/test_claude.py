"""What Nizam reads from, writes to and runs of Claude Code."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import fixtures as fx
from nizam import cli, osdep, providers, routines, runner, terminal

SID = "22222222-2222-4222-8222-222222222222"
REPO = Path(__file__).resolve().parents[1]


class Case(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp()).resolve()
        self.cwd = str(self.home / "work")
        self.now = time.time()
        for p in fx.point_at(self.home):
            p.start()
            self.addCleanup(p.stop)


class Transcripts(Case):
    def read(self, entries):
        return fx.read_transcript(fx.write_transcript(self.home, SID, self.cwd, entries))

    def test_fields(self):
        t0 = self.now - 100
        t = self.read([
            fx.user("first", t0, self.cwd),
            fx.assistant("thinking aloud", t0 + 1, self.cwd, tools=("Bash",)),
            fx.user([{"type": "tool_result", "content": "ok"}], t0 + 2, self.cwd),
            fx.assistant("answer", t0 + 3, self.cwd),
            fx.user([{"type": "text", "text": "second"}, {"type": "text", "text": "line"}], t0 + 4, self.cwd),
            fx.assistant("", t0 + 5, self.cwd, tools=("Read", "AskUserQuestion")),
            {"type": "ai-title", "aiTitle": "Titled"},
        ])
        self.assertEqual((t.session_id, t.cwd, t.entries), (SID, self.cwd, 6))
        self.assertEqual((t.first_user_prompt, t.last_user_prompt), ("first", "second\nline"))
        self.assertEqual((t.last_role, t.last_assistant_text, t.last_assistant_tools),
                         ("assistant", "answer", ["Read", "AskUserQuestion"]))
        self.assertEqual(t.custom_title, "Titled")
        self.assertAlmostEqual(t.first_ts, t0, places=3)
        self.assertAlmostEqual(t.last_ts, t0 + 5, places=3)

    def test_system_noise_is_not_a_prompt(self):
        t0 = self.now - 100
        t = self.read([
            fx.user("real", t0, self.cwd),
            fx.assistant("ok", t0 + 1, self.cwd),
            fx.user("<command-name>/clear</command-name>", t0 + 2, self.cwd),
            fx.user("<system-reminder>x</system-reminder>", t0 + 3, self.cwd),
            fx.user("<local-command-stdout></local-command-stdout>", t0 + 4, self.cwd),
            fx.user("<task-notification>x</task-notification>", t0 + 5, self.cwd),
            fx.user("[Image: source: /tmp/a.png]", t0 + 6, self.cwd),
        ])
        self.assertEqual((t.last_user_prompt, t.last_role), ("real", "assistant"))

    def test_sidechains_are_skipped(self):
        t0 = self.now - 100
        t = self.read([fx.user("main", t0, self.cwd), fx.assistant("main reply", t0 + 1, self.cwd),
                       fx.user("sub", t0 + 2, self.cwd, isSidechain=True),
                       fx.assistant("sub reply", t0 + 3, self.cwd, isSidechain=True)])
        self.assertEqual((t.entries, t.last_user_prompt, t.last_assistant_text), (2, "main", "main reply"))

    def test_no_cwd_means_no_transcript(self):
        self.assertIsNone(self.read([{"type": "summary", "summary": "s"}, {"not": "an entry"}]))

    def test_large_files_are_read_head_and_tail(self):
        t0 = self.now - 5000
        filler = "x" * 2000
        entries = [fx.user("the first prompt", t0, self.cwd)]
        entries += [fx.assistant(f"{i} {filler}", t0 + i, self.cwd) for i in range(1, 400)]
        entries += [fx.user("the last prompt", t0 + 400, self.cwd), fx.assistant("the end", t0 + 401, self.cwd)]
        t = self.read(entries)
        self.assertLess(t.entries, len(entries))
        self.assertEqual((t.first_user_prompt, t.last_user_prompt, t.last_assistant_text),
                         ("the first prompt", "the last prompt", "the end"))

    def test_a_screenshot_bigger_than_the_tail_does_not_hide_the_session(self):
        t0 = self.now - 100
        t = self.read([
            fx.user("the first prompt", t0, self.cwd),
            fx.assistant("x" * (70 * 1024), t0 + 1, self.cwd),
            fx.assistant("the reply", t0 + 2, self.cwd, tools=("Read",)),
            fx.user([{"type": "tool_result", "content": "x" * (300 * 1024)}], t0 + 3, self.cwd),
        ])
        self.assertGreaterEqual(t.entries, 2)
        self.assertEqual(t.last_assistant_text, "the reply")
        self.assertAlmostEqual(t.last_ts, t0 + 3, places=3)

    def test_the_preview_survives_a_long_run_of_tool_calls(self):
        t0 = self.now - 1000
        entries = [fx.user("the first prompt", t0, self.cwd), fx.assistant("x" * (70 * 1024), t0 + 1, self.cwd),
                   fx.assistant("the reply", t0 + 2, self.cwd)]
        for i in range(3, 203):
            entries.append(fx.assistant("", t0 + i, self.cwd, tools=("Read",)))
            entries.append(fx.user([{"type": "tool_result", "content": "x" * 2000}], t0 + i, self.cwd))
        t = self.read(entries)
        self.assertEqual((t.last_role, t.last_assistant_text), ("assistant", "the reply"))

    def test_background_work_until_it_reports_back(self):
        t0 = self.now - 100
        t = self.read([
            fx.user("go", t0, self.cwd),
            fx.launched({"backgroundTaskId": "bsh1"}, t0 + 1, self.cwd),
            fx.launched({"backgroundTaskId": "bsh2"}, t0 + 2, self.cwd),
            fx.launched({"isAsync": True, "status": "async_launched", "agentId": "a1"}, t0 + 3, self.cwd),
            fx.launched({"taskId": "mon1", "timeoutMs": 600000, "persistent": False}, t0 + 4, self.cwd),
            fx.launched({"taskId": "wf1"}, t0 + 5, self.cwd),
            fx.launched({"taskId": "mon2", "timeoutMs": 600000, "persistent": False}, t0 + 5, self.cwd),
            fx.notification("bsh1", t0 + 6, self.cwd),
            fx.notification("a1", t0 + 7, self.cwd, status="failed", queued=True),
            fx.notification("mon1", t0 + 8, self.cwd, status=None),
            fx.notification("mon2", t0 + 8, self.cwd, status=None,
                            event="[Monitor expired after 10m with 3 events delivered. Re-arm it if you still need the watch.]"),
            fx.launched({"task_id": "wf1", "message": "Successfully stopped task: wf1"}, t0 + 9, self.cwd),
            fx.assistant("waiting", t0 + 10, self.cwd),
        ])
        self.assertEqual({k: v[0] for k, v in t.background.items()}, {"bsh2": "shell", "mon1": "monitor"})
        self.assertAlmostEqual(t.background["bsh2"][1], t0 + 2, places=3)

    def test_a_launch_far_back_in_a_long_transcript_is_still_tracked(self):
        t0 = self.now - 5000
        filler = "x" * 2000
        entries = [fx.user("go", t0, self.cwd), fx.launched({"backgroundTaskId": "early"}, t0 + 1, self.cwd),
                   fx.launched({"backgroundTaskId": "ended"}, t0 + 1, self.cwd)]
        entries += [fx.assistant(f"{i} {filler}", t0 + i, self.cwd) for i in range(2, 400)]
        entries += [fx.notification("ended", t0 + 400, self.cwd)]
        entries += [fx.assistant(f"{i} {filler}", t0 + i, self.cwd) for i in range(401, 600)]
        entries += [fx.launched({"backgroundTaskId": "late"}, t0 + 600, self.cwd)]
        self.assertEqual(list(self.read(entries).background), ["early", "late"])

    def test_tasks_follow_appends_and_rewrites(self):
        t0 = self.now - 100
        path = fx.write_transcript(self.home, SID, self.cwd, [fx.user("go", t0, self.cwd),
                                                               fx.launched({"backgroundTaskId": "b1"}, t0 + 1, self.cwd)])
        self.assertEqual(list(fx.read_transcript(path).background), ["b1"])
        b2 = json.dumps(fx.launched({"backgroundTaskId": "b2"}, t0 + 3, self.cwd)) + "\n"
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(fx.notification("b1", t0 + 2, self.cwd)) + "\n" + b2[:40])
        self.assertEqual(fx.read_transcript(path).background, {})
        with open(path, "a", encoding="utf-8") as f:
            f.write(b2[40:])
        self.assertEqual(list(fx.read_transcript(path).background), ["b2"])
        fx.write_transcript(self.home, SID, self.cwd, [fx.user("go", t0, self.cwd),
                                                       fx.launched({"backgroundTaskId": "b3"}, t0 + 1, self.cwd)])
        self.assertEqual(list(fx.read_transcript(path).background), ["b3"])



class ConversationTail(Case):
    def tail(self, entries, chars=5000):
        fx.write_transcript(self.home, SID, self.cwd, entries)
        return providers.get().conversation_tail(SID, chars)

    def test_turns_read_in_order_with_what_the_session_asks(self):
        t0 = self.now - 100
        ask = fx.assistant("Two ways to do this.", t0 + 2, self.cwd)
        ask["message"]["content"].append({"type": "tool_use", "name": "AskUserQuestion",
                                          "input": {"questions": [{"question": "Rebase or merge?"}]}})
        out = self.tail([fx.user("Ship the fix", t0, self.cwd),
                         fx.user([{"type": "tool_result", "content": "noise"}], t0 + 1, self.cwd),
                         ask])
        self.assertTrue(out.startswith("PERSON:\nShip the fix\n\nCLAUDE:\nTwo ways to do this."))
        self.assertIn("Rebase or merge?", out)
        self.assertNotIn("noise", out)

    def test_side_chains_and_system_noise_are_left_out(self):
        t0 = self.now - 100
        out = self.tail([fx.user("<command-name>/clear</command-name>", t0, self.cwd),
                         fx.assistant("subagent chatter", t0 + 1, self.cwd, isSidechain=True),
                         fx.assistant("Done.", t0 + 2, self.cwd)])
        self.assertEqual(out, "CLAUDE:\nDone.")

    def test_only_the_newest_text_fits(self):
        t0 = self.now - 100
        out = self.tail([fx.user("old " * 500, t0, self.cwd), fx.assistant("newest", t0 + 1, self.cwd)], chars=30)
        self.assertLessEqual(len(out), 30 + 2)
        self.assertTrue(out.endswith("CLAUDE:\nnewest"))

    def test_an_unsafe_id_reads_nothing(self):
        self.assertEqual(providers.get().conversation_tail("../*", 100), "")

class Runtimes(Case):
    def test_status_and_liveness(self):
        fx.write_runtime(self.home, "live", self.cwd, os.getpid(), "busy", updated=self.now - 3)
        fx.write_runtime(self.home, "gone", self.cwd, fx.dead_pid(), "busy")
        rts = fx.read_runtimes()
        live, gone = rts["live"], rts["gone"]
        self.assertEqual((live.pid, live.cwd, live.status, live.alive), (os.getpid(), self.cwd, "busy", True))
        self.assertAlmostEqual(live.updated_at, self.now - 3, places=2)
        self.assertEqual((gone.status, gone.alive), ("exited", False))

    def test_newest_record_wins_and_junk_is_skipped(self):
        fx.write_runtime(self.home, "dup", self.cwd, fx.dead_pid(), updated=self.now - 50)
        fx.write_runtime(self.home, "dup", self.cwd, os.getpid(), updated=self.now - 5)
        d = self.home / ".claude" / "sessions"
        (d / "1.json").write_text("{not json")
        (d / "2.json").write_text(json.dumps({"pid": 2, "cwd": self.cwd}))
        rts = fx.read_runtimes()
        self.assertEqual(list(rts), ["dup"])
        self.assertEqual(rts["dup"].pid, os.getpid())

    def test_a_remote_controlled_session_has_its_phone_link(self):
        fx.write_runtime(self.home, "rc", self.cwd, os.getpid(), bridge="session_01GRe5T6Akmx")
        fx.write_runtime(self.home, "odd", self.cwd, os.getppid(), bridge="session_01/../evil")
        fx.write_runtime(self.home, "plain", self.cwd, fx.dead_pid())
        rts = fx.read_runtimes()
        self.assertEqual(rts["rc"].remote_url, "https://claude.ai/code/session_01GRe5T6Akmx")
        self.assertEqual((rts["odd"].remote_url, rts["plain"].remote_url), (None, None))


class Hooks(Case):
    def settings(self):
        return json.loads((self.home / ".claude" / "settings.json").read_text())

    def ours(self, d):
        return {ev: [g for g in groups if any("nizam/hook.py" in h["command"] for h in g["hooks"])]
                for ev, groups in d["hooks"].items()}

    def test_install_keeps_the_users_own_settings(self):
        f = self.home / ".claude" / "settings.json"
        f.parent.mkdir(parents=True)
        mine = {"type": "command", "command": "say done"}
        original = {"model": "opus", "hooks": {"Stop": [{"hooks": [mine]}]}}
        f.write_text(json.dumps(original))
        with contextlib.redirect_stdout(io.StringIO()):
            cli.install_hooks()
            cli.install_hooks()
        d = self.settings()
        self.assertEqual(d["model"], "opus")
        self.assertEqual(d["hooks"]["Stop"][0], {"hooks": [mine]})
        ours = self.ours(d)
        self.assertEqual({ev: [g.get("matcher") for g in gs] for ev, gs in ours.items()}, {
            "SessionStart": [None], "UserPromptSubmit": [None], "Stop": [None], "SessionEnd": [None],
            "ElicitationResult": [None],
            "Notification": ["permission_prompt|idle_prompt|elicitation_dialog|elicitation_url_dialog|agent_needs_input"],
            "PreToolUse": ["AskUserQuestion|ExitPlanMode"], "PostToolUse": ["AskUserQuestion|ExitPlanMode"]})
        hook = ours["Stop"][0]["hooks"][0]
        self.assertEqual((hook["type"], hook["timeout"], hook["async"]), ("command", 5, True))
        script, provider = hook["command"].split()[-2:]
        self.assertTrue(Path(script).is_file())
        self.assertEqual(provider, "claude")
        self.assertEqual(json.loads(f.with_suffix(".json.bak-nizam").read_text()), original)

        with contextlib.redirect_stdout(io.StringIO()):
            fx.uninstall_hooks()
        self.assertEqual(self.settings(), original)

    def test_install_from_nothing_and_uninstall_to_nothing(self):
        (self.home / ".claude").mkdir()
        with contextlib.redirect_stdout(io.StringIO()):
            cli.install_hooks()
            self.assertEqual(len(self.settings()["hooks"]), 8)
            fx.uninstall_hooks()
        self.assertEqual(self.settings(), {})


class StatusLine(Case):
    def settings(self):
        return json.loads((self.home / ".claude" / "settings.json").read_text())

    def run_line(self, command, payload):
        # Run as Claude Code runs it: in sh, which on Windows is Git Bash.
        return subprocess.run(osdep.shell_argv(command), input=json.dumps(payload), text=True, stdout=subprocess.PIPE,
                              env=fx.home_env(self.home), check=True).stdout

    def test_wraps_the_users_command_and_gives_it_back(self):
        f = self.home / ".claude" / "settings.json"
        f.parent.mkdir(parents=True)
        original = {"statusLine": {"type": "command", "command": "printf 'it is %s' \"$(cat | wc -c | tr -d ' ')\"", "padding": 0}}
        f.write_text(json.dumps(original))
        with contextlib.redirect_stdout(io.StringIO()):
            cli.install_hooks()
            cli.install_hooks()
        sl = self.settings()["statusLine"]
        self.assertEqual(sl["padding"], 0)
        payload = {"rate_limits": {"five_hour": {"used_percentage": 10, "resets_at": 2000},
                                   "seven_day": {"used_percentage": 16, "resets_at": 9000}}}
        self.assertEqual(self.run_line(sl["command"], payload), f"it is {len(json.dumps(payload))}")
        from nizam.providers import get
        self.assertEqual([(l.label, l.used, l.resets_at) for l in get("claude").limits(1000)],
                         [("5-hour", 10.0, 2000), ("Weekly", 16.0, 9000)])
        self.assertEqual([(l.label, l.used, l.resets_at) for l in get("claude").limits(3000)],
                         [("5-hour", 0.0, None), ("Weekly", 16.0, 9000)])
        with contextlib.redirect_stdout(io.StringIO()):
            fx.uninstall_hooks()
        self.assertEqual(self.settings(), original)

    def test_no_limits_reported_writes_nothing(self):
        (self.home / ".claude").mkdir()
        with contextlib.redirect_stdout(io.StringIO()):
            cli.install_hooks()
        self.assertEqual(self.run_line(self.settings()["statusLine"]["command"], {"model": {}}), "")
        from nizam.providers import get
        self.assertEqual(get("claude").limits(1000), [])


class UsageRows(Case):
    WEEK = "2026-11-19T16:00:00.512135+00:00"
    ROWS = [{"kind": "weekly_all", "group": "weekly", "percent": 59, "resets_at": WEEK, "scope": None,
             "severity": "normal", "is_active": False},
            {"kind": "weekly_scoped", "group": "weekly", "percent": 85, "resets_at": WEEK,
             "scope": {"model": {"display_name": "Fable"}, "surface": None}, "severity": "warning", "is_active": True}]

    def setUp(self):
        super().setUp()
        from nizam.providers.claude import Claude
        self.p = Claude()
        self.nizam = self.home / ".nizam"

    def write(self, name, d):
        (self.nizam / name).write_text(json.dumps(d))

    def line(self, ts, used=61):
        self.write("usage-claude.json", {"ts": ts, "rate_limits": {"seven_day": {"used_percentage": used, "resets_at": 1795104000}}})

    def rows(self, ts, rows=ROWS):
        self.write("usage-claude-rows.json", {"ts": ts, "limits": rows})

    def view(self, now=1794000000):
        return [(l.label, l.used, l.seen_at) for l in self.p.limits(now)]

    def test_per_model_rows_show_beside_the_status_line(self):
        self.rows(100)
        self.line(50)
        self.assertEqual(self.view(), [("Weekly", 59.0, 100), ("Weekly (Fable)", 85.0, 100)])
        self.line(200)
        self.assertEqual(self.view(), [("Weekly", 61.0, 200), ("Weekly (Fable)", 85.0, 100)])
        week = self.p.limits(1794000000)[1]
        self.assertEqual((week.resets_at, week.window_secs), (1795104000.512135, 7 * 86400.0))

    def test_a_window_only_the_newer_status_line_reports_still_shows(self):
        self.rows(100)
        self.write("usage-claude.json", {"ts": 200, "rate_limits": {"five_hour": {"used_percentage": 12, "resets_at": 1794009000}}})
        self.assertEqual(self.view()[0], ("5-hour", 12.0, 200))
        self.rows(300)
        self.assertEqual([v[0] for v in self.view()], ["Weekly", "Weekly (Fable)"])

    def test_rolled_over_rows_read_empty_and_junk_is_skipped(self):
        self.rows(100, self.ROWS + [{"kind": "x"}, "junk"])
        self.assertEqual([(l.used, l.resets_at) for l in self.p.limits(1796000000)], [(0.0, None), (0.0, None)])

    def test_polls_only_after_use_and_at_most_every_fifteen_minutes(self):
        self.assertFalse(self.p.claim_usage_poll(10_000))
        self.line(9_000)
        self.assertTrue(self.p.claim_usage_poll(10_000))
        self.assertFalse(self.p.claim_usage_poll(10_001))
        self.rows(10_002)
        self.line(10_500)
        self.assertFalse(self.p.claim_usage_poll(10_600))
        self.assertTrue(self.p.claim_usage_poll(10_002 + 15 * 60))
        self.rows(20_000)
        self.assertFalse(self.p.claim_usage_poll(30_000))

    def test_poll_asks_usage_quietly_and_keeps_its_rows(self):
        args = self.home / "args"
        report = json.dumps({"type": "assistant", "usage_report": {"rate_limits": {"limits": self.ROWS}}})
        exe = fx.fake_cli(self, self.home / "bin", "claude",
                          f"import sys\nopen({str(args)!r}, 'w').write('\\n'.join(sys.argv[1:]))\n"
                          f"print('not json')\nprint({report!r})\n")
        self.p.poll_usage(exe, dict(os.environ))
        self.assertEqual(json.loads((self.nizam / "usage-claude-rows.json").read_text())["limits"], self.ROWS)
        argv = args.read_text().splitlines()
        self.assertEqual(argv[:2], ["-p", "/usage"])
        for flag in ("--no-session-persistence", "--setting-sources", "--strict-mcp-config"):
            self.assertIn(flag, argv)

    def test_a_reply_without_rows_keeps_what_was_there(self):
        self.rows(100)
        exe = fx.fake_cli(self, self.home / "bin", "claude", "print('{\"type\": \"result\"}')\n")
        with contextlib.redirect_stderr(io.StringIO()):
            self.p.poll_usage(exe, dict(os.environ))
        self.assertEqual(json.loads((self.nizam / "usage-claude-rows.json").read_text())["ts"], 100)


class AgentMarker(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        (self.folder / ".claude").mkdir()

    def test_only_settings_local_is_not_an_agent(self):
        (self.folder / ".claude" / "settings.local.json").write_text("{}")
        self.assertFalse(providers.get("claude").marks_agent(self.folder))
        (self.folder / ".claude" / "agents").mkdir()
        self.assertTrue(providers.get("claude").marks_agent(self.folder))

    def test_a_folder_it_may_not_list_is_not_an_agent_and_does_not_crash(self):
        with mock.patch.object(Path, "iterdir", side_effect=PermissionError(1, "Operation not permitted")):
            self.assertFalse(providers.get("claude").marks_agent(self.folder))


class Version(unittest.TestCase):
    def check(self, out):
        from nizam.providers import claude
        done = subprocess.CompletedProcess([], 0, stdout=out)
        with mock.patch.object(claude.shutil, "which", return_value="/bin/claude"), \
                mock.patch.object(claude.subprocess, "run", return_value=done), \
                mock.patch.object(claude, "MIN_VERSION", (2, 1, 158)), \
                mock.patch.object(claude, "TESTED_VERSION", (2, 1, 278)):
            return claude.Claude()._version_check()

    def test_known_version_is_quiet(self):
        self.assertEqual(self.check("2.1.200 (Claude Code)\n"), (True, "claude version: 2.1.200"))

    def test_newer_than_tested_warns_without_failing(self):
        ok, line = self.check("2.2.0 (Claude Code)\n")
        self.assertTrue(ok)
        self.assertIn("newer than the last one tested (2.1.278)", line)

    def test_too_old_fails(self):
        ok, line = self.check("2.1.100 (Claude Code)\n")
        self.assertFalse(ok)
        self.assertIn("older than 2.1.158", line)


class HookScript(Case):
    def fire(self, payload):
        subprocess.run([sys.executable, str(REPO / "nizam" / "hook.py")], input=json.dumps(payload), text=True,
                       env=fx.home_env(self.home), check=True)
        f = self.home / ".nizam" / "events.jsonl"
        return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []

    def test_event_line(self):
        evs = self.fire({"session_id": SID, "cwd": self.cwd, "hook_event_name": "Notification",
                         "notification_type": "permission_prompt", "message": "needs Bash",
                         "transcript_path": "/x.jsonl", "tool_response": {"big": "blob"},
                         "prompt": "p" * 900})
        self.assertEqual(len(evs), 1)
        ev = evs[0]
        self.assertAlmostEqual(ev.pop("ts"), time.time(), delta=30)
        self.assertEqual(ev, {"session_id": SID, "cwd": self.cwd, "hook_event_name": "Notification",
                              "notification_type": "permission_prompt", "message": "needs Bash",
                              "transcript_path": "/x.jsonl", "prompt": "p" * 600})

    def test_stamps_the_provider_it_was_installed_for(self):
        subprocess.run([sys.executable, str(REPO / "nizam" / "hook.py"), "fake"], text=True,
                       input=json.dumps({"session_id": SID, "hook_event_name": "Stop"}),
                       env=fx.home_env(self.home), check=True)
        ev, = self.fire({"session_id": SID, "hook_event_name": "Stop", "agent_id": "sub-1"})
        self.assertEqual(ev["provider"], "fake")

    def test_question_text(self):
        ev = self.fire({"session_id": SID, "hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion",
                        "tool_input": {"questions": [{"question": "Which ledger?"}, {"question": "second"}]}})[0]
        self.assertEqual((ev["tool_name"], ev["question"]), ("AskUserQuestion", "Which ledger?"))

    def test_sub_agents_and_garbage_are_silent(self):
        self.assertEqual(self.fire({"session_id": SID, "hook_event_name": "Stop", "agent_id": "sub-1"}), [])
        subprocess.run([sys.executable, str(REPO / "nizam" / "hook.py")], input="{not json", text=True,
                       env=fx.home_env(self.home), check=True)


@unittest.skipIf(sys.platform == "win32", "macOS launches through a shell line; Windows is in test_windows")
class Launch(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(terminal, "run_in_new_terminal")
        self.run = p.start()
        self.addCleanup(p.stop)

    def test_start(self):
        sid = terminal.start("/w/my agent", prompt=" it's time ", permission_mode="plan", paste_only=True,
                             launcher="Ghostty")
        self.run.assert_called_once_with(
            f"cd '/w/my agent' && claude --session-id {sid} --permission-mode plan 'it'\"'\"'s time'",
            True, "Ghostty", "/w/my agent", sid)

    def test_start_modes(self):
        for mode, flag in (("acceptEdits", " --permission-mode acceptEdits"), ("auto", " --permission-mode auto"),
                           ("default", ""), ("bogus; rm -rf", "")):
            with self.subTest(mode):
                self.run.reset_mock()
                sid = terminal.start("/w", permission_mode=mode)
                self.assertEqual(self.run.call_args.args[0], f"cd /w && claude --session-id {sid}{flag}")

    def test_start_in_a_worktree(self):
        with mock.patch.object(terminal, "git_root", lambda cwd: "/w/repo"):
            sid = terminal.start("/w/repo/sub", worktree=True)
        shell, _, _, where, _ = self.run.call_args.args
        self.assertRegex(shell, r"^git -C /w/repo worktree add -b claude/(\d{8}-\d{6}) /w/repo-\1 "
                                rf"&& cd /w/repo-\1 && claude --session-id {sid} --permission-mode acceptEdits$")
        self.assertEqual(where, "/w")

    def test_resume(self):
        self.assertTrue(terminal.resume(SID, "/w/my agent"))
        self.run.assert_called_once_with(f"cd '/w/my agent' && claude --resume {SID}", False, "Terminal", "/w/my agent",
                                         SID)
        self.assertFalse(terminal.resume("x; rm -rf ~", "/w"))

    def test_remote_control_goes_first_and_needs_a_claude_ai_sign_in(self):
        from nizam.providers import claude
        cfg = Path(tempfile.mkdtemp()) / ".claude.json"
        with mock.patch.object(claude, "CLAUDE_JSON", cfg):
            sid = terminal.start("/w", "hi", permission_mode="default", remote="Ops: Pay VAT")
            self.assertEqual(self.run.call_args.args[0], f"cd /w && claude --session-id {sid} hi")
            cfg.write_text(json.dumps({"oauthAccount": {"accountUuid": "u1"}}))
            sid = terminal.start("/w", "hi", permission_mode="default", remote="Ops: Pay VAT")
            self.assertEqual(self.run.call_args.args[0],
                             f"cd /w && claude --remote-control 'Ops: Pay VAT' --session-id {sid} hi")
            sid = terminal.start("/w", "hi", permission_mode="default", remote="")
            self.assertEqual(self.run.call_args.args[0], f"cd /w && claude --remote-control --session-id {sid} hi")
            terminal.resume(SID, "/w", remote="")
            self.assertEqual(self.run.call_args.args[0], f"cd /w && claude --remote-control --resume {SID}")

    def test_a_live_session_no_terminal_shows_opens_on_claude_ai(self):
        s = {"id": SID, "live": True, "pid": os.getpid(), "cwd": "/w", "title": "t", "provider": "claude",
             "remote_url": "https://claude.ai/code/session_X"}
        with mock.patch.object(terminal, "focus", lambda *a, **k: False), \
             mock.patch.object(terminal.subprocess, "Popen") as popen:
            self.assertTrue(terminal.open_session(s))
        self.assertEqual(popen.call_args.args[0], ["open", "https://claude.ai/code/session_X"])
        self.run.assert_not_called()

    def test_desktop_session_opens_by_the_apps_own_id(self):
        from nizam.providers import claude
        store = Path(tempfile.mkdtemp())
        org = store / "acct" / "org"
        org.mkdir(parents=True)
        (org / "local_abc-1.json").write_text(json.dumps({"sessionId": "local_abc-1", "cliSessionId": SID}))
        (org / "local_bad.json").write_text("{")
        s = {"id": SID, "live": False, "pid": None, "cwd": "/w", "title": "t", "provider": "claude"}
        with mock.patch.object(claude, "DESKTOP_SESSIONS", store), \
             mock.patch.object(terminal.subprocess, "Popen") as popen:
            self.assertTrue(terminal.open_session(s))
            self.assertEqual(popen.call_args.args[0],
                             ["open", "claude://code/continue?session=local_abc-1&source=nizam"])
            self.run.assert_not_called()
            self.assertTrue(terminal.open_session({**s, "id": SID.replace("2", "3")}))
            self.assertEqual(popen.call_count, 1)
        self.run.assert_called_once()

    def test_clean_env(self):
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "s", "CLAUDECODE": "1", "AI_AGENT": "a",
                                          "ENABLE_CLAUDEAI_MCP_SERVERS": "1", "NIZAM_KEEP": "1"}):
            env = terminal.clean_env()
        self.assertEqual(env.get("NIZAM_KEEP"), "1")
        self.assertFalse([k for k in env if k.startswith("CLAUDE") or k in ("AI_AGENT", "ENABLE_CLAUDEAI_MCP_SERVERS")])


FAKE_CLAUDE = """import json, os, sys
out = {out!r}
n = len([f for f in os.listdir(out) if f.startswith("call")])
json.dump({{"argv": sys.argv[1:], "stdin": sys.stdin.read(), "cwd": os.getcwd(),
           "env": dict(os.environ)}}, open(os.path.join(out, f"call{{n}}.json"), "w"))
print("plain noise")
print(json.dumps({{"type": "system", "subtype": "init"}}))
print(json.dumps({result}))
sys.exit({code})
"""


class Headless(Case):
    def setUp(self):
        super().setUp()
        self.agent = self.home / "work" / "finance"
        (self.agent / "routines").mkdir(parents=True)
        (self.agent / "CLAUDE.md").write_text("finance")
        self.bin = self.home / "bin"
        self.out = self.home / "out"
        self.bin.mkdir(); self.out.mkdir()
        store = self.home / ".nizam" / "routines"
        self.records = []
        for p in (mock.patch.object(routines, "LOCKS_DIR", store / "locks"),
                  mock.patch.object(routines, "LOGS_DIR", store / "logs"),
                  mock.patch.object(routines, "RUNS_FILE", store / "runs.jsonl"),
                  mock.patch.object(routines, "record", self.records.append),
                  mock.patch.object(runner, "login_path", lambda: str(self.bin)),
                  mock.patch.object(runner, "POLL", 0.05), mock.patch.object(runner, "RETRY_DELAY", 0),
                  mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "outer", "AI_AGENT": "x"})):
            p.start()
            self.addCleanup(p.stop)

    def fake_claude(self, result, code=0):
        fx.fake_cli(self, self.bin, "claude", FAKE_CLAUDE.format(out=str(self.out), result=result, code=code))

    def routine(self, front="schedule: daily 09:30\n"):
        f = self.agent / "routines" / "daily.md"
        f.write_text(f"---\n{front}---\nClose the books.\n")
        return str(f)

    def go(self, path):
        with contextlib.redirect_stdout(io.StringIO()):
            return runner.run(path)

    def calls(self):
        return [json.loads(f.read_text()) for f in sorted(self.out.glob("call*.json"))]

    def test_a_run_is_told_what_its_last_run_found(self):
        self.fake_claude({"type": "result", "is_error": False, "result": "OUTCOME: NEEDS_ATTENTION - Acme is 40 days late"})
        path = self.routine()
        runs = self.home / ".nizam" / "routines" / "runs.jsonl"
        runs.parent.mkdir(parents=True, exist_ok=True)
        runs.write_text(json.dumps({"run_id": "a", "routine": routines.load(Path(path)).id, "status": "needs_attention",
                                    "finding": "Acme is 40 days late", "summary": "Acme is 40 days late\n\nDetails."}) + "\n")
        self.go(path)
        self.assertEqual(self.calls()[0]["argv"][7], runner.HEADLESS.format(name="daily")
                         + runner.SAME_AGAIN.format(line="Acme is 40 days late"))
        self.assertEqual(self.records[-1]["finding"], "Acme is 40 days late")

    def test_completed_run(self):
        self.fake_claude({"type": "result", "is_error": False, "total_cost_usd": 0.12, "num_turns": 3,
                          "result": "Books closed.\nOUTCOME: COMPLETE"})
        code = self.go(self.routine("schedule: daily 09:30\nmodel: sonnet\neffort: xhigh\npermission_mode: acceptEdits\n"
                                    "allowed_tools: Read, Bash(git log, -n 5)\ndisallowed_tools: Write\n"))
        call, = self.calls()
        sid = call["argv"][5]
        self.assertEqual(call["argv"], [
            "-p", "--output-format", "stream-json", "--verbose", "--session-id", sid,
            "--append-system-prompt", runner.HEADLESS.format(name="daily"), "--model", "sonnet", "--effort", "xhigh",
            "--permission-mode", "acceptEdits", "--allowedTools", "Read,Bash(git log, -n 5)",
            "--disallowedTools", "Write"])
        self.assertRegex(call["stdin"], r"^Current date/time: \d{4}-\d\d-\d\d \d\d:\d\d .*\n\nClose the books\.\n$")
        self.assertEqual(Path(call["cwd"]).resolve(), self.agent)
        self.assertEqual(call["env"]["NIZAM_ROUTINE"], self.records[-1]["routine"])
        self.assertFalse([k for k in call["env"] if k.startswith("CLAUDE") or k == "AI_AGENT"])

        self.assertEqual([r["status"] for r in self.records], ["running", "running", "completed"])
        last = self.records[-1]
        self.assertEqual(code, 0)
        self.assertEqual((last["summary"], last["sessions"], last["attempts"], last["cost"], last["turns"],
                          last["exit_code"]), ("Books closed.", [sid], 1, 0.12, 3, 0))
        log = Path(last["log"])
        self.assertEqual(log.suffix, ".jsonl")
        self.assertIn('"type": "result"', log.read_text())

    def test_bare_routine_passes_no_optional_flags(self):
        self.fake_claude({"type": "result", "result": "OUTCOME: COMPLETE"})
        self.go(self.routine())
        argv = self.calls()[0]["argv"]
        self.assertEqual((len(argv), argv[-2:]), (10, ["--effort", "medium"]))

    def test_no_outcome_line_is_incomplete(self):
        self.fake_claude({"type": "result", "result": "I think it went fine."})
        self.assertEqual(self.go(self.routine()), 1)
        last = self.records[-1]
        self.assertEqual(last["status"], "incomplete")
        self.assertTrue(last["summary"].endswith("I think it went fine."))
        self.assertIn("without an OUTCOME line", last["summary"])

    def test_quick_error_is_retried_once(self):
        self.fake_claude({"type": "result", "is_error": True, "result": "Credit balance is too low"}, code=1)
        self.assertEqual(self.go(self.routine()), 1)
        last = self.records[-1]
        self.assertEqual((last["status"], last["summary"], last["attempts"], len(self.calls())),
                         ("errored", "Credit balance is too low", 2, 2))
        self.assertEqual(len(set(last["sessions"])), 2)

    def test_crash_without_a_result(self):
        self.fake_claude(None, code=3)
        self.go(self.routine())
        last = self.records[-1]
        self.assertEqual(last["status"], "errored")
        self.assertIn("plain noise", last["summary"])

    def test_cli_not_found(self):
        self.go(self.routine())
        last = self.records[-1]
        self.assertEqual((last["status"], last["summary"]),
                         ("errored", "The claude command was not found on the login shell's PATH."))

    def test_script_routines_never_touch_the_cli(self):
        self.go(self.routine("schedule: daily 09:30\ncommand: echo hello\n"))
        last = self.records[-1]
        self.assertEqual((last["status"], last["summary"], self.calls()), ("completed", "hello", []))

    def test_a_run_that_found_something(self):
        self.fake_claude({"type": "result", "result": "Read 12 mails.\nOUTCOME: NEEDS_ATTENTION - Acme wants a refund"})
        self.assertEqual(self.go(self.routine()), 0)
        last = self.records[-1]
        self.assertEqual((last["status"], last["summary"]), ("needs_attention", "Acme wants a refund\n\nRead 12 mails."))

    def test_a_script_can_say_it_found_nothing(self):
        self.go(self.routine("schedule: daily 09:30\ncommand: echo checked; echo OUTCOME: NO_CHANGE\n"))
        last = self.records[-1]
        self.assertEqual((last["status"], last["summary"], last["clears"]), ("no_change", "checked", False))

    def test_a_script_can_clear_what_it_found(self):
        self.go(self.routine("schedule: daily 09:30\ncommand: echo 40 GB free; echo OUTCOME: CLEAR\n"))
        last = self.records[-1]
        self.assertEqual((last["status"], last["summary"], last["clears"]), ("no_change", "40 GB free", True))


if __name__ == "__main__":
    unittest.main()
