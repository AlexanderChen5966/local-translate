"""比較 TTS：uv run python scripts/compare_tts.py runs/a.jsonl [runs/b.jsonl …] [--voices kokoro:zf_001,say:Meijia] [-n 8]

從執行紀錄拿譯文（被「修正上一句」取代掉的不算），每個聲音都念一遍，量：
- 合成速度：念 1 秒要花多少秒合成（越小越好；超過 1 就追不上）
- 語速：每秒念幾個字（太慢配音會越排越長）
- 聽不聽得懂：用 Whisper 把念出來的聲音再轉回文字，和原文比字錯率（CER，越低越好）
念出來的 WAV 存在 runs/tts-compare/<時間>/<聲音>/，自己聽音質。
"""
import argparse
import json
import re
import sys
import time
import warnings
from datetime import datetime
from pathlib import Path

import cn2an
import numpy as np
import soundfile as sf
import soxr
from opencc import OpenCC

warnings.filterwarnings("ignore")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from lt.tts import create_tts  # noqa: E402

DEFAULT = "kokoro:zf_xiaobei,kokoro:zm_yunjian,kokoro:zf_001,kokoro:zm_010,say:Meijia"
t2s = OpenCC("t2s")


def texts_from(paths, n):
    out = []
    for path in paths:
        segs = [json.loads(l) for l in open(path, encoding="utf-8")]
        segs = [s for s in segs if s["type"] == "segment"]
        replaced = {s["revises"] for s in segs if s.get("revises") is not None}
        out += [s["target"] for s in segs
                if s["target"].strip() and not s.get("dropped") and s["id"] not in replaced][:n]
    return out


def norm(text):
    text = cn2an.transform(t2s.convert(text), "an2cn")  # Whisper 常把「八百萬」寫成「800万」，統一成國字再比
    return re.sub(r"[\W_]+", "", text).lower()


def cer(ref, hyp):
    ref, hyp = norm(ref), norm(hyp)
    prev = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        cur = [i]
        for j, h in enumerate(hyp, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (r != h)))
        prev = cur
    return prev[-1] / max(len(ref), 1)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("runs", nargs="+")
    p.add_argument("--voices", default=DEFAULT)
    p.add_argument("-n", type=int, default=8, help="每個紀錄取幾句")
    args = p.parse_args()

    texts = texts_from(args.runs, args.n)
    out_dir = ROOT / "runs" / "tts-compare" / datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir.mkdir(parents=True)
    (out_dir / "texts.txt").write_text("\n".join(f"{i:02d} {t}" for i, t in enumerate(texts)), encoding="utf-8")
    print(f"{len(texts)} 句，存到 {out_dir.relative_to(ROOT)}", flush=True)

    import mlx_whisper
    asr_model = "mlx-community/whisper-large-v3-turbo"
    rows = []
    for voice in args.voices.split(","):
        engine, name = voice.split(":", 1)
        t = time.monotonic()
        tts = create_tts({"engine": engine, "voice": name})
        tts.synthesize("你好")  # 暖機，不算時間
        load = time.monotonic() - t
        (out_dir / voice.replace(":", "_")).mkdir()
        synth = dur = chars = 0.0
        cers, worst = [], (0, "", "")
        for i, text in enumerate(texts):
            t = time.monotonic()
            audio, rate = tts.synthesize(text)
            synth += time.monotonic() - t
            dur += len(audio) / rate
            chars += len(norm(text))
            sf.write(out_dir / voice.replace(":", "_") / f"{i:02d}.wav", audio, rate)
            heard = mlx_whisper.transcribe(soxr.resample(audio, rate, 16000).astype(np.float32),
                                           path_or_hf_repo=asr_model, language="zh",
                                           condition_on_previous_text=False)["text"]
            c = cer(text, heard)
            cers.append(c)
            if c > worst[0]:
                worst = (c, text, heard)
        tts.unload()
        rows.append((voice, load, synth / dur, chars / dur, float(np.mean(cers)), worst))
        print(f"{voice} 完成", flush=True)

    print("\n| 聲音 | 載入 | 合成速度（秒／每秒語音） | 語速（字／秒） | 字錯率 CER |")
    print("|---|---|---|---|---|")
    for voice, load, rtf, cps, c, _ in rows:
        print(f"| {voice} | {load:.1f}s | {rtf:.2f} | {cps:.1f} | {c:.1%} |")
    print("\n錯最多的一句：")
    for voice, *_, (c, text, heard) in rows:
        print(f"- {voice}（{c:.0%}）\n  原文：{text}\n  聽成：{heard}")


if __name__ == "__main__":
    main()
