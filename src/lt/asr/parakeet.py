from __future__ import annotations

import gc
from concurrent.futures import ThreadPoolExecutor

import mlx.core as mx
import numpy as np
from parakeet_mlx import from_pretrained
from parakeet_mlx.audio import get_logmel

from .base import AsrResult, check_hallucination


class ParakeetASR:
    """NVIDIA Parakeet（MLX 版）。語言由模型決定，transcribe 的 language 參數不使用。

    parakeet-mlx 用到的 MLX stream 只存在於建立它的執行緒，所以載入和辨識都固定在同一條專用執行緒裡做。
    """

    def __init__(self, model: str):
        self.name = f"parakeet:{model.split('/')[-1]}"
        self._thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="parakeet")
        self.model = self._thread.submit(from_pretrained, model).result()
        self.transcribe(np.zeros(16000, dtype=np.float32), "")  # 預熱

    def unload(self) -> None:
        self.model = None
        gc.collect()
        self._thread.submit(mx.clear_cache).result()
        self._thread.shutdown()

    def transcribe(self, audio: np.ndarray, language: str) -> AsrResult:
        return self._thread.submit(self._transcribe, audio).result()

    def _transcribe(self, audio: np.ndarray) -> AsrResult:
        cfg = self.model.preprocessor_config
        assert cfg.sample_rate == 16000
        mel = get_logmel(mx.array(audio, dtype=mx.float32), cfg)  # 要 float32，bfloat16 會算錯形狀
        text = self.model.generate(mel)[0].text.strip()
        return AsrResult(text, dropped=check_hallucination(text))
