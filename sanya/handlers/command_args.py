import re
from html import unescape

from aiogram import types


def command_args(message: types.Message) -> str:
    parts = (message.text or getattr(message, "caption", None) or "").split(maxsplit=1)
    return parts[1].strip() if len(parts) > 1 else ""


async def reply_html_lines(
    message: types.Message, lines: list[str], *, last_markup=None, **kwargs
):
    outgoing: list[tuple[str, str | None]] = []
    page: list[str] = []
    size = 0

    def flush():
        nonlocal page, size
        if page:
            outgoing.append(("\n".join(page), "HTML"))
            page, size = [], 0

    for line in lines:
        plain = unescape(re.sub(r"<[^>]*>", "", line))
        length = len(plain.encode("utf-16-le")) // 2
        if page and size + length + 1 > 3900:
            flush()
        if length > 3900:
            for offset in range(0, len(plain), 1900):
                outgoing.append((plain[offset : offset + 1900], None))
        else:
            page.append(line)
            size += length + 1
    flush()
    for index, (text, parse_mode) in enumerate(outgoing):
        call_kwargs = dict(kwargs)
        call_kwargs["parse_mode"] = parse_mode
        if last_markup is not None and index == len(outgoing) - 1:
            call_kwargs["reply_markup"] = last_markup
        await message.reply(text, **call_kwargs)
