"""用 silero-vad 偵測人聲，在停頓處切出一段一段的語音。"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass

import numpy as np
import torch
from silero_vad import load_silero_vad

from .audio_source import SAMPLE_RATE


@dataclass
class AudioSegment:
    start: float          # 在影片中的開始秒數
    end: float            # 在影片中的結束秒數
    audio: np.ndarray
    forced: bool = False  # True 表示太長被強制切開，不是自然停頓


class Segmenter:
    def __init__(self, threshold: float = 0.5, min_silence_ms: int = 500,
                 min_segment_s: float = 1.0, max_segment_s: float = 10.0, pad_ms: int = 200,
                 long_segment_s: float = 6.0, long_silence_ms: int = 200, dip_prob: float = 0.0):
        torch.set_num_threads(1)
        self.model = load_silero_vad()
        self.threshold = threshold
        self.min_silence_s = min_silence_ms / 1000
        self.min_segment_s = min_segment_s
        self.max_segment_s = max_segment_s
        self.pad_s = pad_ms / 1000
        # 一段已經很長時，短一點的停頓也可以切（新聞主播停頓很短）
        self.long_segment_s = long_segment_s
        self.long_silence_s = long_silence_ms / 1000
        # 一段已經很長時，人聲機率掉到這個值以下（通常是字詞之間的空隙）就直接切；0 表示不用
        self.dip_prob = dip_prob
        self.reset()

    def reset(self) -> None:
        self.model.reset_states()
        self.pre: deque[tuple[float, np.ndarray]] = deque()  # 說話前的聲音，用來補開頭
        self.buf: list[np.ndarray] = []
        self.probs: list[float] = []
        self.start: float | None = None
        self.silence_s = 0.0

    def feed(self, pos: float, chunk: np.ndarray) -> AudioSegment | None:
        """送進一小塊聲音（512 個取樣）；一段話結束時回傳該段，否則回傳 None。"""
        dur = len(chunk) / SAMPLE_RATE
        prob = self.model(torch.from_numpy(chunk), SAMPLE_RATE).item()

        if self.start is None:
            self.pre.append((pos, chunk))
            while len(self.pre) * dur > self.pad_s:
                self.pre.popleft()
            if prob >= self.threshold:
                self.start = self.pre[0][0]
                self.buf = [c for _, c in self.pre]
                self.probs = [0.0] * (len(self.buf) - 1) + [prob]
                self.pre.clear()
                self.silence_s = 0.0
            return None

        self.buf.append(chunk)
        self.probs.append(prob)
        end = pos + dur
        # 說話中用較低的門檻判斷「還在說」，避免句尾小聲就被切掉
        self.silence_s = 0.0 if prob >= self.threshold - 0.15 else self.silence_s + dur

        is_long = end - self.start >= self.long_segment_s
        if is_long and prob < self.dip_prob:
            return self._emit(end, forced=False)
        need = self.long_silence_s if is_long else self.min_silence_s
        if self.silence_s >= need:
            # 只保留停頓的前 pad_ms，其餘丟掉
            drop = int((self.silence_s - self.pad_s) / dur)
            if drop > 0:
                del self.buf[-drop:]
                end -= drop * dur
            return self._emit(end, forced=False)
        if end - self.start >= self.max_segment_s:
            return self._force_cut(dur)
        return None

    def _force_cut(self, dur: float) -> AudioSegment | None:
        """太長了：在後半段找人聲機率最低的位置切（最可能是字詞之間），剩下的留給下一段。"""
        half = len(self.buf) // 2
        cut = half + int(np.argmin(self.probs[half:])) + 1
        rest_buf, rest_probs = self.buf[cut:], self.probs[cut:]
        self.buf, self.probs = self.buf[:cut], self.probs[:cut]
        cut_time = self.start + cut * dur
        seg = self._emit(cut_time, forced=True)
        self.start, self.buf, self.probs = cut_time, rest_buf, rest_probs
        return seg

    def flush(self, end: float) -> AudioSegment | None:
        return self._emit(end, forced=False) if self.start is not None else None

    def _emit(self, end: float, forced: bool) -> AudioSegment | None:
        start, audio = self.start, np.concatenate(self.buf)
        self.start, self.buf, self.probs, self.silence_s = None, [], [], 0.0
        if end - start < self.min_segment_s:
            return None
        return AudioSegment(start, end, audio, forced)
