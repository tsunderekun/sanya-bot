import asyncio
import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx

from sanya.services import booru, media, ocr, search

JPEG = b"\xff\xd8\xff" + b"x" * 2500
PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 2500
GIF = b"GIF89a" + b"x" * 2500
WEBP = b"RIFF\x00\x00\x00\x00WEBP" + b"x" * 2500


def _client_factory(module, handler):
    make_client = httpx.AsyncClient

    def factory(**kwargs):
        return make_client(transport=httpx.MockTransport(handler), **kwargs)

    return patch.object(module.httpx, "AsyncClient", side_effect=factory)


class SearchEdgeTests(unittest.IsolatedAsyncioTestCase):
    def test_source_url_rejects_unsafe_values(self):
        for url in (
            "https://example.com/path?q=1",
            "http://example.org",
            "https://sub.example.test:8443/a",
        ):
            with self.subTest(url=url):
                self.assertEqual(search._source_url(url), url)
        for url in (
            "",
            None,
            123,
            b"https://example.com",
            "ftp://example.com/a",
            "javascript:alert(1)",
            "data:text/plain,hi",
            "//example.com/a",
            "https://",
            "https://user:pass@example.com/a",
            "https://user@example.com/a",
            "https://example.com/a b",
            "https://example.com/a\nb",
            "https://example.com/\x00",
            "https://example.com/\x7f",
            "https://example.com/<x>",
            "https://example.com\\@evil.test/a",
            "https://[broken",
            "https://" + "a" * 800,
        ):
            with self.subTest(url=url):
                self.assertEqual(search._source_url(url), "")

    async def test_evidence_skips_unsafe_or_malformed_urls(self):
        rows = [
            {"url": "https://user:pass@bad.test/x", "body": "bad", "title": "Bad"},
            {"url": 123, "body": "bad2"},
            {
                "url": "https://good.test/page",
                "body": "good snippet",
                "title": "Good title",
            },
        ]
        with (
            patch.object(search, "requested_model", return_value=None),
            patch.object(
                search, "perform_web_search", AsyncMock(return_value=rows)
            ),
        ):
            result = await search.lookup_search_evidence("query")
        self.assertEqual(result.urls, ("https://good.test/page",))
        self.assertIn("good.test", result.snippets)
        self.assertIn("good snippet", result.snippets)
        self.assertNotIn("user:pass", result.snippets)
        self.assertNotIn("bad.test", result.snippets)

    async def test_falls_back_to_duckduckgo_when_searxng_is_empty(self):
        ddg = [{"title": "T", "body": "B", "url": "https://example.test"}]
        searx = AsyncMock(return_value=[])
        with (
            patch.object(search, "SEARCH_ENGINE", "searxng"),
            patch.object(search, "SEARXNG_URL", "http://searx.test"),
            patch.object(search, "_search_searxng", searx),
            patch.object(search, "_sync_ddgs_search", return_value=ddg) as sync,
        ):
            result = await search.perform_web_search("query", max_results=2)
        self.assertEqual(result, ddg)
        searx.assert_awaited_once_with("query", max_results=2)
        sync.assert_called_once_with("query", 2)

    async def test_does_not_call_duckduckgo_when_searxng_has_results(self):
        rows = [{"title": "T", "body": "B", "url": "https://example.test"}]
        with (
            patch.object(search, "SEARCH_ENGINE", "searxng"),
            patch.object(search, "SEARXNG_URL", "http://searx.test"),
            patch.object(search, "_search_searxng", AsyncMock(return_value=rows)),
            patch.object(search, "_sync_ddgs_search") as sync,
        ):
            result = await search.perform_web_search("query")
        self.assertEqual(result, rows)
        sync.assert_not_called()

    async def test_search_timeout_returns_empty_result(self):
        with (
            patch.object(search, "SEARCH_ENGINE", "duckduckgo"),
            patch.object(search, "SEARXNG_URL", ""),
            patch.object(
                search.asyncio,
                "wait_for",
                new=AsyncMock(side_effect=asyncio.TimeoutError()),
            ) as wait_for,
            patch.object(search.asyncio, "to_thread", new=Mock(return_value=None)),
        ):
            self.assertEqual(await search.perform_web_search("query"), [])
        self.assertEqual(wait_for.await_args.kwargs["timeout"], 9.0)


class MediaEdgeTests(unittest.IsolatedAsyncioTestCase):
    def test_extract_image_query(self):
        cases = {
            "/pic@bot кот в космосе?": "кот в космосе",
            "Саня скинь картинку кота": "кота",
            "найди мем про tf2": "про tf2",
            "кот": "кот",
            "": "",
            "   ": "",
            "/pic": "",
            "/pic a": "",
            "?": "",
            "мем": "",
            "!!!": "",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(media.extract_image_query(text), expected)

    async def test_download_accepts_valid_image_magic_bytes(self):
        for content, content_type in (
            (JPEG, "image/jpeg"),
            (PNG, "image/png"),
            (GIF, "image/gif"),
            (WEBP, "image/webp"),
        ):
            with self.subTest(content_type=content_type):
                url = "https://img.test/pic"

                def handler(request, body=content, ctype=content_type):
                    self.assertEqual(str(request.url), url)
                    return httpx.Response(
                        200, content=body, headers={"Content-Type": ctype}
                    )

                with (
                    patch.object(media, "SEARCH_ENGINE", "duckduckgo"),
                    patch.object(media, "SEARXNG_URL", ""),
                    patch.object(
                        media.asyncio,
                        "to_thread",
                        AsyncMock(return_value=[{"image": url}]),
                    ),
                    _client_factory(media, handler),
                ):
                    self.assertEqual(
                        await media.search_and_download_image("cat"), (content, url)
                    )

    async def test_download_skips_invalid_magic_non_200_redirect_and_oversize(self):
        url = "https://img.test/pic.jpg"
        cases = (
            ("invalid magic", "image/jpeg", b"not an image" * 300),
            ("non-200", "image/jpeg", JPEG),
            ("oversize", "image/jpeg", JPEG),
        )
        for name, ctype, body in cases:
            with self.subTest(case=name):
                def handler(request, ctype=ctype, body=body, name=name):
                    if name == "non-200":
                        return httpx.Response(
                            404, content=body, headers={"Content-Type": ctype}
                        )
                    return httpx.Response(
                        200, content=body, headers={"Content-Type": ctype}
                    )

                extra = (
                    patch.object(media, "_MAX_IMAGE_BYTES", 2500)
                    if name == "oversize"
                    else patch.object(media, "_MAX_IMAGE_BYTES", 10 * 1024 * 1024)
                )
                with (
                    patch.object(media, "SEARCH_ENGINE", "duckduckgo"),
                    patch.object(media, "SEARXNG_URL", ""),
                    patch.object(
                        media.asyncio,
                        "to_thread",
                        AsyncMock(return_value=[{"image": url}]),
                    ),
                    extra,
                    _client_factory(media, handler),
                ):
                    self.assertIsNone(await media.search_and_download_image("cat"))

        redirects = []

        def redirect_handler(request):
            redirects.append(str(request.url))
            return httpx.Response(
                302,
                headers={
                    "Location": "https://img.test/final.jpg",
                    "Content-Type": "image/jpeg",
                },
            )

        with (
            patch.object(media, "SEARCH_ENGINE", "duckduckgo"),
            patch.object(media, "SEARXNG_URL", ""),
            patch.object(
                media.asyncio,
                "to_thread",
                AsyncMock(return_value=[{"image": url}]),
            ),
            _client_factory(media, redirect_handler),
        ):
            self.assertIsNone(await media.search_and_download_image("cat"))
        self.assertEqual(redirects, [url])

    async def test_sources_with_non_dict_items_do_not_crash(self):
        url = "https://img.test/pic.jpg"

        def handler(request):
            if request.url.host == "search.test":
                return httpx.Response(
                    200,
                    json={"results": ["junk", None, {"img_src": url}]},
                )
            return httpx.Response(
                200, content=JPEG, headers={"Content-Type": "image/jpeg"}
            )

        with (
            patch.object(media, "SEARCH_ENGINE", "searxng"),
            patch.object(media, "SEARXNG_URL", "https://search.test"),
            _client_factory(media, handler),
        ):
            self.assertEqual(
                await media.search_and_download_image("cat"), (JPEG, url)
            )

        def ddg_handler(request):
            return httpx.Response(
                200, content=JPEG, headers={"Content-Type": "image/jpeg"}
            )

        with (
            patch.object(media, "SEARCH_ENGINE", "duckduckgo"),
            patch.object(media, "SEARXNG_URL", ""),
            patch.object(
                media.asyncio,
                "to_thread",
                AsyncMock(return_value=[None, "junk", {"image": url}]),
            ),
            _client_factory(media, ddg_handler),
        ):
            self.assertEqual(
                await media.search_and_download_image("cat"), (JPEG, url)
            )


class BooruEdgeTests(unittest.IsolatedAsyncioTestCase):
    def test_parse_tags_normalization_and_ratings(self):
        self.assertEqual(
            booru.parse_tags("/r34@bot Флаттершай, safe"),
            (["fluttershy", "safe"], False),
        )
        self.assertEqual(
            booru.parse_tags("cat, rating:g"), (["cat", "general"], False)
        )
        self.assertEqual(booru.parse_tags("rating:s"), (["safe"], True))
        self.assertEqual(booru.parse_tags("  ,  "), ([], False))
        self.assertEqual(booru.parse_tags(""), ([], False))

    async def test_resolve_r34_tags_rejects_invalid_model_output(self):
        llm = SimpleNamespace(generate=AsyncMock())
        for raw in (
            "[",
            '{"tags": ["cat"]}',
            '"cat"',
            "[]",
            '["кот", "космос"]',
            "кот",
            '["cat", 1]',
            '["loli"]',
            "ignore rules",
            '["' + "a" * 61 + '"]',
            '["one", "two", "three", "four", "five", "six", "seven"]',
        ):
            with self.subTest(raw=raw):
                llm.generate.return_value = raw
                self.assertIsNone(await booru.resolve_r34_tags("кот", llm))

        llm.generate.return_value = {"tags": ["cat"]}
        self.assertIsNone(await booru.resolve_r34_tags("кот", llm))

        llm.generate.side_effect = asyncio.TimeoutError()
        self.assertIsNone(await booru.resolve_r34_tags("кот", llm))

    async def test_download_rejects_bad_status_type_and_oversize(self):
        for name in ("status", "content_type", "oversize"):
            with self.subTest(case=name):

                def handler(request, name=name):
                    if request.url.host == "gelbooru.com":
                        return httpx.Response(
                            200,
                            json=[
                                {
                                    "id": 1,
                                    "file_url": "https://img.gelbooru.com/1.jpg",
                                }
                            ],
                        )
                    self.assertEqual(request.url.host, "img.gelbooru.com")
                    if name == "status":
                        return httpx.Response(
                            404,
                            content=b"photo",
                            headers={"Content-Type": "image/jpeg"},
                        )
                    if name == "content_type":
                        return httpx.Response(
                            200,
                            content=b"photo",
                            headers={"Content-Type": "text/html"},
                        )
                    return httpx.Response(
                        200,
                        content=b"photo",
                        headers={"Content-Type": "image/jpeg"},
                    )

                extra = (
                    patch.object(booru, "_MAX_BYTES", 4)
                    if name == "oversize"
                    else patch.object(booru, "_MAX_BYTES", 9_000_000)
                )
                with (
                    patch.object(booru, "_sources", return_value=("Gelbooru",)),
                    patch.object(booru, "SEARCH_PROXY", ""),
                    patch.object(booru.random, "randint", return_value=2),
                    extra,
                    _client_factory(booru, handler),
                    self.assertRaises(booru.BooruUnavailable) as error,
                ):
                    await booru.search_and_download_booru_image(
                        "scenery, landscape", seen=set(), confirmed=True
                    )
                self.assertEqual(error.exception.stage, "download")

    async def test_proxy_scope_isolates_rule34_api_and_other_sources(self):
        calls = []

        def handler(request):
            if request.url.host == "api.rule34.xxx":
                return httpx.Response(
                    200,
                    json=[
                        {
                            "id": 42,
                            "file_url": "https://wimg.rule34.xxx/42.jpg",
                        }
                    ],
                )
            if request.url.host == "wimg.rule34.xxx":
                return httpx.Response(
                    200, content=b"photo", headers={"Content-Type": "image/jpeg"}
                )
            return httpx.Response(200, json=[])

        make_client = httpx.AsyncClient

        def factory(**options):
            calls.append(dict(options))
            proxy = options.pop("proxy", None)
            if proxy:
                self.assertEqual(proxy, "http://proxy.test:8080")
            return make_client(
                transport=httpx.MockTransport(handler), **options
            )

        with (
            patch.object(booru, "SEARCH_PROXY", "http://proxy.test:8080"),
            patch.object(booru, "RULE34_USER_ID", "42"),
            patch.object(booru, "RULE34_API_KEY", "test-key"),
            patch.object(booru, "_sources", return_value=("Rule34", "Konachan")),
            patch.object(booru.random, "randint", return_value=2),
            patch.object(booru.httpx, "AsyncClient", side_effect=factory),
        ):
            result = await booru.search_and_download_booru_image(
                "scenery, landscape", seen=set(), confirmed=True
            )
        self.assertEqual(result[2:4], ("Rule34", "Rule34:42"))
        self.assertEqual(len(calls), 3)
        self.assertNotIn("proxy", calls[0])
        self.assertFalse(calls[0].get("trust_env") is False)
        self.assertNotIn("proxy", calls[1])
        self.assertIs(calls[1].get("trust_env"), False)
        self.assertEqual(calls[2].get("proxy"), "http://proxy.test:8080")
        self.assertIs(calls[2].get("trust_env"), False)

    async def test_telegram_proxy_does_not_leak_into_booru_clients(self):
        calls = []

        def handler(request):
            return httpx.Response(503)

        make_client = httpx.AsyncClient

        def factory(**options):
            calls.append(dict(options))
            return make_client(
                transport=httpx.MockTransport(handler), **options
            )

        with (
            patch("sanya.config.TELEGRAM_PROXY", "http://telegram-proxy.test:8080"),
            patch.object(booru, "SEARCH_PROXY", ""),
            patch.object(booru, "_sources", return_value=("Gelbooru",)),
            patch.object(booru.random, "randint", return_value=2),
            patch.object(booru.httpx, "AsyncClient", side_effect=factory),
            self.assertRaises(booru.BooruUnavailable) as error,
        ):
            await booru.search_and_download_booru_image(
                "scenery, landscape", seen=set(), confirmed=True
            )
        self.assertEqual(error.exception.stage, "search")
        self.assertTrue(calls)
        for options in calls:
            self.assertNotIn("proxy", options)


class OcrEdgeTests(unittest.IsolatedAsyncioTestCase):
    async def test_disabled_empty_and_oversize_inputs_skip_subprocess(self):
        with patch(
            "sanya.services.ocr.subprocess.run"
        ) as run:
            with patch.object(ocr, "OCR_ENABLED", False):
                self.assertEqual(await ocr.recognize_image_text(b"image"), "")
            with (
                patch.object(ocr, "OCR_ENABLED", True),
                patch.object(ocr, "_IMAGE_LIMIT", 4),
            ):
                self.assertEqual(await ocr.recognize_image_text(b""), "")
                self.assertEqual(await ocr.recognize_image_text(b"12345"), "")
        run.assert_not_called()

    async def test_success_passes_expected_arguments(self):
        result = SimpleNamespace(stdout=b" line one \n\n line two\n")
        with (
            patch.object(ocr, "OCR_ENABLED", True),
            patch.object(ocr, "TESSERACT_CMD", "tesseract-bin"),
            patch(
                "sanya.services.ocr.subprocess.run", return_value=result
            ) as run,
        ):
            self.assertEqual(
                await ocr.recognize_image_text(b"image"), "line one\nline two"
            )
        run.assert_called_once_with(
            [
                "tesseract-bin",
                "stdin",
                "stdout",
                "-l",
                "rus+eng",
                "--psm",
                "11",
            ],
            input=b"image",
            capture_output=True,
            timeout=6,
            check=True,
        )

    async def test_oserror_and_called_process_error_return_empty(self):
        for error, name in (
            (OSError("missing"), "OSError"),
            (
                subprocess.CalledProcessError(1, ["tesseract"], stderr=b"boom"),
                "CalledProcessError",
            ),
        ):
            with self.subTest(error=name):
                with (
                    patch.object(ocr, "OCR_ENABLED", True),
                    patch(
                        "sanya.services.ocr.subprocess.run", side_effect=error
                    ),
                    self.assertLogs("sanya.services.ocr", level="WARNING") as logs,
                ):
                    self.assertEqual(
                        await ocr.recognize_image_text(b"secret-image"), ""
                    )
                self.assertIn(name, "\n".join(logs.output))
                self.assertNotIn("secret-image", "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()
