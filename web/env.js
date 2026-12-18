// 分頁切換＋「模型與環境」頁
"use strict";

const envPage = document.querySelector("#page-env");
let envTimer = null;

document.querySelectorAll(".tabs button").forEach((tab) => {
  tab.addEventListener("click", () => {
    document.querySelectorAll(".tabs button").forEach((t) => t.setAttribute("aria-selected", t === tab));
    document.querySelector("#page-subs").hidden = tab.dataset.page !== "subs";
    envPage.hidden = tab.dataset.page !== "env";
    clearInterval(envTimer);
    if (!envPage.hidden) {
      loadEnv();
      envTimer = setInterval(loadEnv, 5000); // 看得到這頁時每 5 秒更新一次
    }
  });
});

const gb = (n) => `${(n / 1024 ** 3).toFixed(1)} GB`;
const short = (repo) => repo.split("/").pop();

function li(text, cls) {
  const el = document.createElement("li");
  el.textContent = text;
  if (cls) el.className = cls;
  return el;
}

function setStatus(el, ok, text, neutral = false) {
  el.className = `status ${ok ? "ok" : neutral ? "muted" : "bad"}`;
  el.textContent = `${ok ? "●" : "○"} ${text}`;
}

function show(sel, on) {
  document.querySelector(sel).hidden = !on;
}

async function loadEnv() {
  let env;
  try {
    const r = await fetch("/api/env");
    env = await r.json();
  } catch {
    document.querySelector("#env-updated").textContent = "連不到後端";
    return;
  }
  const busy = env.state !== "idle";
  show("#env-busy", busy);

  // ---- Ollama ----
  const o = env.ollama;
  const card = document.querySelector("#env-ollama");
  const detail = card.querySelector(".detail");
  detail.replaceChildren();
  if (o.running) {
    setStatus(card.querySelector(".status"), true,
      `執行中（${o.version ?? "版本不明"}${o.owned ? "，由這個網頁啟動" : ""}）`);
    if (!o.has_model) detail.append(li(`還沒下載 ${o.model}：請執行 ollama pull ${o.model}`, "bad"));
    const mine = o.loaded.find((m) => m.name === o.model);
    detail.append(li(mine
      ? `${o.model} 已載入，佔用 ${gb(mine.vram || mine.size)}，閒置到 ${new Date(mine.expires_at).toLocaleTimeString("zh-TW", { hour12: false })} 自動卸載`
      : `${o.model} 未載入（第一次翻譯前會自動載入，約需幾秒）`));
    for (const m of o.loaded.filter((m) => m.name !== o.model)) {
      detail.append(li(`其他已載入的模型：${m.name}（${gb(m.vram || m.size)}）`, "warn-text"));
    }
  } else {
    setStatus(card.querySelector(".status"), false, o.installed ? "沒在跑" : "沒有安裝 ollama");
  }
  const loaded = o.running && o.loaded.some((m) => m.name === o.model);
  enable("ollama/start", !o.running && o.installed);
  enable("ollama/load", o.running && o.has_model && !loaded);
  enable("ollama/unload", o.running && loaded && !busy);
  enable("ollama/stop", o.owned && !busy);
  document.querySelector('[data-act="ollama/stop"]').title =
    o.running && !o.owned ? "只關閉這個網頁啟動的 Ollama；Ollama App 請自己關" : "";

  // ---- ASR ----
  for (const lang of ["en", "ja"]) {
    const sel = document.querySelector(`#asr-${lang}`);
    if (document.activeElement === sel) continue; // 使用者正在選，不要蓋掉
    sel.replaceChildren(...env.asr.options[lang].map((m) => new Option(m, m)));
    if (!env.asr.options[lang].includes(env.asr.current[lang])) {
      sel.prepend(new Option(`${env.asr.current[lang]}（快取裡找不到）`, env.asr.current[lang]));
    }
    sel.value = env.asr.current[lang];
  }
  const asrCard = document.querySelector("#env-asr");
  setStatus(asrCard.querySelector(".status"), !!env.asr.loaded,
    env.asr.loaded
      ? `已載入 ${env.asr.loaded}（MLX 記憶體 ${gb(env.asr.mlx_memory)}）`
      : `目前沒有載入 ASR，按「開始」時才載入（MLX 記憶體 ${gb(env.asr.mlx_memory)}）`, true);
  enable("asr/unload", !!env.asr.loaded && !busy);

  // ---- 配音 ----
  const t = env.tts;
  const voiceSel = document.querySelector("#tts-voice");
  if (document.activeElement !== voiceSel) {
    voiceSel.replaceChildren(...t.options.map((v) => new Option(v.replace(":", "："), v)));
    voiceSel.value = t.voice;
  }
  const devSel = document.querySelector("#tts-device");
  if (document.activeElement !== devSel) {
    devSel.replaceChildren(
      new Option(`自動（系統預設輸出${t.output_device ? "" : `，目前是 ${t.resolved ?? "沒有"}`}）`, ""),
      ...t.devices.map((d) => new Option(d, d)));
    if (t.output_device && !t.devices.includes(t.output_device)) {
      devSel.append(new Option(`${t.output_device}（找不到，新接的裝置要重開 lt-web）`, t.output_device));
    }
    devSel.value = t.output_device;
  }
  setStatus(document.querySelector("#env-tts .status"), !!t.loaded,
    `${t.loaded ? `已載入 ${t.loaded}` : "目前沒有載入 TTS，打開配音或試聽時才載入"}｜配音${t.on ? "開著" : "關著"}，播到「${t.resolved ?? "沒有可用的裝置"}」`,
    true);
  enable("tts/test", !!t.resolved);
  enable("tts/unload", !!t.loaded && !t.on);

  // ---- BlackHole ----
  const a = env.audio;
  const ad = document.querySelector("#env-audio .detail");
  ad.replaceChildren(
    li(a.input ? `錄音裝置：${a.input}` : `找不到錄音裝置「${a.device}」：BlackHole 裝好了嗎？`, a.input ? "ok" : "bad"),
    li(a.multi
      ? `系統聲音輸出：${a.default_output}（多重輸出裝置）`
      : `系統聲音輸出：${a.default_output ?? "不明"}——不是多重輸出裝置，錄不到 YouTube 的聲音。到「系統設定 → 聲音 → 輸出」選「多重輸出裝置」`,
    a.multi ? "ok" : "bad"),
  );
  enable("audio/beep", !!a.input && !busy);
  document.querySelector("#env-updated").textContent =
    `更新於 ${new Date().toLocaleTimeString("zh-TW", { hour12: false })}`;
}

function enable(act, on) {
  const b = document.querySelector(`[data-act="${act}"]`);
  if (!b.dataset.running) b.disabled = !on;
}

async function call(method, url, body) {
  const r = await fetch(url, {
    method,
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail ?? `HTTP ${r.status}`);
  return data;
}

envPage.querySelectorAll("[data-act]").forEach((btn) => {
  btn.addEventListener("click", async () => {
    const act = btn.dataset.act;
    const label = btn.textContent;
    btn.dataset.running = "1";
    btn.disabled = true;
    btn.textContent = `${label}…`;
    const msg = document.querySelector("#env-msg");
    try {
      const res = await call("POST", `/api/${act}`);
      if (act === "audio/beep") {
        const out = document.querySelector("#env-audio .result");
        out.className = `result ${res.ok ? "ok" : "bad"}`;
        out.textContent = res.ok
          ? `✓ 錄得到（音量峰值 ${res.peak}）：系統的聲音有送進 BlackHole`
          : "✗ 錄不到：系統的聲音沒有送進 BlackHole。確認系統輸出是「多重輸出裝置」，而且裡面有勾選 BlackHole 2ch";
      } else {
        msg.textContent = res.msg;
      }
    } catch (e) {
      msg.textContent = `失敗：${e.message}`;
    } finally {
      delete btn.dataset.running;
      btn.textContent = label;
      loadEnv();
    }
  });
});

document.querySelectorAll("#env-asr select").forEach((sel) => {
  sel.addEventListener("change", async () => {
    const msg = document.querySelector("#env-msg");
    try {
      msg.textContent = (await call("PUT", "/api/asr", { lang: sel.dataset.lang, model: sel.value })).msg;
    } catch (e) {
      msg.textContent = `失敗：${e.message}`;
    }
    sel.blur();
    loadEnv();
  });
});

document.querySelectorAll("#env-tts select").forEach((sel) => {
  sel.addEventListener("change", async () => {
    const msg = document.querySelector("#env-msg");
    try {
      msg.textContent = (await call("PUT", "/api/tts", { [sel.dataset.key]: sel.value })).msg;
    } catch (e) {
      msg.textContent = `失敗：${e.message}`;
    }
    sel.blur();
    loadEnv();
  });
});

document.querySelector("#env-refresh").addEventListener("click", loadEnv);
