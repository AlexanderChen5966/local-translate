from __future__ import annotations

from typing import Protocol

import numpy as np


class TTS(Protocol):
    name: str

    def synthesize(self, text: str, speed: float = 1.0) -> tuple[np.ndarray, int]: ...
    # 回傳（音訊, 取樣率）：float32、單聲道。speed 1.2＝念快 1.2 倍（音高不變）

    def unload(self) -> None: ...  # 釋放模型佔用的記憶體
