# -*- coding: utf-8 -*-
"""Переиспользуемые фоновые воркеры (QThread) — UI не блокируется сетью/файлами."""
from __future__ import annotations

from pathlib import Path
import time

from PyQt6.QtCore import QThread, pyqtSignal

from dlmm.core import steam
from dlmm.core.updater import download_update


class ApiWorker(QThread):
    """Выполняет произвольную функцию в фоне: ok(результат) / err(текст)."""

    ok = pyqtSignal(object)
    err = pyqtSignal(str)

    def __init__(self, fn, *args, parent=None) -> None:
        super().__init__(parent)
        self._fn = fn
        self._args = args

    def run(self) -> None:
        try:
            self.ok.emit(self._fn(*self._args))
        except Exception as exc:  # noqa: BLE001 — выводим любой текст ошибки в UI
            self.err.emit(str(exc))


class CatalogLoader(QThread):
    """Загружает страницу каталога GameBanana с серверными фильтрами.

    Mod/Index (в отличие от ленты Subfeed) отдаёт только моды, поддерживает
    сортировку и фильтр по категории/герою.
    """

    got = pyqtSignal(list, int, int)  # records, следующая_страница, всего
    err = pyqtSignal(str)

    def __init__(
        self,
        client,
        page: int,
        per_page: int = 24,
        sort: str = "Generic_MostLiked",
        category_id: int | None = None,
        kind: str = "mod",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._client = client
        self._page = page
        self._per_page = per_page
        self._sort = sort
        self._category_id = category_id
        self._kind = kind

    def run(self) -> None:
        try:
            if self._kind == "sound":
                records, total = self._client.list_sounds(
                    self._page, self._per_page, sort=self._sort
                )
            else:
                records, total = self._client.list_mods(
                    self._page,
                    self._per_page,
                    sort=self._sort,
                    category_id=self._category_id,
                )
        except Exception as exc:  # noqa: BLE001
            self.err.emit(str(exc))
            return
        if not self.isInterruptionRequested():
            self.got.emit(records, self._page + 1, total)


class SearchLoader(QThread):
    """Поиск по всему каталогу GameBanana (одна страница результатов)."""

    got = pyqtSignal(list, int)  # records, всего
    err = pyqtSignal(str)

    def __init__(
        self,
        client,
        query: str,
        page: int,
        per_page: int = 15,
        kind: str = "mod",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._client = client
        self._query = query
        self._page = page
        self._per_page = per_page
        self._kind = kind

    def run(self) -> None:
        try:
            if self._kind == "sound":
                records, total = self._client.search_sounds(
                    self._query, self._page, self._per_page
                )
            else:
                records, total = self._client.search_mods(
                    self._query, self._page, self._per_page
                )
        except Exception as exc:  # noqa: BLE001
            self.err.emit(str(exc))
            return
        if not self.isInterruptionRequested():
            self.got.emit(records, total)


class DownloadWorker(QThread):
    """Скачивает файл мода с прогрессом, проверкой MD5 и поддержкой отмены."""

    progress = pyqtSignal(object, object)  # Python int: файлы могут быть больше 2 ГБ
    done = pyqtSignal(object)        # Path
    err = pyqtSignal(str)

    def __init__(
        self,
        client,
        url: str,
        dest: Path,
        expected_md5: str = "",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._client = client
        self._url = url
        self._dest = Path(dest)
        self._expected_md5 = expected_md5
        self._cancelled = False

    @property
    def was_cancelled(self) -> bool:
        return self._cancelled

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        last_emit = 0.0
        latest = (0, 0)
        def report(done, total):
            nonlocal last_emit, latest
            latest = (done, total)
            now = time.monotonic()
            if now - last_emit >= 0.1 or (total and done == total):
                last_emit = now
                self.progress.emit(done, total)
        try:
            path = self._client.download_file(
                self._url,
                self._dest,
                progress_cb=report,
                cancel_cb=lambda: self._cancelled,
                expected_md5=self._expected_md5,
            )
            if self._cancelled:
                return
            self.progress.emit(*latest)
            self.done.emit(path)
        except Exception as exc:  # noqa: BLE001
            self.err.emit(str(exc))


class UpdateDownloadWorker(QThread):
    """Скачивает установщик обновления с GitHub Releases."""

    progress = pyqtSignal(object, object)  # Python int: файлы могут быть больше 2 ГБ
    done = pyqtSignal(object)        # Path
    err = pyqtSignal(str)

    def __init__(self, info, dest: Path, parent=None) -> None:
        super().__init__(parent)
        self._info = info
        self._dest = Path(dest)
        self._cancelled = False

    @property
    def was_cancelled(self) -> bool:
        return self._cancelled

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        try:
            path = download_update(
                self._info,
                self._dest,
                progress_cb=lambda done, total: self.progress.emit(done, total),
                cancel_cb=lambda: self._cancelled,
            )
        except Exception as exc:  # noqa: BLE001 — текст ошибки показываем в баннере
            if not self._cancelled:
                self.err.emit(str(exc))
            return
        if not self._cancelled:
            self.done.emit(path)


class GameSessionWatcher(QThread):
    """Ждёт завершения игры (для возврата модов после Vanilla-сессии)."""

    ended = pyqtSignal(bool)  # True — игра стартовала и завершилась

    def __init__(self, process_name: str, timeout_s: int, parent=None) -> None:
        super().__init__(parent)
        self._process_name = process_name
        self._timeout = timeout_s
        self._stop = False

    def stop(self) -> None:
        """Запросить остановку ожидания (при выходе из приложения)."""
        self._stop = True

    def run(self) -> None:
        import time

        deadline = time.monotonic() + max(30, self._timeout)
        seen = False
        while not self._stop and time.monotonic() < deadline:
            if steam.is_game_running(self._process_name):
                seen = True
                break
            time.sleep(2.0)
        while seen and not self._stop and steam.is_game_running(self._process_name):
            time.sleep(2.0)
        if not self._stop:
            self.ended.emit(seen)
