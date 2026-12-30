# -*- coding: utf-8 -*-
"""Клиент GameBanana API v11 для раздела Deadlock (Game ID 20948).

Используемые маршруты (проверены 2026-11):

  GET {api}/Game/20948/Subfeed?_isValidateDate=true&_csvSubfeedTypes=mod&_nPer=15&_nPage=N
      Лента записей игры. На страницу отдаётся до 15 записей (Mod и WiP),
      всего Deadlock-модов ~13 тыс. (_aMetadata._nRecordCount).

  GET {api}/Mod/{mod_id}/ProfilePage
      Профиль мода: _aFiles[] (id, имя, размер, _sDownloadUrl вида
      https://gamebanana.com/dl/{file_id}, md5), описания, превью.

  GET https://gamebanana.com/dl/{file_id}
      Скачивание файла (302 на CDN, requests следует редиректу автоматически).

  Бонус: _aModManagerIntegrations._sDownloadUrl содержит ссылку протокола
  deadlock-mod-manager:https://gamebanana.com/mmdl/{file_id},Mod,{mod_id} —
  GameBanana знает о нашем менеджере и даёт кнопку «установить в один клик»
  (протокол регистрируется установщиком, см. scripts/installer.iss).

Файлы модов Deadlock на GameBanana — это, как правило, .zip-архивы с
внутренним .vpk (например, the_gifter_santa_drifter.zip -> pak16_dir.vpk),
поэтому распаковка выполняется в dlmm.core.mods, а здесь мы только скачиваем
архив и проверяем его контрольную сумму.
"""
from __future__ import annotations

import hashlib
import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path

import requests

from dlmm import __version__
from dlmm.config import GAMEBANANA_GAME_ID
from dlmm.api.hero_details import hero_for_category

# Поддерживаем все варианты, которые встречаются на практике:
#   deadlock-mod-manager:https://gamebanana.com/mmdl/1914510,Mod,711092
#   deadlock-mod-manager://https://gamebanana.com/mmdl/...
#   https://gamebanana.com/mmdl/1914510,Mod,711092
#   gamebanana.com/mmdl/1914510
_MMDL_RE = re.compile(
    r"(?:deadlock-mod-manager:(?://)?)?"
    r"(?:https?://)?"
    r"(?:www\.)?gamebanana\.com/mmdl/(\d+)"
    r"(?:,[^,]*,\s*(\d+))?",
    re.IGNORECASE,
)
# Модель в ссылке установки: mmdl/<file_id>,Mod,<mod_id> или ...,Sound,...
_MMDL_MODEL_RE = re.compile(
    r"gamebanana\.com/mmdl/\d+\s*,\s*([A-Za-z]+)", re.IGNORECASE
)

_WINDOWS_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


class GameBananaError(RuntimeError):
    """Ошибка API GameBanana (сеть, HTTP, формат ответа, контрольная сумма)."""


class DownloadCancelled(RuntimeError):
    """Загрузка отменена пользователем."""


@dataclass(frozen=True)
class CatalogCategory:
    """Категория/подкатегория каталога GameBanana (id, имя, число модов)."""

    cat_id: int
    name: str
    count: int = 0


@dataclass
class ModRecord:
    """Запись каталога (карточка мода)."""

    mod_id: int
    name: str
    model: str = "Mod"          # Mod / Wip / ...
    author: str = ""
    category: str = ""          # Skins, HUD, Gameplay ...
    subcategory: str = ""       # герой
    version: str = ""
    likes: int = 0
    views: int = 0
    comments: int = 0
    date_added: int = 0
    date_modified: int = 0
    profile_url: str = ""
    preview_url: str = ""
    tags: tuple[str, ...] = field(default_factory=tuple)
    obsolete: bool | None = None


@dataclass
class ModFile:
    """Файл мода из профиля."""

    file_id: int
    name: str
    size: int
    download_url: str
    downloads: int = 0
    md5: str = ""
    date_added: int = 0
    analysis_state: str = ""
    analysis_result: str = ""
    av_state: str = ""
    av_result: str = ""
    description: str = ""

    def check_label(self) -> str:
        """Состояние проверки самого файла, не совместимость с игрой."""
        analysis = self.analysis_state.casefold()
        av = self.av_state.casefold()
        if analysis == "done" and self.analysis_result.casefold() == "ok" and av == "done" and self.av_result.casefold() == "clean":
            return "GameBanana: анализ и антивирус — OK"
        if (analysis == "done" and self.analysis_result.casefold() not in ("", "ok", "unknown")
                or av == "done" and self.av_result.casefold() not in ("", "clean", "unknown")):
            return f"GameBanana: есть замечания к файлу ({self.analysis_result or '—'} / {self.av_result or '—'})"
        if analysis == "pending" or av == "pending":
            return "GameBanana: проверка файла ожидается"
        return "GameBanana: результат проверки неизвестен"


def safe_filename(name: str, fallback: str = "mod.vpk") -> str:
    """Имя файла без путей и символов, запрещённых в Windows.

    GameBanana иногда отдаёт имена с пробелами/юникодом; путь всё равно
    должен остаться внутри каталога загрузок и корректно открываться.
    """
    text = str(name or "").replace("\\", "/").rsplit("/", 1)[-1]
    text = _WINDOWS_BAD_CHARS.sub("_", text).strip(" .")
    if not text or text in {".", ".."}:
        text = fallback
    # Запас для MAX_PATH: каталог загрузок и так не короткий.
    if len(text) > 160:
        stem, suffix = os.path.splitext(text)
        text = stem[: 160 - len(suffix)] + suffix
    return text


def first_image_url(media: dict | None, prefer: str = "530") -> str:
    """Собирает URL превью из _aPreviewMedia._aImages[0]."""
    if not isinstance(media, dict):
        return ""
    images = media.get("_aImages") or []
    if not images or not isinstance(images[0], dict):
        return ""
    image = images[0]
    base = str(image.get("_sBaseUrl") or "").rstrip("/")
    for key in (f"_sFile{prefer}", "_sFile220", "_sFile100", "_sFile"):
        file_name = image.get(key)
        if base and file_name:
            return f"{base}/{file_name}"
    return ""


def canonical_profile_url(record: ModRecord) -> str:
    """Use the submission identity, not an arbitrary URL returned by an API."""
    section = {"mod": "mods", "sound": "sounds", "wip": "wips"}.get(record.model.casefold())
    if not section or not isinstance(record.mod_id, int) or record.mod_id <= 0:
        return ""
    return f"https://gamebanana.com/{section}/{record.mod_id}"


def is_preview_image_url(url: str) -> bool:
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(url)
        return (parts.scheme == "https"
                and parts.netloc.lower() in {"images.gamebanana.com", "files.gamebanana.com"}
                and parts.path.lower().endswith((".jpg", ".jpeg", ".png", ".webp", ".gif")))
    except ValueError:
        return False


def preview_image_urls(media: dict | None) -> list[str]:
    """Collect actual submission screenshots, excluding arbitrary external URLs."""
    if not isinstance(media, dict):
        return []
    result = []
    for image in media.get("_aImages") or []:
        if not isinstance(image, dict):
            continue
        base = str(image.get("_sBaseUrl") or "").rstrip("/")
        # On the product page use the original file, never the 530px catalog thumbnail.
        file_name = image.get("_sFile") or image.get("_sFile800") or image.get("_sFile530")
        url = f"{base}/{file_name}" if base and file_name else ""
        if is_preview_image_url(url) and url not in result:
            result.append(url)
    return result


def preview_thumbnail_urls(media: dict | None) -> dict[str, str]:
    """Map original screenshots to inexpensive thumbnail files where provided."""
    if not isinstance(media, dict):
        return {}
    result = {}
    for image in media.get("_aImages") or []:
        if not isinstance(image, dict):
            continue
        urls = preview_image_urls({"_aImages": [image]})
        if not urls:
            continue
        base = str(image.get("_sBaseUrl") or "").rstrip("/")
        thumb = image.get("_sFile220") or image.get("_sFile100") or image.get("_sFile530")
        url = f"{base}/{thumb}" if base and thumb else ""
        if is_preview_image_url(url) and url != urls[0]:
            result[urls[0]] = url
    return result


def parse_mmdl_url(text: str) -> tuple[int, int | None] | None:
    """Разбирает ссылку протокола. Возвращает (file_id, mod_id | None)."""
    match = _MMDL_RE.search(text or "")
    if not match:
        return None
    file_id = int(match.group(1))
    mod_id = int(match.group(2)) if match.group(2) else None
    return file_id, mod_id


def parse_mmdl_model(text: str) -> str:
    """Модель из ссылки установки (Mod, Sound…); по умолчанию Mod.

    Нужна, чтобы ссылка «в 1 клик» со страницы звука открывала профиль
    Sound, а не Mod с тем же числовым id.
    """
    match = _MMDL_MODEL_RE.search(text or "")
    return match.group(1).title() if match else "Mod"


def record_to_dict(record: ModRecord) -> dict:
    """Снимок карточки для «Избранного» (JSON-совместимый словарь)."""
    return {
        "mod_id": int(record.mod_id),
        "name": record.name,
        "model": record.model,
        "author": record.author,
        "category": record.category,
        "subcategory": record.subcategory,
        "version": record.version,
        "likes": int(record.likes),
        "views": int(record.views),
        "comments": int(record.comments),
        "date_added": int(record.date_added),
        "date_modified": int(record.date_modified),
        "profile_url": record.profile_url,
        "preview_url": record.preview_url,
        "tags": list(record.tags),
        "obsolete": record.obsolete,
    }


def record_from_dict(data: dict) -> ModRecord | None:
    """Восстанавливает карточку из снимка; None — если запись битая."""
    if not isinstance(data, dict):
        return None
    try:
        mod_id = int(data.get("mod_id"))
    except (TypeError, ValueError):
        return None

    def as_int(key: str) -> int:
        try:
            return int(data.get(key) or 0)
        except (TypeError, ValueError):
            return 0

    def as_str(key: str) -> str:
        value = data.get(key)
        return value if isinstance(value, str) else ""

    tags = data.get("tags")
    if not isinstance(tags, (list, tuple)):
        tags = []

    return ModRecord(
        mod_id=mod_id,
        name=as_str("name"),
        model=as_str("model") or "Mod",
        author=as_str("author"),
        category=as_str("category"),
        subcategory=as_str("subcategory"),
        version=as_str("version"),
        likes=as_int("likes"),
        views=as_int("views"),
        comments=as_int("comments"),
        date_added=as_int("date_added"),
        date_modified=as_int("date_modified"),
        profile_url=as_str("profile_url"),
        preview_url=as_str("preview_url"),
        tags=tuple(str(tag) for tag in tags),
        obsolete=data.get("obsolete") if isinstance(data.get("obsolete"), bool) else None,
    )


def _safe_int(value):
    try:
        return max(0, int(value or 0))
    except (ValueError, TypeError):
        return 0


# Exact, narrowly scoped phrases, not inference from unrelated author prose.
_CHANGE_TEXT_RU = {
    "fixed missing sounds": "Исправлено отсутствие звуков",
    "fixed camera issues": "Исправлены проблемы с камерой",
    "fixed camera issue": "Исправлена проблема с камерой",
    "fixed camera": "Исправлена камера",
    "fixed sounds": "Исправлены звуки",
    "added a louder version": "Добавлен более громкий вариант",
    "fixed bug": "Исправлена ошибка",
    "fixed bugs": "Исправлены ошибки",
    "updated textures": "Обновлены текстуры",
    "improved textures": "Улучшены текстуры",
    "updated icons": "Обновлены иконки",
    "added icons": "Добавлены иконки",
    "minor fixes": "Незначительные исправления",
    "fixed animations": "Исправлены анимации",
    "fixed particles": "Исправлены эффекты частиц",
    "fixed crashes": "Исправлены вылеты",
    "fixed a crash": "Исправлен вылет",
    "fixed low healthbar bug": "Исправлена ошибка полоски здоровья",
    "fixed old gameinfo file": "Исправлен старый файл gameinfo",
    "added new white color scheme": "Добавлена новая белая цветовая схема",
    "added new hero ingame icons": "Добавлены новые игровые иконки героя",
}
_UPDATE_TITLE_RU = {"sounds/camera fix": "Исправление звуков и камеры", "louder version now out": "Добавлен более громкий вариант", "new icons and colors": "Новые иконки и цвета", "a imation fix": "Исправление анимации", "aimation fix": "Исправление анимации", "animation fix": "Исправление анимации"}
_CHANGE_KIND_RU = {"bugfix": "Исправление", "addition": "Добавление", "improvement": "Улучшение", "adjustment": "Настройка", "tweak": "Настройка", "overhaul": "Переработка", "removal": "Удаление", "optimization": "Оптимизация", "refactor": "Переработка", "feature": "Новая функция"}


def _license_display(raw):
    value = str(raw or "")
    if not value:
        return "Лицензия не указана автором"
    match = re.search(r"creativecommons\.org/licenses/(by(?:-nc)?(?:-sa|-nd)?)/(\d\.\d)", value, re.I)
    if not match:
        return "Условия автора на GameBanana"
    code, version = match.groups()
    terms = ["с указанием авторства"]
    if "-nc" in code:
        terms.append("некоммерческое использование")
    if "-nd" in code:
        terms.append("без распространения переработок")
    if "-sa" in code:
        terms.append("на тех же условиях")
    return "CC " + code.upper() + " " + version + " · " + ", ".join(terms)


def _parse_update(raw):
    changes = []
    for row in raw.get("_aChangeLog") or []:
        if not isinstance(row, dict) or not isinstance(row.get("text"), str) or not row["text"].strip():
            continue
        original = row["text"].strip()
        norm = original.casefold().rstrip(".!")
        kind = str(row.get("cat") or "").casefold()
        changes.append({"kind": _CHANGE_KIND_RU.get(kind, "Изменение"),
                        "text": _CHANGE_TEXT_RU.get(norm, original), "original": original,
                        "needs_ru": norm not in _CHANGE_TEXT_RU and not bool(re.search(r"[А-Яа-яЁё]", original))})
    title = str(raw.get("_sName") or "Обновление")
    return {"id": _safe_int(raw.get("_idRow")), "title": _UPDATE_TITLE_RU.get(title.casefold(), title),
            "title_original": title, "needs_ru": title.casefold() not in _UPDATE_TITLE_RU and not bool(re.search(r"[А-Яа-яЁё]", title)),
            "date": _safe_int(raw.get("_tsDateAdded")), "version": str(raw.get("_sVersion") or ""),
            "changes": changes, "file_ids": [_safe_int(x) for x in raw.get("_aFileRowIds") or [] if _safe_int(x)]}


class GameBananaClient:
    """HTTP-клиент GameBanana.

    requests.Session не гарантирует потокобезопасность, а каталог, профиль и
    загрузка работают в разных QThread, поэтому сессия создаётся отдельно для
    каждого потока (threading.local).
    """

    def __init__(
        self,
        base_url: str = "https://gamebanana.com/apiv11",
        mirror: str = "",
        game_id: int = GAMEBANANA_GAME_ID,
        timeout: float = 15.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.mirror = mirror.strip().rstrip("/")
        self.game_id = game_id
        self._timeout = timeout
        self._local = threading.local()
        self._headers = {
            "User-Agent": (
                f"DeadlockModManager/{__version__} "
                "(+https://github.com/1YAZVA/Deadlock-Mod-Manager)"
            ),
            "Accept": "application/json",
        }

    @property
    def _session(self) -> requests.Session:
        session = getattr(self._local, "session", None)
        if session is None:
            session = requests.Session()
            session.headers.update(self._headers)
            self._local.session = session
        return session

    # ------------------------------------------------------------ транспорт
    def _get_data(self, path: str, params: dict | None = None):
        """GET-запрос к API; возвращает разобранный JSON (dict или list)."""
        url = f"{self.base_url}{path}"
        try:
            resp = self._session.get(url, params=params, timeout=self._timeout)
        except requests.RequestException as exc:
            raise GameBananaError(f"Сеть недоступна: {exc}") from exc
        if resp.status_code >= 400:
            raise GameBananaError(f"HTTP {resp.status_code}: {path}")
        try:
            data = resp.json()
        except ValueError as exc:
            raise GameBananaError("Некорректный JSON в ответе GameBanana") from exc
        if isinstance(data, dict) and data.get("_sErrorCode"):
            message = data.get("_sErrorMessage") or data["_sErrorCode"]
            raise GameBananaError(f"GameBanana: {message}")
        return data

    def _get_json(self, path: str, params: dict | None = None) -> dict:
        data = self._get_data(path, params)
        if not isinstance(data, dict):
            raise GameBananaError("Неожиданный формат ответа GameBanana")
        return data

    def _get_page(
        self, path: str, params: dict, expected_model: str = "mod"
    ) -> tuple[list[ModRecord], int]:
        """Страница каталога -> (записи нужной модели, всего записей).

        Моды и звуки живут в разных разделах GameBanana (Mod/Index и
        Sound/Index), поэтому фильтр по модели обязателен: иначе в «Аудио»
        попали бы обычные моды, а в каталог — звуки.
        """
        data = self._get_json(path, params)
        meta = data.get("_aMetadata") or {}
        total = int(meta.get("_nRecordCount") or 0)
        records: list[ModRecord] = []
        for raw in data.get("_aRecords") or []:
            if not isinstance(raw, dict):
                continue
            record = self._parse_record(raw)
            # WiP, Tool и прочее в каталог модов не попадают.
            if record and record.model.casefold() == expected_model.casefold():
                records.append(record)
        return records, total

    # -------------------------------------------------------------- каталог
    def get_feed_page(self, page: int = 1, per_page: int = 15) -> tuple[list[ModRecord], int]:
        """Страница ленты модов игры -> (записи Mod, всего записей)."""
        return self._get_page(
            f"/Game/{self.game_id}/Subfeed",
            {
                "_isValidateDate": "true",
                "_csvSubfeedTypes": "mod",
                "_nPer": max(1, min(int(per_page), 15)),
                "_nPage": max(1, int(page)),
            },
        )

    def list_mods(
        self,
        page: int = 1,
        per_page: int = 24,
        sort: str = "Generic_MostLiked",
        category_id: int | None = None,
    ) -> tuple[list[ModRecord], int]:
        """Каталог с серверными фильтрами: сортировка, категория/герой.

        В отличие от ленты Subfeed, Mod/Index отдаёт только моды и умеет
        сортировать по лайкам/дате/обновлению. Категория героя (например,
        Seven) — это тоже строка категории, поэтому передаётся тем же фильтром.
        """
        params: dict = {
            "_nPerpage": max(1, min(int(per_page), 48)),
            "_nPage": max(1, int(page)),
            "_aFilters[Generic_Game]": self.game_id,
            "_sSort": (sort or "Generic_MostLiked"),
        }
        if category_id:
            params["_aFilters[Generic_Category]"] = int(category_id)
        return self._get_page("/Mod/Index", params)

    def list_sounds(
        self,
        page: int = 1,
        per_page: int = 24,
        sort: str = "Generic_Newest",
    ) -> tuple[list[ModRecord], int]:
        """Каталог звуков Deadlock (отдельный раздел GameBanana).

        Звуки — это не моды: у них другой раздел (Sound/Index), поэтому
        они показываются только на вкладке «Аудио» и не смешиваются с
        каталогом модов.
        """
        params: dict = {
            "_nPerpage": max(1, min(int(per_page), 48)),
            "_nPage": max(1, int(page)),
            "_aFilters[Generic_Game]": self.game_id,
            "_sSort": (sort or "Generic_Newest"),
        }
        return self._get_page("/Sound/Index", params, expected_model="sound")

    def get_categories(self) -> list[CatalogCategory]:
        """Корневые категории Deadlock с количеством модов."""
        data = self._get_json(f"/Game/{self.game_id}/ProfilePage")
        result: list[CatalogCategory] = []
        for raw in data.get("_aModRootCategories") or []:
            if not isinstance(raw, dict):
                continue
            try:
                cat_id = int(raw.get("_idRow"))
            except (TypeError, ValueError):
                continue
            result.append(
                CatalogCategory(
                    cat_id=cat_id,
                    name=str(raw.get("_sName") or ""),
                    count=int(raw.get("_nItemCount") or 0),
                )
            )
        return result

    def get_subcategories(self, category_id: int) -> list[CatalogCategory]:
        """Подкатегории (для «Скинов» — герои) с количеством модов."""
        data = self._get_data(
            f"/ModCategory/{int(category_id)}/SubCategories",
            {"_idGameRow": self.game_id, "_sSort": "a_to_z", "_bShowEmpty": "true"},
        )
        if not isinstance(data, list):
            raise GameBananaError("Неожиданный формат подкатегорий GameBanana")
        result: list[CatalogCategory] = []
        for raw in data:
            if not isinstance(raw, dict):
                continue
            name = str(raw.get("_sName") or "").strip()
            url = str(raw.get("_sUrl") or "").split("?", 1)[0].split("#", 1)[0].rstrip("/")
            try:
                # Поле _idRow, если API его отдаёт, надёжнее URL.
                cat_id = int(raw.get("_idRow") or url.rsplit("/", 1)[-1])
            except (TypeError, ValueError):
                continue
            if not name or cat_id <= 0:
                continue
            try:
                count = max(0, int(raw.get("_nItemCount") or 0))
            except (TypeError, ValueError):
                count = 0  # отсутствие счётчика не прячет героя
            result.append(CatalogCategory(cat_id=cat_id, name=name, count=count))
        if not result:
            raise GameBananaError("GameBanana вернул пустой список подкатегорий")
        return list({category.cat_id: category for category in result}.values())

    def search_mods(
        self, query: str, page: int = 1, per_page: int = 15
    ) -> tuple[list[ModRecord], int]:
        """Поиск по всему каталогу Deadlock (Util/Search/Results)."""
        query = (query or "").strip()
        if not query:
            return [], 0
        return self._get_page(
            "/Util/Search/Results",
            {
                "_sSearchString": query,
                "_sModelName": "Mod",
                "_idGameRow": self.game_id,
                "_nPerpage": max(1, min(int(per_page), 15)),
                "_nPage": max(1, int(page)),
            },
        )

    def search_sounds(
        self, query: str, page: int = 1, per_page: int = 15
    ) -> tuple[list[ModRecord], int]:
        """Поиск только по разделу звуков (вкладка «Аудио»)."""
        query = (query or "").strip()
        if not query:
            return [], 0
        return self._get_page(
            "/Util/Search/Results",
            {
                "_sSearchString": query,
                "_sModelName": "Sound",
                "_idGameRow": self.game_id,
                "_nPerpage": max(1, min(int(per_page), 15)),
                "_nPage": max(1, int(page)),
            },
            expected_model="sound",
        )

    def _parse_record(self, raw: dict) -> ModRecord | None:
        try:
            mod_id = int(raw.get("_idRow"))
        except (TypeError, ValueError):
            return None
        submitter = raw.get("_aSubmitter") or {}
        root_category = raw.get("_aRootCategory") or {}
        sub_category = raw.get("_aSubCategory") or {}
        model = str(raw.get("_sModelName") or "Mod")
        category = str(root_category.get("_sName") or "")
        subcategory = str(sub_category.get("_sName") or "")
        if model.casefold() == "sound":
            # У звуков root-категория — это тип звука (Abilities, VOs,
            # Killsounds…). На карточке показываем «Аудио», а тип — ниже.
            subcategory = category
            category = "Аудио"
        return ModRecord(
            mod_id=mod_id,
            name=str(raw.get("_sName") or f"Mod {mod_id}"),
            model=model,
            author=str(submitter.get("_sName") or ""),
            category=category,
            subcategory=subcategory,
            version=str(raw.get("_sVersion") or ""),
            likes=int(raw.get("_nLikeCount") or 0),
            views=int(raw.get("_nViewCount") or 0),
            comments=int(raw.get("_nPostCount") or 0),
            date_added=int(raw.get("_tsDateAdded") or 0),
            date_modified=int(raw.get("_tsDateModified") or raw.get("_tsDateUpdated") or 0),
            profile_url=str(raw.get("_sProfileUrl") or ""),
            preview_url=first_image_url(raw.get("_aPreviewMedia")),
            tags=tuple(str(t) for t in (raw.get("_aTags") or ())),
            obsolete=raw.get("_bIsObsolete") if isinstance(raw.get("_bIsObsolete"), bool) else None,
        )

    # -------------------------------------------------------------- профиль
    def get_mod_profile(self, mod_id: int) -> dict:
        """Профиль мода: имя, автор, описание, список файлов."""
        data = self._get_json(f"/Mod/{mod_id}/ProfilePage")
        return self._parse_profile(data, mod_id)

    def get_sound_profile(self, sound_id: int) -> dict:
        """Профиль звука: формат ответа совпадает с профилем мода."""
        data = self._get_json(f"/Sound/{sound_id}/ProfilePage")
        return self._parse_profile(data, sound_id)

    def get_details_profile(self, model: str, mod_id: int) -> dict:
        """Extra update metadata only for the open detail page, not installs."""
        kind = "Sound" if model.casefold() == "sound" else "Mod"
        profile = (self.get_sound_profile(mod_id) if kind == "Sound" else self.get_mod_profile(mod_id))
        profile["updates"] = []
        if kind == "Sound":
            profile["sound_status"] = "Звуковой мод"
        if not profile.get("updates_count"):
            return profile
        try:
            update_data = self._get_json(f"/{kind}/{mod_id}/Updates", {"_nPerpage": 3, "_nPage": 1})
            records = update_data.get("_aRecords")
            if not isinstance(records, list):
                raise GameBananaError("Некорректный список обновлений")
            profile["updates"] = [_parse_update(update) for update in records if isinstance(update, dict)
                and not (update.get("_bIsPrivate") or update.get("_bIsTrashed") or update.get("_bIsWithheld"))]
            sound_words = re.compile(r"\b(?:sounds?|audio|voice(?:lines?)?|sfx|voice lines?)\b", re.I)
            if kind != "Sound" and any(sound_words.search(c.get("original", c.get("text", ""))) for u in profile["updates"] for c in u["changes"]):
                profile["sound_status"] = "Изменения звуков указаны в журнале"
        except (GameBananaError, TypeError, ValueError):
            # Profile, files and gallery remain usable when the history fails.
            profile["updates_error"] = True
        return profile

    def _parse_profile(self, data: dict, mod_id: int) -> dict:
        """Разбирает общий для Mod/Sound ответ ProfilePage."""
        files: list[ModFile] = []
        for raw in data.get("_aFiles") or []:
            if not isinstance(raw, dict) or raw.get("_bIsArchived"):
                continue
            try:
                file_id = int(raw.get("_idRow"))
            except (TypeError, ValueError):
                continue
            name = safe_filename(
                raw.get("_sFile") or f"file_{file_id}.vpk",
                fallback=f"file_{file_id}.vpk",
            )
            url = str(raw.get("_sDownloadUrl") or "").strip()
            if url.startswith("/"):
                url = f"https://gamebanana.com{url}"
            if not url:
                url = f"https://gamebanana.com/dl/{file_id}"
            files.append(
                ModFile(
                    file_id=file_id,
                    name=name,
                    size=int(raw.get("_nFilesize") or 0),
                    download_url=url,
                    downloads=int(raw.get("_nDownloadCount") or 0),
                    md5=str(raw.get("_sMd5Checksum") or ""),
                    date_added=int(raw.get("_tsDateAdded") or 0),
                    analysis_state=str(raw.get("_sAnalysisState") or ""),
                    analysis_result=str(raw.get("_sAnalysisResult") or ""),
                    av_state=str(raw.get("_sAvState") or ""),
                    av_result=str(raw.get("_sAvResult") or ""),
                    description=str(raw.get("_sDescription") or ""),
                )
            )
        description = str(
            data.get("_sText")
            or data.get("_aDescription")
            or data.get("_sDescription")
            or ""
        )
        category_raw = data.get("_aCategory") or {}
        hero_name, hero_icon = hero_for_category(category_raw.get("_idRow") if isinstance(category_raw, dict) else None)
        return {
            "mod_id": mod_id,
            "hero_name": hero_name, "hero_icon": hero_icon,
            "sound_status": "Не указано",
            "updates_count": _safe_int(data.get("_nUpdatesCount")),
            "model": str(data.get("_sModelName") or ""),
            "name": str(data.get("_sName") or ""),
            "author": str((data.get("_aSubmitter") or {}).get("_sName") or ""),
            "description": description,
            "license": str(data.get("_sLicense") or ""),
            "license_display": _license_display(data.get("_sLicense")),
            "downloads": int(data.get("_nDownloadCount") or 0),
            "category": " / ".join(dict.fromkeys(str(c.get("_sName")) for c in
                (data.get("_aSuperCategory"), data.get("_aCategory"))
                if isinstance(c, dict) and c.get("_sName"))),
            "tags": tuple(str(t) for t in (data.get("_aTags") or ()) if isinstance(t, str)),
            "credits": tuple(str(a.get("_sName")) for group in (data.get("_aCredits") or ())
                if isinstance(group, dict) for a in (group.get("_aAuthors") or ())
                if isinstance(a, dict) and a.get("_sName")),
            "likes": int(data.get("_nLikeCount") or 0),
            "views": int(data.get("_nViewCount") or 0),
            "date_added": int(data.get("_tsDateAdded") or 0),
            "date_modified": int(data.get("_tsDateModified") or 0),
            "version": str(data.get("_sVersion") or ""),
            "obsolete": data.get("_bIsObsolete") if isinstance(data.get("_bIsObsolete"), bool) else None,
            "profile_url": str(data.get("_sProfileUrl") or ""),
            "preview_url": first_image_url(data.get("_aPreviewMedia")),
            "preview_urls": preview_image_urls(data.get("_aPreviewMedia")),
            "preview_thumbnails": preview_thumbnail_urls(data.get("_aPreviewMedia")),
            "files": files,
        }

    # ------------------------------------------------------------ загрузка
    def download_file(
        self,
        url: str,
        dest: Path,
        progress_cb=None,      # progress_cb(done_bytes, total_bytes)
        cancel_cb=None,        # cancel_cb() -> bool  (True = отмена)
        expected_md5: str = "",
    ) -> Path:
        """Стримит файл мода в dest (через .part, с прогрессом и отменой)."""
        if self.mirror:
            url = url.replace("https://gamebanana.com", self.mirror, 1)
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".part")
        digest = hashlib.md5()
        done = 0
        total = 0

        try:
            with self._session.get(
                url,
                stream=True,
                timeout=(10, 60),
                allow_redirects=True,
                # Отключаем gzip, иначе Content-Length не совпадает с числом
                # распакованных байт и прогресс/проверка размера врут.
                headers={"Accept-Encoding": "identity"},
            ) as resp:
                resp.raise_for_status()
                total = int(resp.headers.get("Content-Length") or 0)
                with open(tmp, "wb") as fh:
                    for chunk in resp.iter_content(chunk_size=256 * 1024):
                        if cancel_cb is not None and cancel_cb():
                            raise DownloadCancelled("Загрузка отменена")
                        if not chunk:
                            continue
                        fh.write(chunk)
                        digest.update(chunk)
                        done += len(chunk)
                        if progress_cb is not None:
                            progress_cb(done, total)

            if total > 0 and done != total:
                raise GameBananaError(
                    f"Файл скачан не полностью ({done} из {total} байт)"
                )
            if expected_md5 and digest.hexdigest().lower() != expected_md5.lower():
                raise GameBananaError(
                    "Контрольная сумма файла не совпала — попробуйте ещё раз"
                )
            # os.replace перезаписывает существующий файл и на Windows
            # (Path.rename в этом случае бросает FileExistsError).
            os.replace(tmp, dest)
            return dest
        except DownloadCancelled:
            raise
        except requests.RequestException as exc:
            raise GameBananaError(f"Ошибка скачивания: {exc}") from exc
        except OSError as exc:
            raise GameBananaError(f"Не удалось сохранить файл: {exc}") from exc
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass

    # -------------------------------------------------- протокол «в 1 клик»
    def file_url_by_id(self, file_id: int) -> str:
        return f"https://gamebanana.com/dl/{file_id}"
