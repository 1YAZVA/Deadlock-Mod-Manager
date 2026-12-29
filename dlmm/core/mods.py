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
import struct
import tempfile
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from dlmm.config import ADDONS_SUBPATH, DEFAULT_PROCESS_NAME, installed_db_path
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
class RepairResult:
    game_path: Path
    addons_created: bool = False
    search_path_repaired: bool = False
    restored_vanilla: bool = False
    renamed: list[tuple[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    disabled: list[str] = field(default_factory=list)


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
    source_name: str = ""
    source_md5: str = ""
    source_date_added: int = 0
    source_version: str = ""


def _safe_name(name: str, fallback: str) -> str:
    """Безопасное имя файла для распаковки архива (без path traversal)."""
    text = str(name or "").replace("\\", "/").rsplit("/", 1)[-1]
    text = _BAD_FILENAME_CHARS.sub("_", text).strip(" .")
    return text or fallback


def _strip_off(name: str) -> str:
    return name[: -len(DISABLED_SUFFIX)] if name.lower().endswith(DISABLED_SUFFIX) else name


def _is_vpk_chunk(name: str) -> bool:
    """pak01_000.vpk / pak01_000.vpk.off — часть многотомного VPK."""
    return bool(_CHUNK_RE.search(_strip_off(name)))


def _dir_for_chunk(name: str) -> str:
    return _CHUNK_RE.sub("_dir.vpk", _strip_off(name))


def _pak_slot(name: str) -> int | None:
    """Номер слота pakNN из имени файла (или None, если имя не по правилам)."""
    match = _PAK_SET_RE.match(_strip_off(name))
    return int(match.group(1)) if match and _PAK_MIN <= int(match.group(1)) <= _PAK_MAX else None


def _renamed_for_slot(name: str, slot: int) -> str:
    """Новое имя файла набора при переносе в слот pakNN (с сохранением .off)."""
    disabled = DISABLED_SUFFIX if name.lower().endswith(DISABLED_SUFFIX) else ""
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


# Читаем только индекс ресурсов VPK (v1/v2), без извлечения содержимого.
# 64 MiB достаточно для обычных модов; крупный/неизвестный формат не
# объявляем повреждённым, а оставляем на ручную проверку.
_MAX_VPK_TREE = 64 * 1024 * 1024


class _VpkUnverified(ValueError):
    pass


def _vpk_resources(paths: list[Path]) -> set[str]:
    """Проверяет границы файлов в наборе и возвращает пути ресурсов.

    Не является проверкой совместимости моделей с текущей версией игры.
    """
    mains = [p for p in paths if not _is_vpk_chunk(p.name)]
    if not mains:
        raise ModError("нет основного VPK")
    if len(mains) != 1:
        raise ModError("несколько основных файлов одного VPK")
    directory = mains[0]
    chunk_sizes: dict[int, int] = {}
    for chunk in paths:
        if _is_vpk_chunk(chunk.name):
            n = int(_strip_off(chunk.name)[-7:-4])
            if n in chunk_sizes:
                raise ModError("дублированная часть VPK")
            if chunk.name.lower().endswith(DISABLED_SUFFIX) != directory.name.lower().endswith(DISABLED_SUFFIX):
                raise ModError("части VPK включены не все")
            chunk_sizes[n] = chunk.stat().st_size
    with directory.open("rb") as fh:
        header = fh.read(12)
        if len(header) != 12:
            raise ModError("слишком короткий заголовок VPK")
        signature, version, tree_size = struct.unpack("<III", header)
        if signature != 0x55AA1234:
            raise ModError("неверная сигнатура VPK")
        if version not in (1, 2):
            raise _VpkUnverified(f"неподдерживаемая версия VPK {version}")
        if tree_size > _MAX_VPK_TREE:
            raise _VpkUnverified("слишком большой индекс VPK")
        file_size = directory.stat().st_size
        if version == 2:
            extra = fh.read(16)
            if len(extra) != 16:
                raise ModError("неполный заголовок VPK")
            embedded_size, *others = struct.unpack("<IIII", extra)
            if 28 + tree_size + embedded_size + sum(others) > file_size:
                raise ModError("VPK обрезан")
        else:
            embedded_size = file_size - 12 - tree_size
            if embedded_size < 0:
                raise ModError("VPK обрезан")
        tree = fh.read(tree_size)
        if len(tree) != tree_size:
            raise ModError("неполный индекс VPK")
    pos = 0

    def cstring() -> bytes:
        nonlocal pos
        end = tree.find(b"\x00", pos)
        if end < 0:
            raise ModError("повреждён индекс VPK")
        value = tree[pos:end]
        pos = end + 1
        return value

    resources: set[str] = set()
    while ext := cstring():
        while folder := cstring():
            while name := cstring():
                if pos + 18 > len(tree):
                    raise ModError("повреждён индекс VPK")
                _, preload, archive, offset, length, terminator = struct.unpack_from(
                    "<IHHIIH", tree, pos
                )
                pos += 18 + preload
                if terminator != 0xFFFF or pos > len(tree):
                    raise ModError("повреждён индекс VPK")
                if length:
                    if archive == 0x7FFF:
                        available = embedded_size
                    else:
                        available = chunk_sizes.get(archive)
                        if available is None:
                            raise ModError(f"не хватает части _{archive:03d}.vpk")
                    if offset + length > available:
                        raise ModError("данные ресурса VPK обрезаны")
                # Только для диагностики совпадающих игровых ресурсов.
                resource = (b"" if folder == b" " else folder + b"/") + name + b"." + ext
                resources.add(resource.decode("utf-8", errors="replace").replace("\\", "/").lower())
    return resources


class ModManager:
    """Все операции с .vpk-модами игры."""

    def __init__(self, settings) -> None:
        self._settings = settings

    # ------------------------------------------------------------------ пути
    @property
    def game_path(self) -> Path | None:
        # Безопасное чтение: не возвращаем ошибочную папку как корень игры.
        return steam.normalize_game_dir(self._settings.game_path)

    @property
    def addons_dir(self) -> Path | None:
        game = self.game_path
        return game / ADDONS_SUBPATH if game else None

    def _assert_game_closed(self) -> None:
        process_name = getattr(self._settings, "game_process_name", DEFAULT_PROCESS_NAME)
        if steam.is_game_running(process_name):
            raise ModError("Сначала закройте Deadlock: менять файлы модов во время игры нельзя.")

    def _resolve_game_path(self) -> Path:
        game = self.game_path or steam.find_game_dir()
        game = steam.normalize_game_dir(game)
        if game is None:
            raise ModError(
                "Deadlock не найден. Укажите папку установки в настройках (steamapps/common/Deadlock)."
            )
        if self._settings.game_path != str(game):
            self._settings.game_path = str(game)
            self._settings.save()
        return game

    def prepare_game_folder(self) -> Path:
        """Находит игру, нормализует путь, создаёт только game/citadel/addons.

        Возвращает корень игры. Не меняет gameinfo.gi и не возвращает моды
        без явного действия. Если папка отсутствует после временного запуска
        без модов, оставляет её изолированной до восстановления.
        """
        game = self._resolve_game_path()
        addons = game / ADDONS_SUBPATH
        backup = addons.parent / VANILLA_BACKUP_NAME
        if not addons.is_dir() and not backup.exists():
            self._assert_game_closed()
            try:
                addons.mkdir(exist_ok=True)
            except OSError as exc:
                raise ModError(f"Не удалось создать папку модов {addons}: {exc}") from exc
        return game

    def ensure_addons_dir(self) -> Path:
        self._assert_game_closed()
        game = self.prepare_game_folder()
        addons = game / ADDONS_SUBPATH
        if self.is_vanilla_active():
            raise ModError("Моды временно убраны. Сначала верните их после запуска без модов.")
        if not addons.is_dir():
            raise ModError(f"Папка модов недоступна: {addons}")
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
        self._assert_game_closed()
        self.prepare_game_folder()
        try:
            return gameinfo.ensure_addons_path(self.game_path)
        except gameinfo.GameInfoError as exc:
            raise ModError(str(exc)) from exc

    def repair_mod_setup(self) -> RepairResult:
        """Восстанавливает папку и подключение модов, диагностирует VPK.

        Не правит сами модели/камеру, не перезаписывает оригиналы игры старой
        копией и не удаляет моды. Подтверждённо неполные активные наборы
        отключаются целиком; при конфликте имён оба файла остаются на месте.
        """
        self._assert_game_closed()
        game = self._resolve_game_path()
        addons = game / ADDONS_SUBPATH
        result = RepairResult(game, addons_created=not addons.exists()
                              and not self.is_vanilla_active())
        self.prepare_game_folder()
        result.search_path_repaired = self.ensure_mods_search_path()
        result.restored_vanilla = self.restore_after_vanilla()
        addons = self.ensure_addons_dir()
        db = self._load_db()
        resources: dict[str, str] = {}
        conflict_pairs: set[tuple[str, str]] = set()
        for paths in self._scan_sets(addons):
            base = self._set_base(paths)
            name = (db.get(base) or {}).get("mod_name") or base
            active = any(not p.name.lower().endswith(DISABLED_SUFFIX) for p in paths)
            try:
                entries = _vpk_resources(paths)
            except _VpkUnverified as exc:
                result.warnings.append(f"{name}: {exc}; не изменён.")
                continue
            except OSError as exc:
                result.warnings.append(f"{name}: не удалось прочитать VPK ({exc}); не изменён.")
                continue
            except ModError as exc:
                if active:
                    try:
                        self.set_enabled(base, False)
                        result.disabled.append(name)
                        result.warnings.append(f"{name}: {exc}; отключён, файлы сохранены.")
                    except ModError as toggle_exc:
                        result.warnings.append(f"{name}: {exc}; отключить не удалось ({toggle_exc}).")
                else:
                    result.warnings.append(f"{name}: {exc}; уже отключён.")
                continue
            if _pak_slot(base) is None:
                try:
                    slot = self._choose_slot(addons, None, None)
                    self._move_files([
                        (path, addons / _renamed_for_slot(path.name, slot))
                        for path in paths
                    ])
                    new_base = f"pak{slot:02d}_dir.vpk"
                    if base in db:
                        db[new_base] = db.pop(base)
                        self._save_db(db)
                    result.renamed.append((base, new_base))
                except ModError as exc:
                    result.warnings.append(f"{name}: не удалось перенести в правильный слот ({exc}).")
                    continue
            if active:
                for resource in entries:
                    other = resources.setdefault(resource, name)
                    if other != name:
                        pair = tuple(sorted((other, name)))
                        if pair not in conflict_pairs:
                            conflict_pairs.add(pair)
                            result.warnings.append(
                                f"Возможный конфликт ресурсов «{other}» и «{name}»: {resource}. "
                                "Для проверки камеры попробуйте отключить один из них."
                            )
        return result

    # --------------------------------------------------------- база модов
    def _load_db(self) -> dict:
        try:
            data = json.loads(installed_db_path().read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_db(self, db: dict, *, strict: bool = False) -> None:
        """Атомарная запись installed.json (не оставляем полупустой файл)."""
        path = installed_db_path()
        tmp = path.with_name(path.name + ".tmp")
        try:
            tmp.write_text(
                json.dumps(db, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            os.replace(tmp, path)
        except OSError as exc:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
            if strict:
                raise ModError(f"Не удалось сохранить список установленных модов: {exc}") from exc

    def is_installed(self, mod_id: int | None, model: str | None = None) -> bool:
        if mod_id is None:
            return False
        # Действительно существующие VPK, а не только запись старой БД.
        return any(mod.mod_id == mod_id and (model is None or mod.model.casefold() == model.casefold())
                   for mod in self.list_installed())

    # ----------------------------------------------------------- операции
    def _scan_sets(self, addons: Path) -> list[list[Path]]:
        """Группирует файлы addons в наборы: pakNN_dir.vpk + его части.

        Один набор — это либо пара «pakNN_dir.vpk + pakNN_000.vpk…», либо
        одиночный .vpk со своим именем.
        """
        try:
            files = sorted(
                (path for path in addons.iterdir()
                 if path.is_file() and path.name.lower().endswith((".vpk", ".vpk.off"))),
                key=lambda p: p.name.lower(),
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
        self, addons: Path, preferred: int | None, mod_id: int | None, model: str = "Mod"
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
                if owner.get("mod_id") == mod_id and str(owner.get("model") or "Mod").casefold() == model.casefold():
                    return preferred
        for slot in range(_PAK_MIN, _PAK_MAX + 1):
            if slot not in used:
                return slot
        raise ModError(
            "В папке addons уже 99 модов — игра не загрузит больше.\n\n"
            "Удалите ненужные моды на странице «Установленные»."
        )

    def _mod_slots(self, mod_id: int | None, model: str = "Mod") -> list[tuple[int, str]]:
        """Занятые слоты конкретного мода: [(slot, base), …].

        Нужно при обновлении: новый архив может называть VPK иначе, но мод
        должен остаться в своих слотах, иначе рядом появится вторая копия.
        """
        if mod_id is None:
            return []
        result: dict[int, str] = {}
        for base, meta in self._load_db().items():
            slot = _pak_slot(base)
            if (slot is not None and meta.get("mod_id") == mod_id
                    and str(meta.get("model") or "Mod").casefold() == model.casefold()):
                result[slot] = f"pak{slot:02d}_dir.vpk"
        return sorted(result.items())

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
            moves = [(path, addons / _renamed_for_slot(path.name, slot)) for path in paths]
            self._move_files(moves)
            new_base = f"pak{slot:02d}_dir.vpk"
            meta = db.pop(base, None)
            if meta:
                db[new_base] = meta
            renamed.append((base, new_base))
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
            key = ("mod", str(info["meta"].get("model") or "Mod").casefold(), mod_id) if isinstance(mod_id, int) and mod_id > 0 else (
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
                    source_name=pick("source_name"),
                    source_md5=pick("source_md5"),
                    source_date_added=pick("source_date_added") or 0,
                    source_version=pick("source_version"),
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
                if path.suffix.lower() == ".vpk" and _set_key(path.name).lower() == key:
                    paths.append(path)
        except OSError:
            pass
        return sorted(
            paths,
            key=lambda p: (not _strip_off(p.name).lower().endswith("_dir.vpk"), p.name.lower()),
        )

    def _install_groups_atomic(
        self, groups: list[list[Path]], meta: dict | None, archive_name: str = ""
    ) -> list[InstalledMod]:
        """Проверяем и готовим весь мод до замены, включая многотомные наборы.

        При ошибке второй/последующей группы не оставляем полуустановленную
        новую версию. Исходные файлы переименовываются на том же диске,
        не удаляются до успешного сохранения БД.
        """
        addons = self.ensure_addons_dir()
        meta = dict(meta or {})
        model = str(meta.get("model") or "Mod")
        mod_id = meta.get("mod_id")
        if not isinstance(mod_id, int) or isinstance(mod_id, bool) or mod_id <= 0:
            mod_id = None
            meta["mod_id"] = None
        existing = self._mod_slots(mod_id, model)
        old_slots = {slot for slot, _ in existing}
        originals = [p for p in addons.iterdir() if p.is_file() and _pak_slot(p.name) in old_slots]
        used = self._used_slots(addons)
        allocated: set[int] = set()
        plans: list[tuple[int, bool, dict[str, Path], dict]] = []
        prior_disabled = bool(originals) and any(p.name.lower().endswith(DISABLED_SUFFIX) for p in originals)

        # Подготовка всех планов и структурная проверка без изменения addons.
        for index, group in enumerate(groups):
            paths = [p for p in group if p.is_file()]
            mains = [p for p in paths if not _is_vpk_chunk(p.name)]
            if len(mains) != 1:
                raise ModError("В архиве отсутствует основной VPK или несколько основных файлов в одном наборе.")
            main = mains[0]
            try:
                with main.open("rb") as fh:
                    known = fh.read(4) == struct.pack("<I", 0x55AA1234)
                if known:
                    _vpk_resources(paths)
            except _VpkUnverified:
                pass
            except OSError as exc:
                raise ModError(f"Не удалось прочитать VPK: {exc}") from exc
            base = self._set_base(paths)
            if index < len(existing):
                slot = existing[index][0]
            else:
                preferred = _pak_slot(base)
                slot = preferred if preferred is not None and preferred not in used and preferred not in allocated else None
                if slot is None:
                    slot = next((x for x in range(_PAK_MIN, _PAK_MAX + 1)
                                 if x not in used and x not in allocated), None)
            if slot is None or slot in allocated:
                raise ModError("В папке addons не хватает свободных слотов pakNN (максимум 99) для установки.")
            allocated.add(slot)
            old_here = [p for p in originals if _pak_slot(p.name) == slot]
            disabled = (any(p.name.lower().endswith(DISABLED_SUFFIX) for p in old_here)
                        if old_here else prior_disabled)
            names: dict[str, Path] = {}
            for path in paths:
                name = _renamed_for_slot(_safe_name(path.name, "mod.vpk"), slot)
                if disabled:
                    name += DISABLED_SUFFIX
                if name in names:
                    raise ModError("В архиве одинаковые части VPK.")
                names[name] = path
            item_meta = dict(meta)
            item_meta.setdefault("mod_name", archive_name or Path(base).stem.removesuffix("_dir") or "mod")
            item_meta.setdefault("installed_at", time.strftime("%Y-%m-%d %H:%M"))
            plans.append((slot, disabled, names, item_meta))
        if not plans:
            raise ModError("В архиве не нашлось файлов .vpk.")

        db = self._load_db()
        stage: Path | None = None
        moved: list[tuple[Path, Path]] = []
        committed: list[Path] = []
        keep_stage = False
        try:
            stage = Path(tempfile.mkdtemp(prefix=".dlmm-install-", dir=addons))
            old, new = stage / "old", stage / "new"
            old.mkdir(); new.mkdir()
            # Текущая БД нужна при ручном восстановлении после аварии питания.
            (stage / "installed-before.json").write_text(json.dumps(db, ensure_ascii=False), encoding="utf-8")
            for _, _, names, _ in plans:
                for name, source in names.items():
                    shutil.copy2(source, new / name)
            self._assert_game_closed()
            for original in originals:
                saved = old / original.name
                original.rename(saved)
                moved.append((original, saved))
            for _, _, names, _ in plans:
                for name in names:
                    dest = addons / name
                    if dest.exists():
                        raise OSError(f"Файл назначения уже существует: {dest}")
                    (new / name).rename(dest)
                    committed.append(dest)
            next_db = dict(db)
            for key in list(next_db):
                if _pak_slot(key) in old_slots | allocated:
                    next_db.pop(key)
            for slot, _, _, item_meta in plans:
                next_db[f"pak{slot:02d}_dir.vpk"] = item_meta
            self._save_db(next_db, strict=True)
        except (OSError, ModError) as exc:
            # Возвращаем именно перемещённые оригиналы, а не произвольные файлы.
            for dest in reversed(committed):
                try:
                    dest.rename(stage / "new" / dest.name)
                except OSError:
                    keep_stage = True
            for original, saved in reversed(moved):
                try:
                    if original.exists():
                        keep_stage = True
                    else:
                        saved.rename(original)
                except OSError:
                    keep_stage = True
            extra = f" Резерв исходных файлов: {stage}" if keep_stage else ""
            raise ModError(f"Не удалось установить мод: {exc}.{extra}") from exc
        finally:
            if stage is not None and not keep_stage:
                shutil.rmtree(stage, ignore_errors=True)

        results: list[InstalledMod] = []
        for slot, disabled, names, item_meta in plans:
            base = f"pak{slot:02d}_dir.vpk"
            size = 0
            for name in names:
                try:
                    size += (addons / name).stat().st_size
                except OSError:
                    pass
            results.append(InstalledMod(
                file_name=base, path=addons / (base + DISABLED_SUFFIX if disabled else base),
                size=size, enabled=not disabled, mod_id=mod_id,
                mod_name=item_meta.get("mod_name", ""), author=item_meta.get("author", ""),
                preview_url=item_meta.get("preview_url", ""), installed_at=item_meta.get("installed_at", ""),
                file_id=item_meta.get("file_id"), model=model,
                category=item_meta.get("category", ""), file_names=[base],
                source_name=item_meta.get("source_name", ""), source_md5=item_meta.get("source_md5", ""),
                source_date_added=item_meta.get("source_date_added", 0), source_version=item_meta.get("source_version", ""),
            ))
        return results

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
        return self._install_groups_atomic([self._source_set_paths(source)], meta)[0]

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
                folders: dict[str, Path] = {}
                used: set[tuple[str, str]] = set()
                for info in infos:
                    raw = info.filename.replace("\\", "/")
                    parent = raw.rpartition("/")[0].lower()
                    name = _safe_name(raw, f"mod_{len(extracted) + 1}.vpk")
                    key = (parent, name.lower())
                    if key in used:
                        raise ModError(f"В ZIP найдено одинаковое имя VPK: {name}")
                    used.add(key)
                    if parent not in folders:
                        folder = Path(tmp_dir) / str(len(folders))
                        folder.mkdir()
                        folders[parent] = folder
                    target = folders[parent] / name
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
        groups: dict[tuple[str, str], list[Path]] = {}
        order: list[tuple[str, str]] = []
        for path in sorted(paths, key=lambda p: p.name.lower()):
            key = (str(path.parent).lower(), _set_key(_safe_name(path.name, "mod.vpk")).lower())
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
        return self._install_groups_atomic(self._group_source_sets(paths), meta, source.stem)

    def delete(self, file_name: str) -> None:
        addons = self.ensure_addons_dir()
        if Path(file_name).name != file_name or any(c in file_name for c in "/\\"):
            raise ModError("Некорректное имя файла мода")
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
        addons = self.ensure_addons_dir()
        if Path(file_name).name != file_name or any(c in file_name for c in "/\\"):
            raise ModError("Некорректное имя файла мода")
        key = _set_key(file_name).lower()
        paths = next((p for p in self._scan_sets(addons)
                      if _set_key(p[0].name).lower() == key), [])
        if not paths:
            raise ModError("Файлы мода не найдены — обновите список установленных модов.")
        if enabled and all(_is_vpk_chunk(p.name) for p in paths):
            raise ModError("У файла мода отсутствует основной VPK; установите мод заново.")
        if enabled:
            main = next(p for p in paths if not _is_vpk_chunk(p.name))
            try:
                with main.open("rb") as fh:
                    known = fh.read(4) == struct.pack("<I", 0x55AA1234)
                if known:
                    _vpk_resources(paths)
            except _VpkUnverified:
                pass
            except OSError as exc:
                raise ModError(f"Не удалось прочитать VPK: {exc}") from exc
        moves = []
        for src in paths:
            base = _strip_off(src.name)
            dst = addons / (base if enabled else base + DISABLED_SUFFIX)
            if src.name != dst.name:
                moves.append((src, dst))
        self._move_files(moves)

    @staticmethod
    def _move_files(moves: list[tuple[Path, Path]]) -> None:
        """Переименовывает набор целиком, не перезаписывая файлы при конфликте."""
        destinations = set()
        for src, dst in moves:
            key = str(dst).lower()
            if key in destinations or dst.exists():
                raise ModError(f"Конфликт имён «{dst.name}». Оба файла сохранены.")
            destinations.add(key)
        completed: list[tuple[Path, Path]] = []
        try:
            for src, dst in moves:
                src.rename(dst)
                completed.append((src, dst))
        except OSError as exc:
            for src, dst in reversed(completed):
                try:
                    if not src.exists():
                        dst.rename(src)
                except OSError:
                    pass
            raise ModError(f"Не удалось перенести файлы мода (закройте игру): {exc}") from exc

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
        self._assert_game_closed()
        self.prepare_game_folder()
        backup = self._backup_dir
        assert backup is not None
        if backup.exists():
            if self.addons_dir and self.addons_dir.is_dir() and any(self.addons_dir.iterdir()):
                self.restore_after_vanilla()
            else:
                return 0  # моды уже убраны
        addons = self.ensure_addons_dir()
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
        self._assert_game_closed()
        try:
            if not addons.exists():
                backup.rename(addons)
                return True
            # Если addons заново создали во время игры, переносим старые
            # наборы целиком, не смешивая dir и части двух разных модов.
            db = self._load_db()
            sets = self._scan_sets(backup)
            used = self._used_slots(addons) | self._used_slots(backup)
            occupied = {p.name.lower() for p in addons.iterdir()}
            occupied_keys = {_set_key(p.name).lower() for p in addons.iterdir()
                             if p.is_file() and p.name.lower().endswith((".vpk", ".vpk.off"))}
            moves: list[tuple[Path, Path]] = []
            seen: set[Path] = set()
            meta_moves: list[tuple[str, str]] = []
            for paths in sets:
                old_base = self._set_base(paths)
                key = _set_key(old_base).lower()
                conflict = key in occupied_keys or any(p.name.lower() in occupied for p in paths)
                if conflict:
                    slot = next((i for i in range(_PAK_MIN, _PAK_MAX + 1) if i not in used), None)
                    if slot is None:
                        raise ModError("Нет свободного слота для возврата модов; резервная папка сохранена.")
                    used.add(slot)
                    new_base = f"pak{slot:02d}_dir.vpk"
                    meta_moves.append((old_base, new_base))
                    new_paths = [addons / _renamed_for_slot(p.name, slot) for p in paths]
                else:
                    new_paths = [addons / p.name for p in paths]
                moves.extend(zip(paths, new_paths))
                occupied.update(p.name.lower() for p in new_paths)
                seen.update(paths)
            for item in backup.iterdir():
                if item in seen:
                    continue
                target = addons / item.name
                if target.name.lower() in occupied:
                    stem, suffix = os.path.splitext(item.name)
                    counter = 2
                    while f"{stem} ({counter}){suffix}".lower() in occupied:
                        counter += 1
                    target = addons / f"{stem} ({counter}){suffix}"
                occupied.add(target.name.lower())
                moves.append((item, target))
            self._move_files(moves)
            for old_base, new_base in meta_moves:
                if old_base in db:
                    db[new_base] = db.pop(old_base)
            if meta_moves:
                self._save_db(db)
            try:
                backup.rmdir()
            except OSError:
                pass
            return True
        except OSError as exc:
            raise ModError(f"Не удалось вернуть моды: {exc}") from exc
