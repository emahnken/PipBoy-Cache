# PrepperCache
# Copyright (c) 2026 Aaron Morris / A2ThreeD.
# Regression coverage for dated Kiwix archive replacement.

import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import URLError


spec = importlib.util.spec_from_file_location(
    "download_zim_batch", Path(__file__).resolve().parents[1] / "scripts/download_zim_batch.py"
)
downloader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(downloader)


class LatestZimTests(unittest.TestCase):
    directory = "https://example.org/zim/wikipedia/"
    old_name = "wikipedia_en_top_mini_2025-12.zim"
    new_name = "wikipedia_en_top_mini_2026-09.zim"

    def listing(self, *names):
        return "\n".join(f'<a href="{name}">{name}</a>' for name in names)

    def test_newest_month_is_chosen(self):
        listing = self.listing(
            "wikipedia_en_top_mini_2026-06.zim", self.new_name,
            self.old_name, "wikipedia_en_top_mini_2026-01.zim",
        )
        self.assertEqual(
            downloader.latest_dated_url(self.directory + self.old_name, listing),
            self.directory + self.new_name,
        )

    def test_similar_editions_are_ignored(self):
        listing = self.listing(self.new_name, "wikipedia_en_top_maxi_2026-10.zim")
        self.assertEqual(
            downloader.latest_dated_url(self.directory + self.old_name, listing),
            self.directory + self.new_name,
        )

    def test_side_files_are_ignored(self):
        listing = self.listing(self.new_name, "wikipedia_en_top_mini_2026-10.zim.sha256")
        self.assertEqual(
            downloader.latest_dated_url(self.directory + self.old_name, listing),
            self.directory + self.new_name,
        )
        self.assertIsNone(downloader.latest_dated_url(
            self.directory + self.old_name, self.listing(self.new_name + ".sha256")
        ))

    def test_undated_and_absent_editions_return_none(self):
        listing = self.listing(self.new_name)
        for name in ("undated.zim", "wikipedia_fr_top_mini_2025-12.zim"):
            with self.subTest(name=name):
                self.assertIsNone(downloader.latest_dated_url(self.directory + name, listing))

    def run_download(self, root, statuses, listing=None, error=None):
        staging = root / ".preppercache-download-tmp"
        staging.mkdir()
        calls = []

        def wget(command, **kwargs):
            calls.append(command[-1])
            status = statuses[len(calls) - 1]
            kwargs["stdout"].write(f"  HTTP/1.1 {status}\n".encode())
            kwargs["stdout"].flush()
            if status == "200 OK":
                (staging / command[-1].rsplit("/", 1)[-1]).write_bytes(b"archive")
            process = MagicMock()
            process.__enter__.return_value = process
            process.wait.return_value = 0 if status == "200 OK" else 8
            return process

        response = MagicMock()
        response.__enter__.return_value.read.return_value = (listing or "").encode()
        with patch.object(downloader.subprocess, "Popen", side_effect=wget), \
                patch.object(downloader, "urlopen", return_value=response, side_effect=error) as lookup, \
                patch("builtins.print"):
            result = downloader.download(self.directory + self.old_name, root / self.old_name, 1, 1)
        return result, calls, lookup

    def test_404_retries_new_name_and_publishes_archive(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result, calls, lookup = self.run_download(
                root, ["404 Not Found", "200 OK"], self.listing(self.new_name)
            )
            self.assertTrue(result)
            self.assertEqual(calls, [self.directory + self.old_name, self.directory + self.new_name])
            lookup.assert_called_once_with(self.directory, timeout=30)
            self.assertEqual((root / self.new_name).read_bytes(), b"archive")
            self.assertFalse((root / self.old_name).exists())

    def test_second_404_does_not_lookup_or_retry_again(self):
        with tempfile.TemporaryDirectory() as directory:
            result, calls, lookup = self.run_download(
                Path(directory), ["404 Not Found", "404 Not Found"], self.listing(self.new_name)
            )
            self.assertFalse(result)
            self.assertEqual(len(calls), 2)
            lookup.assert_called_once()

    def test_listing_errors_leave_download_failed(self):
        for error in (URLError("unavailable"), OSError("unavailable")):
            with self.subTest(error=error), tempfile.TemporaryDirectory() as directory:
                result, calls, lookup = self.run_download(
                    Path(directory), ["404 Not Found"], error=error
                )
                self.assertFalse(result)
                self.assertEqual(len(calls), 1)
                lookup.assert_called_once()

    def test_other_http_errors_do_not_fetch_listing(self):
        with tempfile.TemporaryDirectory() as directory:
            result, calls, lookup = self.run_download(Path(directory), ["503 Unavailable"])
            self.assertFalse(result)
            self.assertEqual(len(calls), 1)
            lookup.assert_not_called()


if __name__ == "__main__":
    unittest.main()
