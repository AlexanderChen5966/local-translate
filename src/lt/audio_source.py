"""音訊來源：下載 YouTube 音訊、轉成 16 kHz 單聲道，並按播放速度一塊一塊送出。"""
from __future__ import annotations

import re
import subprocess
import time
from pathlib import Path
from typing import Iterator

import numpy as np
import soundfile as sf

SAMPLE_RATE = 16000
MEDIA_DIR = Path(__file__).resolve().parents[2] / "media"


def video_id(url_or_id: str) -> str:
    m = re.search(r"(?:v=|youtu\.be/|shorts/)([\w-]{11})", url_or_id)
    if m:
        return m.group(1)
    if re.fullmatch(r"[\w-]{11}", url_or_id):
        return url_or_id
    raise ValueError(f"看不出 YouTube 影片 ID：{url_or_id}")


def prepare_audio(url_or_id: str) -> Path:
    """下載並轉成 media/<id>.wav（16 kHz、單聲道）。已經有就直接用。"""
    vid = video_id(url_or_id)
    MEDIA_DIR.mkdir(exist_ok=True)
    wav = MEDIA_DIR / f"{vid}.wav"
    if wav.exists():
        return wav
    subprocess.run(
        ["yt-dlp", "-q", "--no-warnings", "-f", "bestaudio",
         "-o", str(MEDIA_DIR / f"{vid}.%(ext)s"), f"https://www.youtube.com/watch?v={vid}"],
        check=True,
    )
    src = next(p for p in MEDIA_DIR.glob(f"{vid}.*") if p.suffix != ".wav")
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-y", "-i", str(src),
         "-ac", "1", "-ar", str(SAMPLE_RATE), str(wav)],
        check=True,
    )
    src.unlink()
    return wav


def load_audio(path: Path) -> np.ndarray:
    audio, sr = sf.read(path, dtype="float32")
    assert sr == SAMPLE_RATE, f"取樣率應為 {SAMPLE_RATE}，實際是 {sr}"
    return audio


def paced_chunks(audio: np.ndarray, chunk_ms: int = 32, speed: float = 1.0,
                 start_s: float = 0.0) -> Iterator[tuple[float, np.ndarray]]:
    """按播放速度送出 (這塊的開始秒數, 聲音)。speed=0 表示不等待、全速送出。"""
    size = SAMPLE_RATE * chunk_ms // 1000  # 32 ms = 512 個取樣，剛好是 silero-vad 一次要的長度
    t0 = time.monotonic()
    first = int(start_s * SAMPLE_RATE)
    for i in range(first, len(audio), size):
        pos = i / SAMPLE_RATE
        if speed > 0:
            wait = t0 + (pos - start_s) / speed - time.monotonic()
            if wait > 0:
                time.sleep(wait)
        chunk = audio[i:i + size]
        if len(chunk) < size:
            chunk = np.pad(chunk, (0, size - len(chunk)))
        yield pos, chunk
