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
                  previous: str | None = None, follows: tuple[str, str] | None = None,
                  incomplete: bool = False, on_partial=None) -> TranslateResult: ...
    # previous：合併重翻時，這句前半段上一次的譯文（讓專有名詞、譯法前後一致）
    # follows：這段接在上一句（原文、譯文）後面，只翻這段（超過合併上限時）
    # incomplete：這段看起來還沒講完（半句）
    # on_partial(text)：串流時（D4）不時收到目前翻到的整段譯文（已清理）；不支援串流的翻譯器可以不理它
