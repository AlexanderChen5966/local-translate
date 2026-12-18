"""即時聲音來源：從虛擬音效卡（BlackHole）擷取電腦正在播放的聲音。

macOS 沒辦法直接錄「喇叭正在播的聲音」，所以：
系統輸出設成「多重輸出裝置」（耳機／喇叭＋BlackHole）→ 聲音同時送到耳機和 BlackHole → 程式從 BlackHole 錄。
"""
from __future__ import annotations

import queue
import threading
import time
from typing import Iterator

import numpy as np
import sounddevice as sd
import soxr

from .audio_source import SAMPLE_RATE

CHUNK = 512  # 32 ms，silero-vad 一次要的長度


def find_input_device(name: str) -> int:
    """依名稱找輸入裝置（不分大小寫、部分符合即可）。"""
    for i, d in enumerate(sd.query_devices()):
        if name.lower() in d["name"].lower() and d["max_input_channels"] > 0:
            return i
    names = [d["name"] for d in sd.query_devices() if d["max_input_channels"] > 0]
    raise RuntimeError(f"找不到輸入裝置「{name}」。目前的輸入裝置：{names}\n"
                       "BlackHole 裝好了嗎？可以用 --device 指定其他名稱。")


def to_chunks(blocks: Iterator[np.ndarray], in_rate: int) -> Iterator[tuple[float, np.ndarray]]:
    """把錄到的聲音（in_rate、可能多聲道）轉成 16 kHz 單聲道，切成 512 個取樣一塊，回傳 (開始秒數, 聲音)。"""
    resampler = soxr.ResampleStream(in_rate, SAMPLE_RATE, 1, dtype="float32")
    buf = np.zeros(0, dtype=np.float32)
    done = 0  # 已送出的取樣數
    try:
        for block in blocks:
            mono = block.mean(axis=1) if block.ndim == 2 else block
            buf = np.concatenate([buf, resampler.resample_chunk(mono.astype(np.float32))])
            while len(buf) >= CHUNK:
                yield done / SAMPLE_RATE, buf[:CHUNK]
                buf = buf[CHUNK:]
                done += CHUNK
    finally:
        if hasattr(blocks, "close"):
            blocks.close()  # 停止時立刻關掉錄音裝置，不等垃圾回收


def live_blocks(device: int, stats: dict, stop: threading.Event | None = None) -> Iterator[np.ndarray]:
    """開啟輸入裝置，持續產生錄到的聲音區塊。stats 會記錄音量，用來提示「沒收到聲音」。

    stop 設定後就結束；裝置沒送聲音過來時也每 0.2 秒檢查一次，才不會卡住停不下來。"""
    info = sd.query_devices(device)
    rate = int(info["default_samplerate"])
    channels = min(2, info["max_input_channels"])
    q: queue.Queue[np.ndarray] = queue.Queue()

    def callback(indata, frames, t, status):
        if status:
            stats["overflow"] = stats.get("overflow", 0) + 1
        stats.setdefault("t_first", time.monotonic())  # 第一塊聲音真正到達的時間
        q.put(indata.copy())

    stats.update(rate=rate, channels=channels, name=info["name"], peak=0.0)
    with sd.InputStream(device=device, samplerate=rate, channels=channels,
                        dtype="float32", blocksize=rate // 50, callback=callback):  # 每 20 ms 一塊
        while not (stop and stop.is_set()):
            try:
                block = q.get(timeout=0.2)
            except queue.Empty:
                continue
            stats["peak"] = max(stats["peak"], float(np.abs(block).max()))
            yield block


def live_chunks(device_name: str, stats: dict,
                stop: threading.Event | None = None) -> Iterator[tuple[float, np.ndarray]]:
    device = find_input_device(device_name)
    rate = int(sd.query_devices(device)["default_samplerate"])
    return to_chunks(live_blocks(device, stats, stop), rate)
