"""把 聲音 → 切段 → ASR → 翻譯 串起來。切段在主執行緒，ASR＋翻譯在背景執行緒，避免卡住送聲音。"""
from __future__ import annotations

import queue
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass, field
from typing import Callable

from .asr import ASR
from .segmenter import AudioSegment
from .translate import Translator


@dataclass
class Segment:
    id: int
    start: float
    end: float
    lang: str
    source: str
    target: str = ""
    forced: bool = False
    dropped: str | None = None
    notes: list[str] = field(default_factory=list)
    timing: dict[str, float] = field(default_factory=dict)
    lag: float | None = None   # 處理完的時間 − 這段在影片中播完的時間（秒）
    backlog: int = 0           # 處理這段時，還有幾段在排隊
    revises: int | None = None  # 不是 None 時：這句是把前一句（這個 id）和新的一段合起來重翻，要取代它

    def to_dict(self) -> dict:
        return asdict(self)


class Clock:
    """把影片時間換算成牆上時間。speed=0（全速）時沒有意義，lag 會是 None。"""

    def __init__(self, speed: float, start_s: float):
        self.speed, self.start_s, self.t0 = speed, start_s, time.monotonic()

    def lag(self, video_time: float) -> float | None:
        if self.speed <= 0:
            return None
        return time.monotonic() - (self.t0 + (video_time - self.start_s) / self.speed)


@dataclass
class MergeConfig:
    """前一段看起來沒講完（或英文下一段用小寫開頭）時，把兩段合起來重翻，取代前一句的譯文。

    每段還是一到就翻（不讓字幕變慢）；合併時不另外翻下一段，所以翻譯次數不會增加。
    """
    enabled: bool = True
    max_segments: int = 3         # 最多合併幾段
    max_duration_s: float = 15.0  # 合併後最長幾秒
    max_gap_s: float = 3.0        # 兩段之間停頓超過這麼久，就當成不同句子
    short_s: float = 2.5          # 比這個短的片段……
    short_words: int = 6          # ……而且字數很少，就算有句號也當成沒講完（常是半句）
    short_chars: int = 12         # 日文用字元數
    follow: bool = False          # 接著上一句講、但超過合併上限時，只翻新的一段，告訴模型它接在上一句後面
                                  # （C3 實測 qwen3:8b 好壞參半：會翻錯語序、亂加連接詞，所以預設關掉）


END_MARKS = (".", "?", "!", "。", "？", "！", "」", "』", '"')


# 日文句子講完時常見的最後一個字（です／ます／た／だ／か／ね／よ／ません／でしょう／ください／ない）
JA_FINAL_CHARS = set("すただかねよんうい")
# 最後一個字雖然在上面，但其實是接下一句的說法（〜たほか、〜たため、〜ないで）
JA_CONTINUE = ("ほか", "ため", "ないで", "ので", "けど", "ものの")


def looks_incomplete(text: str, duration: float, lang: str, cfg: MergeConfig) -> bool:
    t = text.rstrip()
    if not t:
        return False
    if lang == "ja":
        # Parakeet 每段結尾都加「。」，看不出有沒有講完；改看「。」前面的字：
        # 「〜で。」「〜に。」「〜ず。」「〜など。」或名詞結尾，多半是句子被切開
        core = t.rstrip("。！？!?」』 ")
        if core and (core[-1] not in JA_FINAL_CHARS or core.endswith(JA_CONTINUE)):
            return True
    if t.endswith(("...", "…")):  # Whisper 在句子被切斷時常加刪節號
        return True
    if not t.endswith(END_MARKS):  # 沒有句尾標點（包括日文以「、」結尾）
        return True
    if duration < cfg.short_s:
        size = len(t.split()) if lang == "en" else len(t)
        return size <= (cfg.short_words if lang == "en" else cfg.short_chars)
    return False


def looks_foreign_ja(text: str, duration: float) -> bool:
    """日文模型聽到外語時，常輸出一長串片假名，或在很長的片段裡只認出幾個字。"""
    core = [c for c in text if c.strip() and c not in "。、！？!?「」『』・ー"]
    if not core:
        return False
    is_kata = ["\u30a0" <= c <= "\u30ff" for c in core]
    longest = run = 0
    for k in is_kata:
        run = run + 1 if k else 0
        longest = max(longest, run)
    # 片假名連續很長一串，或幾乎全是片假名（地名多的正常句子約 6 成，不會被擋）
    if longest >= 12 or (len(core) >= 8 and sum(is_kata) / len(core) >= 0.75):
        return True  # 例：デセスダルウェアラットストーデンスダイ
    if duration >= 1.5 and len(core) / duration < 2.5:
        return True  # 例：2.9 秒只聽出「帰らん」（日文正常每秒 5 字以上）
    return False


def join_texts(texts: list[str], lang: str) -> str:
    parts = [t.rstrip() for t in texts]
    parts = [p[:-3].rstrip() if p.endswith("...") else p.rstrip("…") for p in parts[:-1]] + parts[-1:]
    if lang == "ja":
        # 前面幾段是沒講完才合併的，結尾的「。」是 Parakeet 自己加的；換成「、」才不會被當成兩句，
        # 也不會讓兩段黏在一起（「ご遺族視聴者の皆様に」會被讀成一個名詞）
        return "".join([p.rstrip("。、") + "、" for p in parts[:-1]] + parts[-1:])
    return " ".join(parts)


@dataclass
class _Part:
    seg: AudioSegment
    text: str


class Pipeline:
    def __init__(self, asr: ASR, translator: Translator, lang: str, clock: Clock,
                 on_segment: Callable[[Segment], None], context_sentences: int = 3,
                 merge: MergeConfig | None = None, on_source: Callable[[Segment], None] | None = None,
                 on_partial: Callable[[Segment, str], None] | None = None):
        self.asr, self.translator, self.lang, self.clock = asr, translator, lang, clock
        self.on_segment = on_segment
        self.on_source = on_source  # 先顯示原文（D3）：辨識完、翻譯前呼叫，target 還是空的
        self.on_partial = on_partial  # 譯文逐字出現（D4）：翻譯中不時呼叫，帶目前翻到的譯文
        self.merge = merge or MergeConfig(enabled=False)
        self.context: deque[tuple[str, str]] = deque(maxlen=context_sentences)
        self.q: queue.Queue[AudioSegment | None] = queue.Queue()
        self.last_group: list[_Part] = []  # 上一句字幕包含的片段
        self.last_id: int | None = None     # 上一句字幕的 id
        self.last_incomplete = False         # 上一句看起來沒講完
        self.next_id = 0
        self.worker = threading.Thread(target=self._run, daemon=True)
        self.worker.start()

    def submit(self, seg: AudioSegment) -> None:
        self.q.put(seg)

    def close(self) -> None:
        self.q.put(None)
        self.worker.join()

    def _run(self) -> None:
        while (seg := self.q.get()) is not None:
            try:
                self._process(seg)
            except Exception as e:  # 單段出錯就記下來繼續，不讓背景執行緒整個停掉
                self.last_group, self.last_id = [], None
                self._emit(Segment(self.next_id, round(seg.start, 2), round(seg.end, 2), self.lang, "",
                                   dropped=f"error:{type(e).__name__}: {e}"))

    def _emit(self, out: Segment) -> None:
        self.next_id += 1
        self.on_segment(out)

    def _follows(self, seg: AudioSegment, text: str) -> bool:
        """這段接著上一句講：上一句沒講完，或英文新的一段用小寫開頭，而且中間沒有停太久。"""
        g = self.last_group
        # 英文新的一段用小寫開頭，表示接著上一句講（Whisper 常在切點加句號，光看上一句看不出來）
        continues = self.lang == "en" and text[:1].islower()
        return (self.merge.enabled and bool(g) and (self.last_incomplete or continues)
                and seg.start - g[-1].seg.end <= self.merge.max_gap_s)

    def _can_merge(self, seg: AudioSegment, text: str) -> bool:
        m, g = self.merge, self.last_group
        return (self._follows(seg, text) and len(g) < m.max_segments
                and seg.end - g[0].seg.start <= m.max_duration_s)

    def _process(self, seg: AudioSegment) -> None:
        out = Segment(self.next_id, round(seg.start, 2), round(seg.end, 2), self.lang, "",
                      forced=seg.forced, backlog=self.q.qsize())
        t = time.monotonic()
        r = self.asr.transcribe(seg.audio, self.lang)
        out.timing["asr"] = round(time.monotonic() - t, 2)
        out.source, out.dropped = r.text, r.dropped
        if not out.dropped and self.lang == "ja" and looks_foreign_ja(r.text, seg.end - seg.start):
            out.dropped = "foreign?"  # 像是外語（受訪者講當地語言），不翻譯，也不跟前後合併
        if out.dropped:
            out.lag = self._lag(seg.end)
            self.last_group, self.last_id = [], None
            self._emit(out)
            return

        previous = follows = None
        if self._can_merge(seg, r.text):
            # 前一句沒講完：合起來重翻，取代前一句（上下文裡前一句的譯文也換掉）
            group = self.last_group + [_Part(seg, r.text)]
            out.start = round(group[0].seg.start, 2)
            out.source = join_texts([p.text for p in group], self.lang)
            out.revises = self.last_id
            out.notes.append(f"merged:{len(group)}")
            if self.context:
                previous = self.context.pop()[1]  # 前半段上一次的譯文，給模型參考
        else:
            group = [_Part(seg, r.text)]
            if self.merge.follow and self.context and self._follows(seg, r.text):
                # 接著上一句講，但已經到合併上限：不重翻上一句，只翻這段，告訴模型它接在上一句後面
                follows = self.context[-1]
                out.notes.append("follows")

        if self.on_source:
            self.on_source(out)
        incomplete = looks_incomplete(r.text, seg.end - seg.start, self.lang, self.merge)
        t = time.monotonic()
        partial = None
        if self.on_partial:
            def partial(text: str) -> None:
                out.timing.setdefault("first", round(time.monotonic() - t, 2))  # 第一次有譯文的時間
                self.on_partial(out, text)
        tr = self.translator.translate(out.source, list(self.context), previous, follows, incomplete,
                                       on_partial=partial)
        out.timing["translate"] = round(time.monotonic() - t, 2)
        out.target = tr.text
        out.notes += tr.notes
        self.context.append((out.source, out.target))
        out.lag = self._lag(seg.end)

        self.last_group, self.last_id = group, out.id
        self.last_incomplete = incomplete
        self._emit(out)

    def _lag(self, video_time: float) -> float | None:
        lag = self.clock.lag(video_time)
        return None if lag is None else round(lag, 2)
