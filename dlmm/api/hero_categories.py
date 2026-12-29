# -*- coding: utf-8 -*-
"""Резервные категории героев GameBanana и последняя успешная выгрузка.

Снимок получен 2026-12-29 UTC из публичного GameBanana API:
https://gamebanana.com/apiv11/ModCategory/33295/SubCategories?_idGameRow=20948&_sSort=a_to_z&_bShowEmpty=true
Это реальные ID *категорий GameBanana*, не игровые ID героев.
Счётчики модов в резервный список намеренно не записаны: они меняются.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from dlmm.api.gamebanana import CatalogCategory

SNAPSHOT_DATE = "29.12.2026"
_SNAPSHOT = (
    (33306, "Abrams"), (33307, "Bebop"), (33308, "Dynamo"),
    (33310, "Grey Talon"), (33311, "Haze"), (33312, "Infernus"),
    (33313, "Ivy"), (33314, "Kelvin"), (33315, "Lady Geist"),
    (33316, "Lash"), (33317, "McGinnis"), (33318, "Mirage"),
    (33319, "Mo & Krill"), (33320, "Paradox"), (33321, "Pocket"),
    (33322, "Seven"), (33323, "Shiv"), (33324, "Vindicta"),
    (33325, "Viscous"), (33326, "Warden"), (33327, "Wraith"),
    (33328, "Yamato"), (33330, "Vyper"), (36472, "Holliday"),
    (36529, "Sinclair"), (39672, "Paige"), (39980, "Victor"),
    (40060, "Doorman"), (41313, "Mina"), (41491, "Billy"),
    (41492, "Drifter"), (41649, "Calico"), (42671, "Silver"),
    (42672, "Celeste"), (42673, "Apollo"), (42674, "Graves"),
    (42675, "Rem"), (42676, "Venator"), (49629, "Rat King"),
    (49630, "Deadman Danny"), (49631, "Violet"), (49632, "Baba"),
    (49633, "Nurse Harrow"), (49634, "Solomon"),
)


def bundled_heroes() -> list[CatalogCategory]:
    return [CatalogCategory(cat_id, name) for cat_id, name in _SNAPSHOT]


def read_hero_cache(path: Path) -> tuple[list[CatalogCategory], str]:
    """При полном повреждении/отсутствии кэша используем проверенный снимок."""
    try:
        # Файл с коротким списком категорий ожидается небольшого размера.
        if path.stat().st_size > 128 * 1024:
            raise ValueError("Кэш слишком большой")
        data = json.loads(path.read_text(encoding="utf-8"))
        stamp = datetime.fromisoformat(data["saved_at"]).strftime("%d.%m.%Y")
        parsed: dict[int, CatalogCategory] = {}
        for raw in data["heroes"]:
            cat_id = raw["id"]
            name = raw["name"]
            if (not isinstance(cat_id, int) or isinstance(cat_id, bool)
                    or cat_id <= 0 or not isinstance(name, str) or not name.strip()):
                raise ValueError("Некорректная запись кэша")
            # Из кэша берём имена и ID, а не устаревшие счётчики модов.
            parsed[cat_id] = CatalogCategory(cat_id, name.strip())
        if parsed:
            return list(parsed.values()), f"сохранённый список от {stamp}"
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    return bundled_heroes(), f"резервный список от {SNAPSHOT_DATE}"


def save_hero_cache(path: Path, heroes: list[CatalogCategory]) -> None:
    if not heroes:
        return
    try:
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps({
            "saved_at": datetime.now(timezone.utc).isoformat(),
            "heroes": [{"id": hero.cat_id, "name": hero.name} for hero in heroes],
        }, ensure_ascii=False), encoding="utf-8")
        temporary.replace(path)
    except OSError:
        # Ошибка кэша не должна скрывать живой список.
        pass
