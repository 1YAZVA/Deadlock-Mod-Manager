# -*- coding: utf-8 -*-
"""Read-only comparison of local mod installations with GameBanana files.

A profile can contain alternative downloads (e.g. skins in several colours).
A newer file/profile alone is NOT evidence that it replaces the installed file.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from dlmm.api.gamebanana import ModFile, ModRecord
from dlmm.core.mods import InstalledMod

Key = tuple[str, int]


def mod_key(mod: InstalledMod) -> Key | None:
    model = str(mod.model or "Mod").casefold()
    if model not in ("mod", "sound") or not mod.mod_id:
        return None
    return model, int(mod.mod_id)


def group_installed(mods: Iterable[InstalledMod]) -> tuple[dict[Key, InstalledMod], list[InstalledMod]]:
    """Keep Mod and Sound namespaces separate; list unmanaged mods separately."""
    groups, local = {}, []
    for mod in mods:
        key = mod_key(mod)
        if key is None:
            local.append(mod)
        else:
            groups.setdefault(key, mod)
    return groups, local


def identity(mod: InstalledMod) -> tuple:
    """Invalidate cached checks when a local install is replaced."""
    return (mod_key(mod), mod.file_id, mod.installed_at,
            getattr(mod, "source_name", ""), getattr(mod, "source_md5", ""),
            getattr(mod, "source_date_added", 0), getattr(mod, "source_version", ""))


@dataclass(frozen=True)
class UpdateResult:
    status: str  # current / update / alternatives / unknown / unavailable
    detail: str
    record: ModRecord
    candidates: tuple[ModFile, ...] = ()
    installed_file: ModFile | None = None

    @property
    def actionable(self) -> bool:
        return bool(self.candidates) and self.status in ("update", "alternatives")


def record_for(mod: InstalledMod, profile: dict | None = None) -> ModRecord:
    profile = profile or {}
    return ModRecord(mod_id=int(mod.mod_id or 0), name=profile.get("name") or mod.mod_name or mod.file_name,
                     model="Sound" if str(mod.model).casefold() == "sound" else "Mod",
                     author=profile.get("author") or mod.author, category=mod.category,
                     version=str(profile.get("version") or ""),
                     preview_url=profile.get("preview_url") or mod.preview_url,
                     profile_url=profile.get("profile_url") or "", obsolete=profile.get("obsolete"))


def check_update(mod: InstalledMod, profile: dict) -> UpdateResult:
    """Classify an installed archive without modifying any files.

    Compare stored archive hashes, never hashes of extracted VPKs. A unique
    newer download with the same archive name is a likely replacement; all
    other newer/unknown variants require an explicit choice. Profile versions
    are informational only, since they may refer to another download.
    """
    record = record_for(mod, profile)
    if not isinstance(profile.get("files"), list):
        raise ValueError("GameBanana не вернул список файлов")
    files = tuple(f for f in profile["files"] if isinstance(f, ModFile) and f.file_id and f.download_url)
    if not files:
        return UpdateResult("unavailable", "В профиле нет доступных файлов.", record)
    exact = next((f for f in files if f.file_id == mod.file_id), None)
    old_hash = str(getattr(mod, "source_md5", "") or "").casefold()
    old_name = str(getattr(mod, "source_name", "") or (exact.name if exact else "")).casefold()
    old_date = int(getattr(mod, "source_date_added", 0) or (exact.date_added if exact else 0))
    # No file ID -> cannot distinguish a manually selected alternative from a replacement.
    if not mod.file_id:
        return UpdateResult("alternatives", "Исходный файл неизвестен. Выберите вариант вручную.", record, files)
    same_hash = lambda f: bool(old_hash and f.md5 and old_hash == f.md5.casefold())
    if exact and old_hash and exact.md5 and not same_hash(exact):
        return UpdateResult("update", "Изменилось содержимое установленного файла (MD5).", record, (exact,), exact)
    same_name_newer = tuple(f for f in files if f is not exact and old_name and f.name.casefold() == old_name
                            and old_date and f.date_added > old_date and not same_hash(f))
    # Only one identifiable same-name replacement; do not silently substitute variants.
    if len(same_name_newer) == 1:
        return UpdateResult("update", "Найден более новый архив с тем же именем. Проверьте вариант перед установкой.",
                            record, same_name_newer, exact)
    if exact is None:
        if any(same_hash(f) for f in files):
            return UpdateResult("current", "Файл с тем же содержимым доступен под другим ID.", record)
        return UpdateResult("alternatives", "Исходный файл больше не доступен. Выберите актуальный вариант.",
                            record, files)
    if old_date and exact.date_added > old_date and not same_hash(exact):
        return UpdateResult("alternatives", "Дата исходного архива изменилась, но содержимое подтвердить не удалось.",
                            record, (exact,), exact)
    newer = tuple(f for f in files if f is not exact and old_date and f.date_added > old_date and not same_hash(f))
    if newer:
        return UpdateResult("alternatives", "Есть новые файлы. Они могут быть другими вариантами мода.",
                            record, newer, exact)
    uncertain = any(f is not exact and not same_hash(f) and (not old_date or not f.date_added) for f in files)
    if uncertain:
        return UpdateResult("unknown", "Для сравнения вариантов недостаточно дат загрузки.", record, installed_file=exact)
    if old_hash and not exact.md5:
        return UpdateResult("unknown", "MD5 текущего архива недоступна.", record, installed_file=exact)
    return UpdateResult("current", "Исходный файл доступен, более новых файлов не найдено.", record, installed_file=exact)
