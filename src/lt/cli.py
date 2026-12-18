"""第一階段入口：
lt-cli <YouTube 網址或 ID> --lang ja   下載影片聲音，模擬即時播放
lt-cli --live --lang en                即時擷取電腦正在播放的聲音（BlackHole）"""
from __future__ import annotations

import argparse
import itertools
import json
import statistics
import sys
import time
import warnings
from datetime import datetime
from pathlib import Path

import httpx
import yaml

warnings.filterwarnings("ignore", category=FutureWarning)

ROOT = Path(__file__).resolve().parents[2]

DIM, CYAN, YELLOW, RESET = "\033[2m", "\033[36m", "\033[33m", "\033[0m"


def fmt_time(s: float) -> str:
    return f"{int(s // 60):02d}:{s % 60:04.1f}"


def main() -> None:
    p = argparse.ArgumentParser(description="YouTube 語音 → Whisper → Ollama 翻譯（模擬即時）")
    p.add_argument("video", nargs="?", help="YouTube 網址或影片 ID（用 --live 時不用給）")
    p.add_argument("--live", action="store_true", help="即時擷取電腦正在播放的聲音（需要 BlackHole）")
    p.add_argument("--device", default="BlackHole", help="--live 時的輸入裝置名稱（部分符合即可）")
    p.add_argument("--lang", required=True, choices=["en", "ja"], help="影片語言")
    p.add_argument("--speed", type=float, default=1.0, help="播放速度；0 表示全速處理（不模擬即時）")
    p.add_argument("--start", type=float, default=0.0, help="從第幾秒開始")
    p.add_argument("--duration", type=float, help="只處理幾秒（測試用；--live 時表示錄幾秒就停）")
    p.add_argument("--config", default=str(ROOT / "config.yaml"))
    p.add_argument("--asr-engine", choices=["mlx_whisper", "parakeet"],
                   help="覆寫 config 的 ASR 引擎；只給 --asr-model 時，名稱有 parakeet 就用 parakeet，否則用 mlx_whisper")
    p.add_argument("--asr-model", help="覆寫 config 的 ASR 模型（Hugging Face repo）")
    p.add_argument("--tag", default="", help="加在紀錄檔名後面，方便比較時辨認")
    p.add_argument("--no-merge", action="store_true", help="不合併沒講完的句子（每段切完就翻）")
    args = p.parse_args()
    if bool(args.video) == args.live:
        p.error("請給 YouTube 網址，或用 --live（兩者擇一）")
    if args.live:
        args.speed, args.start = 1.0, 0.0

    cfg = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    asr_cfg = dict(cfg["asr"][args.lang])
    if args.asr_model:
        asr_cfg["model"] = args.asr_model
        asr_cfg["engine"] = "parakeet" if "parakeet" in args.asr_model.lower() else "mlx_whisper"
    if args.asr_engine:
        asr_cfg["engine"] = args.asr_engine
    glossary = yaml.safe_load((ROOT / "glossary.yaml").read_text(encoding="utf-8")) or {}

    from .asr import create_asr
    from .audio_source import SAMPLE_RATE, load_audio, paced_chunks, prepare_audio, video_id
    from .pipeline import Clock, MergeConfig, Pipeline, Segment
    from .segmenter import Segmenter
    from .translate import create_translator

    if args.live:
        vid = "live"
        from .live_source import find_input_device
        try:
            find_input_device(args.device)  # 先檢查裝置，免得載完模型才發現
        except RuntimeError as e:
            sys.exit(f"{YELLOW}{e}{RESET}")
    else:
        vid = video_id(args.video)
        print(f"{DIM}準備音訊 {vid} …{RESET}", file=sys.stderr)
        audio = load_audio(prepare_audio(vid))
        if args.duration:
            audio = audio[: int((args.start + args.duration) * SAMPLE_RATE)]

    print(f"{DIM}載入模型 …{RESET}", file=sys.stderr)
    asr = create_asr(asr_cfg)
    try:
        translator = create_translator(cfg["translate"], args.lang, glossary)
    except httpx.ConnectError:
        sys.exit(f"{YELLOW}連不到 Ollama（{cfg['translate'].get('host')}）：請先打開 Ollama App，"
                 f"或另開終端機執行 ollama serve{RESET}")
    segmenter = Segmenter(**cfg["vad"])

    runs = ROOT / "runs"
    runs.mkdir(exist_ok=True)
    out_path = runs / f"{datetime.now():%Y%m%d-%H%M%S}_{vid}_{args.lang}{'_' + args.tag if args.tag else ''}.jsonl"
    out = out_path.open("w", encoding="utf-8")
    out.write(json.dumps({"type": "meta", "video": vid, "lang": args.lang, "asr": asr.name,
                          "translate": translator.name, "speed": args.speed, "start": args.start,
                          "live_device": args.device if args.live else None,
                          "vad": cfg["vad"], "merge": None if args.no_merge else cfg.get("merge")},
                         ensure_ascii=False) + "\n")

    results: list[Segment] = []

    def on_segment(s: Segment) -> None:
        results.append(s)
        out.write(json.dumps({"type": "segment", **s.to_dict()}, ensure_ascii=False) + "\n")
        out.flush()
        head = f"{DIM}[{fmt_time(s.start)}–{fmt_time(s.end)}]{'✂' if s.forced else ''}{RESET}"
        if s.dropped:
            print(f"{head} {DIM}（略過：{s.dropped}）{s.source}{RESET}", flush=True)
            return
        t = s.timing
        lag = f" / 落後 {s.lag:.1f}s" if s.lag is not None else ""
        queue_info = f" / 排隊 {s.backlog}" if s.backlog else ""
        if s.revises is not None:
            head = f"{YELLOW}↻ 修正上一句{RESET} " + head
        print(f"{head} {s.source}\n  {CYAN}→ {s.target}{RESET}"
              f"  {DIM}(辨識 {t['asr']:.2f}s / 翻譯 {t['translate']:.2f}s{lag}{queue_info}){RESET}", flush=True)

    live_stats: dict = {}
    if args.live:
        from .live_source import live_chunks
        t_open = time.monotonic()
        chunks = live_chunks(args.device, live_stats)
        label = f"即時擷取「{args.device}」，按 Ctrl+C 停止"
    else:
        chunks = paced_chunks(audio, speed=args.speed, start_s=args.start)
        label = "全速" if args.speed <= 0 else f"{args.speed:g} 倍速"
    if args.live:
        # 錄音裝置要等第一次讀取才會打開；第一次用可能會跳出麥克風權限詢問，所以收到聲音才算開始
        print(f"{DIM}開啟錄音裝置 …（第一次使用時 macOS 可能會詢問麥克風權限，請按允許）{RESET}", file=sys.stderr)
        first_pos, first_chunk = next(chunks)
        print(f"{DIM}錄音已開始（開啟花了 {time.monotonic() - t_open:.1f}s）{RESET}", file=sys.stderr)
        chunks = itertools.chain([(first_pos, first_chunk)], chunks)
    print(f"{YELLOW}開始（{label}）：{asr.name} → {translator.name}{RESET}\n", file=sys.stderr)
    clock = Clock(args.speed, args.start)
    if args.live:
        clock.t0 = live_stats["t_first"]  # 從第一塊聲音到達的時間開始算落後
    merge = MergeConfig(**cfg.get("merge", {"enabled": False}))
    if args.no_merge:
        merge.enabled = False
    pipe = Pipeline(asr, translator, args.lang, clock, on_segment,
                    cfg["translate"].get("context_sentences", 3), merge)
    t_begin = time.monotonic()
    pos, warned = args.start, False
    try:
        for pos, chunk in chunks:
            if seg := segmenter.feed(pos, chunk):
                pipe.submit(seg)
            if args.live:
                if not warned and pos > 5 and live_stats.get("peak", 0) < 1e-4:
                    warned = True
                    print(f"{YELLOW}5 秒內沒收到任何聲音：確認影片在播放，而且系統的聲音輸出是"
                          f"「多重輸出裝置」（含 BlackHole）{RESET}", file=sys.stderr)
                if args.duration and pos >= args.duration:
                    break
        if seg := segmenter.flush(pos):
            pipe.submit(seg)
    except KeyboardInterrupt:
        print(f"\n{DIM}中斷，處理完排隊中的片段 …{RESET}", file=sys.stderr)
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

    print(f"\n{YELLOW}完成：{summary['segments']} 段（略過 {summary['dropped']}）"
          + (f"／平均辨識 {summary['asr_avg_s']}s／平均翻譯 {summary['translate_avg_s']}s" if kept else "")
          + (f"／平均落後 {summary['lag_avg_s']}s、最多 {summary['lag_max_s']}s" if "lag_avg_s" in summary else "")
          + f"{RESET}\n{DIM}紀錄：{out_path}{RESET}", file=sys.stderr)


if __name__ == "__main__":
    main()
