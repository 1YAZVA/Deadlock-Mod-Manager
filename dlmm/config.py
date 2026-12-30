# -*- coding: utf-8 -*-
"""Константы игры, настройки приложения и пути к данным (%APPDATA%)."""
from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

APP_NAME = "Deadlock Mod Manager"
APP_ID = "DeadlockModManager"

# --- Константы игры ---------------------------------------------------------
STEAM_APPID = 1422450            # Deadlock в Steam (steam://rungameid/1422450)
GAMEBANANA_GAME_ID = 20948       # раздел Deadlock на GameBanana (apiv11)

# Категории модов Deadlock на GameBanana. Порядок и подписи повторяют
# deadlockru.ru: (подпись, имя категории в API, id категории).
MOD_CATEGORIES = (
    ("Все", "", 0),
    ("Скины", "Skins", 33295),
    ("Интерфейс", "HUD", 31713),
    ("Модели", "Model Replacement", 33154),
    ("Улучшения", "Quality of Life/Fixes", 46154),
    ("Разное", "Other/Misc", 31710),
    ("Карты", "Maps", 37225),
    ("Геймплей", "Gameplay Modifications", 33331),
    ("Анимации", "Animations", 47611),
)

# Сортировки каталога (алиасы из Mod/ListFilterConfig).
MOD_SORTS = (
    ("Популярные", "Generic_MostLiked"),
    ("Новые", "Generic_Newest"),
    ("Обновлённые", "Generic_LatestModified"),
)

DEFAULT_GAME_DIR_NAME = "Deadlock"            # steamapps/common/Deadlock
DEFAULT_PROCESS_NAME = "citadel.exe"         # процесс игры для Vanilla-режима
ADDONS_SUBPATH = Path("game") / "citadel" / "addons"  # куда кладутся .vpk

CONFIG_FILENAME = "config.json"
INSTALLED_DB_FILENAME = "installed.json"
LOG_FILENAME = "dlmm.log"


def app_data_dir() -> Path:
    """Каталог данных приложения: %APPDATA%/DeadlockModManager (Windows)."""
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    d = base / APP_ID
    d.mkdir(parents=True, exist_ok=True)
    return d


def config_path() -> Path:
    return app_data_dir() / CONFIG_FILENAME


def installed_db_path() -> Path:
    return app_data_dir() / INSTALLED_DB_FILENAME


def log_path() -> Path:
    return app_data_dir() / LOG_FILENAME


def _as_int(value, default: int, minimum: int, maximum: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, number))


def _as_bool(value, default: bool) -> bool:
    return value if isinstance(value, bool) else default


@dataclass
class Settings:
    """Настройки, сохраняемые в config.json."""

    # Пути и интеграция
    game_path: str = ""                          # каталог игры (steamapps/common/Deadlock)
    game_process_name: str = DEFAULT_PROCESS_NAME
    api_base_url: str = "https://gamebanana.com/apiv11"
    download_mirror: str = ""                    # зеркало CDN (пусто = официальный)

    # Поведение
    minimize_to_tray: bool = True                # закрытие окна -> трей
    autostart: bool = False                      # автозапуск с Windows
    launch_after_install: bool = False           # запускать игру после установки мода
    vanilla_watch_timeout: int = 180             # сколько секунд ждать запуск игры (Vanilla)
    check_updates: bool = True                   # проверять обновления при запуске

    # Каталог
    per_page: int = 24                           # записей GameBanana на страницу
    # Избранные моды: снимки записей каталога, чтобы они были видны даже
    # после перезапуска и вне загруженных страниц.
    favorites: list[dict] = field(default_factory=list)

    # Окно
    window_size: list[int] = field(default_factory=lambda: [1180, 760])

    @classmethod
    def load(cls) -> "Settings":
        s = cls()
        path = config_path()
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    for key, value in data.items():
                        if hasattr(s, key):
                            setattr(s, key, value)
            except (OSError, ValueError):
                pass  # битый конфиг -> значения по умолчанию
        s._sanitize()
        return s

    def _sanitize(self) -> None:
        """Приводит значения из старого/испорченного config.json к типам."""
        if not isinstance(self.game_path, str):
            self.game_path = ""
        if not isinstance(self.game_process_name, str) or not self.game_process_name.strip():
            self.game_process_name = DEFAULT_PROCESS_NAME
        if not isinstance(self.api_base_url, str) or not self.api_base_url.strip():
            self.api_base_url = "https://gamebanana.com/apiv11"
        if not isinstance(self.download_mirror, str):
            self.download_mirror = ""

        self.minimize_to_tray = _as_bool(self.minimize_to_tray, True)
        self.autostart = _as_bool(self.autostart, False)
        self.launch_after_install = _as_bool(self.launch_after_install, False)
        self.check_updates = _as_bool(self.check_updates, True)
        self.vanilla_watch_timeout = _as_int(
            self.vanilla_watch_timeout, 180, 30, 3600
        )
        self.per_page = _as_int(self.per_page, 24, 1, 48)

        favorites = self.favorites
        if not isinstance(favorites, list):
            favorites = []
        clean: list[dict] = []
        seen: set[tuple[str, int]] = set()
        for item in favorites:
            if not isinstance(item, dict):
                continue
            try:
                mod_id = int(item.get("mod_id"))
            except (TypeError, ValueError):
                continue
            identity = (str(item.get("model") or "Mod").casefold(), mod_id)
            if identity in seen:
                continue
            seen.add(identity)
            clean.append(dict(item))
        self.favorites = clean

        size = self.window_size
        if (
            not isinstance(size, (list, tuple))
            or len(size) != 2
        ):
            size = [1180, 760]
        try:
            width, height = int(size[0]), int(size[1])
        except (TypeError, ValueError):
            width, height = 1180, 760
        self.window_size = [max(900, min(4096, width)), max(600, min(2400, height))]

    def save(self) -> None:
        path = config_path()
        tmp = path.with_name(path.name + ".tmp")
        try:
            tmp.write_text(
                json.dumps(asdict(self), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            os.replace(tmp, path)
        except OSError:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass  # не даём настройкам уронить приложение
