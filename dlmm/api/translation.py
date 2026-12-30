# -*- coding: utf-8 -*-
"""Anonymous English → Russian translation of brief *public* changelog notes.

MyMemory GET API (no account/key): https://mymemory.translated.net/doc/spec.php
Free anonymous usage: https://mymemory.translated.net/doc/usagelimits.php
Only call for short author changelog notes fetched from the public GameBanana API.
Never send long descriptions, private settings, account details, email, paths,
or personal user input.
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
import hashlib
import html
from pathlib import Path
import re
import sqlite3
import threading
import time
import unicodedata

import requests

from dlmm.config import app_data_dir

_ENDPOINT = "https://api.mymemory.translated.net/get"
MAX_QUERY_BYTES = 500
MAX_RUN_CHARS = 5000
MAX_NOTE_BYTES = 1500
MAX_TEXT_BYTES = 20_000
MAX_SEGMENTS = 30
MAX_RUN_SECONDS = 45
MAX_CACHE_ENTRIES = 1500
_MAX_RESULT_BYTES = 8192
_CACHE_VERSION = "mymemory-public-note-v1"
_LOCK = threading.Lock()
_QUOTA_COOLDOWN_SECONDS = 600
_quota_unavailable_until = 0.0
_RUSSIAN = re.compile(r"[А-Яа-яЁё]")
_ENGLISH = re.compile(r"[A-Za-z]")
_ENGLISH_WORD = re.compile(r"[A-Za-z]{2,}")
_LITERAL = re.compile(r"(https?://[^\s]+|`[^`\r\n]+`|\b[\w.-]+\.(?:vpk|zip|rar|7z)\b)", re.IGNORECASE)
_BULLET = re.compile(r"^\s*(?:[•*\-]|\d+[.)])\s+")
_WARNING = re.compile(r"mymemory\s+warning|query length limit|invalid language pair|no translation available", re.I)


class TranslationError(RuntimeError):
    """The complete translation could not be obtained; keep original text visible."""


class TranslationQuotaError(TranslationError):
    """Anonymous service quota exhausted or local single-run budget reached."""


class TranslationCancelled(TranslationError):
    """Caller stopped waiting for the translation; successful segments remain cached."""


@dataclass(frozen=True)
class _Segment:
    text: str
    translate: bool = False


def _already_russian(text: str) -> bool:
    russian = len(_RUSSIAN.findall(text))
    latin = len(_ENGLISH.findall(text))
    # Proper names and filenames usually remain Latin in Russian sentences.
    return russian > 0 and russian >= latin


def _split_line(text: str) -> list[_Segment]:
    """Split long source lines at sentence/word boundaries, never mid UTF-8 byte."""
    result = []
    while text:
        whitespace = re.match(r"^\s+", text)
        if whitespace:
            result.append(_Segment(whitespace.group()))
            text = text[whitespace.end():]
            continue
        if len(text.encode("utf-8")) <= MAX_QUERY_BYTES:
            cut = len(text)
        else:
            count = cut = 0
            for char in text:
                count += len(char.encode("utf-8"))
                if count > MAX_QUERY_BYTES:
                    break
                cut += 1
            prefix = text[:cut + int(cut < len(text))]
            sentences = [match.end()-1 for match in re.finditer(r"[.!?…][ \t]", prefix)
                         if cut // 2 <= match.end()-1 <= cut]
            spaces = [match.start() for match in re.finditer(r"[ \t]", prefix)
                      if 0 < match.start() <= cut]
            if sentences:
                cut = sentences[-1]
            elif spaces:
                cut = spaces[-1]
        part = text[:cut]
        text = text[cut:]
        content = part.rstrip()
        if content:
            if _already_russian(content) or not any(c.isalpha() for c in content):
                result.append(_Segment(content))
            elif not _ENGLISH.search(content):
                raise TranslationError("Пока поддерживается перевод описаний с английского на русский.")
            else:
                result.append(_Segment(content, True))
        if len(content) != len(part):
            result.append(_Segment(part[len(content):]))
    return result


def _partition(text: str) -> list[_Segment]:
    """Keep paragraphs, whitespace, bullets, URLs, code snippets and archive names."""
    parts = []
    for line in re.split(r"(\r\n|\n|\r)", text):
        if not line:
            continue
        if not line.strip() or _already_russian(line):
            parts.append(_Segment(line))
            continue
        bullet = _BULLET.match(line)
        if bullet:
            parts.append(_Segment(bullet.group()))
            line = line[bullet.end():]
        for idx, piece in enumerate(_LITERAL.split(line)):
            if piece:
                parts.extend([_Segment(piece)] if idx % 2 else _split_line(piece))
    return parts


def _key(text: str, source: str, target: str) -> str:
    return hashlib.sha256(f"{_CACHE_VERSION}\0{source}\0{target}\0{text}".encode("utf-8")).hexdigest()


class _Cache:
    """Small independent SQLite cache; failures must not break translation."""
    def __init__(self, path: Path | None):
        self.db = None
        try:
            path = Path(path) if path is not None else app_data_dir() / "cache" / "translations-v1.sqlite3"
            path.parent.mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(path, timeout=1)
            with self.db:
                self.db.execute("CREATE TABLE IF NOT EXISTS translations (key TEXT PRIMARY KEY, "
                                "translated TEXT NOT NULL, used_at INTEGER NOT NULL)")
        except (OSError, sqlite3.Error):
            self.close()

    def get(self, key: str) -> str | None:
        if self.db is not None:
            try:
                row = self.db.execute("SELECT translated FROM translations WHERE key=?", (key,)).fetchone()
                if row and isinstance(row[0], str) and 0 < len(row[0].encode("utf-8")) <= _MAX_RESULT_BYTES:
                    with self.db:
                        self.db.execute("UPDATE translations SET used_at=? WHERE key=?", (time.time_ns(), key))
                    return row[0]
            except (OSError, sqlite3.Error):
                self.close()
        return None

    def put(self, key: str, text: str):
        if self.db is not None:
            try:
                with self.db:
                    self.db.execute("INSERT OR REPLACE INTO translations VALUES (?, ?, ?)",
                                    (key, text, time.time_ns()))
                    self.db.execute("DELETE FROM translations WHERE key IN (SELECT key FROM translations "
                                    "ORDER BY used_at DESC LIMIT -1 OFFSET ?)", (MAX_CACHE_ENTRIES,))
            except (OSError, sqlite3.Error):
                self.close()

    def close(self):
        if self.db is not None:
            try:
                self.db.close()
            except sqlite3.Error:
                pass
            self.db = None


def _normalized(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", html.unescape(text)).casefold().split())


def _complete_result(source: str, translated: str) -> bool:
    if not translated.strip() or _WARNING.search(translated):
        return False
    if len(translated.encode("utf-8")) > _MAX_RESULT_BYTES:
        return False
    if _ENGLISH_WORD.search(source) and not _RUSSIAN.search(translated):
        # Short proper names may legitimately stay Latin, but don't label a
        # returned English sentence as its complete Russian translation.
        words = _ENGLISH_WORD.findall(source)
        if len(words) > 1 and not all(word[0].isupper() for word in words):
            return False
        if _normalized(source) != _normalized(translated):
            return False
    return True


def _fetch(segment: str, source: str, target: str) -> str:
    try:
        response = requests.get(_ENDPOINT, params={"q": segment, "langpair": source + "|" + target},
                                timeout=(8, 8), allow_redirects=False)
        if response.status_code == 429:
            raise TranslationQuotaError("Бесплатный лимит сервиса перевода исчерпан. Попробуйте позже.")
        # Some MyMemory errors (including quota) have HTTP 200; inspect JSON.
        data = response.json()
        if not isinstance(data, dict):
            raise TranslationError("Сервис перевода вернул непонятный ответ.")
        status = str(data.get("responseStatus", ""))
        details = data.get("responseDetails")
        payload = data.get("responseData")
        value = payload.get("translatedText") if isinstance(payload, dict) else None
        quota = data.get("quotaFinished") in (True, "true", "1") or status == "429"
        if quota or any("used all available free translations" in str(x).casefold() for x in (value, details)):
            raise TranslationQuotaError("Бесплатный лимит сервиса перевода исчерпан. Попробуйте завтра.")
        if response.status_code != 200 or status != "200" or data.get("mtLangSupported") is False:
            raise TranslationError("Сервис перевода временно недоступен. Попробуйте позже.")
        if not isinstance(value, str):
            raise TranslationError("Сервис не вернул перевод. Описание показано в оригинале.")
        translated = re.sub(r"[\r\n]+", " ", html.unescape(value)).strip()
        if not _complete_result(segment, translated):
            raise TranslationError("Не удалось получить полный русский перевод. Описание показано в оригинале.")
        # MyMemory may suggest *similar* phrases from its translation memory.
        # Reject the selected translation if all corresponding matches have a
        # different source: a plausible Russian sentence alone is insufficient.
        matches = data.get("matches")
        if isinstance(matches, list):
            selected = [m for m in matches if isinstance(m, dict)
                        and isinstance(m.get("translation"), str)
                        and isinstance(m.get("segment"), str)
                        and _normalized(m["translation"]) == _normalized(translated)]
            if selected and not any(_normalized(m["segment"]) == _normalized(segment) for m in selected):
                raise TranslationError("Сервис предложил перевод похожей фразы, а не оригинала. Попробуйте позже.")
        return translated
    except (ValueError, TypeError):
        raise TranslationError("Сервис перевода вернул некорректный ответ.") from None
    except requests.RequestException:
        # Never expose request URLs: they contain the source text.
        raise TranslationError("Нет связи с сервисом перевода. Проверьте интернет и повторите.") from None


def translate_public_texts(texts: Sequence[str], target: str = "ru", source: str = "en", *,
                           should_cancel: Callable[[], bool] | None = None,
                           cache_path: Path | None = None) -> list[str]:
    """Translate an entire batch or raise TranslationError (never return partial results).

    Runs synchronously; call from a worker thread. Call only for public,
    already-downloaded short changelog entries while translation is enabled.
    MyMemory anonymous free quota: 5,000 characters/day. No user registration,
    email, personal identifiers, or private app data is sent.
    Successful segments are cached even on a later failure, so retry resumes them.
    Cancellation and deadline checks happen between network requests.
    """
    global _quota_unavailable_until
    source, target = source.lower(), target.lower()
    if source == target:
        return list(texts)
    if (source, target) != ("en", "ru"):
        raise TranslationError("Пока поддерживается перевод с английского на русский.")
    originals = list(texts)
    lengths = [len(text.encode("utf-8")) for text in originals]
    if any(n > MAX_NOTE_BYTES for n in lengths) or sum(lengths) > MAX_TEXT_BYTES:
        raise TranslationError("Автоматический перевод доступен только для коротких примечаний.")
    jobs = [_partition(text) for text in originals]
    if not any(seg.translate for job in jobs for seg in job):
        return originals
    deadline = time.monotonic() + MAX_RUN_SECONDS

    def check():
        if should_cancel is not None and should_cancel():
            raise TranslationCancelled("Перевод отменён.")
        if time.monotonic() > deadline:
            raise TranslationError("Перевод занял слишком много времени. Повторите: готовые фрагменты сохранены.")

    while not _LOCK.acquire(timeout=0.1):
        check()
    cache = None
    try:
        check()
        cache = _Cache(cache_path)
        memo = {}
        result = []
        used_chars = requests_sent = 0
        for job in jobs:
            parts = []
            for seg in job:
                check()
                if not seg.translate:
                    parts.append(seg.text)
                    continue
                key = _key(seg.text, source, target)
                translated = memo.get(key) or cache.get(key)
                if translated is not None and not _complete_result(seg.text, translated):
                    translated = None
                if translated is None:
                    if used_chars + len(seg.text) > MAX_RUN_CHARS or requests_sent >= MAX_SEGMENTS:
                        raise TranslationQuotaError("Слишком длинное описание для одного бесплатного перевода. "
                                                    "Готовые фрагменты сохранены; повторите позже.")
                    if time.monotonic() < _quota_unavailable_until:
                        raise TranslationQuotaError("Бесплатный лимит сервиса перевода исчерпан. Попробуйте позже.")
                    used_chars += len(seg.text)
                    requests_sent += 1
                    try:
                        translated = _fetch(seg.text, source, target)
                    except TranslationQuotaError:
                        # Avoid hammering the service every time another card
                        # opens while this application's IP is quota limited.
                        _quota_unavailable_until = time.monotonic() + _QUOTA_COOLDOWN_SECONDS
                        raise
                    cache.put(key, translated)
                memo[key] = translated
                parts.append(translated)
            result.append("".join(parts))
        check()
        return result
    finally:
        if cache is not None:
            cache.close()
        _LOCK.release()


def translate_public_text(text: str, target: str = "ru", source: str = "en", *,
                          should_cancel: Callable[[], bool] | None = None,
                          cache_path: Path | None = None) -> str:
    return translate_public_texts([text], target, source, should_cancel=should_cancel,
                                  cache_path=cache_path)[0]
