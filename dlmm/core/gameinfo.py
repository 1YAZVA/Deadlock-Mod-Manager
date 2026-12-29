# -*- coding: utf-8 -*-
"""Правка game/citadel/gameinfo.gi: подключение папки addons.

Deadlock читает моды только если в блоке ``SearchPaths`` есть запись
``Game citadel/addons``. Steam заменяет gameinfo.gi при обновлении игры
(примерно раз в месяц) и при «Проверить целостность файлов», после чего
моды перестают загружаться без единой ошибки. Здесь мы аккуратно
дописываем нужные строки, не трогая остальной файл:

    SearchPaths
    {
        Game_UILanguage     citadel_*LANGUAGE*
        Game_LowViolence    citadel_lv
        Game                citadel/addons
        Mod                 citadel
        Write               citadel
        Game                citadel
        Mod                 core
        Write               core
        Game                core
    }

``Mod``/``Write`` для citadel и core нужны, чтобы игра не падала при
запуске с «Unable to read default keybinding configuration».

Перед первой правкой рядом создаётся резервная копия
``gameinfo.gi.dlmm.bak``. Если Valve выпустит новую версию файла, Steam
заменит его целиком — старую копию поверх нового файла класть нельзя,
поэтому приложение просто дописывает строки в актуальный файл.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import stat
import tempfile
from pathlib import Path

GAMEINFO_SUBPATH = Path("game") / "citadel" / "gameinfo.gi"
BACKUP_SUFFIX = ".dlmm.bak"

_ADDONS_VALUE = "citadel/addons"
_CITADEL_VALUE = "citadel"
_CORE_VALUE = "core"

_SEARCH_RE = re.compile(r'^\ufeff?[ \t]*(?:"SearchPaths"|SearchPaths\b)[ \t]*(.*)$', re.IGNORECASE)
_ENTRY_RE = re.compile(r'^([ \t]*)("?)([A-Za-z_][A-Za-z0-9_]*)\2([ \t]+)(\S.*?)\s*$')

log = logging.getLogger(__name__)


class GameInfoError(RuntimeError):
    """Не удалось прочитать или изменить gameinfo.gi."""


def gameinfo_path(game_dir: str | Path | None) -> Path | None:
    """Путь к gameinfo.gi внутри каталога игры."""
    if not game_dir:
        return None
    return Path(game_dir) / GAMEINFO_SUBPATH


def _normalize_value(value: str) -> str:
    return value.strip().strip('"').replace("\\", "/").rstrip("/").lower()


def _find_search_block(lines: list[str]) -> tuple[int, int] | None:
    """Индексы строк с открывающей и закрывающей скобками блока SearchPaths."""
    for index, line in enumerate(lines):
        match = _SEARCH_RE.match(line)
        if not match or match.group(1).strip().startswith("//"):
            continue
        if "{" in match.group(1):
            open_index = index
        else:
            open_index = None
            # Между SearchPaths и { обычно нет ничего, кроме пустых строк
            # и комментариев; дальше начинается уже содержимое блока.
            for probe in range(index + 1, len(lines)):
                text = lines[probe].strip()
                if not text or text.startswith("//"):
                    continue
                if text.startswith("{"):
                    open_index = probe
                break
            if open_index is None:
                continue

        depth = 0
        for probe in range(open_index, len(lines)):
            code = lines[probe].split("//", 1)[0]
            depth += code.count("{") - code.count("}")
            if depth == 0:
                return open_index, probe
        return None
    return None


def _parse_entries(
    lines: list[str], open_index: int, close_index: int
) -> list[tuple[int, str, str]]:
    """Записи блока: (номер строки, ключ, значение)."""
    entries: list[tuple[int, str, str]] = []
    for index in range(open_index + 1, close_index):
        code = lines[index].split("//", 1)[0].strip()
        if not code or code in ("{", "}"):
            continue
        match = _ENTRY_RE.match(code)
        if match:
            entries.append((index, match.group(3), match.group(5)))
    return entries


def _indent_and_separator(
    lines: list[str], entries: list[tuple[int, str, str]]
) -> tuple[str, dict[str, str], str]:
    """Отступ и разделители между ключом и значением как в файле."""
    indent = "\t\t\t"
    separators: dict[str, str] = {}
    for index, key, _ in entries:
        match = _ENTRY_RE.match(lines[index])
        if match:
            indent = match.group(1)
            separators.setdefault(key.lower(), match.group(4))
    default = max(separators.values(), key=len) if separators else "\t\t\t\t"
    return indent, separators, default


def _read_gameinfo(path: Path) -> str:
    try:
        with open(
            path, "r", encoding="utf-8", errors="surrogateescape", newline=""
        ) as fh:
            return fh.read()
    except OSError as exc:
        raise GameInfoError(f"Не удалось прочитать {path}: {exc}") from exc


def _write_gameinfo(path: Path, text: str, previous: str) -> None:
    """Атомарная запись с обходом атрибута «только чтение»."""
    original_mode = None
    tmp = None
    try:
        # Каждый новый исходный вариант сохраняется отдельно. Никогда не
        # заменяем файл Steam старой резервной копией поверх обновления.
        original = previous.encode("utf-8", errors="surrogateescape")
        if path.read_bytes() != original:
            raise OSError("Файл изменился после чтения, повторите действие")
        backup = path.with_name(path.name + BACKUP_SUFFIX)
        if backup.exists() and backup.read_bytes() != original:
            digest = hashlib.sha256(original).hexdigest()[:16]
            backup = path.with_name(path.name + BACKUP_SUFFIX + "." + digest)
        if not backup.exists():
            shutil.copy2(path, backup)
        if backup.read_bytes() != original:
            raise OSError("Не удалось создать точную резервную копию")

        original_mode = path.stat().st_mode
        if not os.access(path, os.W_OK):
            os.chmod(path, original_mode | stat.S_IWRITE)
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", errors="surrogateescape", newline="",
            dir=path.parent, prefix=path.name + ".dlmm-", delete=False,
        ) as fh:
            tmp = Path(fh.name)
            fh.write(text)
        if path.read_bytes() != original:
            raise OSError("Файл изменился во время ремонта, повторите действие")
        os.replace(tmp, path)
    except OSError as exc:
        raise GameInfoError(
            f"Не удалось записать {path}: {exc}\n"
            "Закройте игру и снимите атрибут «только чтение» с gameinfo.gi."
        ) from exc
    finally:
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        if original_mode is not None:
            try:
                os.chmod(path, original_mode)
            except OSError:
                pass


def addons_path_present(game_dir: str | Path | None) -> bool | None:
    """Есть ли в gameinfo.gi запись citadel/addons.

    None — файла нет (путь к игре не задан или это не Deadlock).
    """
    path = gameinfo_path(game_dir)
    if path is None or not path.is_file():
        return None
    text = _read_gameinfo(path)
    lines = text.splitlines(keepends=True)
    block = _find_search_block(lines)
    if block is None:
        raise GameInfoError(
            "В gameinfo.gi не найден блок SearchPaths — файл повреждён. "
            "В Steam выберите «Проверить целостность файлов игры»."
        )
    entries = _parse_entries(lines, *block)
    return any(
        key.lower() == "game" and _normalize_value(value) == _ADDONS_VALUE
        for _, key, value in entries
    )


def ensure_addons_path(game_dir: str | Path | None) -> bool:
    """Дописывает в SearchPaths записи для addons, Mod и Write.

    Возвращает True, если файл был изменён. Идемпотентна: повторный вызов
    ничего не делает. Не трогает другие секции gameinfo.gi.
    """
    path = gameinfo_path(game_dir)
    if path is None or not path.is_file():
        raise GameInfoError("gameinfo.gi не найден — проверьте путь к игре.")

    text = _read_gameinfo(path)
    lines = text.splitlines(keepends=True)
    block = _find_search_block(lines)
    if block is None:
        raise GameInfoError(
            "В gameinfo.gi не найден блок SearchPaths — файл повреждён. "
            "В Steam выберите «Проверить целостность файлов игры»."
        )
    open_index, close_index = block
    entries = _parse_entries(lines, open_index, close_index)
    if not entries:
        raise GameInfoError(
            "Блок SearchPaths в gameinfo.gi пуст — запустите проверку "
            "целостности файлов в Steam."
        )

    existing = {
        (key.lower(), _normalize_value(value)) for _, key, value in entries
    }
    # Не достраиваем неизвестную структуру игры по догадке.
    if not {("game", _CITADEL_VALUE), ("game", _CORE_VALUE)}.issubset(existing):
        raise GameInfoError(
            "В SearchPaths отсутствуют базовые пути citadel/core. "
            "Проверьте целостность файлов игры в Steam; текущий файл не изменён."
        )
    indent, separators, default_separator = _indent_and_separator(lines, entries)
    newline = "\r\n" if "\r\n" in text else "\n"

    def make_line(key: str, value: str) -> str:
        separator = separators.get(key.lower(), default_separator)
        return f"{indent}{key}{separator}{value}{newline}"

    # Вставляем недостающие строки перед соответствующими базовыми путями.
    # Сначала вычисляем позиции, затем применяем снизу вверх, чтобы номера
    # строк не сдвигались.
    insertions: list[tuple[int, list[str]]] = []

    citadel_index = next(
        (
            index
            for index, _, value in entries
            if _normalize_value(value) == _CITADEL_VALUE
        ),
        close_index,
    )
    citadel_lines: list[str] = []
    if ("game", _ADDONS_VALUE) not in existing:
        citadel_lines.append(make_line("Game", _ADDONS_VALUE))
    if ("mod", _CITADEL_VALUE) not in existing:
        citadel_lines.append(make_line("Mod", _CITADEL_VALUE))
    if ("write", _CITADEL_VALUE) not in existing:
        citadel_lines.append(make_line("Write", _CITADEL_VALUE))
    if citadel_lines:
        insertions.append((citadel_index, citadel_lines))

    core_index = next(
        (
            index
            for index, _, value in entries
            if _normalize_value(value) == _CORE_VALUE
        ),
        close_index,
    )
    core_lines: list[str] = []
    if ("mod", _CORE_VALUE) not in existing:
        core_lines.append(make_line("Mod", _CORE_VALUE))
    if ("write", _CORE_VALUE) not in existing:
        core_lines.append(make_line("Write", _CORE_VALUE))
    if core_lines:
        insertions.append((core_index, core_lines))

    if not insertions:
        return False

    for index, added in sorted(insertions, key=lambda item: item[0], reverse=True):
        lines[index:index] = added

    _write_gameinfo(path, "".join(lines), text)
    log.info(
        "gameinfo.gi: добавлены записи для addons (%s)", path
    )
    return True
