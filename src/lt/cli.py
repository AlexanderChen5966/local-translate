"""第一階段入口：
lt-cli <YouTube 網址或 ID> --lang ja   下載影片聲音，模擬即時播放
lt-cli --live --lang en                即時擷取電腦正在播放的聲音（BlackHole）"""
from __future__ import annotations

import argparse
import sys
import warnings
from pathlib import Path

import httpx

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

    from .session import Session, SessionOptions, asr_config, load_config, load_glossary

    cfg = load_config(args.config)
    asr_cfg = asr_config(cfg, args.lang, args.asr_engine, args.asr_model)
    opts = SessionOptions(lang=args.lang, live=args.live, device=args.device, video=args.video,
                          speed=args.speed, start=args.start, duration=args.duration,
                          tag=args.tag, no_merge=args.no_merge)

    def log(msg: str, kind: str) -> None:
        if kind == "start":
            stop_hint = "，按 Ctrl+C 停止" if args.live else ""
            print(f"{YELLOW}{msg}{stop_hint}{RESET}\n", file=sys.stderr)
        else:
            print(f"{YELLOW if kind == 'warn' else DIM}{msg}{RESET}", file=sys.stderr)

    try:
        session = Session(opts, cfg, log)
    except RuntimeError as e:  # 找不到錄音裝置
        sys.exit(f"{YELLOW}{e}{RESET}")

    from .asr import create_asr
    from .pipeline import Segment
    from .translate import create_translator

    print(f"{DIM}載入模型 …{RESET}", file=sys.stderr)
    asr = create_asr(asr_cfg)
    try:
        translator = create_translator(cfg["translate"], args.lang, load_glossary())
    except httpx.ConnectError:
        sys.exit(f"{YELLOW}連不到 Ollama（{cfg['translate'].get('host')}）：請先打開 Ollama App，"
                 f"或另開終端機執行 ollama serve{RESET}")

    def on_segment(s: Segment) -> None:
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

    summary = session.run(asr, translator, on_segment)
    out_path = session.out_path
    kept = summary["segments"] - summary["dropped"]

    print(f"\n{YELLOW}完成：{summary['segments']} 段（略過 {summary['dropped']}）"
          + (f"／平均辨識 {summary['asr_avg_s']}s／平均翻譯 {summary['translate_avg_s']}s" if kept else "")
          + (f"／平均落後 {summary['lag_avg_s']}s、最多 {summary['lag_max_s']}s" if "lag_avg_s" in summary else "")
          + f"{RESET}\n{DIM}紀錄：{out_path}{RESET}", file=sys.stderr)


if __name__ == "__main__":
    main()
