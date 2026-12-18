from __future__ import annotations

import re

import httpx
import opencc

from .base import TranslateResult

LANG_NAMES = {"en": "英文", "ja": "日文"}

SYSTEM_PROMPT = """你是即時字幕翻譯員。把使用者給的{lang}翻成繁體中文，用臺灣用語。
規則：
- 只輸出譯文，不要加解釋、引號、原文或拼音。
- 句子可能不完整（是從語音切出來的），照原樣翻譯，不要自己補完，也不要重複前文已經翻過的內容。
- 專有名詞依照名詞表翻譯；表裡沒有的外國人名保留原文。
- 字幕要精簡、口語。"""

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
        self.glossary = glossary
        # 只修正簡體字，不換用語：s2twp 會把繁體的「對象」換成「物件」，反而出錯
        self.s2t = opencc.OpenCC("s2t")
        self.to_tw = opencc.OpenCC("s2tw")
        self.client = httpx.Client(timeout=60)
        self._chat("hello")  # 預熱：把模型載入記憶體

    def _chat(self, user: str) -> str:
        r = self.client.post(self.url, json={
            "model": self.model,
            "stream": False,
            "think": False,            # 關掉思考模式，降低延遲
            "keep_alive": self.keep_alive,
            "options": self.options,
            "messages": [{"role": "system", "content": self.system},
                         {"role": "user", "content": user}],
        })
        r.raise_for_status()
        return r.json()["message"]["content"]

    def build_prompt(self, text: str, context: list[tuple[str, str]], previous: str | None = None) -> str:
        parts = []
        terms = {k: v for k, v in self.glossary.items() if k.lower() in text.lower()}
        if terms:
            parts.append("名詞表：\n" + "\n".join(f"- {k} → {v}" for k, v in terms.items()))
        if context:
            parts.append("前文（只供參考，不要翻譯）：\n"
                         + "\n".join(f"- {s} → {t}" for s, t in context))
        if previous:
            parts.append(f"這句的前半段剛才翻成：「{previous}」\n"
                         "現在補上了後半段，請重翻整句；人名、地名等專有名詞和用詞請沿用剛才的譯法。")
        parts.append(f"請翻譯這一句：\n{text}")
        return "\n\n".join(parts)

    def translate(self, text: str, context: list[tuple[str, str]],
                  previous: str | None = None) -> TranslateResult:
        out = self._chat(self.build_prompt(text, context, previous)).strip()
        notes = []
        cleaned = PREFIX_RE.sub("", out).strip().strip("「」\"'")
        if cleaned != out:
            notes.append("stripped")
        if self.s2t.convert(cleaned) != cleaned:  # 有簡體字才轉
            cleaned = self.to_tw.convert(cleaned)
            notes.append("opencc")
        return TranslateResult(cleaned, notes)
