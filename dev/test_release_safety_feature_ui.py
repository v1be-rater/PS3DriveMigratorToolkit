# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0
# PS3HDDTool derivative; upstream copyright and combined terms: licenses/PS3HDDTool/.
"""Static GUI release-safety contracts; no GUI startup or physical drive I/O."""
from __future__ import annotations

import ast
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]
SOURCE_PATHS = {
    "tk": ROOT / "gui.pyw",
    "core": ROOT / "gui_core.py",
    "xaml": ROOT / "wpf" / "MainWindow.xaml",
    "wpf": ROOT / "wpf" / "MainWindow.xaml.cs",
    "progress": ROOT / "wpf" / "Core.cs",
    "live": ROOT / "wpf" / "LiveBrowser.cs",
}


def csharp_member(source: str, signature: str, occurrence: int = 0) -> str:
    """Return one C# member, ending at the next class-level member declaration."""
    matches = list(re.finditer(re.escape(signature), source))
    if len(matches) <= occurrence:
        raise AssertionError(f"C# member not found: {signature!r} occurrence {occurrence}")
    start = matches[occurrence].start()
    following = re.search(
        r"^        (?:private|public|protected|internal)\s",
        source[matches[occurrence].end():],
        re.MULTILINE,
    )
    end = matches[occurrence].end() + following.start() if following else len(source)
    return source[start:end]


class ReleaseSafetyFeatureUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = {name: path.read_text(encoding="utf-8") for name, path in SOURCE_PATHS.items()}
        cls.trees = {name: ast.parse(cls.src[name], filename=str(SOURCE_PATHS[name]))
                     for name in ("tk", "core")}

    def py_function(self, tree_name: str, function_name: str, class_name: str | None = None) -> str:
        tree = self.trees[tree_name]
        nodes = tree.body
        if class_name is not None:
            owner = next((node for node in nodes
                          if isinstance(node, ast.ClassDef) and node.name == class_name), None)
            self.assertIsNotNone(owner, f"missing Python class {class_name}")
            nodes = owner.body
        node = next((node for node in nodes
                     if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                     and node.name == function_name), None)
        self.assertIsNotNone(node, f"missing Python function {class_name}.{function_name}")
        return ast.get_source_segment(self.src[tree_name], node)

    def assertTokens(self, text: str, *tokens: str):
        for token in tokens:
            self.assertIn(token, text)

    def test_resume_workflow_uses_fresh_session_artifacts_and_guidance(self):
        with self.subTest(gui="Tk"):
            tools = self.py_function("tk", "_build_tools_tab", "MigratorGUI")
            self.assertTokens(tools, '"Resume verification..."', '"resume-verification"',
                              '"Recover journal"', "fresh logs/marker")
            create = self.py_function("tk", "_create_session", "MigratorGUI")
            self.assertIn("C.unique_session_dir", create)
            steps = self.py_function("tk", "_build_steps", "MigratorGUI")
            self.assertRegex(steps, r'sess\s*/\s*"resume-verification\.cancel"')
            self.assertRegex(steps, r'event_log\s*=\s*sess\s*/\s*"resume-verification\.ndjson"')
            self.assertRegex(steps, r'cancel_file\s*=\s*cancel_file')
            self.assertRegex(steps, r'echo_events\s*=\s*True')
            worker = self.py_function("tk", "_worker", "MigratorGUI")
            self.assertTokens(worker, '"verification-paused"', "Resume :", "Recover:",
                              "verification_paused = final_rc == 131")
            finish = self.py_function("tk", "_finish", "MigratorGUI")
            self.assertTokens(finish, "if rc == 131:", "not successful completion",
                              "Resume verification", "Recover journal")

        with self.subTest(gui="WPF"):
            self.assertTokens(self.src["xaml"], 'x:Name="BtnJResume"',
                              'Content="Resume verification..."',
                              "Resume it with fresh logs or explicitly recover")
            create = csharp_member(self.src["wpf"], "private string CreateSession()")
            self.assertIn("Guid.NewGuid", create)
            steps = csharp_member(self.src["wpf"], "private List<(string Name, List<string> Args, string ProgressKind, string CancelFile)> BuildSteps(")
            self.assertTokens(steps, 'Path.Combine(sess, "resume-verification.cancel")',
                              'Path.Combine(sess, "resume-verification.ndjson")',
                              '"--cancel-file", resumeCancel, "--echo-events"')
            worker = csharp_member(self.src["wpf"], "private void Worker(")
            self.assertTokens(worker, '["status"] = auditFailed ? "audit-failed" : ok ? "ok" : verificationPaused ? "verification-paused"',
                              "Resume :", "Recover:", "bool verificationPaused = finalRc == 131")
            finish = csharp_member(self.src["wpf"], "private void Finish(")
            self.assertTokens(finish, "if (rc == 131)", "This is not successful completion",
                              "Resume verification", "Recover journal")

    def test_exit_131_and_commandless_paused_tracking_are_not_success_or_cancel(self):
        with self.subTest(tracker="Tk"):
            progress = self.py_function("core", "on_event", "ProgressTracker")
            self.assertTokens(progress, 'elif typ == "paused":', 'elif typ == "result":',
                              "self.paused = self.exit_code == 131",
                              "self.failed = False", "self.cancelled = False")
            label = self.py_function("core", "label", "ProgressTracker")
            self.assertTokens(label, "if self.paused:", 'PHASE_LABELS["verification-paused"]')
            steps = self.py_function("core", "on_event", "MigrateStepTracker")
            self.assertTrue(
                all(token in steps for token in ("paused", "131", "direct-resume-verification")),
                "A command-less terminal paused/result-131 event must explicitly route to the resume tracker",
            )
            worker = self.py_function("tk", "_worker", "MigratorGUI")
            self.assertTokens(worker, "verification_paused = final_rc == 131",
                              "bool(self._cancel_kind) and not verification_paused")
            finish = self.py_function("tk", "_finish", "MigratorGUI")
            self.assertLess(finish.index("if rc == 131:"), finish.index("elif ok:"))
            self.assertIn('what = "Cancelled" if cancelled or rc == 130 else "Failed"', finish)

        with self.subTest(tracker="WPF"):
            progress = csharp_member(self.src["progress"], "public void OnEvent(JsonElement ev)", 0)
            self.assertRegex(progress, r'type\s*==\s*"result"\s*\|\|\s*type\s*==\s*"paused"')
            self.assertRegex(progress, r'type\s*==\s*"paused"\s*&&\s*_exitCode\s*==\s*131')
            self.assertIn("_failed = false;", progress)
            label = csharp_member(self.src["progress"], "private string Label")
            self.assertRegex(label, r'_exitCode\s*==\s*131\s*&&\s*_finished')
            self.assertIn("Verification paused", label)
            steps = csharp_member(self.src["progress"], "public void OnEvent(JsonElement ev)", 1)
            self.assertTrue(
                all(token in steps for token in ("paused", "131", "direct-resume-verification")),
                "A command-less terminal paused/result-131 event must explicitly route to the resume tracker",
            )
            worker = csharp_member(self.src["wpf"], "private void Worker(")
            self.assertTokens(worker, "bool verificationPaused = finalRc == 131;",
                              "bool cancelled = !verificationPaused")
            finish = csharp_member(self.src["wpf"], "private void Finish(")
            self.assertLess(finish.index("if (rc == 131)"), finish.index("else if (ok)"))

    def test_verification_defaults_on_and_disable_has_warning_and_extra_confirmation(self):
        with self.subTest(gui="Tk"):
            settings = self.py_function("core", "normalize_settings")
            self.assertRegex(settings, r'"verify"\s*:\s*bool\(raw\.get\("verify",\s*True\)\)')
            variables = self.py_function("tk", "_build_vars", "MigratorGUI")
            self.assertIn('tk.BooleanVar(value=c["verify"])', variables)
            migrate = self.py_function("tk", "_build_migrate_tab", "MigratorGUI")
            self.assertTokens(migrate, "Final verification is OFF", "self.verify_warning")
            warning = self.py_function("tk", "_refresh_verify_warning", "MigratorGUI")
            self.assertTokens(warning, "self.verify_warning.grid_remove()", "self.verify_warning.grid()")
            confirm = self.py_function("tk", "_confirm", "MigratorGUI")
            self.assertTokens(confirm, "Confirm UNVERIFIED migration",
                              "Continue without final verification?", "Confirm target disk")
            self.assertLess(confirm.index("Confirm UNVERIFIED migration"),
                            confirm.index("Confirm target disk"))

        with self.subTest(gui="WPF"):
            self.assertRegex(self.src["progress"], r"public\s+bool\s+Verify\s*\{\s*get;\s*set;\s*\}\s*=\s*true;")
            load = csharp_member(self.src["wpf"], "private AppSettings LoadSettings(")
            self.assertRegex(load, r'GetBool\("verify",\s*GetBool\("verify_v",\s*true\)\)')
            self.assertRegex(self.src["xaml"], r'x:Name="VerifyCheck"[^>]*IsChecked="True"')
            self.assertTokens(self.src["xaml"], 'x:Name="VerifyWarnBorder"',
                              "Final verification is OFF")
            warning = csharp_member(self.src["wpf"], "private void RefreshVerifyWarning()")
            self.assertIn("Visibility.Visible", warning)
            confirm = csharp_member(self.src["wpf"], "private bool Confirm(")
            self.assertTokens(confirm, "Confirm UNVERIFIED migration",
                              "Continue without final verification?", "Confirm: Format + Migrate")
            self.assertLess(confirm.index("Confirm UNVERIFIED migration"),
                            confirm.index("Confirm: Format + Migrate"))

    def test_wpf_recursive_folder_export_is_new_directory_and_confirmed(self):
        export = csharp_member(self.src["live"], "private void LiveExport_Click(")
        self.assertRegex(export, r'entry\.Kind\s+is\s+not\s*\(\s*"file"\s+or\s+"directory"\s*\)')
        self.assertTokens(export, "OpenFolderDialog", "New host folder name",
                          "File.Exists(output) || Directory.Exists(output)",
                          "never overwrites or merges", '"export-dir"', '"--dir-ino"',
                          '"--staging-dir"', 'Guid.NewGuid().ToString("N")',
                          '"--cancel-file"', '{SESSION}\\\\live-export-dir.cancel',
                          'StartLiveCommand("live-export-dir"')
        start = csharp_member(self.src["live"], "private void StartLiveCommand(")
        self.assertIn('command.IndexOf("--staging-dir")', start)
        steps = csharp_member(self.src["wpf"], "private List<(string Name, List<string> Args, string ProgressKind, string CancelFile)> BuildSteps(")
        self.assertTokens(steps, 'kind == "live-export-dir"', 'TrackLiveExportStaging()',
                          'Path.Combine(sess, "live-export-dir.cancel")',
                          'command[i - 1] == "--journal-dir"', 'command[i - 1] == "--cancel-file"')
        self.assertNotIn('.Select(x => x.Replace("{SESSION}", sess))', steps)
        track = csharp_member(self.src["live"], "private void TrackLiveExportStaging()")
        self.assertTokens(track, 'Directory.CreateDirectory(_liveExportStaging)', 'LiveShareAll',
                          '_liveExportStagingHandle = handle')
        cleanup = csharp_member(self.src["live"], "private void CleanupLiveExportStaging()")
        self.assertTokens(cleanup, '.ps3-export-', 'OpenLockedLiveExportRoot(tracked)',
                          'LiveSameIdentity(root, output)', 'DeleteLiveExportContents(root)',
                          'DeleteLiveExportOnClose(root)', 'tracked.Dispose()')
        locked = csharp_member(self.src["live"], "private static Microsoft.Win32.SafeHandles.SafeFileHandle OpenLockedLiveExportRoot(")
        self.assertTokens(locked, 'LiveFinalPath(tracked)', 'LiveSameIdentity(candidate, tracked)',
                          'leave any replacement untouched')
        traversal = csharp_member(self.src["live"], "private static void DeleteLiveExportContents(")
        self.assertTokens(traversal, 'CreateFile(path', 'LiveShareReadWrite', 'reparseChild',
                          'DeleteLiveExportOnClose(child)')
        self.assertNotIn('Directory.Delete(', traversal)
        capture = csharp_member(self.src["live"], "private void CaptureLiveResult(")
        self.assertNotIn('line.StartsWith("STAGING "', capture)
        confirm = csharp_member(self.src["wpf"], "private bool Confirm(")
        self.assertTokens(confirm, 'case "live-export-dir":',
                          "Confirm recursive read-only export",
                          "complete new host directory")

    def test_wpf_rendered_preview_is_bounded_with_text_hex_fallback(self):
        self.assertRegex(self.src["live"], r"LiveImagePreviewLimit\s*=\s*16\s*\*\s*1024\s*\*\s*1024")
        preview = csharp_member(self.src["live"], "private async void LivePreview_Click(")
        for extension in ('.png', '.jpg', '.jpeg', '.bmp', '.gif'):
            self.assertIn(f'"{extension}"', preview)
        self.assertIn("entry.Size > LiveImagePreviewLimit", preview)
        self.assertLess(preview.index("entry.Size > LiveImagePreviewLimit"),
                        preview.index('"preview-image"'))
        self.assertTokens(preview, '"preview-image"', "RunLiveJson(imageArgs)",
                          "bounded text/hex fallback", '"preview"', "HexDump(")
        decode = csharp_member(self.src["live"], "private static BitmapImage DecodeLiveImage(")
        self.assertTokens(decode, "int pixelWidth, int pixelHeight", "BitmapCacheOption.OnLoad",
                          "pixelWidth / 1200.0 >= pixelHeight / 900.0", "DecodePixelWidth = 1200",
                          "DecodePixelHeight = 900", "image.Freeze()")

    def test_history_replay_includes_resume_logs(self):
        with self.subTest(gui="Tk"):
            history = self.py_function("tk", "_history_progress", "MigratorGUI")
            self.assertTokens(history, '"resume-verification.ndjson"',
                              '"resume": resume if resume.is_file() else None',
                              "C.session_progress_from_ndjson")
            replay = self.py_function("core", "session_progress_from_ndjson")
            self.assertTokens(replay, 'paths.get("resume")', "ProgressTracker(RESUME_VERIFY_FLOW)",
                              "rt.on_event(json.loads(line))", "Resume verification: ")
        with self.subTest(gui="WPF"):
            history = csharp_member(self.src["wpf"], "private void HistoryProgress_Click(")
            self.assertTokens(history, '"resume-verification.ndjson"',
                              "new ProgressTracker(Prog.ResumeVerifyFlow)",
                              "File.ReadLines(resume)", "resumed.OnEvent",
                              "Resume verification: ")


if __name__ == "__main__":
    unittest.main()
