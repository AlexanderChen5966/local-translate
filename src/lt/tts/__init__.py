"""TTS（語音合成）：所有引擎都實作 synthesize(text, speed) -> (音訊, 取樣率)。"""
from __future__ import annotations

from .base import TTS

# 網頁選單列出的聲音（引擎:聲音）
# kokoro 的 zf_001 這種編號聲音是 v1.1-zh 模型（念得出夾雜的英文），其他是 v1.0
KOKORO_VOICES = ["zf_001", "zf_002", "zf_003", "zf_004", "zm_009", "zm_010", "zm_011", "zm_012",
                 "zf_xiaobei", "zf_xiaoni", "zf_xiaoxiao", "zf_xiaoyi",
                 "zm_yunjian", "zm_yunxi", "zm_yunxia", "zm_yunyang"]


def list_voices() -> list[str]:
    from .macos_say import zh_tw_voices
    return [f"kokoro:{v}" for v in KOKORO_VOICES] + [f"say:{v}" for v in zh_tw_voices()]


def create_tts(cfg: dict) -> TTS:
    engine = cfg["engine"]
    if engine == "kokoro":
        from .kokoro_tts import KokoroTTS
        return KokoroTTS(cfg["voice"])
    if engine == "say":
        from .macos_say import SayTTS
        return SayTTS(cfg["voice"])
    raise ValueError(f"不支援的 TTS 引擎：{engine}")


__all__ = ["TTS", "create_tts", "list_voices"]
