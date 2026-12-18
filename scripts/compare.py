"""比較多次執行的結果：uv run python scripts/compare.py runs/a.jsonl runs/b.jsonl …
切段只看聲音，同一支影片同一組 VAD 參數切出來的段落相同，所以可以按 id 對齊。"""
import json
import sys


def load(path):
    meta, segs, summary = None, {}, None
    for line in open(path, encoding="utf-8"):
        d = json.loads(line)
        if d["type"] == "meta":
            meta = d
        elif d["type"] == "segment":
            segs[d["id"]] = d
        else:
            summary = d
    return meta, segs, summary


runs = [load(p) for p in sys.argv[1:]]
print("| ASR | 段數 | 略過 | 平均辨識 | 平均翻譯 | 平均落後 | 最多落後 |")
print("|---|---|---|---|---|---|---|")
for meta, _, s in runs:
    print(f"| {meta['asr']} | {s['segments']} | {s['dropped']} | {s.get('asr_avg_s', '-')}s "
          f"| {s.get('translate_avg_s', '-')}s | {s.get('lag_avg_s', '-')}s | {s.get('lag_max_s', '-')}s |")

print()
for i in sorted(set().union(*(r[1].keys() for r in runs))):
    first = next(r[1][i] for r in runs if i in r[1])
    print(f"### #{i}  {first['start']:.1f}–{first['end']:.1f}s")
    for meta, segs, _ in runs:
        s = segs.get(i)
        if s is None:
            continue
        name = meta["asr"].split(":")[-1]
        mark = f"（略過：{s['dropped']}）" if s["dropped"] else ""
        print(f"- **{name}**{mark}：{s['source']}\n  → {s['target']}")
    print()
