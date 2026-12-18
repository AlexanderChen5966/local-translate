"""執行紀錄轉 SRT：uv run python scripts/to_srt.py runs/a.jsonl [runs/b.jsonl …] [--bilingual]

輸出到同一個資料夾、同檔名的 .srt（--bilingual 時是 .bilingual.srt，每條字幕下面多一行原文）。
被「修正上一句」取代掉的句子、略過的片段不輸出。
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from lt.srt import kept_segments, read_log, to_srt  # noqa: E402


def main() -> None:
    p = argparse.ArgumentParser(description="執行紀錄（JSONL）轉 SRT 字幕")
    p.add_argument("logs", nargs="+", type=Path)
    p.add_argument("--bilingual", action="store_true", help="每條字幕下面多一行原文")
    args = p.parse_args()
    for log in args.logs:
        lines = read_log(log)
        out = log.with_suffix(".bilingual.srt" if args.bilingual else ".srt")
        out.write_text(to_srt(lines, args.bilingual), encoding="utf-8")
        print(f"{out}（{len(kept_segments(lines))} 條）")


if __name__ == "__main__":
    main()
