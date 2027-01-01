# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0
# PS3HDDTool derivative; upstream copyright and combined terms: licenses/PS3HDDTool/.
"""Focused verification-resume wrapper/progress tests; no physical drive I/O."""
from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import gui_core as C
import ps3_drive_migrator as M


class ResumeVerificationCommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.journal = self.base / "journal with spaces"
        self.event_log = self.base / "fresh resume.ndjson"
        self.cancel_file = self.base / "fresh cancel.flag"

    def args(self, **changes):
        values = {
            "journal": str(self.journal), "cli": str(self.base / "native.exe"),
            "event_log": None, "cancel_file": None, "echo_events": False,
        }
        values.update(changes)
        return SimpleNamespace(**values)

    def test_parser_exposes_opt_in_raw_event_echo(self):
        parser = M.build_parser()
        args = parser.parse_args(["resume-verification", "--journal", str(self.journal)])
        self.assertIs(args.func, M.cmd_resume_verification)
        self.assertFalse(args.echo_events)
        args = parser.parse_args([
            "resume-verification", "--journal", str(self.journal), "--echo-events",
        ])
        self.assertTrue(args.echo_events)

    def test_gui_builder_exact_command_and_optional_fresh_paths(self):
        self.assertEqual(
            C.resume_verification_cmd("py", "tool.py", self.journal),
            ["py", "-u", "tool.py", "resume-verification", "--journal", str(self.journal)],
        )
        self.assertEqual(
            C.resume_verification_cmd(
                "py", "tool.py", self.journal, cli="native.exe",
                event_log=self.event_log, cancel_file=self.cancel_file, echo_events=True,
            ),
            ["py", "-u", "tool.py", "resume-verification", "--journal", str(self.journal),
             "--cli", "native.exe", "--event-log", str(self.event_log),
             "--cancel-file", str(self.cancel_file), "--echo-events"],
        )
        self.assertEqual(C.KIND_LABELS["resume-verification"], "Resume verification")

    def test_native_arguments_and_exit_codes_pass_through_unchanged(self):
        cli = self.base / "native.exe"
        for rc in (131, 6):
            with self.subTest(rc=rc), \
                    mock.patch.object(M, "_require_admin") as admin, \
                    mock.patch.object(M, "ensure_cli", return_value=cli) as ensure, \
                    mock.patch.object(M, "_stream_cli", return_value=(rc, None, [])) as stream, \
                    mock.patch.object(M, "open_drive") as physical_open, \
                    mock.patch.object(M, "print"):
                args = self.args(event_log=str(self.event_log), cancel_file=str(self.cancel_file),
                                 echo_events=True)
                self.assertEqual(M.cmd_resume_verification(args), rc)
            admin.assert_called_once_with()
            ensure.assert_called_once_with(str(cli))
            stream.assert_called_once_with(cli, [
                "direct-resume-verification", "--journal", str(self.journal.resolve()), "--json",
                "--event-log", str(self.event_log.resolve()),
                "--cancel-file", str(self.cancel_file.resolve()),
                "--heartbeat-seconds", "5", "--progress-interval-ms", "1000",
            ], echo_events=True)
            physical_open.assert_not_called()
            self.assertFalse(self.event_log.exists())
            self.assertFalse(self.cancel_file.exists())

    def test_zero_process_exit_requires_successful_terminal_result(self):
        for final in (None, {"data": {"exitCode": 6}}, {"data": {}}, {"type": "result"}):
            with self.subTest(final=final), \
                    mock.patch.object(M, "_require_admin"), \
                    mock.patch.object(M, "ensure_cli", return_value=self.base / "native.exe"), \
                    mock.patch.object(M, "_stream_cli", return_value=(0, final, [])), \
                    mock.patch.object(M, "print"):
                self.assertEqual(M.cmd_resume_verification(self.args()), 6)

    def test_default_wrapper_does_not_echo_events(self):
        with mock.patch.object(M, "_require_admin"), \
                mock.patch.object(M, "ensure_cli", return_value=self.base / "native.exe"), \
                mock.patch.object(M, "_stream_cli", return_value=(0, {"data": {"exitCode": 0}}, [])) as stream, \
                mock.patch.object(M, "print"):
            self.assertEqual(M.cmd_resume_verification(self.args()), 0)
        self.assertFalse(stream.call_args.kwargs["echo_events"])
        self.assertNotIn("--event-log", stream.call_args.args[1])
        self.assertNotIn("--cancel-file", stream.call_args.args[1])

    def test_stream_echo_is_opt_in_and_preserves_native_exit(self):
        event = json.dumps({"type": "paused", "data": {"exitCode": 131, "verificationPaused": True}})

        class FakeProcess:
            def __init__(self):
                self.stdout = io.StringIO(event + "\n")
                self.stderr = io.StringIO("")

            def wait(self):
                return 131

        for echo in (False, True):
            with self.subTest(echo=echo), \
                    mock.patch.object(M.subprocess, "Popen", return_value=FakeProcess()), \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                rc, _final, events = M._stream_cli(Path("native.exe"), ["--json"], echo_events=echo)
            self.assertEqual(rc, 131)
            self.assertEqual(events, [event])
            self.assertEqual(event in output.getvalue(), echo)


class ResumeVerificationProgressTests(unittest.TestCase):
    @staticmethod
    def progress(percent):
        return {
            "type": "progress", "command": "direct-resume-verification",
            "data": {"progress": {"Phase": "verify-destination-hash"}, "phasePercent": percent},
        }

    def test_resume_success_is_complete(self):
        tracker = C.ProgressTracker(C.RESUME_VERIFY_FLOW)
        tracker.on_event(self.progress(40))
        partial = tracker.snapshot()
        self.assertGreater(partial["fraction"], 0)
        self.assertLess(partial["fraction"], 1)
        tracker.on_event({"type": "result", "data": {"exitCode": 0, "result": {"Phase": "complete"}}})
        snap = tracker.snapshot()
        self.assertTrue(snap["finished"])
        self.assertFalse(snap["failed"])
        self.assertFalse(snap["paused"])
        self.assertEqual(snap["fraction"], 1.0)
        self.assertEqual(snap["label"], "Complete")

    def test_terminal_paused_and_exit_131_are_incomplete_not_cancelled(self):
        for terminal in (
            {"type": "paused", "data": {"exitCode": 131, "verificationPaused": True}},
            {"type": "result", "data": {"exitCode": 131, "result": {"verificationPaused": True}}},
        ):
            with self.subTest(terminal=terminal["type"]):
                tracker = C.ProgressTracker(C.RESUME_VERIFY_FLOW)
                tracker.on_event(self.progress(25))
                tracker.on_event({"type": "cancel-requested", "data": {}})
                tracker.on_event(terminal)
                snap = tracker.snapshot()
                self.assertTrue(snap["finished"])
                self.assertTrue(snap["paused"])
                self.assertFalse(snap["failed"])
                self.assertFalse(snap["cancelled"])
                self.assertEqual(snap["exit_code"], 131)
                self.assertLess(snap["fraction"], 1)
                self.assertIn("paused", snap["label"].lower())

    def test_gui_step_tracker_routes_wholly_commandless_terminal_pause(self):
        for terminal in (
            {"type": "paused", "data": {"exitCode": 131, "verificationPaused": True}},
            {"type": "result", "data": {"exitCode": 131, "verificationPaused": True}},
        ):
            with self.subTest(terminal=terminal["type"]):
                tracker = C.MigrateStepTracker(expect_verify=False)
                tracker.on_event(terminal)
                snap = tracker.snapshot()
                self.assertEqual(snap["command"], "direct-resume-verification")
                self.assertTrue(snap["paused"])
                self.assertFalse(snap["failed"])
                self.assertFalse(snap["cancelled"])

    def test_gui_step_tracker_routes_resume_and_preserves_pause(self):
        tracker = C.MigrateStepTracker(expect_verify=False)
        tracker.on_event(self.progress(25))
        tracker.on_event({"type": "paused", "data": {"exitCode": 131, "verificationPaused": True}})
        snap = tracker.snapshot()
        self.assertEqual(snap["command"], "direct-resume-verification")
        self.assertTrue(snap["paused"])
        self.assertFalse(snap["failed"])
        self.assertFalse(snap["cancelled"])
        self.assertGreater(snap["fraction"], 0)
        self.assertLess(snap["fraction"], 1)
        self.assertIn("Resume verification", snap["label"])

    def test_reporting_failure_after_pause_is_failed(self):
        tracker = C.ProgressTracker(C.RESUME_VERIFY_FLOW)
        tracker.on_event({"type": "paused", "data": {"exitCode": 131}})
        tracker.on_event({"type": "result", "data": {"exitCode": 6}})
        snap = tracker.snapshot()
        self.assertTrue(snap["failed"])
        self.assertFalse(snap["paused"])
        self.assertEqual(snap["exit_code"], 6)
        self.assertLess(snap["fraction"], 1)

    def test_session_replay_preserves_paused_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "resume.ndjson"
            log.write_text(
                json.dumps(self.progress(25)) + "\n" +
                json.dumps({"type": "paused", "data": {"exitCode": 131}}) + "\n",
                encoding="utf-8",
            )
            snap = C.session_progress_from_ndjson({"resume": log})
        self.assertLess(snap["fraction"], 1)
        self.assertIn("Resume verification", snap["label"])
        self.assertIn("paused", snap["label"].lower())

    def test_empty_session_resume_log_has_zero_progress(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "resume.ndjson"
            log.write_text("", encoding="utf-8")
            snap = C.session_progress_from_ndjson({"resume": log})
        self.assertEqual(snap["fraction"], 0.0)


if __name__ == "__main__":
    unittest.main()
