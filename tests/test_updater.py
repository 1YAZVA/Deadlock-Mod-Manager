# -*- coding: utf-8 -*-
"""Тесты проверки обновлений GitHub Releases."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dlmm.core import updater


class _FakeResponse:
    def __init__(self, status_code: int, data=None) -> None:
        self.status_code = status_code
        self._data = data

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise updater.requests.HTTPError(f"HTTP {self.status_code}")

    def json(self):
        return self._data


def _release(tag: str, *, draft: bool = False, prerelease: bool = False, assets=None):
    return {
        "tag_name": tag,
        "name": tag,
        "draft": draft,
        "prerelease": prerelease,
        "html_url": f"https://github.com/1YAZVA/Deadlock-Mod-Manager/releases/tag/{tag}",
        "body": "Что нового",
        "assets": assets
        if assets is not None
        else [
            {
                "name": "Setup_DLMM.exe",
                "browser_download_url": "https://example.com/Setup_DLMM.exe",
                "size": 1234,
            }
        ],
    }


class VersionTests(unittest.TestCase):
    def test_parse_version(self) -> None:
        self.assertEqual(updater.parse_version("v1.2.3"), (1, 2, 3))
        self.assertEqual(updater.parse_version("release 1.10"), (1, 10))
        self.assertEqual(updater.parse_version(""), ())

    def test_is_newer_compares_numerically(self) -> None:
        self.assertTrue(updater.is_newer("v1.10.0", "1.9.9"))
        self.assertTrue(updater.is_newer("v1.2.0", "1.1.0"))
        self.assertFalse(updater.is_newer("v1.1.0", "1.1.0"))
        self.assertFalse(updater.is_newer("v1.0.9", "1.1.0"))
        self.assertFalse(updater.is_newer("", "1.1.0"))


class CheckUpdateTests(unittest.TestCase):
    def test_returns_newer_release_with_installer(self) -> None:
        response = _FakeResponse(200, _release("v1.2.0"))
        with mock.patch.object(updater.requests, "get", return_value=response) as get:
            info = updater.check_for_update("1.1.0")
        self.assertIsNotNone(info)
        assert info is not None
        self.assertEqual(info.version, "1.2.0")
        self.assertEqual(info.display_version, "v1.2.0")
        self.assertEqual(info.installer_name, "Setup_DLMM.exe")
        self.assertEqual(info.installer_url, "https://example.com/Setup_DLMM.exe")
        self.assertEqual(info.installer_size, 1234)
        self.assertIn("User-Agent", get.call_args.kwargs["headers"])

    def test_ignores_same_or_older_version(self) -> None:
        for tag in ("v1.1.0", "v1.0.9"):
            response = _FakeResponse(200, _release(tag))
            with mock.patch.object(updater.requests, "get", return_value=response):
                self.assertIsNone(updater.check_for_update("1.1.0"))

    def test_ignores_draft_and_prerelease(self) -> None:
        for kwargs in ({"draft": True}, {"prerelease": True}):
            response = _FakeResponse(200, _release("v9.0.0", **kwargs))
            with mock.patch.object(updater.requests, "get", return_value=response):
                self.assertIsNone(updater.check_for_update("1.1.0"))

    def test_404_means_no_releases_yet(self) -> None:
        response = _FakeResponse(404)
        with mock.patch.object(updater.requests, "get", return_value=response):
            self.assertIsNone(updater.check_for_update("1.1.0"))

    def test_network_error_is_reported(self) -> None:
        with mock.patch.object(
            updater.requests, "get", side_effect=updater.requests.RequestException("no net")
        ):
            with self.assertRaises(updater.UpdateError):
                updater.check_for_update("1.1.0")


class _StreamResponse:
    status_code = 200

    def __init__(self, chunks, total: int) -> None:
        self._chunks = chunks
        self.headers = {"Content-Length": str(total)}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def raise_for_status(self) -> None:
        return None

    def iter_content(self, chunk_size: int):
        yield from self._chunks


class DownloadTests(unittest.TestCase):
    def test_downloads_installer_and_reports_progress(self) -> None:
        info = updater.UpdateInfo(
            version="1.2.0",
            tag="v1.2.0",
            release_url="https://example.com/release",
            installer_url="https://example.com/Setup_DLMM.exe",
            installer_size=6,
        )
        progress = []
        response = _StreamResponse([b"abc", b"def"], total=6)
        with mock.patch.object(updater.requests, "get", return_value=response):
            with tempfile.TemporaryDirectory() as tmp:
                dest = Path(tmp) / "Setup_DLMM.exe"
                result = updater.download_update(
                    info,
                    dest,
                    progress_cb=lambda done, total: progress.append((done, total)),
                )
                self.assertEqual(result, dest)
                self.assertEqual(dest.read_bytes(), b"abcdef")
        self.assertEqual(progress, [(3, 6), (6, 6)])

    def test_missing_installer_url_is_an_error(self) -> None:
        info = updater.UpdateInfo(
            version="1.2.0", tag="v1.2.0", release_url="https://example.com/release"
        )
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(updater.UpdateError):
                updater.download_update(info, Path(tmp) / "Setup_DLMM.exe")


class InstallerCommandTests(unittest.TestCase):
    def test_installs_silently_into_current_folder(self) -> None:
        args = updater.build_installer_args(
            Path(r"C:\Temp\Setup_DLMM.exe"),
            Path(r"D:\Deadlock-Mod-Manager\Deadlock Mod Manager\DeadlockModManager.exe"),
        )
        self.assertEqual(args[0], r"C:\Temp\Setup_DLMM.exe")
        for flag in (
            "/VERYSILENT",
            "/SUPPRESSMSGBOXES",
            "/NORESTART",
            "/CLOSEAPPLICATIONS",
        ):
            self.assertIn(flag, args)
        # Обновление должно ставиться туда же, откуда запущено приложение,
        # даже если это другой диск, а не папка по умолчанию.
        self.assertIn(r"/DIR=D:\Deadlock-Mod-Manager\Deadlock Mod Manager", args)
        self.assertIn(r"/LOG=C:\Temp\install.log", args)

    def test_without_app_exe_has_no_dir(self) -> None:
        args = updater.build_installer_args(Path(r"C:\Temp\Setup_DLMM.exe"), None)
        self.assertFalse([arg for arg in args if arg.startswith("/DIR=")])
        self.assertTrue([arg for arg in args if arg.startswith("/LOG=")])

    def test_launch_starts_installer_process(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            installer = Path(tmp) / "Setup_DLMM.exe"
            installer.write_bytes(b"MZ")
            with mock.patch.object(updater.subprocess, "Popen") as popen:
                result = updater.launch_installer_and_restart(
                    installer, Path(r"C:\Apps\DeadlockModManager.exe")
                )
            self.assertEqual(result, installer)
            popen.assert_called_once()
            called_args = popen.call_args.args[0]
            self.assertEqual(called_args[0], str(installer))
            self.assertIn("/VERYSILENT", called_args)

    def test_missing_installer_is_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(updater.UpdateError):
                updater.launch_installer_and_restart(Path(tmp) / "missing.exe")


if __name__ == "__main__":
    unittest.main()
