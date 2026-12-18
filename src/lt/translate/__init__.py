"""翻譯：所有引擎都實作 translate(text, context) -> TranslateResult。"""
from __future__ import annotations

from .base import Translator, TranslateResult


def create_translator(cfg: dict, source_lang: str, glossary: dict[str, str]) -> Translator:
    engine = cfg["engine"]
    if engine == "ollama":
        from .ollama import OllamaTranslator
        return OllamaTranslator(cfg, source_lang, glossary)
    raise ValueError(f"不支援的翻譯引擎：{engine}")


__all__ = ["Translator", "TranslateResult", "create_translator"]
