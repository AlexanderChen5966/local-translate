"""配音播放佇列：後端合成後直接播到指定的實體輸出裝置。

不經過 BlackHole，配音就不會被錄回去再翻一次。
- 兩條背景執行緒：「合成」念這句的同時先準備下一句，「播放」一句一句播（A2）。
  合成最多只領先一句，排隊的句子還沒合成，修正、丟句、加速都還來得及套用。
- 配音精簡版（A1）：有設定 condense 時，合成前先把譯文改寫成比較短的口語版本再念；字幕仍顯示完整版。
- 依排隊長度調整語速（A3）：連這句在內排隊幾句，就照 speed_by_queue 念快幾倍。
- 排隊超過 max_queue 句時，丟掉最舊的。
- 「修正上一句」：上一句還沒開始念（排隊中、合成中、已合成等著播）就換成新的譯文；
  已經在念或念過的話，新譯文開頭和上一句相同就只念新增的部分（D1），否則整句重念。
"""
from __future__ import annotations

import threading
import time
from collections import deque
from typing import Callable

import numpy as np

from ..textdiff import added_part
from . import create_tts

DEFAULT_SPEEDS = {2: 1.1, 3: 1.3}


def find_output(name: str) -> int:
    import sounddevice as sd
    for i, d in enumerate(sd.query_devices()):
        if d["name"] == name and d["max_output_channels"] > 0:
            return i
    raise RuntimeError(f"找不到輸出裝置「{name}」（新接的裝置要重開 lt-web 才看得到）")


def speed_for(backlog: int, table: dict | None) -> float:
    """排隊 backlog 句（含這句）時的語速：取 table 裡「句數 ≤ backlog」最大的那一級。"""
    table = {int(n): float(v) for n, v in (DEFAULT_SPEEDS if table is None else table).items()}
    levels = [n for n in table if n <= backlog]
    return table[max(levels)] if levels else 1.0


class Speaker:
    def __init__(self, notify, log):
        self.notify = notify          # notify(dict)：推給網頁
        self.log = log                # log(msg, kind)
        self.cfg: dict = {}
        self.device: str | None = None  # 實際播放的裝置名稱
        self.condense: Callable[[str], str] | None = None  # 翻譯進行中由 server 設定
        self.tts = None
        self.tts_key: tuple | None = None
        self.pending: deque[dict] = deque()   # 還沒合成
        self.synthesizing: dict | None = None  # 合成中
        self.ready: dict | None = None         # 合成好、等著播
        self.playing: dict | None = None       # 播放中
        self.started: dict = {}       # 開始念的句子：id → 整句（D1：修正它時只念新增的部分）
        self.gen = 0                  # clear() 一次就加一；舊世代的句子合成完或播到一半就丟掉
        self.cond = threading.Condition()
        self.tts_lock = threading.Lock()  # 合成、載入、卸載不能同時做
        self.want_load = False
        self.reset_stats()
        threading.Thread(target=self._synth_loop, daemon=True).start()
        threading.Thread(target=self._play_loop, daemon=True).start()

    # ---- 給 server 呼叫 ----
    def configure(self, cfg: dict, device: str) -> None:
        with self.cond:
            self.cfg, self.device = dict(cfg), device

    def preload(self) -> None:
        with self.cond:
            self.want_load = True
            self.cond.notify_all()

    def submit(self, seg_id, text: str, revises=None) -> None:
        with self.cond:
            base = None  # 這句前面已經念過的整句（D1：只念新增的部分）
            if revises is not None:
                for item in self.pending:
                    if item["id"] == revises:
                        self.notify({"type": "tts", "id": revises, "status": "replaced"})
                        speech = self._speech(item["base"], text)
                        if not speech.strip():  # 前面已經念過整句
                            self.pending.remove(item)
                            return
                        item.update(id=seg_id, text=speech, full=text)
                        self.notify({"type": "tts", "id": seg_id, "status": "queued"})
                        return
                # 合成中或已合成、還沒開始播：作廢，新的排到最前面
                for slot in (self.synthesizing, self.ready):
                    if slot is not None and slot["id"] == revises and not slot.get("cancelled"):
                        slot["cancelled"] = True
                        self.notify({"type": "tts", "id": revises, "status": "replaced"})
                        if slot is self.ready:
                            self.ready = None
                        speech = self._speech(slot["base"], text)
                        if speech.strip():
                            self.pending.appendleft({"id": seg_id, "text": speech, "full": text,
                                                     "base": slot["base"], "gen": self.gen})
                            self.notify({"type": "tts", "id": seg_id, "status": "queued"})
                        self.cond.notify_all()
                        return
                # 已經在念或念過：開頭相同就只念新增的部分（沒有新增就不念），開頭被修正過就整句重念
                if revises in self.started:
                    base = self.started[revises]
                    if added_part(base, text) is None:
                        base = None
            speech = self._speech(base, text)
            if not speech.strip():
                return
            self.pending.append({"id": seg_id, "text": speech, "full": text, "base": base, "gen": self.gen})
            self.notify({"type": "tts", "id": seg_id, "status": "queued"})
            while len(self.pending) > self.cfg.get("max_queue", 4):
                old = self.pending.popleft()
                self.stats["dropped"] += 1
                self.notify({"type": "tts", "id": old["id"], "status": "dropped"})
            self.cond.notify_all()

    @staticmethod
    def _speech(base: str | None, full: str) -> str:
        """要念的文字：前面念過 base 時只念新增的部分；開頭和 base 不同就念整句。"""
        if base is None:
            return full
        added = added_part(base, full)
        return full if added is None else added

    def clear(self) -> None:
        """清掉排隊和合成好的句子，並中斷正在念的那句。"""
        with self.cond:
            self.gen += 1
            for item in [*self.pending, self.ready, self.synthesizing]:
                if item is not None and not item.get("cancelled"):
                    item["cancelled"] = True
                    self.notify({"type": "tts", "id": item["id"], "status": "skipped"})
            self.pending.clear()
            self.ready = None
            self.cond.notify_all()

    def reset_stats(self) -> None:
        self.stats = {"done": 0, "dropped": 0, "audio_s": 0.0, "chars": 0, "spoken_chars": 0}

    def summary(self) -> str | None:
        s = self.stats
        if not s["done"] and not s["dropped"]:
            return None
        msg = f"配音：念了 {s['done']} 句（共 {s['audio_s']:.0f}s）、丟掉 {s['dropped']} 句"
        if s["chars"]:
            msg += f"；念的字數是字幕的 {s['spoken_chars'] / s['chars']:.0%}"
        return msg

    def loaded(self) -> str | None:
        return self.tts.name if self.tts else None

    def unload(self) -> str | None:
        with self.tts_lock:
            if self.tts is None:
                return None
            old, self.tts, self.tts_key = self.tts, None, None
            old.unload()
            return old.name

    # ---- 合成執行緒 ----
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

    def _condense(self, item: dict, cfg: dict) -> tuple[str, float]:
        """回傳（要念的文字, 精簡花的秒數）。試聽、重播（id 是字串）不精簡。"""
        text, fn = item["text"], self.condense
        if fn is None or not cfg.get("condense") or isinstance(item["id"], str) \
                or len(text) < cfg.get("condense_min_chars", 20):
            return text, 0.0
        t = time.monotonic()
        try:
            short = fn(text).strip()
        except Exception as e:
            self.log(f"配音精簡失敗，念完整版：{type(e).__name__}: {e}", "warn")
            return text, time.monotonic() - t
        # 改寫得比原文長或變成空的，就念原文
        return (short if 0 < len(short) < len(text) else text), time.monotonic() - t

    def _synth_loop(self) -> None:
        while True:
            with self.cond:
                # 已經有一句合成好在等，就先不合成下一句（排隊的句子還能被修正、丟掉或加速）
                while not self.want_load and (not self.pending or self.ready is not None):
                    self.cond.wait()
                self.want_load = False
                item = self.pending.popleft() if self.pending and self.ready is None else None
                if item is not None:
                    self.synthesizing = item
                    backlog = len(self.pending) + 1
                cfg = dict(self.cfg)
            try:
                if item is None:  # 只是預先載入
                    with self.tts_lock:
                        self._get_tts(cfg)
                    continue
                spoken, t_condense = self._condense(item, cfg)
                speed = speed_for(backlog, cfg.get("speed_by_queue"))
                t = time.monotonic()
                with self.tts_lock:
                    tts = self._get_tts(cfg)
                    audio, rate = tts.synthesize(spoken, speed)
                synth = time.monotonic() - t
                with self.cond:
                    self.synthesizing = None
                    if item.get("cancelled") or item["gen"] != self.gen:
                        continue  # 合成時被修正或清掉了（已經通知過網頁）
                    item.update(audio=audio, rate=rate, speed=speed, synth=round(synth, 2),
                                condense=round(t_condense, 2), spoken=spoken)
                    self.ready = item
                    self.cond.notify_all()
            except Exception as e:
                self.log(f"配音失敗：{type(e).__name__}: {e}", "error")
                with self.cond:
                    self.synthesizing = None
                if item is not None:
                    self.notify({"type": "tts", "id": item["id"], "status": "error"})

    # ---- 播放執行緒 ----
    def _play_loop(self) -> None:
        while True:
            with self.cond:
                while self.ready is None:
                    self.cond.wait()
                item, self.ready = self.ready, None
                self.playing = item
                self.started[item["id"]] = item["full"]
                while len(self.started) > 8:
                    del self.started[next(iter(self.started))]
                device = self.device
                self.cond.notify_all()  # 讓合成執行緒開始準備下一句
            try:
                duration = len(item["audio"]) / item["rate"]
                msg = {"type": "tts", "id": item["id"], "status": "playing", "speed": item["speed"],
                       "synth": item["synth"], "duration": round(duration, 2), "device": device}
                if item["spoken"] != item["text"]:
                    msg.update(spoken=item["spoken"], condense=item["condense"])
                self.notify(msg)
                done = self._play(item["audio"], item["rate"], device, item["gen"])
                if done and not isinstance(item["id"], str):
                    s = self.stats
                    s["done"] += 1
                    s["audio_s"] += duration
                    s["chars"] += len(item["text"])
                    s["spoken_chars"] += len(item["spoken"])
                self.notify({"type": "tts", "id": item["id"], "status": "done" if done else "skipped"})
            except Exception as e:
                self.log(f"配音失敗：{type(e).__name__}: {e}", "error")
                self.notify({"type": "tts", "id": item["id"], "status": "error"})
            finally:
                with self.cond:
                    self.playing = None

    def _play(self, audio: np.ndarray, rate: int, device: str, gen: int) -> bool:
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
                if gen != self.gen:
                    stream.abort()
                    return False
                stream.write(data[i:i + block])
        return True
