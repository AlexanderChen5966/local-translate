"""macOS 內建的 say（不用模型；美佳是臺灣口音）。"""
from __future__ import annotations

import re
import subprocess
import tempfile
from pathlib import Path

import numpy as np
import soundfile as sf

RATE = 24000
BASE_WPM = 180  # say 美佳的預設語速（實測約 180 字／分）；speed 1.2 就是 -r 216


def zh_tw_voices() -> dict[str, str]:
    """臺灣中文聲音：短名稱 → say -v 要用的全名。

    Eddy、Grandma 這些聲音每種語言都有一個同名的，`say -v Grandma` 會挑到英文版，
    念中文只產生 0.01 秒的靜音，所以要用「Grandma (中文（台灣）)」這種全名。"""
    out = subprocess.run(["say", "-v", "?"], capture_output=True, text=True, timeout=10).stdout
    names = {}
    for line in out.splitlines():
        m = re.match(r"(.+?)\s+zh_TW\s", line)
        if m:
            full = m.group(1).strip()
            names.setdefault(re.sub(r"\s*\(.*\)$", "", full).strip(), full)
    return names


class SayTTS:
    def __init__(self, voice: str = "Meijia"):
        self.voice, self.name = zh_tw_voices().get(voice, voice), f"say:{voice}"

    def synthesize(self, text: str, speed: float = 1.0) -> tuple[np.ndarray, int]:
        with tempfile.TemporaryDirectory() as d:
            src, out = Path(d) / "in.txt", Path(d) / "out.wav"
            src.write_text(text, encoding="utf-8")  # 用檔案傳文字，避免開頭是 - 被當成參數
            cmd = ["say", "-v", self.voice, "-f", str(src), "-o", str(out), f"--data-format=LEF32@{RATE}"]
            if speed != 1.0:
                cmd += ["-r", str(round(BASE_WPM * speed))]
            subprocess.run(cmd, check=True, timeout=60)
            audio, rate = sf.read(out, dtype="float32")
        return audio, rate

    def unload(self) -> None:
        pass
