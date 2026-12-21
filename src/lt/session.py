"""一次翻譯工作：聲音來源 → 切段 → Pipeline（ASR＋翻譯）→ JSONL 紀錄。CLI 和網頁共用。

用法：
    session = Session(opts, cfg, log)          # 準備聲音來源（下載音訊或檢查錄音裝置）
    summary = session.run(asr, translator, on_segment, stop)   # stop 是 threading.Event，設定後就停
"""
from __future__ import annotations

import itertools
import json
import statistics
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

import yaml

from .pipeline import Clock, MergeConfig, Pipeline, Segment
from .segmenter import Segmenter

ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = ROOT / "config.yaml"

# log(訊息, 種類)；種類：info（一般）、warn（要注意）、start（開始處理）
Log = Callable[[str, str], None]


def load_config(path: Path | str = CONFIG_PATH) -> dict:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


def load_glossary() -> dict[str, str]:
    return yaml.safe_load((ROOT / "glossary.yaml").read_text(encoding="utf-8")) or {}


def asr_config(cfg: dict, lang: str, engine: str | None = None, model: str | None = None) -> dict:
    """取 config 裡這個語言的 ASR 設定；只給 model 時，名稱有 parakeet 就用 parakeet，否則用 mlx_whisper。"""
    asr_cfg = dict(cfg["asr"][lang])
    if model:
        asr_cfg["model"] = model
        asr_cfg["engine"] = "parakeet" if "parakeet" in model.lower() else "mlx_whisper"
    if engine:
        asr_cfg["engine"] = engine
    return asr_cfg


@dataclass
class SessionOptions:
    lang: str
    live: bool = False
    device: str = "BlackHole"     # live 時的輸入裝置名稱（部分符合即可）
    video: str | None = None      # 不是 live 時：YouTube 網址或 ID
    speed: float = 1.0            # 0 表示全速處理
    start: float = 0.0
    duration: float | None = None
    tag: str = ""
    no_merge: bool = False


class Session:
    def __init__(self, opts: SessionOptions, cfg: dict, log: Log | None = None):
        self.opts, self.cfg = opts, cfg
        self.log: Log = log or (lambda msg, kind: None)
        self.out_path: Path | None = None
        if opts.live:
            opts.speed, opts.start = 1.0, 0.0
            self.vid = "live"
            from .live_source import find_input_device
            find_input_device(opts.device)  # 先檢查裝置，免得載完模型才發現（找不到會丟 RuntimeError）
        else:
            from .audio_source import SAMPLE_RATE, load_audio, prepare_audio, video_id
            self.vid = video_id(opts.video or "")
            self.log(f"準備音訊 {self.vid} …", "info")
            self.audio = load_audio(prepare_audio(self.vid))
            if opts.duration:
                self.audio = self.audio[: int((opts.start + opts.duration) * SAMPLE_RATE)]

    def run(self, asr, translator, on_segment: Callable[[Segment], None],
            stop: threading.Event | None = None, on_source: Callable[[Segment], None] | None = None,
            on_partial: Callable[[Segment, str], None] | None = None) -> dict:
        opts, cfg = self.opts, self.cfg
        stop = stop or threading.Event()
        segmenter = Segmenter(**cfg["vad"])

        runs = ROOT / "runs"
        runs.mkdir(exist_ok=True)
        self.out_path = runs / (f"{datetime.now():%Y%m%d-%H%M%S}_{self.vid}_{opts.lang}"
                                f"{'_' + opts.tag if opts.tag else ''}.jsonl")
        out = self.out_path.open("w", encoding="utf-8")
        out.write(json.dumps({"type": "meta", "video": self.vid, "lang": opts.lang, "asr": asr.name,
                              "translate": translator.name, "speed": opts.speed, "start": opts.start,
                              "live_device": opts.device if opts.live else None,
                              "vad": cfg["vad"], "merge": None if opts.no_merge else cfg.get("merge")},
                             ensure_ascii=False) + "\n")

        results: list[Segment] = []

        def handle(s: Segment) -> None:
            results.append(s)
            out.write(json.dumps({"type": "segment", **s.to_dict()}, ensure_ascii=False) + "\n")
            out.flush()
            on_segment(s)

        live_stats: dict = {}
        if opts.live:
            from .live_source import live_chunks
            t_open = time.monotonic()
            source = live_chunks(opts.device, live_stats, stop)
            label = f"即時擷取「{opts.device}」"
        else:
            from .audio_source import paced_chunks
            source = paced_chunks(self.audio, speed=opts.speed, start_s=opts.start)
            label = "全速" if opts.speed <= 0 else f"{opts.speed:g} 倍速"
        chunks = source
        if opts.live:
            # 錄音裝置要等第一次讀取才會打開；第一次用可能會跳出麥克風權限詢問，所以收到聲音才算開始
            self.log("開啟錄音裝置 …（第一次使用時 macOS 可能會詢問麥克風權限，請按允許）", "info")
            first = next(source, None)  # 還沒收到聲音就被停止時是 None
            if first is not None:
                self.log(f"錄音已開始（開啟花了 {time.monotonic() - t_open:.1f}s）", "info")
            chunks = itertools.chain([first] if first else [], source)
        self.log(f"開始（{label}）：{asr.name} → {translator.name}", "start")
        clock = Clock(opts.speed, opts.start)
        if opts.live:
            clock.t0 = live_stats.get("t_first", clock.t0)  # 從第一塊聲音到達的時間開始算落後
        merge = MergeConfig(**cfg.get("merge", {"enabled": False}))
        if opts.no_merge:
            merge.enabled = False
        pipe = Pipeline(asr, translator, opts.lang, clock, handle,
                        cfg["translate"].get("context_sentences", 3), merge, on_source, on_partial)
        t_begin = time.monotonic()
        pos, warned = opts.start, False
        try:
            for pos, chunk in chunks:
                if seg := segmenter.feed(pos, chunk):
                    pipe.submit(seg)
                if stop.is_set():
                    break
                if opts.live:
                    if not warned and pos > 5 and live_stats.get("peak", 0) < 1e-4:
                        warned = True
                        self.log("5 秒內沒收到任何聲音：確認影片在播放，而且系統的聲音輸出是"
                                 "「多重輸出裝置」（含 BlackHole）", "warn")
                    if opts.duration and pos >= opts.duration:
                        break
            if seg := segmenter.flush(pos):
                pipe.submit(seg)
        except KeyboardInterrupt:
            self.log("中斷，處理完排隊中的片段 …", "info")
        finally:
            source.close()  # live 時會關掉錄音裝置
        pipe.close()

        kept = [s for s in results if not s.dropped]
        summary = {"type": "summary", "segments": len(results), "dropped": len(results) - len(kept),
                   "wall_s": round(time.monotonic() - t_begin, 1)}
        if kept:
            summary["asr_avg_s"] = round(statistics.mean(s.timing["asr"] for s in kept), 2)
            summary["translate_avg_s"] = round(statistics.mean(s.timing["translate"] for s in kept), 2)
            lags = [s.lag for s in kept if s.lag is not None]
            if lags:
                summary["lag_avg_s"] = round(statistics.mean(lags), 2)
                summary["lag_max_s"] = round(max(lags), 2)
        out.write(json.dumps(summary, ensure_ascii=False) + "\n")
        out.close()
        return summary
