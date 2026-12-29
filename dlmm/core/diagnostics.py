"""Read-only VPK diagnostics. A matching resource path is not a compatibility test."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from dlmm.core import gameinfo
from dlmm.core.mods import (
    DISABLED_SUFFIX, ModError, ModManager, _VpkUnverified, _vpk_resources,
)


@dataclass(frozen=True)
class ModRef:
    name: str
    bases: tuple[str, ...]
    files: tuple[tuple[str, int, int], ...]
    state: str

    @property
    def active(self) -> bool:
        return self.state != "disabled"


@dataclass(frozen=True)
class Issue:
    kind: str
    title: str
    detail: str
    mods: tuple[ModRef, ...] = ()
    resources: tuple[str, ...] = ()
    total_resources: int = 0


@dataclass
class DiagnosticReport:
    game: Path | None
    issues: list[Issue] = field(default_factory=list)
    installed: int = 0
    active: int = 0
    disabled: int = 0
    checked_sets: int = 0
    total_sets: int = 0
    cancelled: bool = False
    vanilla: bool = False


def _active(path: Path) -> bool:
    return not path.name.lower().endswith(DISABLED_SUFFIX)


def _signature(paths: list[Path]) -> tuple[tuple[str, int, int], ...]:
    rows = []
    for path in paths:
        stat = path.stat()
        rows.append((path.name, stat.st_size, stat.st_mtime_ns))
    return tuple(sorted(rows))


def scan_diagnostics(manager: ModManager, cancelled: Callable[[], bool] = lambda: False) -> DiagnosticReport:
    report = DiagnosticReport(manager.game_path)
    if report.game is None:
        report.issues.append(Issue("setup", "Папка Deadlock не найдена",
                                   "Укажите расположение игры в настройках или запустите восстановление."))
        return report
    if manager.is_vanilla_active():
        report.vanilla = True
        report.issues.append(Issue("info", "Моды временно убраны",
                                   "Активен режим без модов. Верните моды перед проверкой конфликтов."))
        return report
    try:
        if not gameinfo.addons_path_present(report.game):
            report.issues.append(Issue("setup", "Папка модов не подключена в игре",
                                       "Проверьте SearchPaths в gameinfo.gi с помощью восстановления."))
    except (OSError, gameinfo.GameInfoError) as exc:
        report.issues.append(Issue("setup", "Не удалось проверить gameinfo.gi", str(exc)))
    addons = manager.addons_dir
    if addons is None or not addons.is_dir():
        report.issues.append(Issue("setup", "Папка addons отсутствует",
                                   "Восстановление создаст необходимую папку."))
        return report
    try:
        list(addons.iterdir())
        sets = manager._scan_sets(addons)
        report.total_sets = len(sets)
        installed = manager.list_installed()
    except (OSError, TypeError, AttributeError, ValueError) as exc:
        report.issues.append(Issue("unverified", "Не удалось прочитать список модов", str(exc)))
        return report
    by_base = {manager._set_base(paths).lower(): paths for paths in sets}
    owners: dict[str, ModRef] = {}
    groups = [(mod.mod_name or mod.file_name, tuple(mod.file_names or [mod.file_name]))
              for mod in installed]
    known = {base.lower() for _, bases in groups for base in bases}
    groups.extend((manager._set_base(paths), (manager._set_base(paths),))
                  for key, paths in by_base.items() if key not in known)
    for name, bases in groups:
        paths = [path for base in bases for path in by_base.get(base.lower(), [])]
        if not paths:
            continue
        flags = [_active(path) for path in paths]
        state = "active" if all(flags) else "mixed" if any(flags) else "disabled"
        try:
            files = _signature(paths)
        except OSError:
            files = ()
        ref = ModRef(name, bases, files, state)
        for base in bases:
            owners[base.lower()] = ref
        report.installed += 1
        if ref.active:
            report.active += 1
            if ref.state == "mixed":
                report.issues.append(Issue("invalid", "Мод включён не полностью",
                                           "Часть файлов отключена, часть активна.", (ref,)))
        else:
            report.disabled += 1
    occupied: dict[str, set[ModRef]] = defaultdict(set)
    for paths in sets:
        if cancelled():
            report.cancelled = True
            return report
        base = manager._set_base(paths)
        owner = owners[base.lower()]
        try:
            if any(path.is_symlink() for path in paths):
                raise _VpkUnverified("ссылки на внешние файлы не проверяются")
            resources = _vpk_resources(paths)
            report.checked_sets += 1
            if all(_active(path) for path in paths):
                for resource in resources:
                    occupied[resource].add(owner)
        except ModError as exc:
            report.issues.append(Issue("invalid", f"Неполный или повреждённый VPK: {base}",
                                       str(exc), (owner,)))
        except (_VpkUnverified, OSError) as exc:
            report.issues.append(Issue("unverified", f"Не удалось проверить VPK: {base}",
                                       str(exc), (owner,)))
    # Group shared paths by exact set of participating mods instead of repeating
    # every involved mod for each path. Limit only the visible examples.
    overlaps: dict[tuple[ModRef, ...], list[str]] = defaultdict(list)
    for resource, mods in occupied.items():
        if cancelled():
            report.cancelled = True
            return report
        if len(mods) > 1:
            key = tuple(sorted(mods, key=lambda x: (x.name.casefold(), x.bases)))
            overlaps[key].append(resource)
    for refs, resources in sorted(overlaps.items(), key=lambda row: -len(row[1])):
        report.issues.append(Issue("conflict", "Совпадающие ресурсы включённых модов",
                                   "Моды изменяют одни и те же пути. Один может перекрывать другой; "
                                   "это не доказывает ошибку в игре.", refs,
                                   tuple(sorted(resources)[:40]), len(resources)))
    return report


def disable_diagnosed_mod(manager: ModManager, report: DiagnosticReport, ref: ModRef) -> None:
    """Disable the exact scanned group transactionally; never delete or overwrite."""
    manager._assert_game_closed()
    if manager.is_vanilla_active() or manager.game_path != report.game:
        raise ModError("Состояние игры изменилось. Повторите проверку.")
    addons = manager.addons_dir
    if addons is None or not addons.is_dir() or not ref.files or not ref.active:
        raise ModError("Папка или файлы изменились. Повторите проверку.")
    bases = {base.lower() for base in ref.bases}
    paths = [path for group in manager._scan_sets(addons)
             if manager._set_base(group).lower() in bases for path in group]
    try:
        if _signature(paths) != ref.files or any(path.is_symlink() for path in paths):
            raise ModError("Файлы изменились после проверки. Повторите проверку.")
    except OSError as exc:
        raise ModError("Файлы модов недоступны. Повторите проверку.") from exc
    manager._move_files([(path, path.with_name(path.name + DISABLED_SUFFIX))
                         for path in paths if _active(path)])
