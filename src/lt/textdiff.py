"""合併重翻（D1）用的文字比對：伺服器算字幕要顯示的新增部分，配音佇列算要念的新增部分。"""
from __future__ import annotations

import unicodedata


def _skip(c: str) -> bool:
    """比對時忽略標點和空白（重翻常把「。」改成「，」、拿掉逗號、改全形半形）。"""
    return c.isspace() or unicodedata.category(c).startswith("P")


def added_part(old: str, new: str) -> str | None:
    """新句開頭就是舊句（忽略標點和空白）時，回傳後面新增的部分（可能是空字串）；
    開頭用詞被改過（前半句的譯法被修正）回傳 None。譯文、原文都適用。"""
    want = [c for c in old if not _skip(c)]
    if not want:
        return None
    k = 0
    for i, c in enumerate(new):
        if _skip(c):
            continue
        if c != want[k]:
            return None
        k += 1
        if k == len(want):
            rest = new[i + 1:]
            while rest and _skip(rest[0]):
                rest = rest[1:]
            return rest
    return None


def is_prefix(part: str, full: str) -> bool:
    """part 是 full 的開頭（忽略標點和空白）。串流中的合併句還沒翻超過上一句時用（D4）。"""
    a = [c for c in part if not _skip(c)]
    b = [c for c in full if not _skip(c)]
    return b[:len(a)] == a
