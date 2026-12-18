#!/bin/zsh
# 第 1-7 步：翻譯固定 qwen3:8b，只換 ASR，全部用 1 倍速跑（落後秒數才有意義）
# --no-merge：不合併重翻，compare.py 才能按 id 逐段對齊
set -e
cd "${0:A:h}/.."
EN=yzQ_J3BsU3o   # BBC：曼城財務醜聞（英文，約 4 分 42 秒）
JA=eyXmS8ozKXc   # TBS：NHK 懲戒處分（日文，約 1 分鐘）
[[ "$1" == "--skip-first" ]] || uv run lt-cli --no-merge $EN --lang en --tag whisper
uv run lt-cli --no-merge $EN --lang en --tag parakeet --asr-model mlx-community/parakeet-tdt-0.6b-v3
uv run lt-cli --no-merge $JA --lang ja --tag whisper --asr-model mlx-community/whisper-large-v3-turbo
uv run lt-cli --no-merge $JA --lang ja --tag kotoba --asr-model kaiinui/kotoba-whisper-v2.0-mlx
uv run lt-cli --no-merge $JA --lang ja --tag parakeet
