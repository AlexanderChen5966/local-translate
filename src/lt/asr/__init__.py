"""ASR（語音辨識）：所有引擎都實作 transcribe(audio, language) -> AsrResult。"""
from __future__ import annotations

from .base import ASR, AsrResult


def create_asr(cfg: dict) -> ASR:
    engine = cfg["engine"]
    if engine == "mlx_whisper":
        from .mlx_whisper import MlxWhisperASR
        return MlxWhisperASR(cfg["model"])
    if engine == "parakeet":
        from .parakeet import ParakeetASR
        return ParakeetASR(cfg["model"])
    raise ValueError(f"不支援的 ASR 引擎：{engine}")


__all__ = ["ASR", "AsrResult", "create_asr"]
