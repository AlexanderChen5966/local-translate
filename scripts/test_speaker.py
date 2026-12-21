"""配音佇列的行為測試：用假 TTS、假播放（不出聲、不用模型），約 17 秒跑完。

    uv run python scripts/test_speaker.py

檢查：丟句、加速分級、邊播邊合成、精簡版、修正（排隊中／合成中）、合併只念新增部分（D1）、停止。改 tts/speaker.py 後重跑。
"""
from __future__ import annotations

import time

import numpy as np

import lt.tts.speaker as sp

SYNTH_S = 0.3      # 假合成每句 0.3 秒
PLAY_SCALE = 0.2   # 假播放：每字 1 秒的語音縮短成 0.2 秒


class FakeTTS:
    name = "fake"

    def synthesize(self, text, speed=1.0):
        time.sleep(SYNTH_S)
        return np.zeros(int(1000 * len(text) / speed), np.float32), 1000

    def unload(self):
        pass


def fake_play(self, audio, rate, device, gen):
    end = time.monotonic() + len(audio) / rate * PLAY_SCALE
    while time.monotonic() < end:
        if gen != self.gen:
            return False
        time.sleep(0.01)
    return True


def main() -> None:
    sp.create_tts = lambda cfg: FakeTTS()
    sp.Speaker._play = fake_play
    events: list[tuple[float, dict]] = []
    t0 = time.monotonic()
    s = sp.Speaker(lambda m: events.append((time.monotonic() - t0, m)), lambda *a: None)
    s.configure({"engine": "x", "voice": "y", "max_queue": 4, "condense": True, "condense_min_chars": 5,
                 "speed_by_queue": {2: 1.1, 3: 1.3}}, "dev")
    s.condense = lambda t: t[: len(t) * 7 // 10]

    def status(i):
        return [m["status"] for _, m in events if m["id"] == i]

    def playing(i):
        return next((t, m) for t, m in events if m["id"] == i and m["status"] == "playing")

    def done_at(i):
        return next(t for t, m in events if m["id"] == i and m["status"] == "done")

    checks = []

    def check(name, ok):
        checks.append(ok)
        print(f"{'✓' if ok else '✗'} {name}")

    check("speed_for：1 句 1.0、2 句 1.1、5 句 1.3、字串鍵也可以",
          [sp.speed_for(1, None), sp.speed_for(2, None), sp.speed_for(5, None), sp.speed_for(2, {"2": 1.2})]
          == [1.0, 1.1, 1.3, 1.2])

    # 一口氣送 7 句：第 1 句先被拿去合成，其餘排隊超過 4 句就丟最舊的
    s.submit(1, "一二三四五六七八九十")
    time.sleep(0.05)
    for i in range(2, 8):
        s.submit(i, "甲乙丙丁戊己庚")
    s.submit(8, "修正七號的句子內容", revises=7)   # 7 還在排隊 → 直接換掉
    time.sleep(6.5)
    check("排隊超過 4 句丟最舊的（2、3 被丟）", status(2)[-1] == status(3)[-1] == "dropped")
    check("修正排隊中的句子：7 → replaced，改念 8", status(7)[-1] == "replaced" and status(8)[-1] == "done")
    check("排得越長念越快：4 是 1.3 倍、6 是 1.1 倍、8 是 1.0 倍",
          [playing(i)[1]["speed"] for i in (4, 6, 8)] == [1.3, 1.1, 1.0])
    check("邊播邊合成：1 念完到 4 開始念不到 0.1 秒", playing(4)[0] - done_at(1) < 0.1)
    check("精簡版：念的字數是原文的七成", playing(1)[1].get("spoken") == "一二三四五六七")

    # 修正正在合成的句子
    s.submit(20, "短句")                       # 比 condense_min_chars 短 → 不精簡
    s.submit(21, "這句會被修正掉喔喔")
    time.sleep(0.1)                            # 20 念完前，21 已經在合成或合成好
    s.submit(22, "修正後的二十一句", revises=21)
    time.sleep(3)
    check("短句不精簡", "spoken" not in playing(20)[1])
    check("修正合成中／已合成的句子：21 沒念，改念 22",
          "playing" not in status(21) and status(21)[-1] == "replaced" and status(22)[-1] == "done")

    # 合併重翻（D1）：上一句已經開始念 → 只念新增部分；沒有新增就不念；開頭被改過就整句重念
    s.submit(40, "合併測試前半句")
    time.sleep(2)                              # 40 念完
    s.submit(41, "合併測試前半句。後半句", revises=40)
    time.sleep(1.5)                            # 41 念完
    s.submit(50, "甲乙丙丁戊己庚")
    time.sleep(0.4)                            # 50 開始念，51 只念「辛壬」、排在後面
    s.submit(51, "甲乙丙丁戊己庚，辛壬", revises=50)
    s.submit(52, "甲乙丙丁戊己庚，辛壬癸子", revises=51)  # 51 還沒念 → 換成「辛壬癸子」
    time.sleep(2.5)
    s.submit(60, "甲乙丙丁戊己庚，辛壬癸子", revises=52)  # 沒有新增
    s.submit(70, "改過的甲乙丙丁戊己庚", revises=52)      # 開頭被改過
    time.sleep(2.5)
    check("合併（D1）：上一句念過，只念新增的「後半句」", playing(41)[1]["duration"] == 3.0)
    check("合併（D1）：修正排隊中的新增部分，仍只念新增的「辛壬癸子」",
          status(51)[-1] == "replaced" and playing(52)[1]["duration"] == 4.0)
    check("合併（D1）：沒有新增就不念", status(60) == [])
    check("合併（D1）：開頭被改過就整句重念（精簡成七成）", playing(70)[1].get("spoken") == "改過的甲乙丙丁")

    # 停止：正在念的中斷、排隊的跳過
    s.submit(30, "清除測試一二三四五")
    s.submit(31, "清除測試二二三四五")
    time.sleep(0.5)
    s.clear()
    time.sleep(1)
    check("停止：正在念的 30 中斷、排隊的 31 跳過", status(30)[-1] == status(31)[-1] == "skipped")
    check("統計：念完 12 句、丟 2 句", (s.stats["done"], s.stats["dropped"]) == (12, 2))
    print(s.summary())
    print(f"\n{sum(checks)}/{len(checks)} 通過")
    raise SystemExit(0 if all(checks) else 1)


if __name__ == "__main__":
    main()
