"""配音播放佇列：後端合成後直接播到指定的實體輸出裝置。

不經過 BlackHole，配音就不會被錄回去再翻一次。
- 一次念一句；合成和播放都在同一個背景執行緒。
- 輪到某句時，如果連它在內排隊超過 speedup_after 句，這句念快 speedup 倍。
- 排隊超過 max_queue 句時，丟掉最舊的。
- 「修正上一句」：上一句還在排隊就直接換成新的譯文；已經念過的話照樣念新的（會重複前半句）。
"""
from __future__ import annotations

import threading
import time
from collections import deque

import numpy as np

from . import create_tts


def find_output(name: str) -> int:
    import sounddevice as sd
    for i, d in enumerate(sd.query_devices()):
        if d["name"] == name and d["max_output_channels"] > 0:
            return i
    raise RuntimeError(f"找不到輸出裝置「{name}」（新接的裝置要重開 lt-web 才看得到）")


class Speaker:
    def __init__(self, notify, log):
        self.notify = notify          # notify(dict)：推給網頁
        self.log = log                # log(msg, kind)
        self.cfg: dict = {}
        self.device: str | None = None  # 實際播放的裝置名稱
        self.tts = None
        self.tts_key: tuple | None = None
        self.pending: deque[dict] = deque()
        self.cond = threading.Condition()
        self.tts_lock = threading.Lock()  # 合成、載入、卸載不能同時做
        self.abort = threading.Event()    # 中斷目前這句
        self.want_load = False
        threading.Thread(target=self._loop, daemon=True).start()

    # ---- 給 server 呼叫 ----
    def configure(self, cfg: dict, device: str) -> None:
        with self.cond:
            self.cfg, self.device = dict(cfg), device

    def preload(self) -> None:
        with self.cond:
            self.want_load = True
            self.cond.notify()

    def submit(self, seg_id, text: str, revises=None) -> None:
        with self.cond:
            if revises is not None:
                for item in self.pending:
                    if item["id"] == revises:
                        self.notify({"type": "tts", "id": revises, "status": "replaced"})
                        item.update(id=seg_id, text=text)
                        self.notify({"type": "tts", "id": seg_id, "status": "queued"})
                        return
            self.pending.append({"id": seg_id, "text": text})
            self.notify({"type": "tts", "id": seg_id, "status": "queued"})
            while len(self.pending) > self.cfg.get("max_queue", 4):
                old = self.pending.popleft()
                self.notify({"type": "tts", "id": old["id"], "status": "dropped"})
            self.cond.notify()

    def clear(self) -> None:
        """清掉排隊的句子，並中斷正在念的那句。"""
        with self.cond:
            for item in self.pending:
                self.notify({"type": "tts", "id": item["id"], "status": "skipped"})
            self.pending.clear()
            self.abort.set()

    def loaded(self) -> str | None:
        return self.tts.name if self.tts else None

    def unload(self) -> str | None:
        with self.tts_lock:
            if self.tts is None:
                return None
            old, self.tts, self.tts_key = self.tts, None, None
            old.unload()
            return old.name

    # ---- 背景執行緒 ----
    def _get_tts(self, cfg: dict):
        key = (cfg["engine"], cfg["voice"])
        if self.tts_key != key:
            if self.tts is not None:
                self.tts.unload()
                self.tts, self.tts_key = None, None
            self.log(f"載入 TTS：{key[0]}:{key[1]} …")
            t = time.monotonic()
            self.tts, self.tts_key = create_tts(cfg), key
            self.tts.synthesize("你好")  # 先念一次，第一句才不會特別慢
            self.log(f"TTS 已載入（{time.monotonic() - t:.1f}s）")
        return self.tts

    def _loop(self) -> None:
        while True:
            with self.cond:
                while not self.pending and not self.want_load:
                    self.cond.wait()
                self.want_load = False
                item = self.pending.popleft() if self.pending else None
                backlog = len(self.pending) + (item is not None)
                cfg, device = dict(self.cfg), self.device
                self.abort.clear()
            try:
                with self.tts_lock:
                    tts = self._get_tts(cfg)
                    if item is None:
                        continue
                    speed = cfg.get("speedup", 1.2) if backlog > cfg.get("speedup_after", 2) else 1.0
                    t = time.monotonic()
                    audio, rate = tts.synthesize(item["text"], speed)
                    synth = time.monotonic() - t
                if self.abort.is_set():
                    self.notify({"type": "tts", "id": item["id"], "status": "skipped"})
                    continue
                self.notify({"type": "tts", "id": item["id"], "status": "playing", "speed": speed,
                             "synth": round(synth, 2), "duration": round(len(audio) / rate, 2),
                             "device": device})
                done = self._play(audio, rate, device)
                self.notify({"type": "tts", "id": item["id"], "status": "done" if done else "skipped"})
            except Exception as e:
                self.log(f"配音失敗：{type(e).__name__}: {e}", "error")
                if item is not None:
                    self.notify({"type": "tts", "id": item["id"], "status": "error"})

    def _play(self, audio: np.ndarray, rate: int, device: str) -> bool:
        """播完回傳 True；被 clear() 中斷回傳 False。"""
        import sounddevice as sd
        import soxr
        idx = find_output(device)
        info = sd.query_devices(idx)
        out_rate = int(info["default_samplerate"])
        if out_rate != rate:
            audio = soxr.resample(audio, rate, out_rate)
        channels = min(2, info["max_output_channels"])
        data = np.ascontiguousarray(np.repeat(audio.astype(np.float32)[:, None], channels, axis=1))
        block = out_rate // 10
        with sd.OutputStream(device=idx, samplerate=out_rate, channels=channels, dtype="float32") as stream:
            for i in range(0, len(data), block):
                if self.abort.is_set():
                    stream.abort()
                    return False
                stream.write(data[i:i + block])
        return True
