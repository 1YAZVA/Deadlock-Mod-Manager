# -*- coding: utf-8 -*-
"""Определение Steam/Deadlock и запуск игры.

Пути:
  HKCU\\Software\\Valve\\Steam -> SteamPath
  <SteamPath>/steamapps/libraryfolders.vdf -> список библиотек
  <библиотека>/steamapps/common/Deadlock   -> каталог игры
Моды кладутся в: <игра>/game/citadel/addons/
"""
from __future__ import annotations

import os
import re
import time
from pathlib import Path

from dlmm.config import DEFAULT_GAME_DIR_NAME, STEAM_APPID

_VDF_PATH_RE = re.compile(r'"path"\s+"([^"]+)"', re.IGNORECASE)
_INSTALLDIR_RE = re.compile(r'"installdir"\s+"([^"]+)"', re.IGNORECASE)


def is_windows() -> bool:
    return os.name == "nt"


def find_steam_path() -> Path | None:
    """SteamPath из реестра Windows (HKCU, затем HKLM)."""
    if not is_windows():
        return None
    try:
        import winreg  # noqa: PLC0415
    except ImportError:
        return None

    for hive, subkey in (
        (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
        # 32-битный Steam на 64-битной Windows живёт в WOW6432Node.
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\Valve\Steam"),
    ):
        try:
            with winreg.OpenKey(hive, subkey) as key:
                value, _ = winreg.QueryValueEx(key, "SteamPath")
                return Path(value.replace("/", "\\"))
        except OSError:
            continue
    return None


def get_library_folders(steam_path: Path) -> list[Path]:
    """Все библиотеки Steam из libraryfolders.vdf + сама папка Steam."""
    libraries: list[Path] = [steam_path]
    vdf = steam_path / "steamapps" / "libraryfolders.vdf"
    if not vdf.exists():
        vdf = steam_path / "steamapps" / "library.vdf"
    if vdf.exists():
        try:
            text = vdf.read_text(encoding="utf-8", errors="ignore")
            for raw in _VDF_PATH_RE.findall(text):
                path = Path(raw.replace("\\\\", "\\"))
                if path not in libraries:
                    libraries.append(path)
        except OSError:
            pass
    return [lib for lib in libraries if (lib / "steamapps").exists()]


def _install_dir_from_manifest(steamapps: Path) -> str | None:
    """Имя папки игры из appmanifest_1422450.acf (Steam хранит там installdir)."""
    manifest = steamapps / f"appmanifest_{STEAM_APPID}.acf"
    try:
        text = manifest.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    match = _INSTALLDIR_RE.search(text)
    if not match:
        return None
    return match.group(1).replace("\\\\", "\\")


def find_game_dir(game_dir_name: str | None = None) -> Path | None:
    """Ищет каталог Deadlock во всех библиотеках Steam.

    Сначала читаем appmanifest (имя папки может быть любым — сейчас Valve
    ставит игру в ``steamapps/common/Deadlock``), затем пробуем известные
    имена и, наконец, ищем любую папку с ``game/citadel``.
    """
    steam = find_steam_path()
    if steam is None:
        return None
    names = [game_dir_name] if game_dir_name else [DEFAULT_GAME_DIR_NAME, "Citadel"]
    for lib in get_library_folders(steam):
        steamapps = lib / "steamapps"
        common = steamapps / "common"
        install_dir = _install_dir_from_manifest(steamapps)
        if install_dir:
            candidate = common / install_dir
            if is_game_dir(candidate):
                return candidate
        for name in names:
            if not name:
                continue
            candidate = common / name
            if is_game_dir(candidate):
                return candidate
        try:
            for child in common.iterdir():
                if child.is_dir() and is_game_dir(child):
                    return child
        except OSError:
            pass
    return None


def normalize_game_dir(path: str | Path | None) -> Path | None:
    """Возвращает корень игры (…/steamapps/common/Deadlock) или None.

    Пользователь может выбрать в проводнике саму Citadel, внутреннюю
    `game/citadel` или папку `addons` — все варианты приводим к корню игры,
    иначе моды попали бы в несуществующий `<выбранная>/game/citadel/addons`.
    """
    if not path:
        return None
    candidate = Path(path)
    if not candidate.is_dir():
        return None
    if (candidate / "game" / "citadel").is_dir():
        return candidate
    if candidate.name.lower() == "citadel" and candidate.parent.name.lower() == "game":
        root = candidate.parent.parent
        if (root / "game" / "citadel").is_dir():
            return root
    if candidate.name.lower() == "addons" and candidate.parent.name.lower() == "citadel":
        root = candidate.parent.parent.parent
        if (root / "game" / "citadel").is_dir():
            return root
    return None


def is_game_dir(path: str | Path | None) -> bool:
    """Похожа ли папка на каталог Deadlock (Citadel).

    Проверяем наличие game/citadel, а не только существование пути: иначе
    случайно выбранная папка превращалась в «игру» с пустым addons.
    """
    return normalize_game_dir(path) is not None


def launch_game() -> bool:
    """Запуск Deadlock через Steam: steam://rungameid/1422450.

    Возвращает False, если Windows не смогла передать ссылку Steam
    (например, Steam не установлен) — вызывающий код покажет ошибку.
    """
    url = f"steam://rungameid/{STEAM_APPID}"
    try:
        if is_windows():
            os.startfile(url)  # type: ignore[attr-defined]  # noqa: S606
        else:
            import webbrowser  # noqa: PLC0415

            webbrowser.open(url)
        return True
    except OSError:
        return False


def is_game_running(process_name: str = "citadel.exe") -> bool:
    """Запущен ли процесс игры (psutil; если недоступен — False)."""
    try:
        import psutil  # noqa: PLC0415
    except ImportError:
        return False

    name = process_name.lower()
    for proc in psutil.process_iter(["name"]):
        try:
            if (proc.info.get("name") or "").lower() == name:
                return True
        except (psutil.NoSuchProcess, psutil.AccessDenied):  # pragma: no cover
            continue
    return False


def wait_game_exit(
    process_name: str,
    timeout_s: int = 180,
    poll_s: float = 2.0,
) -> bool:
    """Ждёт завершения игровой сессии.

    Сначала до timeout_s ждём появления процесса игры (Steam мог ещё грузиться),
    затем ждём его исчезновения. True — игра стартовала и завершилась,
    False — процесс так и не появился за отведённое время.
    """
    deadline = time.monotonic() + max(30, timeout_s)
    seen = False
    while time.monotonic() < deadline:
        if is_game_running(process_name):
            seen = True
            break
        time.sleep(poll_s)
    if not seen:
        return False
    while is_game_running(process_name):
        time.sleep(poll_s)
    return True
