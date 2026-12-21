from __future__ import annotations

import json
import re
import time
from typing import Callable

import httpx
import opencc

from .base import TranslateResult

LANG_NAMES = {"en": "英文", "ja": "日文"}
# 半句提示的例子（和新聞內容無關，免得被照抄）
HALF_EXAMPLES = {"en": ("at tomorrow's meeting, we", "在明天的會議上，我們"),
                 "ja": ("明日の会議では", "在明天的會議上")}
# 優化 C3 的兩個提示詞（整句重翻、半句提示）只對這些語言開：
# 英文修好了合併重翻的漏翻；日文合併句短、本來就沒漏翻，開了反而有句子文法壞掉、誤譯（runs/experiments/2026-12-18_C3.md）
C3_PROMPT_LANGS = {"en"}

SYSTEM_PROMPT = """你是即時字幕翻譯員。把使用者給的{lang}翻成繁體中文，用臺灣用語。
規則：
- 只輸出譯文，不要加解釋、引號、原文或拼音。
- 句子可能不完整（是從語音切出來的），照原樣翻譯，不要自己補完，也不要重複前文已經翻過的內容。
- 專有名詞依照名詞表翻譯；表裡沒有的外國人名保留原文。
- 字幕要精簡、口語。"""

# 配音精簡版（優化建議 A1）：中文改寫成更短的口語，給配音念；字幕仍顯示完整版
CONDENSE_PROMPT = """你是新聞配音稿編輯。把使用者給的中文字幕縮短，給配音員念。
規則：
- 字數要在使用者指定的範圍內：刪掉次要的修飾語、重複的話和贅字，改用較短的說法；誰、做了什麼、對象和原因要留著。
- 要像主播在說話的完整句子，不要寫成新聞標題或電報體。
- 事實不能改：人名、地名、數字、肯定或否定的語氣（例如「肯定」不能變「應該」、「超過」不能變「接近」）都照原文。
- 用臺灣用語的繁體中文，口語、好念。
- 只輸出縮短後的句子，不要加解釋或引號。"""

# 模型偶爾會加的前綴，例如「譯文：」
PREFIX_RE = re.compile(r"^(譯文|翻譯|中文|繁體中文)\s*[:：]\s*")


class OllamaTranslator:
    def __init__(self, cfg: dict, source_lang: str, glossary: dict[str, str]):
        self.model = cfg["model"]
        self.name = f"ollama:{self.model}"
        self.url = cfg.get("host", "http://localhost:11434").rstrip("/") + "/api/chat"
        self.options = {"temperature": cfg.get("temperature", 0.2),
                        "num_predict": cfg.get("num_predict", 256)}
        self.keep_alive = cfg.get("keep_alive", "30m")
        self.system = SYSTEM_PROMPT.format(lang=LANG_NAMES.get(source_lang, source_lang))
        self.half_example = HALF_EXAMPLES.get(source_lang, HALF_EXAMPLES["en"])
        self.glossary = glossary
        # 測試台會直接改這兩個值來比較；False 是 C3 之前的說法
        self.full_retranslate = source_lang in C3_PROMPT_LANGS  # 合併重翻時要求整句重翻
        self.half_hint = source_lang in C3_PROMPT_LANGS         # 沒講完、也沒合併的片段提示是半句
        # 只修正簡體字，不換用語：s2twp 會把繁體的「對象」換成「物件」，反而出錯
        self.s2t = opencc.OpenCC("s2t")
        self.to_tw = opencc.OpenCC("s2tw")
        self.stream = cfg.get("stream", False)  # 譯文逐字出現（D4）：有傳 on_partial 時才串流
        self.client = httpx.Client(timeout=60)
        self._chat("hello")  # 預熱：把模型載入記憶體

    def _chat(self, user: str, system: str | None = None, options: dict | None = None) -> str:
        r = self.client.post(self.url, json={
            "model": self.model,
            "stream": False,
            "think": False,            # 關掉思考模式，降低延遲
            "keep_alive": self.keep_alive,
            "options": options or self.options,
            "messages": [{"role": "system", "content": system or self.system},
                         {"role": "user", "content": user}],
        })
        r.raise_for_status()
        return r.json()["message"]["content"]

    def _chat_stream(self, user: str, on_text: Callable[[str], None], every_s: float = 0.1) -> str:
        """串流模式（D4）：每 every_s 秒把目前收到的整段文字交給 on_text，回傳完整的回覆。"""
        acc, last = "", 0.0
        with self.client.stream("POST", self.url, json={
            "model": self.model,
            "stream": True,
            "think": False,
            "keep_alive": self.keep_alive,
            "options": self.options,
            "messages": [{"role": "system", "content": self.system},
                         {"role": "user", "content": user}],
        }) as r:
            r.raise_for_status()
            for line in r.iter_lines():
                if not line:
                    continue
                d = json.loads(line)
                acc += d.get("message", {}).get("content", "")
                if d.get("done"):
                    break
                now = time.monotonic()
                if now - last >= every_s:
                    last = now
                    on_text(acc)
        return acc

    def _clean_partial(self, out: str) -> str:
        """還沒翻完的譯文：去掉前綴、修正簡體字。太短時可能是前綴的開頭（「譯文：」），先不顯示。"""
        out = out.lstrip()
        if len(out) < 3:
            return ""
        cleaned = PREFIX_RE.sub("", out).lstrip("「\"'")
        return self.to_tw.convert(cleaned) if self.s2t.convert(cleaned) != cleaned else cleaned

    def build_prompt(self, text: str, context: list[tuple[str, str]], previous: str | None = None,
                     follows: tuple[str, str] | None = None, incomplete: bool = False) -> str:
        parts = []
        terms = {k: v for k, v in self.glossary.items() if k.lower() in text.lower()}
        if terms:
            parts.append("名詞表：\n" + "\n".join(f"- {k} → {v}" for k, v in terms.items()))
        if follows and context and context[-1] == follows:
            context = context[:-1]  # 上一句另外寫在下面，不在前文重複
        if context:
            parts.append("前文（只供參考，不要翻譯）：\n"
                         + "\n".join(f"- {s} → {t}" for s, t in context))
        if previous and self.full_retranslate:
            # 只說「沿用剛才的譯法」時，模型常照抄剛才的譯文再接上最後一句，中間的內容就漏翻了
            parts.append(f"這句的前半段剛才翻成：「{previous}」（那時還沒講完，譯文可能不完整）\n"
                         "現在補上了後半段，請對照原文重新完整翻譯整句：原文的每個部分都要翻到，"
                         "不要只在剛才的譯文後面接上最後一句；人名、地名等專有名詞請沿用剛才的譯法。")
        elif previous:
            parts.append(f"這句的前半段剛才翻成：「{previous}」\n"
                         "現在補上了後半段，請重翻整句；人名、地名等專有名詞和用詞請沿用剛才的譯法。")
        if follows:
            parts.append(f"上一句還沒講完，這段是接著講的後半段。上一句已經顯示成字幕，不會重翻：\n"
                         f"- 上一句原文：{follows[0]}\n- 上一句譯文：{follows[1]}\n"
                         "請只翻譯這段新的內容，讓它接在上一句譯文後面讀起來通順；"
                         "不要重複上一句已經翻過的內容，人名、地名等專有名詞和用詞請沿用上一句的譯法。")
        # 半句提示只給沒合併的片段：合併重翻時有前半段的譯文可參考，加了反而亂翻（「改めて深く」→「表白」）
        half = self.half_hint and incomplete and not previous
        if half:
            # 不舉例時模型照樣硬湊（「再再強調」）；例子要用和新聞無關的句子，免得被照抄
            src, dst = self.half_example
            parts.append(f"這段是半句話，後半句還沒講。譯文也停在半句就好"
                         f"（例如原文「{src}」就翻成「{dst}」），"
                         "只翻已經說出來的字，不要猜後面要說什麼。")
        parts.append(f"請翻譯這{'一段' if follows or half else '一句'}：\n{text}")
        return "\n\n".join(parts)

    def _clean(self, out: str, notes: list[str]) -> str:
        cleaned = PREFIX_RE.sub("", out).strip().strip("「」\"'")
        if cleaned != out:
            notes.append("stripped")
        if self.s2t.convert(cleaned) != cleaned:  # 有簡體字才轉
            cleaned = self.to_tw.convert(cleaned)
            notes.append("opencc")
        return cleaned

    def condense(self, text: str) -> str:
        """把譯文改寫成比較短的口語版本，給配音念。"""
        lo, hi = round(len(text) * 0.65), round(len(text) * 0.8)
        out = self._chat(f"縮短到 {lo}～{hi} 字：\n{text}", CONDENSE_PROMPT,
                         {**self.options, "num_predict": 128}).strip()
        return self._clean(out, [])

    def translate(self, text: str, context: list[tuple[str, str]], previous: str | None = None,
                  follows: tuple[str, str] | None = None, incomplete: bool = False,
                  on_partial: Callable[[str], None] | None = None) -> TranslateResult:
        prompt = self.build_prompt(text, context, previous, follows, incomplete)
        if self.stream and on_partial:
            def emit(acc: str) -> None:
                if partial := self._clean_partial(acc):
                    on_partial(partial)
            out = self._chat_stream(prompt, emit).strip()
        else:
            out = self._chat(prompt).strip()
        notes = []
        cleaned = self._clean(out, notes)
        return TranslateResult(cleaned, notes)
