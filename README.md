# 地端語音翻譯範例

把 YouTube 上的英文或日文影片，在本機即時辨識並翻成繁體中文（臺灣用語）。完全不呼叫雲端 API。

- 規劃：[技術規劃.md](技術規劃.md)
- 教學：[第一階段教學.md](第一階段教學.md)（各站技術說明＋動手練習）
- 流程：YouTube 聲音 → silero-vad 切段 → ASR（Whisper／Parakeet）→ Ollama `qwen3:8b` 翻譯

## 進度

| 階段 | 內容 | 狀態 |
|---|---|---|
| 第一階段 | 聲音 → ASR → 翻譯，終端機輸出＋JSONL 紀錄 | ✅ 完成（含 ASR 比較，見下方） |
| 即時擷取 | 用 BlackHole 擷取電腦正在播的聲音（`--live`） | ✅ 完成（2026-12-17 用 YouTube＋耳機實測：平均落後 1.99 秒、最多 2.59 秒） |
| 第二階段 | 網頁字幕＋可開關的 TTS | ⬜ 未開始 |

### 下次從這裡繼續

（2026-12-17 結束時的狀態：第一階段＋即時擷取完成，切段處的合併重翻、日文外語片段略過都已實測；另外寫好 `第一階段教學.md`，評估了 CLI／GUI 與 Go／Rust（見 `技術規劃.md` 4.5、4.6）。下一個對話開始第二階段）

**新對話的順序**：先讀本 README、`技術規劃.md` → 寫第二階段的修改規劃（含下面幾點）給使用者確認 → 確認後才動手。

- **第二階段開工前先決定**：網頁字幕要用哪種聲音來源？
  - A. 照原規劃：網頁嵌入 YouTube 播放器，後端跟著播放位置處理下載的音訊（字幕能對準時間軸，但只能看 YouTube）。
  - B. 沿用 `--live`：YouTube 照常在瀏覽器播，網頁只顯示即時字幕＋TTS 開關（任何網站都能用）。
  - 建議 **B**（2026-12-17 評估 GUI 時的結論；使用者還沒正式確認）。網頁就是 GUI：開始／停止、語言選擇、TTS 開關、字幕即時顯示，「↻ 修正上一句」直接取代舊的那行。CLI 維持現狀當核心與測試工具；浮動字幕視窗（PySide6，疊在影片上）列為之後選做；Go／Rust 重寫不做。
- **TTS 要注意回授**：系統輸出是「多重輸出裝置」（含 BlackHole）時，網頁念出來的中文也會被錄回去再翻一次。配音要指定只從耳機或喇叭出聲（不經過 BlackHole），或念的時候暫停錄音。
- 第二階段 2-1：寫 `server.py`（FastAPI＋WebSocket）。
- **第二階段的網頁要有「模型與環境」頁**（2026-12-17 決定；開工時先寫修改規劃給使用者確認）：
  - **Ollama**：檢查有沒有在跑（`GET /api/tags`）；沒在跑時一鍵啟動（`open -a Ollama`，或背景執行 `ollama serve`）。先檢查再啟動，避免開兩個搶同一個連接埠；只關掉自己開的，使用者自己開的 Ollama App 不動。顯示目前載入的模型和記憶體（`GET /api/ps`），可以預先載入、卸載（`keep_alive: 0`）。翻譯模型固定 qwen3:8b，不做下拉選單。
  - **ASR 模型**：英文、日文各一個下拉選單，列出 `~/.cache/huggingface/hub/` 裡已下載的 Whisper／Parakeet；選好寫回 `config.yaml`，下次開始時生效。切換時先卸載舊的再載入新的（記憶體已接近上限）。
  - **BlackHole**：檢查裝置在不在、系統聲音輸出是不是含 BlackHole 的多重輸出裝置、實際錄不錄得到聲音（播一聲提示音只送進 BlackHole 來測）。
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

## 已知問題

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
└── cli.py            第一階段入口
config.yaml           模型與切段參數
glossary.yaml         名詞表（原文 → 譯文）
scripts/              run_asr_compare.sh（跑全部比較）、compare.py（產生對照表）
```
