from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

import numpy as np

# Whisper 在沒有人聲（音樂、靜音）時常編出來的句子
HALLUCINATIONS = [
    "ご視聴ありがとうございました", "ご覧いただきありがとうございます", "チャンネル登録",
    "thanks for watching", "thank you for watching", "please subscribe",
    "字幕", "♪",
]


@dataclass
class AsrResult:
    text: str
    dropped: str | None = None  # 被過濾掉的原因；None 表示保留


def check_hallucination(text: str) -> str | None:
    t = text.strip().lower()
    if not t:
        return "empty"
    for h in HALLUCINATIONS:
        if h.lower() in t and len(t) <= len(h) + 6:
            return f"hallucination:{h}"
    return None


class ASR(Protocol):
    name: str

    def transcribe(self, audio: np.ndarray, language: str) -> AsrResult: ...

    def unload(self) -> None: ...  # 釋放模型佔用的記憶體
