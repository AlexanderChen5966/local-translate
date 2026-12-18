"""翻譯測試台（優化 C3）：用紀錄裡的 ASR 原文重放「合併＋翻譯」，比較不同做法的譯文。

    uv run python scripts/replay_translate.py runs/<不合併的紀錄>.jsonl [選項]

- 輸入要用 `--no-merge` 跑出來的紀錄（每段原文都單獨存著）：
  uv run lt-cli <影片> --lang <en|ja> --speed 0 --no-merge --tag raw
- 假 ASR 依序回傳紀錄裡的原文，餵給 src/lt/pipeline.py 的 Pipeline，所以合併規則和正式執行完全相同；
  只有翻譯會真的呼叫 Ollama（要先開 Ollama）。
- 做法（--variants）：base＝C3 之前、follow＝只開接續翻譯、hint＝只開半句提示、
  full＝只改合併重翻的提示詞（要求整句重翻）、c3＝半句提示＋整句重翻（接續關掉）、all＝全部都開、
  default＝照目前的預設（英文等於 c3，日文等於 base）。
- 合併設定預設讀 config.yaml，可用 --set max_gap_s=3 覆寫；--compare 舊紀錄.jsonl 會把舊譯文也列進對照。
- 輸出 Markdown：每個原始片段在各做法裡變成什麼（新句／合併重翻／接續），加上觀眾最後看到的字幕。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import replace
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from lt.asr.base import AsrResult  # noqa: E402
from lt.pipeline import Clock, MergeConfig, Pipeline, Segment  # noqa: E402
from lt.segmenter import AudioSegment  # noqa: E402
from lt.session import load_config, load_glossary  # noqa: E402
from lt.translate import create_translator  # noqa: E402

# follow 是 MergeConfig 的開關；full、hint 是翻譯器的 full_retranslate、half_hint；None＝照該語言的預設
VARIANTS = {
    "base": {"follow": False, "full": False, "hint": False},
    "follow": {"follow": True, "full": False, "hint": False},
    "hint": {"follow": False, "full": False, "hint": True},
    "full": {"follow": False, "full": True, "hint": False},
    "c3": {"follow": False, "full": True, "hint": True},
    "all": {"follow": True, "full": True, "hint": True},
    "default": {"follow": None, "full": None, "hint": None},  # 目前的預設（日文只有 base 的提示詞）
}


def load(path: str) -> tuple[dict, list[dict]]:
    meta, segs = {}, []
    for line in open(path, encoding="utf-8"):
        d = json.loads(line)
        if d["type"] == "meta":
            meta = d
        elif d["type"] == "segment":
            segs.append(d)
    return meta, segs


class FakeASR:
    """依片段編號回傳紀錄裡的原文；被 ASR 過濾掉的（空白、幻覺）照原因略過。
    「foreign?」是 pipeline 自己判斷的，這裡不帶，讓 pipeline 重新判斷。"""
    name = "replay"

    def __init__(self, raw: list[dict]):
        self.raw = raw

    def transcribe(self, audio: np.ndarray, language: str) -> AsrResult:
        r = self.raw[int(audio[0])]
        dropped = r["dropped"] if r["dropped"] and r["dropped"] != "foreign?" else None
        return AsrResult(r["source"], dropped)

    def unload(self) -> None:
        pass


def replay(raw: list[dict], lang: str, translator, merge: MergeConfig, context_n: int) -> list[tuple[int, Segment]]:
    """回傳 (原始片段編號, 產生的字幕)。每個原始片段剛好產生一句字幕。"""
    outs: list[Segment] = []
    pipe = Pipeline(FakeASR(raw), translator, lang, Clock(0, 0), outs.append, context_n, merge)
    for i, r in enumerate(raw):
        pipe.submit(AudioSegment(r["start"], r["end"], np.array([i]), r.get("forced", False)))
    pipe.close()
    return list(enumerate(outs))


def final_lines(outs: list[tuple[int, Segment]]) -> list[Segment]:
    """觀眾最後看到的字幕：被合併重翻取代的句子拿掉，略過的不算。"""
    replaced = {s.revises for _, s in outs if s.revises is not None}
    return [s for _, s in outs if not s.dropped and s.id not in replaced]


LATIN = re.compile(r"[A-Za-z]{3,}")


def stats(outs: list[tuple[int, Segment]], glossary: dict[str, str]) -> dict:
    kept = [s for _, s in outs if not s.dropped]
    merged = [s for s in kept if s.revises is not None]
    allowed = {w.lower() for v in glossary.values() for w in LATIN.findall(v)} | {"nhk", "bbc", "ai"}
    latin = [s for s in final_lines(outs) if any(w.lower() not in allowed for w in LATIN.findall(s.target))]
    return {
        "合併重翻": len(merged),
        "接續": sum("follows" in s.notes for s in kept),
        "合併句平均秒數": round(sum(s.end - s.start for s in merged) / len(merged), 1) if merged else 0,
        "合併句最長秒數": round(max((s.end - s.start for s in merged), default=0), 1),
        "譯文夾英文": len(latin),
        "平均翻譯秒數": round(sum(s.timing["translate"] for s in kept) / len(kept), 2) if kept else 0,
    }


def kind(s: Segment) -> str:
    if s.dropped:
        return f"略過（{s.dropped}）"
    if s.revises is not None:
        return f"合併重翻 #{s.revises}"
    return "接續" if "follows" in s.notes else "新句"


def old_by_raw(old: list[dict], raw: list[dict]) -> dict[int, dict]:
    """舊紀錄（合併過的）按片段結束時間對到原始片段。"""
    ends = {round(r["end"], 1): i for i, r in enumerate(raw)}
    return {ends[round(s["end"], 1)]: s for s in old if round(s["end"], 1) in ends}


def main() -> None:
    p = argparse.ArgumentParser(description="重放合併＋翻譯，比較不同做法的譯文")
    p.add_argument("raw", help="用 --no-merge 跑出來的紀錄")
    p.add_argument("--variants", default="base,c3", help=f"逗號分隔：{','.join(VARIANTS)}")
    p.add_argument("--set", action="append", default=[], metavar="KEY=VALUE", help="覆寫合併設定，例如 max_gap_s=3")
    p.add_argument("--compare", help="舊的合併紀錄，譯文一起列出來")
    p.add_argument("--repeat", type=int, default=1, help="每個做法跑幾次（看翻譯穩不穩）")
    p.add_argument("--until", type=float, help="只重放到第幾秒")
    p.add_argument("--out", help="輸出 Markdown 的路徑（預設印出來）")
    args = p.parse_args()

    meta, raw = load(args.raw)
    if meta.get("merge"):
        sys.exit("這份紀錄有合併過，被合併的後半段原文沒有單獨存；請改用 --no-merge 跑出來的紀錄")
    if args.until:
        raw = [r for r in raw if r["start"] < args.until]
    lang = meta["lang"]
    cfg = load_config()
    base = MergeConfig(**cfg.get("merge", {}))
    for kv in args.set:
        k, v = kv.split("=", 1)
        base = replace(base, **{k: type(getattr(base, k))(v) if not isinstance(getattr(base, k), bool)
                                else v.lower() in ("1", "true", "yes")})
    glossary = load_glossary()
    translator = create_translator(cfg["translate"], lang, glossary)
    defaults = {"follow": base.follow, "full": translator.full_retranslate, "hint": translator.half_hint}
    context_n = cfg["translate"].get("context_sentences", 3)

    runs: dict[str, list[list[tuple[int, Segment]]]] = {}
    for name in args.variants.split(","):
        v = {k: defaults[k] if x is None else x for k, x in VARIANTS[name].items()}
        translator.full_retranslate, translator.half_hint = v["full"], v["hint"]
        merge = replace(base, follow=v["follow"])
        runs[name] = []
        for k in range(args.repeat):
            t = time.monotonic()
            runs[name].append(replay(raw, lang, translator, merge, context_n))
            print(f"{name} 第 {k + 1} 次：{time.monotonic() - t:.0f}s", file=sys.stderr)

    old = old_by_raw(load(args.compare)[1], raw) if args.compare else {}

    md = [f"# 翻譯重放：{meta['video']}（{lang}）", "",
          f"- 原始紀錄：`{args.raw}`（{len(raw)} 段）" + (f"；舊紀錄：`{args.compare}`" if args.compare else ""),
          f"- 合併設定：`{json.dumps({k: v for k, v in vars(base).items() if k != 'follow'})}`",
          f"- 做法：{', '.join(f'{n}={VARIANTS[n]}' for n in runs)}；每個做法 {args.repeat} 次", "",
          "## 統計（第 1 次）", "", "| 做法 | " + " | ".join(stats(next(iter(runs.values()))[0], glossary)) + " |",
          "|---|" + "---|" * len(stats(next(iter(runs.values()))[0], glossary))]
    for name, reps in runs.items():
        md.append(f"| {name} | " + " | ".join(str(v) for v in stats(reps[0], glossary).values()) + " |")

    md += ["", "## 每段對照", ""]
    for i, r in enumerate(raw):
        md.append(f"### 片段 {i}　{r['start']:.1f}–{r['end']:.1f}s{'（強制切開）' if r.get('forced') else ''}")
        md.append(f"原文：{r['source']}")
        md.append("")
        if i in old:
            o = old[i]
            label = "舊紀錄" + (f"（合併重翻 #{o['revises']}）" if o.get("revises") is not None else "")
            md.append(f"- **{label}**：{o['target'] or '（略過：' + str(o['dropped']) + '）'}")
        for name, reps in runs.items():
            s = reps[0][i][1]
            md.append(f"- **{name}**（{kind(s)}）：{s.target}")
            for rep in reps[1:]:
                md.append(f"  - 再跑：{rep[i][1].target}")
            if s.revises is not None:
                md.append(f"  - 合併原文：{s.source}")
        md.append("")

    md += ["## 觀眾最後看到的字幕（第 1 次）", ""]
    for name, reps in runs.items():
        md.append(f"### {name}")
        md += [f"{n + 1}. [{s.start:.1f}–{s.end:.1f}]{'（接續）' if 'follows' in s.notes else ''} {s.target}"
               for n, s in enumerate(final_lines(reps[0]))]
        md.append("")

    text = "\n".join(md)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"已寫入 {args.out}", file=sys.stderr)
    else:
        print(text)


if __name__ == "__main__":
    main()
