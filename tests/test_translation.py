"""Public description translation: no UI/network dependency in unit tests."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

import requests

from dlmm.api import translation as tr


def response(source="", translated="Перевод", status=200, **details):
    obj = Mock()
    obj.status_code = 200
    obj.json.return_value = {
        "responseStatus": status,
        "responseData": {"translatedText": translated},
        "quotaFinished": False,
        "matches": [{"segment": source, "translation": translated}],
        **details,
    }
    return obj


class TranslationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "cache.sqlite3"
        self.get = patch.object(tr.requests, "get").start()
        patch.object(tr, "_quota_unavailable_until", 0.).start()
        self.addCleanup(patch.stopall)
        self.get.side_effect = lambda url, params, **kwargs: response(params["q"], "Перевод")

    def translate(self, text, **kwargs):
        return tr.translate_public_text(text, cache_path=self.path, **kwargs)

    def batch(self, texts, **kwargs):
        return tr.translate_public_texts(texts, cache_path=self.path, **kwargs)

    def test_source_words_and_format_preserved(self):
        text = "  First sentence.  \r\n\r\n• Second sentence.\n- install `pak 16` now.\noriginal.zip https://example.com/file\n"
        result = self.translate(text)
        self.assertEqual(result, "  Перевод  \r\n\r\n• Перевод\n- Перевод `pak 16` Перевод\noriginal.zip https://example.com/file\n")
        requests_sent = [call.kwargs["params"]["q"] for call in self.get.call_args_list]
        self.assertEqual(requests_sent, ["First sentence.", "Second sentence.", "install", "now."])
        for call in self.get.call_args_list:
            self.assertEqual(call.args[0], "https://api.mymemory.translated.net/get")
            self.assertEqual(set(call.kwargs["params"]), {"q", "langpair"})
            self.assertEqual(call.kwargs["params"]["langpair"], "en|ru")
            self.assertFalse(call.kwargs["allow_redirects"])
            self.assertEqual(call.kwargs["timeout"], (8, 8))

    def test_empty_and_russian_no_requests(self):
        self.assertEqual(self.batch(["", "Установите мод Yamato и запустите игру.", "\n  \n", "123"]),
                         ["", "Установите мод Yamato и запустите игру.", "\n  \n", "123"])
        self.get.assert_not_called()

    def test_multibyte_partition_bounds_and_roundtrip(self):
        text = "".join("A red character 🙂. Another change! " for _ in range(70)) + "\n" + "X" * 1021
        parts = tr._partition(text)
        self.assertEqual("".join(segment.text for segment in parts), text)
        self.assertTrue(all(0 < len(s.text.encode("utf-8")) <= 500 for s in parts if s.translate))
        self.assertTrue(any(s.text.endswith(".") or s.text.endswith("!") for s in parts if s.translate))
        self.assertGreater(len(parts), 6)

    def test_persistent_cache_reused_and_changed_text_not_reused(self):
        self.assertEqual(self.translate("First sentence."), "Перевод")
        self.assertEqual(self.translate("First sentence."), "Перевод")
        self.assertEqual(self.get.call_count, 1)
        self.assertEqual(self.translate("First sentence modified."), "Перевод")
        self.assertEqual(self.get.call_count, 2)
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute("SELECT key, translated FROM translations").fetchall()
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(len(key) == 64 and text == "Перевод" for key, text in rows))
        self.assertNotEqual(tr._key("Text", "en", "ru"), tr._key("Text", "ru", "en"))

    def test_bounded_cache(self):
        with patch.object(tr, "MAX_CACHE_ENTRIES", 2):
            self.batch(["First", "Second", "Third"])
            with closing(sqlite3.connect(self.path)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM translations").fetchone()[0], 2)
            # Oldest evicted, newest persists.
            self.translate("Third")
            self.assertEqual(self.get.call_count, 3)
            self.translate("First")
            self.assertEqual(self.get.call_count, 4)

    def test_quota_partial_never_returned_and_retry_reuses_completed_segments(self):
        warning = response("Second sentence.", "MYMEMORY WARNING: YOU USED ALL AVAILABLE FREE TRANSLATIONS FOR TODAY.",
                           status=403, quotaFinished=True)
        self.get.side_effect = [response("First sentence.", "Первая фраза."), warning]
        with self.assertRaises(tr.TranslationQuotaError):
            self.batch(["First sentence.", "Second sentence."])
        self.assertEqual(self.get.call_count, 2)
        # Cached phrases remain available even while uncached requests back off.
        self.assertEqual(self.translate("First sentence."), "Первая фраза.")
        with self.assertRaises(tr.TranslationQuotaError):
            self.translate("Second sentence.")
        self.assertEqual(self.get.call_count, 2)
        tr._quota_unavailable_until = 0.
        self.get.side_effect = lambda url, params, **kwargs: response(params["q"], "Вторая фраза.")
        self.assertEqual(self.batch(["First sentence.", "Second sentence."]), ["Первая фраза.", "Вторая фраза."])
        self.assertEqual(self.get.call_count, 3)
        self.assertEqual(self.get.call_args.kwargs["params"]["q"], "Second sentence.")

    def test_unrelated_or_nonsense_response_rejected(self):
        for payload in [response("First sentence.", "First sentence."),
                        response("Different source", "Другая строка"),
                        response("First sentence.", ""),
                        response("First sentence.", "Некорректный ответ", status=500)]:
            self.get.side_effect = None
            self.get.return_value = payload
            with self.assertRaises(tr.TranslationError):
                self.translate("First sentence.")
        self.get.return_value = response("First sentence.", "&quot;Первая фраза&quot;")
        self.assertEqual(self.translate("First sentence."), '"Первая фраза"')
        self.assertEqual(self.get.call_count, 5)

    def test_timeout_and_cancel_never_leak_query(self):
        self.get.side_effect = requests.Timeout("https://example.com/?q=sensitive_input")
        with self.assertRaises(tr.TranslationError) as err:
            self.translate("First sentence.")
        self.assertNotIn("sensitive_input", str(err.exception))
        self.assertEqual(self.get.call_count, 1)
        with self.assertRaises(tr.TranslationCancelled):
            self.translate("First sentence.", should_cancel=lambda: True)
        self.assertEqual(self.get.call_count, 1)

    def test_concurrent_same_query_serialized(self):
        barrier = threading.Barrier(2)

        def get_result(*args, **kwargs):
            time.sleep(.025)
            return response(kwargs["params"]["q"], "Перевод")

        def worker(_):
            barrier.wait(timeout=2)
            return self.translate("First sentence.")

        self.get.side_effect = get_result
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(worker, range(2))), ["Перевод", "Перевод"])
        self.assertEqual(self.get.call_count, 1)

    def test_single_run_limit_does_not_send_extra_segment(self):
        with patch.object(tr, "MAX_RUN_CHARS", 20):
            with self.assertRaises(tr.TranslationQuotaError):
                self.batch(["First sentence.", "Second sentence."])
        self.assertEqual(self.get.call_count, 1)
        self.assertEqual(self.get.call_args.kwargs["params"]["q"], "First sentence.")

    def test_long_author_description_is_not_transmitted(self):
        with self.assertRaises(tr.TranslationError):
            self.translate("Long author description. " * 100)
        self.get.assert_not_called()
