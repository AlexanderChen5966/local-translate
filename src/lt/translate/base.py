from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass
class TranslateResult:
    text: str
    notes: list[str] = field(default_factory=list)  # 例如 opencc 修正過、去掉了多餘前綴


class Translator(Protocol):
    name: str

    def translate(self, text: str, context: list[tuple[str, str]],
                  previous: str | None = None) -> TranslateResult: ...
    # previous：合併重翻時，這句前半段上一次的譯文（讓專有名詞、譯法前後一致）
