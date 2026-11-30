"""Regression tests for path, state, and fail-closed guards."""

from __future__ import annotations

import os
import stat
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock
from uuid import uuid4

from music_manager.analyzer import find_duplicate_groups
from music_manager.cli import main
from music_manager.config import load_config
from music_manager.models import ScanRecord
from music_manager.musicbrainz_client import MusicBrainzCache, MusicBrainzCacheError
from music_manager.reports import (
    QUALITY_BUCKETS,
    write_csv_report,
    write_legacy_analysis_reports,
)
from music_manager.scan_runs import create_scan_run
from music_manager.scanner import _load_metadata, scan_library
from music_manager.models import AnalysisSummary, LibraryAnalysis


def _analysis() -> LibraryAnalysis:
    return LibraryAnalysis(
        records=[],
        duplicate_groups=[],
        missing_metadata=[],
        corrupt_files=[],
        quality_buckets={bucket: 0 for bucket in QUALITY_BUCKETS},
        metadata_completeness={
            field_name: 0.0
            for field_name in ("artist", "title", "album", "date_year", "track_number")
        },
        summary=AnalysisSummary(0, 0, 0, 0, 0, 0),
    )


def _track(name: str, duration: float) -> ScanRecord:
    return ScanRecord(
        path=Path(name),
        extension=".mp3",
        file_type="audio",
        artist="Artist",
        title="Title",
        duration_seconds=duration,
        status="ok",
    )


class GuardRegressionTests(unittest.TestCase):
    def test_scan_run_does_not_write_through_a_parent_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory).resolve()
            source = root / "source"
            outside = root / "outside"
            source.mkdir()
            outside.mkdir()
            link = root / "linked-parent"
            link.symlink_to(outside, target_is_directory=True)

            with self.assertRaisesRegex(ValueError, "symlink"):
                create_scan_run(source, link / "reports")

            self.assertEqual(list(outside.iterdir()), [])

    def test_existing_report_directory_behind_a_parent_symlink_is_rejected(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory).resolve()
            source = root / "source"
            outside = root / "outside"
            source.mkdir()
            reports = outside / "reports"
            reports.mkdir(parents=True)
            marker = reports / "marker.txt"
            marker.write_text("keep", encoding="utf-8")
            link = root / "linked-parent"
            link.symlink_to(outside, target_is_directory=True)

            with self.assertRaisesRegex(ValueError, "symlink"):
                create_scan_run(source, link / "reports")

            self.assertEqual(sorted(reports.iterdir()), [marker])
            self.assertEqual(marker.read_text(encoding="utf-8"), "keep")

    def test_legacy_report_directory_symlink_is_not_followed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            outside = root / "outside"
            outside.mkdir()
            marker = outside / "marker.txt"
            marker.write_text("keep", encoding="utf-8")
            link = root / "reports"
            link.symlink_to(outside, target_is_directory=True)

            with self.assertRaisesRegex(ValueError, "symlink"):
                write_legacy_analysis_reports(_analysis(), link)

            self.assertEqual(marker.read_text(encoding="utf-8"), "keep")
            self.assertFalse((outside / "library_analysis.csv").exists())

    def test_report_file_symlink_is_replaced_without_truncating_its_target(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            outside = root / "outside.txt"
            outside.write_text("KEEP", encoding="utf-8")
            output = root / "reports"
            output.mkdir()
            link = output / "library_scan.csv"
            link.symlink_to(outside)

            write_csv_report([_track("kept.mp3", 1.0)], link)

            self.assertEqual(outside.read_text(encoding="utf-8"), "KEEP")
            self.assertFalse(link.is_symlink())
            self.assertIn("kept.mp3", link.read_text(encoding="utf-8"))

    def test_failed_report_write_preserves_the_previous_file(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            output = Path(temporary_directory)
            report = output / "library_scan.csv"
            report.write_text("ORIGINAL\n", encoding="utf-8")

            with mock.patch(
                "music_manager.reports.csv.DictWriter.writerows",
                side_effect=RuntimeError("boom"),
            ):
                with self.assertRaisesRegex(RuntimeError, "boom"):
                    write_csv_report([_track("kept.mp3", 1.0)], report)

            self.assertEqual(report.read_text(encoding="utf-8"), "ORIGINAL\n")
            self.assertEqual(list(output.glob(".*.tmp")), [])

    def test_cache_parent_symlink_is_not_followed_or_chmodded(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            outside = root / "outside"
            outside.mkdir()
            outside.chmod(0o755)
            link = root / "cache-parent"
            link.symlink_to(outside, target_is_directory=True)

            with self.assertRaises(MusicBrainzCacheError):
                MusicBrainzCache(link / "cache.sqlite3")

            self.assertFalse((outside / "cache.sqlite3").exists())
            self.assertEqual(stat.S_IMODE(outside.stat().st_mode), 0o755)

    def test_fifo_is_not_opened_or_recorded_as_readable_audio(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            source = Path(temporary_directory)
            os.mkfifo(source / "blocked.mp3")
            opened: list[Path] = []

            result = scan_library(
                source,
                metadata_loader=lambda path: opened.append(path),
            )

            self.assertEqual(opened, [])
            self.assertEqual(len(result.records), 1)
            self.assertEqual(result.records[0].status, "error")
            self.assertEqual(result.findings[0].error_code, "unsupported_file")
            error_row = result.to_scan_error_rows()[0]
            self.assertEqual(error_row.error_code, "unsupported_file")

    def test_metadata_open_does_not_follow_a_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            secret = root / "secret.mp3"
            secret.write_bytes(b"SECRET-PAYLOAD")
            link = root / "link.mp3"
            link.symlink_to(secret)
            calls: list[object] = []

            def fake_file(filething: object, *_args: object, **_kwargs: object) -> None:
                calls.append(filething)
                if hasattr(filething, "read"):
                    calls.append(filething.read())
                else:
                    calls.append(Path(os.fspath(filething)).read_bytes())

            with mock.patch("music_manager.scanner.mutagen.File", fake_file):
                with self.assertRaises(OSError):
                    _load_metadata(link)

            self.assertNotIn(b"SECRET-PAYLOAD", calls)

    def test_metadata_open_does_not_block_on_a_fifo(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            fifo = Path(temporary_directory) / "blocked.mp3"
            os.mkfifo(fifo)
            box: dict[str, BaseException] = {}

            def read_fifo() -> None:
                try:
                    _load_metadata(fifo)
                except OSError as error:
                    box["error"] = error

            thread = threading.Thread(target=read_fifo, daemon=True)
            thread.start()
            thread.join(1.0)
            if thread.is_alive():
                writer = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
                os.close(writer)
                thread.join(1.0)
                self.fail("metadata reader blocked on a fifo")

            self.assertIsInstance(box.get("error"), OSError)

    def test_non_finite_duration_tolerance_is_rejected(self) -> None:
        records = (_track("near-a.mp3", 10.0), _track("near-b.mp3", 10.5))
        for value in (float("nan"), float("inf"), float("-inf"), True):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "finite"):
                    find_duplicate_groups(records, value)

        self.assertEqual(len(find_duplicate_groups(records, 3)), 1)

    def test_cli_rejects_non_finite_duration_tolerance(self) -> None:
        with self.assertRaises(SystemExit) as raised:
            main(["analyze", "--duration-tolerance", "nan"])
        self.assertEqual(raised.exception.code, 2)

    def test_duplicate_yaml_keys_and_documents_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            directory = Path(temporary_directory)
            duplicate_keys = directory / "duplicate.yml"
            duplicate_keys.write_text(
                "musicbrainz:\n  enabled: false\n  enabled: true\n",
                encoding="utf-8",
            )
            extra_document = directory / "documents.yml"
            extra_document.write_text(
                "path_mode: relative\n---\nmusicbrainz:\n  enabled: true\n",
                encoding="utf-8",
            )
            valid = directory / "valid.yml"
            valid.write_text(
                "path_mode: relative\nmusicbrainz:\n  enabled: false\n",
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ValueError, "duplicate"):
                load_config(duplicate_keys)
            with self.assertRaisesRegex(ValueError, "document"):
                load_config(extra_document)

            config = load_config(valid)
            self.assertEqual(config.path_mode, "relative")
            self.assertFalse(config.musicbrainz.enabled)

    def test_scan_id_factory_still_allocates_a_real_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory).resolve()
            source = root / "source"
            source.mkdir()
            scan_id = uuid4()

            outcome = create_scan_run(
                source,
                root / "reports",
                scan_id_factory=lambda: scan_id,
            )

            self.assertEqual(outcome.directory, root / "reports" / str(scan_id))
            self.assertTrue((outcome.directory / "scan_manifest.json").is_file())


if __name__ == "__main__":
    unittest.main()
