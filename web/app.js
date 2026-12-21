// 字幕頁：連 WebSocket、開始／停止、顯示字幕（修正的句子直接取代舊的那行）
"use strict";

const $ = (sel) => document.querySelector(sel);
const STATE_TEXT = { idle: "待命", loading: "載入模型中…", running: "翻譯中", stopping: "停止中…" };

let ws = null;
let state = "idle";

function fmtTime(s) {
  const m = Math.floor(s / 60);
  return `${String(m).padStart(2, "0")}:${(s % 60).toFixed(1).padStart(4, "0")}`;
}

function connect() {
  ws = new WebSocket(`ws://${location.host}/ws`);
  ws.onopen = () => setConn(true);
  ws.onclose = () => {
    setConn(false);
    setState("idle");
    setTimeout(connect, 2000); // 後端重啟後自動重連
  };
  ws.onmessage = (ev) => handle(JSON.parse(ev.data));
}

function setConn(on) {
  const el = $("#conn");
  el.textContent = on ? "已連線" : "未連線";
  el.className = `pill ${on ? "on" : "off"}`;
  $("#toggle").disabled = !on;
  $("#tts").disabled = !on;
}

function setState(s, lang, tts) {
  state = s;
  if (tts !== undefined) $("#tts").checked = tts;
  $("#state").textContent = STATE_TEXT[s] ?? s;
  const btn = $("#toggle");
  const active = s !== "idle";
  btn.textContent = active ? "停止" : "開始";
  btn.classList.toggle("stop", active);
  btn.disabled = s === "stopping" || ws?.readyState !== WebSocket.OPEN;
  document.querySelectorAll('input[name="lang"]').forEach((r) => {
    r.disabled = active;
    if (lang && active) r.checked = r.value === lang;
  });
}

function handle(msg) {
  switch (msg.type) {
    case "state":
      setState(msg.state, msg.lang, msg.tts);
      break;
    case "tts":
      showTts(msg);
      break;
    case "log":
      addLog(msg.msg, msg.kind);
      break;
    case "source":
      showSource(msg);
      break;
    case "partial":
      showPartial(msg);
      break;
    case "segment":
      showSegment(msg);
      break;
    case "summary": {
      const avg = msg.lag_avg_s != null ? `，平均落後 ${msg.lag_avg_s}s、最多 ${msg.lag_max_s}s` : "";
      addLog(`完成：${msg.segments} 段（略過 ${msg.dropped}）${avg}；紀錄 ${msg.log}`);
      showSrt(msg.log);
      break;
    }
  }
}

function addLog(text, kind = "info") {
  const li = document.createElement("li");
  li.className = kind;
  li.textContent = `${new Date().toLocaleTimeString("zh-TW", { hour12: false })}  ${text}`;
  $("#logs").prepend(li);
}

function showSegment(s) {
  const li = document.createElement("li");
  li.dataset.id = s.id;
  if (s.dropped) li.classList.add("dropped");
  if (s.revises != null) li.classList.add("revised");

  const time = document.createElement("span");
  time.className = "time";
  time.textContent = fmtTime(s.start);
  const target = document.createElement("span");
  target.className = "target";
  target.textContent = s.dropped ? `（略過：${s.dropped}）` : s.target;
  const lag = document.createElement("span");
  lag.className = "lag";
  lag.textContent = s.lag != null ? `落後 ${s.lag.toFixed(1)}s` : "";
  const source = document.createElement("span");
  source.className = "source";
  source.textContent = s.source;
  li.append(time, target, lag, source);
  if (!s.dropped) {
    const replay = document.createElement("button");
    replay.type = "button";
    replay.className = "replay";
    replay.textContent = "▶";
    replay.title = "重播這句的配音";
    replay.setAttribute("aria-label", "重播這句的配音");
    replay.addEventListener("click", () => replaySentence(s.target));
    li.append(replay);
  }

  const old = s.revises != null && $(`#history li[data-id="${s.revises}"]`);
  if (old) old.replaceWith(li);
  else $("#history").prepend(li);

  if (s.dropped) return; // 略過的片段不蓋掉目前的字幕
  if (pending?.id === s.id) pending = null;
  const cur = $("#current");
  cur.classList.remove("empty");
  cur.querySelector(".target").classList.remove("pending");
  // 合併句（D1）：開頭和上一句相同時只顯示新增部分，前面加「…」表示接著上一句；歷史紀錄仍是整句
  const cont = s.revises != null && s.added != null;
  cur.querySelector(".target").textContent = cont && s.added ? `…${s.added}` : s.target;
  cur.querySelector(".source").textContent = cont && s.added_source ? `…${s.added_source}` : s.source;
  cur.querySelector(".meta").textContent =
    `${fmtTime(s.start)}–${fmtTime(s.end)}` +
    (s.lag != null ? `｜落後 ${s.lag.toFixed(1)} 秒` : "") +
    (cont ? "｜↻ 接上一句" : s.revises != null ? "｜↻ 修正上一句" : "");
  syncPip();
}

// 先顯示原文（D3）：辨識完就把原文放在譯文的位置（淡色，「只顯示譯文」時也看得到），譯文到了再換掉
let pending = null; // 還沒翻完的那段：{ id, source }（D3、D4）

function showSource(s) {
  pending = { id: s.id, source: s.revises != null && s.added_source ? `…${s.added_source}` : s.source };
  const cur = $("#current");
  cur.classList.remove("empty");
  const target = cur.querySelector(".target");
  target.classList.add("pending");
  target.textContent = s.revises != null && s.added_source ? `…${s.added_source}` : s.source;
  cur.querySelector(".source").textContent = "";
  cur.querySelector(".meta").textContent = `${fmtTime(s.start)}–${fmtTime(s.end)}｜翻譯中…`;
  syncPip();
}

// 譯文逐字出現（D4）：翻譯中收到目前翻到的譯文，原文移回下面那行
function showPartial(p) {
  if (pending?.id !== p.id) return;
  const cur = $("#current");
  const target = cur.querySelector(".target");
  target.classList.remove("pending");
  target.textContent = p.target;
  cur.querySelector(".source").textContent = pending.source;
  syncPip();
}

// 浮動字幕（B1）：Document Picture-in-Picture 開一個置頂小視窗，放一份「目前字幕」的複本。
// 原頁面的 #current 不搬走，兩邊各顯示一份。
let pipWin = null;

function syncPip() {
  if (!pipWin) return;
  pipWin.document.body.replaceChildren($("#current").cloneNode(true));
  applyView(pipWin.document.body);
}

// 字級、只顯示譯文（B4）：套在原頁面和浮動字幕，記在 localStorage
const view = {
  scale: Number(localStorage.getItem("subScale")) || 1,
  targetOnly: localStorage.getItem("targetOnly") === "1",
};

function applyView(body) {
  body.style.setProperty("--sub-scale", view.scale);
  body.classList.toggle("target-only", view.targetOnly);
}

function setView() {
  view.scale = Number($("#sub-scale").value);
  view.targetOnly = $("#target-only").checked;
  localStorage.setItem("subScale", view.scale);
  localStorage.setItem("targetOnly", view.targetOnly ? "1" : "0");
  applyView(document.body);
  if (pipWin) applyView(pipWin.document.body);
}

$("#sub-scale").value = view.scale;
$("#target-only").checked = view.targetOnly;
applyView(document.body);
$("#sub-scale").addEventListener("input", setView);
$("#target-only").addEventListener("change", setView);

// 匯出 SRT（B2）：停止後顯示下載連結；log 是 runs/<檔名>.jsonl
function showSrt(log) {
  const name = encodeURIComponent(log.split("/").pop());
  $("#srt-target").href = `/api/srt/${name}`;
  $("#srt-bilingual").href = `/api/srt/${name}?bilingual=1`;
  $("#srt").hidden = false;
}

async function togglePip() {
  if (pipWin) {
    pipWin.close();
    return;
  }
  try {
    pipWin = await documentPictureInPicture.requestWindow({ width: 640, height: 240 });
  } catch (e) {
    addLog(`浮動字幕開不起來：${e.message}`, "error");
    return;
  }
  const link = pipWin.document.createElement("link");
  link.rel = "stylesheet";
  link.href = new URL("style.css", location.href).href;
  pipWin.document.head.append(link);
  pipWin.document.title = "字幕";
  pipWin.document.body.classList.add("pip");
  syncPip();
  $("#pip").textContent = "關閉浮動字幕";
  pipWin.addEventListener("pagehide", () => {
    pipWin = null;
    $("#pip").textContent = "浮動字幕";
  });
}

if ("documentPictureInPicture" in window) {
  $("#pip").hidden = false;
  $("#pip").addEventListener("click", togglePip);
}

// 配音狀態標在歷史字幕那一行的最前面
const TTS_MARK = {
  queued: ["…", "等著念"], playing: ["🔊", "念到這句"], done: ["✓", "念完了"],
  dropped: ["✕", "排太多句，這句沒念"], skipped: ["✕", "配音關閉或停止，沒念"],
  replaced: ["↻", "改念修正後的句子"], error: ["!", "配音失敗，看訊息區"],
};

function showTts(m) {
  if (typeof m.id === "string") return; // 試聽、重播不標在字幕上
  const li = $(`#history li[data-id="${m.id}"]`);
  if (!li) return;
  let mark = li.querySelector(".tts");
  if (!mark) {
    mark = document.createElement("span");
    mark.className = "tts";
    li.prepend(mark);
  }
  const [icon, text] = TTS_MARK[m.status] ?? ["?", m.status];
  mark.textContent = icon;
  if (m.status === "playing") {
    mark.title = `${text}：合成 ${m.synth}s、長 ${m.duration}s${m.speed !== 1 ? `、${m.speed} 倍速` : ""}`
      + (m.spoken ? `\n念精簡版（改寫 ${m.condense}s）：${m.spoken}` : "");
  } else if (m.status !== "done" || !mark.title.startsWith(TTS_MARK.playing[1])) {
    mark.title = text;
  } else {
    mark.title = mark.title.replace(TTS_MARK.playing[1], text); // 念完後保留合成資訊
  }
  mark.dataset.status = m.status;
}

async function replaySentence(text) {
  try {
    const r = await fetch("/api/tts/say", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    });
    if (!r.ok) addLog(`重播失敗：${(await r.json().catch(() => ({}))).detail ?? r.status}`, "error");
  } catch {
    addLog("重播失敗：連不到後端", "error");
  }
}

$("#tts").addEventListener("change", (e) => {
  ws.send(JSON.stringify({ type: "tts", on: e.target.checked }));
});

$("#toggle").addEventListener("click", () => {
  if (state === "idle") {
    const lang = document.querySelector('input[name="lang"]:checked').value;
    $("#history").replaceChildren();
    $("#srt").hidden = true;
    ws.send(JSON.stringify({ type: "start", lang }));
  } else {
    ws.send(JSON.stringify({ type: "stop" }));
  }
});

setConn(false);
connect();
