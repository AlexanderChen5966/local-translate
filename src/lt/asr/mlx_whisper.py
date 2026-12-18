from __future__ import annotations

import gc

import mlx.core as mx
import mlx_whisper
import numpy as np
from mlx_whisper.transcribe import ModelHolder

from .base import AsrResult, check_hallucination


class MlxWhisperASR:
    def __init__(self, model: str):
        self.model = model
        self.name = f"mlx_whisper:{model.split('/')[-1]}"
        # 先跑一次 1 秒靜音，把模型載入記憶體（預熱）
        mlx_whisper.transcribe(np.zeros(16000, dtype=np.float32), path_or_hf_repo=model, language="en")

    def unload(self) -> None:
        """mlx-whisper 把模型存在全域的 ModelHolder，要清掉才會釋放記憶體。"""
        if ModelHolder.model_path == self.model:
            ModelHolder.model, ModelHolder.model_path = None, None
        gc.collect()
        mx.clear_cache()

    def transcribe(self, audio: np.ndarray, language: str) -> AsrResult:
        r = mlx_whisper.transcribe(
            audio,
            path_or_hf_repo=self.model,
            language=language,
            task="transcribe",
            temperature=0.0,
            condition_on_previous_text=False,  # 避免一段出錯後面跟著重複
        )
        kept = []
        for s in r["segments"]:
            # 很可能沒有人聲、而且模型自己也沒把握 → 丟掉
            if s["no_speech_prob"] > 0.6 and s["avg_logprob"] < -1.0:
                continue
            kept.append(s["text"].strip())
        sep = "" if language in ("ja", "zh") else " "
        text = sep.join(kept).strip()
        if not text:
            return AsrResult(r["text"].strip(), dropped="no_speech")
        return AsrResult(text, dropped=check_hallucination(text))
