"""合併重翻（D1）用的文字比對：伺服器算字幕要顯示的新增部分，配音佇列算要念的新增部分。"""
from __future__ import annotations

JOIN_PUNCT = "。，、！？…,.!? \t\n"


def added_part(old: str, new: str) -> str | None:
    """新句開頭就是舊句（不管舊句結尾的標點）時，回傳後面新增的部分（可能是空字串）；
    開頭被改過（前半句的譯法被修正）回傳 None。譯文、原文都適用。"""
    head = old.rstrip(JOIN_PUNCT)
    if not head or not new.startswith(head):
        return None
    return new[len(head):].lstrip(JOIN_PUNCT)
