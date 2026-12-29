# -*- coding: utf-8 -*-
"""Именованные профили модов: снимки состояния, без копирования и удаления VPK."""
from __future__ import annotations

import hashlib
from collections import Counter
import json
import os
import struct
import tempfile
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from dlmm.config import app_data_dir
from dlmm.core.mods import (
    DISABLED_SUFFIX,
    ModError,
    ModManager,
    _is_vpk_chunk,
    _strip_off,
    _vpk_resources,
    _VpkUnverified,
)

PROFILE_FILE = "mod_profiles.json"
_VERSION = 1


class ProfileError(RuntimeError):
    """Профиль не прочитан, не сохранён или не применён."""


@dataclass(frozen=True)
class ProfileEntry:
    identity: str
    name: str
    enabled: bool
    # Для каталожного мода поддерживаем и точную идентификацию по
    # содержимому: если пользователь переименовал VPK вручную, installed.json
    # больше не знает ID нового файла.
    fingerprints: tuple[str, ...] = ()


@dataclass(frozen=True)
class ModProfile:
    profile_id: str
    name: str
    updated_at: str
    entries: tuple[ProfileEntry, ...]

    @property
    def enabled_count(self) -> int:
        return sum(entry.enabled for entry in self.entries)


@dataclass(frozen=True)
class ApplyPlan:
    scope: str
    profile: ModProfile
    enabled: int
    disabled: int
    missing: tuple[ProfileEntry, ...]
    outside_profile: tuple[str, ...]
    # Список полных путей только к VPK непосредственно в addons.
    moves: tuple[tuple[Path, Path], ...]


@dataclass
class _InstalledGroup:
    identity: str
    name: str
    sets: list[list[Path]]

    @property
    def paths(self) -> list[Path]:
        return [path for paths in self.sets for path in paths]

    @property
    def enabled(self) -> bool:
        return all(not p.name.lower().endswith(DISABLED_SUFFIX) for p in self.paths)

    @property
    def all_disabled(self) -> bool:
        return all(p.name.lower().endswith(DISABLED_SUFFIX) for p in self.paths)


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _name(value: str) -> str:
    text = value.strip()
    if not text or len(text) > 64 or any(ord(ch) < 32 for ch in text):
        raise ProfileError("Название профиля должно содержать от 1 до 64 символов.")
    return text


def _decode_profile(raw: dict) -> ModProfile:
    profile_id, name, stamp = raw["profile_id"], raw["name"], raw["updated_at"]
    if not all(isinstance(value, str) and value for value in (profile_id, name, stamp)):
        raise ValueError("Invalid profile")
    entries: list[ProfileEntry] = []
    seen: set[str] = set()
    for entry in raw["entries"]:
        identity, label, enabled = entry["identity"], entry["name"], entry["enabled"]
        if (not isinstance(identity, str) or not identity or identity in seen
                or not isinstance(label, str) or not isinstance(enabled, bool)):
            raise ValueError("Invalid profile entry")
        hashes = entry.get("fingerprints", [])
        if (not isinstance(hashes, (list, tuple))
                or any(not isinstance(value, str) or len(value) != 64
                       or any(ch not in "0123456789abcdef" for ch in value)
                       for value in hashes)):
            raise ValueError("Invalid content fingerprints")
        seen.add(identity)
        entries.append(ProfileEntry(identity, label, enabled, tuple(hashes)))
    return ModProfile(profile_id, _name(name), stamp, tuple(entries))


class ProfileStore:
    """Локальное состояние профилей. Путь к игре — часть ключа хранилища.

    Каталожные моды идентифицируются моделью и ID GameBanana, а не pakNN.
    Для модов без ID используется SHA-256 всего набора VPK (имена слотов
    и .off не входят в хеш). Однажды прочитанные файлы кэшируются в памяти
    по пути и stat-метаданным на время работы менеджера.
    """

    def __init__(self, mods: ModManager, path: Path | None = None) -> None:
        self.mods = mods
        self.path = Path(path) if path is not None else app_data_dir() / PROFILE_FILE
        self._hash_cache: dict[tuple, str] = {}

    def scope(self) -> str:
        root = self.mods.game_path
        if root is None:
            raise ProfileError("Укажите папку Deadlock в настройках.")
        try:
            return os.path.normcase(str(root.resolve(strict=True)))
        except OSError as exc:
            raise ProfileError(f"Папка Deadlock недоступна: {exc}") from exc

    def _read(self) -> dict:
        if not self.path.exists():
            return {"version": _VERSION, "games": {}}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("version") != _VERSION:
                raise ValueError("Unknown format")
            games = data["games"]
            if not isinstance(games, dict):
                raise ValueError("Invalid games")
            for scope, rows in games.items():
                if not isinstance(scope, str) or not isinstance(rows, list):
                    raise ValueError("Invalid game")
                profiles = [_decode_profile(row) for row in rows]
                if (len({p.profile_id for p in profiles}) != len(profiles)
                        or len({p.name.casefold() for p in profiles}) != len(profiles)):
                    raise ValueError("Duplicate profiles")
            return data
        except (OSError, ValueError, TypeError, KeyError, ProfileError) as exc:
            raise ProfileError(
                f"Файл профилей повреждён или недоступен: {self.path}. "
                "Он не будет перезаписан."
            ) from exc

    def _write(self, data: dict) -> None:
        tmp: Path | None = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.path.parent,
                prefix=".profiles-", suffix=".tmp", delete=False,
            ) as handle:
                tmp = Path(handle.name)
                json.dump(data, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.path)
        except OSError as exc:
            raise ProfileError(f"Не удалось сохранить профили: {exc}") from exc
        finally:
            if tmp is not None:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass

    def list_profiles(self) -> list[ModProfile]:
        scope = self.scope()
        return [_decode_profile(row) for row in self._read()["games"].get(scope, [])]

    @staticmethod
    def _find(rows: list[dict], profile_id: str) -> int:
        for index, row in enumerate(rows):
            if row["profile_id"] == profile_id:
                return index
        raise ProfileError("Профиль не найден для выбранной установки игры.")

    @staticmethod
    def _unique_name(rows: list[dict], name: str, exclude: str = "") -> str:
        value = _name(name)
        if any(row["name"].casefold() == value.casefold()
               and row["profile_id"] != exclude for row in rows):
            raise ProfileError("Профиль с таким названием уже существует.")
        return value

    def _guard(self) -> None:
        try:
            self.mods._assert_game_closed()
        except ModError as exc:
            raise ProfileError(str(exc)) from exc
        if self.mods.is_vanilla_active():
            raise ProfileError("Сначала верните моды после запуска без модов.")

    def _hash_file(self, path: Path) -> str:
        stat = path.stat()
        key = (str(path.resolve()), stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        cached = self._hash_cache.get(key)
        if cached is not None:
            return cached
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            while chunk := handle.read(4 * 1024 * 1024):
                digest.update(chunk)
        after = path.stat()
        if (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns) != (
            after.st_size, after.st_mtime_ns, after.st_ctime_ns
        ):
            raise ProfileError(f"Мод изменился при чтении: {path.name}. Повторите действие.")
        value = digest.hexdigest()
        self._hash_cache[key] = value
        return value

    def _fingerprint(self, paths: list[Path]) -> str:
        fragments: list[tuple[str, str]] = []
        for path in paths:
            base = _strip_off(path.name)
            role = base[-7:-4] if _is_vpk_chunk(base) else "dir"
            fragments.append((role, self._hash_file(path)))
        payload = json.dumps(sorted(fragments), separators=(",", ":")).encode("ascii")
        return hashlib.sha256(payload).hexdigest()

    def _inventory(self) -> dict[str, _InstalledGroup]:
        self._guard()
        # Не создаём addons и не трогаем установленную игру при сохранении
        # снимка. Отсутствие папки означает пустой набор модов.
        folder = self.mods.addons_dir
        if folder is None:
            raise ProfileError("Укажите папку Deadlock в настройках.")
        if not folder.exists():
            return {}
        try:
            if not folder.is_dir():
                raise ProfileError(f"Папка модов недоступна: {folder}")
            # Считываем каталог напрямую, чтобы ошибка доступа не выдавала
            # ложное впечатление, будто пользователь удалил все моды.
            actual = {p.name for p in folder.iterdir()
                      if p.is_file() and p.name.lower().endswith((".vpk", ".vpk.off"))}
            sets = self.mods._scan_sets(folder)
            if actual != {p.name for paths in sets for p in paths}:
                raise ProfileError("Не удалось полностью прочитать папку модов.")
            db = {key.casefold(): meta for key, meta in self.mods._load_db().items()
                  if isinstance(key, str) and isinstance(meta, dict)}
            result: dict[str, _InstalledGroup] = {}
            local_ordinals: dict[str, int] = {}
            for paths in sorted(sets, key=lambda group: self.mods._set_base(group).casefold()):
                if any(path.is_symlink() for path in paths):
                    raise ProfileError("В папке модов есть символическая ссылка VPK. "
                                       "Для безопасности профили её не изменяют.")
                base = self.mods._set_base(paths)
                meta = db.get(base.casefold(), {})
                name = str(meta.get("mod_name") or base)
                mod_id = meta.get("mod_id")
                if isinstance(mod_id, int) and not isinstance(mod_id, bool) and mod_id > 0:
                    model = str(meta.get("model") or "Mod").casefold()
                    identity = f"catalog:{model}:{mod_id}"
                else:
                    # Одинаковые локальные копии различаем порядковым
                    # номером. При перестановке идентичных файлов сохраняется
                    # число включённых копий, их содержимое одинаково.
                    fingerprint = self._fingerprint(paths)
                    ordinal = local_ordinals.get(fingerprint, 0) + 1
                    local_ordinals[fingerprint] = ordinal
                    identity = f"local:{fingerprint}:{ordinal}"
                group = result.setdefault(identity, _InstalledGroup(identity, name, []))
                group.sets.append(paths)
            return result
        except OSError as exc:
            raise ProfileError(f"Не удалось прочитать VPK: {exc}") from exc

    def snapshot(self) -> tuple[ProfileEntry, ...]:
        groups = self._inventory()
        incomplete = [group.name for group in groups.values()
                      if not (group.enabled or group.all_disabled)]
        if incomplete:
            raise ProfileError(
                "У некоторых модов включены не все части: " + ", ".join(incomplete)
                + ". Сначала включите или отключите их целиком в установленных модах."
            )
        try:
            entries = [
                ProfileEntry(
                    group.identity, group.name, group.enabled,
                    tuple(sorted(self._fingerprint(paths) for paths in group.sets))
                    if group.identity.startswith("catalog:") else (),
                )
                for group in groups.values()
            ]
        except OSError as exc:
            raise ProfileError(f"Не удалось сохранить идентификаторы VPK: {exc}") from exc
        return tuple(sorted(entries, key=lambda entry: (entry.name.casefold(), entry.identity)))

    def create(self, name: str) -> ModProfile:
        scope = self.scope()
        data = self._read()
        rows = data["games"].setdefault(scope, [])
        name = self._unique_name(rows, name)
        profile = ModProfile(uuid.uuid4().hex, name, _timestamp(), self.snapshot())
        rows.append(asdict(profile))
        self._write(data)
        return profile

    def save_current(self, profile_id: str) -> ModProfile:
        scope = self.scope()
        data = self._read()
        rows = data["games"].get(scope, [])
        index = self._find(rows, profile_id)
        old = _decode_profile(rows[index])
        profile = ModProfile(old.profile_id, old.name, _timestamp(), self.snapshot())
        rows[index] = asdict(profile)
        self._write(data)
        return profile

    def rename(self, profile_id: str, name: str) -> ModProfile:
        scope = self.scope()
        data = self._read()
        rows = data["games"].get(scope, [])
        index = self._find(rows, profile_id)
        old = _decode_profile(rows[index])
        profile = ModProfile(old.profile_id, self._unique_name(rows, name, profile_id),
                             old.updated_at, old.entries)
        rows[index] = asdict(profile)
        self._write(data)
        return profile

    def delete(self, profile_id: str) -> None:
        scope = self.scope()
        data = self._read()
        rows = data["games"].get(scope, [])
        rows.pop(self._find(rows, profile_id))
        self._write(data)

    def plan_apply(self, profile_id: str) -> ApplyPlan:
        scope = self.scope()
        data = self._read()
        rows = data["games"].get(scope, [])
        profile = _decode_profile(rows[self._find(rows, profile_id)])
        groups = self._inventory()
        desired = {entry.identity: entry.enabled for entry in profile.entries}
        missing: list[ProfileEntry] = []
        # Если ID GameBanana потерялся после ручного переименования VPK,
        # принимаем в профиль точные совпадения содержимого всего набора.
        # Не угадываем между несколькими одинаковыми копиями: при
        # неоднозначности мод останется в списке отсутствующих.
        candidates: dict[str, list[str]] = {}
        for identity in groups:
            if identity.startswith("local:") and identity not in desired:
                fingerprint = identity.split(":")[1]
                candidates.setdefault(fingerprint, []).append(identity)
        unresolved = [entry for entry in profile.entries if entry.identity not in groups]
        requests = Counter(h for entry in unresolved for h in entry.fingerprints)
        for entry in unresolved:
            required = Counter(entry.fingerprints)
            if required and all(requests[h] == n and len(candidates.get(h, [])) == n
                                for h, n in required.items()):
                for fingerprint in required:
                    for current in candidates.pop(fingerprint):
                        desired[current] = entry.enabled
            else:
                missing.append(entry)
        moves: list[tuple[Path, Path]] = []
        enabled = disabled = 0
        outside_profile: list[str] = []
        for identity, group in groups.items():
            enable = desired.get(identity, False)
            if identity not in desired:
                outside_profile.append(group.name)
            if enable:
                enabled += 1
            else:
                disabled += 1
            for paths in group.sets:
                # Не активируем заведомо неполные VPK, проверяем тот же
                # индекс и наличие частей, что и обычный переключатель.
                if enable and any(p.name.lower().endswith(DISABLED_SUFFIX) for p in paths):
                    main = next((p for p in paths if not _is_vpk_chunk(p.name)), None)
                    if main is None:
                        raise ProfileError(f"У мода «{group.name}» отсутствует основной VPK.")
                    try:
                        with main.open("rb") as handle:
                            known = handle.read(4) == struct.pack("<I", 0x55AA1234)
                        if known:
                            _vpk_resources(paths)
                    except _VpkUnverified:
                        pass
                    except (OSError, ModError) as exc:
                        raise ProfileError(f"Нельзя включить «{group.name}»: {exc}") from exc
                for path in paths:
                    base = _strip_off(path.name)
                    target = path.with_name(base if enable else base + DISABLED_SUFFIX)
                    if target.name != path.name:
                        moves.append((path, target))
        moves.sort(key=lambda pair: pair[0].name.casefold())
        self._preflight(moves)
        return ApplyPlan(scope, profile, enabled, disabled, tuple(missing),
                         tuple(sorted(outside_profile, key=str.casefold)), tuple(moves))

    @staticmethod
    def _preflight(moves: list[tuple[Path, Path]] | tuple[tuple[Path, Path], ...]) -> None:
        destinations: set[str] = set()
        for src, dst in moves:
            if (not src.is_file() or src.is_symlink() or src.parent != dst.parent
                    or _strip_off(src.name).casefold() != _strip_off(dst.name).casefold()):
                raise ProfileError(f"Файл мода изменился: {src.name}. Повторите действие.")
            key = str(dst).casefold()
            if key in destinations or dst.exists():
                raise ProfileError(f"Конфликт имён «{dst.name}». Оба файла сохранены.")
            destinations.add(key)

    def apply(self, profile_id: str, expected: ApplyPlan | None = None) -> ApplyPlan:
        """Применяет профиль переименованием набора с откатом при любой ошибке.

        Не меняет installed.json, не удаляет моды и не затрагивает gameinfo.gi.
        """
        plan = self.plan_apply(profile_id)
        if expected is not None and plan != expected:
            raise ProfileError("Список модов или профиль изменился. Проверьте и подтвердите заново.")
        self._guard()
        self._preflight(plan.moves)
        completed: list[tuple[Path, Path]] = []
        try:
            for src, dst in plan.moves:
                if dst.exists():
                    raise OSError(f"Файл назначения {dst.name} уже существует")
                src.rename(dst)
                completed.append((src, dst))
        except OSError as exc:
            rollback_failed: list[str] = []
            for src, dst in reversed(completed):
                try:
                    if src.exists():
                        raise OSError("исходный путь занят")
                    dst.rename(src)
                except OSError:
                    rollback_failed.append(f"{dst.name} → {src.name}")
            if rollback_failed:
                raise ProfileError(
                    f"Переключение прервано: {exc}. Не удалось вернуть: "
                    + ", ".join(rollback_failed)
                    + ". Файлы сохранены; проверьте установленные моды."
                ) from exc
            raise ProfileError(f"Профиль не применён: {exc}. Исходное состояние восстановлено.") from exc
        return plan
