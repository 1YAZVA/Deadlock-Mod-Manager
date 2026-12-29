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
_VDF_LEGACY_RE = re.compile(r'^[ \t]*"\d+"[ \t]+"([^"]+)"[ \t]*$', re.MULTILINE)
_INSTALLDIR_RE = re.compile(r'"installdir"\s+"([^"]+)"', re.IGNORECASE)


def is_windows() -> bool:
    return os.name == "nt"


def find_steam_path() -> Path | None:
    """SteamPath из реестра Windows (HKCU, затем HKLM)."""
    candidates: list[Path] = []
    if is_windows():
        try:
            import winreg  # noqa: PLC0415
        except ImportError:
            winreg = None
        if winreg is not None:
            for hive, subkey in (
                (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam"),
                (winreg.HKEY_LOCAL_MACHINE, r"Software\Valve\Steam"),
            ):
                try:
                    with winreg.OpenKey(hive, subkey) as key:
                        for name in ("SteamPath", "InstallPath"):
                            try:
                                value, _ = winreg.QueryValueEx(key, name)
                                if isinstance(value, str) and value:
                                    candidates.append(Path(value))
                            except OSError:
                                continue
                except OSError:
                    continue
        for env in ("ProgramFiles(x86)", "ProgramFiles", "ProgramW6432"):
            if os.environ.get(env):
                candidates.append(Path(os.environ[env]) / "Steam")
    else:
        candidates.extend((
            Path.home() / ".local" / "share" / "Steam",
            Path.home() / ".steam" / "steam",
            Path.home() / ".var" / "app" / "com.valvesoftware.Steam" / "data" / "Steam",
            Path.home() / "Library" / "Application Support" / "Steam",
        ))
    return next((p for p in candidates if (p / "steamapps").is_dir()), None)


def get_library_folders(steam_path: Path) -> list[Path]:
    """Все библиотеки Steam из libraryfolders.vdf + сама папка Steam."""
    libraries: list[Path] = [steam_path]
    vdf = steam_path / "steamapps" / "libraryfolders.vdf"
    if not vdf.exists():
        vdf = steam_path / "steamapps" / "library.vdf"
    if vdf.exists():
        try:
            text = vdf.read_text(encoding="utf-8", errors="ignore")
            raw_paths = _VDF_PATH_RE.findall(text)
            if not raw_paths:
                raw_paths = _VDF_LEGACY_RE.findall(text)
            for raw in raw_paths:
                path = Path(raw.replace("\\\\", "\\"))
                if path.is_absolute() and path not in libraries:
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
    libraries = get_library_folders(steam)
    # Steam может иметь несколько библиотек: сначала ищем подтверждённую
    # манифестом установку во ВСЕХ, чтобы не выбрать старую копию на C:.
    for lib in libraries:
        steamapps = lib / "steamapps"
        install_dir = _install_dir_from_manifest(steamapps)
        if install_dir and not any(c in install_dir for c in "/\\:") and install_dir not in (".", ".."):
            candidate = steamapps / "common" / install_dir
            if is_game_dir(candidate):
                return candidate
    for lib in libraries:
        common = lib / "steamapps" / "common"
        for name in names:
            if not name:
                continue
            candidate = common / name
            if is_game_dir(candidate):
                return candidate
    for lib in libraries:
        common = lib / "steamapps" / "common"
        try:
            for child in sorted(common.iterdir()):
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
    candidate = Path(path).expanduser()
    if (candidate / "game" / "citadel").is_dir():
        return candidate
    # Разрешаем выбрать game, citadel, addons (в том числе ещё не созданную)
    # или папку, куда временно убраны моды, но не произвольный предок.
    if candidate.name.lower() == "game":
        root = candidate.parent
    elif candidate.name.lower() == "citadel" and candidate.parent.name.lower() == "game":
        root = candidate.parent.parent
    elif (
        candidate.name.lower() in ("addons", "addons_vanilla_backup")
        and candidate.parent.name.lower() == "citadel"
        and candidate.parent.parent.name.lower() == "game"
    ):
        root = candidate.parent.parent.parent
    else:
        return None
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
