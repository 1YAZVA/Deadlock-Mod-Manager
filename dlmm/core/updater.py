# -*- coding: utf-8 -*-
"""Проверка и установка обновлений с GitHub Releases.

Приложение раздаётся через релизы GitHub: установщик ``Setup_DLMM.exe``
лежит в ассетах последнего релиза. Здесь мы:

* спрашиваем ``releases/latest`` у GitHub API и сравниваем версии;
* скачиваем установщик с прогрессом (можно отменить);
* запускаем тихую установку и перезапускаем приложение после неё.

Всё сетевое и файловое — в фоновых потоках (см. ``dlmm.ui.workers``),
чтобы интерфейс не подвисал.
"""
from __future__ import annotations

import locale
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

import requests

from dlmm import __version__

GITHUB_REPO = "1YAZVA/Deadlock-Mod-Manager"
RELEASES_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{GITHUB_REPO}/releases/latest"
INSTALLER_NAME = "Setup_DLMM.exe"

_VERSION_RE = re.compile(r"(\d+(?:\.\d+)*)")
_HEADERS = {
    "User-Agent": f"DeadlockModManager/{__version__}",
    "Accept": "application/vnd.github+json",
}


class UpdateError(RuntimeError):
    """Ошибка проверки/скачивания обновления."""


class UpdateCancelled(UpdateError):
    """Пользователь отменил скачивание обновления."""


@dataclass(frozen=True)
class UpdateInfo:
    """Сведения о доступном релизе."""

    version: str                 # без ведущей «v», например 1.2.0
    tag: str                     # как в GitHub, например v1.2.0
    release_url: str
    notes: str = ""
    installer_url: str = ""
    installer_name: str = INSTALLER_NAME
    installer_size: int = 0

    @property
    def display_version(self) -> str:
        return self.version if self.version.lower().startswith("v") else f"v{self.version}"


def parse_version(text: str) -> tuple[int, ...]:
    """'v1.2.3' / 'release 1.2' -> (1, 2, 3) / (1, 2)."""
    match = _VERSION_RE.search(str(text or ""))
    if not match:
        return ()
    return tuple(int(part) for part in match.group(1).split("."))


def is_newer(latest: str, current: str) -> bool:
    """Сравнивает версии по числовым компонентам (1.10 > 1.9)."""
    new = parse_version(latest)
    old = parse_version(current)
    if not new:
        return False
    length = max(len(new), len(old))
    padded_new = new + (0,) * (length - len(new))
    padded_old = old + (0,) * (length - len(old))
    return padded_new > padded_old


def _pick_installer(assets: list) -> dict | None:
    """Ищет Setup_DLMM.exe, иначе любой .exe в ассетах релиза."""
    candidates = []
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "")
        url = str(asset.get("browser_download_url") or "")
        if not name or not url:
            continue
        if name.lower() == INSTALLER_NAME.lower():
            return asset
        if name.lower().endswith(".exe"):
            candidates.append(asset)
    return candidates[0] if candidates else None


def check_for_update(
    current_version: str = __version__,
    timeout: float = 8.0,
) -> UpdateInfo | None:
    """Возвращает информацию о более новом релизе или None.

    Ошибки сети/HTTP поднимаются как UpdateError — вызывающий код решает,
    показывать их пользователю или молча игнорировать (при старте).
    """
    try:
        response = requests.get(RELEASES_API, headers=_HEADERS, timeout=timeout)
    except requests.RequestException as exc:
        raise UpdateError(f"Не удалось проверить обновления: {exc}") from exc

    if response.status_code == 404:
        return None  # релизов ещё нет
    try:
        response.raise_for_status()
    except requests.RequestException as exc:
        raise UpdateError(f"GitHub ответил ошибкой: {exc}") from exc

    try:
        data = response.json()
    except ValueError as exc:
        raise UpdateError("GitHub вернул некорректный ответ") from exc
    if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
        return None

    tag = str(data.get("tag_name") or data.get("name") or "").strip()
    if not tag or not is_newer(tag, current_version):
        return None

    installer = _pick_installer(data.get("assets") or [])
    notes = str(data.get("body") or "").strip()
    if len(notes) > 1200:
        notes = notes[:1200].rstrip() + "…"

    return UpdateInfo(
        version=tag.lstrip("vV"),
        tag=tag,
        release_url=str(data.get("html_url") or RELEASES_PAGE),
        notes=notes,
        installer_url=str((installer or {}).get("browser_download_url") or ""),
        installer_name=str((installer or {}).get("name") or INSTALLER_NAME),
        installer_size=int((installer or {}).get("size") or 0),
    )


def download_update(
    info: UpdateInfo,
    dest: Path,
    progress_cb=None,      # progress_cb(done_bytes, total_bytes)
    cancel_cb=None,        # cancel_cb() -> bool (True = отмена)
) -> Path:
    """Скачивает установщик обновления в dest (через .part)."""
    if not info.installer_url:
        raise UpdateError(
            "В релизе нет установщика Setup_DLMM.exe — скачайте его со страницы релиза."
        )
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    done = 0
    total = info.installer_size

    try:
        with requests.get(
            info.installer_url,
            stream=True,
            timeout=(10, 90),
            allow_redirects=True,
            headers={"Accept-Encoding": "identity"},
        ) as response:
            response.raise_for_status()
            total = int(response.headers.get("Content-Length") or total or 0)
            with open(tmp, "wb") as handle:
                for chunk in response.iter_content(chunk_size=256 * 1024):
                    if cancel_cb is not None and cancel_cb():
                        raise UpdateCancelled("Загрузка обновления отменена")
                    if not chunk:
                        continue
                    handle.write(chunk)
                    done += len(chunk)
                    if progress_cb is not None:
                        progress_cb(done, total)
        if total > 0 and done != total:
            raise UpdateError(
                f"Установщик скачан не полностью ({done} из {total} байт)"
            )
        os.replace(tmp, dest)
        return dest
    except UpdateError:
        raise
    except requests.RequestException as exc:
        raise UpdateError(f"Ошибка скачивания обновления: {exc}") from exc
    except OSError as exc:
        raise UpdateError(f"Не удалось сохранить обновление: {exc}") from exc
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def build_installer_script(
    installer: Path,
    app_exe: Path | None,
    wait_pid: int | None = None,
) -> str:
    """Команда для cmd.exe: дождаться выхода, тихо установить, перезапустить.

    Приложение перед обновлением завершается, поэтому установщик запускает
    отдельный cmd-процесс. Он ждёт завершения процесса приложения (``wait_pid``),
    ставит обновление без окон и снова открывает уже новую версию.
    """
    quote = subprocess.list2cmdline
    lines = ["@echo off"]
    if wait_pid:
        lines.extend(
            [
                "set /a _dlmm_wait=0",
                ":wait_app",
                (
                    f'tasklist /FI "PID eq {wait_pid}" /FO CSV /NH 2>nul '
                    f'| find "{wait_pid}" >nul'
                ),
                "if errorlevel 1 goto app_closed",
                "set /a _dlmm_wait+=1",
                "if %_dlmm_wait% GEQ 15 goto app_closed",
                "ping 127.0.0.1 -n 2 >nul",
                "goto wait_app",
                ":app_closed",
            ]
        )
    else:
        lines.append("ping 127.0.0.1 -n 3 >nul")
    lines.append(
        f'start "" /wait {quote([str(installer)])} '
        "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CLOSEAPPLICATIONS"
    )
    if app_exe is not None:
        lines.append(f'start "" {quote([str(app_exe)])}')
    lines.append('del "%~f0" >nul 2>&1')
    return "\r\n".join(lines) + "\r\n"


def current_app_exe() -> Path | None:
    """Путь к .exe, который нужно запустить после обновления.

    В собранном приложении это sys.executable. При запуске из исходников
    обновляем установленную копию, если она есть.
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable)
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidate = (
            Path(local) / "Programs" / "Deadlock Mod Manager" / "DeadlockModManager.exe"
        )
        if candidate.exists():
            return candidate
    return None


def launch_installer_and_restart(
    installer: Path,
    app_exe: Path | None = None,
) -> Path:
    """Запускает тихую установку в отдельном процессе и возвращает путь к .cmd."""
    installer = Path(installer)
    if not installer.exists():
        raise UpdateError("Установщик обновления не найден")
    if app_exe is None:
        app_exe = current_app_exe()

    script = Path(tempfile.gettempdir()) / f"dlmm_update_{os.getpid()}.cmd"
    text = build_installer_script(installer, app_exe, wait_pid=os.getpid())
    try:
        encoding = "mbcs" if sys.platform == "win32" else locale.getpreferredencoding(False)
        script.write_text(text, encoding=encoding, errors="replace")
    except OSError as exc:
        raise UpdateError(f"Не удалось подготовить установку: {exc}") from exc

    flags = 0
    if sys.platform == "win32":
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
    try:
        subprocess.Popen(
            ["cmd.exe", "/c", str(script)],
            close_fds=True,
            creationflags=flags,
        )
    except OSError as exc:
        raise UpdateError(f"Не удалось запустить установщик: {exc}") from exc
    return script
