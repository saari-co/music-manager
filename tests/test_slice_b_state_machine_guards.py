"""Regression guards for Slice B path, consent, and close-state failures."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from music_manager.artifact_schema import ArtifactValidationError
from music_manager.matcher import (
    MusicBrainzBoundaryError,
    prepare_musicbrainz_preflight,
)
from music_manager.musicbrainz_orchestration import run_musicbrainz_match


FIXTURES = Path(__file__).parent / "fixtures" / "v0_3" / "valid"
SCAN_ID = "12345678-1234-4abc-8def-1234567890ab"


class _RecordingClient:
    """Injected client that returns no candidates and records closure."""

    def __init__(self) -> None:
        self.closed = False

    def search_release_groups(
        self,
        album_artist: str,
        album_title: str,
        limit: int,
    ) -> tuple:
        return ()

    def search_recordings(
        self,
        track_artist: str,
        track_title: str,
        limit: int,
    ) -> tuple:
        return ()

    def close(self) -> None:
        self.closed = True


class _FailingSearchClient(_RecordingClient):
    """Search fails with a pipeline error, then close fails too."""

    def search_release_groups(
        self,
        album_artist: str,
        album_title: str,
        limit: int,
    ) -> tuple:
        raise RuntimeError("retrieval failed")

    def close(self) -> None:
        raise OSError("close failed")


class SliceBStateMachineGuardTests(unittest.TestCase):
    def test_parent_symlink_is_rejected_before_client_or_writes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            real_run = root / "real" / SCAN_ID
            shutil.copytree(FIXTURES, real_run)
            manifest_before = (real_run / "scan_manifest.json").read_bytes()
            linked_parent = root / "linked-parent"
            os.symlink(real_run.parent, linked_parent)
            factory = mock.Mock(return_value=_RecordingClient())

            with self.assertRaisesRegex(ArtifactValidationError, "symlink"):
                run_musicbrainz_match(
                    linked_parent / SCAN_ID,
                    enabled=True,
                    consent_source="cli",
                    client_factory=factory,
                )

            factory.assert_not_called()
            self.assertEqual(
                (real_run / "scan_manifest.json").read_bytes(),
                manifest_before,
            )
            self.assertFalse(
                (real_run / "musicbrainz_match_results.csv").exists()
            )

    def test_symlinked_manifest_is_not_followed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            run_directory = root / SCAN_ID
            shutil.copytree(FIXTURES, run_directory)
            manifest_path = run_directory / "scan_manifest.json"
            outside = root / "outside-manifest.json"
            outside.write_bytes(manifest_path.read_bytes())
            manifest_path.unlink()
            os.symlink(outside, manifest_path)
            factory = mock.Mock(return_value=_RecordingClient())

            with self.assertRaisesRegex(ArtifactValidationError, "symlink"):
                run_musicbrainz_match(
                    run_directory,
                    enabled=True,
                    consent_source="cli",
                    client_factory=factory,
                )

            factory.assert_not_called()
            self.assertTrue(manifest_path.is_symlink())
            self.assertEqual(outside.read_bytes(), manifest_path.read_bytes())
            self.assertFalse(
                (run_directory / "musicbrainz_match_results.csv").exists()
            )

    def test_non_boolean_consent_does_not_open_the_run(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            run_directory = Path(temporary_directory) / SCAN_ID
            shutil.copytree(FIXTURES, run_directory)
            manifest_before = (run_directory / "scan_manifest.json").read_bytes()
            factory = mock.Mock(return_value=_RecordingClient())

            for enabled in ("false", 1):
                with self.subTest(enabled=enabled):
                    with self.assertRaisesRegex(
                        MusicBrainzBoundaryError,
                        "boolean",
                    ):
                        run_musicbrainz_match(
                            run_directory,
                            enabled=enabled,  # type: ignore[arg-type]
                            consent_source="cli",
                            client_factory=factory,
                        )

            factory.assert_not_called()
            self.assertEqual(
                (run_directory / "scan_manifest.json").read_bytes(),
                manifest_before,
            )
            self.assertFalse(
                (run_directory / "musicbrainz_match_results.csv").exists()
            )

    def test_client_close_failure_keeps_the_pipeline_error(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            run_directory = Path(temporary_directory) / SCAN_ID
            shutil.copytree(FIXTURES, run_directory)

            with self.assertRaises(RuntimeError) as caught:
                run_musicbrainz_match(
                    run_directory,
                    enabled=True,
                    consent_source="cli",
                    client_factory=lambda **_kwargs: _FailingSearchClient(),
                )

            notes = "\n".join(getattr(caught.exception, "__notes__", ()))
            self.assertIn("OSError", notes)
            self.assertNotIn("close failed", notes)

    def test_symlinked_run_directory_is_rejected_before_client_access(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            real_run = root / "real" / SCAN_ID
            shutil.copytree(FIXTURES, real_run)
            linked_run = root / SCAN_ID
            os.symlink(real_run, linked_run)
            factory = mock.Mock(return_value=_RecordingClient())

            with self.assertRaisesRegex(ArtifactValidationError, "symlink"):
                run_musicbrainz_match(
                    linked_run,
                    enabled=True,
                    consent_source="cli",
                    client_factory=factory,
                )

            factory.assert_not_called()
            self.assertFalse(
                (real_run / "musicbrainz_match_results.csv").exists()
            )

    def test_normal_temporary_run_still_passes_preflight(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            run_directory = Path(temporary_directory) / SCAN_ID
            shutil.copytree(FIXTURES, run_directory)

            preflight = prepare_musicbrainz_preflight(
                run_directory,
                enabled=True,
                consent_source="config",
            )

            self.assertEqual(preflight.run_directory, run_directory)
            self.assertEqual(preflight.consent_source, "config")


if __name__ == "__main__":
    unittest.main()
