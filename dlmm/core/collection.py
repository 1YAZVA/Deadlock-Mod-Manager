# -*- coding: utf-8 -*-
"""Сборки модов: экспорт установленного набора и импорт чужой сборки.

Сборка — это не сами VPK, а список модов GameBanana (раздел Mod/Sound, id,
выбранный файл). Поэтому её можно отправить обычным текстом или ссылкой:
получатель вставляет её в менеджер, а тот по очереди скачивает и
устанавливает моды через общую панель загрузок.
"""
from __future__ import annotations

import base64
import json
import re
import zlib
from dataclasses import dataclass

COLLECTION_HEADER = "# Deadlock Mod Manager — сборка модов"
COLLECTION_HINT = "# Вставьте этот текст в «Импорт сборки» в менеджере."
LINK_PREFIX = "deadlock-mod-manager://collection/"

_LINK_RE = re.compile(
    r"deadlock-mod-manager:(?://)?collection/([A-Za-z0-9_\-=]+)",
    re.IGNORECASE,
)
_PROFILE_RE = re.compile(
    r"gamebanana\.com/(mods|sounds|wips)/(\d+)", re.IGNORECASE
)
_FIELD_SEP = "|"


def normalize_model(value) -> str:
    """Приводит раздел GameBanana к «Mod» или «Sound»."""
    return "Sound" if str(value or "").strip().casefold() == "sound" else "Mod"


def _as_int(value, default: int | None = None) -> int | None:
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return default
    return number


def _clean_field(value) -> str:
    """Убирает переводы строк и разделитель, чтобы не ломать формат."""
    text = str(value or "").replace("\r", " ").replace("\n", " ")
    return text.replace(_FIELD_SEP, "/").strip()


@dataclass(frozen=True)
class CollectionItem:
    """Один мод в сборке."""

    mod_id: int
    model: str = "Mod"          # Mod / Sound
    file_id: int | None = None  # конкретный файл; None — первый в профиле
    name: str = ""
    author: str = ""
    category: str = ""

    @property
    def key(self) -> tuple[str, int]:
        """Ключ уникальности: один и тот же id бывает и модом, и звуком."""
        return (self.model.casefold(), self.mod_id)

    @property
    def title(self) -> str:
        if self.name:
            return self.name
        noun = "Звук" if self.model.casefold() == "sound" else "Мод"
        return f"{noun} #{self.mod_id}"

    def to_row(self) -> list:
        return [
            normalize_model(self.model),
            int(self.mod_id),
            self.file_id,
            self.name,
            self.author,
            self.category,
        ]

    @classmethod
    def from_row(cls, row) -> "CollectionItem | None":
        if not isinstance(row, (list, tuple)) or len(row) < 2:
            return None
        mod_id = _as_int(row[1])
        if not mod_id or mod_id <= 0:
            return None
        file_id = _as_int(row[2]) if len(row) > 2 else None
        if file_id is not None and file_id <= 0:
            file_id = None

        def as_str(index: int) -> str:
            return str(row[index]) if len(row) > index and row[index] else ""

        return cls(
            mod_id=mod_id,
            model=normalize_model(row[0]),
            file_id=file_id,
            name=_clean_field(as_str(3)),
            author=_clean_field(as_str(4)),
            category=_clean_field(as_str(5)),
        )


def items_from_installed(mods) -> list[CollectionItem]:
    """Собирает сборку из установленных модов (дубликаты и пустые id — прочь)."""
    seen: set[tuple[str, int]] = set()
    result: list[CollectionItem] = []
    for mod in mods:
        mod_id = _as_int(getattr(mod, "mod_id", None))
        if not mod_id or mod_id <= 0:
            continue
        item = CollectionItem(
            mod_id=mod_id,
            model=normalize_model(getattr(mod, "model", "Mod")),
            file_id=_as_int(getattr(mod, "file_id", None)) or None,
            name=_clean_field(getattr(mod, "mod_name", "")),
            author=_clean_field(getattr(mod, "author", "")),
            category=_clean_field(getattr(mod, "category", "")),
        )
        if item.key in seen:
            continue
        seen.add(item.key)
        result.append(item)
    return result


def encode_collection(items: list[CollectionItem], with_header: bool = True) -> str:
    """Текст сборки: по строке на мод, поля через «|».

    Формат намеренно простой: его можно отправить в Discord или Telegram,
    а лишние строки/комментарии парсер спокойно пропускает.
    """
    lines: list[str] = []
    if with_header:
        lines.extend(
            [
                COLLECTION_HEADER,
                COLLECTION_HINT,
                f"# Модов: {len(items)}",
            ]
        )
    for item in items:
        lines.append(
            _FIELD_SEP.join(
                [
                    normalize_model(item.model),
                    str(int(item.mod_id)),
                    str(item.file_id or ""),
                    _clean_field(item.name),
                    _clean_field(item.author),
                    _clean_field(item.category),
                ]
            )
        )
    return "\n".join(lines) + "\n"


def _parse_line(line: str) -> CollectionItem | None:
    """Одна строка сборки, ссылка на профиль GameBanana или голый id."""
    if _FIELD_SEP in line:
        parts = line.split(_FIELD_SEP, 5)
        if len(parts) >= 2 and parts[0].strip().casefold() in {"mod", "sound"}:
            return CollectionItem.from_row(parts)
    match = _PROFILE_RE.search(line)
    if match:
        model = "Sound" if match.group(1).casefold() == "sounds" else "Mod"
        return CollectionItem(mod_id=int(match.group(2)), model=model)
    if line.isdigit():
        return CollectionItem(mod_id=int(line))
    return None


def parse_collection(text: str) -> list[CollectionItem]:
    """Разбирает текст или ссылку сборки; возвращает уникальные моды."""
    if not isinstance(text, str) or not text.strip():
        return []
    link = _LINK_RE.search(text)
    if link:
        items = _decode_link_token(link.group(1))
        if items:
            return items

    result: list[CollectionItem] = []
    seen: set[tuple[str, int]] = set()
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        item = _parse_line(line)
        if item is None or item.key in seen:
            continue
        seen.add(item.key)
        result.append(item)
    return result


def encode_collection_link(items: list[CollectionItem]) -> str:
    """Короткая ссылка deadlock-mod-manager://collection/… для мессенджеров."""
    payload = {
        "v": 1,
        "items": [item.to_row() for item in items],
    }
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )
    token = base64.urlsafe_b64encode(zlib.compress(raw, 9)).decode("ascii")
    return LINK_PREFIX + token.rstrip("=")


def parse_collection_link(text: str) -> list[CollectionItem]:
    """Разбирает только ссылку сборки (для протокола приложения)."""
    match = _LINK_RE.search(text or "")
    if not match:
        return []
    return _decode_link_token(match.group(1))


def _decode_link_token(token: str) -> list[CollectionItem]:
    try:
        padded = token + "=" * (-len(token) % 4)
        raw = zlib.decompress(base64.urlsafe_b64decode(padded.encode("ascii")))
        data = json.loads(raw.decode("utf-8"))
    except Exception:  # noqa: BLE001 — битая ссылка не должна ронять приложение
        return []
    rows = data.get("items") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return []
    result: list[CollectionItem] = []
    seen: set[tuple[str, int]] = set()
    for row in rows:
        item = CollectionItem.from_row(row)
        if item is None or item.key in seen:
            continue
        seen.add(item.key)
        result.append(item)
    return result
