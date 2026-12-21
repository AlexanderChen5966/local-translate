"""第二階段入口：本機網頁（FastAPI＋WebSocket）。

lt-web                 啟動後打開 http://127.0.0.1:8765
YouTube 照常在瀏覽器播放，這裡從 BlackHole 即時錄音、翻譯，把字幕推到網頁。

「模型與環境」頁用 /api/...（見 create_app）。
GET /api/srt/<紀錄檔名>.jsonl[?bilingual=1]：執行紀錄轉 SRT 下載（停止後字幕頁顯示連結）。

WebSocket /ws
  網頁 → 後端：{"type": "start", "lang": "en"}、{"type": "stop"}、{"type": "tts", "on": true|false}
  後端 → 網頁：{"type": "state", "state": "idle|loading|running|stopping", "lang": ..., "tts": true|false}
              {"type": "log", "kind": "info|warn|error", "msg": ...}
              {"type": "segment", ...Segment 的欄位, "added", "added_source"}（revises 不是 null 時要取代那一句；
              added／added_source：合併句開頭和上一句相同時是後面新增的部分，否則 null）
              {"type": "source", "id", "start", "end", "source", "revises", "added_source"}（D3：辨識完先送原文，
              譯文翻好再送同 id 的 segment）
              {"type": "partial", "id", "target"}（D4：翻譯中目前翻到的譯文，合併句是「…新增部分」；
              config 的 translate.stream 打開才有）
              {"type": "summary", ...}
              {"type": "tts", "id": ..., "status": "queued|playing|done|dropped|replaced|skipped|error", ...}
              （playing 時有 speed、synth、duration；念的是精簡版時另有 spoken、condense）
"""
from __future__ import annotations

import argparse
import asyncio
import json
import threading
import warnings
from contextlib import asynccontextmanager

import httpx
import uvicorn
from fastapi import Body, FastAPI, HTTPException, Response, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles

from . import env
from .textdiff import added_part, is_prefix
from .srt import read_log, to_srt
from .tts import list_voices
from .tts.speaker import Speaker

from .session import ROOT, Session, SessionOptions, asr_config, load_config, load_glossary

warnings.filterwarnings("ignore", category=FutureWarning)

WEB_DIR = ROOT / "web"


class Hub:
    """管理連線中的網頁，以及同一時間最多一個翻譯工作。"""

    def __init__(self, device: str):
        self.device = device
        self.clients: set[WebSocket] = set()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.state, self.lang = "idle", None
        self.stop_event: threading.Event | None = None
        self.worker: threading.Thread | None = None
        self.asr = None            # 目前載入的 ASR（換語言或換模型時才重新載入）
        self.asr_key: tuple | None = None
        self.lock = threading.Lock()
        self.tts_on = False
        self.shown: dict[int, tuple[str, str]] = {}  # 這次執行送出的字幕：id →（原文, 譯文）
        self.speaker = Speaker(self.send, self.log)
        out = env.default_output()  # 記下實體的預設輸出，之後切成多重輸出裝置時配音改播到這裡
        self.physical_output = None if out["multi"] else out["name"]

    # ---- 推訊息給所有網頁（背景執行緒也可以呼叫）----
    def send(self, msg: dict) -> None:
        if self.loop:
            asyncio.run_coroutine_threadsafe(self._broadcast(msg), self.loop)

    async def _broadcast(self, msg: dict) -> None:
        text = json.dumps(msg, ensure_ascii=False)
        for ws in list(self.clients):
            try:
                await ws.send_text(text)
            except Exception:
                self.clients.discard(ws)

    def state_msg(self) -> dict:
        return {"type": "state", "state": self.state, "lang": self.lang, "tts": self.tts_on}

    def set_state(self, state: str) -> None:
        self.state = state
        self.send(self.state_msg())

    def log(self, msg: str, kind: str = "info") -> None:
        print(f"[{kind}] {msg}", flush=True)
        self.send({"type": "log", "kind": "info" if kind == "start" else kind, "msg": msg})

    # ---- 開始／停止 ----
    def start(self, lang: str) -> None:
        with self.lock:
            if self.state != "idle":
                self.log("已經在執行中，請先停止", "warn")
                return
            self.lang = lang
            self.stop_event = threading.Event()
            self.set_state("loading")
            self.worker = threading.Thread(target=self._run, args=(lang, self.stop_event), daemon=True)
            self.worker.start()

    def stop(self) -> None:
        with self.lock:
            if self.state in ("loading", "running") and self.stop_event:
                self.set_state("stopping")
                self.stop_event.set()
        self.speaker.clear()

    # ---- 配音 ----
    def tts_device(self, cfg: dict, out: dict | None = None) -> str | None:
        out = out or env.default_output()
        if not out["multi"] and out["name"]:
            self.physical_output = out["name"]
        return env.tts_output(cfg.get("output_device", ""), self.physical_output)

    def configure_tts(self) -> str | None:
        cfg = load_config()["tts"]
        device = self.tts_device(cfg)
        self.speaker.configure(cfg, device)
        return device

    def set_tts(self, on: bool) -> None:
        self.tts_on = on
        if on:
            device = self.configure_tts()
            if device is None:
                self.log("找不到可以播配音的輸出裝置", "error")
            else:
                self.log(f"配音開啟：只念之後的新句子，播到「{device}」")
            self.speaker.preload()
        else:
            self.speaker.clear()
            self.log("配音關閉")
        self.send(self.state_msg())

    def on_source(self, s) -> None:
        """先顯示原文（D3）：辨識完就送，譯文翻好再用 segment 取代。"""
        added_source = None
        if s.revises is not None and s.revises in self.shown:
            added_source = added_part(self.shown[s.revises][0], s.source)
        self.send({"type": "source", "id": s.id, "start": s.start, "end": s.end, "source": s.source,
                   "revises": s.revises, "added_source": added_source})

    def on_partial(self, s, text: str) -> None:
        """譯文逐字出現（D4）：送目前要顯示的譯文。合併句還沒翻超過上一句時先不送（畫面繼續顯示原文）。"""
        if s.revises is not None and s.revises in self.shown:
            old = self.shown[s.revises][1]
            added = added_part(old, text)
            if added is not None:
                if not added:
                    return
                text = f"…{added}"
            elif is_prefix(text, old):
                return
        self.send({"type": "partial", "id": s.id, "target": text})

    def on_segment(self, s) -> None:
        # 合併重翻（D1）：開頭和上一句相同時，目前字幕只顯示新增部分、配音只念新增部分
        added = added_source = None
        if s.revises is not None and s.revises in self.shown:
            old_source, old_target = self.shown[s.revises]
            added = added_part(old_target, s.target)
            added_source = added_part(old_source, s.source)
        if not s.dropped:
            self.shown[s.id] = (s.source, s.target)
        self.send({"type": "segment", **s.to_dict(), "added": added, "added_source": added_source})
        if self.tts_on and not s.dropped and s.target.strip():
            self.speaker.submit(s.id, s.target, s.revises)

    def _load_asr(self, cfg: dict, lang: str):
        from .asr import create_asr
        asr_cfg = asr_config(cfg, lang)
        key = (asr_cfg["engine"], asr_cfg["model"])
        if self.asr_key != key:
            self.unload_asr()  # 先卸載舊的再載入新的，記憶體已接近上限
            self.log(f"載入 ASR：{asr_cfg['model']} …")
            self.asr, self.asr_key = create_asr(asr_cfg), key
        return self.asr

    def unload_asr(self) -> None:
        if self.asr is not None:
            old, self.asr, self.asr_key = self.asr, None, None
            old.unload()
            self.log(f"已卸載 ASR：{old.name}")

    def asr_info(self) -> dict:
        import mlx.core as mx
        return {"loaded": self.asr.name if self.asr else None,
                "mlx_memory": mx.get_active_memory()}  # ASR 用的 MLX 記憶體（位元組；Kokoro 用 torch，不算在內）

    def _run(self, lang: str, stop: threading.Event) -> None:
        try:
            cfg = load_config()
            session = Session(SessionOptions(lang=lang, live=True, device=self.device), cfg, self.log)
            asr = self._load_asr(cfg, lang)
            if stop.is_set():
                return
            from .translate import create_translator
            self.log("連線 Ollama、載入翻譯模型 …")
            try:
                translator = create_translator(cfg["translate"], lang, load_glossary())
            except httpx.ConnectError:
                self.log(f"連不到 Ollama（{cfg['translate'].get('host')}）：請到「模型與環境」頁啟動", "error")
                return
            if stop.is_set():
                return
            self.set_state("running")
            if self.tts_on:
                self.configure_tts()  # 套用最新的設定（聲音、輸出裝置）
            self.speaker.condense = getattr(translator, "condense", None)  # 配音精簡版（config 的 tts.condense）
            self.speaker.reset_stats()
            self.shown.clear()
            summary = session.run(asr, translator, self.on_segment, stop, self.on_source, self.on_partial)
            self.send({**summary, "log": str(session.out_path.relative_to(ROOT))})
            if msg := self.speaker.summary():
                self.log(msg)
        except Exception as e:  # 錄音裝置找不到等等，顯示在網頁上
            self.log(f"{type(e).__name__}: {e}", "error")
        finally:
            self.speaker.condense = None
            self.set_state("idle")


def create_app(device: str = "BlackHole") -> FastAPI:
    hub = Hub(device)
    ollama = env.Ollama(load_config()["translate"].get("host", "http://localhost:11434"))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        hub.stop()
        ollama.stop()  # 只會關掉這裡開的 ollama serve

    app = FastAPI(title="地端語音翻譯", lifespan=lifespan)
    app.state.hub = hub

    def need_idle(what: str) -> None:
        if hub.state != "idle":
            raise HTTPException(409, f"翻譯進行中，請先停止再{what}")

    def run(fn, *args):
        """執行操作；預期內的錯誤回 400，訊息顯示在網頁上。"""
        try:
            return fn(*args)
        except (RuntimeError, ValueError, StopIteration, httpx.HTTPError) as e:
            raise HTTPException(400, str(e) or type(e).__name__)

    # ---- 模型與環境 ----
    @app.get("/api/env")
    def get_env() -> dict:
        cfg = load_config()
        model = cfg["translate"]["model"]
        out = env.default_output()
        return {
            "state": hub.state,
            "ollama": {**ollama.status(model), "model": model},
            "asr": {"current": {lang: cfg["asr"][lang]["model"] for lang in ("en", "ja")},
                    "options": env.list_asr_models(), **hub.asr_info()},
            "audio": {"device": hub.device, "input": env.blackhole_input(hub.device),
                      "default_output": out["name"], "multi": out["multi"]},
            "tts": {"on": hub.tts_on, "voice": f"{cfg['tts']['engine']}:{cfg['tts']['voice']}",
                    "options": list_voices(), "output_device": cfg["tts"].get("output_device", ""),
                    "devices": env.output_devices(), "resolved": hub.tts_device(cfg["tts"], out),
                    "loaded": hub.speaker.loaded()},
        }

    @app.post("/api/ollama/start")
    def ollama_start() -> dict:
        return {"msg": run(ollama.start)}

    @app.post("/api/ollama/stop")
    def ollama_stop() -> dict:
        need_idle("關閉 Ollama")
        return {"msg": run(ollama.stop)}

    @app.post("/api/ollama/load")
    def ollama_load() -> dict:
        t = load_config()["translate"]
        run(ollama.load, t["model"], t.get("keep_alive", "30m"))
        return {"msg": f"已載入 {t['model']}"}

    @app.post("/api/ollama/unload")
    def ollama_unload() -> dict:
        need_idle("卸載翻譯模型")
        model = load_config()["translate"]["model"]
        run(ollama.unload, model)
        return {"msg": f"已卸載 {model}"}

    @app.put("/api/asr")
    def put_asr(lang: str = Body(...), model: str = Body(...)) -> dict:
        if lang not in ("en", "ja") or model not in env.list_asr_models()[lang]:
            raise HTTPException(400, "語言或模型不在清單裡")
        run(env.set_asr_model, lang, model)
        hub.log(f"{'英文' if lang == 'en' else '日文'} ASR 改成 {model}（下次開始時生效）")
        return {"msg": "已寫入 config.yaml，下次開始時生效"}

    @app.post("/api/asr/unload")
    def asr_unload() -> dict:
        need_idle("卸載 ASR")
        with hub.lock:
            hub.unload_asr()
        return {"msg": "已卸載 ASR"}

    @app.put("/api/tts")
    def put_tts(voice: str | None = Body(None), output_device: str | None = Body(None)) -> dict:
        values = {}
        if voice is not None:
            if voice not in list_voices():
                raise HTTPException(400, "聲音不在清單裡")
            values["engine"], values["voice"] = voice.split(":", 1)
        if output_device is not None:
            if output_device and output_device not in env.output_devices():
                raise HTTPException(400, "輸出裝置不在清單裡")
            values["output_device"] = output_device
        if not values:
            raise HTTPException(400, "沒有要改的設定")
        run(env.set_tts, values)
        device = hub.configure_tts()  # 下一句就生效（換聲音會先載入新模型）
        hub.log("配音設定已更新：" + (f"{voice}，" if voice else "") + f"播到「{device}」")
        return {"msg": "已寫入 config.yaml，下一句就生效"}

    @app.post("/api/tts/test")
    def tts_test() -> dict:
        device = hub.configure_tts()
        if device is None:
            raise HTTPException(400, "找不到可以播配音的輸出裝置")
        hub.speaker.submit("test", "這是配音測試。字幕翻好之後，會用這個聲音念出來。")
        return {"msg": f"試聽中（播到「{device}」；第一次要先載入模型）"}

    @app.post("/api/tts/say")
    def tts_say(text: str = Body(..., embed=True)) -> dict:
        """重播某一句（配音關著也可以）；正在念別句時排到最後面。"""
        if not text.strip():
            raise HTTPException(400, "沒有文字")
        device = hub.configure_tts()
        if device is None:
            raise HTTPException(400, "找不到可以播配音的輸出裝置")
        hub.speaker.submit("replay", text)
        return {"msg": f"重播（播到「{device}」）"}

    @app.post("/api/tts/unload")
    def tts_unload() -> dict:
        if hub.tts_on:
            raise HTTPException(409, "配音開著，請先到字幕頁關閉配音")
        name = hub.speaker.unload()
        return {"msg": f"已卸載 TTS：{name}" if name else "TTS 沒有載入"}

    @app.post("/api/audio/beep")
    def audio_beep() -> dict:
        need_idle("測試")  # 翻譯時 BlackHole 正在錄音
        return run(env.beep_test, hub.device)

    @app.get("/api/srt/{name}")
    def get_srt(name: str, bilingual: bool = False) -> Response:
        """把 runs/<name> 的執行紀錄轉成 SRT 下載（B2）。只接受 runs/ 底下的 .jsonl 檔名。"""
        runs = ROOT / "runs"
        path = runs / name
        if not name.endswith(".jsonl") or path.parent != runs or not path.is_file():
            raise HTTPException(404, "找不到這份執行紀錄")
        out = path.stem + (".bilingual.srt" if bilingual else ".srt")
        return Response(to_srt(read_log(path), bilingual), media_type="application/x-subrip; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{out}"'})

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket) -> None:
        await ws.accept()
        hub.loop = asyncio.get_running_loop()
        hub.clients.add(ws)
        await ws.send_text(json.dumps(hub.state_msg()))
        try:
            while True:
                msg = json.loads(await ws.receive_text())
                if msg.get("type") == "start" and msg.get("lang") in ("en", "ja"):
                    hub.start(msg["lang"])
                elif msg.get("type") == "stop":
                    hub.stop()
                elif msg.get("type") == "tts":
                    await asyncio.to_thread(hub.set_tts, bool(msg.get("on")))
        except WebSocketDisconnect:
            hub.clients.discard(ws)

    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
    return app


def main() -> None:
    p = argparse.ArgumentParser(description="地端語音翻譯：本機網頁")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--device", default="BlackHole", help="錄音裝置名稱（部分符合即可）")
    args = p.parse_args()
    print(f"打開 http://127.0.0.1:{args.port}", flush=True)
    # 只聽本機，不對區網開放
    uvicorn.run(create_app(args.device), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
