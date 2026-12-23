import asyncio
import logging
import re
from hashlib import sha256
from typing import Optional, Tuple

import httpx
from ddgs import DDGS

from ..config import SEARCH_ENGINE, SEARCH_PROXY, SEARXNG_URL

_MAX_IMAGE_BYTES = 10 * 1024 * 1024


def extract_image_query(text: str) -> str:
    """Извлекает ключевые слова для поиска картинок из текста или команды."""
    q = re.sub(r"@\w+", "", text)
    q = re.sub(
        r"^/(pic|img|image|photo|картинка|пикча|booru|r34|derpi|буру|р34|дерпи)\s*",
        "",
        q,
        flags=re.IGNORECASE,
    )
    q = re.sub(
        r"\b(саня|санек|сань|спермер|пониеб|пониёб|пожалуйста|плиз|скинь|покажи|найди|отправь|кинь|вруби|дай|запили|"
        r"картинку|фотку|пикчу|фото|изображение|мем|скрин|как выглядит|на\s+буру|на\s+booru|на\s+р34|на\s+r34|арт|артик)\b",
        "",
        q,
        flags=re.IGNORECASE,
    ).strip()
    q = re.sub(r"[?!.,]+$", "", q).strip()
    return q if len(q) > 1 else ""


def _looks_like_image(content: bytes) -> bool:
    return (
        content.startswith(b"\xff\xd8\xff")
        or content.startswith(b"\x89PNG\r\n\x1a\n")
        or content.startswith((b"GIF87a", b"GIF89a"))
        or (len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP")
    )


def pic_query_key(query: str) -> str:
    return sha256(" ".join(query.casefold().split()).encode()).hexdigest()


def pic_identity(content: bytes, url: str) -> tuple[str, str]:
    return _pic_url_key(url), sha256(content).hexdigest()


def _pic_url_key(url: str) -> str:
    return sha256(url.split("#", 1)[0].encode()).hexdigest()


async def search_and_download_image(
    query: str, max_candidates: int = 6, *, history: tuple[tuple[str, str], ...] = ()
) -> Optional[Tuple[bytes, str]]:
    """Try unseen results in search order, then fall back to another source."""
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    }
    excluded_urls = {url for url, _ in history}
    excluded_digests = {digest for _, digest in history}
    attempted = set()

    async with httpx.AsyncClient(
        headers=headers,
        timeout=7.0,
        follow_redirects=False,
        proxy=SEARCH_PROXY or None,
    ) as client:

        async def select(urls):
            for url in urls:
                if not isinstance(url, str) or not url.startswith(
                    ("http://", "https://")
                ):
                    continue
                url_key = _pic_url_key(url)
                if url_key in excluded_urls or url_key in attempted:
                    continue
                attempted.add(url_key)
                try:
                    async with client.stream("GET", url) as resp:
                        if resp.status_code != 200:
                            continue
                        content_type = resp.headers.get("content-type", "").lower()
                        if "image" not in content_type and not url.lower().endswith(
                            (".jpg", ".jpeg", ".png", ".webp")
                        ):
                            continue
                        chunks = []
                        total = 0
                        async for chunk in resp.aiter_bytes():
                            total += len(chunk)
                            if total > _MAX_IMAGE_BYTES:
                                break
                            chunks.append(chunk)
                        if total > _MAX_IMAGE_BYTES:
                            continue
                        content = b"".join(chunks)
                except httpx.HTTPError:
                    continue
                if len(content) <= 2000:
                    continue
                if not _looks_like_image(content):
                    continue
                if sha256(content).hexdigest() not in excluded_digests:
                    return content, url
            return None

        if SEARCH_ENGINE == "searxng" and SEARXNG_URL:
            for page in range(1, 3 if history else 2):
                try:
                    response = await client.get(
                        f"{SEARXNG_URL.rstrip('/')}/search",
                        params={
                            "q": query,
                            "categories": "images",
                            "format": "json",
                            "pageno": page,
                        },
                    )
                    response.raise_for_status()
                    payload = response.json()
                    if not isinstance(payload, dict):
                        items = []
                    else:
                        raw_items = payload.get("results", [])
                        items = (
                            raw_items[:max_candidates]
                            if isinstance(raw_items, list)
                            else []
                        )
                except (httpx.HTTPError, ValueError, TypeError, AttributeError) as exc:
                    logging.warning("Ошибка поиска картинок SearXNG: %s", exc)
                    break
                if image := await select(
                    item.get("img_src") or item.get("url")
                    if isinstance(item, dict)
                    else None
                    for item in items
                ):
                    return image

        def _sync_ddgs_images():
            with DDGS(proxy=SEARCH_PROXY or None) as ddgs:
                limit = max_candidates * (2 if history else 1)
                return list(ddgs.images(query, max_results=limit))[:limit]

        try:
            items = await asyncio.to_thread(_sync_ddgs_images)
        except Exception as exc:
            logging.warning("Ошибка поиска картинок DDG: %s", exc)
            return None
        return await select(
            item.get("image") if isinstance(item, dict) else None for item in items
        )


PONY_TAG_SYNONYMS = {
    "флаттершай": "fluttershy",
    "радуга дэш": "rainbow dash",
    "дэш": "rainbow dash",
    "радуга": "rainbow dash",
    "пинки пай": "pinkie pie",
    "пинки": "pinkie pie",
    "эпплджек": "applejack",
    "эплджек": "applejack",
    "рарити": "rarity",
    "рэрити": "rarity",
    "луна": "princess luna",
    "селестия": "princess celestia",
    "твайлайт": "twilight sparkle",
    "искорка": "twilight sparkle",
    "дерпи": "derpy hooves",
    "пони": "pony",
    "кони": "pony",
}
