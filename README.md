# 地端語音翻譯範例

把 YouTube 上的英文或日文影片，在本機即時辨識並翻成繁體中文（臺灣用語）。完全不呼叫雲端 API。

- 規劃：[技術規劃.md](技術規劃.md)
- 教學：[第一階段教學.md](第一階段教學.md)（各站技術說明＋動手練習）、[第二階段教學.md](第二階段教學.md)（網頁、模型管理、配音）
- 流程：YouTube 聲音 → silero-vad 切段 → ASR（Whisper／Parakeet）→ Ollama `qwen3:8b` 翻譯

## 進度

| 階段 | 內容 | 狀態 |
|---|---|---|
| 第一階段 | 聲音 → ASR → 翻譯，終端機輸出＋JSONL 紀錄 | ✅ 完成（含 ASR 比較，見下方） |
| 即時擷取 | 用 BlackHole 擷取電腦正在播的聲音（`--live`） | ✅ 完成（2026-12-17 用 YouTube＋耳機實測：平均落後 1.99 秒、最多 2.59 秒） |
| 第二階段 | 網頁字幕＋可開關的 TTS | ✅ 完成（`lt-web` 網頁字幕、「模型與環境」頁、配音；2026-12-18 使用者實測通過） |

### 下次從這裡繼續

（2026-12-18 的狀態：第二階段完成，使用者實測通過，已 commit 並 push）

**第二階段已確認的做法**（2026-12-18 使用者確認）：
- 聲音來源用 **B**：沿用 `--live`，YouTube 照常在瀏覽器播，不嵌入播放器（原規劃 A 的「跟著播放位置」「原音調小 20%」都不做）。
- **TTS 由後端直接播到耳機**（sounddevice 指定實體輸出裝置，不經過 BlackHole），避免配音被錄回去再翻一次。
- 步驟：2-0 抽出 `session.py` ✅／2-1 `server.py` ✅／2-2 網頁字幕 ✅／2-3 模型與環境頁 ✅／2-4 TTS 介面（Kokoro、`say`）✅／2-5 配音開關＋後端播放佇列 ✅／2-6 比較 TTS ✅（預設改用 Kokoro v1.1-zh 的 `zf_001`）。
- **優化 A1～A3**（配音跟不上英文新聞）✅ 完成：念精簡版、邊播邊合成、依排隊長度加速（2026-12-18 回放跑分通過、使用者實測有感）。
- **下一步**：還沒決定。其他優化與調教的候選清單在 `優化建議.md`；其他練習題目在 `其他地端練習範例.md`。

- 和規劃不同的地方整理在 `技術規劃.md` 第 15 節。
- （可選）換一則沒測過的新聞跑 `--live`，確認合併、外語判斷的規則不是只對測過的幾支影片有效；處理下方的「已知問題」。

## 怎麼執行

```bash
# 1. Ollama 要先在跑（Ollama App 開著，或另開終端機執行 ollama serve）
ollama list                # 要看到 qwen3:8b

# 2. 在本資料夾執行（第一次會自動建立 .venv）
uv run lt-cli "https://www.youtube.com/watch?v=eyXmS8ozKXc" --lang ja
uv run lt-cli yzQ_J3BsU3o --lang en --duration 60      # 只跑前 60 秒
uv run lt-cli yzQ_J3BsU3o --lang en --speed 0          # 全速處理，不模擬即時
```

| 參數 | 說明 |
|---|---|
| `--lang en\|ja` | 影片語言（必填，不讓 Whisper 自己猜） |
| `--speed` | 播放速度，預設 1；0 表示全速（不計算落後秒數） |
| `--start`、`--duration` | 從第幾秒開始、只跑幾秒 |
| `--asr-engine`、`--asr-model` | 換 ASR 模型做比較（見下方） |
| `--tag` | 加在紀錄檔名後面 |

- 音訊會下載到 `media/<影片ID>.wav`，第二次就不用再下載。
- 每次執行的結果寫在 `runs/*.jsonl`：第一行是設定（meta），中間每段一行（segment），最後一行是統計（summary）。
- 輸出裡的 `✂` 表示這段太長、被強制切開（不是自然停頓）。
- `↻ 修正上一句`：前一段看起來沒講完（沒有句號、以「...」結尾、很短），或英文下一段用小寫開頭（Whisper 常在切點加句號，所以要看下一段），就把兩段合起來重翻，取代前一句。最多合併兩段，合併完就不再往下接。日文因為 Parakeet 每段結尾都加「。」，改看「。」前面的字：以です／ます／た／だ／か／ね／よ 等結尾才算講完，以で／に／ず／ほか／など 或名詞結尾就當成沒講完；合併時把多加的「。」換成「、」。兩段之間停頓超過 1 秒就不合併（`merge.max_gap_s`）。重翻時會把前半段上一次的譯文給模型參考，讓地名、人名前後一致。
- `（略過：foreign?）`：日文影片裡的外語片段（受訪者講英文或當地語言），Parakeet 會聽成一長串片假名，或很長的片段只聽出幾個字。這類片段不翻譯，也不跟前後合併。判斷方式：片假名連續 12 個字以上、片假名占 75% 以上，或每秒不到 2.5 個字（`pipeline.py` 的 `looks_foreign_ja`）。每段還是一到就翻，字幕不會變慢。不想合併就加 `--no-merge`；參數在 `config.yaml` 的 `merge`。

## 網頁版（第二階段）

```bash
uv run lt-web          # 然後打開 http://127.0.0.1:8765（只開放本機連線）
```

- **字幕頁**：選語言 → 按「開始」→ 在瀏覽器播放 YouTube。「↻」表示這句是把前一句合起來重翻、已取代舊的那行。按「停止」後會顯示統計和紀錄檔（`runs/*_live_*.jsonl`）。
- **模型與環境頁**（每 5 秒自動更新）：
  - Ollama：沒在跑時按「啟動」會在背景執行 `ollama serve`；「關閉 Ollama」只關這個網頁開的，Ollama App 不動；關掉 `lt-web` 時也會一起關掉它開的 `ollama serve`。可以預先載入、卸載 `qwen3:8b`。
  - ASR：英文、日文各一個下拉選單（Hugging Face 快取裡已下載的 MLX 版 Whisper／Parakeet），選了就寫回 `config.yaml`，下次按「開始」時生效；換模型時先卸載舊的再載入。「卸載 ASR」可以馬上釋放記憶體。
  - BlackHole：檢查錄音裝置、系統聲音輸出是不是多重輸出裝置；「測試錄音」會從系統輸出播一聲提示音（你會聽到），同時從 BlackHole 錄，錄得到才表示 YouTube 的聲音收得到。
  - 配音（TTS）：選聲音、選播到哪個裝置（預設「自動」＝系統預設輸出；系統輸出是多重輸出裝置時，改用之前看到的實體輸出，例如耳機），改了下一句就生效並寫回 `config.yaml`。「試聽」念一句範例；「卸載 TTS」要先關配音。
- **配音**：字幕頁打勾「配音」後，之後翻好的句子會由後端念出來，**直接播到上面選的裝置，不經過 BlackHole**，所以不會被錄回去再翻一次。
  - 念這句的同時先合成下一句；連這句在內排隊 2 句時念快 1.1 倍、3 句以上 1.3 倍（`speed_by_queue`），超過 4 句丟掉最舊的（`config.yaml` 的 `tts`）。
  - **配音念精簡版**（`tts.condense`，預設開）：比 20 字長的句子，先請 qwen3 改寫成短約三成的口語再念，字幕仍顯示完整版。滑鼠移到 🔊／✓ 上可以看念的精簡版。停止時訊息區會顯示「念了幾句、丟掉幾句、念的字數是字幕的幾 %」。
  - 歷史字幕每行左下角的符號：… 等著念、🔊 正在念、✓ 念完、✕ 沒念（排太多被丟掉，或關掉配音／按停止）、↻ 這句還沒念就被修正，改念修正後的句子。滑鼠移上去看合成花了幾秒、語音長度、是否加速、念的精簡版。
  - 每行右邊的「▶」可以重播那句（重新合成，用目前選的聲音；配音關著也能用，正在念別句時排到最後面）。
  - 修正上一句時，如果上一句已經念過，會把合起來的新句子整句再念一次（會重複前半句）。
  - 第一次打開配音或試聽要載入模型（約 2～6 秒；第一次用某個聲音還要下載）。
- 翻譯進行中時，卸載、關閉 Ollama、測試錄音都要先停止。
- 系統聲音輸出一樣要切到「多重輸出裝置」（見下一節）。配音裝置不要選多重輸出裝置（清單裡已經排除），否則會被錄回去。

## 即時擷取（邊看 YouTube 邊翻譯）

macOS 不能直接錄「喇叭正在播的聲音」，要靠虛擬音效卡 BlackHole：系統聲音同時送到耳機和 BlackHole，程式再從 BlackHole 錄。

**一次性設定**

1. 安裝（會要求輸入密碼）：`brew install --cask blackhole-2ch`。裝完如果在聲音裝置裡看不到 BlackHole，請重新開機。
2. 打開「音訊 MIDI 設定」（Audio MIDI Setup）→ 左下角「＋」→「製作多重輸出裝置」。
3. 在右邊勾選你的耳機或喇叭（例如 SBH24）和「BlackHole 2ch」。
   - 「主要裝置」選你的耳機或喇叭。
   - BlackHole 那一列勾選「偏移修正」。
4. 「系統設定」→「聲音」→「輸出」，選剛建立的「多重輸出裝置」。

**使用**

```bash
uv run lt-cli --live --lang en      # 然後在瀏覽器播放 YouTube；Ctrl+C 停止
uv run lt-cli --live --lang ja --duration 60   # 錄 60 秒就停
```

- 第一次使用時，macOS 可能會詢問「終端機」能不能使用麥克風（BlackHole 算輸入裝置），要按允許。程式會等收到第一塊聲音才印出「開始」，請在那之後再播放影片。
- 影片換語言時，要用對應的 `--lang` 重新啟動。
- 用完把聲音輸出切回原本的耳機或喇叭。
- 選「多重輸出裝置」時，鍵盤上的音量鍵沒有作用，音量請在 YouTube 播放器上調整。
- 藍牙耳機斷線後，多重輸出裝置也會沒聲音，要重新連線。

## 換 ASR 模型

預設依語言決定（`config.yaml` 的 `asr.en`、`asr.ja`）：英文用 Whisper turbo，日文用 Parakeet 日文版。臨時換模型用 `--asr-model`，模型名稱有 `parakeet` 就自動用 Parakeet 引擎，否則用 mlx-whisper。

```bash
# 日文改用 Whisper turbo／日文專用 Whisper
uv run lt-cli eyXmS8ozKXc --lang ja --asr-model mlx-community/whisper-large-v3-turbo
uv run lt-cli eyXmS8ozKXc --lang ja --asr-model kaiinui/kotoba-whisper-v2.0-mlx
# 英文改用 Parakeet
uv run lt-cli yzQ_J3BsU3o --lang en --asr-model mlx-community/parakeet-tdt-0.6b-v3
```

## ASR 比較結果（第 1-7 步，2026-12-17）

翻譯固定 `qwen3:8b`，全部用 1 倍速跑。逐句對照在 `runs/compare_en.md`、`runs/compare_ja.md`（用 `scripts/compare.py` 產生；重跑全部用 `scripts/run_asr_compare.sh`）。

**英文**：BBC 曼城財務醜聞（`yzQ_J3BsU3o`，4 分 42 秒，44 段）

| ASR | 平均辨識 | 平均翻譯 | 平均落後 | 最多落後 | 觀察 |
|---|---|---|---|---|---|
| **whisper-large-v3-turbo** | 0.71s | 1.52s | 2.72s | 6.92s | 人名、數字（£8 million、2009）比較準 |
| parakeet-tdt-0.6b-v3 | **0.57s** | 1.71s | 2.78s | 6.72s | 比較快，但切段邊界的字會漏（漏掉 "disguised funding scheme"、編出 "discussion"），人名拼錯（Kaldo Nal Mubarak），數字寫成英文單字 |

**日文**：TBS NHK 懲戒處分（`eyXmS8ozKXc`，1 分鐘，13 段）

| ASR | 平均辨識 | 平均翻譯 | 平均落後 | 最多落後 | 觀察 |
|---|---|---|---|---|---|
| whisper-large-v3-turbo | 0.93s | 1.06s | 2.13s | 3.09s | 1.2 秒的短片段編出「ご視聴ありがとうございました」（被過濾掉，但那段內容也就沒了）；「1分間」聽成「1つ」 |
| kotoba-whisper-v2.0 | 0.80s | 0.89s | 1.85s | 2.82s | 沒有編內容，但「ニュースウオッチ9」聽成「ニュースボッチナイン」、「1分間」聽成「1人」 |
| **parakeet-tdt_ctc-0.6b-ja** | **0.70s** | 0.98s | 1.86s | 2.87s | 最準：節目名稱、「1分間」都對，用字跟 NHK 一樣（ことし）；缺點是每段結尾都加「。」、NHK 變小寫 |

**結論**：英文用 Whisper turbo，日文用 Parakeet 日文版（已設為預設）。每種語言只測了一支影片，換影片後結論可能不同。

> Parakeet 單獨跑一段只要 0.1 秒左右，但在 1 倍速流程裡會在 0.1～0.7 秒之間跳動（推測是 GPU 在片段之間閒置降速），偶爾整次執行都偏慢（曾出現平均 1.6 秒）。改成預設後重跑兩次：平均落後 1.52 秒、1.65 秒。

> 正確與否是用影片標題和完整句子交叉比對判斷的；要更確定，請對照影片聽 `runs/compare_*.md` 裡的句子。

## TTS 比較結果（第 2-6 步，2026-12-18）

用 `scripts/compare_tts.py` 跑：從執行紀錄拿 14 句譯文（英文 BBC 曼城新聞 8 句＋日文 NHK 新聞 6 句），每個聲音都念一遍；念出來的聲音再用 Whisper turbo 轉回文字，和原文比字錯率（數字統一成國字再比）。音檔在 `runs/tts-compare/<時間>/`，音質請自己聽。

```bash
uv run python scripts/compare_tts.py runs/<英文紀錄>.jsonl runs/<日文紀錄>.jsonl --voices kokoro:zf_001,say:Meijia
```

| 聲音 | 載入 | 合成速度（秒／每秒語音） | 語速（字／秒） | 字錯率 | 夾雜英文（Roberto Mancini） |
|---|---|---|---|---|---|
| kokoro:zf_xiaobei（v1.0） | 5.1s | 0.10 | 3.8 | 8.1% | 念不出來（聽成「歐貝多安吉尼」） |
| kokoro:zm_yunjian（v1.0） | 1.5s | 0.10 | 4.4 | 5.5% | 念不出來 |
| **kokoro:zf_001（v1.1-zh）** | 2.2s | 0.11 | 4.2 | **1.6%** | ✓ 念得出來（英文交給 espeak-ng） |
| kokoro:zm_010（v1.1-zh） | 1.9s | 0.10 | 4.2 | 6.2% | ✓ |
| say:Meijia（macOS） | 1.0s | 0.14 | 4.2 | 2.3% | 念得出來，臺灣口音 |

**結論**：預設改用 **Kokoro v1.1-zh 的 `zf_001`**：字錯率最低，也念得出新聞裡常夾的英文人名。合成都很快（念 1 秒只要 0.1 秒合成），差別在聽不聽得懂和口音。美佳是臺灣口音、字錯率也低，可以在「模型與環境」頁切換比較。

- Kokoro 的中文先轉成簡體再合成：讀音一樣，但 jieba 斷詞用簡體詞典，斷得比較準（例如繁體「臺灣的」會斷錯）。字幕仍然顯示繁體。
- Kokoro v1.0（`zf_xiaobei` 這類有名字的聲音）用舊的讀音轉換，夾雜的英文會被當成字母，念不出來；v1.1-zh（`zf_001` 這類編號的聲音）才會把英文交給 espeak-ng。
- 字錯率只代表「Whisper 聽不聽得懂」，不代表自然度；每句只念一次，數字會有幾個百分點的起伏。

## 已知問題

- **配音比原音晚幾秒**：中文配音每秒約念 4.2 字，英文新聞的譯文每秒約 4～5 字。加上精簡版、合成和播放同時進行、依排隊長度加速後，BBC 新聞 282 秒的回放平均晚 5.6 秒、最多 9.7 秒，沒有丟句（改之前平均晚 20 秒、丟 2 句；見 `優化建議.md` A1～A3）。精簡版偶爾像新聞標題；關掉精簡版（`tts.condense: false`）平均晚 11 秒。
- **配音播到的裝置要在 `lt-web` 啟動前就接好**：PortAudio 的裝置清單在程式啟動時就固定了，之後才連上的藍牙耳機要重開 `lt-web` 才看得到。

- **到 10 秒才強制切開的片段落後比較多**（最多約 7 秒）：主播連續講話、人聲機率一直很高時才會發生。可以縮短 `max_segment_s` 或縮小找切點的範圍，但切點品質會變差。
- **一段超過 5 秒就提早切（`dip_prob`）偶爾會切出很短的片段**：日文影片裡切出 1.2 秒的「1分間の動画で」，Whisper 就在這段編內容。
- **合併重翻的範圍太長時，譯文品質會下降**：14 秒左右的合併句，偶爾會漏翻（shit）、夾英文（everywhere）、用詞奇怪（濕綿綿）。`merge.max_duration_s` 目前是 22 秒（新聞每段常有 7～10 秒，15 秒會擋掉大部分合併）。
- **最多只合併兩段**：連續三段都接著講時，第三段接不回去（例：BBC AI 教育報導的「…how our children learn. / how teachers plan…」）。允許一直往下接時，同一句會被重翻好幾次、長到 20 秒以上，所以不開放。
- **強制切開的片段如果剛好要合併，落後會比較多**（實測最多 5 秒）。
- **Ollama 偶爾單次翻譯變很慢**：2026-12-17 跑日文測試時有一句翻了 16 秒（平常 1～2 秒），直接重測沒能重現，原因不明。
- **字被切到兩段，翻譯就會猜錯**（已用合併重翻改善）（2026-12-17 實測 BBC《Cunk on Cinema》片段）：「a sort of cheap… / mummy」被切開，mummy 翻成「媽媽」（應為木乃伊）；另外 party popper 翻成「鞭炮」（應為拉炮）、tissue paper 翻成「紙漿」（應為衛生紙）、explosive diarrhoea 翻成「爆腸」。
- **短片段翻譯不穩**：「改めて深く」三次都翻成「再再誠摯地」。這是 `qwen3:8b` 對沒頭沒尾片段的翻法，可以再調提示詞。

## 程式結構

```
src/lt/
├── audio_source.py   下載、轉 16 kHz、按播放速度一塊塊送出（每塊 32 ms）
├── live_source.py    從 BlackHole 即時錄音，轉成 16 kHz 單聲道
├── segmenter.py      silero-vad 切段
├── asr/              mlx_whisper.py、parakeet.py（共用 transcribe 介面）
├── translate/        ollama.py（上下文、名詞表、簡體字修正）
├── pipeline.py       背景執行緒做 ASR＋翻譯，計算落後秒數
├── session.py        一次翻譯工作：聲音來源 → 切段 → pipeline → JSONL（CLI 和網頁共用，可從外部停止）
├── cli.py            第一階段入口（lt-cli）
├── server.py         第二階段入口（lt-web）：FastAPI＋WebSocket、/api/* 給「模型與環境」頁
├── env.py            Ollama 啟動／載入、ASR 模型清單與寫回 config、BlackHole 檢查、配音裝置
└── tts/              kokoro_tts.py、macos_say.py（共用 synthesize 介面）、speaker.py（配音播放佇列）
web/                  index.html、app.js（字幕）、env.js（模型與環境）、style.css，不用前端框架
config.yaml           模型與切段參數
glossary.yaml         名詞表（原文 → 譯文）
scripts/              run_asr_compare.sh（跑全部比較）、compare.py（產生對照表）、compare_tts.py（比較 TTS）、bench_tts_queue.py（配音佇列跑分）
```
