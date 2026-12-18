"""Kokoro-82M（torch，CPU 就夠快）。

兩個模型，從聲音名稱判斷用哪一個：
- v1.0（hexgrad/Kokoro-82M）：zf_xiaobei 這種有名字的聲音。中文用舊的讀音轉換，
  不支援夾雜的英文（「contracts」會直接當成字母念，念不出來）。
- v1.1-zh（hexgrad/Kokoro-82M-v1.1-zh）：zf_001 這種編號的聲音。英文交給 espeak-ng 轉讀音，念得出來。

中文先轉成簡體再送進去：讀音一樣，但 jieba 斷詞用的是簡體詞典，簡體斷得比較準
（例如「臺灣的」繁體會斷成「臺 灣的」），聲調變化也比較自然。字幕仍然顯示繁體。"""
from __future__ import annotations

import gc
import warnings

import numpy as np
from opencc import OpenCC

RATE = 24000
V10_REPO = "hexgrad/Kokoro-82M"
V11_REPO = "hexgrad/Kokoro-82M-v1.1-zh"


def is_v11(voice: str) -> bool:
    return voice[3:].isdigit()  # zf_001、zm_010


class KokoroTTS:
    def __init__(self, voice: str = "zf_xiaobei"):
        warnings.filterwarnings("ignore", module="torch")
        from kokoro import KPipeline
        self.voice, self.name = voice, f"kokoro:{voice}"
        if is_v11(voice):
            from misaki.espeak import EspeakG2P
            en = EspeakG2P(language="en-us")
            self.pipeline = KPipeline(lang_code="z", repo_id=V11_REPO, en_callable=lambda t: en(t)[0])
        else:
            self.pipeline = KPipeline(lang_code="z", repo_id=V10_REPO)
        self.cc = OpenCC("t2s")

    def synthesize(self, text: str, speed: float = 1.0) -> tuple[np.ndarray, int]:
        parts = [r.audio.numpy() for r in self.pipeline(self.cc.convert(text), voice=self.voice, speed=speed)
                 if r.audio is not None]
        audio = np.concatenate(parts) if parts else np.zeros(0)
        return audio.astype(np.float32), RATE

    def unload(self) -> None:
        self.pipeline = None
        gc.collect()
