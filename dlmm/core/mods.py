# -*- coding: utf-8 -*-
"""Установка и управление модами (.vpk), режим Vanilla.

Механика:
  * Каталог модов:  <игра>/game/citadel/addons/*.vpk
  * Отключение:     переименование файла  <имя>.vpk -> <имя>.vpk.off
  * Vanilla:        переименование всей папки addons -> addons_vanilla_backup
                    (быстро и безопасно; после выхода из игры папка возвращается)

Файлы с GameBanana приходят архивами (чаще всего .zip, также .rar/.7z),
внутри лежит pakXX_dir.vpk. Поэтому установка умеет и готовый .vpk, и архивы:
zip распаковывается стандартной библиотекой, остальные — системным tar.exe
(bsdtar в Windows 10/11) или установленными 7-Zip/WinRAR. Многотомные VPK
(pakXX_dir.vpk + pakXX_000.vpk + …) устанавливаются как один мод.

Метаданные установленных модов (id на GameBanana, автор и т.д.) хранятся в
installed.json рядом с config.json — благодаря этому статус «установлен»
виден в каталоге даже после перезапуска.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from dlmm.config import ADDONS_SUBPATH, installed_db_path
from dlmm.core import gameinfo, steam

VANILLA_BACKUP_NAME = "addons_vanilla_backup"
DISABLED_SUFFIX = ".off"

_CHUNK_RE = re.compile(r"_\d{3}\.vpk$", re.IGNORECASE)
_BAD_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
# Игра читает из addons только pak01_dir.vpk … pak99_dir.vpk (ровно две
# цифры). Файлы с другими именами она молча игнорирует — поэтому все моды
# при установке приводятся к этому виду.
_PAK_SET_RE = re.compile(r"^pak(\d{2})_(?:dir|\d{3})\.vpk$", re.IGNORECASE)
_PAK_MIN = 1
_PAK_MAX = 99


class ModError(RuntimeError):
    """Ошибка работы с модами (путь не задан, файл занят и т.п.)."""


@dataclass
class InstalledMod:
    file_name: str              # каноническое имя: что-то.vpk (без .off)
    path: Path                  # фактический путь (активный или отключённый)
    size: int
    enabled: bool
    mod_id: int | None = None
    mod_name: str = ""
    author: str = ""
    preview_url: str = ""
    installed_at: str = ""
    file_id: int | None = None
    model: str = "Mod"          # Mod / Sound — какой раздел GameBanana
    category: str = ""          # Skins, HUD, Аудио …
    # Все наборы VPK одного мода (мод может состоять из нескольких файлов,
    # например pak03_dir.vpk + pak06_dir.vpk). Первый — основной.
    file_names: list[str] = field(default_factory=list)


def _safe_name(name: str, fallback: str) -> str:
    """Безопасное имя файла для распаковки архива (без path traversal)."""
    text = str(name or "").replace("\\", "/").rsplit("/", 1)[-1]
    text = _BAD_FILENAME_CHARS.sub("_", text).strip(" .")
    return text or fallback


def _strip_off(name: str) -> str:
    return name[: -len(DISABLED_SUFFIX)] if name.endswith(DISABLED_SUFFIX) else name


def _is_vpk_chunk(name: str) -> bool:
    """pak01_000.vpk / pak01_000.vpk.off — часть многотомного VPK."""
    return bool(_CHUNK_RE.search(_strip_off(name)))


def _dir_for_chunk(name: str) -> str:
    return _CHUNK_RE.sub("_dir.vpk", _strip_off(name))


def _pak_slot(name: str) -> int | None:
    """Номер слота pakNN из имени файла (или None, если имя не по правилам)."""
    match = _PAK_SET_RE.match(_strip_off(name))
    return int(match.group(1)) if match else None


def _renamed_for_slot(name: str, slot: int) -> str:
    """Новое имя файла набора при переносе в слот pakNN (с сохранением .off)."""
    disabled = DISABLED_SUFFIX if name.endswith(DISABLED_SUFFIX) else ""
    base = _strip_off(name)
    if _is_vpk_chunk(base):
        return f"pak{slot:02d}_{base[-7:-4]}.vpk{disabled}"
    return f"pak{slot:02d}_dir.vpk{disabled}"


def _set_key(name: str) -> str:
    """Ключ набора файлов: у pakNN_dir/частей — общий «pakNN», иначе имя без .vpk.

    По этому ключу ``pak07_dir.vpk`` и ``pak07_000.vpk`` считаются одним модом,
    даже если dir-файл назван непривычно (``cool.vpk``).
    """
    base = _strip_off(name)
    lower = base.lower()
    if lower.endswith("_dir.vpk"):
        return base[: -len("_dir.vpk")]
    if _is_vpk_chunk(base):
        return base[:-8]  # отрезаем «_000.vpk»
    return base[:-4] if lower.endswith(".vpk") else base


# Значение по умолчанию для «слот не задан — возьмём из имени источника».
_AUTO_SLOT = object()


def _looks_like_zip(path: Path) -> bool:
    """Проверяет сигнатуру zip (PK\\x03\\x04), не доверяя расширению файла."""
    try:
        with open(path, "rb") as fh:
            return fh.read(4) == b"PK\x03\x04"
    except OSError:
        return False


_ARCHIVE_SUFFIXES = {".rar", ".7z", ".tar", ".gz", ".tgz", ".bz2", ".xz"}
_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _archive_tools(source: Path):
    """Доступные распаковщики: [(подпись, команда(dest) -> list[str])].

    bsdtar (tar.exe) входит в Windows 10/11 и читает zip/rar/7z/tar,
    поэтому он первый; 7-Zip и UnRAR используются как запасные варианты.
    """
    tools: list[tuple[str, object]] = []
    if os.name == "nt":
        system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
        tar = system_root / "System32" / "tar.exe"
        if tar.is_file():
            tools.append(
                (
                    "tar.exe",
                    lambda dest, tar=tar: [str(tar), "-xf", str(source), "-C", str(dest)],
                )
            )
        for base in (
            os.environ.get("ProgramFiles"),
            os.environ.get("ProgramFiles(x86)"),
        ):
            if not base:
                continue
            seven = Path(base) / "7-Zip" / "7z.exe"
            if seven.is_file():
                tools.append(
                    (
                        "7-Zip",
                        lambda dest, seven=seven: [
                            str(seven), "x", "-y", f"-o{dest}", str(source)
                        ],
                    )
                )
            unrar = Path(base) / "WinRAR" / "UnRAR.exe"
            if unrar.is_file():
                tools.append(
                    (
                        "UnRAR",
                        lambda dest, unrar=unrar: [
                            str(unrar), "x", "-y", str(source), str(dest) + os.sep
                        ],
                    )
                )
    for name in ("7z", "7zz", "7za"):
        exe = shutil.which(name)
        if exe:
            tools.append(
                (
                    name,
                    lambda dest, exe=exe: [exe, "x", "-y", f"-o{dest}", str(source)],
                )
            )
            break
    if os.name != "nt":
        tar = shutil.which("tar")
        if tar:
            tools.append(
                (
                    "tar",
                    lambda dest, tar=tar: [tar, "-xf", str(source), "-C", str(dest)],
                )
            )
    unrar = shutil.which("unrar")
    if unrar:
        tools.append(
            (
                "unrar",
                lambda dest, unrar=unrar: [
                    unrar, "x", "-y", str(source), str(dest) + os.sep
                ],
            )
        )
    return tools


class ModManager:
    """Все операции с .vpk-модами игры."""

    def __init__(self, settings) -> None:
        self._settings = settings

    # ------------------------------------------------------------------ пути
    @property
    def game_path(self) -> Path | None:
        if not self._settings.game_path:
            return None
        # «Обзор…» мог указать addons или game/citadel — приводим к корню.
        return steam.normalize_game_dir(self._settings.game_path) or Path(
            self._settings.game_path
        )

    @property
    def addons_dir(self) -> Path | None:
        game = self.game_path
        return game / ADDONS_SUBPATH if game else None

    def ensure_addons_dir(self) -> Path:
        addons = self.addons_dir
        if addons is None:
            raise ModError("Путь к игре не задан (см. страницу «Настройки»)")
        if not self.game_path.exists():
            raise ModError(f"Каталог игры не найден: {self.game_path}")
        if not addons.exists():
            try:
                addons.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise ModError(f"Не удалось создать {addons}: {exc}") from exc
        return addons

    # ------------------------------------------------------- gameinfo.gi
    @property
    def gameinfo_path(self) -> Path | None:
        return gameinfo.gameinfo_path(self.game_path)

    def mods_search_path_enabled(self) -> bool | None:
        """Включена ли папка addons в SearchPaths (None — файла нет)."""
        try:
            return gameinfo.addons_path_present(self.game_path)
        except gameinfo.GameInfoError:
            return False

    def ensure_mods_search_path(self) -> bool:
        """Включает загрузку addons в gameinfo.gi. True — файл изменён.

        Steam заменяет gameinfo.gi при обновлении игры, и моды перестают
        загружаться без ошибок. Вызываем перед запуском игры и после
        установки мода.
        """
        try:
            return gameinfo.ensure_addons_path(self.game_path)
        except gameinfo.GameInfoError as exc:
            raise ModError(str(exc)) from exc

    # --------------------------------------------------------- база модов
    def _load_db(self) -> dict:
        try:
            data = json.loads(installed_db_path().read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_db(self, db: dict) -> None:
        """Атомарная запись installed.json (не оставляем полупустой файл)."""
        path = installed_db_path()
        tmp = path.with_name(path.name + ".tmp")
        try:
            tmp.write_text(
                json.dumps(db, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            os.replace(tmp, path)
        except OSError:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass

    def is_installed(self, mod_id: int | None) -> bool:
        if mod_id is None:
            return False
        return any(
            (meta or {}).get("mod_id") == mod_id for meta in self._load_db().values()
        )

    # ----------------------------------------------------------- операции
    def _scan_sets(self, addons: Path) -> list[list[Path]]:
        """Группирует файлы addons в наборы: pakNN_dir.vpk + его части.

        Один набор — это либо пара «pakNN_dir.vpk + pakNN_000.vpk…», либо
        одиночный .vpk со своим именем.
        """
        try:
            files = sorted(addons.glob("*.vpk")) + sorted(
                addons.glob(f"*.vpk{DISABLED_SUFFIX}")
            )
        except OSError:
            return []
        sets: dict[str, list[Path]] = {}
        for path in files:
            key = _set_key(path.name)
            sets.setdefault(key.lower(), []).append(path)
        return list(sets.values())

    @staticmethod
    def _set_base(paths: list[Path]) -> str:
        """Основное имя набора: pakNN_dir.vpk или имя одиночного файла."""
        for path in paths:
            base = _strip_off(path.name)
            if base.lower().endswith("_dir.vpk"):
                return base
        return _strip_off(paths[0].name)

    def _used_slots(self, addons: Path) -> set[int]:
        used: set[int] = set()
        try:
            for path in addons.iterdir():
                if path.is_file():
                    slot = _pak_slot(path.name)
                    if slot is not None:
                        used.add(slot)
        except OSError:
            pass
        return used

    def _choose_slot(
        self, addons: Path, preferred: int | None, mod_id: int | None
    ) -> int:
        """Свободный слот pakNN (1…99).

        Если мод уже стоит в своём слоте, при обновлении он сохраняет номер;
        иначе берётся первый свободный — так два мода никогда не получают
        одинаковое имя.
        """
        used = self._used_slots(addons)
        if preferred is not None and _PAK_MIN <= preferred <= _PAK_MAX:
            if preferred not in used:
                return preferred
            if mod_id is not None:
                owner = self._load_db().get(f"pak{preferred:02d}_dir.vpk") or {}
                if owner.get("mod_id") == mod_id:
                    return preferred
        for slot in range(_PAK_MIN, _PAK_MAX + 1):
            if slot not in used:
                return slot
        raise ModError(
            "В папке addons уже 99 модов — игра не загрузит больше.\n\n"
            "Удалите ненужные моды на странице «Установленные»."
        )

    def _mod_slots(self, mod_id: int | None) -> list[tuple[int, str]]:
        """Занятые слоты конкретного мода: [(slot, base), …].

        Нужно при обновлении: новый архив может называть VPK иначе, но мод
        должен остаться в своих слотах, иначе рядом появится вторая копия.
        """
        if mod_id is None:
            return []
        result: list[tuple[int, str]] = []
        for base, meta in self._load_db().items():
            slot = _pak_slot(base)
            if slot is not None and meta.get("mod_id") == mod_id:
                result.append((slot, _strip_off(base)))
        return sorted(result)

    def has_noncanonical_slots(self) -> bool:
        """Есть ли моды с именами, которые игра игнорирует (не pakNN_dir.vpk)."""
        addons = self.addons_dir
        if addons is None or not addons.exists():
            return False
        return any(
            _pak_slot(self._set_base(paths)) is None
            for paths in self._scan_sets(addons)
        )

    def normalize_slots(self) -> list[tuple[str, str]]:
        """Переименовывает моды в pakNN_dir.vpk. Возвращает пары (было, стало)."""
        addons = self.ensure_addons_dir()
        db = self._load_db()
        renamed: list[tuple[str, str]] = []
        for paths in self._scan_sets(addons):
            base = self._set_base(paths)
            if _pak_slot(base) is not None:
                continue
            slot = self._choose_slot(addons, None, None)
            for path in paths:
                new_name = _renamed_for_slot(path.name, slot)
                target = addons / new_name
                if target == path:
                    continue
                try:
                    if target.exists():
                        target.unlink()
                    path.rename(target)
                except OSError as exc:
                    raise ModError(
                        f"Не удалось переименовать «{path.name}» (закройте игру): {exc}"
                    ) from exc
            new_base = f"pak{slot:02d}_dir.vpk"
            meta = db.pop(base, None)
            if meta:
                db[new_base] = meta
            renamed.append((base, new_base))
        if renamed:
            self._save_db(db)
        return renamed

    def list_installed(self) -> list[InstalledMod]:
        """Сканирует addons и возвращает моды (один мод = один набор файлов).

        Несколько VPK одного мода (например pak03_dir + pak06_dir из одного
        архива) показываются одной строкой: иначе непонятно, что это один мод.
        """
        db = self._load_db()
        addons = self.addons_dir
        if addons is None or not addons.exists():
            return []

        infos: list[dict] = []
        for paths in self._scan_sets(addons):
            base = self._set_base(paths)
            meta = db.get(base) or {}
            size = 0
            for path in paths:
                try:
                    size += path.stat().st_size
                except OSError:
                    pass
            infos.append(
                {
                    "base": base,
                    "path": paths[0],
                    "size": size,
                    "enabled": all(
                        not path.name.endswith(DISABLED_SUFFIX) for path in paths
                    ),
                    "meta": meta,
                }
            )
        infos.sort(key=lambda item: item["base"].lower())

        groups: dict[tuple, list[dict]] = {}
        order: list[tuple] = []
        for info in infos:
            mod_id = info["meta"].get("mod_id")
            key = ("mod", mod_id) if mod_id is not None else (
                "file", info["base"].lower()
            )
            if key not in groups:
                groups[key] = []
                order.append(key)
            groups[key].append(info)

        result: list[InstalledMod] = []
        for key in order:
            items = groups[key]
            first = items[0]

            def pick(field_name: str) -> str:
                for item in items:
                    value = item["meta"].get(field_name)
                    if value:
                        return value
                return ""

            result.append(
                InstalledMod(
                    file_name=first["base"],
                    path=first["path"],
                    size=sum(item["size"] for item in items),
                    enabled=all(item["enabled"] for item in items),
                    mod_id=first["meta"].get("mod_id"),
                    mod_name=pick("mod_name"),
                    author=pick("author"),
                    preview_url=pick("preview_url"),
                    installed_at=pick("installed_at"),
                    file_id=first["meta"].get("file_id"),
                    model=pick("model") or "Mod",
                    category=pick("category"),
                    file_names=[item["base"] for item in items],
                )
            )
        return result

    def count_enabled(self) -> int:
        return sum(1 for mod in self.list_installed() if mod.enabled)

    def _unique_target(self, addons: Path, name: str) -> Path:
        target = addons / name
        stem, suffix = os.path.splitext(name)
        counter = 2
        while target.exists():
            target = addons / f"{stem} ({counter}){suffix}"
            counter += 1
        return target

    def _source_set_paths(self, source: Path) -> list[Path]:
        """Файлы одного набора: сам .vpk и его части рядом с ним."""
        key = _set_key(source.name).lower()
        paths = [source]
        try:
            for path in source.parent.iterdir():
                if not path.is_file() or path == source:
                    continue
                if _set_key(path.name).lower() == key:
                    paths.append(path)
        except OSError:
            pass
        return sorted(
            paths,
            key=lambda p: (not _strip_off(p.name).lower().endswith("_dir.vpk"), p.name.lower()),
        )

    def _install_set(
        self,
        paths: list[Path],
        meta: dict | None,
        preferred_slot: object = _AUTO_SLOT,
    ) -> InstalledMod:
        """Ставит набор VPK в свободный слот pakNN (имя, которое читает игра)."""
        addons = self.ensure_addons_dir()
        paths = [path for path in paths if path.is_file()]
        if not paths:
            raise ModError("В архиве не нашлось файлов .vpk.")
        meta = dict(meta or {})
        source_base = self._set_base(paths)
        if preferred_slot is _AUTO_SLOT:
            preferred_slot = _pak_slot(source_base)
        slot = self._choose_slot(
            addons,
            preferred_slot if isinstance(preferred_slot, int) else None,
            meta.get("mod_id"),
        )
        new_names = {
            _renamed_for_slot(_safe_name(path.name, "mod.vpk"), slot): path
            for path in paths
        }
        new_base = f"pak{slot:02d}_dir.vpk"

        # При обновлении в слоте могло быть больше частей — убираем хвосты,
        # иначе игра попытается собрать архив из старых и новых кусков.
        try:
            for existing in addons.iterdir():
                if not existing.is_file() or existing.name in new_names:
                    continue
                if _pak_slot(existing.name) == slot:
                    existing.unlink()
        except OSError as exc:
            raise ModError(f"Не удалось обновить файлы мода (закройте игру): {exc}") from exc

        for new_name, source in new_names.items():
            try:
                shutil.copy2(source, addons / new_name)
            except OSError as exc:
                raise ModError(f"Не удалось скопировать мод: {exc}") from exc

        db = self._load_db()
        old_meta = db.get(source_base) or {}
        same_mod = (
            not old_meta
            or (
                meta.get("mod_id") is not None
                and old_meta.get("mod_id") == meta.get("mod_id")
            )
        )
        # Имя-источник могло принадлежать другому моду (оба архива назывались
        # pak09_dir.vpk) — чужую запись не трогаем.
        if source_base.lower() != new_base.lower() and same_mod:
            db.pop(source_base, None)
        for key in list(db):
            if _is_vpk_chunk(key) and _dir_for_chunk(key).lower() == new_base.lower():
                db.pop(key, None)
        meta.setdefault(
            "mod_name", Path(source_base).stem.removesuffix("_dir") or "mod"
        )
        meta.setdefault("installed_at", time.strftime("%Y-%m-%d %H:%M"))
        db[new_base] = meta
        self._save_db(db)

        size = 0
        for name in new_names:
            try:
                size += (addons / name).stat().st_size
            except OSError:
                pass
        return InstalledMod(
            file_name=new_base,
            path=addons / new_base,
            size=size,
            enabled=True,
            mod_id=meta.get("mod_id"),
            mod_name=meta.get("mod_name", ""),
            author=meta.get("author", ""),
            preview_url=meta.get("preview_url", ""),
            installed_at=meta.get("installed_at", ""),
            file_id=meta.get("file_id"),
            model=meta.get("model", "Mod") or "Mod",
            category=meta.get("category", ""),
            file_names=[new_base],
        )

    def install_vpk(self, source: Path, meta: dict | None = None) -> InstalledMod:
        """Копирует готовый .vpk (или многотомный набор) в addons.

        Игра читает только ``pak01_dir.vpk``…``pak99_dir.vpk``; любой другой
        файл она молча игнорирует. Поэтому мод всегда получает свободный слот
        pakNN, а части многотомного архива — тот же номер.
        """
        source = Path(source)
        if not source.is_file():
            raise ModError(f"Файл мода не найден: {source}")
        if source.suffix.lower() != ".vpk":
            raise ModError(
                f"Ожидался файл .vpk, получен «{source.name}». "
                "Распакуйте архив и установите .vpk вручную."
            )
        paths = self._source_set_paths(source)
        slots = self._mod_slots((meta or {}).get("mod_id"))
        preferred = slots[0][0] if slots else _AUTO_SLOT
        installed = self._install_set(paths, meta, preferred)
        # Если раньше мод состоял из нескольких VPK, а теперь из одного —
        # лишние наборы убираем, иначе игра загрузит обе версии.
        for _slot, base in slots:
            if base.lower() != installed.file_name.lower():
                self.delete(base)
        return installed

    def set_preview_url(self, file_name: str, preview_url: str) -> None:
        """Запоминает обложку установленного мода для страницы «Установленные»."""
        if not preview_url:
            return
        db = self._load_db()
        key = _strip_off(file_name)
        if key not in db:
            return
        if db[key].get("preview_url") == preview_url:
            return
        db[key]["preview_url"] = preview_url
        self._save_db(db)

    def install_download(self, source: Path, meta: dict | None = None) -> list[InstalledMod]:
        """Устанавливает скачанный файл: .vpk напрямую, архив — с распаковкой.

        GameBanana отдаёт моды как zip/rar/7z с .vpk внутри (иногда несколько
        файлов). Zip разбирается стандартной библиотекой, остальные архивы —
        системным `tar.exe` (bsdtar есть в Windows 10/11) или 7-Zip/WinRAR,
        если они установлены. Возвращает список установленных модов.
        """
        source = Path(source)
        if not source.is_file():
            raise ModError(f"Файл мода не найден: {source}")
        suffix = source.suffix.lower()
        # Тип определяется по сигнатуре, а не только по расширению: ссылка
        # «на файл» может отдать zip без правильного суффикса.
        if _looks_like_zip(source):
            return self._install_zip(source, meta)
        if suffix == ".vpk":
            return [self.install_vpk(source, meta)]
        if suffix in _ARCHIVE_SUFFIXES:
            return self._install_archive_tool(source, meta)
        raise ModError(
            f"Неизвестный формат файла «{source.name}». "
            "Ожидался .vpk или архив (.zip/.rar/.7z) с .vpk внутри."
        )

    def _install_zip(self, source: Path, meta: dict | None) -> list[InstalledMod]:
        try:
            archive = zipfile.ZipFile(source)
        except (OSError, zipfile.BadZipFile) as exc:
            raise ModError(f"Не удалось открыть zip-архив: {exc}") from exc

        with archive:
            infos = [
                info for info in archive.infolist()
                if not info.is_dir() and info.filename.lower().endswith(".vpk")
            ]
            if not infos:
                raise ModError(
                    "В архиве нет файлов .vpk — возможно, это не мод Deadlock "
                    "или файл повреждён."
                )
            with tempfile.TemporaryDirectory(prefix="dlmm_zip_") as tmp_dir:
                extracted: list[Path] = []
                used: set[str] = set()
                for info in infos:
                    name = _safe_name(info.filename, f"mod_{len(extracted) + 1}.vpk")
                    if name in used:
                        stem, suffix = os.path.splitext(name)
                        counter = 2
                        while f"{stem} ({counter}){suffix}" in used:
                            counter += 1
                        name = f"{stem} ({counter}){suffix}"
                    used.add(name)
                    target = Path(tmp_dir) / name
                    try:
                        with archive.open(info) as src, open(target, "wb") as dst:
                            shutil.copyfileobj(src, dst, length=1024 * 1024)
                    except (OSError, zipfile.BadZipFile) as exc:
                        raise ModError(f"Ошибка распаковки «{info.filename}»: {exc}") from exc
                    extracted.append(target)

                return self._install_extracted(source, extracted, meta)

    def _install_archive_tool(self, source: Path, meta: dict | None) -> list[InstalledMod]:
        """Распаковывает .rar/.7z/... внешним архиватором и ставит .vpk."""
        tools = _archive_tools(source)
        if not tools:
            raise ModError(
                f"Для распаковки «{source.name}» нужен архиватор.\n\n"
                "Установите 7-Zip или WinRAR, либо распакуйте архив вручную "
                "и положите .vpk в <игра>/game/citadel/addons."
            )
        errors: list[str] = []
        for label, build_cmd in tools:
            with tempfile.TemporaryDirectory(prefix="dlmm_unpack_") as tmp_dir:
                dest = Path(tmp_dir)
                try:
                    proc = subprocess.run(
                        build_cmd(dest),
                        capture_output=True,
                        text=True,
                        timeout=300,
                        creationflags=_CREATE_NO_WINDOW,
                    )
                except (OSError, subprocess.SubprocessError) as exc:
                    errors.append(f"{label}: {exc}")
                    continue
                found = sorted(
                    path for path in dest.rglob("*")
                    if path.is_file() and path.suffix.lower() == ".vpk"
                )
                if proc.returncode == 0 and found:
                    return self._install_extracted(source, found, meta)
                detail = (proc.stderr or proc.stdout or "").strip().splitlines()
                reason = detail[-1][:200] if detail else f"код {proc.returncode}"
                if proc.returncode == 0 and not found:
                    reason = "в архиве нет файлов .vpk"
                errors.append(f"{label}: {reason}")
        raise ModError(
            "Не удалось распаковать архив мода:\n"
            + "\n".join(f"• {line}" for line in errors)
            + "\n\nРаспакуйте вручную и положите .vpk в "
            "<игра>/game/citadel/addons."
        )

    def _group_source_sets(self, paths: list[Path]) -> list[list[Path]]:
        """Делит файлы архива на наборы: dir+части вместе, остальные отдельно."""
        groups: dict[str, list[Path]] = {}
        order: list[str] = []
        for path in sorted(paths, key=lambda p: p.name.lower()):
            key = _set_key(_safe_name(path.name, "mod.vpk")).lower()
            if key not in groups:
                groups[key] = []
                order.append(key)
            groups[key].append(path)
        return [
            sorted(
                groups[key],
                key=lambda p: (
                    not _strip_off(p.name).lower().endswith("_dir.vpk"),
                    p.name.lower(),
                ),
            )
            for key in order
        ]

    def _install_extracted(
        self, source: Path, paths: list[Path], meta: dict | None
    ) -> list[InstalledMod]:
        """Ставит .vpk из архива: каждый набор получает свой слот pakNN."""
        self.ensure_addons_dir()
        groups = self._group_source_sets(paths)
        existing = self._mod_slots((meta or {}).get("mod_id"))
        results: list[InstalledMod] = []
        reused: set[int] = set()
        for index, group in enumerate(groups):
            item_meta = dict(meta or {})
            item_meta.setdefault("mod_name", source.stem)
            preferred = existing[index][0] if index < len(existing) else _AUTO_SLOT
            installed = self._install_set(group, item_meta, preferred)
            results.append(installed)
            slot = _pak_slot(installed.file_name)
            if slot is not None:
                reused.add(slot)
        # Новая версия содержит меньше наборов — старые убираем.
        for slot, base in existing:
            if slot not in reused:
                self.delete(base)
        return results

    def delete(self, file_name: str) -> None:
        addons = self.addons_dir
        if addons is None:
            raise ModError("Путь к игре не задан")
        targets = {addons / file_name, addons / f"{file_name}{DISABLED_SUFFIX}"}
        base = _strip_off(file_name)
        if base.lower().endswith("_dir.vpk"):
            prefix = base[: -len("_dir.vpk")]
            # Удаляем и части многотомного VPK (pak01_000.vpk, ...).
            for path in addons.glob(f"{prefix}_[0-9][0-9][0-9].vpk*"):
                targets.add(path)
        for path in targets:
            if path.exists():
                try:
                    path.unlink()
                except OSError as exc:
                    raise ModError(f"Файл занят — закройте игру: {exc}") from exc
        db = self._load_db()
        db.pop(file_name, None)
        for key in list(db):
            if _is_vpk_chunk(key) and _dir_for_chunk(key) == base:
                db.pop(key, None)
        self._save_db(db)

    def set_enabled(self, file_name: str, enabled: bool) -> None:
        """Включает/отключает мод переименованием .vpk <-> .vpk.off.

        Для многотомного VPK переименовываются и все части pakXX_NNN.vpk,
        иначе после отключения части остались бы «отдельными модами».
        """
        addons = self.addons_dir
        if addons is None:
            raise ModError("Путь к игре не задан")
        base = _strip_off(file_name)
        names = [base]
        if base.lower().endswith("_dir.vpk"):
            prefix = base[: -len("_dir.vpk")]
            names.extend(
                path.name for path in addons.glob(f"{prefix}_[0-9][0-9][0-9].vpk*")
            )
        for name in names:
            current = _strip_off(name)
            active = addons / current
            disabled = addons / f"{current}{DISABLED_SUFFIX}"
            src, dst = (disabled, active) if enabled else (active, disabled)
            if not src.exists() or dst.exists():
                continue
            try:
                src.rename(dst)
            except OSError as exc:
                raise ModError(f"Не удалось переименовать (закройте игру): {exc}") from exc

    # ------------------------------------------------------------- Vanilla
    @property
    def _backup_dir(self) -> Path | None:
        addons = self.addons_dir
        return addons.parent / VANILLA_BACKUP_NAME if addons else None

    def is_vanilla_active(self) -> bool:
        backup = self._backup_dir
        return bool(backup and backup.exists())

    def disable_for_vanilla(self) -> int:
        """Убирает моды на время Vanilla-сессии. Возвращает число перенесённых .vpk."""
        addons = self.ensure_addons_dir()
        backup = self._backup_dir
        assert backup is not None
        if backup.exists():
            return 0  # моды уже убраны
        try:
            items = list(addons.iterdir())
        except OSError as exc:
            raise ModError(f"Не удалось прочитать папку модов: {exc}") from exc
        vpk_files = [
            path for path in items
            if path.is_file() and path.name.lower().endswith((".vpk", ".vpk.off"))
        ]
        if not items:
            return 0  # модов нет — игра и так чистая
        try:
            addons.rename(backup)
        except OSError as exc:
            raise ModError(
                f"Не удалось переместить addons (закройте игру): {exc}"
            ) from exc
        return len(vpk_files)

    def restore_after_vanilla(self) -> bool:
        """Возвращает моды на место после Vanilla-сессии. True — были возвращены."""
        backup = self._backup_dir
        addons = self.addons_dir
        if not backup or not backup.exists():
            return False
        try:
            if not addons.exists():
                backup.rename(addons)
                return True
            # Игра успела пересоздать addons — аккуратно сливаем содержимое.
            for item in list(backup.iterdir()):
                target = addons / item.name
                if target.exists():
                    target = self._unique_target(addons, item.name)
                shutil.move(str(item), str(target))
            try:
                backup.rmdir()
            except OSError:
                pass
            return True
        except OSError as exc:
            raise ModError(f"Не удалось вернуть моды: {exc}") from exc
