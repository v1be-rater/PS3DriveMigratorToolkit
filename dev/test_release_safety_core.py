# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-WNT-CPYLFT-1.3.0
# PS3HDDTool derivative; upstream copyright and combined terms: licenses/PS3HDDTool/.
"""Focused synthetic/mocked release-safety regression tests.

No physical drive is opened: every RawDrive constructor and Win32 call is mocked.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import ps3_drive_migrator as M


class RawDriveWin32Tests(unittest.TestCase):
    def test_writer_requests_exclusive_share_and_reader_retains_shared_mode(self):
        for write, expected_share in ((True, M.FILE_SHARE_READ), (False, M.FILE_SHARE_RWD)):
            with self.subTest(write=write), \
                    mock.patch.object(M.k32, "CreateFileW", return_value=123) as create:
                M.RawDrive(7, write=write)
            self.assertEqual(create.call_args.args[2], expected_share)

    def drive(self):
        drive = object.__new__(M.RawDrive)
        drive.h = 123
        drive.n = 7
        return drive

    def test_read_seek_failure_is_checked(self):
        with mock.patch.object(M.k32, "SetFilePointerEx", return_value=0), \
                mock.patch.object(M.ctypes, "get_last_error", return_value=5):
            with self.assertRaisesRegex(OSError, r"SetFilePointerEx.*read.*4096"):
                self.drive().read(4096, 512)

    def test_write_seek_failure_is_checked(self):
        with mock.patch.object(M.k32, "SetFilePointerEx", return_value=0), \
                mock.patch.object(M.ctypes, "get_last_error", return_value=5):
            with self.assertRaisesRegex(OSError, r"SetFilePointerEx.*write.*8192"):
                self.drive().write(8192, b"x")

    def test_read_win32_failure_is_checked(self):
        with mock.patch.object(M.k32, "SetFilePointerEx", return_value=1), \
                mock.patch.object(M.k32, "ReadFile", return_value=0), \
                mock.patch.object(M.ctypes, "get_last_error", return_value=5):
            with self.assertRaisesRegex(OSError, r"ReadFile.*1024"):
                self.drive().read(1024, 512)

    def test_write_win32_failure_is_checked(self):
        with mock.patch.object(M.k32, "SetFilePointerEx", return_value=1), \
                mock.patch.object(M.k32, "WriteFile", return_value=0), \
                mock.patch.object(M.ctypes, "get_last_error", return_value=5):
            with self.assertRaisesRegex(OSError, r"WriteFile.*2048"):
                self.drive().write(2048, b"x")

    def test_short_read_still_raises(self):
        def short_read(_h, _buf, n, got, _overlapped):
            got._obj.value = n - 1
            return 1

        with mock.patch.object(M.k32, "SetFilePointerEx", return_value=1), \
                mock.patch.object(M.k32, "ReadFile", side_effect=short_read):
            with self.assertRaisesRegex(OSError, "short raw-disk read"):
                self.drive().read(0, 512)

    def test_short_write_still_raises(self):
        def short_write(_h, _buf, n, written, _overlapped):
            written._obj.value = n - 1
            return 1

        with mock.patch.object(M.k32, "SetFilePointerEx", return_value=1), \
                mock.patch.object(M.k32, "WriteFile", side_effect=short_write):
            with self.assertRaisesRegex(OSError, "short raw-disk write"):
                self.drive().write(0, b"x")

    def test_flush_failure_is_checked(self):
        with mock.patch.object(M.k32, "FlushFileBuffers", return_value=0), \
                mock.patch.object(M.ctypes, "get_last_error", return_value=5):
            with self.assertRaisesRegex(OSError, "FlushFileBuffers"):
                self.drive().flush()


class PhysicalFormatSafetyTests(unittest.TestCase):
    def setUp(self):
        self.nt = mock.patch.object(M.os, "name", "nt")
        self.nt.start()
        self.addCleanup(self.nt.stop)
        self.disk_json = json.dumps({
            "Number": 2, "IsSystem": False, "IsBoot": False, "IsOffline": True,
        })

    @staticmethod
    def result(stdout="", returncode=0, stderr=""):
        return SimpleNamespace(stdout=stdout, stderr=stderr, returncode=returncode)

    def test_unlettered_partition_is_detected_independently(self):
        part_json = json.dumps({
            "DiskNumber": 2, "PartitionNumber": 1, "DriveLetter": None,
            "Type": "Unknown", "Size": 4096,
        })
        responses = [self.result(self.disk_json), self.result(""), self.result(part_json)]
        with mock.patch.object(M.subprocess, "run", side_effect=responses) as run:
            safety = M.disk_safety_info()
        self.assertEqual(run.call_count, 3)
        self.assertIn("Get-Partition", run.call_args_list[2].args[0][-1])
        self.assertEqual(safety[2]["letters"], [])
        self.assertEqual(safety[2]["partition_count"], 1)
        with self.assertRaisesRegex(SystemExit, "contains partitions"):
            M.assert_disk_safe_to_format(2, safety)

    def test_complete_offline_unmounted_record_is_required(self):
        responses = [self.result(self.disk_json), self.result(""), self.result("")]
        with mock.patch.object(M.subprocess, "run", side_effect=responses):
            safety = M.disk_safety_info()
        M.assert_disk_safe_to_format(2, safety)

        online = json.loads(self.disk_json)
        online["IsOffline"] = False
        responses = [self.result(json.dumps(online)), self.result(""), self.result("")]
        with mock.patch.object(M.subprocess, "run", side_effect=responses):
            safety = M.disk_safety_info()
        with self.assertRaisesRegex(SystemExit, "not confirmed OFFLINE"):
            M.assert_disk_safe_to_format(2, safety)

    def test_query_and_json_failures_return_no_record_and_format_fails_closed(self):
        cases = [
            [self.result(returncode=1, stderr="disk query failed")],
            [self.result(self.disk_json), self.result(returncode=1, stderr="CIM failed")],
            [self.result(self.disk_json), self.result(""), self.result("not json")],
            [self.result(self.disk_json.replace('"IsOffline": true', '"IsOffline": null')),
             self.result(""), self.result("")],
        ]
        for responses in cases:
            with self.subTest(responses=responses):
                with mock.patch.object(M.subprocess, "run", side_effect=responses):
                    self.assertEqual(M.disk_safety_info(), {})
                with mock.patch.object(M, "disk_safety_info", return_value={}):
                    with self.assertRaisesRegex(SystemExit, "complete Windows disk-safety"):
                        M.assert_disk_safe_to_format(2)

    def test_missing_selected_disk_record_fails_closed(self):
        with self.assertRaisesRegex(SystemExit, "complete Windows disk-safety"):
            M.assert_disk_safe_to_format(99, {})

    def test_set_offline_does_not_treat_missing_as_success(self):
        with mock.patch.object(M.subprocess, "run", side_effect=[
                self.result(returncode=1, stderr="Set-Disk failed"), self.result("missing")]):
            with self.assertRaisesRegex(RuntimeError, "state=missing"):
                M.set_offline(2, True)
        with mock.patch.object(M.subprocess, "run", side_effect=[
                self.result(returncode=1), self.result("True")]):
            M.set_offline(2, True)

    def test_gui_snapshot_is_required_complete_and_never_replaced_by_new_occupant(self):
        with self.assertRaisesRegex(SystemExit, "supplied together"):
            M._expected_identity("Acme SSD", None, 1000, "Migration destination")
        expected = M._expected_identity("Acme SSD", "SERIAL1", 1000, "Migration destination")
        changed = {"vendor": "Acme", "product": "SSD", "serial": "OTHER", "bytes": 1000}
        with self.assertRaisesRegex(SystemExit, "does not match the selected identity snapshot"):
            M._bind_physical_identity(changed, expected, "Migration destination")

    def test_identity_is_revalidated_before_raw_open_guard(self):
        expected = {"model": "Acme SSD", "serial": "SERIAL1", "capacity": 1000}
        changed = {"vendor": "Acme", "product": "SSD", "serial": "OTHER", "bytes": 1000}
        with mock.patch.object(M, "drive_info", return_value=changed), \
                mock.patch.object(M, "assert_disk_safe_to_format") as safety:
            with self.assertRaisesRegex(SystemExit, "identity changed"):
                M._revalidate_format_destination(2, expected)
        safety.assert_not_called()

        same = {"vendor": "Acme", "product": "SSD", "serial": "SERIAL1", "bytes": 1000}
        with mock.patch.object(M, "drive_info", return_value=same), \
                mock.patch.object(M, "assert_disk_safe_to_format") as safety:
            M._revalidate_format_destination(2, expected)
        safety.assert_called_once_with(2)


class CaptureResumeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name) / "capture.img"
        self.settings = {
            "version": M._CAPTURE_MANIFEST_VERSION,
            "source": {"model": "Acme HDD", "serial": "SOURCE1", "capacity": 6},
            "output": os.path.normcase(str(self.out.resolve())),
            "total": 6, "chunk": 4 * 1024 * 1024,
            "decrypt": False, "crypto": None, "key_sha256": None,
        }

    def save_prefix(self, data=b"abc"):
        self.out.write_bytes(data)
        M._write_capture_manifest(
            M._capture_manifest_path(self.out),
            M._capture_manifest(self.settings, len(data), hashlib.sha256(data).hexdigest()),
        )

    def test_unrelated_partial_without_manifest_is_rejected(self):
        self.out.write_bytes(b"abc")
        with self.assertRaisesRegex(SystemExit, "no readable resume manifest"):
            M._prepare_capture_resume(self.out, self.settings)
        self.assertEqual(self.out.read_bytes(), b"abc")

    def test_source_or_option_mismatch_is_rejected(self):
        self.save_prefix()
        changed = dict(self.settings, source=dict(self.settings["source"], serial="OTHER"))
        with self.assertRaisesRegex(SystemExit, "does not match"):
            M._prepare_capture_resume(self.out, changed)
        changed = dict(self.settings, decrypt=True, crypto="nor", key_sha256="x")
        with self.assertRaisesRegex(SystemExit, "does not match"):
            M._prepare_capture_resume(self.out, changed)

    def test_tampered_prefix_is_rejected_before_append(self):
        self.save_prefix(b"abc")
        self.out.write_bytes(b"abd")
        with self.assertRaisesRegex(SystemExit, "failed SHA-256"):
            M._prepare_capture_resume(self.out, self.settings)
        self.assertEqual(self.out.read_bytes(), b"abd")

    def test_crash_before_first_commit_resumes_by_discarding_partial_tail(self):
        self.out.write_bytes(b"partial")
        empty_hash = hashlib.sha256(b"").hexdigest()
        M._write_capture_manifest(M._capture_manifest_path(self.out),
                                  M._capture_manifest(self.settings, 0, empty_hash))
        done, hasher = M._prepare_capture_resume(self.out, self.settings)
        self.assertEqual(done, 0)
        self.assertEqual(hasher.hexdigest(), empty_hash)
        self.assertEqual(self.out.read_bytes(), b"")

    def test_uncommitted_tail_is_discarded_only_after_prefix_verification(self):
        self.save_prefix(b"abc")
        self.out.write_bytes(b"abcXYZ")
        done, hasher = M._prepare_capture_resume(self.out, self.settings)
        self.assertEqual(done, 3)
        self.assertEqual(hasher.hexdigest(), hashlib.sha256(b"abc").hexdigest())
        self.assertEqual(self.out.read_bytes(), b"abc")

    def info(self):
        return {"vendor": "Acme", "product": "HDD", "serial": "SOURCE1", "bytes": 6}

    def args(self):
        return SimpleNamespace(disk=1, out=str(self.out), decrypt=False, key=None, crypto="auto")

    def test_verified_resume_appends_and_commits_exact_total(self):
        self.save_prefix(b"abc")

        class Source:
            def read(self, offset, length):
                return b"abcdef"[offset:offset + length]

            def close(self):
                pass

        with mock.patch.object(M, "_require_admin"), \
                mock.patch.object(M, "drive_info", return_value=self.info()), \
                mock.patch.object(M, "RawDrive", return_value=Source()):
            self.assertEqual(M.cmd_capture(self.args()), 0)
        self.assertEqual(self.out.read_bytes(), b"abcdef")
        saved = json.loads(M._capture_manifest_path(self.out).read_text(encoding="utf-8"))
        self.assertEqual(saved["bytes"], 6)
        self.assertEqual(saved["prefix_sha256"], hashlib.sha256(b"abcdef").hexdigest())

    def test_hot_swapped_source_is_rejected_before_raw_open(self):
        args = self.args()
        args.expect_model = "Acme HDD"
        args.expect_serial = "SOURCE1"
        args.expect_size = 6
        changed = dict(self.info(), serial="OTHER")
        with mock.patch.object(M, "_require_admin"), \
                mock.patch.object(M, "drive_info", side_effect=[self.info(), changed]), \
                mock.patch.object(M, "RawDrive") as raw_open:
            with self.assertRaisesRegex(SystemExit, "identity changed"):
                M.cmd_capture(args)
        raw_open.assert_not_called()

    def test_short_reads_never_print_capture_complete(self):
        class ShortSource:
            def read(self, offset, length):
                return b"x" * max(0, length - 1)

            def close(self):
                pass

        with mock.patch.object(M, "_require_admin"), \
                mock.patch.object(M, "drive_info", return_value=self.info()), \
                mock.patch.object(M, "RawDrive", return_value=ShortSource()), \
                mock.patch.object(M.time, "sleep"), \
                mock.patch.object(M, "print") as output:
            with self.assertRaisesRegex(SystemExit, "Too many read errors"):
                M.cmd_capture(self.args())
        messages = [str(call.args[0]) if call.args else "" for call in output.call_args_list]
        self.assertFalse(any("Capture complete" in message for message in messages))
        self.assertEqual(self.out.read_bytes(), b"")
        saved = json.loads(M._capture_manifest_path(self.out).read_text(encoding="utf-8"))
        self.assertEqual(saved["bytes"], 0)


class DecryptImageAtomicTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.src = Path(self.tmp.name) / "encrypted.img"
        self.out = Path(self.tmp.name) / "plain.img"
        self.src.write_bytes(b"A" * 1024)
        self.args = SimpleNamespace(
            image=str(self.src), out=str(self.out), key="unused", crypto="nor", force=False,
        )
        self.keys = {"xts_data": b"D" * 16, "xts_tweak": b"T" * 16, "cbc": b""}
        patches = [
            mock.patch.object(M, "load_key_material", return_value={"keys": self.keys}),
            mock.patch.object(M, "decrypt_blocks", side_effect=lambda data, _sector, _mode, _keys: data),
            mock.patch.object(M, "print"),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_force_success_uses_part_and_replaces_only_after_success(self):
        self.out.write_bytes(b"old")
        self.args.force = True
        self.assertEqual(M.cmd_decrypt_image(self.args), 0)
        self.assertEqual(self.out.read_bytes(), b"A" * 1024)
        self.assertEqual(self.src.read_bytes(), b"A" * 1024)
        self.assertEqual(list(Path(self.tmp.name).glob("*.part")), [])

    def test_no_force_success_uses_atomic_no_overwrite_finalize(self):
        self.assertEqual(M.cmd_decrypt_image(self.args), 0)
        self.assertEqual(self.out.read_bytes(), b"A" * 1024)
        self.assertEqual(self.src.read_bytes(), b"A" * 1024)
        self.assertEqual(list(Path(self.tmp.name).glob("*.part")), [])

    def test_force_rejects_identical_resolved_source_and_output(self):
        self.args.out = str(self.src)
        self.args.force = True
        with self.assertRaisesRegex(SystemExit, "same path"):
            M.cmd_decrypt_image(self.args)
        self.assertEqual(self.src.read_bytes(), b"A" * 1024)

    def test_no_force_preserves_existing_output(self):
        self.out.write_bytes(b"old")
        with self.assertRaisesRegex(SystemExit, "output already exists"):
            M.cmd_decrypt_image(self.args)
        self.assertEqual(self.out.read_bytes(), b"old")

    def test_no_force_race_cannot_replace_a_late_destination(self):
        def destination_appeared(_part, _out):
            self.out.write_bytes(b"concurrent")
            raise FileExistsError("synthetic concurrent destination")

        with mock.patch.object(M.os, "link", side_effect=destination_appeared):
            with self.assertRaises(FileExistsError):
                M.cmd_decrypt_image(self.args)
        self.assertEqual(self.out.read_bytes(), b"concurrent")
        self.assertEqual(self.src.read_bytes(), b"A" * 1024)
        self.assertEqual(list(Path(self.tmp.name).glob("*.part")), [])

    def test_failure_cleans_part_and_preserves_source_and_destination(self):
        self.out.write_bytes(b"old")
        self.args.force = True
        with mock.patch.object(M, "decrypt_blocks", side_effect=ValueError("synthetic decrypt failure")):
            with self.assertRaisesRegex(ValueError, "synthetic decrypt failure"):
                M.cmd_decrypt_image(self.args)
        self.assertEqual(self.src.read_bytes(), b"A" * 1024)
        self.assertEqual(self.out.read_bytes(), b"old")
        self.assertEqual(list(Path(self.tmp.name).glob("*.part")), [])

    def test_short_source_read_does_not_finalize_partial_output(self):
        real_open = open

        class ShortReader:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self, _length):
                return b""

        def controlled_open(path, *args, **kwargs):
            if Path(path).resolve() == self.src.resolve():
                return ShortReader()
            return real_open(path, *args, **kwargs)

        with mock.patch("builtins.open", side_effect=controlled_open):
            with self.assertRaisesRegex(OSError, "short image read"):
                M.cmd_decrypt_image(self.args)
        self.assertFalse(self.out.exists())
        self.assertEqual(self.src.read_bytes(), b"A" * 1024)
        self.assertEqual(list(Path(self.tmp.name).glob("*.part")), [])


if __name__ == "__main__":
    unittest.main()
