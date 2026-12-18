"""把執行紀錄（runs/*.jsonl）轉成 SRT 字幕。

- 被「修正上一句」取代掉的句子、略過（dropped）的片段不輸出。
- 時間是從開始翻譯算起；即時擷取（--live）的紀錄要從按下「開始」那一刻對齊影片。
"""
from __future__ import annotations

import json
from pathlib import Path


def kept_segments(lines: list[dict]) -> list[dict]:
    segs = [d for d in lines if d.get("type") == "segment"]
    replaced = {d["revises"] for d in segs if d.get("revises") is not None}
    kept = [d for d in segs if d["id"] not in replaced and not d.get("dropped") and d.get("target")]
    return sorted(kept, key=lambda d: d["start"])


def _ts(sec: float) -> str:
    ms = round(max(sec, 0) * 1000)
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def to_srt(lines: list[dict], bilingual: bool = False) -> str:
    """bilingual=True 時每條字幕下面多一行原文。"""
    blocks = []
    for n, d in enumerate(kept_segments(lines), 1):
        end = max(d["end"], d["start"] + 0.5)
        text = d["target"].strip()
        if bilingual and d.get("source"):
            text += "\n" + d["source"].strip()
        blocks.append(f"{n}\n{_ts(d['start'])} --> {_ts(end)}\n{text}\n")
    return "\n".join(blocks)


def read_log(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]
