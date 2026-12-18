"""配音佇列跑分：照一份 runs/*.jsonl 當時翻好每一句的時間送進配音佇列，看配音跟不跟得上。

真的合成（Kokoro／say），播放改成等待同樣長的時間（不出聲），所以不用接耳機。
用 config.yaml 的 tts 設定；--no-condense 關掉配音精簡版，--rev 改用某個 commit 的 speaker.py 比較。

    uv run python scripts/bench_tts_queue.py runs/xxx_en.jsonl
    uv run python scripts/bench_tts_queue.py runs/xxx_en.jsonl --no-condense
    uv run python scripts/bench_tts_queue.py runs/xxx_en.jsonl --rev 6d9ee47   # 改之前的版本

注意：這裡翻譯已經做完，精簡版的請求不會和字幕翻譯搶 Ollama；實際使用時會再慢一點。
"""
from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from lt.session import load_config  # noqa: E402


def load_speaker_module(rev: str | None):
    if rev is None:
        from lt.tts import speaker
        return speaker
    src = subprocess.run(["git", "show", f"{rev}:src/lt/tts/speaker.py"], cwd=ROOT,
                         capture_output=True, text=True, check=True).stdout
    mod = types.ModuleType("lt.tts.speaker_old")
    mod.__package__ = "lt.tts"
    exec(compile(src, f"{rev}:speaker.py", "exec"), mod.__dict__)
    return mod


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("run", help="runs/ 底下的 JSONL")
    p.add_argument("--no-condense", action="store_true")
    p.add_argument("--rev", help="用這個 commit 的 speaker.py")
    p.add_argument("--duration", type=float, help="只跑影片前幾秒")
    args = p.parse_args()

    lines = [json.loads(l) for l in Path(args.run).read_text(encoding="utf-8").splitlines()]
    meta = lines[0]
    segs = [s for s in lines if s["type"] == "segment" and not s.get("dropped") and s["target"].strip()]
    if args.duration:
        segs = [s for s in segs if s["end"] <= args.duration]
    cfg = load_config()
    tts_cfg = dict(cfg["tts"])
    if args.no_condense:
        tts_cfg["condense"] = False

    mod = load_speaker_module(args.rev)
    events: list[tuple[float, dict]] = []
    t0 = [0.0]

    def notify(m: dict) -> None:
        events.append((time.monotonic() - t0[0], m))

    def fake_play(self, audio, rate, device, *_):
        time.sleep(len(audio) / rate)
        return True

    mod.Speaker._play = fake_play
    spk = mod.Speaker(notify, lambda msg, kind="info": print(f"  [{kind}] {msg}", flush=True))
    spk.configure(tts_cfg, "bench")
    if tts_cfg.get("condense") and args.rev is None:
        from lt.translate import create_translator
        spk.condense = create_translator(cfg["translate"], meta["lang"], {}).condense
    # 先載入 TTS，再開始計時
    done_loading = threading.Event()
    spk.log = lambda msg, kind="info": (print(f"  [{kind}] {msg}", flush=True),
                                        "已載入" in msg and done_loading.set())
    spk.preload()
    done_loading.wait(120)

    label = f"{'rev ' + args.rev if args.rev else '目前版本'}" + \
            ("" if args.rev else f"，精簡 {'開' if tts_cfg.get('condense') else '關'}")
    print(f"{Path(args.run).name}：{len(segs)} 句、影片 {segs[-1]['end']:.0f}s（{label}）", flush=True)

    t0[0] = time.monotonic()
    ready_at = {}
    for s in segs:  # 這句當時翻好的時間＝影片中講完的時間＋當時的落後
        at = s["end"] + (s.get("lag") or 0)
        time.sleep(max(0.0, at - (time.monotonic() - t0[0])))
        ready_at[s["id"]] = at
        spk.submit(s["id"], s["target"], s.get("revises"))
    # 等佇列清空
    last_ev = time.monotonic()
    while True:
        time.sleep(0.5)
        n = len(events)
        busy = any(m["status"] in ("queued", "playing") for _, m in _latest(events).values())
        if not busy and time.monotonic() - last_ev > 2:
            break
        if n != len(events):
            last_ev = time.monotonic()

    latest = _latest(events)
    by_id = {s["id"]: s for s in segs}
    starts = {m["id"]: (t, m) for t, m in events if m["status"] == "playing"}
    played = [i for i, (_, m) in latest.items() if m["status"] == "done"]
    dropped = [i for i, (_, m) in latest.items() if m["status"] == "dropped"]
    behind = [starts[i][0] - by_id[i]["end"] for i in played]  # 開始念的時間 − 影片中講完的時間
    audio = sum(starts[i][1]["duration"] for i in played)
    chars = sum(len(by_id[i]["target"]) for i in played)
    spoken = sum(len(starts[i][1].get("spoken", by_id[i]["target"])) for i in played)
    speeds = [starts[i][1]["speed"] for i in played]
    last_end = max(t for t, m in events if m["status"] == "done")
    print(f"  念了 {len(played)} 句、丟掉 {len(dropped)} 句；語音共 {audio:.0f}s")
    print(f"  配音比原音晚：平均 {statistics.mean(behind):.1f}s、最多 {max(behind):.1f}s；"
          f"最後一句念完時影片已經過 {last_end - segs[-1]['end']:.1f}s")
    print(f"  念的字數 {spoken}／字幕 {chars}（{spoken / chars:.0%}）；加速的句數 "
          f"{sum(1 for v in speeds if v != 1)}（{', '.join(f'{v:g}' for v in sorted(set(speeds)))} 倍）")
    if any("condense" in starts[i][1] for i in played):
        cs = [starts[i][1]["condense"] for i in played if "condense" in starts[i][1]]
        print(f"  精簡 {len(cs)} 句，每句平均 {statistics.mean(cs):.2f}s")


def _latest(events):
    out = {}
    for t, m in events:
        out[m["id"]] = (t, m)
    return out


if __name__ == "__main__":
    main()
