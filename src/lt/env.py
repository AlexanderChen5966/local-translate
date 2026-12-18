"""「模型與環境」頁用到的檢查與操作：Ollama、ASR 模型、BlackHole。"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import httpx
import numpy as np

from .session import CONFIG_PATH, ROOT

HF_HUB = Path.home() / ".cache" / "huggingface" / "hub"


# ---------------- Ollama ----------------

class Ollama:
    """檢查、啟動、載入／卸載模型。只關掉自己開的 ollama serve，使用者自己開的 Ollama App 不動。"""

    def __init__(self, host: str):
        self.host = host.rstrip("/")
        self.proc: subprocess.Popen | None = None
        self.lock = threading.Lock()

    @property
    def owned(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _get(self, path: str) -> dict | None:
        try:
            r = httpx.get(self.host + path, timeout=2)
            r.raise_for_status()
            return r.json()
        except httpx.HTTPError:
            return None

    def status(self, model: str) -> dict:
        tags = self._get("/api/tags")
        if tags is None:
            return {"running": False, "owned": False, "installed": bool(shutil.which("ollama"))}
        ps = self._get("/api/ps") or {"models": []}
        version = (self._get("/api/version") or {}).get("version")
        return {
            "running": True, "owned": self.owned, "version": version,
            "has_model": any(m["name"] == model for m in tags.get("models", [])),
            "loaded": [{"name": m["name"], "size": m.get("size", 0), "vram": m.get("size_vram", 0),
                        "expires_at": m.get("expires_at")} for m in ps.get("models", [])],
        }

    def start(self) -> str:
        with self.lock:
            if self._get("/api/tags") is not None:
                return "Ollama 已經在跑，不重複啟動"
            exe = shutil.which("ollama")
            if not exe:
                raise RuntimeError("找不到 ollama 指令，請先安裝 Ollama")
            log = (ROOT / "runs").joinpath("ollama-serve.log")
            log.parent.mkdir(exist_ok=True)
            self.proc = subprocess.Popen([exe, "serve"], stdout=log.open("ab"), stderr=subprocess.STDOUT,
                                         start_new_session=True)
            for _ in range(40):
                time.sleep(0.25)
                if self._get("/api/tags") is not None:
                    return "已啟動 ollama serve"
                if self.proc.poll() is not None:
                    break
            raise RuntimeError(f"ollama serve 沒有啟動成功，請看 {log.relative_to(ROOT)}")

    def stop(self) -> str:
        with self.lock:
            if not self.owned:
                return "這個 Ollama 不是這裡開的，不關閉"
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
            self.proc = None
            return "已關閉 ollama serve"

    def load(self, model: str, keep_alive: str) -> None:
        # 不帶 prompt 呼叫 generate 只會把模型載入記憶體
        httpx.post(self.host + "/api/generate", json={"model": model, "keep_alive": keep_alive},
                   timeout=120).raise_for_status()

    def unload(self, model: str) -> None:
        httpx.post(self.host + "/api/generate", json={"model": model, "keep_alive": 0},
                   timeout=30).raise_for_status()


# ---------------- ASR 模型 ----------------

def _repo_id(dirname: str) -> str:
    return dirname.removeprefix("models--").replace("--", "/", 1)


def list_asr_models() -> dict[str, list[str]]:
    """列出 Hugging Face 快取裡已下載、這個專案用得了的 ASR 模型（MLX 版的 Whisper、Parakeet）。"""
    models = []
    for d in sorted(HF_HUB.glob("models--*")):
        repo = _repo_id(d.name)
        name = repo.lower()
        if not any((d / "snapshots").glob("*/*")):  # 下載不完整
            continue
        if ("whisper" in name or "parakeet" in name) and "mlx" in name:
            models.append(repo)
    # 日文專用：名稱結尾 -ja（Parakeet 日文版）或 kotoba-whisper；Parakeet 其他版本只給英文；一般 Whisper 是多語言，兩邊都列
    def ja_only(m: str) -> bool:
        return m.lower().endswith("-ja") or "kotoba" in m.lower()

    return {
        "en": [m for m in models if not ja_only(m)],
        "ja": [m for m in models if ja_only(m) or "whisper" in m.lower()],
    }


def set_asr_model(lang: str, model: str, path: Path = CONFIG_PATH) -> None:
    """把 config.yaml 裡 asr.<lang> 的 engine、model 換掉。只改那兩行，保留註解和排版。"""
    engine = "parakeet" if "parakeet" in model.lower() else "mlx_whisper"
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    i = next(i for i, l in enumerate(lines) if l.startswith("asr:"))
    i = next(j for j in range(i + 1, len(lines)) if lines[j].rstrip() == f"  {lang}:")
    done = set()
    for j in range(i + 1, len(lines)):
        if not lines[j].startswith("    "):
            break
        for key, value in (("engine", engine), ("model", model)):
            if re.match(rf"\s+{key}:", lines[j]):
                lines[j] = re.sub(rf"^(\s+{key}:\s*)\S+", lambda m: m.group(1) + value, lines[j])
                done.add(key)
    if done != {"engine", "model"}:
        raise RuntimeError(f"config.yaml 的 asr.{lang} 格式不對，沒改")
    path.write_text("".join(lines), encoding="utf-8")


# ---------------- 聲音裝置 ----------------

def default_output() -> dict:
    """目前系統的聲音輸出（用 system_profiler 讀，PortAudio 的裝置清單在程式啟動後就不會更新）。"""
    out = subprocess.run(["system_profiler", "SPAudioDataType", "-json"],
                         capture_output=True, text=True, timeout=10).stdout
    for item in json.loads(out).get("SPAudioDataType", []):
        for dev in item.get("_items", []):
            if dev.get("coreaudio_default_audio_output_device") == "spaudio_yes":
                name = dev["_name"]
                multi = ("多重輸出" in name or "multi-output" in name.lower()
                         or dev.get("coreaudio_device_transport") == "coreaudio_device_type_aggregate")
                return {"name": name, "multi": multi}
    return {"name": None, "multi": False}


def blackhole_input(name: str) -> str | None:
    import sounddevice as sd
    for d in sd.query_devices():
        if name.lower() in d["name"].lower() and d["max_input_channels"] > 0:
            return d["name"]
    return None


def output_devices() -> list[str]:
    """可以用來播配音的實體輸出裝置（排除 BlackHole 和多重輸出裝置，免得配音被錄回去）。"""
    import sounddevice as sd
    names = []
    for d in sd.query_devices():
        n = d["name"]
        if d["max_output_channels"] > 0 and "blackhole" not in n.lower() and "多重輸出" not in n \
                and "multi-output" not in n.lower() and n not in names:
            names.append(n)
    return names


def beep_test(device: str) -> dict:
    """從系統的聲音輸出播一聲短提示音（使用者會聽到），同時從 BlackHole 錄，看錄不錄得到。

    錄得到＝系統聲音有送進 BlackHole，即時翻譯就收得到 YouTube 的聲音。
    提示音用 afplay 在另一個 process 播（同一個 process 同時對 BlackHole 錄放會出錯）。"""
    import sounddevice as sd
    import soundfile as sf

    rate = 48000
    t = np.arange(int(rate * 0.4)) / rate
    tone = (0.2 * np.sin(2 * np.pi * 880 * t) * np.minimum(1, (0.4 - t) * 20)).astype("float32")
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
        sf.write(f.name, tone, rate)
        wav = f.name
    idx = next(i for i, d in enumerate(sd.query_devices())
               if device.lower() in d["name"].lower() and d["max_input_channels"] > 0)
    in_rate = int(sd.query_devices(idx)["default_samplerate"])
    rec = sd.rec(int(in_rate * 1.5), samplerate=in_rate, channels=2, device=idx, dtype="float32")
    time.sleep(0.3)
    subprocess.run(["afplay", wav], timeout=5)
    sd.wait()
    Path(wav).unlink(missing_ok=True)
    peak = float(np.abs(rec).max())
    return {"ok": peak > 0.01, "peak": round(peak, 4)}


# ---------------- 配音 ----------------

def set_tts(values: dict, path: Path = CONFIG_PATH) -> None:
    """改 config.yaml 裡 tts 底下的幾個值。只改那幾行，保留註解和排版。"""
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    i = next(i for i, l in enumerate(lines) if l.startswith("tts:"))
    done = set()
    for j in range(i + 1, len(lines)):
        if not lines[j].startswith("  "):
            break
        for key, value in values.items():
            if lines[j].startswith(f"  {key}:"):
                text = json.dumps(value, ensure_ascii=False) if key == "output_device" else str(value)
                # 值可能是有空白的字串，換掉「key: 」後面到註解（或行尾）前的部分
                lines[j] = re.sub(rf'^(  {key}:\s*)("(?:[^"\\]|\\.)*"|[^#\s]*)',
                                  lambda m: m.group(1) + text, lines[j])
                done.add(key)
    if done != set(values):
        raise RuntimeError(f"config.yaml 的 tts 少了 {set(values) - done}，沒改")
    path.write_text("".join(lines), encoding="utf-8")


def tts_output(configured: str, fallback: str | None) -> str | None:
    """配音實際要播到的裝置：有設定就用設定的；沒有就用系統預設輸出，
    但預設輸出是多重輸出裝置（裡面有 BlackHole）時，改用 fallback（之前看到的實體預設輸出）。"""
    devices = output_devices()
    if configured:
        return configured
    out = default_output()["name"]
    if out in devices:
        return out
    if fallback in devices:
        return fallback
    return devices[0] if devices else None
